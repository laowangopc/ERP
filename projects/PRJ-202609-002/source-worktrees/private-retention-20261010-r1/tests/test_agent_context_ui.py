"""Real frontend modules; synthetic DOM/API, not a browser acceptance claim."""
import json
import os
from pathlib import Path
import subprocess

import pytest

SCENARIOS=['initial_finance','initial_legal','initial_people','initial_admin','role_cards','legacy_roles',
    'workflow_roles','case_from_main','case_from_record','active_role','active_case','fresh_permission',
    'loading_role','late_role','question_drafts','history_separate','layout_and_wiring',
    'unconfigured','unknown_role','unknown_case','same_active','permission_legacy','permission_workflow',
    'loading_record_submit','logout_late','navigation_late','legacy_retry','draft_role',
    'idle_sections_hidden','review_with_proposal','new_history_choice']

@pytest.mark.parametrize('scenario',SCENARIOS)
def test_single_selected_role_and_case_across_agent_tools(scenario):
    own=Path(__file__).resolve().parents[1]
    web=Path(os.environ.get('PRJ002_TEST_AGENT_CONTEXT_WEB',str(own/'web')))
    node=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
    result=subprocess.run([str(node),str(own/'tests/agent_context_runner.js'),str(web),scenario],
        capture_output=True,text=True,encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)==dict(scenario=scenario,passed=True,real_browser=False,real_provider_calls=0)


def test_workbench_banner_does_not_deny_configured_cloud_processing():
    from html.parser import HTMLParser
    class Banner(HTMLParser):
        def __init__(self):super().__init__();self.inside=False;self.text=[]
        def handle_starttag(self,tag,attrs):
            if tag=='div' and 'test-notice' in dict(attrs).get('class','').split():self.inside=True
        def handle_endtag(self,tag):
            if tag=='div':self.inside=False
        def handle_data(self,data):
            if self.inside:self.text.append(data)
    own=Path(__file__).resolve().parents[1]
    web=Path(os.environ.get('PRJ002_TEST_AGENT_CONTEXT_WEB',str(own/'web')))
    banner=Banner();banner.feed((web/'index.html').read_text(encoding='utf-8'))
    text=''.join(banner.text)
    assert '仅使用测试资料' in text
    assert '未接入云模型' not in text
    assert '云端' in text and '确认' in text


def test_workflow_matching_copy_is_actionable_not_an_obsolete_local_route():
    own=Path(__file__).resolve().parents[1]
    web=Path(os.environ.get('PRJ002_TEST_AGENT_CONTEXT_WEB',str(own/'web')))
    app=(web/'app.js').read_text(encoding='utf-8')
    for obsolete in ['正在检查本机流程匹配','本机模型或规则只给出建议','本机模型流程匹配暂不可用','本机规则匹配暂不可用']:
        assert obsolete not in app
    assert '请先核对匹配结果，再确认是否建立办理记录。' in app
