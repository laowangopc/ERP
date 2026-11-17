"""Personal actual-income evidence and explicit current-employer coverage.

All helpers use the caller's people transaction. Accounting sees only bounded
payment capacity reservations, never the private employee/original payload.
"""
from copy import deepcopy
from datetime import date,timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
from core import people_authority as access
from core.attached_store import AttachedStore
from core.erp_business.payables import invoice_key
from core.erp_business.payroll_sources import native_values,approved_public,posting,RELEASE_KIND
from core.erp_business.repository import PREFIX as ERP,timestamp
from core.payroll_receipt_rules import totals,checked
from core.store import Conflict,Missing,Store,encoded

PREFIX='erp_payroll_receipt_'
LINK='erp_payroll_receipt_allocation'
ACTIVE={'pending','approved','void_pending'}
STATES={'draft','pending','approved','returned','void_pending','voided','cancelled'}


def digest(value):return sha256(encoded(value).encode()).hexdigest()


def financial_capacity(unit,payment_id,remaining):
    _people,native=unit.payroll_people()
    rows=unit.db.execute('SELECT json_extract(data,\'$.reserved_net\') AS amount FROM '+native.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.payment_id')=?",(LINK,unit.tenant,payment_id)).fetchall()
    used=sum((Decimal(x['amount']) for x in rows),Decimal('0'))
    if used>Decimal(str(remaining)):
        raise Conflict('本付款已有待核准或已确认的个人工资发生记录。请先更正或核准作废相应个人记录，再办理超出未分配余额的收回或冲销；原历史继续保留。')


def guard_batch(row,db):
    if db.execute("SELECT 1 FROM records WHERE kind=? AND json_extract(data,'$.batch_id')=? AND (CAST(json_extract(data,'$.reserved_net') AS REAL)>0 OR json_extract(data,'$.active')=1) LIMIT 1",(LINK,row['id'])).fetchone():
        raise Conflict('原工资批次已有待核准或已确认的个人实际发生，请先更正或核准作废个人记录，再处理原工资批次。')


class PayrollReceiptSources:
    def _require_receipt_shape(self,row,*,approved=False):
        data=row.get('data') if isinstance(row,dict) else None
        required=('tenant_id','fields','status','originals','history','root_id','replaces_id','fact_editors','created_by')
        if not isinstance(data,dict) or not isinstance(row.get('kind'),str) or not row['kind'].startswith(PREFIX) or any(key not in data for key in required):
            raise Conflict('历史工资累计记录缺少员工、状态、版本、原件或修改历史快照，请保留原记录并核对。')
        if data['status'] not in STATES or not isinstance(data['fields'],dict) or not isinstance(data['originals'],list) or not isinstance(data['history'],list) or not isinstance(data['fact_editors'],list) or not isinstance(data['created_by'],dict):
            raise Conflict('历史工资累计记录状态或版本结构无法确认，请保留原记录并核对。')
        if approved or data.get('approved') is not None:
            seal=data.get('approved')
            if (not isinstance(seal,dict) or seal.get('record_id')!=row['id'] or seal.get('kind')!=row['kind']
                    or seal.get('tenant_id')!=data['tenant_id'] or not isinstance(seal.get('fields'),dict)
                    or not isinstance(seal.get('source'),dict) or not isinstance(seal.get('proofs'),list)
                    or any(not isinstance(proof,dict) or not proof.get('id') for proof in seal.get('proofs') or [])
                    or seal.get('root_id')!=data['root_id'] or seal.get('replaces_id')!=data['replaces_id']
                    or not isinstance(seal.get('actor'),dict) or not isinstance(seal.get('sha256'),str)):
                raise Conflict('原核准工资累计记录缺少完整审批、原件或版本封存，请保留原记录。')
        return data
    def get(self,object_id,kind,identity,db):
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=PREFIX+kind or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司可查看的工资累计记录。')
        return self.store.get(object_id,db)

    def approved(self,row):
        d=self._require_receipt_shape(row,approved=True);value=d.get('approved')
        if not value or value['record_id']!=row['id'] or value['tenant_id']!=d['tenant_id'] or value['kind']!=row['kind'] or any(value[k]!=d[k] for k in ('fields','source','replaces_id','root_id')) or value['sha256']!=digest({k:v for k,v in value.items() if k!='sha256'}):
            raise Conflict('原核准内容与累计记录不一致，请保留原记录并联系薪资经办核对。')
        return value

    def ancestors(self,row,identity,db):
        self._require_receipt_shape(row);d=row['data'];parent=d['replaces_id'];result=set();kind=row['kind'].removeprefix(PREFIX)
        while parent:
            if parent in result or len(result)>=100:raise Conflict('累计记录更正链较长或不一致，请先安排完整归档。')
            prior=self.get(parent,kind,identity,db);p=prior['data'];self.approved(prior)
            if p['root_id']!=d['root_id'] or any(p['fields'][k]!=d['fields'][k] for k in ('employee_id','tax_year')):raise Conflict('更正保留原员工、年度及原记录关系。')
            result.add(parent);parent=p['replaces_id']
        if not result and d['root_id']!=row['id']:raise Conflict('原累计记录身份不一致，请先核对原版本。')
        return result

    def rows(self,kind,employee_id,year,identity,db):
        rows=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.fields.tax_year')=? ORDER BY rowid LIMIT 2001",(PREFIX+kind,identity['tenant_id'],employee_id,year))]
        if len(rows)>2000:raise Conflict('该员工年度核对版本较多，请先安排完整归档。')
        return rows

    def effective(self,kind,employee_id,year,identity,db):
        return self.effective_rows(self.rows(kind,employee_id,year,identity,db),identity,db)

    def effective_rows(self,rows,identity,db):
        approved=[x for x in rows if x['data'].get('approved')];shadowed=set()
        for row in approved:self.approved(row);shadowed|=self.ancestors(row,identity,db)
        # A voided approved replacement still shadows old facts. It must never
        # resurrect an opening or income amount withdrawn by an explicit action.
        result=[x for x in approved if x['id'] not in shadowed and x['data']['status'] in {'approved','void_pending'}]
        roots=[x['data']['root_id'] for x in result]
        if len(roots)!=len(set(roots)):raise Conflict('原发生记录存在并行有效更正，请先保留历史并核对唯一当前版本。')
        return result

    def profile(self,object_id,employee_id,year,identity,db,*,current=True):
        row=self.get(object_id,'opening',identity,db);self.approved(row);f=row['data']['fields']
        if f['employee_id']!=employee_id or f['tax_year']!=year:raise Missing('所选期初不属于本员工或本年度。')
        if current:
            active=self.effective('opening',employee_id,year,identity,db)
            if len(active)!=1 or active[0]['id']!=row['id'] or row['data']['status']!='approved':raise Conflict('请采用本员工本年度唯一当前核准期初；作废核对期间不新增采用，作废后不自动恢复旧期初。')
        if self.proofs(row,db)!=self.approved(row)['proofs']:raise Conflict('原期初依据的内容或归属待重新核对。')
        return row

    def proofs(self,row,db):
        result=[];files=self.files[row['kind'].removeprefix(PREFIX)]
        for ref in row['data']['originals']:
            meta,_=files.read(row['id'],ref,db);result.append({k:deepcopy(meta[k]) for k in ('id','filename','sha256','size','actor','employee_visible')})
        return result

    def finance_get(self,attached,object_id,kind,tenant):
        meta=attached.db.execute('SELECT kind,json_extract(data,\'$.tenant_id\') AS tenant FROM '+attached.alias+'.records WHERE id=?',(object_id,)).fetchone()
        if not meta or meta['kind']!=ERP+kind or meta['tenant']!=tenant:raise Missing('未找到当前公司可采用的原工资财务记录。')
        return attached.get(object_id)

    def payment(self,fields,identity,db):
        erp=AttachedStore(db,self.o.office.erp.store);payment=self.finance_get(erp,fields['payment_id'],'payroll_settlement',identity['tenant_id']);d=payment['data']
        if payment['version']!=fields['payment_version'] or d['status']!='posted' or d['direction']!='pay' or d['liability']!='salary':raise Conflict('请选择当前已登记实际结果的工资净额付款；待缴款、收回或未完成付款不能作为个人到账来源。')
        accrual=self.finance_get(erp,d['accrual_id'],'payroll_accrual',identity['tenant_id']);a=accrual['data']
        if a['status']!='posted':raise Conflict('原工资费用入账已变化，请先核对原凭证。')
        release=self.o.release(a['release_id'],identity,db);rd=release['data'];approved_public(release)
        if rd['status']!='approved' or rd['batch_id']!=fields['batch_id'] or rd['batch_version']!=fields['batch_version'] or rd['summary_sha256']!=a['release_summary_sha256']:
            raise Conflict('实际付款、核准汇总与所选原工资批次不一致，请重新选择。')
        binding=posting(db,release['id'])
        if not binding or not binding['data']['active'] or binding['data']['document_id']!=accrual['id']:raise Conflict('原工资与总账关联待核对，不能单独确认个人发生。')
        for document in (payment,accrual):
            journal=self.finance_get(erp,document['data']['journal_id'],'journal',identity['tenant_id'])
            if journal['data'].get('source_id')!=document['id'] or journal['data'].get('status')!='posted':raise Conflict('原工资付款或费用凭证与原单不一致，请先由财务核对。')
        refunds=[Store.row(x) for x in db.execute('SELECT * FROM '+erp.alias+".records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.refund_of')=? AND json_extract(data,'$.status') IN ('pending','approved','posted') LIMIT 1001",(ERP+'payroll_settlement',identity['tenant_id'],payment['id']))]
        if len(refunds)>1000:raise Conflict('本付款收回记录较多，请先安排完整归档。')
        remaining=Decimal(d['total'])-sum((Decimal(x['data']['total']) for x in refunds),Decimal('0'))
        result={'payment_id':payment['id'],'payment_version':payment['version'],'payment_code':d['code'],'accounting_posted_on':d['posting_date'],'personal_income_on':fields['paid_on'],
            'bank_reference':d['bank_reference'],'accrual_id':accrual['id'],'accrual_version':accrual['version'],'journal_id':d['journal_id'],
            'release_id':release['id'],'release_summary_sha256':rd['summary_sha256'],'payment_sha256':digest(payment),'correction_of':d.get('correction_of')}
        writers={d.get('business_owner'),(d.get('created_by') or {}).get('username'),(d.get('submitted_by') or {}).get('username'),(d.get('registered_by') or {}).get('username'),*d.get('fact_editors',[])}
        result['fact_contributors']=sorted(x for x in writers if isinstance(x,str))
        return result,remaining

    def income_capacity(self,row,identity,db,remaining,person):
        f=row['data']['fields']
        same=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.fields.batch_id')=? ORDER BY rowid LIMIT 2001",(PREFIX+'income',identity['tenant_id'],f['employee_id'],f['batch_id']))]
        if len(same)>2000:raise Conflict('原工资批次跨年度个人核对版本较多，请先安排完整归档。')
        current=self.effective_rows(same,identity,db)
        candidates=[*current,*[x for x in same if x['data']['status']=='pending'],row]
        # Reserve the larger approved/pending amount per retained family. A
        # downward correction keeps the old reservation until independently
        # approved; an upward correction reserves its additional amount now.
        family={}
        for item in candidates:
            data=item['data'];values=data['fields']
            if values['batch_id']!=f['batch_id']:continue
            key=data['root_id'];group=family.setdefault(key,{'income':Decimal('0'),'deductions':Decimal('0'),'net_paid':Decimal('0'),'withheld':Decimal('0'),'exempt':Decimal('0')})
            for name in group:
                value=values['amounts'][name] if name in {'income','withheld','exempt'} else values[name]
                group[name]=max(group[name],Decimal(value))
        sums={k:sum((x[k] for x in family.values()),Decimal('0')) for k in ('income','deductions','net_paid','withheld','exempt')}
        limits={'income':person['gross'],'deductions':person['deductions'],'net_paid':person['net']}
        if any(sums[k]>Decimal(v) for k,v in limits.items()):raise Conflict('该员工已确认或待核准发生加上本次超过原工资收入、扣款或净额，请先核对原记录。')
        origin=person.get('compensation')
        if origin and sums['withheld']>Decimal(origin['withholding']):raise Conflict('个人已预扣发生超过原核准工资的个税，请先按原工资流程核对更正。')
        if origin and sums['exempt']>Decimal(person['exempt']):raise Conflict('个人免税发生超过原核准工资的对应收入，请先核对原工资及核对材料。')
        actual={x['data']['root_id']:x['data']['fields'] for x in current if x['data']['fields']['batch_id']==f['batch_id']}
        actual[row['data']['root_id']]=f
        final={key:sum((Decimal(x['amounts'][key] if key in {'income','exempt','withheld'} else x[key]) for x in actual.values()),Decimal('0')) for key in sums}
        # Reservation maxima hold old amounts until a correction is approved.
        # Full-payment reconciliation must instead validate the proposed final
        # facts, so a downward correction cannot pass solely on the old value.
        if final['net_paid']==Decimal(person['net']) and any(final[k]!=Decimal(person[bound]) for k,bound in (('income','gross'),('deductions','deductions'))):
            raise Conflict('本员工净额已全部分配，但收入或扣款仍不一致，请先逐笔核对原回单和工资表。')
        if origin and final['net_paid']==Decimal(person['net']) and (final['withheld']!=Decimal(origin['withholding']) or final['exempt']!=Decimal(person['exempt'])):raise Conflict('本员工净额已全部分配，但已预扣或免税金额尚未与原核准工资一致，请逐笔核对。')
        if f.get('settlement_mode','bank')=='zero_net':
            from core.payroll_zero_net import check_person
            check_person(f,person)
            return
        others=db.execute("SELECT json_extract(data,'$.reserved_net') AS amount FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.payment_id')=? AND json_extract(data,'$.root_id')<>?",(LINK,identity['tenant_id'],f['payment_id'],row['data']['root_id'])).fetchall()
        own=[x['data']['fields'] for x in candidates if x['data']['root_id']==row['data']['root_id'] and x['data']['fields']['payment_id']==f['payment_id']]
        reserved=max(Decimal(x['net_paid']) for x in own)
        if sum((Decimal(x['amount']) for x in others),Decimal('0'))+reserved>remaining:raise Conflict('个人发生分配加上其他待核准或已确认金额超过该原付款的未收回余额，请核对分配或原收回记录。')

    def source(self,row,identity,db):
        d=row['data'];f=d['fields'];kind=row['kind'].removeprefix(PREFIX)
        access.employee(self.store,f['employee_id'],identity['tenant_id'],db)
        proof=self.proofs(row,db)
        if not proof:raise Conflict('请先上传本记录的原始核对依据，不把缺少材料当作零发生。')
        if kind=='opening':
            if date.fromisoformat(f['managed_from'])>self.today():raise Conflict('接续日期尚未到达，可保留草稿，不能确认未来期初事实。')
            checked(f['opening']);basis={'scope':'this_employer_only','managed_from':f['managed_from'],'opening':f['opening']}
        else:
            opening=self.profile(f['opening_id'],f['employee_id'],f['tax_year'],identity,db,current=not bool(d.get('approved')))
            of=opening['data']['fields'];root=opening['data']['root_id']
            if kind=='income':
                if not of['managed_from']<=f['paid_on']<=self.today().isoformat():raise Conflict('个人实际日期须在本期初接续后且不能晚于今天。')
                zero_net=f.get('settlement_mode','bank')=='zero_net'
                if zero_net:
                    from core.payroll_zero_net import financial_source
                    payment,remaining=financial_source(self,f,identity,db)
                else:payment,remaining=self.payment(f,identity,db)
                from core import payroll_scope
                owned_batch=self.o.native.get(f['batch_id'],db)
                if payroll_scope.company(owned_batch,db)!=identity['tenant_id']:raise Missing('原工资批次公司归属待核对。')
                if d.get('approved'):
                    # A confirmed actual payment keeps its archived salary
                    # facts. Later roster/name/personnel changes must not turn
                    # those historical cash facts into newly computed wages.
                    batch=owned_batch;payroll_scope.retained_scope(self.store,batch,identity['tenant_id'],db)
                    if batch['version']!=f['batch_version'] or batch['data']['status']!='archived':raise Conflict('原归档工资批次已变化，请保留原个人发生并核对更正。')
                else:_values,batch,_originals=native_values(self.o.native,f['batch_id'],f['batch_version'],db,tenant=identity['tenant_id'])
                item=batch['data']['employees'].get(f['employee_id'])
                if not item or not item['included']:raise Conflict('个人发生须对应原批次已纳入的员工。')
                if d.get('approved'):
                    frozen=d['approved']['source']['basis']['batch']
                    if digest(item)!=frozen['employee_input_sha256'] or digest(batch)!=frozen['archived_sha256']:raise Conflict('原归档工资内容与已核准发生不一致，请保留原记录。')
                    statement=batch['data']['statements'].get(f['employee_id'])
                    if not statement or any(self.o.native.original_problem(batch['id'],x,db) for x in [*item['lines'],statement]):raise Conflict('原个人工资或独立结算表依据待核对，请保留原记录。')
                person={**self.o.native.input_totals({f['employee_id']:item}),'compensation':item.get('compensation')}
                if person['compensation']:
                    compensation=self.o.office.compensation
                    pinned=compensation.approved(compensation.get(person['compensation']['calculation_id'],'calculation',identity,db))
                    if pinned['sha256']!=person['compensation']['approved_sha256']:raise Conflict('原核准工资测算封存内容不一致。')
                    calculated=pinned['calculated']
                    person['exempt']=format(sum((Decimal(x['amount']) for x in calculated['lines'] if x['tax_treatment']=='exempt_earning'),Decimal('0')),'.2f')
                self.income_capacity(row,identity,db,remaining,person)
                ids={x['id'] for x in proof}
                actual_original=f.get('settlement_original_id') if zero_net else f['bank_original_id']
                if actual_original not in ids or f['withholding_original_id'] not in ids:raise Conflict('请分别选择本记录的实际结算依据及已预扣核对依据；零净额和零税额也须有明确原件。')
                basis={'opening_root':root,'batch':{'id':batch['id'],'version':batch['version'],'code':batch['data']['code'],'employee_input_sha256':digest(item),'archived_sha256':digest(batch)},
                    'withholding_original':next(x for x in proof if x['id']==f['withholding_original_id'])}
                basis['zero_net' if zero_net else 'payment']=payment
                basis['settlement_original' if zero_net else 'bank_original']=next(x for x in proof if x['id']==actual_original)
                contributors=set(payment['fact_contributors'])|set(batch['data'].get('office_fact_editors',[]))|{x.get('actor') for x in batch['data']['history'] if isinstance(x,dict)}
                basis['contributors']=sorted(x for x in contributors if isinstance(x,str))
                if payment['correction_of']:
                    prior=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.fields.code') AS code,json_extract(data,'$.root_id') AS root_id FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_extract(data,'$.status')='voided' AND json_extract(data,'$.approved.source.basis.payment.payment_id')=? LIMIT 501",(PREFIX+'income',identity['tenant_id'],f['employee_id'],payment['correction_of']))]
                    if len(prior)>500:raise Conflict('原付款的个人核对更正较多，请先安排完整归档。')
                    basis['financial_correction_previous']=prior
            else:
                if not of['managed_from']<=f['starts_on']<=f['ends_on']<=self.today().isoformat():raise Conflict('核对区间须从期初接续后开始，不确认未来发生。')
                records=[x for x in self.effective('income',f['employee_id'],f['tax_year'],identity,db) if f['starts_on']<=x['data']['fields']['paid_on']<=f['ends_on']]
                pins=[];values=[];contributors=set()
                for income in records:
                    if income['data']['status']!='approved':raise Conflict('区间内个人发生正在核对作废，请先处理原记录。')
                    approved=self.approved(income);actual=self.source(income,identity,db)
                    if actual['sha256']!=approved['source_sha256']:raise Conflict('区间内个人发生的原付款或材料已变化，请先核对原发生记录。')
                    if actual['basis']['opening_root']!=root:raise Conflict('区间内记录属于另一组期初，请先核对更正关系。')
                    pins.append({'id':income['id'],'approved_version':approved['version'],'sha256':approved['sha256']});values.append(income['data']['fields']['amounts'])
                    contributors.update(actual['basis'].get('contributors',[]))
                if sorted(pins,key=lambda x:x['id'])!=sorted(f['receipts'],key=lambda x:x['id']):raise Conflict('区间发生清单或核准版本已有变化，请重新读取完整清单后核对。')
                basis={'opening_root':root,'receipts':sorted(pins,key=lambda x:x['id']),'period_totals':totals({'income':'0.00','exempt':'0.00','withheld':'0.00'},values)['managed'],'zero_reason':f['zero_reason'],'contributors':sorted(contributors)}
        values={'fields':f,'basis':basis,'proofs':proof,'replaces_id':d['replaces_id'],'root_id':d['root_id']}
        return {'basis':basis,'proofs':proof,'sha256':digest(values)}

    def reserve(self,row,identity,db):
        d=row['data'];f=d['fields'];kind=row['kind'].removeprefix(PREFIX);allowed=self.ancestors(row,identity,db)
        rows=self.rows(kind,f['employee_id'],f['tax_year'],identity,db)
        shadowed=set()
        for item in rows:
            if item['data'].get('approved'):shadowed|=self.ancestors(item,identity,db)
        if d['replaces_id'] and d['replaces_id'] in shadowed:raise Conflict('原记录已有后续核准版本，请从当前最后版本继续更正。')
        for other in rows:
            od=other['data'];of=od['fields']
            if other['id']==row['id'] or other['id'] in allowed or other['id'] in shadowed:continue
            if od['status'] not in ACTIVE:continue
            if od['root_id']==d['root_id']:raise Conflict('原记录已有待核准或有效更正分支，请先处理原分支，再继续更正。')
            if kind=='opening' or kind=='income' and (of['paid_on'],of['sequence'])==(f['paid_on'],f['sequence']) or kind=='coverage' and of['starts_on']<=f['ends_on'] and of['ends_on']>=f['starts_on']:
                raise Conflict('本员工已有重叠的待核准或有效期初、发生顺序或区间，请从当前原记录创建更正。')
        if kind=='income' and f.get('settlement_mode','bank')=='bank':
            key=invoice_key(f['bank_line_reference'])
            prior_roots={x['root_id'] for x in ((d.get('source') or {}).get('basis') or {}).get('financial_correction_previous',[])}
            prior=[dict(x) for x in db.execute("SELECT json_extract(data,'$.root_id') AS root_id,json_extract(data,'$.fields.bank_line_reference') AS bank_line_reference FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.fields.employee_id')=? AND json_type(data,'$.approved')='object' AND json_type(data,'$.fields.bank_line_reference')='text' LIMIT 10001",(PREFIX+'income',identity['tenant_id'],f['employee_id']))]
            if len(prior)>10000:raise Conflict('该员工跨年度回单较多，请先安排完整归档。')
            if any(x['root_id']!=d['root_id'] and x['root_id'] not in prior_roots and invoice_key(x['bank_line_reference'])==key for x in prior):raise Conflict('该员工的个人银行凭据已有核对历史，请从原记录更正，避免重复计入。')
        if kind=='opening' and not d['replaces_id'] and any(x['data'].get('approved') for x in rows if x['id']!=row['id']):raise Conflict('本年度已有期初历史，请从原期初创建更正并保留接续关系。')

    def sync_links(self,row,identity,db):
        if row['kind']!=PREFIX+'income':return
        d=row['data'];f=d['fields'];candidates=[*self.effective('income',f['employee_id'],f['tax_year'],identity,db),*[x for x in self.rows('income',f['employee_id'],f['tax_year'],identity,db) if x['data']['status']=='pending']]
        selected=[x for x in candidates if x['data']['root_id']==d['root_id']]
        existing=[Store.row(x) for x in db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.root_id')=?",(LINK,identity['tenant_id'],d['root_id']))]
        from core.payroll_zero_net import source_key
        source_keys={source_key(x['data']['fields']) for x in selected}|{x['data'].get('source_key',x['data']['payment_id']) for x in existing}
        for key in source_keys:
            related=[x for x in selected if source_key(x['data']['fields'])==key];prior=next((x for x in existing if x['data'].get('source_key',x['data']['payment_id'])==key),None)
            amount=max((Decimal(x['data']['fields']['net_paid']) for x in related),default=Decimal('0'))
            batch_id=related[0]['data']['fields']['batch_id'] if related else prior['data']['batch_id']
            zero=key.startswith('zero-net:')
            value={'tenant_id':identity['tenant_id'],'root_id':d['root_id'],'source_key':key,'payment_id':None if zero else key,
                'zero_accrual_id':key.removeprefix('zero-net:') if zero else None,'batch_id':batch_id,'reserved_net':format(amount,'.2f'),'active':bool(related)}
            if prior:
                history=deepcopy(prior['data']['history'])
                if len(history)>=2000:raise Conflict('个人发生占用历史较多，请先安排完整归档。')
                history.append({'at':timestamp(),'actor':self.actor(identity),'previous_reserved_net':prior['data']['reserved_net'],'reserved_net':value['reserved_net'],
                    'previous_active':prior['data'].get('active',Decimal(prior['data']['reserved_net'])>0),'active':value['active'],'source_record_id':row['id'],'source_record_version':row['version']})
                self.o.native._replace(db,prior,{**value,'history':history},'payroll-receipt.capacity')
            else:
                self.o.native._insert(db,LINK,{**value,'history':[{'at':timestamp(),'actor':self.actor(identity),'reserved_net':value['reserved_net'],'active':value['active'],'source_record_id':row['id'],'source_record_version':row['version']}]},'payroll-receipt-capacity:'+digest([identity['tenant_id'],d['root_id'],key]))

    def snapshot(self,opening_id,income_on,sequence,identity,db):
        target=date.fromisoformat(income_on);income_on=target.isoformat()
        if type(sequence) is not int or not 1<=sequence<=999:raise Conflict('请填写本次实际发生的正确同日顺序。')
        opening=self.get(opening_id,'opening',identity,db);f=opening['data']['fields']
        self.profile(opening_id,f['employee_id'],f['tax_year'],identity,db);approved=self.approved(opening)
        actual=self.source(opening,identity,db)
        if actual['sha256']!=approved['source_sha256']:raise Conflict('期初原依据待重核，请保留原记录。')
        if target.year!=f['tax_year'] or income_on<f['managed_from'] or not 1<=sequence<=999:raise Conflict('请核对本年度实际发生日期及当日顺序。')
        root=opening['data']['root_id'];through=(target-timedelta(days=1)).isoformat();cursor=f['managed_from'];used_coverage=[]
        coverage=sorted([x for x in self.effective('coverage',f['employee_id'],f['tax_year'],identity,db) if x['data']['fields']['starts_on']<=through],key=lambda x:x['data']['fields']['starts_on'])
        for row in coverage:
            c=row['data']['fields']
            if c['ends_on']<cursor:continue
            if c['starts_on']!=cursor or c['ends_on']>through:raise Conflict('累计核对区间存在缺口、重叠或越过本次发生前一天，请先按实际范围补齐核对。')
            if row['data']['status']!='approved':raise Conflict('原核对区间正在办理作废，请先处理原区间。')
            value=self.source(row,identity,db);seal=self.approved(row)
            if value['basis']['opening_root']!=root or value['sha256']!=seal['source_sha256']:raise Conflict('原区间发生清单已有变化，请先保留旧区间并重新核对。')
            used_coverage.append({'id':row['id'],'code':c['code'],'starts_on':c['starts_on'],'ends_on':c['ends_on'],'approved_version':seal['version'],'sha256':seal['sha256']});cursor=(date.fromisoformat(c['ends_on'])+timedelta(days=1)).isoformat()
        if cursor!=income_on:raise Conflict('期初接续日至本次发生前一天尚未全部核对；没有记录不等同于无发生。')
        included=[];excluded=[];amounts=[];today_sequences=[]
        for row in self.effective('income',f['employee_id'],f['tax_year'],identity,db):
            v=row['data']['fields'];seal=self.approved(row)
            before=(v['paid_on'],v['sequence'])<(income_on,sequence)
            if v['paid_on']<f['managed_from'] or not before:
                excluded.append({'id':row['id'],'code':v['code'],'reason':'属于期初之前' if v['paid_on']<f['managed_from'] else '本次或后续发生，不计入前期'});continue
            if row['data']['status']!='approved':raise Conflict('前期个人发生正在核对作废，请先处理原记录。')
            actual=self.source(row,identity,db)
            if actual['basis']['opening_root']!=root or actual['sha256']!=seal['source_sha256']:raise Conflict('前期个人发生的实际付款或原依据待重新核对。')
            if v['paid_on']==income_on:today_sequences.append(v['sequence'])
            pin={'id':row['id'],'code':v['code'],'approved_version':seal['version'],'sha256':seal['sha256'],'paid_on':v['paid_on'],'sequence':v['sequence'],'amounts':deepcopy(v['amounts'])}
            if v.get('settlement_mode','bank')=='zero_net':pin['settlement_mode']='zero_net'
            included.append(pin);amounts.append(v['amounts'])
        if sorted(today_sequences)!=list(range(1,sequence)):raise Conflict('本次之前的同日发生顺序存在缺口或重复，请先逐笔核对，不跳过缺少的个人发生。')
        effective_ids={x['id'] for x in self.effective('income',f['employee_id'],f['tax_year'],identity,db)}
        for row in self.rows('income',f['employee_id'],f['tax_year'],identity,db):
            if row['id'] in effective_ids:continue
            state=row['data']['status'];reason='原记录已有后续核准更正，本版保留历史' if row['data'].get('approved') and state not in {'voided'} else {'draft':'草稿尚未确认实际发生','pending':'待核准，尚未计入实际发生','returned':'已退回核对，未计入','voided':'已核准作废，保留历史','cancelled':'已取消草稿，不计入'}.get(state,'原版本保留待核对')
            excluded.append({'id':row['id'],'code':row['data']['fields']['code'],'reason':reason})
        value={'scope':'this_employer_only','opening_id':opening['id'],'opening_approved_version':approved['version'],'opening_sha256':approved['sha256'],'opening_root':root,
            'employee_id':f['employee_id'],'tax_year':f['tax_year'],'income_on':income_on,'sequence':sequence,'coverage':used_coverage,'included':included,
            'totals':totals(f['opening'],amounts)}
        # A newly recorded current/future payment must not invalidate its own
        # prior-income basis merely by appearing in an exclusion list. Reports
        # separately pin the complete view, including those diagnostic rows.
        view={**value,'excluded':excluded}
        return {**view,'sha256':digest(value),'view_sha256':digest(view)}
