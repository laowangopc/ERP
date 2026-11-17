"""Retained salary approvals, date-effective replacements and calculation bases."""
from calendar import monthrange
from copy import deepcopy
from datetime import date,timedelta
from hashlib import sha256
from core import people_authority as access
from core import compensation_rules as rules
from core.store import Conflict,Missing,Store,encoded

PREFIX='erp_compensation_'
STATES={'draft','returned','pending','approved','deactivation_pending','inactive','cancelled'}


def digest(value):return sha256(encoded(value).encode()).hexdigest()


def month(period):
    y,m=map(int,period.split('-'));return date(y,m,1),date(y,m,monthrange(y,m)[1])


class CompensationSources:
    def _require_compensation_shape(self,row,*,approved=False):
        data=row.get('data') if isinstance(row,dict) else None
        required=('tenant_id','fields','basis','status','originals','history','replaces_id','fact_editors','created_by')
        if not isinstance(data,dict) or not isinstance(row.get('kind'),str) or not row['kind'].startswith(PREFIX) or any(key not in data for key in required):
            raise Conflict('历史薪资记录缺少员工、状态、版本、原件或修改历史快照，请保留原记录并核对。')
        if data['status'] not in STATES or not isinstance(data['fields'],dict) or not isinstance(data['basis'],dict) or not isinstance(data['originals'],list) or not isinstance(data['history'],list) or not isinstance(data['fact_editors'],list) or not isinstance(data['created_by'],dict):
            raise Conflict('历史薪资记录状态或版本结构无法确认，请保留原记录并核对。')
        if approved or data.get('approved') is not None:
            seal=data.get('approved')
            if (not isinstance(seal,dict) or seal.get('record_id')!=row['id'] or seal.get('kind')!=row['kind']
                    or seal.get('tenant_id')!=data['tenant_id'] or not isinstance(seal.get('fields'),dict)
                    or not isinstance(seal.get('basis'),dict) or not isinstance(seal.get('proofs'),list)
                    or any(not isinstance(proof,dict) or not proof.get('id') for proof in seal.get('proofs') or [])
                    or not isinstance(seal.get('actor'),dict) or not isinstance(seal.get('sha256'),str)):
                raise Conflict('原核准薪资记录缺少完整审批、原件或版本封存，请保留原记录。')
        return data

    def approved(self,row):
        d=self._require_compensation_shape(row,approved=True);value=d.get('approved')
        if (not value or value['record_id']!=row['id'] or value['kind']!=row['kind'] or value['tenant_id']!=d['tenant_id'] or
            value['fields']!=d['fields'] or value['basis']!=d['basis'] or value['calculated']!=d['calculated'] or value['replaces_id']!=d['replaces_id'] or value['sha256']!=digest({k:v for k,v in value.items() if k!='sha256'})):
            raise Conflict('核准方案与原依据不一致，请保留原记录并重新核对。')
        return value

    def pin(self,object_id,kind,identity,db,version=None,*,new_use=True):
        row=self.get(object_id,kind,identity,db);approved=self.approved(row)
        allowed={'approved'} if new_use else {'approved','deactivation_pending','inactive'}
        if row['data']['status'] not in allowed or version is not None and approved['version']!=version:
            raise Conflict('所选薪资方案或税规则已变化、停用或待核对，请重新选择。')
        if self.proofs(row,db)!=approved['proofs']:raise Conflict('原核准依据的内容或归属待核对，请先保留原记录。')
        return {'id':row['id'],'kind':row['kind'],'approved':deepcopy(approved)}

    def ancestors(self,row,identity,db):
        self._require_compensation_shape(row);result=set();d=row['data'];parent=d.get('replaces_id');kind=row['kind'].removeprefix(PREFIX)
        while parent:
            if parent in result or len(result)>=100:raise Conflict('原方案的更正关系待核对，请先安排归档。')
            prior=self.get(parent,kind,identity,db)
            if kind in {'assignment','calculation'} and prior['data']['fields']['employee_id']!=d['fields']['employee_id']:
                raise Conflict('更正关系中的员工不一致，请保留原记录。')
            self.approved(prior);result.add(parent);parent=prior['data'].get('replaces_id')
        return result

    def current_assignment(self,employee_id,day,identity,db):
        rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=? AND json_type(data,'$.approved')='object' ORDER BY id LIMIT 101",(PREFIX+'assignment',identity['tenant_id'],employee_id,day.isoformat(),day.isoformat()))]
        if len(rows)>100:raise Conflict('本日薪资更正版本较多，请先安排完整归档。')
        shadowed=set()
        # Even an inactivated approved replacement shadows its ancestor: a
        # withdrawal must not silently resurrect a superseded salary.
        for row in rows:shadowed|=self.ancestors(row,identity,db)
        active=[r for r in rows if r['id'] not in shadowed and r['data']['status'] in {'approved','deactivation_pending'}]
        if len(active)!=1:raise Conflict('该员工本日薪资方案存在缺口或重叠，请先核对生效日期和更正关系。')
        approved=self.approved(active[0])
        if approved['actor']['username'] in access.subject_actors(db,employee_id):raise Conflict('薪资核准账号与本员工存在本人关系，请由其他薪资审批人重新核对。')
        return active[0]

    def reservation(self,row,identity,db):
        kind=row['kind'].removeprefix(PREFIX);f=row['data']['fields']
        if kind=='calculation':
            from core.compensation_receipt_basis import reserve_event
            reserve_event(self,row,identity,db)
        if kind=='tax_rule' and row['data'].get('replaces_id'):
            sibling=db.execute("SELECT 1 FROM records WHERE kind=? AND id<>? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.replaces_id')=? AND (json_extract(data,'$.status')='pending' OR json_type(data,'$.approved')='object') AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=? LIMIT 1",(row['kind'],row['id'],identity['tenant_id'],row['data']['replaces_id'],f['ends_on'],f['starts_on'])).fetchone()
            if sibling:raise Conflict('原税规则已有覆盖同期间的更正，请从当前版本继续更正，不能并行覆盖。')
        if kind not in {'assignment','calculation'}:return
        allowed=self.ancestors(row,identity,db);args=[row['kind'],identity['tenant_id'],f['employee_id'],row['id']]
        where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND id<>? AND json_extract(data,'$.status') IN ('pending','approved','deactivation_pending')"
        if kind=='assignment':where+=" AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=?";args.extend((f['ends_on'],f['starts_on']))
        else:where+=" AND json_extract(data,'$.fields.period')=?";args.append(f['period'])
        for raw in db.execute('SELECT * FROM records WHERE '+where,args):
            other=Store.row(raw)
            if other['id'] in allowed:continue
            # Prior ancestors can remain approved outside a later replacement's
            # dates; skip those already shadowed by the proposed parent chain.
            if row['id'] in self.ancestors(other,identity,db):continue
            if kind=='assignment' and other['data'].get('approved'):
                overlaps_start=max(date.fromisoformat(f['starts_on']),date.fromisoformat(other['data']['fields']['starts_on']))
                overlaps_end=min(date.fromisoformat(f['ends_on']),date.fromisoformat(other['data']['fields']['ends_on']))
                day=overlaps_start;covered=True
                while day<=overlaps_end:
                    try:current=self.current_assignment(f['employee_id'],day,identity,db)
                    except Conflict:covered=False;break
                    if current['id'] not in allowed:covered=False;break
                    day+=timedelta(days=1)
                if covered:continue
            raise Conflict('本员工已有重叠的核准或待核准方案，请从当前原方案创建更正。')

    def proofs(self,row,db):
        result=[];files=self.evidence(row['kind'].removeprefix(PREFIX))
        for object_id in row['data']['originals']:
            meta,_=files.read(row['id'],object_id,db)
            result.append({k:deepcopy(meta[k]) for k in ('id','filename','sha256','size','actor','employee_visible')})
        return result

    def basis(self,kind,f,identity,db,*,frozen_structure=None):
        if kind not in {'assignment','calculation'}:return {}
        employee=access.employee(self.store,f['employee_id'],identity['tenant_id'],db);d=employee['data']
        result={'employee':access.public_employee(employee),'employee_id':employee['id'],'employment_start':d['start'],'employment_end':d.get('end')}
        if kind=='assignment':
            if f['starts_on']<d['start'] or d.get('end') and f['ends_on']>d['end']:raise Conflict('薪资方案超出已登记任职期间，请先核对入离职日期。')
            structure=frozen_structure or self.pin(f['structure_id'],'structure',identity,db,f['structure_version'])
            expected={x['code'] for x in structure['approved']['fields']['components']}
            if expected!={x['component_code'] for x in f['values']}:raise Conflict('请逐项填写所选工资结构的全部金额，不增加或省略项目。')
            result['structure']=structure
        return result

    def calculation(self,row,inputs,identity,db):
        f=row['data']['fields'];start,end=month(f['period'])
        provisional=end>self.today()
        person=access.employee(self.store,f['employee_id'],identity['tenant_id'],db);p=person['data']
        begin=max(start,date.fromisoformat(p['start']));finish=min(end,date.fromisoformat(p['end'])) if p.get('end') else end
        if begin>finish:raise Conflict('任职期间与本工资月份不相交，请核对原档案。')
        selected=sorted(inputs['segments'],key=lambda x:x['starts_on']);cursor=begin;lines=[];sources=[];factor_total=rules.amount(0)
        for index,segment in enumerate(selected):
            a,b=date.fromisoformat(segment['starts_on']),date.fromisoformat(segment['ends_on'])
            if a!=cursor or b<a or b>finish:raise Conflict('薪资分段必须完整覆盖本月任职期间，不能留空或重复。')
            plan=self.get(segment['assignment_id'],'assignment',identity,db);approved=self.approved(plan);pf=approved['fields']
            if pf['employee_id']!=f['employee_id'] or approved['version']!=segment['approved_version']:raise Conflict('分段所选员工方案或核准版本不一致，请刷新后核对。')
            day=a
            while day<=b:
                if self.current_assignment(f['employee_id'],day,identity,db)['id']!=plan['id']:raise Conflict('分段中已有新的生效方案，请按实际变化拆分并重新核对。')
                day+=timedelta(days=1)
            original_structure=approved['basis']['structure'];structure=self.get(original_structure['id'],'structure',identity,db)
            if self.approved(structure)!=original_structure['approved']:raise Conflict('原员工方案采用的工资结构依据不一致。')
            if self.proofs(plan,db)!=approved['proofs'] or self.proofs(structure,db)!=original_structure['approved']['proofs']:raise Conflict('员工方案或工资结构的原件依据待核对。')
            components=original_structure['approved']['fields']['components'];values={x['component_code']:x['unit_amount'] for x in pf['values']}
            quantities={x['component_code']:x['value'] for x in segment['quantities']};expected={x['code'] for x in components if x['basis']=='quantity_rate'}
            if set(quantities)!=expected:raise Conflict('请对每个计量项目明确填写数量，零数量也须登记。')
            factor_total+=rules.amount(segment['fixed_factor']);performance=None
            if any(x['basis']=='performance_grade' for x in components):
                if not segment['performance_id']:raise Conflict('绩效计薪项目必须关联本员工已经独立发布且当前依据一致的绩效结果。')
                performance=self.performance_source(str(segment['performance_id']),f['employee_id'],end,identity,db)
            elif segment['performance_id']:raise Conflict('本结构没有绩效计薪项目，请移除无关的绩效关联。')
            for component in components:
                code=component['code'];unit=rules.amount(values[code])
                if component['basis']=='quantity_rate':quantity=rules.amount(quantities[code]);multiple=rules.amount(1)
                else:
                    quantity=rules.amount(segment['fixed_factor']);multiple=rules.amount(1)
                    if component['basis']=='performance_grade':
                        match=next((x for x in component['grade_factors'] if x['grade']==performance['grade']),None)
                        if not match:raise Conflict('已发布绩效等级没有对应的核准计薪系数，请先更正工资结构及员工方案。')
                        multiple=rules.amount(match['factor'])
                value=rules.money(unit*quantity*multiple)
                if value>=rules.amount('1000000000000'):raise Conflict('工资项目金额超过单项容量，请核对单位和数量。')
                lines.append({'segment':index+1,'component_code':code,'name':component['name'],'category':component['category'],'tax_treatment':component['tax_treatment'],
                    'unit':component['unit'],'unit_amount':str(unit),'quantity':str(quantity),'multiplier':str(multiple),'amount':str(value),
                    'assignment_id':plan['id'],'assignment_approved_version':approved['version'],'starts_on':a.isoformat(),'ends_on':b.isoformat(),'basis':segment['proration_reference']})
            sources.append({'assignment_id':plan['id'],'approved_sha256':approved['sha256'],'approved_version':approved['version'],
                'structure_id':structure['id'],'structure_sha256':original_structure['approved']['sha256'],'performance':performance,'segment':deepcopy(segment)})
            cursor=b+timedelta(days=1)
        if cursor!=finish+timedelta(days=1) or factor_total>1:raise Conflict('分段未完整覆盖或月薪折算系数合计超过一，请核对依据。')
        event=inputs.get('income_event');tax_day=date.fromisoformat(event['on']) if event else end
        tax_pin=self.pin(inputs['tax_rule_id'],'tax_rule',identity,db,inputs['tax_rule_version']);tax=tax_pin['approved']['fields']
        if not tax['starts_on']<=tax_day.isoformat()<=tax['ends_on']:raise Conflict('所选税规则不覆盖本次核对日期，请核对预计实际日期和有效税规则。')
        replacements=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_type(data,'$.approved')='object' AND json_extract(data,'$.fields.starts_on')<=? AND json_extract(data,'$.fields.ends_on')>=?",(PREFIX+'tax_rule',identity['tenant_id'],tax_day.isoformat(),tax_day.isoformat()))]
        for replacement in replacements:
            if tax_pin['id'] in self.ancestors(replacement,identity,db):raise Conflict('已有覆盖本月的新税规则核准版本，请选择当前版本，不能自动恢复旧规则。')
        original=self.evidence('calculation').read(row['id'],inputs['basis_original_id'],db)[0]
        summary=rules.totals(lines)
        if any(rules.amount(v)>=rules.amount('1000000000000') for v in summary.values()):raise Conflict('单人薪资汇总超过容量，请核对项目、单位和数量。')
        exempt=sum((rules.amount(x['amount']) for x in lines if x['tax_treatment']=='exempt_earning'),rules.amount(0))
        eligible=sum((rules.amount(x['amount']) for x in lines if x['tax_treatment']=='eligible_deduction'),rules.amount(0))
        from core.compensation_receipt_basis import pin as receipt_pin
        prior_receipts=receipt_pin(self,row,inputs,identity,db)
        if tax['method']=='resident_wage_cumulative':
            if inputs['certificate'] is None or inputs['manual_withholding'] is not None:raise Conflict('累计预扣须填写完整核对数据，不同时填写人工税额。')
            withholding=rules.cumulative_withholding(summary['gross'],exempt,eligible,inputs['certificate'],tax['bands']);tax_amount=withholding['current_withholding']
        else:
            if inputs['manual_withholding'] is None or inputs['certificate'] is not None:raise Conflict('人工核对口径须填写有依据的本期税额，不套用累计公式。')
            tax_amount=str(rules.money(inputs['manual_withholding']));withholding={'current_withholding':tax_amount,'method':'manual_verified','filing_executed':False}
        lines.append({'segment':0,'component_code':'__WITHHOLDING__','name':'本期个人所得税预扣核对','category':'deduction','tax_treatment':'post_tax_deduction','amount':tax_amount,'basis':inputs['verification_reference']})
        summary=rules.totals(lines)
        basis={'employee_id':f['employee_id'],'period':f['period'],'provisional':provisional,'employment':{'starts_on':begin.isoformat(),'ends_on':finish.isoformat()},'segments':sources,
            'tax_rule':tax_pin,'certificate_original':{k:original[k] for k in ('id','sha256','actor')},'inputs':deepcopy(inputs)}
        # Legacy stored inputs are read as-is: no new keys or date defaults are
        # injected into their previously approved canonical calculation.
        if event:
            basis.update(income_event=deepcopy(event),tax_period=tax_day.isoformat()[:7],prior_income_mode='manual_tax' if tax['method']=='manual_verified' else inputs.get('prior_basis','manual_certificate'))
        if prior_receipts is not None:basis['prior_receipts']=prior_receipts
        return {'lines':lines,'totals':summary,'withholding':withholding,'basis':basis,'provisional':provisional,'source_sha256':digest(basis)}

    def performance_source(self,object_id,employee_id,end,identity,db):
        service=self.office.performance;row=service.get(object_id,'erp_people_performance_case',identity,db)
        if row['data']['employee_id']!=employee_id:raise Missing('绩效结果不属于本工资员工。')
        check=service.published_ready(row,identity,db)
        if not check['published_ready'] or check['cycle']['data']['fields']['ends_on']>end.isoformat():raise Conflict('绩效结果尚未发布、待更正或周期晚于工资月份，请重新核对。')
        published=row['data']['published']
        c=check['cycle']['data']['fields']
        return {'performance_id':row['id'],'approved_version':published['version'],'grade':published['final_grade'],'overall':published['score']['overall'],'published_sha256':published['sha256'],
            'cycle_name':c['name'],'cycle_starts_on':c['starts_on'],'cycle_ends_on':c['ends_on']}
