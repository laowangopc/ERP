"""Retained daily attendance exports in the current office audience."""
import base64
import json
from copy import deepcopy
from datetime import date
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from fastapi import Depends,Request
from fastapi.responses import Response
from pydantic import Field,ValidationError
from core.contracts import Input
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import timestamp
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing
from core.attendance_sources import digest
from core.attendance_models import ISSUE_LABELS,PUNCH_LABELS,ACTION_LABELS
from core import people_authority as access
from core.write_authority import protected_write

KIND='erp_people_attendance_report'


class Filter(Input):
    starts_on:date
    ends_on:date
    employee_id:UUID|None=None
    q:str=Field(default='',max_length=160)
    status:str=Field(default='',max_length=20)


class AttendanceReports:
    def __init__(self,attendance):
        self.a,self.store=attendance,attendance.store
        router,auth=attendance.router,attendance.auth

        @router.post('/reports')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(body,request,identity)

        @router.get('/reports')
        def listing(request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            attendance.p.basic(identity)
            with self.store.readonly() as db:
                staff=attendance.staff(identity)
                where="kind=? AND json_extract(data,'$.tenant_id')=?";args=[KIND,identity['tenant_id']]
                if not staff:
                    own=access.mine(db,identity);where+=" AND json_extract(data,'$.audience')='self' AND json_extract(data,'$.employee_ids[0]')=?"
                    args.append(own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else '')
                if before:
                    old=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not old:raise Missing('历史报告查询位置已变化，请返回最新报告。')
                    where+=' AND rowid<?';args.append(old['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.employee_ids') AS employee_ids,json_extract(data,'$.audience') AS audience,json_extract(data,'$.at') AS at,json_extract(data,'$.filter') AS filters FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
                result=[];ids=[]
                for row in rows[:100]:
                    selected=json.loads(row['employee_ids']);attendance.audience(identity,selected,db,staff=True if row['audience']=='hr' else None);ids+=selected
                    result.append({k:row[k] for k in ('id','at','audience')}|{'filter':json.loads(row['filters'])})
            attendance.read_guard(request,identity,ids,staff)
            return {'items':result,'next':result[-1]['id'] if len(rows)>100 else None}

        @router.get('/reports/{report_id}/{format}')
        def download(report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.authority(str(report_id),identity,db);file=row['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,TypeError,ValueError):raise Conflict('历史考勤报告内容无法核对，请保留原报告并重新生成。') from None
                from hashlib import sha256
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('历史考勤报告完整性无法确认，请保留原报告并重新生成。')
            attendance.p.read_guard(request,identity)
            with self.store.readonly() as db:self.authority(str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('日考勤核对报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,object_id,identity,db):
        self.a.p.basic(identity)
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=KIND or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司可查看的日考勤报告。')
        row=self.store.get(object_id,db)
        self.a.audience(identity,row['data']['employee_ids'],db,staff=True if row['data']['audience']=='hr' else None)
        return row

    def create(self,body,request,identity):
        try:query=Filter.model_validate(body.fields)
        except ValidationError:raise Conflict('请核对考勤报告的日期、员工和状态范围。') from None
        if body.version!=0:raise Conflict('请从新报告入口保存一份独立的考勤快照。')
        staff=self.a.staff(identity);key='attendance-report:'+digest([identity['tenant_id'],identity['username'],body.key])
        def operation(db):
            grid=self.a.listing(identity,db,query.starts_on,query.ends_on,str(query.employee_id) if query.employee_id else None,query.status,query.q)
            ids=sorted({x['employee_id'] for x in grid['items']})
            self.a.audience(identity,ids,db,staff=staff)
            if not ids:raise Conflict('当前范围没有可保存的日考勤记录。')
            facts=[['员工','工作日','核对状态','原日记录ID','记录版本','核准版本','计入依据','排除或待重核原因','工作分钟','迟到分钟','早退分钟','短缺秒','候选加班秒']]
            raw=[['原日记录ID','原打卡ID','时间UTC','类型','处理','排除原因','原始内容SHA256']]
            sources=[['原日记录ID','来源类型','原记录ID','采用版本','当日份额','实际总量','时段开始','时段结束']]
            approvals=[['原日记录ID','保留核准版本','核准日期','原工作分钟','原迟到分钟','原早退分钟','原口径SHA256','当前是否待重核']]
            history=[['原日记录ID','办理日期','动作','修改前版本','办理人','说明']]
            snapshot=[]
            for item in grid['items']:
                row=self.a.get(item['id'],identity,db);d=row['data'];check=self.a.assessment(row,identity,db);m=check['metrics'] or {}
                for event in d['history']:
                    history.append([row['id'],event['at'],ACTION_LABELS.get(event['action'],'考勤办理'),event['previous_version'],event['actor']['display_name'] if staff else '人事办理',event['reason'] if staff else ''])
                included=bool(item['usable']);why='独立核准且当前依据一致' if included else ''
                excluded=check['source_error'] or '；'.join(ISSUE_LABELS.get(x,'原始事实待核对') for x in m.get('issues',[])) or ('更正或依据变更待重核' if check['needs_recheck'] else '异常结案，不作为工资时长')
                if included:excluded=''
                facts.append([item['employee']['data']['code']+' · '+item['employee']['data']['name'],d['work_date'],{'draft':'待核对','pending':'待独立审批','returned':'已退回','approved':'已核准'}[d['status']],row['id'],row['version'],item['approved_version'] or '',why,excluded,
                    m.get('worked_minutes'),m.get('late_minutes'),m.get('early_leave_minutes'),m.get('short_seconds'),m.get('candidate_overtime_seconds')])
                basis=check.get('basis')
                if d.get('approved'):
                    old=d['approved'];om=old['metrics']
                    approvals.append([row['id'],old['version'],old['at'],om.get('worked_minutes'),om.get('late_minutes'),om.get('early_leave_minutes'),old['basis_sha256'],'是' if check['needs_recheck'] else '否'])
                if basis:
                    classified=basis['punches']+[x['punch'] for x in basis['exclusions']]
                    classified_ids={x['id'] for x in classified}
                    unclassified=[self.a.pulse(x,row,identity,db) for x in basis['captured_ids'] if x not in classified_ids]
                    for pulse in classified+unclassified:
                        exclusion=next((x['reason'] for x in basis['exclusions'] if x['punch']['id']==pulse['id']),None)
                        outcome='待归类，不计入' if pulse['id'] not in classified_ids else '排除' if exclusion else '选用（不自动换算工资）'
                        raw.append([row['id'],pulse['id'],pulse['occurred_at'],PUNCH_LABELS[pulse['type']],outcome,exclusion or '',pulse['sha256']])
                    for plan in basis['roster']['plans']:sources.append([row['id'],'排班计划',plan['id'],plan['version'],'','','',''])
                    for source in basis['leave_links']+basis['extra_time']:
                        sources.append([row['id'],{'leave':'实际请假','overtime':'实际加班','attendance_correction':'考勤更正'}[source['category']],source['time_request_id'],source['version'],source.get('days',''),source['actual_quantity'],source.get('starts_at',''),source.get('ends_at','')])
                # Export current facts and the effective old approval independently.
                # No raw file bytes, free HR notes or private employment documents.
                snapshot.append({'attendance_id':row['id'],'version':row['version'],'employee_id':d['employee_id'],'work_date':d['work_date'],
                    'status':d['status'],'metrics':check['metrics'],'basis_sha256':check.get('basis_sha256'),'needs_recheck':check['needs_recheck'],
                    'approved':{k:deepcopy(d['approved'][k]) for k in ('version','at','metrics','basis_sha256','usable')} if d.get('approved') else None})
            sheets=[('查询范围与口径',[['项目','内容'],['开始日期',query.starts_on.isoformat()],['结束日期',query.ends_on.isoformat()],['员工数',len(ids)],
                ['口径','原始事实、当日核对和旧核准版本分别保留；候选加班和短缺不自动换算工资。'],['缺失日','本报告不把未登记工作日推定为正常出勤或旷工。']]),
                ('日考勤核对',facts),('打卡选择与排除',raw),('原事项与排班关联',sources),('保留原核准结果',approvals),('考勤处理轨迹',history)]
            from hashlib import sha256
            files={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','日考勤核对中文报告').replace('采购、库存、应付、付款与总账报告','日考勤核对中文报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in files.values()):raise Conflict('本次考勤报告较大，请缩小人员或日期范围。')
            return self.a.insert(KIND,{'tenant_id':identity['tenant_id'],'audience':'hr' if staff else 'self','employee_ids':ids,'filter':query.model_dump(mode='json'),
                'actor':self.a.actor(identity),'at':timestamp(),'reason':body.reason,'snapshot':snapshot,'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),
                    'content_base64':base64.b64encode(v).decode('ascii')} for k,v in files.items()}},db)
        def perform(guard):
            def checked():
                current=guard()
                if self.a.staff(identity)!=staff:raise Conflict('人事岗位已变化，请重新选择报告范围。')
                with self.store.readonly() as db:
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(old['id'],identity,db)
                return current
            return self.store.command(key,['attendance.report',identity['tenant_id'],identity['username'],body.model_dump(mode='json')],operation,guard=checked)
        row=protected_write(self.a.auth,self.a.lock,request,identity,perform,extra_guard=lambda:self.a.p.basic(identity))
        return {'id':row['id'],'at':row['data']['at']}
