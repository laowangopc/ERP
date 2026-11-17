"""Immutable salary-slip Excel/Chinese report snapshots, current audience checks."""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from fastapi import Depends,Request
from fastapi.responses import Response
from core.erp_business.api import BusinessCommand
from core.erp_business.repository import fields,timestamp
from core.erp_business.reporting import Reporting
from core.erp_attribution_documents import workbook
from core.salary_slip_sources import REPORT,STATES,digest
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write

EVENTS={'edit':'修改草稿','submit':'提交发布审批','withdraw':'撤回发布审批','approve':'批准发布','return':'退回核对','cancel':'取消草稿',
    'request_void':'申请作废','approve_void':'核准作废','reject_void':'保留原工资条','acknowledge':'本人核对','question':'本人反馈','respond':'薪资经办回复'}


class SalarySlipReports:
    def __init__(self,slips):
        self.s,self.o,self.store=slips,slips.o,slips.store;router=slips.o.router;auth=slips.auth

        @router.get('/slips/{slip_id}/reports')
        def listing(slip_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                audience=slips.audience(identity,db);mode=slips.authority(str(slip_id),identity,db)['mode']
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.slip_id')=?";args=[REPORT,identity['tenant_id'],str(slip_id)]
                if mode=='self':where+=" AND json_extract(data,'$.audience')='self'"
                if before:
                    previous=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not previous:raise Missing('报告查询位置已变化，请从最新报告重新查询。')
                    where+=' AND rowid<?';args.append(previous['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
            slips.guard(request,identity,audience,str(slip_id),mode)
            return {'items':rows[:100],'next':rows[99]['id'] if len(rows)>100 else None}

        @router.post('/slips/{slip_id}/reports')
        def create(slip_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(str(slip_id),body,request,identity)

        @router.get('/slips/{slip_id}/reports/{report_id}/{format}')
        def download(slip_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                audience=slips.audience(identity,db);row,mode=self.authority(str(slip_id),str(report_id),identity,db)
                file=row['data']['files'][format]
                try:
                    if len(file['content_base64'])>4*((8*1024*1024+2)//3):raise ValueError()
                    raw=base64.b64decode(file['content_base64'],validate=True)
                except (ValueError,TypeError,KeyError):raise Conflict('历史工资条报告无法核对，请保留原报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('历史工资条报告完整性待核对，请保留原报告。')
            slips.guard(request,identity,audience,str(slip_id),mode)
            with self.store.readonly() as db:self.authority(str(slip_id),str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('工资条报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,slip_id,report_id,identity,db):
        mode=self.s.authority(slip_id,identity,db)['mode']
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.slip_id') AS slip,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['slip']!=slip_id or mode=='self' and meta['audience']!='self':raise Missing('未找到当前账号可下载的本工资条报告。')
        return self.store.get(report_id,db),mode

    def create(self,slip_id,body,request,identity):
        selected=fields(body.fields,('audience',));key='salary-slip-report:'+digest([identity['tenant_id'],identity['username'],slip_id,body.key])
        with self.store.readonly() as db:
            access=self.s.authority(slip_id,identity,db);mode=selected.get('audience',access['mode'])
            self.create_authority(slip_id,mode,identity,db)
        def operation(db):
            row=self.s.get(slip_id,identity,db)
            self.create_authority(slip_id,mode,identity,db)
            if row['version']!=body.version:raise Conflict('工资条已有新的核对或更正，请重新打开后保存报告。')
            if db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.slip_id')=?",(REPORT,slip_id)).fetchone()[0]>=500:raise Conflict('本工资条历史报告较多，请先安排完整归档。')
            snapshot={'id':row['id'],'version':row['version'],'view':self.s.public(row,identity,db),
                'management':deepcopy(row['data']) if mode=='payroll' else None}
            if len(encoded(snapshot).encode())>8*1024*1024:raise Conflict('工资条历史较多，请先安排完整归档。')
            sheets=self.sheets(snapshot)
            raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','工资条中文报告').replace('采购、库存、应付、付款与总账报告','工资条中文报告').encode('utf-8')}
            if any(len(v)>8*1024*1024 for v in raw.values()):raise Conflict('工资条报告较大，请先安排完整归档。')
            report=self.o.native._insert(db,REPORT,{'schema':'salary-slip-report/1','tenant_id':identity['tenant_id'],'slip_id':slip_id,'audience':mode,
                'source_version':row['version'],'source_sha256':digest(snapshot),'at':timestamp(),'actor':self.o.actor(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'sha256':sha256(v).hexdigest(),'size':len(v),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in raw.items()}})
            return {'id':report['id'],'at':report['data']['at'],'source_version':row['version']}
        def perform(guard):
            def checked():
                value=guard();self.s.p.basic(identity)
                with self.store.readonly() as db:
                    self.create_authority(slip_id,mode,identity,db)
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(slip_id,prior['id'],identity,db)
                return value
            return self.store.command(key,['salary-slip-report/1',identity['tenant_id'],identity['username'],slip_id,body.model_dump(mode='json'),mode],operation,guard=checked)
        return protected_write(self.s.auth,self.o.lock,request,identity,perform,extra_guard=lambda:self.s.p.basic(identity))

    def create_authority(self,slip_id,mode,identity,db):
        access=self.s.authority(slip_id,identity,db)
        if not isinstance(mode,str) or mode not in {'self','payroll'} or mode=='payroll' and access['mode']!='payroll':raise Missing('请保存当前账号可查看的工资条报告。')
        if mode=='self':
            row=self.s.get(slip_id,identity,db)
            if not row['data']['published'] or row['data']['status'] not in {'published','void_pending','voided'}:raise Conflict('员工版工资条报告须在正式发布后生成。')

    def sheets(self,snapshot):
        d=snapshot['view'];s=d['snapshot'];p=s['employee'];published=d['published']
        facts=[['项目','内容'],['工资条编号',d['code']],['工资月份',d['period']],['工号',p['code']],['员工',p['name']],['部门',p['department'] or '原档案未登记'],
            ['岗位',p['role'] or '原档案未登记'],['原工资批次',s['batch_code']],['资料截止日期',s['cutoff_on']],['准备轮次',s['cycle']],['当前状态',STATES[d['status']]],
            ['已发布日期',published['at'] if published else '尚未发布'],['发布版本',published['version'] if published else '尚未发布'],['原工资条ID',d['replaces_id'] or '首次编制'],
            ['给员工的核对说明',d['employee_explanation']],['作废说明',d['void_explanation'] or d['void_requested_explanation'] or '未作废'],['金额用途',s['payment_note']]]
        totals=[['项目','人民币元'],['收入',s['totals']['gross']],['员工扣款',s['totals']['deductions']],['净额',s['totals']['net']],
            ['单位承担',s['employer'] if s['employer'] is not None else '原人工批次未单列，不能视为零'],
            ['本期个税预扣核对',s['individual_tax'] if s['individual_tax'] is not None else '原人工批次未单列，不能视为零']]
        lines=[['项目','类别','金额（元）']]+[[x['label'],'收入' if x['category']=='earning' else '员工扣款',x['amount']] for x in s['lines']]
        ack=[['发布版本','本人核对日期']]+[[x['published_version'],x['at']] for x in d['acknowledgements']]
        questions=[['原反馈ID','发布日期版本','反馈日期','本人反馈','回复日期','薪资经办回复']]
        for question in d['questions']:
            for reply in question['replies'] or [{'at':'尚未回复','message':'待核对处理'}]:
                questions.append([question['id'],question['published_version'],question['at'],question['message'],reply['at'],reply['message']])
        result=[('工资条核对',facts),('收入扣款与净额',totals),('工资项目明细',lines),('本人核对记录',ack),('本人反馈与处理',questions)]
        m=snapshot['management']
        if m:
            reference=m['source']['reference'];adopted=reference['compensation']
            source_rows=[['项目','原单或核对依据'],['原工资批次ID',reference['batch_id']],['原批次版本',reference['batch_version']],['原批次摘要',reference['batch_basis']],
                ['输入摘要',reference['input_sha256']],['独立结算表摘要',reference['statement_sha256']],['核准测算ID',adopted['calculation_id'] if adopted else '原人工输入'],
                ['核准测算版本',adopted['approved_version'] if adopted else '原人工输入']]
            originals=[['用途','原件ID','原件摘要']]+[['收入扣款依据',x['id'],x['sha256']] for x in reference['originals']]
            originals.append(['独立结算表',reference['statement_original']['id'],reference['statement_original']['sha256']])
            history=[['日期','办理','办理人','内部说明','原版本','原状态','原收入','原扣款','原净额']]
            for event in m['history']:
                previous=event['previous'];values=previous['source']['snapshot']['totals']
                history.append([event['at'],EVENTS[event['action']],event['actor']['display_name'],event['reason'],event['previous_version'],STATES[previous['status']],values['gross'],values['deductions'],values['net']])
            if m['published']:source_rows.extend([['发布审批人',m['published']['actor']['display_name']],['发布内容摘要',m['published']['sha256']]])
            result.extend([('原工资与测算关联',source_rows),('原件关联',originals),('修改发布与作废历史',history)])
        return result
