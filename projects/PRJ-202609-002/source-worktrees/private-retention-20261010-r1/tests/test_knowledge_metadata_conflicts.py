"""Ambiguous flat frontmatter must never become a verified knowledge source."""
from hashlib import sha256
import pytest
from agents.knowledge import _metadata
from tests.test_knowledge_governance import setup_gateway, search
from tests.test_agent_knowledge import item


RAW = '---\n版本: v1.0\n状态: 生效\n事实截至: 2026-09-24\n最后更新: 2026-09-24\n---\n# 知识治理\n批准后更新索引。\n'
CONFLICTS = [('状态','已废止',True),('状态','当前有效',False),('状态','生效',False),
             ('版本','v2.0',True),('版本','v2.0',False),('版本','v1.0',False),
             ('事实截至','2026-08-01',True),('事实截至','2026-10-01',False),
             ('最后更新','2026-10-01',False)]


def repeat(text,key,value,before):
    lines=text.splitlines()
    position=next(i for i,line in enumerate(lines) if line.startswith(key+':'))
    lines.insert(position if before else position+1,key+': '+value)
    return '\n'.join(lines)+'\n'


def rebind(n):
    row=item(n['file'])
    line=n['file'].read_text(encoding='utf-8').splitlines().index('批准后更新索引。')+1
    row.update(start_line=line,end_line=line,citation=row['source_path']+':'+str(line))
    n['rows'][:]=[row]


@pytest.mark.parametrize('key,value,before',CONFLICTS)
def test_duplicate_metadata_is_refused_even_when_last_value_looks_current(key,value,before):
    assert _metadata(repeat(RAW,key,value,before).encode()) is None


def test_duplicate_key_with_surrounding_whitespace_is_refused():
    raw=RAW.replace('状态: 生效',' 状态 : 已废止\n状态: 生效')
    assert _metadata(raw.encode()) is None


def test_duplicate_unrecognised_metadata_is_not_silently_selected():
    raw=RAW.replace('版本: v1.0','维护者: 合成人员甲\n维护者: 合成人员乙\n版本: v1.0')
    assert _metadata(raw.encode()) is None


@pytest.mark.parametrize('bom,crlf',[(False,False),(True,False),(False,True),(True,True)])
def test_unambiguous_UTF8_BOM_and_CRLF_remain_supported(bom,crlf):
    text=RAW.replace('\n','\r\n') if crlf else RAW
    raw=(b'\xef\xbb\xbf' if bom else b'')+text.encode()
    assert _metadata(raw)=={'version':'v1.0','as_of':'2026-09-24'}


def test_unambiguous_last_update_fallback_remains_supported():
    raw=RAW.replace('事实截至: 2026-09-24\n','').encode()
    assert _metadata(raw)=={'version':'v1.0','as_of':'2026-09-24'}


@pytest.mark.parametrize('key,value,before',CONFLICTS[:8])
def test_conflicting_source_is_not_shown_or_sent_to_answer_model(tmp_path,key,value,before):
    n=setup_gateway(tmp_path)
    n['file'].write_text(repeat(RAW,key,value,before),encoding='utf-8')
    rebind(n)
    before_bytes=n['file'].read_bytes()
    response=search(n)
    assert response.status_code==200,response.text
    assert response.json()['results']==[] and response.json()['skipped']==1
    assert n['models']==[]
    assert n['file'].read_bytes()==before_bytes


@pytest.mark.parametrize('key,value,before',[('状态','已废止',True),('状态','生效',False),('版本','v2.0',False)])
def test_ambiguous_governance_index_refuses_before_retrieval(tmp_path,key,value,before):
    n=setup_gateway(tmp_path)
    n['index'].write_text(repeat(n['index'].read_text(encoding='utf-8'),key,value,before),encoding='utf-8')
    original=n['index'].read_bytes()
    response=search(n)
    assert response.status_code==503,response.text
    assert n['retrievals']==[] and n['models']==[]
    assert n['index'].read_bytes()==original
    assert 'Traceback' not in response.text and str(n['index']) not in response.text


@pytest.mark.parametrize('key,value',[('状态','已废止'),('版本','v0.1'),('事实截至','2026-01-01')])
def test_unchanged_hash_does_not_make_ambiguous_metadata_current(tmp_path,key,value):
    n=setup_gateway(tmp_path)
    n['file'].write_text(repeat(RAW,key,value,True),encoding='utf-8')
    rebind(n)
    gateway=n['app'].state.agent_hub.knowledge
    _,binding=gateway._catalog()
    candidate={**n['rows'][0],'version':'v1.0','as_of':'2026-09-24','catalog_hash':binding}
    original_hash=sha256(n['file'].read_bytes()).hexdigest()
    assert gateway.still_current([candidate]) is False
    assert sha256(n['file'].read_bytes()).hexdigest()==original_hash


def test_unambiguous_registered_source_still_has_a_verified_answer(tmp_path):
    n=setup_gateway(tmp_path)
    response=search(n)
    assert response.status_code==200,response.text
    assert len(response.json()['results'])==1 and len(n['models'])==1
