"""Minimum approved roster references for company payroll input snapshots.

Planned shifts are references only; this does not calculate actual attendance,
salary entitlement, overtime pay or statutory deductions.
"""
from datetime import date
from hashlib import sha256
import json
from core.store import Conflict,encoded

def check_plan_basis(row):
    try:
        d=row['data'];f=d['fields'];basis=d['basis'];shift=None
        if basis['employee']['id']!=f['employee_id'] or basis['employee']['version']!=f['employee_version']:raise ValueError()
        if row['kind']=='erp_people_roster_assignment':
            schedule=basis['schedule']
            if (schedule['kind']!='erp_people_roster_schedule' or schedule['id']!=f['schedule_id'] or
                    schedule['version']!=f['schedule_version'] or schedule['data']['tenant_id']!=d['tenant_id']):raise ValueError()
            s=schedule['data']['fields'];shift=schedule['data'].get('shift_snapshot')
            if s['working_days'] and not shift:raise ValueError()
            if (s['shift_id'] is None)!=(shift is None):raise ValueError()
            if shift and (shift['id']!=s['shift_id'] or shift['version']!=s['shift_version']):raise ValueError()
        elif row['kind']=='erp_people_roster_override':
            shift=basis['shift']
            if f['is_day_off'] and shift is not None or not f['is_day_off'] and shift is None:raise ValueError()
            if shift and (shift['id']!=f['shift_id'] or shift['version']!=f['shift_version']):raise ValueError()
        else:raise ValueError()
        if shift and (shift['kind']!='erp_people_roster_shift' or shift['data']['tenant_id']!=d['tenant_id']):raise ValueError()
    except (KeyError,TypeError,ValueError):
        raise Conflict('排班依据的人员、班次、公司或采用版本不一致，请保留记录并联系人事经办核对。') from None


def payroll_roster_sources(db,tenant,employees,period,cutoff_on):
    people={x['id']:x for x in employees}
    if not people:return []
    args=[tenant,*sorted(people),cutoff_on,period+'-01',period+'-01',cutoff_on]
    sql="SELECT id,kind,json_extract(data,'$.fields') AS fields,json_extract(data,'$.basis') AS basis,json_extract(data,'$.approved_version') AS approved_version FROM records WHERE kind IN ('erp_people_roster_assignment','erp_people_roster_override') AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id') IN ("+','.join('?' for _ in people)+") AND json_extract(data,'$.status') IN ('approved','cancellation_pending') AND ((kind='erp_people_roster_assignment' AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=?) OR (kind='erp_people_roster_override' AND json_extract(data,'$.fields.work_date') BETWEEN ? AND ?)) ORDER BY id"
    result=[]
    for raw in db.execute(sql,args):
        value,basis=json.loads(raw['fields']),json.loads(raw['basis'])
        check_plan_basis({'kind':raw['kind'],'data':{'tenant_id':tenant,'fields':value,'basis':basis}})
        if (type(raw['approved_version']) is not int or raw['approved_version']<1 or
                basis.get('employee',{}).get('id')!=value['employee_id']):
            raise Conflict('已核准排班的人员依据待核对，请先打开原计划。')
        kind=raw['kind'].removeprefix('erp_people_roster_')
        schedule=basis.get('schedule');shift=basis.get('shift')
        if schedule:
            if schedule['data']['tenant_id']!=tenant:raise Conflict('排班依据的公司归属不一致，请核对原计划。')
            shift=schedule['data'].get('shift_snapshot')
        if shift and shift['data']['tenant_id']!=tenant:raise Conflict('班次依据的公司归属不一致，请核对原计划。')
        employee=people[value['employee_id']]['data']
        start=date.fromisoformat(value['starts_on'] if kind=='assignment' else value['work_date'])
        end=date.fromisoformat(value['ends_on'] if kind=='assignment' else value['work_date'])
        effective_start=max(start,date.fromisoformat(period+'-01'),date.fromisoformat(employee['start']))
        effective_end=min(end,date.fromisoformat(cutoff_on),date.fromisoformat(employee['end']) if employee.get('end') else date.max)
        if effective_start>effective_end:continue
        facts={'plan_id':raw['id'],'version':raw['approved_version'],'kind':kind,'employee_id':value['employee_id'],'code':value['code'],
            'starts_on':start.isoformat(),'ends_on':end.isoformat(),'effective_starts_on':effective_start.isoformat(),'effective_ends_on':effective_end.isoformat(),
            'schedule':{'id':schedule['id'],'version':schedule['version'],'name':schedule['data']['fields']['name'],'working_days':schedule['data']['fields']['working_days']} if schedule else None,
            'shift':{'id':shift['id'],'version':shift['version'],**shift['data']['fields']} if shift else None,
            'is_day_off':value.get('is_day_off') if kind=='override' else None,
            'holiday':value.get('holiday') if kind=='override' else None}
        result.append({**facts,'basis_sha256':sha256(encoded(facts).encode()).hexdigest()})
    return result
