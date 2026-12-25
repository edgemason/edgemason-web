from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    clerk_user_id: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    email_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    account_salt: Mapped[bytes] = mapped_column(
        LargeBinary,
        nullable=False,
        server_default=text("gen_random_bytes(32)"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class DeviceCode(Base):
    __tablename__ = "device_codes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','redeemed','expired')",
            name="ck_device_codes_status",
        ),
        Index("ix_device_codes_status_expires_at", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    device_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (Index("ix_devices_owner_id", "owner_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    device_token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fingerprint: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (Index("ix_reports_device_id_created_at", "device_id", text("created_at DESC")),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("devices.id"), nullable=False)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    body: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Artifact(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint("kind IN ('model', 'dataset')", name="ck_artifacts_kind"),
        Index("ix_artifacts_owner_id_upload_id", "owner_id", "upload_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    upload_id: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    original_filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','succeeded','no_fit','failed','cancelled')",
            name="ck_jobs_status",
        ),
        CheckConstraint(
            "preprocess_mode IN ('zero_to_one', 'imagenet_meanstd', 'symmetric', 'caffe', 'raw_0_255')",
            name="ck_jobs_preprocess_mode",
        ),
        Index("ix_jobs_owner_id_created_at", "owner_id", text("created_at DESC")),
        Index("ix_jobs_owner_id_idempotency_key", "owner_id", "idempotency_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    device_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("devices.id"), nullable=False)
    model_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    dataset_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    limit_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_memory_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_accuracy_drop: Mapped[float] = mapped_column(Float(precision=53), nullable=False)
    preprocess_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="imagenet_meanstd")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    progress_current: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    progress_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    sensitivity_json: Mapped[dict | list | None] = mapped_column(JSONB, nullable=True)
    scan_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    scan_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scan_last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    winner_candidate_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    winner_recipe: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_fingerprint: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobCandidate(Base):
    __tablename__ = "job_candidates"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','completed','failed','skipped')",
            name="ck_job_candidates_status",
        ),
        UniqueConstraint("job_id", "recipe", name="uq_job_candidates_job_id_recipe"),
        Index("ix_job_candidates_job_id", "job_id"),
        Index(
            "job_candidates_pending_by_device",
            "status",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipe: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    artifact_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    accuracy: Mapped[float | None] = mapped_column(Float(precision=53), nullable=True)
    accuracy_top5: Mapped[float | None] = mapped_column(Float(precision=53), nullable=True)
    accuracy_drop: Mapped[float | None] = mapped_column(Float(precision=53), nullable=True)
    latency_p50_ms: Mapped[float | None] = mapped_column(Float(precision=53), nullable=True)
    memory_peak_mb: Mapped[float | None] = mapped_column(Float(precision=53), nullable=True)
    skip_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    benchmark_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    benchmark_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warmup_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    bench_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
