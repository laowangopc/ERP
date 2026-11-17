"""Bounded, owner-selected history guidance without reading today's native data."""
from hashlib import sha256

from core.store import Conflict, encoded

LIFECYCLE_CODES=frozenset({'B-08-PROBATION','B-08-ASSIGNMENT','B-08-LABOR'})
MAX_ITEMS=40
MAX_EVENTS=4096
BOUNDARY='只依据这条流程保存的历史记录；没有发送模型、读取今天的业务原件或修改办理结果。旧确认不代表当前仍有效，也不证明资料真实、批准权限或专业审核。'


def _record(engine,case_id,db):
    expected=engine.domain+(':production' if engine.mode=='production' else '')+':workflow'
    rows=db.execute('SELECT domain FROM identity').fetchall()
    if len(rows)!=1 or rows[0][0]!=expected:
        raise Conflict('办理历史的资料来源暂不能核对，请打开原办理记录检查。')
    row=engine._typed(case_id,'workflow_case',db)
    events=[dict(item) for item in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq LIMIT ?',
        (case_id,MAX_EVENTS+1))]
    if len(events)>MAX_EVENTS or [item['version'] for item in events]!=list(range(1,row['version']+1)):
        raise Conflict('办理历史暂不能完整核对，请打开原办理记录检查。')
    for item in events:
        expected=sha256(encoded([engine.domain,case_id,item['action'],item['version'],item['at'],item['previous']]).encode('utf-8')).hexdigest()
        if expected!=item['digest']:
            raise Conflict('办理历史的关联记录暂不能核对，请打开原办理记录检查。')
    return row


def history_bundle(engine,case_id):
    """Return a raw workflow row internally and a minimal owner-facing projection.

    B-08 uses the existing full capture/original verifier in the same transaction.
    Other SOPs expose step records only and never claim retained historical files.
    """
    with engine._lock(),engine.store.connect() as db:
        row=_record(engine,case_id,db);data=row['data']
        labels={step['key']:step['title'] for step in data['definition']['steps']}
        lifecycle=engine.domain=='people' and data['definition']['code'] in LIFECYCLE_CODES
        items=[];retained=originals=missing=0;observation_pins=[]
        if lifecycle:
            from core.people_lifecycle_history import read_history
            saved=read_history(engine,case_id,db)
            observations={item['id']:item for item in saved['observations']}
            for reference in saved['confirmations']:
                observation=observations[reference['id']];body=observation['data']
                items.append(dict(id=observation['id'],key=reference['step'],label=labels[reference['step']],
                    location=reference['location'],at=body['receipt']['at'],version=body['case_version'],retained=True))
                observation_pins.append(dict(id=observation['id'],sha256=sha256(encoded(body).encode('utf-8')).hexdigest()))
            for index,reference in enumerate(saved['missing_retention']):
                items.append(dict(id=case_id+'-missing-'+str(index),key=reference['step'],label=labels[reference['step']],
                    location=reference['location'],at=reference['at'],version=None,retained=False))
            retained=len(observations);originals=len(saved['originals']);missing=len(saved['missing_retention'])
        else:
            for key,step in data['steps'].items():
                records=[('previous',item) for item in step['history']]+[('current',step)]
                for index,(location,item) in enumerate(records):
                    if item['status'] not in {'done','skipped'}:continue
                    result=item.get('result') or {}
                    items.append(dict(id=case_id+'-'+key+'-'+str(index),key=key,label=labels[key],
                        location=location,at=result.get('at'),version=None,retained=False))
        items.sort(key=lambda item:(item['at'] or '',item['id']))
        previous=sum(item['location']=='previous' for item in items)
        summary=dict(confirmed=len(items),previous=previous,retained=retained,originals=originals,
            missing_retention=missing,raw_retention_supported=lifecycle,omitted=max(0,len(items)-MAX_ITEMS))
        displayed=items[-MAX_ITEMS:]
        evidence=[dict(kind='workflow_history',case_id=case_id,id=item['id'],key=item['key'],
            label=item['label']+(' · 旧确认，已退回或改选' if item['location']=='previous' else ' · 保存的确认记录'),
            version=item['version'] or row['version']) for item in displayed]
        answer=f"这条流程保存了 {len(items)} 次步骤确认记录，其中 {previous} 次已退回或改选，不能直接沿用。"
        if lifecycle:
            answer+=f' 当时资料已留存 {retained} 次，直接引用原件 {originals} 份。'
            if missing:answer+=f' 另有 {missing} 次旧确认未留存当时资料，不能用今天的原件补填。'
        else:answer+=' 此摘要只核对办理记录，不代表各次确认的历史原件已经留存。'
        answer+=' 历史记录不代表当前业务状态或专业审核结论。'
        if summary['omitted']:answer+=f" 以下仅展示最近 {MAX_ITEMS} 条依据，其余请打开办理记录查看。"
        source_token=sha256(encoded(dict(case_id=case_id,version=row['version'],summary=summary,
            observations=observation_pins,items=items)).encode('utf-8')).hexdigest()
        guided=dict(focus='history',case=dict(id=case_id,title=data['title'],status=data['status'],version=row['version']),
            answer=answer,evidence=evidence,history_items=displayed,history_summary=summary,
            next_steps=['打开这条办理记录查看各次确认与退回原因']+(
                ['打开“当时核对资料”，对照直接引用的原件'] if lifecycle else
                ['需要原件时，回到原业务台账核对；不要用当前资料替代当时依据']),
            historical_only=True,current_native_validated=False,professional_approval_verified=False,
            source_authenticity_verified=False,requires_human_confirmation=True,mutated=False,data_boundary=BOUNDARY)
        return row,guided,source_token


def guide_history(engine,case_id):
    return history_bundle(engine,case_id)[1]
