"""Business-side contracts, not vendor wire formats or authorization grants.

TrustedScope is internal-only. No public route accepts caller-supplied identity,
roles, capability grants, endpoints, secrets, filesystem paths or file bytes.
"""
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from core.contracts import Input
from core.store import encoded

CONTRACT_VERSION = 'erp-business-runtime/1'
Domain = Literal['finance', 'legal', 'people', 'admin']
SourceDomain = Literal['erp', 'finance', 'legal', 'people', 'admin']
Provider = Literal['platform', 'dsh', 'codex_server']
Slug = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$')]
Digest = Annotated[str, Field(pattern=r'^[a-f0-9]{64}$')]
NATIVE_KINDS = {
    'erp': frozenset({'erp_object', 'erp_work_item', 'erp_business_attribution', 'erp_attribution_report'}),
    'finance': frozenset({'reimbursement', 'workflow_case', 'agent_conversation', 'harness_conversation'}),
    'legal': frozenset({'contract', 'workflow_case', 'agent_conversation', 'harness_conversation'}),
    'people': frozenset({'employee', 'workflow_case', 'agent_conversation', 'harness_conversation'}),
    'admin': frozenset({'purchase', 'workflow_case', 'agent_conversation', 'harness_conversation'}),
}
EventType = Literal['session_started', 'turn_started', 'tool_started', 'tool_completed',
    'permission_required', 'artifact_created', 'turn_completed', 'failed', 'cancelled', 'unknown_effect', 'source_changed']
EventStatus = Literal['running', 'waiting_human', 'succeeded', 'failed', 'cancelled', 'unknown_effect', 'stale']
EVENT_STATUSES = {'session_started': 'running', 'turn_started': 'running', 'tool_started': 'running',
    'tool_completed': 'succeeded', 'permission_required': 'waiting_human', 'artifact_created': 'succeeded',
    'turn_completed': 'succeeded', 'failed': 'failed', 'cancelled': 'cancelled',
    'unknown_effect': 'unknown_effect', 'source_changed': 'stale'}


class NativeReference(Input):
    domain: SourceDomain
    kind: str = Field(min_length=1, max_length=80)
    id: UUID
    version: int = Field(ge=1, strict=True)
    source_digest: Digest | None = None

    @model_validator(mode='after')
    def known_source(self):
        if self.kind not in NATIVE_KINDS[self.domain]:
            raise ValueError('来源类型不在本期接入范围，请选择已有业务记录。')
        return self


class AssetVersion(Input):
    id: Slug
    version: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
    digest: Digest


class ExecutionBudget(Input):
    max_steps: int = Field(default=6, ge=1, le=12, strict=True)
    max_tool_calls: int = Field(default=16, ge=1, le=32, strict=True)
    max_tokens: int = Field(default=16000, ge=1, le=100000, strict=True)
    timeout_seconds: int = Field(default=120, ge=1, le=180, strict=True)
    max_context_characters: int = Field(default=16000, ge=4000, le=80000, strict=True)


class TrustedScope(Input):
    """Server-assembled reference only; parsing does not prove authorization."""
    tenant_id: Slug
    subject_id: Slug
    application: AssetVersion
    package: AssetVersion
    agent: AssetVersion
    skills: tuple[AssetVersion, ...] = Field(default=(), max_length=32)
    snapshot_id: Slug
    policy_revision: Slug
    allowed_capabilities: tuple[Slug, ...] = Field(min_length=1, max_length=32)
    workspace_id: Slug
    expires_at: datetime

    @field_validator('expires_at')
    @classmethod
    def aware_expiry(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('授权有效期需要明确时区，请由服务端重新建立授权。')
        return value

    @model_validator(mode='after')
    def unique_bindings(self):
        if len(set(self.allowed_capabilities)) != len(self.allowed_capabilities):
            raise ValueError('能力范围重复，请重新核对发布定义。')
        if len({skill.id for skill in self.skills}) != len(self.skills):
            raise ValueError('同一技能不能同时绑定多个版本，请核对发布定义。')
        return self


class BusinessTask(Input):
    contract_version: Literal['erp-business-runtime/1'] = CONTRACT_VERSION
    task_id: UUID
    domain: Domain
    request_key: str = Field(min_length=8, max_length=128)
    work_item: NativeReference | None = None
    workflow_case: NativeReference | None = None
    sources: tuple[NativeReference, ...] = Field(default=(), max_length=64)
    question: str = Field(min_length=2, max_length=2000)
    budget: ExecutionBudget = Field(default_factory=ExecutionBudget)

    @model_validator(mode='after')
    def bounded_sources(self):
        if self.work_item and (self.work_item.domain != 'erp' or self.work_item.kind != 'erp_work_item'):
            raise ValueError('请选择职能工作台中的工作项。')
        if self.workflow_case and (self.workflow_case.domain != self.domain or self.workflow_case.kind != 'workflow_case'):
            raise ValueError('办理事项必须属于当前职能，请重新选择。')
        if any(source.domain not in {self.domain, 'erp'} for source in self.sources):
            raise ValueError('不能直接扩大到其他职能资料，请通过对应业务流程核对。')
        keys = [(source.domain, source.kind, source.id) for source in self.sources]
        if len(keys) != len(set(keys)):
            raise ValueError('来源记录重复，请重新选择。')
        return self


class RuntimeInvocation(Input):
    task: BusinessTask
    provider: Provider
    profile_id: Slug
    model_alias: Slug | None = None
    scope: TrustedScope
    effect: Literal['read'] = 'read'
    cloud_allowed: Literal[False] = False


class ReportArtifact(Input):
    """Opaque registered artifact, never a path or a claimed download URL."""
    id: UUID
    task_id: UUID
    revision: int = Field(ge=1, strict=True)
    sha256: Digest
    size_bytes: int = Field(ge=0, le=32 * 1024 * 1024, strict=True)
    format: Literal['xlsx', 'html', 'md', 'json']
    state: Literal['draft', 'human_verified'] = 'draft'
    origin: Literal['runtime_draft', 'native_report']
    native_report: NativeReference | None = None

    @model_validator(mode='after')
    def artifact_authority(self):
        if self.origin == 'runtime_draft' and (self.native_report is not None or self.state != 'draft'):
            raise ValueError('助手草稿须先由业务流程核对，不能直接登记为正式报告。')
        if self.origin == 'native_report' and (self.native_report is None or
                self.native_report.domain != 'erp' or self.native_report.kind != 'erp_attribution_report'):
            raise ValueError('请选择已经保存的业务报告。')
        return self


class RuntimeEvent(Input):
    contract_version: Literal['erp-business-runtime/1'] = CONTRACT_VERSION
    event_id: UUID
    task_id: UUID
    domain: Domain
    provider: Provider
    session_id: Slug
    turn_id: Slug
    sequence: int = Field(ge=1, strict=True)
    type: EventType
    status: EventStatus
    occurred_at: datetime
    tool_call_id: Slug | None = None
    capability_id: Slug | None = None
    input_digest: Digest | None = None
    output_digest: Digest | None = None
    duration_ms: int | None = Field(default=None, ge=0, strict=True)
    artifact: ReportArtifact | None = None
    evidence: tuple[NativeReference, ...] = Field(default=(), max_length=64)

    @model_validator(mode='after')
    def consistent_event(self):
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError('处理时间需要明确时区，请重新读取处理记录。')
        if self.status != EVENT_STATUSES[self.type]:
            raise ValueError('处理状态与事件不一致，请重新核对。')
        if self.type in {'tool_started', 'tool_completed'} and (
                not self.tool_call_id or not self.capability_id or not self.input_digest):
            raise ValueError('工具调用缺少明确来源，请重新核对处理记录。')
        if self.type == 'tool_completed' and (not self.output_digest or self.duration_ms is None):
            raise ValueError('工具结果缺少摘要或耗时，请重新核对处理记录。')
        if (self.type == 'artifact_created') != (self.artifact is not None):
            raise ValueError('成果事件需要对应一份明确报告，请重新核对。')
        if self.artifact and self.artifact.task_id != self.task_id:
            raise ValueError('报告不属于当前任务，请重新选择。')
        if self.artifact and (self.artifact.origin != 'runtime_draft' or self.artifact.state != 'draft'):
            raise ValueError('助手事件只能登记报告草稿，正式成果需从业务报告记录核对。')
        if any(source.domain not in {self.domain, 'erp'} for source in self.evidence):
            raise ValueError('处理依据超出当前职能范围，请重新核对。')
        return self


class RuntimeSessionRef(Input):
    task_id: UUID
    provider: Provider
    session_id: Slug


class RuntimeControl(RuntimeSessionRef):
    action: Literal['pause', 'resume', 'cancel', 'close']
    expected_revision: int = Field(ge=1, strict=True)
    request_key: str = Field(min_length=8, max_length=128)


class RuntimeSession(Input):
    task_id: UUID
    domain: Domain
    provider: Provider
    session_id: Slug
    revision: int = Field(ge=1, strict=True)
    status: Literal['open', 'running', 'waiting_human', 'paused', 'closed', 'cancelled', 'failed', 'unknown_effect']
    last_sequence: int = Field(ge=0, strict=True)
    task_digest: Digest


class EventEnvelope(Input):
    event: RuntimeEvent
    previous_digest: Digest
    digest: Digest

    @model_validator(mode='after')
    def check_digest(self):
        payload = {'event': self.event.model_dump(mode='json'), 'previous_digest': self.previous_digest}
        if self.digest != sha256(encoded(payload).encode('utf-8')).hexdigest():
            raise ValueError('处理记录摘要不一致，请重新读取原记录。')
        return self


class RuntimeEventPage(Input):
    session: RuntimeSession
    after_sequence: int = Field(ge=0, strict=True)
    after_digest: Digest
    events: tuple[EventEnvelope, ...] = Field(default=(), max_length=500)
    next_sequence: int = Field(ge=0, strict=True)
    has_more: bool = Field(strict=True)

    @model_validator(mode='after')
    def ordered_scope(self):
        sequence, previous = self.after_sequence, self.after_digest
        if sequence == 0 and previous != '0' * 64:
            raise ValueError('首条处理记录缺少正确的起点，请重新读取。')
        for envelope in self.events:
            event = envelope.event
            if (event.task_id != self.session.task_id or event.domain != self.session.domain
                    or event.provider != self.session.provider or event.session_id != self.session.session_id):
                raise ValueError('处理记录不属于当前任务或会话，请重新读取。')
            if event.sequence != sequence + 1 or envelope.previous_digest != previous:
                raise ValueError('处理记录顺序不完整，请从上一位置重新读取。')
            sequence, previous = event.sequence, envelope.digest
        if (sequence != self.next_sequence or sequence > self.session.last_sequence
                or self.has_more != (sequence < self.session.last_sequence)
                or (self.has_more and not self.events)):
            raise ValueError('处理记录分页位置不一致，请重新读取。')
        return self


def envelope_event(event: RuntimeEvent, previous_digest: str):
    """Projection hash only; an authenticated journal must own seq and append."""
    payload = {'event': event.model_dump(mode='json'), 'previous_digest': previous_digest}
    return EventEnvelope(event=event, previous_digest=previous_digest,
                         digest=sha256(encoded(payload).encode('utf-8')).hexdigest())
