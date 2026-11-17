"""Explicit appraisal frames and employee-specific retained evidence inputs."""
from datetime import date,timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import Field,model_validator
from core.contracts import Input


class Competency(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=100)
    weight:Decimal=Field(gt=0,le=100,max_digits=5,decimal_places=2)


class Band(Input):
    grade:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,7}$')
    name:str=Field(min_length=2,max_length=60)
    minimum:Decimal=Field(ge=0,le=200,max_digits=5,decimal_places=2)


class Cycle(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    name:str=Field(min_length=2,max_length=100)
    starts_on:date
    ends_on:date
    goal_due:date
    self_due:date
    manager_due:date
    kpi_weight:int=Field(ge=0,le=100,strict=True)
    competency_weight:int=Field(ge=0,le=100,strict=True)
    achievement_cap:int=Field(ge=100,le=200,strict=True)
    max_scale:int=Field(ge=1,le=10,strict=True)
    include_self_review:bool
    competencies:list[Competency]=Field(max_length=40)
    bands:list[Band]=Field(min_length=1,max_length=20)

    @model_validator(mode='after')
    def frame(self):
        if not 0<=(self.ends_on-self.starts_on).days<=365 or self.starts_on.year<1900 or self.ends_on.year>2199:raise ValueError('请核对绩效周期日期。')
        if not self.starts_on-timedelta(days=93)<=self.goal_due<=self.ends_on<=self.self_due<=self.manager_due<=self.ends_on+timedelta(days=183):raise ValueError('请核对目标、自评和主管评价期限。')
        if self.kpi_weight+self.competency_weight!=100:raise ValueError('绩效组成权重合计必须为百分之百。')
        if (bool(self.competencies)!=bool(self.competency_weight) or len({x.code for x in self.competencies})!=len(self.competencies) or
                self.competency_weight and sum((x.weight for x in self.competencies),Decimal(0))!=100):raise ValueError('请核对能力项及其百分之百权重。')
        if (len({x.grade for x in self.bands})!=len(self.bands) or len({x.minimum for x in self.bands})!=len(self.bands) or
                min(x.minimum for x in self.bands)!=0 or any(x.minimum>self.achievement_cap for x in self.bands)):raise ValueError('等级不得重复，最低档必须从零开始且不得超过达成上限。')
        return self


class Assignment(Input):
    cycle_id:UUID
    employee_id:UUID
    manager_actor:str=Field(min_length=2,max_length=1024)
    final_actor:str=Field(min_length=2,max_length=1024)

    @model_validator(mode='after')
    def separate(self):
        if self.manager_actor==self.final_actor:raise ValueError('主管评价人与最终核准人必须不同。')
        return self


class Goal(Input):
    id:UUID
    title:str=Field(min_length=2,max_length=200)
    description:str=Field(default='',max_length=2000)
    unit:str=Field(min_length=1,max_length=32)
    direction:Literal['higher','lower','exact']
    target:Decimal=Field(ge=0,lt=1000000000000,max_digits=16,decimal_places=4)
    baseline:Decimal|None=Field(default=None,ge=0,lt=1000000000000,max_digits=16,decimal_places=4)
    weight:Decimal=Field(gt=0,le=100,max_digits=5,decimal_places=2)
    due_on:date

    @model_validator(mode='after')
    def basis(self):
        if self.baseline is not None and (self.direction!='higher' or self.baseline>=self.target):raise ValueError('基线仅用于递增目标，且必须低于目标值。')
        return self


class GoalExclusion(Input):
    goal_id:UUID
    reason:str=Field(min_length=2,max_length=500)


class Plan(Input):
    goals:list[Goal]=Field(max_length=40)
    exclusions:list[GoalExclusion]=Field(default_factory=list,max_length=200)

    @model_validator(mode='after')
    def unique(self):
        ids={x.id for x in self.goals};excluded={x.goal_id for x in self.exclusions}
        if len(ids)!=len(self.goals) or len(excluded)!=len(self.exclusions) or ids&excluded:raise ValueError('目标或排除项重复，请核对原方案。')
        return self


class Progress(Input):
    goal_id:UUID
    value:Decimal=Field(ge=0,lt=1000000000000,max_digits=16,decimal_places=4)
    occurred_on:date
    original_id:UUID
    reference:str=Field(min_length=2,max_length=200)


class ProgressSelection(Input):
    goal_id:UUID
    checkin_id:UUID


class Rating(Input):
    code:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
    score:Decimal=Field(ge=0,le=10,max_digits=4,decimal_places=2)
    comment:str=Field(min_length=2,max_length=1000)


class Assessment(Input):
    ratings:list[Rating]=Field(max_length=40)
    strengths:str=Field(min_length=2,max_length=2000)
    improvements:str=Field(min_length=2,max_length=2000)
    development_plan:str=Field(min_length=2,max_length=2000)
    comment:str=Field(min_length=2,max_length=2000)
    original_ids:list[UUID]=Field(default_factory=list,max_length=20)

    @model_validator(mode='after')
    def unique(self):
        if len({x.code for x in self.ratings})!=len(self.ratings) or len(set(self.original_ids))!=len(self.original_ids):raise ValueError('能力项或依据原件重复。')
        return self


class RecordedSelf(Assessment):
    signed_original_id:UUID


class Calibration(Input):
    grade:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,7}$')
    original_id:UUID
    explanation:str=Field(min_length=2,max_length=1000)


class Acknowledgement(Input):
    comment:str=Field(min_length=2,max_length=1000)


class RecordedAcknowledgement(Acknowledgement):
    signed_original_id:UUID


LABELS={'draft':'目标待完善','plan_pending':'目标待核准','tracking':'目标跟踪中','self_submitted':'已提交自评','manager_draft':'主管评价待完善',
    'assessment_pending':'结果待独立核准','published':'结果已发布','acknowledged':'本人已知悉','disputed':'本人提出异议','closed':'本轮已结束',
    'revision_pending':'更正待核准','cancelled':'已取消','active':'周期进行中','pending':'周期待核准','returned':'周期已退回','reopen_pending':'重开待核准'}
LABELS['cancel_pending']='取消待核准'
ACTION_LABELS={'edit':'修改','submit':'提交核准','approve':'核准周期','return':'退回核对','withdraw':'撤回','close':'结束本轮',
    'request_reopen':'申请重开','approve_reopen':'核准重开','reject_reopen':'保留关闭','cancel':'取消草稿',
    'plan_edit':'修改目标','plan_submit':'提交目标核准','plan_approve':'核准目标','plan_return':'退回目标','plan_withdraw':'撤回目标',
    'checkin':'登记实际进度','select_progress':'重新核对采用进度','self_review':'本人提交自评','record_self':'凭签署依据代录自评',
    'manager_edit':'填写主管评价','manager_submit':'提交结果核准','manager_return':'退回主管核对','manager_withdraw':'撤回主管评价',
    'calibrate':'提出等级校准','clear_calibration':'取消本次校准','publish':'核准并发布结果','acknowledge':'本人确认知悉','record_ack':'凭签署依据登记知悉',
    'dispute':'提出异议','request_revision':'申请更正','approve_revision':'核准更正','reject_revision':'保留原结果','reassign':'调整评价责任人','original.uploaded':'补充本事项依据'}
ACTION_LABELS.update(request_cancel='申请取消',approve_cancel='核准取消',reject_cancel='保留原事项')
