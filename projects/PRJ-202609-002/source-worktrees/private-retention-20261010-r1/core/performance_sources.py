"""Typed appraisal source snapshots, evidence and current published readiness."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from core.store import Conflict,Missing,encoded
from core import people_authority as access
from core import performance_rules as rules

PREFIX='erp_people_performance_'
CYCLE=PREFIX+'cycle'
CASE=PREFIX+'case'
CHECKIN=PREFIX+'checkin'


def digest(value):return sha256(encoded(value).encode()).hexdigest()


class PerformanceSources:
    def original(self,row,object_id,db,*,shared=False,cache=None):
        key=(row['id'],object_id)
        if cache is not None and key in cache:meta=deepcopy(cache[key])
        else:
            meta,_=self.files.read(row['id'],object_id,db)
            if cache is not None:cache[key]=deepcopy(meta)
        if shared and meta.get('employee_visible') is not True:raise Conflict('该事实需供本人核对，请选择已向本人提供的依据原件。')
        return {k:deepcopy(meta[k]) for k in ('id','filename','size','sha256','actor','employee_visible')}

    def observation(self,row,object_id,db,*,cache=None):
        meta=db.execute("SELECT kind,json_extract(data,'$.case_id') AS owner FROM records WHERE id=?",(object_id,)).fetchone()
        if not meta or meta['kind']!=CHECKIN or meta['owner']!=row['id']:raise Missing('进度不属于本绩效事项，请重新核对。')
        raw=self.store.get(object_id,db);d=raw['data']
        if raw['version']!=1 or d['tenant_id']!=row['data']['tenant_id'] or digest({k:v for k,v in d.items() if k!='sha256'})!=d['sha256']:
            raise Conflict('原始进度完整性待核对，请保留记录并联系经办人。')
        original=self.original(row,d['original_id'],db,shared=True,cache=cache)
        if original['sha256']!=d['original']['sha256']:raise Conflict('进度依据与原登记不一致，请保留原记录并重新核对。')
        return {'id':raw['id'],**deepcopy(d)}

    def base(self,row,identity,db):
        d=row['data'];cycle=self.get(d['cycle_id'],CYCLE,identity,db);c=cycle['data']
        if not c.get('approved_version'):raise Conflict('绩效周期尚未核准，请先处理原周期。')
        person=access.employee(self.store,d['employee_id'],identity['tenant_id'],db)
        employee=person['data'];f=c['fields'];problems=[];goals=[]
        eligible=employee['start']<=f['ends_on'] and (not employee.get('end') or employee['end']>=f['starts_on'])
        if not eligible:problems.append('本员工任职期间与评价周期不相交，请核对档案和原事项。')
        if d.get('plan') is None:problems.append('本轮目标方案尚未独立核准。')
        elif d['plan']['goal_sha256']!=digest(d['goals']) or d['plan']['cycle_approved_version']!=c['approved_version']:
            problems.append('目标或周期与本轮核准方案不一致，请申请更正后重新核准。')
        if bool(d['goals'])!=bool(f['kpi_weight']):problems.append('目标与本周期绩效组成不相符，请核对目标方案。')
        proof_cache={}
        for goal in d['goals']:
            selected=d['progress'].get(goal['id']);observation=None;value=None
            if selected:
                observation=self.observation(row,selected['checkin_id'],db,cache=proof_cache)
                if observation['goal_id']!=goal['id'] or observation['goal']['unit']!=goal['unit'] or selected['goal_sha256']!=digest(goal):
                    problems.append(goal['title']+'：原进度与当前目标或单位不一致，须重新核对。')
                elif not f['starts_on']<=observation['occurred_on']<=f['ends_on']:
                    problems.append(goal['title']+'：原实际进度不在本周期内。')
                else:value=observation['value']
            score=rules.achievement(goal,value,f['achievement_cap'])
            goals.append({'goal':deepcopy(goal),'selected':deepcopy(selected),'observation':observation,
                'achievement':str(score) if score is not None else None})
        summary=rules.kpi_score([{'weight':x['goal']['weight'],'achievement':x['achievement']} for x in goals])
        if f['kpi_weight'] and not summary['is_weight_valid']:problems.append('本轮目标权重合计尚未达到百分之百。')
        if f['kpi_weight'] and summary['unscored_goals']:problems.append('还有目标未核对实际进度，不能以零分或其他目标代替。')
        basis={'tenant_id':identity['tenant_id'],'employee_id':d['employee_id'],'employment_overlaps':eligible,
            'cycle_id':cycle['id'],'cycle_approved_version':c['approved_version'],'cycle_fields':deepcopy(f),
            'round':d['round'],'plan':deepcopy(d.get('plan')),'goals':goals,'exclusions':deepcopy(d['goal_exclusions'])}
        return {'basis':basis,'sha256':digest(basis),'kpi':summary,'problems':problems,'cycle':cycle,'employee':access.public_employee(person)}

    def assessment_input(self,row,value,base,db,*,shared=False):
        f=base['cycle']['data']['fields'];ratings=value['ratings']
        expected={x['code'] for x in f['competencies']}
        if {x['code'] for x in ratings}!=expected:raise Conflict('请按本周期的全部能力项填写评价，不增加或省略能力项。')
        if any(rules.number(x['score'])>f['max_scale'] for x in ratings):raise Conflict('能力评分超过本周期量表，请核对原评分。')
        proofs=[self.original(row,x,db,shared=shared) for x in value['original_ids']]
        competency=rules.competency_score(f['competencies'],ratings,f['max_scale']) if f['competency_weight'] else None
        overall=rules.overall_score(base['kpi']['final'],competency,f['kpi_weight'],f['competency_weight'])
        return {'kpi':base['kpi']['final'],'competency':str(competency) if competency is not None else None,'overall':str(overall) if overall is not None else None,
            'raw_grade':rules.grade(overall,f['bands']),'proofs':proofs}

    def evaluate(self,row,identity,db):
        base=self.base(row,identity,db);d=row['data'];f=base['cycle']['data']['fields'];problems=list(base['problems'])
        if f['ends_on']>self.today().isoformat():problems.append('本周期尚未结束，当前可跟踪进度，不能发布最终结果。')
        own=d.get('self_review');self_basis=None
        if f['include_self_review']:
            if not own or own['source_sha256']!=base['sha256']:problems.append('本轮自评尚未完成或依据已变化，请本人重新核对或凭签署依据代录。')
            else:
                own_score=self.assessment_input(row,own['input'],base,db,shared=True)
                if own_score!=own['score']:problems.append('自评采用的评分或原件依据不一致，请重新核对原自评。')
                signed=self.original(row,own['signed_original_id'],db,shared=True) if own.get('signed_original_id') else None
                self_basis={'review':deepcopy(own),'verified_score':own_score,'signed_proof':signed}
        manager=d.get('manager_review');score=None;stamp=None;calibrated=None
        if not manager:problems.append('主管评价尚未填写。')
        else:
            if manager['source_sha256']!=base['sha256']:problems.append('主管评价采用的目标或进度已有变化，请主管重新核对。')
            score=self.assessment_input(row,manager['input'],base,db)
            stamp=digest({'source_sha256':base['sha256'],'input':manager['input'],'proofs':score['proofs'],'actor':manager['actor'],'required_self_review':self_basis})
            if score['overall'] is None or score['raw_grade'] is None:problems.append('绩效组成或等级依据尚不完整，不能发布最终结果。')
            calibration=d.get('calibration')
            if calibration:
                self.original(row,calibration['original_id'],db)
                if calibration['evaluation_sha256']!=stamp:problems.append('等级校准后评价依据已有变化，请重新核对校准或取消本次校准。')
                if calibration['grade'] not in {x['grade'] for x in f['bands']}:problems.append('校准等级不在核准量表内。')
                calibrated=calibration['grade']
        return {**base,'score':score,'evaluation_sha256':stamp,'final_grade':calibrated or (score or {}).get('raw_grade'),'problems':problems,
            'self_review_current':bool(own and own['source_sha256']==base['sha256'])}

    def published_ready(self,row,identity,db):
        d=row['data'];old=d.get('published')
        try:
            result=self.evaluate(row,identity,db)
            subjects=access.subject_actors(db,d['employee_id'])
            stale=bool(old and (old['source_sha256']!=result['sha256'] or old['evaluation_sha256']!=result['evaluation_sha256'] or
                old['actor']['username'] in subjects or old['manager_actor']['username'] in subjects or old['score']!=result['score'] or
                old['final_grade']!=result['final_grade'] or old.get('sha256')!=digest({k:v for k,v in old.items() if k!='sha256'})))
            ready=bool(old and not stale and not result['problems'] and d['status'] in {'published','acknowledged','closed'})
            return {**result,'published_ready':ready,'published_needs_recheck':not ready,'stale_published':stale,'source_error':None}
        except (Conflict,Missing,ValueError,ArithmeticError,KeyError,TypeError) as error:
            return {'basis':None,'kpi':None,'score':None,'problems':['原目标、进度或评价依据待核对，请保留原结果并联系经办人。'],
                'published_ready':False,'published_needs_recheck':True,'stale_published':bool(old),'source_error':str(error)}
