"""Immutable roster-plan reports; current HR/personal audience checked before bytes."""
import base64
import json
from datetime import date
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends,Request
from fastapi.responses import Response
from pydantic import Field
from core.contracts import Input
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import timestamp
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing,encoded
from core import people_authority as access
from core.write_authority import protected_write

KIND='erp_people_roster_report'


class Filter(Input):
    starts_on:date
    ends_on:date
    employee_id:UUID|None=None
    q:str=Field(default='',max_length=160)


class RosterReports:
    def __init__(self,roster):
        self.r,self.auth,self.store=roster,roster.auth,roster.store
        router,auth=roster.router,roster.auth

        @router.post('/reports')
        def create(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(body,request,identity)

        @router.get('/reports')
        def reports(request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            roster.p.basic(identity)
            with self.store.readonly() as db:
                sql="kind=? AND json_extract(data,'$.tenant_id')=?";args=[KIND,identity['tenant_id']]
                if not roster.staff(identity):
                    own=access.mine(db,identity)
                    sql+=" AND json_extract(data,'$.audience')='self' AND json_extract(data,'$.employee_ids[0]')=?"
                    args.append(own['data']['employee_id'] if own and 'BUSINESS_USER' in identity['roles'] else '')
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+sql+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('报告查询位置已有变化，请返回最新报告重新查询。')
                    sql+=' AND rowid<?';args.append(prior['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.employee_ids') AS ids,json_extract(data,'$.audience') AS audience,json_extract(data,'$.at') AS at,json_extract(data,'$.snapshot.starts_on') AS starts_on,json_extract(data,'$.snapshot.ends_on') AS ends_on FROM records WHERE "+sql+' ORDER BY rowid DESC LIMIT 101',args)]
                page=rows[:100]
                result=[]
                for row in page:
                    roster.audience(identity,json.loads(row['ids']),db,staff=True if row['audience']=='hr' else None)
                    result.append({k:row[k] for k in ('id','at','starts_on','ends_on','audience')})
            roster.p.read_guard(request,identity)
            with self.store.readonly() as db:
                for row in page:roster.audience(identity,json.loads(row['ids']),db,staff=True if row['audience']=='hr' else None)
            return {'items':result,'next':page[-1]['id'] if len(rows)>100 else None}

        @router.get('/reports/{report_id}/{format}')
        def download(report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=self.authority(str(report_id),identity,db);file=row['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,ValueError,TypeError):raise Conflict('历史排班报告无法核对，请保留原报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('历史排班报告完整性无法确认，请保留原报告并重新生成。')
            roster.p.read_guard(request,identity)
            with self.store.readonly() as db:self.authority(str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('排班计划报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,report_id,identity,db):
        self.r.p.basic(identity)
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=KIND or meta['tenant']!=identity['tenant_id']:raise Missing('未找到当前公司可查看的排班报告。')
        row=self.store.get(report_id,db)
        self.r.audience(identity,row['data']['employee_ids'],db,staff=True if row['data']['audience']=='hr' else None)
        return row

    def create(self,body,request,identity):
        from pydantic import ValidationError
        try:query=Filter.model_validate(body.fields)
        except ValidationError:raise Conflict('请核对报告日期和人员范围。') from None
        key='office-roster-report:'+sha256(encoded([identity['tenant_id'],identity['username'],body.key]).encode()).hexdigest()
        staff=self.r.staff(identity)
        def report_guard(guard):
            def check():
                current=guard()
                if self.r.staff(identity)!=staff:raise Conflict('人事岗位已变化，请重新选择报告范围。')
                with self.store.readonly() as db:
                    old=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if old:self.authority(old['id'],identity,db)
                return current
            return check
        def operation(db):
            grid=self.r.calendar(identity,query.starts_on,query.ends_on,db,str(query.employee_id) if query.employee_id else None,query.q)
            ids=[x['employee']['id'] for x in grid['employees']]
            self.r.audience(identity,ids,db,staff=staff)
            if not ids:raise Conflict('当前范围没有可保存的排班，请重新选择人员和日期。')
            rows=[['工号','姓名','工作日','安排','班次','开始','结束','跨夜','休息分钟','标准分钟','依据类型','原计划编号','原计划ID','采用版本']]
            for person in grid['employees']:
                for cell in person['days']:
                    shift=cell['shift']['data']['fields'] if cell['shift'] else None
                    rows.append([person['employee']['data']['code'],person['employee']['data']['name'],cell['work_date'],
                        '不在任职期间' if cell['source']=='outside_employment' else '未排班' if cell['source']=='none' else '节假日安排' if cell['holiday'] else '休息' if cell['is_day_off'] else '工作',
                        shift['name'] if shift else '',shift['starts_at'] if shift else '',shift['ends_at'] if shift else '',
                        '是' if shift and shift['crosses_midnight'] else '',shift['break_minutes'] if shift else '',shift['standard_minutes'] if shift else '',
                        {'override':'单日调班','schedule':'周排班','none':'未分配','outside_employment':'任职日期'}[cell['source']],
                        '；'.join(x['code'] for x in cell['plans']),'；'.join(x['id'] for x in cell['plans']),'；'.join(str(x['version']) for x in cell['plans'])])
            sheets=[('排班计划范围',[['项目','内容'],['开始日期',grid['starts_on']],['结束日期',grid['ends_on']],['员工人数',len(ids)],['范围','人事办理' if staff else '本人安排']]),('已核准排班与原依据',rows)]
            raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','排班计划中文报告').replace('采购、库存、应付、付款与总账报告','排班计划中文报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in raw.values()):raise Conflict('排班报告较大，请缩小人员或日期范围。')
            return self.r.insert('report',{'tenant_id':identity['tenant_id'],'audience':'hr' if staff else 'self','employee_ids':ids,'at':timestamp(),
                'actor':self.r.actor(identity),'reason':body.reason,'snapshot':grid,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in raw.items()}},db)
        result=protected_write(self.auth,self.r.lock,request,identity,
            lambda guard:self.store.command(key,['roster.report',identity['tenant_id'],identity['username'],body.model_dump(mode='json')],operation,guard=report_guard(guard)),
            extra_guard=lambda:self.r.p.basic(identity))
        return {'id':result['id'],'at':result['data']['at']}
