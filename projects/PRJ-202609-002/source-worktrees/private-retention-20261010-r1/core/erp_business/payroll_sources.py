"""Private native payroll to explicitly released accounting aggregates.

Native batch/employee/original records remain in the people Store. Only the
approved release summary crosses to the ERP. Native validation runs before
the coordinator transaction, then its audit head and exact records are pinned.
"""
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

from core.attached_store import AttachedStore
from core.store import Conflict, Missing, Store, encoded
from core import payroll_scope
from .repository import identifier, timestamp, STAFF
from .upstream_rules import ZERO, decimal, money
from .expense_sources import audit_head

PAYROLL_DOCUMENTS={'payroll_accrual','payroll_settlement'}
RELEASE_KIND='erp_payroll_release'
POSTING_KIND='erp_payroll_posting'


def release_shape(row,*,approved=False):
    data=row.get('data') if isinstance(row,dict) else None
    required=('code','status','tenant_id','batch_id','batch_version','batch_code','period','totals','source_basis','cycle',
              'private_contributors','original_ids','withheld','expense_reduction','employer_contribution','created_by','history')
    if not isinstance(data,dict) or row.get('kind')!=RELEASE_KIND or any(key not in data or data.get(key) is None for key in required):
        raise Conflict('历史工资财务汇总缺少原批次、金额、私密来源或历史快照，请保留原记录并核对。')
    if data.get('status') not in {'draft','returned','pending','approved','cancelled','revocation_pending','revoked'} or type(data.get('batch_version')) is not int:
        raise Conflict('历史工资财务汇总状态或批次版本无法确认，请保留原记录并核对。')
    totals=data.get('totals')
    if not isinstance(totals,dict) or any(key not in totals for key in ('gross','deductions','net')):
        raise Conflict('历史工资财务汇总金额结构无法确认，请保留原记录并核对。')
    if not isinstance(data.get('private_contributors'),list) or not isinstance(data.get('original_ids'),list) or not isinstance(data.get('history'),list):
        raise Conflict('历史工资财务汇总私密来源或历史结构无法确认，请保留原记录并核对。')
    for key in ('gross','deductions','net','withheld','expense_reduction','employer_contribution'):
        decimal(data[key])
    if decimal(totals['gross'])-decimal(totals['deductions'])!=decimal(totals['net']):
        raise Conflict('历史工资财务汇总收入、扣款与净额不一致，请保留原记录并核对。')
    if approved or data.get('status') in {'approved','revocation_pending','revoked'}:
        if not isinstance(data.get('approval'),dict) or not data.get('approved_on') or not isinstance(data.get('approved_summary'),dict) or not data.get('summary_sha256'):
            raise Conflict('已批准工资财务汇总缺少审批封存或摘要指纹，请保留原记录并核对。')
    return data


def posting(db,release_id,alias=None):
    table=(alias+'.' if alias else '')+'records'
    raw=db.execute('SELECT * FROM '+table+' WHERE kind=? AND dedupe=?',
        (POSTING_KIND,'erp-payroll-posting:'+release_id)).fetchone()
    return Store.row(raw) if raw else None


def batch_fingerprint(row):
    return sha256(encoded([row['id'],row['version'],row['data']]).encode()).hexdigest()


def native_values(native,batch_id,version,db,*,tenant=None):
    row=native.get(identifier(batch_id),db);d=row['data']
    assigned=payroll_scope.company(row,db)
    if tenant is not None and assigned is not None:
        if assigned!=tenant:raise Missing('工资来源的公司归属不一致，请核对原批次。')
        payroll_scope.retained_scope(native.store,row,tenant,db)
    if type(version) is not int or row['version']!=version:raise Conflict('工资批次已有更新，请刷新后核对。')
    if d['status']!='archived':raise Conflict('请先核对工资输入和独立结算表，并保存本批归档结果。')
    check=native.inspect(row,db)
    if check['problems'] or check['differences']:raise Conflict('工资来源或独立结算表仍需重核，请在工资资料页处理。')
    totals={k:money(decimal(check['totals'][k])) for k in ('gross','deductions','net')}
    if any(decimal(totals[k])<ZERO for k in ('gross','deductions','net')):
        raise Conflict('工资收入、扣款和净额不能为负数，请核对原结算表。')
    if decimal(totals['gross'],positive=True)-decimal(totals['deductions'])!=decimal(totals['net']):
        raise Conflict('工资收入、扣款与净额不一致，请核对原结算表。')
    originals=[native.store.get(ref,db) for ref in d['originals']]
    for original in originals:
        from core.record_evidence import unpack_original
        unpack_original(original,row['id'],native.files.kind)
    contributors={x.get('actor') for x in d['history'] if isinstance(x,dict)}
    contributors.update(d.get('office_fact_editors',[]))
    contributors.update(x['data'].get('actor') for x in originals)
    # Current and retained employee-account bindings are independent of who
    # entered the batch. An employee must not approve an aggregate containing
    # their own salary simply because somebody else imported the inputs.
    if assigned is not None:
        from core.people_authority import subject_actors
        for employee_id,item in d['employees'].items():
            if item['included']:contributors.update(subject_actors(db,employee_id))
    return {'batch_id':row['id'],'batch_version':row['version'],'batch_code':d['code'],
        'period':d['period'],'totals':totals,'source_basis':batch_fingerprint(row),
        'cycle':len(d['cycles']),'private_contributors':sorted(x for x in contributors if isinstance(x,str)),
        'original_ids':[x['id'] for x in originals]},row,originals


def approved_public(row):
    d=row['data'];summary=deepcopy(d.get('approved_summary'));digest=d.get('summary_sha256')
    from core.payroll_deduction_clearing import public_extra
    if (not isinstance(summary,dict) or summary.get('schema')!='payroll-accounting-summary/1' or
            sha256(encoded(summary).encode()).hexdigest()!=digest or
            summary.get('release_id')!=row['id'] or summary.get('tenant_id')!=d['tenant_id'] or
            summary.get('totals')!=d['totals'] or summary.get('period')!=d['period'] or summary.get('code')!=d['code'] or
            any(summary.get(k)!=d.get(k) for k in ('withheld','expense_reduction','employer_contribution')) or
            any(summary.get(k)!=value for k,value in public_extra(d).items()) or
            ('other_deductions' in d)!=('other_deductions' in summary) or ('other_basis_sha256' in d)!=('other_basis_sha256' in summary)):
        raise Conflict('薪资核准汇总无法确认，请由人事负责人核对原记录。')
    return {'id':row['id'],'version':row['version'],**summary,'summary_sha256':digest}


class PayrollSourceReader:
    def __init__(self,people):self.people=people;self.native=people.payroll;self.store=people.people

    def require(self,actor):
        if not set(actor['roles'])&STAFF:raise Missing('请由财务或审批人员查看核准薪资汇总。')

    def release(self,release_id,actor,db):
        self.require(actor);row=self.store.get(identifier(release_id),db)
        if row['kind']!=RELEASE_KIND or row['data'].get('tenant_id')!=actor['tenant_id']:
            raise Missing('未找到本工作区的核准薪资汇总。')
        release_shape(row)
        return row

    def choices(self,actor,q='',before=None,limit=50):
        self.require(actor)
        sql="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='approved'"
        args=[RELEASE_KIND,actor['tenant_id']]
        with self.people.lock,self.store.connect() as db:
            if before:
                prior=db.execute('SELECT rowid FROM records WHERE id=? AND '+sql,[identifier(before),*args]).fetchone()
                if not prior:raise Conflict('来源查询位置已改变，请重新查询。')
                sql+=' AND rowid<?';args.append(prior['rowid'])
            if q.strip():sql+=" AND instr(json_extract(data,'$.code')||' '||json_extract(data,'$.period'),?)>0";args.append(q.strip())
            rows=[self.store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
            items=[]
            for row in rows[:limit]:
                p=posting(db,row['id']);items.append({**approved_public(row),'accounting_active':bool(p and p['data']['active'])})
            return {'items':items,'next':rows[limit-1]['id'] if len(rows)>limit else None}

    def load(self,release_id,actor):
        with self.people.lock,self.store.connect() as db:
            release=self.release(release_id,actor,db)
            if release['data']['status']!='approved':raise Conflict('薪资汇总尚未批准或正在更正，请选择当前核准记录。')
            public=approved_public(release)
            values,batch,originals=native_values(self.native,release['data']['batch_id'],release['data']['batch_version'],db,tenant=actor['tenant_id'])
            from core.compensation_receipt_basis import fresh_batch
            fresh_batch(self.native,batch,actor,db)
            if any(values[k]!=release['data'][k] for k in values):raise Conflict('薪资原批次已改变，请先核对汇总审批。')
            return {'source_id':release['id'],'release':release,'public':public,'batch':batch,'originals':originals,
                'people_head':audit_head(db),'binding':posting(db,release['id'])}


class PayrollNative:
    def payroll_people(self):
        people=self.finance_service.people if self.finance_service else None
        if not people or people.people.mode!=self.store.mode:raise Conflict('工资来源暂不可用，请核对业务工作区。')
        return people,AttachedStore(self.db,people.people)

    def payroll_snapshot(self,release_id):
        snapshot=getattr(self,'payroll_source_snapshot',None)
        if not snapshot or snapshot['source_id']!=identifier(release_id):raise Conflict('请重新读取当前核准薪资汇总。')
        _,native=self.payroll_people()
        if not getattr(self,'_payroll_snapshot_checked',False):
            if audit_head(self.db,native.alias)!=snapshot['people_head']:raise Conflict('人事来源刚被更新，请刷新后重试。')
            for row in [snapshot['release'],snapshot['batch'],*snapshot['originals']]:
                if native.get(row['id'])!=row:raise Conflict('薪资来源已改变，请重新核对后办理。')
            self._payroll_snapshot_checked=True
        return snapshot

    def payroll_binding(self,release_id):
        _,native=self.payroll_people();return posting(self.db,release_id,native.alias)

    def payroll_bind(self,source,journal,reason):
        _,native=self.payroll_people();prior=self.payroll_binding(source['data']['release_id'])
        if prior and (prior['data']['active'] or prior['data']['tenant_id']!=self.tenant):
            raise Conflict('本核准薪资已有费用入账，请核对原凭证。')
        d={'release_id':source['data']['release_id'],'tenant_id':self.tenant,'active':True,
            'document_id':source['id'],'document_code':source['data']['code'],'journal_id':journal['id'],
            'release_version':source['data']['release_version'],'source_kind':source['kind'],
            'source_code':source['data']['code'],'posting_date':source['data']['posting_date'],
            'summary_sha256':source['data']['release_summary_sha256']}
        if prior:return self.payroll_binding_event(native,prior,{**prior['data'],**d},source,reason,'erp.payroll.accrue')
        event={'actor':self.identity(),'at':timestamp(),'action':'erp.payroll.accrue','reason':reason,'document_id':source['id']}
        return native.insert(str(uuid4()),POSTING_KIND,{**d,'history':[event]},dedupe='erp-payroll-posting:'+d['release_id'])

    def payroll_binding_event(self,native,row,data,source,reason,action):
        history=deepcopy(row['data'].get('history',[]))
        if len(history)>=1000:raise Conflict('工资入账关联历史已达容量，请先核对归档。')
        history.append({'actor':self.identity(),'at':timestamp(),'action':action,'reason':reason,
            'document_id':source['id'],'posting_date':source['data']['posting_date']})
        return native.change(row,{**data,'history':history},action)

    def payroll_receipt_position(self,accrual,as_of=None):
        """Project private actual-income evidence as aggregate linkage only.

        Employee rows, names and originals stay in the people store.  The ERP
        view receives counts and totals that prove whether approved salary
        receipts are tied to this accrual's posted settlement or zero-net
        source, without copying personal payroll facts into the business DB.
        """
        if not self.finance_service or self.finance_service.people.people.mode!=self.store.mode:
            return {'available':False,'basis':'人事工资到账来源暂不可读取，未把个人到账当作已完成付款。'}
        _,native=self.payroll_people();d=accrual['data'];release=native.get(d['release_id'])
        if release['kind']!=RELEASE_KIND or release['data'].get('tenant_id')!=self.tenant:
            return {'available':False,'basis':'核准工资汇总与人事来源归属不一致，需回原工资资料核对。'}
        batch_id=release['data'].get('batch_id')
        settlement_rows=[r for r in self.rows('payroll_settlement')
                         if r['data'].get('accrual_id')==accrual['id']
                         and r['data'].get('direction')=='pay' and r['data'].get('liability')=='salary']
        settlements={r['id']:r for r in settlement_rows if r['data'].get('status')=='posted'}
        settlement_history={r['id']:r for r in settlement_rows}
        rows=[Store.row(raw) for raw in self.db.execute(
            f"SELECT * FROM {native.alias}.records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.status')='approved' AND json_extract(data,'$.fields.batch_id')=? ORDER BY rowid",
            ('erp_payroll_receipt_income',self.tenant,batch_id))]
        total=linked=unlinked=zero_net=0;linked_net=Decimal('0');actual_rows=0;unlinked_reasons={}
        for row in rows:
            f=row['data'].get('fields') or {};paid_on=f.get('paid_on','')
            if as_of and paid_on>as_of:continue
            actual_rows+=1;net=decimal(f.get('net_paid','0'));total+=1
            bank_id=f.get('payment_id');zero_id=f.get('zero_accrual_id')
            bank_ok=bank_id in settlements and f.get('payment_version')==settlements[bank_id]['version']
            basis_payment=((((row['data'].get('approved') or {}).get('source') or {}).get('basis') or {}).get('payment') or {})
            basis_issue=None
            if bank_ok and basis_payment:
                settlement=settlements[bank_id]
                if basis_payment.get('payment_id')!=bank_id or basis_payment.get('payment_version')!=f.get('payment_version'):
                    bank_ok=False;basis_issue='已批准到账保存的工资付款来源版本不一致'
                elif basis_payment.get('accounting_posted_on') and basis_payment.get('accounting_posted_on')!=settlement['data'].get('posting_date'):
                    bank_ok=False;basis_issue='已批准到账保存的工资付款记账日期来源已变化'
                elif basis_payment.get('personal_income_on') and basis_payment.get('personal_income_on')!=paid_on:
                    bank_ok=False;basis_issue='已批准到账保存的个人实际日期来源已变化'
            zero_ok=f.get('settlement_mode')=='zero_net' and zero_id==accrual['id'] and f.get('zero_accrual_version')==accrual['version']
            if bank_ok or zero_ok:
                linked+=1;linked_net+=net;zero_net+=int(zero_ok)
            else:
                unlinked+=1
                if f.get('settlement_mode')=='zero_net':
                    if zero_id!=accrual['id']:
                        reason='零净额来源未指向当前工资入账'
                    elif f.get('zero_accrual_version')!=accrual['version']:
                        reason='零净额工资入账版本已变化'
                    else:
                        reason='零净额来源待重新核对'
                elif f.get('settlement_mode','bank')=='bank':
                    settlement=settlement_history.get(bank_id)
                    if basis_issue:
                        reason=basis_issue
                    elif settlement is None:
                        reason='原工资付款记录不存在或不属于当前入账'
                    elif settlement['data'].get('status')!='posted':
                        reason='原工资付款尚未保持已记账状态'
                    elif f.get('payment_version')!=settlement['version']:
                        reason='原工资付款版本已变化'
                    else:
                        reason='原工资付款来源待重新核对'
                else:
                    reason='到账方式不是受支持的银行或零净额来源'
                unlinked_reasons[reason]=unlinked_reasons.get(reason,0)+1
        return {'available':True,'receipt_count':actual_rows,'linked_count':linked,'unlinked_count':unlinked,
            'zero_net_count':zero_net,'linked_net_paid':money(linked_net),
            'unlinked_reasons':unlinked_reasons,
            'basis':'只统计当前公司、当前核准工资批次的已核准个人到账记录；已关联实际工资付款或零净额工资费用，个人明细与原件仍留在人事资料权限内。'}
