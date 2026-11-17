"""A mapped checkout resolves to UNC; Node must stop package lookup here."""
import json
import os
from pathlib import Path
import subprocess


ROOT=Path(__file__).resolve().parents[1]


def test_source_checkout_declares_its_commonjs_package_boundary():
    config=json.loads((ROOT/'package.json').read_text(encoding='utf-8'))
    assert config=={'private':True,'type':'commonjs'}


def test_pinned_node_runs_the_actual_context_runner_from_resolved_source():
    node=Path(os.environ['PRJ002_TEST_NODE_EXECUTABLE'])
    result=subprocess.run([str(node),str(ROOT/'tests/agent_context_runner.js'),
        str(ROOT/'web'),'initial_finance'],capture_output=True,text=True,
        encoding='utf-8',timeout=20)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)==dict(scenario='initial_finance',passed=True,
        real_browser=False,real_provider_calls=0)
