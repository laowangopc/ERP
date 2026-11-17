"""Company-scoped attendance basis and cross-day reservation checks."""
from copy import deepcopy
from datetime import date,datetime,time,timedelta
from decimal import Decimal
from hashlib import sha256
import json
from core import people_authority as access
from core.attendance_rules import derive,expected_window,instant,iso,zone
from core.payroll_scope import time_record
from core.store import Conflict,Missing,encoded

DAY='erp_people_attendance_day'
PUNCH='erp_people_attendance_punch'


def digest(value):return sha256(encoded(value).encode()).hexdigest()


class AttendanceSources:
    def pulse(self,object_id,row,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.employee_id') AS employee FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=PUNCH or meta['tenant']!=identity['tenant_id'] or meta['employee']!=row['data']['employee_id']:
            raise Missing('打卡不属于当前公司的本员工，请重新核对原始记录。')
        pulse=self.store.get(object_id,db)
        if pulse['version']!=1 or digest({k:v for k,v in pulse['data'].items() if k!='sha256'})!=pulse['data']['sha256']:
            raise Conflict('原始打卡完整性无法核对，请保留历史并联系人事经办。')
        self.pulse_window(row,instant(pulse['data']['occurred_at']))
        return {'id':pulse['id'],**deepcopy(pulse['data'])}

    @staticmethod
    def pulse_window(row,at):
        d=row['data'];start=datetime.combine(date.fromisoformat(d['work_date']),time.min,zone(d['timezone']))
        if not start-timedelta(hours=12)<=at<=start+timedelta(hours=48):
            raise Conflict('打卡时刻超出本工作日及相邻跨夜时段，请核对工作日归属。')

    def candidates(self,row,identity,db):
        d=row['data'];start=datetime.combine(date.fromisoformat(d['work_date']),time.min,zone(d['timezone']))
        rows=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND json_extract(data,'$.occurred_at') BETWEEN ? AND ? ORDER BY json_extract(data,'$.occurred_at'),id LIMIT 257",
            (PUNCH,identity['tenant_id'],d['employee_id'],iso(start-timedelta(hours=12)),iso(start+timedelta(hours=48)))).fetchall()
        if len(rows)>256:raise Conflict('附近原始打卡超过本次核对范围，请先安排分段核对归档。')
        return [self.pulse(x['id'],row,identity,db) for x in rows]

    def time_basis(self,row,object_id,identity,db,category):
        source=time_record(self.store,object_id,identity['tenant_id'],db);d=source['data'];day=row['data']['work_date']
        if d['employee_id']!=row['data']['employee_id'] or d['category'] not in category or d['status']!='recorded' or not d['starts_on']<=day<=d['ends_on']:
            raise Conflict('关联人事事项必须是本员工、覆盖本日且已登记实际结果的对应事项。')
        review=self.p.people.time_requests.policy_evidence.inspect(source,db)
        if review.get('needs_recheck'):raise Conflict('关联事项的制度或材料待重新核对，请先打开原事项。')
        actual=[x for x in d['history'] if x['action'] in {'recorded','actual.corrected'}]
        if not actual:raise Conflict('原事项缺少实际结果依据，请先保留原记录并补齐核对。')
        last=actual[-1];occurred=last.get('occurred_on',last.get('on'))
        if not occurred or not d['ends_on']<=occurred<=self.today(row).isoformat():raise Conflict('原事项的实际结果日期待核对。')
        try:quantity=Decimal(str(d.get('actual_quantity',d.get('quantity'))))
        except (ArithmeticError,ValueError,TypeError):raise Conflict('原事项的实际数量待核对，请保留原记录。') from None
        if not quantity.is_finite() or quantity<0:raise Conflict('原事项的实际数量不正确。')
        return {'time_request_id':source['id'],'version':source['version'],'employee_id':d['employee_id'],'code':d['code'],
            'category':d['category'],'starts_on':d['starts_on'],'ends_on':d['ends_on'],'unit':d['unit'],
            'actual_quantity':str(quantity),'actual_occurred_on':occurred,'policy_ready':True}

    def preview(self,row,identity,db):
        d=row['data'];p=d['proposal'];day=date.fromisoformat(d['work_date'])
        employee=access.employee(self.store,d['employee_id'],identity['tenant_id'],db)
        plans=self.roster.plans_for(identity,d['employee_id'],db,starts=day,ends=day)
        cell=self.roster.cell(day,plans)
        employed=employee['data']['start']<=d['work_date'] and (not employee['data'].get('end') or d['work_date']<=employee['data']['end'])
        if not employed:cell={'work_date':d['work_date'],'shift':None,'source':'outside_employment','is_day_off':False,'holiday':False,'plans':[]}
        selected=[self.pulse(x,row,identity,db) for x in p['selected_ids']]
        exclusions=[{'punch':self.pulse(x['punch_id'],row,identity,db),'reason':x['reason']} for x in p['exclusions']]
        known={x['id'] for x in selected}|{x['punch']['id'] for x in exclusions}
        captured=[x['id'] for x in db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.capture_day_id')=?",(PUNCH,row['id']))]
        issues=[]
        if set(captured)-known:issues.append('unclassified_raw_punches')
        evidence=[]
        for pulse in selected+[x['punch'] for x in exclusions]:
            if pulse.get('original_id'):
                owner=self.get(pulse['capture_day_id'],identity,db)
                if owner['data']['employee_id']!=d['employee_id']:raise Conflict('原始打卡证明的员工不一致。')
                meta,_=self.files.read(owner['id'],pulse['original_id'],db)
                evidence.append({k:meta[k] for k in ('id','sha256','actor')})
        if p['absence_original_id']:
            meta,_=self.files.read(row['id'],p['absence_original_id'],db)
            evidence.append({k:meta[k] for k in ('id','sha256','actor')})
        leaves=[];windows=[]
        for link in p['leave_links']:
            source=self.time_basis(row,link['time_request_id'],identity,db,{'leave'})
            if source['unit']!='days' or Decimal(link['days'])>Decimal(source['actual_quantity']):raise Conflict('请假日份额超出已登记实际天数。')
            leaves.append({**source,**deepcopy(link)})
            if link['starts_at']:
                a,b=instant(link['starts_at']),instant(link['ends_at'])
                if cell['shift']:
                    start,end=expected_window(day,cell['shift'])
                else:start=datetime.combine(day,time.min,zone(d['timezone']));end=start+timedelta(days=1)
                if not start<=a<b<=end:raise Conflict('实际请假时段必须落在本日已核对的班次范围内。')
                windows.append({'starts_at':iso(a),'ends_at':iso(b)})
        ordered=sorted((instant(x['starts_at']),instant(x['ends_at'])) for x in windows)
        if any(b[0]<a[1] for a,b in zip(ordered,ordered[1:])):raise Conflict('本日多份请假时段重叠，请核对原事项和分配份额。')
        extra=[self.time_basis(row,x,identity,db,{'overtime','attendance_correction'}) for x in p['extra_time_ids']]
        shift=cell['shift']
        end=expected_window(day,shift)[1] if shift else datetime.combine(day+timedelta(days=1),time.min,zone(d['timezone']))
        closed=self.now()>=end
        metrics=derive(day,cell,selected,break_mode=p['break_mode'],leave_days=str(sum((Decimal(x['days']) for x in leaves),Decimal(0))),leave_windows=windows,closed=closed)
        issues+=metrics['issues']
        if shift and shift['data']['fields']['timezone']!=d['timezone']:issues.append('timezone_mismatch')
        if not closed:issues.append('work_day_not_closed')
        disposition=p['disposition']
        if disposition=='confirmed_absence':
            if not p['absence_original_id']:issues.append('absence_proof_required')
            if cell['holiday'] or cell['is_day_off']:issues.append('absence_non_working_day')
            issues=[x for x in issues if x!='missing_punches']
            metrics['status']='confirmed_absence'
        if disposition in {'unverifiable','not_applicable'}:
            issues=[x for x in issues if x in {'unclassified_raw_punches','work_day_not_closed'}]
            metrics={k:None if k in {'worked_seconds','worked_minutes','short_seconds','candidate_overtime_seconds','late_minutes','early_leave_minutes'} else v for k,v in metrics.items()}
            metrics['status']=disposition
        if metrics['short_seconds'] and len(p['shortfall_reason'])<2:issues.append('shortfall_explanation_required')
        metrics['issues']=sorted(set(issues))
        basis={'employee_id':d['employee_id'],'employed_on_day':employed,'work_date':d['work_date'],'timezone':d['timezone'],
            'roster':cell,'punches':selected,'exclusions':exclusions,'captured_ids':sorted(captured),
            'leave_links':leaves,'extra_time':extra,'evidence':evidence,'proposal':deepcopy(p),'closed':closed}
        return {'basis':basis,'basis_sha256':digest(basis),'metrics':metrics,'employee':access.public_employee(employee),
            'usable':not issues and disposition not in {'unverifiable','not_applicable'}}

    def reservation(self,row,identity,db,preview):
        """Approved facts remain reserved while a correction waits for review."""
        d=row['data'];selected=set(d['proposal']['selected_ids']);used={}
        leave_ids={x['time_request_id'] for x in d['proposal']['leave_links']}
        if not selected and not leave_ids:return
        clauses=[];args=[DAY,row['id'],identity['tenant_id'],d['employee_id']]
        for path,pending in [('$.approved.proposal',False),('$.proposal',True)]:
            for field,ids,expression in [('selected_ids',selected,'j.value'),('leave_links',leave_ids,"json_extract(j.value,'$.time_request_id')")]:
                if not ids:continue
                exists="EXISTS(SELECT 1 FROM json_each(records.data,'"+path+'.'+field+"') AS j WHERE "+expression+' IN ('+','.join('?' for _ in ids)+'))'
                clauses.append("(json_extract(data,'$.status')='pending' AND "+exists+')' if pending else exists)
                args.extend(sorted(ids))
        rows=db.execute("SELECT id,json_extract(data,'$.approved.proposal') AS approved,json_extract(data,'$.proposal') AS proposal,json_extract(data,'$.status') AS status FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.employee_id')=? AND ("+' OR '.join(clauses)+')',args)
        for raw in rows:
            proposals=[json.loads(raw['approved'])] if raw['approved'] else []
            if raw['status']=='pending':proposals.append(json.loads(raw['proposal']))
            max_per_source={}
            for p in proposals:
                if selected&set(p['selected_ids']):raise Conflict('原始打卡已计入其他工作日或待审批日，请先更正原归属。')
                for link in p['leave_links']:
                    source=link['time_request_id'];max_per_source[source]=max(max_per_source.get(source,Decimal(0)),Decimal(link['days']))
            for source,amount in max_per_source.items():used[source]=used.get(source,Decimal(0))+amount
        for link in preview['basis']['leave_links']:
            if used.get(link['time_request_id'],Decimal(0))+Decimal(link['days'])>Decimal(link['actual_quantity']):
                raise Conflict('同一请假事项的实际天数已被其他核准日或待审批日占用，请先核对原日记录。')
