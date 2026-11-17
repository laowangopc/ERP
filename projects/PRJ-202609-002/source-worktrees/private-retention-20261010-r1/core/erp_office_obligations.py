"""Company obligation workflow in the current office application.

Reuse native facts, terms, originals, cash attribution and history. Contract
summaries are purpose-bound to one financial record; private employee records
and unbound legacy records are never automatically exposed to ordinary staff.
"""
import base64
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from urllib.parse import quote,unquote
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Header,HTTPException,Query,Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from core import obligation_authority as access
from core import obligation_conclusion
from core.erp_attribution_documents import workbook
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,text,identifier,timestamp
from core.erp_office_policy import actor_snapshot
from core.record_evidence import EvidenceUpload
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write
from finance_operations.obligations import Create,Confirm,Amend,Settle,Release,Followup,Close
from finance_operations.service import Action

MODELS={'confirm':Confirm,'amend':Amend,'settle':Settle,'release':Release,'followup':Followup,'close':Close,'reopen':Action,'cancel':Action}
STATES={'draft':'待核对','active':'办理中','closed':'已结清','cancelled':'已取消'}


def scoped_sql():
    return access.scoped_sql()


def present(native,row,actor,db):
    access.require(row,actor,db);result=deepcopy(native.detail(row,db));grant=access.contract_grant(row,db)
    if row['data']['facts']['basis_kind']=='contract':
        if not grant:raise Conflict('本往来尚未提供合同摘要，请由管理员核对授权。')
        current=result['basis']
        if current.get('fingerprint')!=grant['fingerprint'] or current.get('error'):
            result['problems'].append('合同依据已变化，请由管理员核对并明确提供当前财务摘要。')
            if 'ADMIN' in actor['roles'] and not current.get('error'):result['admin_current_basis']=access.summary(current)
            result['basis']={**grant,'error':'合同依据待重新核对'}
        else:result['basis']=grant
    result['owner']=access.owner(row,db)
    bindings=[native.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind IN (?,?,?,?) AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid",(access.ACCRUAL_KIND,access.SETTLEMENT_KIND,access.NONCASH_KIND,obligation_conclusion.KIND,row['id'],actor['tenant_id']))]
    result['accounting_documents']=[{'id':x['id'],'kind':x['kind'],**{k:deepcopy(x['data'].get(k)) for k in ('active','document_id','document_code','journal_id','allocation_id','posting_date','reversal_id','reversed_on','history')}} for x in bindings]
    result['accounting_locked']=any(x['data']['active'] for x in bindings)
    result['scope']='本公司已分配的非员工往来与本单所需合同摘要'
    return result


class OfficeObligations:
    def __init__(self,office):
        self.office,self.auth=office,office.auth;self.finance=office.finance;self.native=self.finance.obligations
        self.store,self.lock=self.finance.store,office.lock
        router=self.router=APIRouter(prefix='/api/erp/office/obligations',dependencies=[Depends(self.auth.read)])
        auth=self.auth

        @router.get('/profile')
        def profile(request:Request,identity=Depends(auth.read)):
            self.authority(identity);self.checked_read(request,identity)
            return {'mode':self.store.mode,'username':identity['username'],'roles':sorted(identity['roles'])}

        @router.get('')
        def listing(request:Request,q:str=Query(default='',max_length=160),status:str=Query(default='',max_length=20),
                    before:UUID|None=None,limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            self.authority(identity);sql=scoped_sql();args=[identity['tenant_id']]*2
            with self.lock,self.store.connect() as db:
                if before:
                    cursor=db.execute('SELECT rowid FROM records WHERE id=? AND '+sql,[str(before),*args]).fetchone()
                    if not cursor:raise Conflict('查询位置已改变，请重新查询。')
                    sql+=' AND rowid<?';args.append(cursor['rowid'])
                if q.strip():sql+=" AND instr(lower(json_extract(data,'$.facts.code')||' '||json_extract(data,'$.facts.title')||' '||json_extract(data,'$.facts.party')),lower(?))>0";args.append(q.strip())
                if status:
                    if status not in STATES:raise Conflict('请选择有效的往来状态。')
                    sql+=" AND json_extract(data,'$.status')=?";args.append(status)
                rows=[self.store.row(x) for x in db.execute('SELECT * FROM records WHERE '+sql+' ORDER BY rowid DESC LIMIT ?',[*args,limit+1])]
                result={'items':[self.option(r,identity,db) for r in rows[:limit]],'next':rows[limit-1]['id'] if len(rows)>limit else None}
            self.checked_read(request,identity);return result

        @router.get('/legacy')
        def legacy(request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.authority(identity,admin=True)
            with self.lock,self.store.connect() as db:
                raw=db.execute("SELECT * FROM records WHERE kind='obligation' AND json_extract(data,'$.facts.employee_id') IS NULL AND json_extract(data,'$.facts.employee_category') IS NULL AND instr(lower(json_extract(data,'$.facts.code')||' '||json_extract(data,'$.facts.title')||' '||json_extract(data,'$.facts.party')),lower(?))>0 ORDER BY rowid DESC LIMIT 501",(q.strip(),)).fetchall()
                if len(raw)>500:raise Conflict('旧往来较多，请按编号或对方缩小范围。')
                result=[]
                for raw_row in raw:
                    row=self.store.row(raw_row)
                    if access.owner(row,db):continue
                    f=row['data']['facts'];result.append({'id':row['id'],'version':row['version'],**{k:f[k] for k in ('code','title','party','direction','amount','basis_kind')}})
            self.checked_read(request,identity,admin=True);return {'items':result}

        @router.post('')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.authority(identity,prepare=True)
            v=fields(body.fields,('facts','share_contract_summary'),('facts','share_contract_summary'))
            if type(v['share_contract_summary']) is not bool:raise Conflict('请明确是否提供本单所需的合同摘要。')
            try:native_body=Create.model_validate({'key':self.key(identity,body.key),'facts':v['facts'],'synthetic':self.store.mode!='production'})
            except ValidationError:raise Conflict('请核对往来对方、金额、日期、依据和分期。') from None
            if native_body.facts.employee_id:raise Conflict('员工往来请在人事专属入口办理。')
            def run(guard):
                with access.office_scope(guard,share_contract=v['share_contract_summary'],reason=body.reason):return self.native.create(native_body,identity['username'])
            return protected_write(auth,self.lock,request,identity,run,extra_guard=lambda:self.authority(identity,admin=native_body.facts.basis_kind=='contract',prepare=True))

        @router.post('/{object_id}/adopt')
        def adopt(object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.authority(identity,admin=True);v=fields(body.fields,('share_contract_summary',),('share_contract_summary',))
            if type(v['share_contract_summary']) is not bool:raise Conflict('请明确是否提供本单所需合同摘要。')
            def operation(db):
                row=self.native.row(str(object_id),db)
                if row['data']['facts'].get('employee_id') or row['data']['facts'].get('employee_category'):raise Conflict('员工往来请在人事专属入口办理。')
                if row['version']!=body.version:raise Conflict('原往来已有更新，请重新核对。')
                if access.owner(row,db):raise Conflict('本往来已经分配，请打开现有记录。')
                contract=None
                if row['data']['facts']['basis_kind']=='contract':
                    if not v['share_contract_summary']:raise Conflict('请核对原合同并明确提供本单需要的财务摘要。')
                    contract=access.summary(self.native.basis(row['data']['facts'],db))
                self.native._insert(db,access.SCOPE_KIND,{'schema':'office-obligation-scope/1','obligation_id':row['id'],
                    'owner':actor_snapshot(identity),'contract_basis':contract,'at':timestamp(),'reason':text(body.reason,'分配原因',maximum=1000),
                    'original_version':row['version'],'original_sha256':sha256(encoded(row).encode()).hexdigest()},'office-obligation:'+row['id'])
                return row
            return protected_write(auth,self.lock,request,identity,
                lambda guard:self.store.command(self.key(identity,body.key),['office.obligation.adopt',identity['tenant_id'],identity['username'],str(object_id),body.model_dump(mode='json')],operation,guard=guard),
                extra_guard=lambda:self.authority(identity,admin=True))

        @router.get('/{object_id}')
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            self.authority(identity)
            with self.lock,self.store.connect() as db:result=present(self.native,self.native.row(str(object_id),db),identity,db)
            self.checked_read(request,identity);return result

        @router.get('/{object_id}/cash-options')
        def cash_options(object_id:UUID,request:Request,q:str=Query(default='',max_length=160),identity=Depends(auth.read)):
            self.authority(identity,prepare=True)
            with self.lock,self.store.connect() as db:
                row=self.native.row(str(object_id),db);access.require(row,identity,db)
                result=[x for x in self.native.candidates(row,db,q) if x['entry']['data'].get('office_tenant_id',identity['tenant_id'])==identity['tenant_id']]
            self.checked_read(request,identity);return {'items':result}

        @router.post('/{object_id}/actions/{action}')
        def action(object_id:UUID,action:Literal['confirm','amend','settle','release','followup','close','reopen','cancel'],
                   body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(str(object_id),action,body,request,identity)

        @router.post('/{object_id}/originals')
        async def upload(object_id:UUID,request:Request,x_command_key:str=Header(),x_record_version:int=Header(),
                         x_file_name:str=Header(),x_change_reason:str=Header(),identity=Depends(auth.write)):
            self.authority(identity,prepare=True)
            if request.headers.get('content-type')!='application/octet-stream':raise HTTPException(415,'请选择本往来的原件后上传。')
            try:body=EvidenceUpload(key=self.key(identity,x_command_key),version=x_record_version,filename=unquote(x_file_name,errors='strict'),reason=unquote(x_change_reason,errors='strict'))
            except (ValidationError,UnicodeError):raise HTTPException(422,'请核对文件名和上传说明。') from None
            raw=await request.body()
            def operation(guard):
                def scoped():
                    guard()
                    # The evidence adapter invokes this inside the same native
                    # transaction; its upload guard below validates object scope.
                with access.office_scope(guard):return self.native.files.upload(str(object_id),body,raw,identity['username'],guard=scoped)
            return await run_in_threadpool(lambda:protected_write(auth,self.lock,request,identity,operation,extra_guard=lambda:self.authority(identity,prepare=True)))

        @router.get('/{object_id}/originals/{original_id}')
        def original(object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.authority(identity)
            with self.lock,self.store.connect() as db:
                row=self.native.row(str(object_id),db);access.require(row,identity,db);metadata,raw=self.native.files.read(row['id'],str(original_id),db)
            self.checked_read(request,identity)
            return Response(raw,media_type=metadata['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Disposition':"attachment; filename*=UTF-8''"+quote(metadata['filename'],safe='')})

        @router.post('/{object_id}/reports')
        def report(object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            self.authority(identity);fields(body.fields,())
            def operation(db):
                snapshot=present(self.native,self.native.row(str(object_id),db),identity,db)
                if snapshot['obligation']['version']!=body.version:raise Conflict('往来已有变化，请刷新核对后再保存报告。')
                sheets=self.sheets(snapshot);raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','公司往来与履约报告').replace('采购、库存、应付、付款与总账报告','公司往来与履约报告').encode('utf-8')}
                files={k:{'content_base64':base64.b64encode(v).decode('ascii'),'size':len(v),'sha256':sha256(v).hexdigest()} for k,v in raw.items()}
                return self.native._insert(db,'erp_obligation_report',{'tenant_id':identity['tenant_id'],'obligation_id':str(object_id),'source_version':body.version,
                    'at':timestamp(),'actor':actor_snapshot(identity),'reason':body.reason,'snapshot':snapshot,'files':files})
            result=protected_write(auth,self.lock,request,identity,
                lambda guard:self.store.command(self.key(identity,body.key),['office.obligation.report',identity['tenant_id'],identity['username'],str(object_id),body.model_dump(mode='json')],operation,guard=guard),extra_guard=lambda:self.authority(identity))
            return {'id':result['id'],'at':result['data']['at'],'source_version':result['data']['source_version']}

        @router.get('/{object_id}/reports')
        def reports(object_id:UUID,request:Request,identity=Depends(auth.read)):
            self.authority(identity)
            with self.lock,self.store.connect() as db:
                access.require(self.native.row(str(object_id),db),identity,db)
                rows=[self.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind='erp_obligation_report' AND json_extract(data,'$.obligation_id')=? AND json_extract(data,'$.tenant_id')=? ORDER BY rowid DESC LIMIT 201",(str(object_id),identity['tenant_id']))]
                if len(rows)>200:raise Conflict('本往来报告较多，请联系维护人员核对分期归档。')
                result=[{'id':r['id'],'at':r['data']['at'],'source_version':r['data']['source_version']} for r in rows]
            self.checked_read(request,identity);return {'items':result}

        @router.get('/{object_id}/reports/{report_id}/{format}')
        def download(object_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            self.authority(identity)
            with self.lock,self.store.connect() as db:
                access.require(self.native.row(str(object_id),db),identity,db);row=self.store.get(str(report_id),db);d=row['data']
                if row['kind']!='erp_obligation_report' or d.get('obligation_id')!=str(object_id) or d.get('tenant_id')!=identity['tenant_id']:raise Missing('未找到本往来的历史报告。')
                file=d['files'][format];raw=base64.b64decode(file['content_base64'],validate=True)
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('报告完整性无法确认，请保留原记录并重新生成。')
            self.checked_read(request,identity)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Disposition':"attachment; filename*=UTF-8''"+quote('公司往来报告-'+str(report_id)+'.'+format,safe='')})

        # Native evidence ownership and scope are checked in the upload's own
        # transaction; no preliminary read can authorize a later changed row.
        original_guard=self.native.files.upload_guard
        def upload_guard(row,db):
            actor=access.identity()
            if actor:access.require(row,actor,db,action='upload')
            if original_guard:original_guard(row,db)
        self.native.files.upload_guard=upload_guard

    def authority(self,identity,*,admin=False,prepare=False,review=False):
        self.office.require();self.office.policy.principal(identity);roles=set(identity['roles'])
        needed={'REVIEWER'} if review else {'ADMIN'} if admin else {'ADMIN','OPERATOR'} if prepare else access.STAFF
        if not roles&needed:raise HTTPException(403,'请由管理员分配旧往来或合同摘要。' if admin else '请使用相应财务或审批账号办理公司往来。')

    def checked_read(self,request,identity,*,admin=False):
        self.office.read_guard(request,identity,tuple(sorted(identity['roles'])));self.authority(identity,admin=admin)

    @staticmethod
    def key(identity,value):
        text(value,'办理编号',maximum=128)
        if len(value)<8:raise Conflict('请刷新表单后重新办理。')
        return 'office-obligation:'+sha256(encoded([identity['tenant_id'],identity['username'],value]).encode()).hexdigest()

    def option(self,row,identity,db):
        access.require(row,identity,db);f=row['data']['facts']
        return {'id':row['id'],'version':row['version'],'status':row['data']['status'],**{k:f[k] for k in ('code','title','party','direction','amount','booked_on','basis_kind')},'owner':access.owner(row,db)}

    def change(self,object_id,action,body,request,identity):
        review=action in {'confirm','reopen'};self.authority(identity,review=review);values=deepcopy(body.fields);sharing=values.pop('share_contract_summary',False)
        if type(sharing) is not bool:raise Conflict('请明确是否提供本单所需合同摘要。')
        if set(values)&{'key','version','note'}:raise Conflict('办理内容不正确，请刷新表单。')
        payload={**values,'key':self.key(identity,body.key),'version':body.version,'note':body.reason}
        try:native_body=MODELS[action].model_validate(payload)
        except ValidationError:raise Conflict('请核对办理日期、金额、分期、原件及来源版本。') from None
        def run(guard):
            with access.office_scope(guard,share_contract=sharing,reason=body.reason):return self.native.change(object_id,action,native_body,identity['username'])
        return protected_write(self.auth,self.lock,request,identity,run,extra_guard=lambda:self.authority(identity,review=review))

    @staticmethod
    def sheets(snapshot):
        row=snapshot['obligation'];d=row['data'];f=d['facts']
        summary=[['项目','内容'],['往来编号',f['code']],['名称',f['title']],['方向','应付' if f['direction']=='payable' else '应收'],['对方',f['party']],['状态',STATES[d['status']]],
            ['约定总额',Decimal(f['amount'])],['实际收付净额',Decimal(snapshot['net'])],['未结款减免',Decimal(snapshot.get('non_cash','0'))],
            ['原退款余额减免',Decimal(snapshot.get('refund_waived','0'))],['约定金额与实际资金差额',Decimal(snapshot.get('cash_remaining',snapshot['remaining']))],['取消未履行余量',Decimal(snapshot.get('unperformed_cancelled','0'))],['尚未结清',Decimal(snapshot['remaining'])],
            ['业务口径','尚未结清=原约定总额-实际资金净额-已核准未结款减免-已批准取消未履行余量。退款余额减免仅核销对应履约退款，不另改原约定金额；合同金额不自动确认收入或费用'],['依据',snapshot['basis']['label']],
            ['核对事项','；'.join(snapshot['problems']) or '当前原生往来核对未发现待处理事项'],['原记录版本',row['version']]]
        terms=[['分期编号','分期名称','到期日','约定金额','实际收付净额','原约定与资金差额','未结款减免','原退款余额减免','取消未履行余量','未结金额']]+[
            [x['key'],x['title'],x['due'],Decimal(x['amount']),Decimal(x['net']),Decimal(x.get('cash_remaining',x['remaining'])),Decimal(x.get('non_cash','0')),Decimal(x.get('refund_waived','0')),Decimal(x.get('unperformed_cancelled','0')),Decimal(x['remaining'])] for x in snapshot['terms']]
        funds=[['资金归属ID','方向','分期','实际资金凭据','金额','状态','原资金ID','计入依据','排除原因']]+[[x['id'],x['data']['direction'],x['data']['term_key'],x['data']['reference'],Decimal(x['data']['amount']),
            '有效' if x['data']['status']=='active' else '已解除',x['data']['entry_id'],'有效归属按原资金方向计算一次净额' if x['data']['status']=='active' else '',
            '' if x['data']['status']=='active' else '原归属已解除；原记录和资金事实仍保留'] for x in snapshot['settlements']]
        history=[['办理事项','日期','办理账号','说明','原件引用']]+[[x['action'],x['occurred_on'],x['actor'],x['note'],'、'.join(x['evidence_ids'])] for x in d['history']]
        accounting=[['会计单据','类别','状态','记账日期','会计凭证ID','原资金归属ID','冲销申请ID','冲销日期']]+[
            [x['document_code'],{access.ACCRUAL_KIND:'履约入账',access.SETTLEMENT_KIND:'资金入账',access.NONCASH_KIND:'非现金结算差额',obligation_conclusion.KIND:'往来终结'}[x['kind']],'有效' if x['active'] else '已冲销',x['posting_date'],x['journal_id'],x['allocation_id'] or '',x['reversal_id'] or '',x['reversed_on'] or ''] for x in snapshot.get('accounting_documents',[])]
        noncash=[['差额单','原履约','差额方向','核对编号','记账日期','原核准金额','当前未结款抵扣','原退款减免（单列）','状态','审批账号','冲销申请','冲销日期','计入依据','排除原因']]
        noncash_lines=[['差额单','原履约','原分期','原明细','原核准金额','状态','计入依据']]
        noncash_history=[['差额单','事项','记账或更正日期','办理时间','办理账号','说明','会计凭证或冲销申请']]
        closing_history=[['事项','办理日期','原结清日期','实际资金净额','未结款减免','原退款余额减免','取消未履行余量','未结金额','办理账号','说明']]
        for event in d['history']:
            if event['action'] not in {'close','reopen'}:continue
            original=event.get('settlement_summary',{}) if event['action']=='close' else event.get('previous_closing') or {}
            closing_history.append(['确认结清' if event['action']=='close' else '重开时保留的上次结清',event['occurred_on'],
                event['occurred_on'] if event['action']=='close' else original.get('occurred_on',''),
                *[Decimal(original[k]) if k in original else '原记录未分列' for k in ('net','non_cash','refund_waived','unperformed_cancelled','remaining')],event['actor'],event['note']])
        for item in snapshot.get('noncash_documents',[]):
            v=item['data'];live=v['active'];reduce=v['direction']=='reduce_due'
            direction=('对方减免应付款' if v['domain']=='payable' else '本方减免应收款') if reduce else ('本方放弃待收退款' if v['domain']=='payable' else '对方减免待退客户款')
            noncash.append([v['document_code'],v['accrual_code'],direction,v['reference'],v['posting_date'],Decimal(v['total']),
                Decimal(v['total']) if live and reduce else Decimal('0'),Decimal(v['total']) if live and not reduce else Decimal('0'),
                '有效' if live else '已冲销',v['approval']['username'],v.get('reversal_id') or '',v.get('reversed_on') or '',
                '独立非现金差额，未改原约定或资金；与原履约财务金额只计一次' if live else '', '' if live else '原差额已冲销，原单与原审批保留，不再抵扣当前余额'])
            for line in v['lines']:noncash_lines.append([v['document_code'],v['accrual_code'],line['term_key'],line['description'],Decimal(line['amount']),'有效' if live else '已冲销',
                '按对应分期抵扣未结款' if live and reduce else '原退款减免单列，不另变更约定金额' if live else '原差额已冲销，仅保留依据'])
            for event in v['history']:noncash_history.append([v['document_code'],{'erp.service.noncash':'非现金差额入账','erp.service.noncash.reverse':'非现金差额冲销'}.get(event['action'],'差额办理'),
                event['posting_date'],event['at'],event['actor']['username'],event['reason'],event.get('request_id') or event.get('journal_id','')])
        return [('中文汇总',summary),('约定分期',terms),('原资金关联',funds),('修改与处理记录',history),('会计入账关联',accounting),
            *OfficeObligations.conclusion_sheets(snapshot),('非现金结算原单',noncash),('非现金结算分期',noncash_lines),('非现金处理轨迹',noncash_history),('结清与重开记录',closing_history)]

    @staticmethod
    def conclusion_sheets(snapshot):
        rows=[['终结单','类型','日期','协议或确认编号','本次取消余量','状态','审批人','更正申请','更正日期','计入依据']]
        lines=[['终结单','原分期','取消金额','终结依据','状态']]
        history=[['终结单','事项','办理日期','办理时间','办理人','原因']]
        for row in snapshot.get('conclusion_documents',[]):
            d=row['data'];live=d['active'];rows.append([d['document_code'],'最终结清' if d['decision']=='final_settlement' else '取消未履行余量',d['posting_date'],d['reference'],Decimal(d['total']),
                '有效' if live else '已撤销',d['approval']['display_name'],d.get('reversal_id') or '',d.get('reversed_on') or '',
                '核准取消尚未履行约定，不新增费用或收付款' if live else '已撤销，仅保留原协议、审批与历史'])
            for x in d['lines']:lines.append([d['document_code'],x['term_key'],Decimal(x['amount']),x['description'],'有效' if live else '已撤销'])
            for x in d['history']:history.append([d['document_code'],'终结审批' if x['action']=='erp.obligation.conclusion' else '撤销终结',x['posting_date'],x['at'],x['actor']['display_name'],x['reason']])
        return [('往来终结原单',rows),('往来终结分期',lines),('往来终结处理轨迹',history)]
