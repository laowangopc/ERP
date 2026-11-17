"""TC-CLS-D/R: offline diagnostic contracts and exact regression cases."""
import json
from pathlib import Path
import runpy

import httpx
import pytest
import respx

from finance_receipts.providers import glm_flash as glm


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/Diagnose-GlmClassification.py"
SECRET = "synthetic-classification-secret"
ANSWER = '{"document_kind":"ordinary_invoice","confidence":0.9}'


def envelope(content=ANSWER):
    return {"model": glm.GLM_CLASSIFIER_MODEL,
            "usage": {"prompt_tokens": 262, "completion_tokens": 1412, "total_tokens": 1674},
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def test_cls_d003_diagnostic_drops_reasoning_and_unallowlisted_fields():
    module = runpy.run_path(str(SCRIPT))
    response = envelope()
    response["private"] = SECRET
    response["choices"][0]["message"]["reasoning_content"] = SECRET
    report, final = module["inspect_final"](encode(response))
    assert report["parsed"] is True and report["parse_stage"] == "complete"
    assert SECRET not in json.dumps([report, final])
    assert final == envelope()


@pytest.mark.parametrize("confidence", [0, 1, 0.0, 1.0])
def test_cls_d003_json_integer_confidence_endpoints_are_already_supported(confidence):
    module = runpy.run_path(str(SCRIPT))
    response = envelope(json.dumps({"document_kind": "ordinary_invoice", "confidence": confidence}))
    report, final = module["inspect_final"](encode(response))
    assert report["parsed"] is True and report["parse_stage"] == "complete"
    result = glm._parse_classification_response(encode(final), glm.GLM_CLASSIFIER_MODEL,
                                               glm.MAX_CLASSIFIER_OUTPUT_TOKENS, tuple(module["DocumentKind"]))
    assert result.confidence == float(confidence)
    assert type(result.confidence) is float


@pytest.mark.parametrize("stage", ["envelope_json", "identity_usage", "message", "final_json", "classification_schema"])
def test_cls_d003_distinguishes_failure_stages_without_raw_error(stage):
    module = runpy.run_path(str(SCRIPT))
    response = envelope()
    if stage == "identity_usage":
        response["model"] = "glm-4.7-flashx"
    elif stage == "message":
        response["choices"][0]["finish_reason"] = "length"
    elif stage == "final_json":
        response["choices"][0]["message"]["content"] = "not json"
    elif stage == "classification_schema":
        response["choices"][0]["message"]["content"] = '{"document_kind":"other","confidence":true}'
    report, final = module["inspect_final"](b"{" if stage == "envelope_json" else encode(response))
    assert report["parse_stage"] == stage and report["parsed"] is False


def diagnostic_root(tmp_path, monkeypatch):
    module = runpy.run_path(str(SCRIPT))
    namespace = module["run"].__globals__
    monkeypatch.setitem(namespace, "PROJECT", tmp_path)
    monkeypatch.setitem(namespace, "_saved_ocr_text", lambda: "synthetic OCR only")
    root = tmp_path / ".runtime/glm-classification-diagnostic-mock"
    root.mkdir(parents=True)
    return namespace, root


class Credentials:
    def __init__(self):
        self.reads = []

    def get_secret(self, account):
        self.reads.append(account)
        return SECRET


def test_cls_d001_d002_exactly_one_primary_and_no_retry_existing_output(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    credentials = Credentials()
    response = envelope()
    response["choices"][0]["message"]["reasoning_content"] = SECRET
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(glm.GLM_ENDPOINT).mock(return_value=httpx.Response(200, json=response))
        result = module["run"](root, credentials=credentials)
    assert route.call_count == 1 and result["parsed"] is True
    assert credentials.reads == ["zhipu-api-key"]
    payload = json.loads(route.calls[0].request.content)
    assert payload["model"] == glm.GLM_CLASSIFIER_MODEL
    assert not {"tools", "functions", "web_search"}.intersection(payload)
    assert SECRET not in "".join(path.read_text(encoding="utf-8") for path in root.iterdir())
    with pytest.raises(ValueError, match="empty"):
        module["run"](root, credentials=credentials)
    assert credentials.reads == ["zhipu-api-key"]


def test_cls_d002_diagnostic_never_persists_raw_http_error(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(glm.GLM_ENDPOINT).mock(return_value=httpx.Response(429, json={"error": {"code": "1305", "message": SECRET}}))
        result = module["run"](root, credentials=Credentials())
    assert result["calls"] == route.call_count == 1
    assert result["parsed"] is False and result["parse_stage"] == "http"
    assert result["http_status"] == 429 and result["business_code"] == "1305"
    assert not (root / "final-output.json").exists()
    assert SECRET not in "".join(path.read_text(encoding="utf-8") for path in root.iterdir())


def test_cls_d001_changed_input_fails_before_credentials_or_dispatch(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    credentials = Credentials()

    def changed_input():
        raise ValueError("synthetic snapshot changed")

    monkeypatch.setitem(module, "_saved_ocr_text", changed_input)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ValueError, match="snapshot changed"):
            module["run"](root, credentials=credentials)
    assert credentials.reads == [] and not list(root.iterdir())


def test_cls_d001_wrong_root_fails_before_credentials_or_dispatch(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    credentials = Credentials()
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(ValueError, match="isolated"):
            module["run"](root.parent, credentials=credentials)
    assert credentials.reads == [] and not list(root.iterdir())


def test_cls_d002_credential_echo_is_not_saved(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        router.post(glm.GLM_ENDPOINT).mock(return_value=httpx.Response(200, json=envelope(SECRET)))
        result = module["run"](root, credentials=Credentials())
    assert result["parse_stage"] == "credential_echo_rejected"
    assert SECRET not in "".join(path.read_text(encoding="utf-8") for path in root.iterdir())


def test_cls_d002_evidence_write_failure_cannot_report_success(tmp_path, monkeypatch):
    module, root = diagnostic_root(tmp_path, monkeypatch)
    original = module["_write_new"]

    def fail_final(path, payload):
        if path.name == "final-output.json":
            raise OSError("synthetic write failure")
        original(path, payload)

    monkeypatch.setitem(module, "_write_new", fail_final)
    with respx.mock(assert_all_called=True, assert_all_mocked=True) as router:
        route = router.post(glm.GLM_ENDPOINT).mock(return_value=httpx.Response(200, json=envelope()))
        result = module["run"](root, credentials=Credentials())
    assert result["parsed"] is False and route.call_count == 1
    assert result["error"] == "diagnostic_failed_or_unknown"
