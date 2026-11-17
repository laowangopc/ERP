"""Retained company and explicitly verified platform-subject links for candidates."""
from hashlib import sha256
from core.store import Conflict,Missing,Store,encoded

SCOPE='erp_candidate_scope'
BINDING='erp_candidate_account'


def row(db,kind,dedupe):
    raw=db.execute('SELECT * FROM records WHERE kind=? AND dedupe=?',(kind,dedupe)).fetchone()
    return Store.row(raw) if raw else None


def tenant(candidate,db):
    value=candidate['data'].get('office_tenant_id');linked=row(db,SCOPE,'office-candidate:'+candidate['id'])
    if linked:
        if value is not None and value!=linked['data']['tenant_id']:raise Conflict('候选人公司归属不一致，请核对原分配。')
        value=linked['data']['tenant_id']
    return value


def candidate(store,object_id,company,db):
    value=store.get(object_id,db)
    if value['kind']!='recruitment_candidate' or tenant(value,db)!=company:raise Missing('未找到本公司候选人，请联系管理员核对旧记录归属。')
    return value


def binding(db,object_id,company=None):
    value=row(db,BINDING,'office-candidate-account:'+object_id)
    if value and (value['data'].get('candidate_id')!=object_id or company is not None and value['data'].get('tenant_id')!=company):raise Conflict('候选人账号关系归属不一致，请核对原分配。')
    return value


def subjects(db,object_id):
    value=binding(db,object_id)
    if not value:return set()
    d=value['data'];actors={d['actor']}
    for event in d['history']:actors.update(x for x in (event.get('previous_actor'),event.get('subject_actor')) if x)
    return actors


def identity_fingerprint(value):
    return sha256(encoded([value['data']['code'],value['data']['name']]).encode()).hexdigest()
