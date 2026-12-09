"""Domain events over RabbitMQ: a topic exchange, quorum queues with retries and DLQ."""

import asyncio
import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import aio_pika
from opentelemetry import propagate, trace
from opentelemetry.propagators.textmap import Getter
from opentelemetry.trace import SpanKind, Status, StatusCode

from .metrics import MESSAGE_DURATION, MESSAGES, REDELIVERIES

log = logging.getLogger(__name__)
tracer = trace.get_tracer("svitlyna.events")

EXCHANGE = "svitlyna.events"
DLX = "svitlyna.dlx"
# total number of delivery attempts before a message goes to the DLQ
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "3"))
RETRY_DELAY = float(os.environ.get("RETRY_DELAY_SECONDS", "1"))
PUBLISH_TIMEOUT = 5.0

# handler(event, headers); an exception means "not processed"
Handler = Callable[[dict, dict], Awaitable[None]]


def make_event(event_type: str, data: dict) -> dict:
    """Envelope of a domain event; event_id is the idempotency key for consumers."""
    return {
        "event_id": str(uuid.uuid4()),
        "type": event_type,
        "occurred_at": datetime.now(UTC).isoformat(),
        "data": data,
    }


def dlq_name(queue: str) -> str:
    return f"{queue}.dlq"


class _HeaderGetter(Getter):
    """AMQP headers may hold long strings as bytes."""

    def get(self, carrier: dict, key: str) -> list[str] | None:
        value = carrier.get(key)
        if value is None:
            return None
        return [value.decode() if isinstance(value, bytes) else str(value)]

    def keys(self, carrier: dict) -> list[str]:
        return list(carrier)


def _span_attributes(queue: str, message: aio_pika.abc.AbstractIncomingMessage, attempt: int) -> dict:
    return {
        "messaging.system": "rabbitmq",
        "messaging.operation.type": "process",
        "messaging.destination.name": queue,
        "messaging.message.id": message.message_id or "",
        "svitlyna.event_type": message.type or "",
        "svitlyna.delivery_attempt": attempt,
    }


class EventBus:
    def __init__(self, url: str):
        self.url = url
        self._connection: aio_pika.abc.AbstractRobustConnection | None = None
        self._exchange: aio_pika.abc.AbstractExchange | None = None

    @property
    def connected(self) -> bool:
        return self._connection is not None and self._connection.connected.is_set()

    async def connect(self, attempts: int = 30) -> None:
        for attempt in range(1, attempts + 1):
            try:
                self._connection = await aio_pika.connect_robust(self.url)
                break
            except (ConnectionError, aio_pika.exceptions.AMQPConnectionError) as exc:
                log.warning("RabbitMQ connection attempt %d failed: %s", attempt, exc)
                await asyncio.sleep(2)
        else:
            raise RuntimeError("could not connect to RabbitMQ")
        # confirms: publish() returns only after the broker has taken the message;
        # on_return_raises: an unroutable message is an error, not a silent drop
        channel = await self._connection.channel(publisher_confirms=True, on_return_raises=True)
        self._exchange = await self._declare_exchanges(channel)

    @staticmethod
    async def _declare_exchanges(channel) -> aio_pika.abc.AbstractExchange:
        await channel.declare_exchange(DLX, aio_pika.ExchangeType.DIRECT, durable=True)
        return await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)

    async def publish(self, envelope: dict, trace_context: dict | None = None) -> None:
        """Publishes a ready envelope (taken from the outbox) and waits for the confirm.

        `trace_context` is the W3C context saved with the outbox row: the publish span
        continues the trace of the request that wrote the event, and its own context
        travels to the consumer in the message headers.
        """
        parent = propagate.extract(trace_context or {})
        with tracer.start_as_current_span(
            f"publish {envelope['type']}", context=parent, kind=SpanKind.PRODUCER,
            attributes={"messaging.system": "rabbitmq", "messaging.operation.type": "send",
                        "messaging.destination.name": EXCHANGE,
                        "messaging.rabbitmq.destination.routing_key": envelope["type"],
                        "messaging.message.id": envelope["event_id"]},
        ):
            headers: dict = {}
            propagate.inject(headers)
            message = aio_pika.Message(
                body=json.dumps(envelope).encode(),
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                message_id=envelope["event_id"],
                type=envelope["type"],
                headers=headers,
            )
            await self._exchange.publish(
                message, routing_key=envelope["type"], mandatory=True, timeout=PUBLISH_TIMEOUT
            )

    async def consume(self, queue_name: str, routing_keys: list[str], handler: Handler) -> None:
        """Quorum queue bound to the event exchange, dead-lettered to <queue>.dlq.

        A failed message is returned to the queue; the broker counts deliveries
        and after MAX_ATTEMPTS moves it to the DLQ through the DLX.
        """
        channel = await self._open_channel()
        exchange = await self._declare_exchanges(channel)
        dlq = await channel.declare_queue(dlq_name(queue_name), durable=True)
        await dlq.bind(DLX, routing_key=queue_name)
        queue = await channel.declare_queue(
            queue_name,
            durable=True,
            arguments={
                "x-queue-type": "quorum",
                "x-delivery-limit": MAX_ATTEMPTS - 1,  # redeliveries after the first one
                "x-dead-letter-exchange": DLX,
                "x-dead-letter-routing-key": queue_name,
                # dead-lettering is confirmed inside the broker, the message is not lost
                "x-dead-letter-strategy": "at-least-once",
                "x-overflow": "reject-publish",
            },
        )
        for key in routing_keys:
            await queue.bind(exchange, routing_key=key)
        await queue.consume(self._wrap(queue_name, handler, limited=True))
        log.info("consuming %s (%s)", queue_name, ", ".join(routing_keys))

    async def consume_dlq(self, source_queue: str, handler: Handler) -> None:
        """Consumes the dead-letter queue of another queue (classic queue, no limit)."""
        channel = await self._open_channel()
        await self._declare_exchanges(channel)
        name = dlq_name(source_queue)
        dlq = await channel.declare_queue(name, durable=True)
        await dlq.bind(DLX, routing_key=source_queue)
        await dlq.consume(self._wrap(name, handler, limited=False))
        log.info("consuming %s", name)

    async def _open_channel(self):
        # a separate channel so that prefetch applies only to this consumer
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=1)
        return channel

    @staticmethod
    def _wrap(queue_name: str, handler: Handler, limited: bool):
        async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            headers = dict(message.headers or {})
            attempt = int(headers.get("x-delivery-count", 0)) + 1
            if attempt > 1:
                REDELIVERIES.labels(queue_name).inc()
            # every attempt, and a dead letter too, is a child of the same publish span
            parent = propagate.extract(headers, getter=_HeaderGetter())
            started = time.perf_counter()
            failed = False
            with tracer.start_as_current_span(
                f"process {queue_name}", context=parent, kind=SpanKind.CONSUMER,
                attributes=_span_attributes(queue_name, message, attempt),
            ) as span:
                try:
                    event = json.loads(message.body)
                    await handler(event, headers)
                except Exception as exc:
                    failed = True
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                    text = f"{type(exc).__name__}: {exc}"
                    if limited:
                        log.warning("%s: attempt %d/%d failed for %s: %s", queue_name, attempt,
                                    MAX_ATTEMPTS, message.message_id, text)
                    else:
                        log.warning("%s: handler failed for %s: %s", queue_name, message.message_id, text)
            MESSAGE_DURATION.labels(queue_name).observe(time.perf_counter() - started)
            MESSAGES.labels(queue_name, "failed" if failed else "ok").inc()
            if failed:
                # a pause before the next attempt; the message stays unacked meanwhile
                await asyncio.sleep(RETRY_DELAY)
                await message.nack(requeue=True)
                return
            await message.ack()

        return on_message

    async def close(self) -> None:
        if self._connection:
            await self._connection.close()
