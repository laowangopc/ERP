"""Synthetic-only browser fixture for the Harness approval-gate journey.

This is a test controller, not a production Harness adapter. It creates one
generic active admin workflow with a record-only step, then exercises the
real Harness conversation/proposal/approval/execution routes through the UI.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import uvicorn

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app import create_app
from agents.harness_case_tools import bound_source
from core.workflow_catalog import catalog
from core.workflow_models import CaseCreate, Definition, TemplateAction, TemplateCreate


PASSWORD = "Synthetic-Test-2026!"


class ControllerWorker:
    def __init__(self, values, app):
        self.values = values
        self.app = app
        self.alive = True

    def ask(self, _question):
        case = self.app.state.workflows[self.values["domain"]].case(self.values["case_id"])
        ready = case["ready_steps"]
        if not ready:
            raise RuntimeError("fixture case has no ready step")
        answer = json.dumps({
            "format": "function-harness-step-proposal/1",
            "domain": self.values["domain"],
            "case_id": case["id"],
            "case_version": case["version"],
            "source_token": bound_source(self.values["domain"], case),
            "step": ready[0],
            "reason": "合成材料已填写，可由本人核对后登记结果。",
        }, ensure_ascii=False, separators=(",", ":"))
        return {
            "status": "completed",
            "answer": answer,
            "events": [{"type": "controller-test-only"}],
            "source_token": bound_source(self.values["domain"], case),
            "case_version": case["version"],
        }

    def cancel(self):
        return None

    def close(self):
        self.alive = False


def prepare(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "SYNTHETIC_ONLY"
    if not marker.exists():
        marker.write_text("function-agents-integration/1\n", encoding="utf-8")


def build_app(root: Path):
    prepare(root)
    app = create_app(root, password=PASSWORD, mode="synthetic-only")
    engine = app.state.workflows["admin"]
    definition = next(item["definition"] for item in catalog()
                      if item["domain"] == "admin" and item["definition"]["code"] == "B-10")
    template = engine.create_template(
        TemplateCreate(key="fixture-template-harness-20261001", definition=Definition.model_validate(definition)),
        "admin",
    )
    engine.act_template(template["id"], TemplateAction(version=template["version"], key="fixture-template-publish-20261001",
                                                        action="publish", confirmed=True, note="合成浏览器测试模板"), "admin")
    engine.create_case(CaseCreate(
        key="fixture-case-harness-20261001",
        template_id=template["id"],
        title="Harness 合成步骤测试",
        materials={"request": "TEST-HARNESS-001", "items": "合成办公用品", "amount": "100.00", "vendor": "合成供应商"},
        synthetic=True,
    ), "admin")
    app.state.harness_sessions.factory = lambda values: ControllerWorker(values, app)
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8896)
    args = parser.parse_args()
    app = build_app(args.data_root)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
