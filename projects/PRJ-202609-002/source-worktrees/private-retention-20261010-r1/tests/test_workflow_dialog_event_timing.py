"""Queued native dialog-close timing; reuse every original public-flow assertion."""
import ast
import json
from pathlib import Path
import shutil
import subprocess

import pytest


def queued_close_runner(root):
    original = root / 'tests/test_workflow_write_continuation_ui.py'
    tree = ast.parse(original.read_text(encoding='utf-8'))
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'RUNNER'
                           for target in node.targets)]
    assert len(assignments) == 1
    runner = ast.literal_eval(assignments[0].value)
    replacements = {
        "detail.showModal=()=>{detail.open=true;};detail.close=()=>{detail.open=false;for(const fn of detail.listeners.close||[])fn({target:detail});};":
        "const closeQueue=[];detail.showModal=()=>{detail.open=true;};detail.close=()=>{detail.open=false;for(const fn of detail.listeners.close||[])closeQueue.push(()=>fn({target:detail}));};",
        "if(later){primary.resolve(reply(resultRow()));await flush();assert.equal(later.seen,1,'Current success must continue the actual saved-record/list read');}":
        "if(later){primary.resolve(reply(resultRow()));await flush();assert.equal(later.seen,1,'Current success must continue the actual saved-record/list read');}\nfor(const callback of closeQueue.splice(0))callback();await flush();",
        "else await applyTransition();\n  const before=snap(),requestCount=requests.length;":
        "else await applyTransition();\n  for(const callback of closeQueue.splice(0))callback();await flush();\n  const before=snap(),requestCount=requests.length;",
    }
    for old, new in replacements.items():
        assert runner.count(old) == 1, 'Reuse the exact original event host'
        runner = runner.replace(old, new)
    return runner


CASES = [(operation, 'list', transition, outcome, domain)
         for operation in ('action', 'create', 'template-publish', 'feedback-create')
         for domain in ('finance', 'legal', 'people', 'admin')
         for transition in ('normal', 'current-error', 'close', 'other-id',
                            'foreign-dialog', 'domain-roundtrip', 'logout-login')
         for outcome in (('success',) if transition == 'normal' else
                         ('error',) if transition == 'current-error' else
                         ('success', 'error'))]


@pytest.mark.parametrize('operation,stage,transition,outcome,domain', CASES)
def test_acknowledged_save_survives_queued_close_without_reposting(
        operation, stage, transition, outcome, domain):
    node = shutil.which('node')
    assert node, 'Existing Node required; no dependency install or skipping'
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, '-e', queued_close_runner(root), str(root), operation, stage,
         transition, outcome, domain], capture_output=True, text=True,
        encoding='utf-8', timeout=20)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    assert json.loads(result.stdout) == {
        'actual_app_and_workflow': True, 'operation': operation, 'stage': stage,
        'transition': transition, 'outcome': outcome, 'domain': domain,
        'commands': 1, 'real_network_calls': 0,
        'browser_or_visual_acceptance': False}
