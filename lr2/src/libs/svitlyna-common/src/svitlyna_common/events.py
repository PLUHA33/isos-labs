"""Publishing and consuming domain events over a RabbitMQ topic exchange."""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import aio_pika

log = logging.getLogger(__name__)

EXCHANGE = "svitlyna.events"

Handler = Callable[[dict], Awaitable[None]]


class EventBus:
    def __init__(self, url: str):
        self.url = url
        self._connection: aio_pika.abc.AbstractRobustConnection | None = None
        self._channel: aio_pika.abc.AbstractChannel | None = None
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
        self._channel = await self._connection.channel(publisher_confirms=True)
        self._exchange = await self._channel.declare_exchange(
            EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True
        )

    async def publish(self, event_type: str, data: dict) -> None:
        envelope = {
            "event_id": str(uuid.uuid4()),
            "type": event_type,
            "occurred_at": datetime.now(UTC).isoformat(),
            "data": data,
        }
        message = aio_pika.Message(
            body=json.dumps(envelope).encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=envelope["event_id"],
            type=event_type,
        )
        await self._exchange.publish(message, routing_key=event_type)
        log.info("published %s %s", event_type, envelope["event_id"])

    async def consume(
        self, queue_name: str, routing_keys: list[str], handler: Handler, prefetch: int = 1
    ) -> None:
        # A separate channel so that prefetch applies only to this consumer.
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=prefetch)
        exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
        queue = await channel.declare_queue(queue_name, durable=True)
        for key in routing_keys:
            await queue.bind(exchange, routing_key=key)

        async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            # A failed message is returned to the queue once, then dropped.
            async with message.process(requeue=not message.redelivered):
                event = json.loads(message.body)
                try:
                    await handler(event)
                except Exception:
                    log.exception("handler failed for %s %s", event.get("type"), event.get("event_id"))
                    raise

        await queue.consume(on_message)
        log.info("consuming %s (%s)", queue_name, ", ".join(routing_keys))

    async def close(self) -> None:
        if self._connection:
            await self._connection.close()
