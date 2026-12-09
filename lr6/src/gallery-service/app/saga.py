"""Upload saga (choreography): reserve quota + PENDING image -> thumbnail -> READY.

Compensation (on a message from the DLQ or by timeout): image REJECTED,
quota released, original removed from storage. Every step is journaled in
saga_log; the current state is in upload_sagas.
"""

import asyncio
import logging
import uuid
from datetime import timedelta

from opentelemetry import propagate, trace
from sqlalchemy import func, select
from svitlyna_common import ServiceClient, add_event, claim, instance_host
from svitlyna_common.events import MAX_ATTEMPTS
from svitlyna_common.metrics import (
    DEAD_LETTERS,
    QUOTA_USED,
    SAGA_DURATION,
    SAGA_OLDEST_OPEN,
    SAGAS_FINISHED,
    SAGAS_OPEN,
)

from .db import Image, SagaLog, UploadSaga, UserQuota, inbox, now, outbox

log = logging.getLogger("gallery-service.saga")
tracer = trace.get_tracer("svitlyna.saga")

RESULTS_QUEUE = "gallery.image-results"
PROCESSING_QUEUE = "processing.image-events"
DLQ_CONSUMER = PROCESSING_QUEUE + ".dlq"
STALE_COMPENSATION = timedelta(seconds=10)


class QuotaExceeded(Exception):
    pass


def journal(session, image_id: uuid.UUID, state: str, detail: str) -> None:
    session.add(SagaLog(image_id=image_id, state=state, detail=detail[:300], by=instance_host()))


def finished(saga: UploadSaga) -> None:
    """Metrics of a saga that has just reached its final state."""
    SAGAS_FINISHED.labels(saga.state).inc()
    SAGA_DURATION.labels(saga.state).observe((now() - saga.started_at).total_seconds())


class UploadSagas:
    def __init__(self, sessions, storage: ServiceClient, timeout: float, scan_interval: float):
        self.sessions = sessions
        self.storage = storage
        self.timeout = timedelta(seconds=timeout)
        self.scan_interval = scan_interval
        self._task: asyncio.Task | None = None

    # --- step 1, inside the upload transaction ---------------------------------

    async def start(self, session, image: Image, quota: UserQuota, event_data: dict) -> None:
        """`quota` is the owner's row, locked by the caller."""
        if quota.used_bytes + image.byte_size > quota.limit_bytes:
            raise QuotaExceeded(f"quota {quota.limit_bytes} bytes, used {quota.used_bytes}")
        quota.used_bytes += image.byte_size
        session.add(image)
        event = await add_event(session, outbox, "image.uploaded", event_data)
        session.add(UploadSaga(
            image_id=image.id, state="STARTED", owner_id=image.owner_id, byte_size=image.byte_size,
            storage_key=image.storage_key, event_id=uuid.UUID(event["event_id"]),
        ))
        journal(session, image.id, "STARTED",
                f"quota reserved {image.byte_size} B (used {quota.used_bytes}), "
                f"image PENDING, outbox {event['event_id']}")

    # --- step 3: result of processing ------------------------------------------

    async def on_image_processed(self, event: dict, headers: dict) -> None:
        data = event["data"]
        image_id = uuid.UUID(data["image_id"])
        orphan_thumb = None
        async with self.sessions() as session, session.begin():
            if not await claim(session, inbox, RESULTS_QUEUE, event):
                log.info("duplicate %s %s skipped (inbox)", event["type"], event["event_id"])
                return
            saga = await session.get(UploadSaga, image_id, with_for_update=True)
            image = await session.get(Image, image_id, with_for_update=True)
            if image is None:
                log.info("processed image %s no longer exists", image_id)
                orphan_thumb = data["thumbnail_key"]
            elif image.status == "REJECTED":
                # late result after compensation: the saga is not reopened
                log.warning("late image.processed %s for REJECTED image %s ignored",
                            event["event_id"], image_id)
                journal(session, image_id, saga.state if saga else "REJECTED",
                        f"late image.processed {event['event_id']} ignored, image stays REJECTED")
                orphan_thumb = data["thumbnail_key"]
            elif image.rotation != data["rotation"]:
                return  # result for an older rotation, a newer job is on its way
            else:
                image.status = "READY"
                image.width, image.height = data["width"], data["height"]
                image.thumbnail_key = data["thumbnail_key"]
                image.processed_by = data["processed_by"]
                if saga is not None and saga.state == "STARTED":
                    saga.state = "COMPLETED"
                    finished(saga)
                    journal(session, image_id, "COMPLETED",
                            f"image READY, thumbnail by {data['processed_by']}")
                log.info("image %s is READY (processed by %s)", image_id, data["processed_by"])
        if orphan_thumb:
            try:
                await self.storage.request("DELETE", f"/objects/thumbs/{orphan_thumb}")
            except Exception as exc:
                log.warning("could not delete orphan thumbnail %s: %s", orphan_thumb, exc)

    # --- compensation ----------------------------------------------------------

    async def on_dead_letter(self, event: dict, headers: dict) -> None:
        reason = str(headers.get("x-first-death-reason", "?"))
        DEAD_LETTERS.labels(event["type"]).inc()
        log.info("dead letter %s %s from %s, reason %s", event["type"], event["event_id"],
                 headers.get("x-first-death-queue"), reason)
        if event["type"] != "image.uploaded":
            log.warning("dead letter %s %s (%s) needs no compensation",
                        event["type"], event["event_id"], reason)
            return
        image_id = uuid.UUID(event["data"]["image_id"])
        async with self.sessions() as session, session.begin():
            if not await claim(session, inbox, DLQ_CONSUMER, event):
                log.info("duplicate dead letter %s skipped (inbox)", event["event_id"])
                return
            saga = await session.get(UploadSaga, image_id, with_for_update=True)
            if saga is None or saga.state != "STARTED":
                log.info("dead letter for image %s: saga already %s, nothing to do",
                         image_id, saga.state if saga else "absent")
                if saga is not None:
                    journal(session, image_id, saga.state,
                            f"dead letter {event['event_id']} ignored, saga already {saga.state}")
                return
            await self._compensate(
                session, saga,
                f"файл не вдалося обробити за {MAX_ATTEMPTS} спроби, повідомлення в DLQ ({reason})",
                f"dead letter from {PROCESSING_QUEUE}, reason {reason}",
            )
        await self.finish_safely(image_id)

    async def _compensate(self, session, saga: UploadSaga, reason: str, detail: str) -> None:
        """Local part of the compensation, in the caller's transaction."""
        image = await session.get(Image, saga.image_id, with_for_update=True)
        quota = await session.get(UserQuota, saga.owner_id, with_for_update=True)
        quota.used_bytes -= saga.byte_size
        if image is not None:
            image.status = "REJECTED"
            image.reject_reason = reason
        saga.state = "COMPENSATING"
        saga.reason = reason
        journal(session, saga.image_id, "COMPENSATING",
                f"{detail}; image REJECTED, quota released {saga.byte_size} B "
                f"(used {quota.used_bytes})")
        log.warning("saga %s compensating: %s", saga.image_id, detail)

    async def finish(self, image_id: uuid.UUID) -> bool:
        """Removes the original from storage and closes the saga.

        If storage is unavailable the saga stays COMPENSATING and the scanner
        retries; deleting an object twice is harmless.
        """
        async with self.sessions() as session, session.begin():
            saga = (await session.scalars(
                select(UploadSaga).where(UploadSaga.image_id == image_id)
                .with_for_update(skip_locked=True)
            )).first()
            if saga is None or saga.state != "COMPENSATING":
                return False
            for path in (f"/objects/originals/{saga.storage_key}", f"/objects/thumbs/{image_id}.jpg"):
                r = await self.storage.request("DELETE", path)
                r.raise_for_status()
            saga.state = "COMPENSATED"
            finished(saga)
            journal(session, image_id, "COMPENSATED", f"original {saga.storage_key} deleted from storage")
        log.info("saga %s compensated", image_id)
        return True

    async def finish_safely(self, image_id: uuid.UUID) -> None:
        try:
            await self.finish(image_id)
        except Exception as exc:
            log.warning("saga %s: storage cleanup failed (%s), scanner will retry", image_id, exc)

    # --- timeout scanner -------------------------------------------------------

    def start_scanner(self) -> None:
        self._task = asyncio.create_task(self._scan_loop(), name="saga-timeout-scanner")

    async def stop_scanner(self) -> None:
        if self._task:
            self._task.cancel()

    async def _scan_loop(self) -> None:
        while True:
            try:
                await self.scan()
                await self.measure()
            except Exception:
                log.exception("saga scan failed")
            await asyncio.sleep(self.scan_interval)

    async def measure(self) -> None:
        async with self.sessions() as session:
            open_count, oldest = (await session.execute(
                select(func.count(), func.min(UploadSaga.started_at))
                .where(UploadSaga.state.in_(("STARTED", "COMPENSATING")))
            )).one()
            used = await session.scalar(select(func.coalesce(func.sum(UserQuota.used_bytes), 0)))
        SAGAS_OPEN.set(open_count)
        SAGA_OLDEST_OPEN.set((now() - oldest).total_seconds() if oldest else 0)
        QUOTA_USED.set(used)

    async def scan(self) -> None:
        seconds = int(self.timeout.total_seconds())
        # the timer starts when image.uploaded has actually left the outbox:
        # while the broker is down, processing cannot answer anyway
        async with self.sessions() as session, session.begin():
            expired = (await session.execute(
                select(UploadSaga, outbox.c.trace_context)
                .join(outbox, outbox.c.event_id == UploadSaga.event_id)
                .where(UploadSaga.state == "STARTED", outbox.c.published_at < now() - self.timeout)
                .limit(20)
                .with_for_update(of=UploadSaga, skip_locked=True)
            )).all()
            for saga, trace_context in expired:
                # the compensation joins the trace of the upload that started the saga
                with tracer.start_as_current_span("saga timeout", context=propagate.extract(trace_context or {})):
                    await self._compensate(
                        session, saga,
                        f"немає результату обробки за {seconds} с (таймаут саги)",
                        f"timeout: no image.processed within {seconds} s after publication",
                    )
        for saga, trace_context in expired:
            with tracer.start_as_current_span("saga cleanup", context=propagate.extract(trace_context or {})):
                await self.finish_safely(saga.image_id)
        for image_id in await self._stale_compensations():
            await self.finish_safely(image_id)

    async def _stale_compensations(self):
        async with self.sessions() as session:
            return (await session.scalars(
                select(UploadSaga.image_id).where(
                    UploadSaga.state == "COMPENSATING",
                    UploadSaga.updated_at < now() - STALE_COMPENSATION,
                )
            )).all()
