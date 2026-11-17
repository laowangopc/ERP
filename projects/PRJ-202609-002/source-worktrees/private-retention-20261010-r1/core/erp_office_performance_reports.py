"""Immutable appraisal Excel/Chinese reports with current per-case authority."""
import base64
from copy import deepcopy
from hashlib import sha256
from typing import Literal
from urllib.parse import quote
from uuid import UUID
from fastapi import Depends,Request
from fastapi.responses import Response
from core.erp_business.api import BusinessCommand
from core.erp_business.reporting import Reporting
from core.erp_business.repository import fields,timestamp
from core.erp_attribution_documents import workbook
from core.performance_models import LABELS,ACTION_LABELS
from core.performance_sources import PREFIX,CASE,CHECKIN,digest
from core.store import Conflict,Missing
from core.write_authority import protected_write

REPORT=PREFIX+'report'


class PerformanceReports:
    def __init__(self,performance):
        self.p,self.store=performance,performance.store
        router,auth=performance.router,performance.auth

        @router.post('/cases/{object_id}/reports')
        def create(object_id:UUID,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.create(str(object_id),body,request,identity)

        @router.get('/cases/{object_id}/reports')
        def listing(object_id:UUID,request:Request,before:UUID|None=None,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row=performance.get(str(object_id),CASE,identity,db);mode=performance.case_authority(row,identity,db,'read')
                where="kind=? AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.case_id')=?";args=[REPORT,identity['tenant_id'],row['id']]
                if mode=='self':where+=" AND json_extract(data,'$.audience')='self'"
                if before:
                    prior=db.execute('SELECT rowid FROM records WHERE '+where+' AND id=?',[*args,str(before)]).fetchone()
                    if not prior:raise Missing('报告查询位置已有变化，请从最新报告重新查询。')
                    where+=' AND rowid<?';args.append(prior['rowid'])
                rows=[dict(x) for x in db.execute("SELECT id,json_extract(data,'$.at') AS at,json_extract(data,'$.source_version') AS source_version,json_extract(data,'$.audience') AS audience FROM records WHERE "+where+' ORDER BY rowid DESC LIMIT 101',args)]
            performance.read_guard(request,identity,{str(object_id):mode});return {'items':rows[:100],'next':rows[99]['id'] if len(rows)>100 else None}

        @router.get('/cases/{object_id}/reports/{report_id}/{format}')
        def download(object_id:UUID,report_id:UUID,format:Literal['xlsx','html'],request:Request,identity=Depends(auth.read)):
            with self.store.readonly() as db:
                row,mode=self.authority(str(object_id),str(report_id),identity,db);file=row['data']['files'][format]
                try:raw=base64.b64decode(file['content_base64'],validate=True)
                except (KeyError,TypeError,ValueError):raise Conflict('旧绩效报告内容无法核对，请保留原报告并重新生成。') from None
                if len(raw)!=file['size'] or sha256(raw).hexdigest()!=file['sha256']:raise Conflict('旧绩效报告完整性无法确认，请保留原报告并重新生成。')
            performance.read_guard(request,identity,{str(object_id):mode})
            with self.store.readonly() as db:self.authority(str(object_id),str(report_id),identity,db)
            return Response(raw,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if format=='xlsx' else 'text/html; charset=utf-8',
                headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Content-SHA256':file['sha256'],
                    'Content-Disposition':"attachment; filename*=UTF-8''"+quote('绩效评价报告-'+str(report_id)+'.'+format,safe='')})

    def authority(self,case_id,report_id,identity,db):
        case=self.p.get(case_id,CASE,identity,db);mode=self.p.case_authority(case,identity,db,'read')
        meta=db.execute("SELECT kind,json_extract(data,'$.tenant_id') AS tenant,json_extract(data,'$.case_id') AS owner,json_extract(data,'$.audience') AS audience FROM records WHERE id=?",(report_id,)).fetchone()
        if not meta or meta['kind']!=REPORT or meta['tenant']!=identity['tenant_id'] or meta['owner']!=case_id or mode=='self' and meta['audience']!='self':raise Missing('未找到当前账号可查看的本事项报告。')
        return self.store.get(report_id,db),mode

    def create(self,case_id,body,request,identity):
        fields(body.fields,());key='performance-report:'+digest([identity['tenant_id'],identity['username'],body.key])
        with self.store.readonly() as db:mode=self.p.case_authority(self.p.get(case_id,CASE,identity,db),identity,db,'read')
        def operation(db):
            row=self.p.get(case_id,CASE,identity,db)
            if row['version']!=body.version:raise Conflict('绩效事项已有变化，请刷新后保存新报告。')
            view=self.p.present(row,identity,db)
            if view['mode']!=mode:raise Conflict('可见范围已变化，请重新打开并保存报告。')
            observations=db.execute("SELECT id FROM records WHERE kind=? AND json_extract(data,'$.case_id')=? ORDER BY rowid LIMIT 2001",(CHECKIN,case_id)).fetchall()
            if len(observations)>2000:raise Conflict('原始进度较多，请先安排完整归档报告。')
            cache={};view['checkin_history']=[]
            for observation in observations:
                try:view['checkin_history'].append(self.p.observation(row,observation['id'],db,cache=cache))
                except (Conflict,Missing):view['checkin_history'].append({'id':observation['id'],'error':'原始进度或证明完整性待核对，不计入当前结果。'})
            sheets=self.sheets(view)
            raw={'xlsx':workbook(sheets),'html':Reporting.report_html(sheets).replace('采购与财务中文报告','绩效评价中文报告').replace('采购、库存、应付、付款与总账报告','绩效评价中文报告').encode('utf-8')}
            if any(len(x)>8*1024*1024 for x in raw.values()):raise Conflict('本事项报告较大，请先核对完整归档安排。')
            return self.p.insert(REPORT,{'tenant_id':identity['tenant_id'],'case_id':case_id,'employee_id':row['data']['employee_id'],'source_version':row['version'],
                'audience':mode,'at':timestamp(),'actor':self.p.actor(identity),'reason':body.reason,'snapshot':view,
                'files':{k:{'size':len(v),'sha256':sha256(v).hexdigest(),'content_base64':base64.b64encode(v).decode('ascii')} for k,v in raw.items()}},db)
        def perform(guard):
            def checked():
                current=guard()
                with self.store.readonly() as db:
                    if self.p.case_authority(self.p.get(case_id,CASE,identity,db),identity,db,'read')!=mode:raise Conflict('绩效岗位或员工关联已变化，请重新选择报告范围。')
                    prior=db.execute("SELECT json_extract(result,'$.id') AS id FROM commands WHERE key=?",(key,)).fetchone()
                    if prior:self.authority(case_id,prior['id'],identity,db)
                return current
            def receipt(db):
                result=operation(db)
                return {'id':result['id'],'source_version':result['data']['source_version'],'at':result['data']['at']}
            return self.store.command(key,['performance.report',identity['tenant_id'],identity['username'],case_id,body.model_dump(mode='json')],receipt,guard=checked)
        result=protected_write(self.p.auth,self.p.lock,request,identity,perform,extra_guard=lambda:self.p.p.basic(identity))
        return result

    def sheets(self,view):
        row=view['record'];d=row['data'];cycle=view['cycle'];c=cycle['fields'];check=view['check'];published=d.get('published')
        facts=[['项目','内容'],['工号',view['employee']['data']['code']],['员工',view['employee']['data']['name']],['评价周期',c['name']],
            ['期间',c['starts_on']+' 至 '+c['ends_on']],['事项ID',row['id']],['记录版本',row['version']],['更正轮次',d['round']],
            ['目标确认期限',c['goal_due']],['自评期限',c['self_due']],['主管评价期限',c['manager_due']],
            ['当前状态',LABELS.get(d['status'],'待核对')],['查看范围','本人资料' if view['mode']=='self' else '负责的绩效资料'],
            ['发布结果','当前发布依据一致' if check['published_ready'] else '尚未发布或原结果待重核'],
            ['原发布等级',(published or {}).get('final_grade','尚未发布')],['原发布版本',(published or {}).get('version','')],
            ['计入依据','独立核准且当前依据一致' if check['published_ready'] else '不作为当前核准结果，保留原发布记录'],
            ['排除或待核对原因','；'.join(check['problems']) or ('更正、异议或原结果待重核' if not check['published_ready'] else '')],
            ['自评依据','与当前目标及进度相符' if check.get('self_review_current') else '原自评未形成或与当前目标进度不同；按本周期是否要求自评另核'],
            ['用途','绩效事实及评价核对，不自动换算工资、奖金或法定扣款。']]
        frame=[['组成','权重或上限']]+[['目标权重',c['kpi_weight']],['能力权重',c['competency_weight']],['达成率上限',c['achievement_cap']],['能力满分',c['max_scale']]]
        grades=[['等级','名称','最低分']]+[[x['grade'],x['name'],x['minimum']] for x in c['bands']]
        goals=[['原目标ID','目标','单位','方向','目标值','基线','权重','期限','选用进度ID','实际值','达成率','原件ID','原件摘要','未计入依据']]
        for item in (check.get('basis') or {}).get('goals',[]):
            g=item['goal'];observed=item['observation'];selection=item['selected']
            goals.append([g['id'],g['title'],g['unit'],{'higher':'越高越好','lower':'越低越好','exact':'符合目标值'}[g['direction']],g['target'],g['baseline'],g['weight'],g['due_on'],
                (selection or {}).get('checkin_id',''),(observed or {}).get('value',''),item['achievement'],(observed or {}).get('original_id',''),((observed or {}).get('original') or {}).get('sha256',''),
                '尚未核对实际进度，不当作零分' if item['achievement'] is None else ''])
        excluded=[['原目标ID','排除原因']]+[[x['goal_id'],x['reason']] for x in d['goal_exclusions']]
        ratings=[['评价类别','能力项','分数','评价意见']]
        narratives=[['评价类别','优势','改进事项','发展计划','说明']]
        assessments=[('本人自评',(d.get('self_review') or {}).get('input'))]
        management=(d.get('manager_review') or {}).get('input') if view['mode']=='management' else (published or {}).get('manager_input')
        assessments.append(('主管评价',management))
        names={x['code']:x['name'] for x in c['competencies']}
        for kind,value in assessments:
            if not value:continue
            narratives.append([kind,value['strengths'],value['improvements'],value['development_plan'],value['comment']])
            ratings.extend([[kind,names.get(x['code'],x['code']),x['score'],x['comment']] for x in value['ratings']])
        old=[['核准版本','核准日期','目标得分','能力得分','总分','计算等级','发布等级','校准说明']]
        versions=[]
        for event in d['history']:
            value=event['previous'].get('published')
            if value and all(x['version']!=value['version'] for x in versions):versions.append(value)
        if published and all(x['version']!=published['version'] for x in versions):versions.append(published)
        for value in versions:
            old.append([value['version'],value['at'],value['score']['kpi'],value['score']['competency'],value['score']['overall'],value['score']['raw_grade'],value['final_grade'],(value.get('calibration') or {}).get('explanation','')])
        history=[['日期','处理','原版本','办理人','说明'],[d['created_at'],'登记受评事项','',(d.get('created_by') or {}).get('display_name','绩效经办'),d.get('reason','')]]+[[x['at'],ACTION_LABELS.get(x['action'],'绩效办理'),x['previous_version'],(x.get('actor') or {}).get('display_name','绩效办理'),x.get('reason','')] for x in d['history']]
        originals=[['原件ID','名称','内容摘要','上传日期']]+[[x['id'],x.get('filename','原件待核对'),x.get('sha256',''),x.get('at','')] for x in view['originals']]
        original_progress=[['原始进度ID','原目标ID','原目标名称','原单位','实际日期','原始值','当前采用方式','计入依据或排除原因','依据原件ID','原始内容摘要']]
        selected={x['checkin_id']:x for x in d['progress'].values()};exclusions={x['goal_id']:x['reason'] for x in d['goal_exclusions']}
        for observation in view.get('checkin_history',[]):
            if observation.get('error'):
                original_progress.append([observation['id'],'','','','','','不计入，待核对',observation['error'],'','']);continue
            chosen=observation['id'] in selected
            alternative=d['progress'].get(observation['goal_id'])
            reason=(selected[observation['id']]['reason'] if chosen else exclusions.get(observation['goal_id']) or
                ('本轮采用其他进度；'+alternative['reason'] if alternative else '本轮尚未核对采用本条原始进度'))
            original_progress.append([observation['id'],observation['goal_id'],observation['goal']['title'],observation['goal']['unit'],observation['occurred_on'],observation['value'],
                '本轮选用；是否核准另按发布依据' if chosen else '保留原记录，本轮未选用',reason,observation['original_id'],observation['sha256']])
        return [('本轮事实与计入依据',facts),('核准组成及上限',frame),('核准等级量表',grades),('目标与实际依据',goals),('原目标排除原因',excluded),
            ('原始进度选择与保留',original_progress),('能力项评价',ratings),('评价及发展计划',narratives),('保留的发布版本',old),('修改与处理轨迹',history),('可见依据原件',originals)]
