import uuid
from datetime import UTC, datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from svitlyna_common import inbox_table, outbox_table

def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


outbox = outbox_table(Base.metadata)
inbox = inbox_table(Base.metadata)


class Album(Base):
    __tablename__ = "albums"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)  # "sub" of the token
    title: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=now)


class Image(Base):
    __tablename__ = "images"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    album_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str] = mapped_column(String(64))  # copy of the album owner
    file_name: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(50))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    storage_key: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING | READY | REJECTED
    reject_reason: Mapped[str | None] = mapped_column(String(200))
    rotation: Mapped[int] = mapped_column(default=0)
    width: Mapped[int | None]
    height: Mapped[int | None]
    thumbnail_key: Mapped[str | None] = mapped_column(String(100))
    processed_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class UserQuota(Base):
    __tablename__ = "user_quota"

    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    limit_bytes: Mapped[int] = mapped_column(BigInteger)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0)


class UploadSaga(Base):
    """Current state of the upload saga of one image."""

    __tablename__ = "upload_sagas"

    image_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # no FK: the log outlives the image
    state: Mapped[str] = mapped_column(String(16))  # STARTED | COMPLETED | COMPENSATING | COMPENSATED | CANCELLED
    owner_id: Mapped[str] = mapped_column(String(64))  # whose quota is reserved
    byte_size: Mapped[int] = mapped_column(BigInteger)  # reserved quota
    storage_key: Mapped[str] = mapped_column(String(100))
    event_id: Mapped[uuid.UUID]  # outbox event image.uploaded
    reason: Mapped[str | None] = mapped_column(String(200))
    started_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class SagaLog(Base):
    """Journal of saga transitions."""

    __tablename__ = "saga_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    image_id: Mapped[uuid.UUID] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str] = mapped_column(String(300))
    at: Mapped[datetime] = mapped_column(default=now)
    by: Mapped[str] = mapped_column(String(64))


def make_engine(url: str) -> tuple[AsyncEngine, async_sessionmaker]:
    engine = create_async_engine(url, pool_pre_ping=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def create_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        # several instances start together; the lock serializes CREATE TABLE
        await conn.execute(text("SELECT pg_advisory_xact_lock(1001)"))
        await conn.run_sync(Base.metadata.create_all)


async def quota_of(session: AsyncSession, owner_id: str, limit_bytes: int, lock: bool = False) -> UserQuota:
    """Quota row of the user; created on the first access of a new user."""
    await session.execute(
        insert(UserQuota).values(owner_id=owner_id, limit_bytes=limit_bytes, used_bytes=0)
        .on_conflict_do_nothing()
    )
    return await session.get(UserQuota, owner_id, with_for_update=lock)
