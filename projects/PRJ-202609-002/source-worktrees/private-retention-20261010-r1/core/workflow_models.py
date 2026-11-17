"""Bounded, data-only SOP definitions. No scripts or external actions."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator
from core.contracts import Input, Command

DOMAINS = ("finance", "legal", "people", "admin")
TEMPLATE_ERRORS = frozenset({
    "步骤或材料名称重复，请核对流程模板。",
    "步骤中的前置事项或材料重复，请修改。",
    "步骤引用了不存在的事项或材料，请修改。",
    "步骤相互等待，请修改前后顺序。",
    '办理动作需要指定正确类型的本步材料。',
    '此办理动作不需要额外材料参数。',
    '选择项需要填写至少两个不同的办理情况。',
    '只有选择类型的材料可以填写办理情况。',
    '条件步骤必须引用必填的选择材料及其现有选项。',
    '条件组合不能重复，也不能要求同一材料同时等于不同选项。',
    '金额或日期条件必须引用对应的必填材料，并填写有效的比较值。',
})


class Material(Input):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str = Field(min_length=2, max_length=80)
    kind: Literal["text", "date", "money", "file", "choice"] = "text"
    required: bool = True
    choices: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def valid_choices(self):
        if self.kind == "choice":
            if (len(self.choices) < 2 or len({item.casefold() for item in self.choices}) != len(self.choices)
                    or any(item != item.strip() or not 1 <= len(item) <= 80 or any(ord(c) < 32 for c in item)
                           for item in self.choices)):
                raise ValueError("选择项需要填写至少两个不同的办理情况。")
        elif self.choices:
            raise ValueError("只有选择类型的材料可以填写办理情况。")
        return self


class Branch(Input):
    material: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    equals: str = Field(min_length=1, max_length=80)


class Comparison(Input):
    material: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    compare: Literal['eq', 'ne', 'gt', 'gte', 'lt', 'lte']
    value: str = Field(min_length=1, max_length=32)


class BranchGroup(Input):
    operator: Literal['all', 'any']
    conditions: list[Branch | Comparison] = Field(min_length=2, max_length=5)

    @model_validator(mode='after')
    def valid_conditions(self):
        pairs = [(item.material, 'equals', item.equals) if isinstance(item, Branch)
                 else (item.material, item.compare, item.value) for item in self.conditions]
        if len(set(pairs)) != len(pairs) or (self.operator == 'all'
                and len({item.material for item in self.conditions}) != len(self.conditions)):
            raise ValueError('条件组合不能重复，也不能要求同一材料同时等于不同选项。')
        return self


class Step(Input):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    title: str = Field(min_length=2, max_length=100)
    instructions: str = Field(min_length=2, max_length=1200)
    depends_on: list[str] = Field(default_factory=list, max_length=40)
    materials: list[str] = Field(default_factory=list, max_length=40)
    optional: bool = False
    when: Branch | Comparison | BranchGroup | None = None
    due_days: int = Field(default=7, ge=0, le=3650)
    action: Literal['record', 'people.payroll_prepare', 'people.payroll_reconcile', 'people.payroll_archive',
                    'people.lifecycle_prepare', 'people.lifecycle_decision', 'people.lifecycle_effective', 'people.lifecycle_follow',
                    'people.activate', 'people.depart', 'people.finish', 'people.labor_review',
                    'people.documents', 'people.arrangements', 'people.accounts',
                    'people.handover', 'people.close_accounts', 'people.archive_files',
                    'admin.approve', 'admin.reject', 'admin.fulfill', 'admin.loan',
                    'admin.return', 'admin.archive',
                    'admin.asset_repair_start', 'admin.asset_repair_finish', 'admin.asset_repair_review',
                    'admin.asset_inventory_scope', 'admin.asset_inventory_counts',
                    'admin.asset_inventory_differences', 'admin.asset_inventory_closure',
                    'admin.seal_review', 'admin.seal_approval', 'admin.seal_result',
                    'admin.document_review', 'admin.document_archive',
                    'admin.meeting_record', 'admin.meeting_minutes', 'admin.meeting_decisions',
                    'admin.meeting_progress', 'admin.meeting_acceptance', 'admin.meeting_archive',
                    'admin.renewal_record', 'admin.renewal_start', 'admin.renewal_materials',
                    'admin.renewal_decision', 'admin.renewal_result', 'admin.renewal_closure',
                    'admin.purchase_record', 'admin.purchase_selection', 'admin.purchase_approval', 'admin.purchase_order',
                    'admin.purchase_delivery', 'admin.purchase_posting', 'admin.purchase_financial', 'admin.purchase_archive',
                    'finance.expense_review','finance.expense_approval','finance.expense_payment','finance.expense_closed',
                    'finance.obligation_review','finance.obligation_followup','finance.obligation_settlement','finance.obligation_closed',
                    'finance.handover_review','finance.handover_delivery','finance.handover_receive','finance.handover_supplements','finance.handover_accept',
                    'legal.contract_review','legal.contract_plan','legal.contract_performance','legal.contract_archive',
                    'legal.review_intake','legal.review_opinions','legal.review_revisions','legal.review_final',
                    'legal.document_review','legal.document_final','legal.document_sign',
                    'legal.document_match','legal.document_materials'] = 'record'
    action_input: str | None = Field(default=None, max_length=40)


class Definition(Input):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")
    name: str = Field(min_length=2, max_length=100)
    purpose: str = Field(min_length=2, max_length=1200)
    # Governance is part of the versioned SOP definition, not an ambient UI
    # note.  A missing responsible party is filled from the authenticated
    # owner when a draft is created; published versions therefore always have
    # an accountable person while older stored definitions remain readable.
    responsible: str | None = Field(default=None, max_length=120)
    policy_reference: str | None = Field(default=None, max_length=240)
    review_cycle_days: int = Field(default=180, ge=1, le=3650)
    materials: list[Material] = Field(default_factory=list, max_length=40)
    steps: list[Step] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def valid_graph(self):
        for value in (self.responsible, self.policy_reference):
            if value is not None and not value.strip():
                raise ValueError("责任人或制度依据不能只填写空格。")
        keys = [step.key for step in self.steps]
        materials = [field.key for field in self.materials]
        if len(set(keys)) != len(keys) or len(set(materials)) != len(materials):
            raise ValueError("步骤或材料名称重复，请核对流程模板。")
        graph = {step.key: step.depends_on for step in self.steps}
        for step in self.steps:
            if step.when:
                conditions = step.when.conditions if isinstance(step.when, BranchGroup) else [step.when]
                for condition in conditions:
                    field = next((m for m in self.materials if m.key == condition.material), None)
                    if isinstance(condition, Branch):
                        if field is None or field.kind != "choice" or not field.required or condition.equals not in field.choices:
                            raise ValueError("条件步骤必须引用必填的选择材料及其现有选项。")
                    else:
                        if field is None or field.kind not in {'money', 'date'} or not field.required:
                            raise ValueError('金额或日期条件必须引用对应的必填材料，并填写有效的比较值。')
                        try:
                            condition.value = validate_materials({'materials': [field.model_dump()]},
                                                                 {field.key: condition.value})[field.key]
                        except ValueError:
                            raise ValueError('金额或日期条件必须引用对应的必填材料，并填写有效的比较值。') from None
                signatures = [(item.material, 'equals', item.equals) if isinstance(item, Branch)
                              else (item.material, item.compare, item.value) for item in conditions]
                if len(set(signatures)) != len(signatures):
                    raise ValueError('条件组合不能重复，也不能要求同一材料同时等于不同选项。')
            required_kind = {'people.depart': 'date', 'admin.loan': 'text'}.get(step.action)
            if required_kind:
                field = next((m for m in self.materials if m.key == step.action_input), None)
                if field is None or field.kind != required_kind or field.key not in step.materials:
                    raise ValueError('办理动作需要指定正确类型的本步材料。')
            elif step.action_input is not None:
                raise ValueError('此办理动作不需要额外材料参数。')
            if len(set(step.depends_on)) != len(step.depends_on) or len(set(step.materials)) != len(step.materials):
                raise ValueError("步骤中的前置事项或材料重复，请修改。")
            if any(key not in graph for key in step.depends_on) or any(key not in materials for key in step.materials):
                raise ValueError("步骤引用了不存在的事项或材料，请修改。")
        visited, visiting = set(), set()

        def visit(key):
            if key in visiting:
                raise ValueError("步骤相互等待，请修改前后顺序。")
            if key in visited:
                return
            visiting.add(key)
            for parent in graph[key]:
                visit(parent)
            visiting.remove(key)
            visited.add(key)

        for key in graph:
            visit(key)
        return self


class TemplateCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    definition: Definition
    previous_id: str | None = Field(default=None, max_length=80)


class TemplateAction(Command):
    action: Literal["publish", "retire", "review"]
    confirmed: Literal[True]
    note: str = Field(min_length=2, max_length=1000)


class TemplateUpdate(Command):
    definition: Definition


class CaseCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    template_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=2, max_length=160)
    materials: dict[str, str] = Field(default_factory=dict, max_length=40)
    synthetic: bool
    subject_id: str | None = Field(default=None, min_length=1, max_length=80)


class BindingUpdate(Command):
    subject_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class AttachmentCommand(Command):
    filename: str = Field(min_length=1, max_length=160)
    reason: str = Field(min_length=2, max_length=1000)


class MaterialUpdate(Command):
    materials: dict[str, str] = Field(max_length=40)
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class Evidence(Input):
    kind: Literal["manual"] = "manual"
    description: str = Field(min_length=2, max_length=2000)


class CaseAction(Command):
    source_fingerprint: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    policy_fingerprint: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    action: Literal["complete_step", "skip_step", "reopen_step", "pause", "resume", "cancel", "close", "reopen"]
    step: str | None = Field(default=None, max_length=40)
    note: str = Field(min_length=2, max_length=1000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=10)
    confirmed: Literal[True]


class IncidentCreate(Command):
    """Report a bounded workflow exception against the current case version.

    An incident is an auditable recovery request only.  It never authorizes an
    external payment, signature, account operation, or other business action.
    """
    kind: Literal["failure", "blocked", "manual_takeover"]
    step: str | None = Field(default=None, max_length=40)
    note: str = Field(min_length=2, max_length=2000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=10)
    confirmed: Literal[True]


class IncidentAction(Command):
    """Advance an incident through explicit, human-confirmed recovery states."""
    case_version: int | None = Field(default=None, ge=1, strict=True)
    action: Literal["retry", "takeover", "resolve", "reopen"]
    note: str = Field(min_length=2, max_length=2000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=10)
    confirmed: Literal[True]


class StepDeadline(Command):
    step: str = Field(min_length=1, max_length=40)
    due: date
    reason: str = Field(min_length=2, max_length=1000)
    confirmed: Literal[True]


class FeedbackCreate(Input):
    key: str = Field(min_length=8, max_length=128)
    case_id: UUID
    category: Literal['missing_step', 'material', 'wording', 'deadline', 'other']
    note: str = Field(min_length=5, max_length=1000)
    confirmed: Literal[True]
    synthetic: bool


class FeedbackAction(Command):
    action: Literal['resolve', 'dismiss', 'reopen']
    note: str = Field(min_length=2, max_length=1000)
    resolution_template_id: UUID | None = None
    confirmed: Literal[True]


def validate_materials(definition, values):
    """Allow absent inputs for collection, never unknown or malformed ones."""
    fields = {item["key"]: item for item in definition["materials"]}
    normalized = {}
    for key, value in values.items():
        if key not in fields or not isinstance(value, str) or len(value) > 4000:
            raise ValueError("材料内容不符合模板，请核对后保存。")
        value = value.strip()
        if value and fields[key]['kind'] == 'file':
            raise ValueError('原件请通过上传材料添加，不能手工填写文件编号。')
        if value and fields[key]['kind'] == 'choice' and value not in fields[key]['choices']:
            raise ValueError('办理情况不在模板选项中，请重新选择。')
        if value and fields[key]["kind"] == "date":
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError()
            except ValueError:
                raise ValueError("日期格式不正确，请按年-月-日填写。") from None
        if value and fields[key]["kind"] == "money":
            if not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?", value):
                raise ValueError("金额请填写非负数，最多保留两位小数。")
            try:
                amount = Decimal(value)
                if not amount.is_finite():
                    raise InvalidOperation()
                value = format(amount, ".2f")
            except InvalidOperation:
                raise ValueError("金额无法保存，请核对后重试。") from None
        normalized[key] = value
    return normalized
