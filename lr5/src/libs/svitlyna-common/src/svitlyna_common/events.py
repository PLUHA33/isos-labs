"""Domain events over RabbitMQ: a topic exchange, quorum queues with retries and DLQ."""

import asyncio
import json
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import aio_pika

log = logging.getLogger(__name__)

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


class EventBus:
    def __init__(self, url: str):
        self.url = url
        self._connection: aio_pika.abc.AbstractRobustConnection | None = None
        self._exchange: aio_pika.abc.AbstractExchange | None = None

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

    async def publish(self, envelope: dict) -> None:
        """Publishes a ready envelope (taken from the outbox) and waits for the confirm."""
        message = aio_pika.Message(
            body=json.dumps(envelope).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=envelope["event_id"],
            type=envelope["type"],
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
            try:
                event = json.loads(message.body)
                await handler(event, headers)
            except Exception as exc:
                text = f"{type(exc).__name__}: {exc}"
                if limited:
                    log.warning("%s: attempt %d/%d failed for %s: %s", queue_name, attempt,
                                MAX_ATTEMPTS, message.message_id, text)
                else:
                    log.warning("%s: handler failed for %s: %s", queue_name, message.message_id, text)
                # a pause before the next attempt; the message stays unacked meanwhile
                await asyncio.sleep(RETRY_DELAY)
                await message.nack(requeue=True)
                return
            await message.ack()

        return on_message

    async def close(self) -> None:
        if self._connection:
            await self._connection.close()
