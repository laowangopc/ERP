"""Strict inputs for immutable attendance facts and reviewed day corrections."""
from datetime import date,datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID
from pydantic import Field,model_validator
from core.contracts import Input

PunchType=Literal['CLOCK_IN','CLOCK_OUT','BREAK_START','BREAK_END']
PUNCH_LABELS={'CLOCK_IN':'上班','CLOCK_OUT':'下班','BREAK_START':'开始休息','BREAK_END':'结束休息'}
ACTION_LABELS={'clock':'本人当前打卡','manual':'凭依据补录','edit':'核对本日事实','submit':'提交独立审批','withdraw':'撤回修改',
    'approve':'核准本日结果','return':'退回核对','reopen':'创建更正','original.uploaded':'补充考勤依据'}
ISSUE_LABELS={'simultaneous_events':'同一时刻存在多条事件','duplicate_clock_in':'上班打卡重复','invalid_break_start':'休息开始顺序异常',
    'orphan_break_end':'休息结束缺少开始','invalid_break_duration':'休息时段异常','unclosed_break':'休息尚未结束',
    'orphan_clock_out':'下班缺少上班','invalid_session_duration':'工作时段异常','unknown_punch_type':'打卡类型待核对',
    'missing_clock_out':'缺少下班','open_session':'本段尚未下班','missing_clock_in':'缺少上班',
    'break_exceeds_sessions':'扣除休息超出工作时段','leave_work_overlap':'请假与出勤重叠','unassigned_shift':'缺少适用排班',
    'missing_punches':'缺少原始打卡','unclassified_raw_punches':'本日原始打卡尚未逐条归类','timezone_mismatch':'工作日与排班时区不一致',
    'work_day_not_closed':'本工作日尚未结束','absence_proof_required':'缺勤结论缺少原件依据','absence_non_working_day':'休息或节假日不能直接登记为缺勤',
    'shortfall_explanation_required':'请说明时长短缺依据','unknown_break_basis':'休息扣除依据待核对'}


class Day(Input):
    employee_id:UUID
    work_date:date
    timezone:Literal['UTC+08:00','UTC']

    @model_validator(mode='after')
    def period(self):
        if not 1900<=self.work_date.year<=2199:raise ValueError('工作日期超出范围。')
        return self


class Clock(Input):
    type:PunchType


class Manual(Clock):
    occurred_at:datetime
    original_id:UUID
    source_ref:str=Field(min_length=2,max_length=200)

    @model_validator(mode='after')
    def aware(self):
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:raise ValueError('原始时间必须包含时区。')
        return self


class Exclusion(Input):
    punch_id:UUID
    reason:str=Field(min_length=2,max_length=300)


class LeaveLink(Input):
    time_request_id:UUID
    days:Decimal=Field(gt=0,le=1,max_digits=3,decimal_places=2)
    starts_at:datetime|None=None
    ends_at:datetime|None=None

    @model_validator(mode='after')
    def window(self):
        if (self.starts_at is None)!=(self.ends_at is None):raise ValueError('请填写完整的请假时段。')
        if self.days<1 and self.starts_at is None:raise ValueError('不足一天的请假必须核对实际起止时刻。')
        if self.starts_at is not None:
            if any(x.tzinfo is None or x.utcoffset() is None for x in (self.starts_at,self.ends_at)) or self.ends_at<=self.starts_at:
                raise ValueError('请假时段必须带时区且结束晚于开始。')
        return self


class Proposal(Input):
    selected_ids:list[UUID]=Field(max_length=256)
    exclusions:list[Exclusion]=Field(max_length=256)
    break_mode:Literal['recorded_only','recorded_or_shift']
    leave_links:list[LeaveLink]=Field(default_factory=list,max_length=20)
    extra_time_ids:list[UUID]=Field(default_factory=list,max_length=30)
    disposition:Literal['normal','confirmed_absence','unverifiable','not_applicable']
    absence_original_id:UUID|None=None
    shortfall_reason:str=Field(default='',max_length=500)

    @model_validator(mode='after')
    def unique(self):
        selected=set(self.selected_ids);excluded=[x.punch_id for x in self.exclusions]
        leave=[x.time_request_id for x in self.leave_links]
        if (len(selected)!=len(self.selected_ids) or len(set(excluded))!=len(excluded) or selected&set(excluded) or
                len(set(leave))!=len(leave) or len(set(self.extra_time_ids))!=len(self.extra_time_ids) or
                sum((x.days for x in self.leave_links),Decimal(0))>1):raise ValueError('请核对重复关联、排除项和每日请假份额。')
        if self.disposition!='normal' and len(self.shortfall_reason)<2:raise ValueError('非正常出勤结论必须填写核对依据。')
        if self.disposition in {'unverifiable','not_applicable','confirmed_absence'} and (selected or leave or self.extra_time_ids):
            raise ValueError('异常结案不采纳打卡、请假或加班时长；请先逐条核对排除。')
        return self
