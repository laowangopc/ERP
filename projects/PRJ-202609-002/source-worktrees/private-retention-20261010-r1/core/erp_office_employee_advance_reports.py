"""Immutable employee-advance application XLSX/Chinese reports by current scope."""
import base64
from hashlib import sha256
from urllib.parse import quote
from uuid import UUID,uuid4
from fastapi import Depends,Request
from fastapi.responses import Response
from core.employee_advance_sources import STATES,digest
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write

REPORT='erp_employee_advance_report'
LABELS={'edit':'修改申请','upload':'补充原件','submit':'提交审批','withdraw':'撤回审批','approve':'批准申请','return':'退回核对','cancel':'取消申请','request_revoke':'申请撤销','approve_revoke':'批准撤销','reject_revoke':'保留原批准'}


class EmployeeAdvanceReports:
    def __init__(self,case):
        self.c,self.store=case,case.store;auth=case.auth;router=case.router

        @router.get('/{object_id}/reports')
        def listing(object_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                owner=case.get(str(object_id),identity,db);mode=case.authority(owner,identity,db,'read')
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.owner_id')=?";args=[REPORT,identity['tenant_id'],owner['id']]
                if mode=='self':where+=" AND json_extract(data,'$.audience')='self'"
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('报告查询位置已变化，请从最新报告重新查询。')
                    where+=' AND rowid<?';args.append(prior['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 51',args)]
            case.read_guard(request,identity,{owner['id']:mode});return {'items':rows[:50],'next':rows[49]['id'] if len(rows)>50 else None}

        @router.post('/{object_id}/reports')
        def create(object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):return self.create(str(object_id),body,request,identity)

        @router.get('/{object_id}/reports/{report_id}/{format}')
        def download(object_id:UUID,report_id:UUID,format:str,request:Request,identity=Depends(auth.read)):
            if format not in {'xlsx','html'}:raise Missing('请选择 Excel 或中文报告。')
            with self.store.readonly() as db:
                report,mode=self.authority(str(object_id),str(report_id),identity,db);file=report['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (TypeError,ValueError):raise Conflict('报告内容待核对，请保留原报告。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('报告完整性待核对，请保留原报告。')
            case.read_guard(request,identity,{str(object_id):mode})
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',headers={
                'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],'Content-Disposition':"attachment; filename*=UTF-8''"+quote('员工借款与备用金申请-'+str(report_id)+'.'+format,safe='')})

    def authority(self,object_id,report_id,identity,db):
        owner=self.c.get(object_id,identity,db);mode=self.c.authority(owner,identity,db,'read')
        row=self.store.get(report_id,db);d=row['data']
        if row['kind']!=REPORT or d.get('tenant_id')!=identity['tenant_id'] or d.get('owner_id')!=object_id or mode=='self' and d.get('audience')!='self':raise Missing('未找到当前账号可查看的本申请报告。')
        return row,mode

    def create(self,object_id,body,request,identity):
        fields(body.fields,());key='employee-advance-report:'+digest([identity['tenant_id'],identity['username'],body.key])
        with self.store.readonly() as db:mode=self.c.authority(self.c.get(object_id,identity,db),identity,db,'read')
        def operation(db):
            owner=self.c.get(object_id,identity,db)
            if owner['version']!=body.version:raise Conflict('原申请已有变化，请刷新后保存新报告。')
            view=self.c.present(owner,identity,db)
            if view['mode']!=mode:raise Conflict('可见范围已有变化，请重新打开本申请。')
            if db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.owner_id')=?",(REPORT,identity['tenant_id'],object_id)).fetchone()[0]>=500:raise Conflict('本申请历史报告较多，请先安排完整归档。')
            sheets=self.sheets(view);files={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','员工借款与备用金申请报告').replace('采购、库存、应付、付款与总账报告','员工借款与备用金申请报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in files.values()):raise Conflict('报告内容较多，请先核对完整归档安排。')
            report_id=str(uuid4());value={'tenant_id':identity['tenant_id'],'owner_id':object_id,'source_version':owner['version'],'audience':mode,'at':timestamp(),'actor':self.c.actor(identity),'reason':body.reason,
                'snapshot':view,'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in files.items()}}
            db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(report_id,REPORT,1,encoded(value)));self.store.event(db,report_id,'employee-advance.report-created',1);return {'id':report_id,'source_version':owner['version'],'at':value['at']}
        def perform(guard):
            def checked():
                result=guard();self.c.p.basic(identity)
                with self.store.readonly() as db:
                    if self.c.authority(self.c.get(object_id,identity,db),identity,db,'read')!=mode:raise Conflict('员工关联或岗位已有变化，请重新保存当前可见报告。')
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(object_id,prior['id'],identity,db)
                return result
            return self.store.command(key,['employee-advance.report',identity['tenant_id'],identity['username'],object_id,body.model_dump(mode='json')],operation,guard=checked)
        return protected_write(self.c.auth,self.c.lock,request,identity,perform,extra_guard=lambda:self.c.p.basic(identity))

    def sheets(self,view):
        d=view['data'];f=d['fields'];employee=d['employee']
        facts=[['项目','内容'],['申请ID',view['id']],['申请版本',view['version']],['申请编号',f['code']],['名称',f['name']],['类别','员工借款' if f['category']=='employee_loan' else '业务备用金'],
            ['员工工号',employee['code']],['员工姓名',employee['name']],['状态',STATES[d['status']]],['申请金额（元）',f['amount']],['币种',f['currency']],['申请日期',f['requested_on']],['预计付款日期',f['expected_payment_on']],['预计归还日期',f['return_by']],
            ['用途',f['purpose']],['本次范围','员工资金办理' if view['mode']=='finance' else '本人申请'],['实际资金口径',view['financial_stage']],['版本关系','已有后续核准更正，本版保留历史' if view['superseded'] else '按原申请状态核对'],['更正前申请',d['replaces_id'] or '首次登记']]
        funding=view.get('funding') or {};facts.extend([['当前资金进度',view.get('status_label',STATES[d['status']])],['待审批发放占用',funding.get('reserved','尚未核对')],['已关联发放未冲销',funding.get('funded','尚未核对')],
            ['当前已关联员工应收余额',funding.get('current_linked_outstanding') if funding.get('current_linked_outstanding') is not None else '待核对'],['来源范围',funding.get('scope','本版本只保留原申请范围')]])
        disbursements=[['发放原单','实际付款日期','记账日期','实际金额','当前计入状态','原员工应收当前余额','原往来ID','原凭证ID','凭证来源版本']]
        for item in funding.get('items',[]):disbursements.append([item['code'],item['actual_on'],item['posting_date'],item['amount'],'计入本申请' if item['active'] else '已冲销，保留历史',item['remaining'] if item['remaining'] is not None else '不计入或待核对',item.get('obligation_id','本人范围未提供内部编号'),item.get('journal_id','本人范围未提供内部编号'),item.get('journal_source_version') if item.get('journal_source_version') is not None else '历史缺来源版本'])
        history=[['日期','办理','原版本','修改前状态','修改前申请金额','修改前用途','办理说明']]
        for event in d['history']:
            previous=event.get('previous') or {};pf=previous.get('fields') or event.get('previous_fields') or {};status=previous.get('status') or event.get('previous_status')
            history.append([event['at'],LABELS.get(event['action'],'申请办理'),event['previous_version'],STATES.get(status,'原状态待核对'),pf.get('amount',''),pf.get('purpose',''),event.get('reason','本人范围未展示内部办理说明')])
        originals=[['原件ID','名称','内容摘要']]+[[x['id'],x.get('filename',x.get('error','原件待核对')),x.get('sha256','')] for x in view['originals']]
        return [('申请与金额日期',facts),('实际发放与原员工应收',disbursements),('资金来源待核对', [['事项']]+[[x] for x in funding.get('problems',[])]),('修改审批与撤销历史',history),('本次可见原件',originals)]
