"""Immutable, payroll-job-protected XLSX/Chinese reports over native originals."""
import base64
from hashlib import sha256
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends,Request
from fastapi.responses import Response
from typing import Literal

from core import payroll_scope as scope
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing,encoded
from core.write_authority import protected_write

KIND='erp_payroll_private_report'
STATES={'draft':'待填写','prepared':'待核对结算表','reconciled':'已核对结算表','archived':'已保存核对结果','cancelled':'已取消'}
RELEASE_STATES={'draft':'待编制','pending':'待审批','approved':'已核准','returned':'已退回','cancelled':'已取消','revocation_pending':'撤销待审批','revoked':'已撤销'}
RELEASE_EVENTS={'edit':'修改汇总','submit':'提交审批','withdraw':'撤回审批','approve':'核准汇总','return':'退回修改','cancel':'取消草稿','request_revoke':'申请撤销','approve_revoke':'核准撤销','reject_revoke':'保留原汇总'}
EVENTS={'created':'创建批次','employee.compared':'核对收入扣款','time.compared':'核对人事参考','sources.refreshed':'刷新来源','statement.compared':'核对独立结算表',
    'attendance.compared':'核对日考勤参考',
    'compensation.adopt':'采用核准工资测算','compensation.detach':'解除核准测算采用',
    'prepared':'保存工资准备','reconciled':'确认结算核对','archived':'保存核对结果','reopened':'重新打开更正','cancelled':'取消批次','original.upload':'上传工资依据'}


class OfficePayrollReports:
    def __init__(self,office):
        self.o,self.auth,self.store=office,office.auth,office.store
        router,auth=office.router,office.auth
        @router.get('/native/{batch_id}/reports')
        def reports(batch_id:UUID,request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                office.batch(str(batch_id),identity,db)
                rows=db.execute("SELECT id,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.at') AS at FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.batch_id')=? ORDER BY rowid DESC LIMIT 501",
                    (KIND,identity['tenant_id'],str(batch_id))).fetchall()
                if len(rows)>500:raise Conflict('薪资历史报告较多，请先核对完整归档安排。')
            office.read_guard(request,identity)
            with self.store.readonly() as db:office.batch(str(batch_id),identity,db)
            return {'items':[dict(r) for r in rows]}

        @router.post('/native/{batch_id}/reports')
        def create(batch_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(str(batch_id),body,request,identity)

        @router.get('/native/{batch_id}/reports/{report_id}/{format}')
        def download(batch_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.authority(str(batch_id),str(report_id),identity,db);file=row['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,TypeError,ValueError):raise Conflict('历史薪资报告无法核对，请保留旧报告并生成新报告。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:
                    raise Conflict('历史薪资报告完整性无法确认，请保留旧报告并生成新报告。')
            office.read_guard(request,identity)
            with self.store.readonly() as db:self.authority(str(batch_id),str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('薪资核对报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,batch_id,report_id,identity,db):
        self.o.batch(batch_id,identity,db)
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.batch_id') AS batch FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=KIND or meta['tenant']!=identity['tenant_id'] or meta['batch']!=batch_id:
            raise Missing('未找到本批次的薪资报告。')
        row=self.store.get(report_id,db)
        scope.retained_scope(self.store,row['data']['snapshot']['record'],identity['tenant_id'],db)
        return row

    def create(self,batch_id,body,request,identity):
        self.o.require(identity);fields(body.fields,())
        key='office-payroll-report:'+sha256(encoded([identity['tenant_id'],identity['username'],batch_id,body.key]).encode()).hexdigest()
        def report_guard(guard):
            def check():
                current=guard();self.o.require(identity)
                with self.store.readonly() as db:
                    self.o.batch(batch_id,identity,db)
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(batch_id,prior['id'],identity,db)
                return current
            return check
        def operation(db):
            row=self.o.batch(batch_id,identity,db)
            if row['version']!=body.version:raise Conflict('工资资料已有变化，请刷新后生成新报告。')
            if db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.batch_id')=?",(KIND,batch_id)).fetchone()[0]>=500:
                raise Conflict('本批薪资报告较多，请先核对完整归档安排。')
            snapshot=scope.public({'record':row,'check':self.o.native.inspect(row,db),'originals':self.o.native.files.metadata(row,db)})
            snapshot['salary_slips']=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.code') AS code,json_extract(data,'$.employee_id') AS employee_id,json_extract(data,'$.status') AS status,json_extract(data,'$.replaces_id') AS replaces_id FROM records WHERE kind='erp_salary_slip' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.batch_id')=? ORDER BY rowid LIMIT 501",(identity['tenant_id'],batch_id))]
            if len(snapshot['salary_slips'])>500:raise Conflict('本批工资条版本较多，请先安排完整归档。')
            snapshot['payroll_releases']=[self.store.row(x) for x in db.execute("SELECT * FROM records WHERE kind='erp_payroll_release' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.batch_id')=? ORDER BY rowid LIMIT 501",(identity['tenant_id'],batch_id))]
            if len(snapshot['payroll_releases'])>500:raise Conflict('本批财务汇总版本较多，请先安排完整归档。')
            if len(encoded(snapshot).encode())>8*1024*1024:raise Conflict('本批历史资料较多，请先核对完整归档安排。')
            sheets=self.sheets(snapshot)
            contents={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','薪资准备与结算核对报告').replace('采购、库存、应付、付款与总账报告','薪资准备与结算核对报告').encode('utf-8')}
            if any(len(raw)>8*1024*1024 for raw in contents.values()):raise Conflict('报告内容较多，请先核对完整归档安排。')
            return self.o.native._insert(db,KIND,{'schema':'office-private-payroll-report/1','tenant_id':identity['tenant_id'],'batch_id':batch_id,
                'source_version':row['version'],'source_sha256':sha256(encoded(row).encode()).hexdigest(),'at':timestamp(),
                'actor':self.o.actor(identity),'reason':body.reason,'snapshot':snapshot,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in contents.items()}})
        result=protected_write(self.auth,self.o.lock,request,identity,
            lambda guard:self.store.command(key,['private-payroll-report/1',identity['tenant_id'],identity['username'],batch_id,body.model_dump(mode='json')],operation,guard=report_guard(guard)),
            extra_guard=lambda:self.o.require(identity))
        return {'id':result['id'],'source_version':result['data']['source_version'],'at':result['data']['at']}

    def sheets(self,snapshot):
        row=snapshot['record'];d=row['data'];check=snapshot['check'];totals=check['totals']
        facts=[['项目','内容'],['工资月份',d['period']],['批次编号',d['code']],['当前阶段',STATES[d['status']]],['资料截止日期',d['cutoff_on']],
            ['原批次ID',row['id']],['原批次版本',row['version']],['收入准备合计',totals['gross']],['扣款准备合计',totals['deductions']],['净额准备合计',totals['net']],
            ['来源情况','当前来源已有变化，原明细待重核' if check['source_stale'] else '当前来源可核对'],
            ['结果用途','工资准备与独立结算表核对；实际付款、代扣缴款和外部申报仍需另外办理']]
        people={x['id']:x for x in d['sources']['employees']}
        people.update({x['id']:x for x in check['current_sources']['employees']})
        current={x['id'] for x in check['current_sources']['employees']}
        amounts={x['employee_id']:x for x in check['amounts']}
        recipients=[['员工ID','原来源版本','工号','姓名','是否计入本轮','收入','扣款','净额','计入依据或排除原因']]
        lines=[['员工ID','工号','姓名','项目','类别','金额','依据原件ID','依据编号','原件摘要','本轮说明']]
        statements=[['员工ID','工号','姓名','结算收入','结算扣款','结算净额','结算原件ID','结算依据编号','差异或待核对事项']]
        for object_id in sorted(set(people)|set(d['employees'])|set(d['statements'])):
            person=people.get(object_id,{'version':'原来源待核对','data':{'code':'原来源待核对','name':'原来源待核对'}})
            item=d['employees'].get(object_id);amount=amounts.get(object_id)
            state=('本次不计入，原明细保留' if object_id not in current else
                '尚未核对，不计入' if not item else '不计入' if not item['included'] else
                '暂计入准备合计，待重核' if item.get('source_fingerprint')!=check['current_sources']['fingerprint'] else '计入准备合计')
            reason='尚未核对本轮输入' if item is None else item['note']
            if object_id not in current:reason='已不在当前来源，原明细保留待重核；'+reason
            recipients.append([object_id,person['version'],person['data']['code'],person['data']['name'],state,
                *[amount[k] if amount else '不计入' for k in ('gross','deductions','net')],reason])
            for line in (item or {}).get('lines',[]):
                lines.append([object_id,person['data']['code'],person['data']['name'],line['label'],'收入' if line['category']=='earning' else '扣款',
                    line['amount'],line['original_id'],line['reference'],line['original']['sha256'],item['note']])
            statement=d['statements'].get(object_id,{})
            differences='；'.join(x['message'] for x in check['differences'] if x.get('employee_id')==object_id)
            statements.append([object_id,person['data']['code'],person['data']['name'],*[statement.get(k,'尚未登记') for k in ('gross','deductions','net')],
                statement.get('original_id',''),statement.get('reference',''),differences])
        time_sources={x['record']['id']:x for x in d['sources']['time_items']}
        time_sources.update({x['record']['id']:x for x in check['current_sources']['time_items']})
        current_times={x['record']['id'] for x in check['current_sources']['time_items']}
        time_rows=[['事项ID','原来源版本','事项编号','员工ID','开始日期','结束日期','是否纳入参考','计入依据或排除原因']]
        for object_id in sorted(set(time_sources)|set(d['time_items'])):
            source=time_sources.get(object_id);record=source['record'] if source else None;item=d['time_items'].get(object_id)
            time_rows.append([object_id,record['version'] if record else '',record['data']['code'] if record else '原来源待核对',
                *[record['data'].get(k,'') if record else '' for k in ('employee_id','starts_on','ends_on')],
                '本次不纳入，原记录保留' if object_id not in current_times else '待核对' if not item else
                '原选择纳入，当前须重核' if item['included'] and (not source['usable'] or item.get('source_fingerprint')!=check['current_sources']['fingerprint']) else
                '纳入参考' if item['included'] else '不纳入',item['note'] if item else '尚未核对本轮参考方式'])
        history=[['日期','办理事项','办理人','说明']]+[[x.get('at',x.get('on','')),EVENTS.get(x.get('action'),'原工资办理'),
            (x.get('actor_identity') or {}).get('display_name',x.get('actor','原登记账号')),x.get('note','')] for x in d['history']]
        office_history=[['日期','办理人','说明','原版本']]+[[x['at'],x['actor']['display_name'],x['reason'],x['previous_version']] for x in d.get('office_history',[])]
        originals=[['原件ID','名称','完整性摘要','上传日期','上传说明']]+[[x['id'],x.get('filename','原件待核对'),x.get('sha256',''),x.get('at',''),x.get('reason',x.get('error',''))] for x in snapshot['originals']]
        problems=[['需核对事项']]+[[x] for x in check['problems']]+[[(x.get('name','')+'：' if x.get('name') else '')+x['message']] for x in check['differences']]
        roster=[['原计划ID','采用版本','员工ID','计划编号','期间内开始日期','期间内结束日期','周排班','班次','依据摘要']]+[
            [x['plan_id'],x['version'],x['employee_id'],x['code'],x['effective_starts_on'],x['effective_ends_on'],
                (x.get('schedule') or {}).get('name','单日调班'),(x.get('shift') or {}).get('name','休息安排'),x['basis_sha256']]
            for x in check['current_sources'].get('roster_items',[])]
        attendance_sources={x['attendance_id']:x for x in d['sources'].get('attendance_items',[])}
        attendance_sources.update({x['attendance_id']:x for x in check['current_sources'].get('attendance_items',[])})
        current_attendance={x['attendance_id'] for x in check['current_sources'].get('attendance_items',[])}
        attendance=[['原日记录ID','记录版本','核准版本','员工ID','工作日','工作分钟','迟到分钟','早退分钟','候选加班秒','参考方式','计入依据或排除原因','依据摘要']]
        for object_id in sorted(set(attendance_sources)|set(d.get('attendance_inputs',{}))):
            source=attendance_sources.get(object_id,{});item=d.get('attendance_inputs',{}).get(object_id);metrics=source.get('metrics') or {}
            outcome=('本次不纳入，原记录保留' if object_id not in current_attendance else '待核对' if not item else
                '原选择纳入，当前须重核' if item['included'] and (not source.get('usable') or item.get('source_fingerprint')!=check['current_sources']['fingerprint']) else
                '纳入参考，不自动换算工资' if item['included'] else '不纳入')
            attendance.append([object_id,source.get('version',''),source.get('approved_version',''),source.get('employee_id',''),source.get('work_date',''),
                metrics.get('worked_minutes'),metrics.get('late_minutes'),metrics.get('early_leave_minutes'),metrics.get('candidate_overtime_seconds'),outcome,
                (item or {}).get('note','尚未核对本轮日考勤参考方式'),source.get('basis_sha256','')])
        adopted=[['员工ID','核准测算ID','核准版本','收入','扣款','净额','单位承担','本期个税预扣核对','采用原件ID','计入依据']]
        for employee_id,item in d['employees'].items():
            origin=item.get('compensation')
            if origin:
                adopted.append([employee_id,origin['calculation_id'],origin['approved_version'],
                    *[origin['totals'][k] for k in ('gross','deductions','net','employer')],origin['withholding'],origin['original_id'],item['note']])
        adoption_changes=[['日期','办理','员工ID','原核准测算ID','原项目','原类别','原金额','原依据','更正说明']]
        for event in d['history']:
            if event.get('action') not in {'compensation.adopt','compensation.detach'}:continue
            previous=event.get('previous') or {};origin=previous.get('compensation') or {}
            for line in previous.get('lines',[]):
                adoption_changes.append([event.get('at',event.get('on','')),EVENTS[event['action']],event['employee_id'],origin.get('calculation_id','原人工输入'),
                    line['label'],'收入' if line['category']=='earning' else '扣款',line['amount'],line['original_id'],event['note']])
        from core.salary_slip_sources import STATES as SLIP_STATES
        salary_slips=[['工资条ID','工资条编号','员工ID','当前状态','更正前工资条ID']]+[[x['id'],x['code'],x['employee_id'],SLIP_STATES[x['status']],x['replaces_id'] or '首次编制'] for x in snapshot.get('salary_slips',[])]
        releases=[['原汇总ID','编号','原版本','状态','待缴金额','减少费用','其他扣款待结算','单位承担','分类原件ID','分类依据摘要','已保存办理次数']]
        classification_history=[['原汇总ID','日期','办理','办理人','原因','修改前版本','原待缴','原减少费用','原其他待结算','原分类原件ID']]
        for r in snapshot.get('payroll_releases',[]):
            rd=r['data'];releases.append([r['id'],rd['code'],r['version'],RELEASE_STATES.get(rd['status'],'状态待核对'),rd['withheld'],rd['expense_reduction'],rd.get('other_deductions','旧版本未单列'),rd['employer_contribution'],rd.get('other_original_id') or '',rd.get('other_basis_sha256') or '',len(rd['history'])])
            for event in rd['history']:
                old=event['previous'];classification_history.append([r['id'],event['at'],RELEASE_EVENTS.get(event['action'],'办理记录待核对'),event['actor']['display_name'],event['reason'],event['previous_version'],old['withheld'],old['expense_reduction'],old.get('other_deductions','旧版本未单列'),old.get('other_original_id') or ''])
        return [('批次核对',facts),('人员计入与排除',recipients),('收入扣款依据',lines),('独立结算表',statements),('人事事项参考',time_rows),('排班计划参考',roster),('日考勤参考与排除',attendance),
            ('财务汇总与扣款分类',releases),('扣款分类更正历史',classification_history),
            ('工资条发布与更正',salary_slips),
            ('核准测算采用依据',adopted),('工资采用更正明细',adoption_changes),
            ('工资准备历史',history),('统一账号办理记录',office_history),('工资与结算原件',originals),('待核对事项',problems)]
