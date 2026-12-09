"""Transactional outbox and inbox on PostgreSQL (SQLAlchemy Core tables)."""

import asyncio
import logging
import os
import time
import uuid
from datetime import UTC, datetime

from opentelemetry import propagate
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Identity,
    Index,
    MetaData,
    String,
    Table,
    Uuid,
    func,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .consul import instance_host
from .events import EventBus, make_event
from .metrics import OUTBOX_LAG, OUTBOX_PENDING, OUTBOX_PUBLISHED

log = logging.getLogger(__name__)
MEASURE_INTERVAL = 5.0  # seconds between updates of the outbox gauges


def outbox_table(metadata: MetaData) -> Table:
    return Table(
        "outbox",
        metadata,
        Column("id", BigInteger, Identity(), primary_key=True),
        Column("event_id", Uuid, unique=True, nullable=False),
        Column("event_type", String(50), nullable=False),
        Column("payload", JSONB, nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        Column("published_at", DateTime(timezone=True)),
        Column("published_by", String(64)),
        # W3C trace context of the transaction that wrote the event (traceparent)
        Column("trace_context", JSONB),
        # the relay looks only at unpublished rows
        Index("outbox_unpublished", "id", postgresql_where="published_at IS NULL"),
    )


def inbox_table(metadata: MetaData) -> Table:
    return Table(
        "inbox",
        metadata,
        Column("consumer", String(64), primary_key=True),
        Column("event_id", Uuid, primary_key=True),
        Column("event_type", String(50), nullable=False),
        Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
        Column("handled_by", String(64)),
    )


async def add_event(session: AsyncSession, outbox: Table, event_type: str, data: dict) -> dict:
    """Writes the event into the outbox inside the caller's transaction, together with
    the current trace context, so the relay can continue the same trace later."""
    envelope = make_event(event_type, data)
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    await session.execute(
        outbox.insert().values(
            event_id=uuid.UUID(envelope["event_id"]), event_type=event_type, payload=envelope,
            trace_context=carrier or None,
        )
    )
    return envelope


async def claim(session: AsyncSession, inbox: Table, consumer: str, event: dict) -> bool:
    """Records the event in the inbox; False if it has been handled already.

    The row is committed together with the result of handling, so after a
    rollback the event counts as not handled and will be processed again.
    """
    result = await session.execute(
        insert(inbox)
        .values(consumer=consumer, event_id=uuid.UUID(event["event_id"]),
                event_type=event["type"], handled_by=instance_host())
        .on_conflict_do_nothing()
        .returning(inbox.c.event_id)
    )
    return result.first() is not None


class OutboxRelay:
    """Background task: publishes unpublished outbox rows and marks them.

    Rows are locked with FOR UPDATE SKIP LOCKED, so several instances of the
    service share the work and never take the same row at the same time.
    """

    def __init__(self, sessions: async_sessionmaker, outbox: Table, bus: EventBus,
                 interval: float = 1.0, batch: int = int(os.environ.get("OUTBOX_BATCH_SIZE", "10"))):
        self.sessions = sessions
        self.outbox = outbox
        self.bus = bus
        self.interval = interval
        self.batch = batch
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._broker_down = False
        self._measured_at = 0.0

    def wake(self) -> None:
        """Called after a commit with new events, so they go out without waiting."""
        self._wakeup.set()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="outbox-relay")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        while True:
            try:
                sent, full = await self.publish_batch()
                if time.monotonic() - self._measured_at > MEASURE_INTERVAL:
                    await self.measure()
            except Exception:
                log.exception("outbox relay iteration failed")
                sent, full = 0, False
            if full:
                continue  # more rows are waiting
            self._wakeup.clear()
            try:
                await asyncio.wait_for(self._wakeup.wait(), self.interval)
            except TimeoutError:
                pass

    async def measure(self) -> None:
        """Lag of the asynchronous delivery: unpublished rows and the age of the oldest."""
        o = self.outbox
        async with self.sessions() as session:
            pending, oldest = (await session.execute(
                select(func.count(), func.min(o.c.created_at)).where(o.c.published_at.is_(None))
            )).one()
        OUTBOX_PENDING.set(pending)
        OUTBOX_LAG.set((datetime.now(UTC) - oldest).total_seconds() if oldest else 0)
        self._measured_at = time.monotonic()

    async def publish_batch(self) -> tuple[int, bool]:
        o = self.outbox
        published: list[int] = []
        if not self.bus.connected:
            # rows wait; no failed publish attempts (and spans) while the broker is away
            if not self._broker_down:
                log.warning("outbox: no connection to the broker, unpublished rows wait")
            self._broker_down = True
            return 0, False
        async with self.sessions() as session, session.begin():
            rows = (await session.execute(
                select(o.c.id, o.c.payload, o.c.trace_context)
                .where(o.c.published_at.is_(None))
                .order_by(o.c.id)
                .limit(self.batch)
                .with_for_update(skip_locked=True)
            )).all()
            for row in rows:
                try:
                    await self.bus.publish(row.payload, row.trace_context)
                except Exception as exc:
                    # the row stays unpublished and will be retried
                    if not self._broker_down:
                        log.warning("outbox: cannot publish %s (%s: %s), will retry",
                                    row.payload["event_id"], type(exc).__name__, exc)
                    self._broker_down = True
                    break
                published.append(row.id)
                OUTBOX_PUBLISHED.inc()
                log.info("outbox: published %s %s", row.payload["type"], row.payload["event_id"])
            if published:
                self._broker_down = False
                await session.execute(
                    update(o).where(o.c.id.in_(published))
                    .values(published_at=datetime.now(UTC), published_by=instance_host())
                )
        return len(published), len(rows) == self.batch and len(published) == len(rows)
