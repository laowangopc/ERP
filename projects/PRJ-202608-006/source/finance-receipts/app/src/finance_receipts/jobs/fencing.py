"""Live claim authority checked inside each serialized worker mutation."""
from dataclasses import dataclass
from datetime import datetime, timezone
from sqlalchemy import select
from finance_receipts.persistence.models import Job, ProviderCheckpoint
from finance_receipts.persistence.uow import require_serialized
from finance_receipts.providers.base import canonical_uuid, canonical_text


class LeaseFenceError(RuntimeError):
    pass


@dataclass(frozen=True)
class JobFence:
    job_id: str
    owner: str
    lease_token: str

    def __post_init__(self):
        canonical_uuid(self.job_id, "job_id")
        canonical_uuid(self.lease_token, "lease_token")
        canonical_text(self.owner, "owner", 128)


@dataclass(frozen=True)
class ClaimedJob:
    fence: JobFence
    idempotency_key: str
    operation: str
    attempt: int
    lease_until: datetime


def utcnow():
    return datetime.now(timezone.utc)


def require_job_fence(session, fence, now=None):
    require_serialized(session)
    if type(fence) is not JobFence:
        raise LeaseFenceError("runtime mutation requires a live typed fence")
    current = now or utcnow()
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("fence time must be aware")
    job = session.scalar(select(Job).where(
        Job.id == fence.job_id, Job.status == "RUNNING",
        Job.lease_owner == fence.owner, Job.lease_token == fence.lease_token,
        Job.lease_until > current,
    ).execution_options(populate_existing=True))
    if job is None:
        raise LeaseFenceError("runtime lease fence is no longer live")
    return job


def require_usage_fence(session, usage_id, fence=None):
    require_serialized(session)
    checkpoint = session.scalar(select(ProviderCheckpoint).where(ProviderCheckpoint.usage_id == usage_id))
    if checkpoint is not None:
        job = require_job_fence(session, fence)
        if job.id != checkpoint.job_id:
            raise LeaseFenceError("usage belongs to another runtime fence")
    elif fence is not None:
        raise LeaseFenceError("fenced usage has no attributable checkpoint")
