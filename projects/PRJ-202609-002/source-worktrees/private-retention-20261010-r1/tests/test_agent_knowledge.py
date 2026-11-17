"""The company RAG index is a separate service; the workbench must fail closed."""

from datetime import date
from hashlib import sha256
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from app import create_app
from core.mode import data_root
from tests.conftest import PASSWORD


SOURCE = "98-公司共享信息/知识库/12-知识治理与更新SOP.md"


def register_knowledge_source(file, source=SOURCE):
    """Fixture-owner publication only; never done by the product gateway."""
    company = file.parents[2]
    index = company / "98-公司共享信息/INDEX.md"
    if not index.exists():
        index.write_text("---\n版本: v1.0\n状态: 生效\n---\n"
            "| 编号 | 主题 | 当前文件/目录 | 当前版本 | 状态 | 维护角色 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| KB-001 | 合成知识库 | `知识库/README.md` | v1.0 | 当前有效 | 测试维护人 |\n", encoding="utf-8")
    registry = company / "00-CEO决策/项目/PRJ-202608-004/rag/config/corpus.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    value = json.loads(registry.read_text(encoding="utf-8")) if registry.exists() else {"version":"1.0.0","sources":[]}
    identifier = "kb-12-governance" if source == SOURCE else "fixture-" + sha256(source.encode("utf-8")).hexdigest()[:16]
    assert not any(row["path"] == source or row["doc_id"] == identifier for row in value["sources"])
    value["sources"].append({"doc_id":identifier,"path":source,"status":"D","access":"internal"})
    registry.write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")


def workbench(tmp_path, transport, *, url="http://127.0.0.1:8765", mode="synthetic-only",
              model_responder=None):
    company = tmp_path / "company"
    file = company / SOURCE
    file.parent.mkdir(parents=True)
    file.write_text("---\n版本: v1.0\n状态: 生效\n事实截至: 2026-09-24\n---\n# 知识治理\n批准后更新索引。\n", encoding="utf-8")
    register_knowledge_source(file)
    root = tmp_path / "run"
    if mode == "production":
        data_root(root, mode, initialize=True)
    else:
        root.mkdir()
        (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    model_kwargs = {}
    if model_responder is not None:
        model_kwargs = {
            "local_model_origin": "http://127.0.0.1:19437",
            "local_model_id": "local/Qwen3-8B",
            "local_model_transport": httpx.MockTransport(model_responder),
        }
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 24),
                     knowledge_url=url, knowledge_root=company, knowledge_transport=transport,
                     mode=mode, **model_kwargs)
    client = TestClient(app, base_url="http://127.0.0.1")
    login = client.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert login.status_code == 200
    client.headers["x-csrf-token"] = login.json()["csrf"]
    return client, file, app


def item(file, *, access="internal", source=SOURCE, status="D"):
    identifier = "kb-12-governance" if source == SOURCE else "fixture-" + sha256(source.encode("utf-8")).hexdigest()[:16]
    return {"chunk_id": "chunk-1", "doc_id": identifier, "source_path": source,
            "source_hash": sha256(file.read_bytes()).hexdigest(), "title": "知识治理与更新SOP",
            "start_line": 7, "end_line": 7, "citation": source + ":7",
            "content": "批准后更新索引。", "status": status,
            "access": access, "score": 0.08}


def test_verified_source_retrieval_and_stale_source_refused(tmp_path):
    seen = []
    response_items = []

    def respond(request):
        assert request.url == "http://127.0.0.1:8765/search"
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json={"query": body["query"], "max_access": "internal",
                                         "results": response_items})

    client, file, app = workbench(tmp_path, httpx.MockTransport(respond))
    response_items.append(item(file))
    assert client.get("/api/agents/knowledge/status").json()["configured"] is True
    first = client.post("/api/agents/knowledge/search", json={"query": "更新流程"})
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["mode"] == "source-verified-local-retrieval"
    assert result["results"][0]["citation"] == SOURCE + ":7"
    assert result["results"][0]["version"] == "v1.0"
    assert result["results"][0]["as_of"] == "2026-09-24"
    assert seen == [{"query": "更新流程", "top_k": 10, "max_access": "internal", "use_dense": False}]
    assert app.state.agent_hub.knowledge.source_root == tmp_path / "company"
    file.write_text(file.read_text(encoding="utf-8") + "新版尚未构建。\n", encoding="utf-8")
    stale = client.post("/api/agents/knowledge/search", json={"query": "更新流程"}).json()
    assert stale["results"] == [] and stale["skipped"] == 1
    assert "批准后更新索引" not in json.dumps(stale, ensure_ascii=False)


def test_verified_excerpts_can_be_summarized_with_citations(tmp_path):
    seen_model = []
    response_items = []

    def retrieve(request):
        body = json.loads(request.content)
        return httpx.Response(200, json={"query": body["query"], "max_access": "internal",
                                         "results": response_items})

    def answer(request):
        seen_model.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "answer": "已核对到生效资料摘录，仍需回看原文状态。",
            "citation_indexes": [0], "warnings": ["不要仅凭摘录作专业结论"],
            "confidence": "high",
        }, ensure_ascii=False)}}]})

    client, file, _ = workbench(tmp_path, httpx.MockTransport(retrieve), model_responder=answer)
    response_items.append(item(file))
    response = client.post("/api/agents/knowledge/search", json={"query": "知识更新"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mode"] == "source-verified-local-model-answer"
    assert result["answer"] == "已核对到生效资料摘录，仍需回看原文状态。"
    assert result["warnings"] == ["不要仅凭摘录作专业结论"]
    assert result["answer_citations"] == [SOURCE + ":7"]
    assert len(seen_model) == 1
    sent = seen_model[0]["messages"][1]["content"]
    assert "批准后更新索引" in sent
    assert "source_hash" not in sent and item(file)["source_hash"] not in sent
    assert "受限摘录回答请求" in result["data_boundary"]


def test_unreliable_knowledge_model_preserves_verified_retrieval(tmp_path):
    response_items = []

    def retrieve(request):
        body = json.loads(request.content)
        return httpx.Response(200, json={"query": body["query"], "max_access": "internal",
                                         "results": response_items})

    def unreliable(_):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "answer": "不应显示为可靠回答", "citation_indexes": [],
            "warnings": [], "confidence": "low",
        }, ensure_ascii=False)}}]})

    client, file, _ = workbench(tmp_path, httpx.MockTransport(retrieve), model_responder=unreliable)
    response_items.append(item(file))
    response = client.post("/api/agents/knowledge/search", json={"query": "知识更新"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["mode"] == "source-verified-local-retrieval"
    assert result["answer"].startswith("找到已核对原文件")
    assert "不应显示为可靠回答" not in response.text
    assert "受限摘录回答请求" in result["data_boundary"]


def test_rejects_private_or_unapproved_sources_and_bad_citation(tmp_path):
    results = []

    def respond(request):
        return httpx.Response(200, json={"query": json.loads(request.content)["query"],
                                         "max_access": "internal", "results": results})

    client, file, _ = workbench(tmp_path, httpx.MockTransport(respond))
    results.extend([item(file, access="confidential"), item(file, source="03-人力与行政/员工.md"),
                    {**item(file), "citation": SOURCE + ":0"},
                    {**item(file), "content": "原文不存在的结论。"},
                    {**item(file), "start_line": 6, "end_line": 6, "citation": SOURCE + ":6"}])
    checked = client.post("/api/agents/knowledge/search", json={"query": "制度"}).json()
    assert checked["results"] == [] and checked["skipped"] == 5
    results[:] = [item(file)]
    file.write_text(file.read_text(encoding="utf-8").replace("状态: 生效", "状态: 已替代"), encoding="utf-8")
    results[:] = [item(file)]
    archived = client.post("/api/agents/knowledge/search", json={"query": "制度"}).json()
    assert archived["results"] == [] and archived["skipped"] == 1


def test_unconfigured_authorization_and_query_validation(client):
    assert client.get("/api/agents/knowledge/status").json()["configured"] is False
    assert client.post("/api/agents/knowledge/search", json={"query": "制度"}).status_code == 503
    client.headers.pop("x-csrf-token")
    assert client.post("/api/agents/knowledge/search", json={"query": "制度"}).status_code == 403
    client.cookies.clear()
    assert client.get("/api/agents/knowledge/status").status_code == 401


def test_bad_service_is_not_exposed_to_browser(tmp_path):
    def unavailable(request):
        return httpx.Response(500, text="PRIVATE_INTERNAL_ERROR")

    client, _, _ = workbench(tmp_path, httpx.MockTransport(unavailable))
    response = client.post("/api/agents/knowledge/search", json={"query": "制度"})
    assert response.status_code == 503 and "PRIVATE_INTERNAL_ERROR" not in response.text
    assert client.post("/api/agents/knowledge/search", json={"query": "  "}).status_code == 422


def test_real_mode_uses_same_source_boundary_with_fictional_document(tmp_path):
    results = []

    def respond(request):
        return httpx.Response(200, json={"query": json.loads(request.content)["query"],
                                         "max_access": "internal", "results": results})

    client, file, _ = workbench(tmp_path, httpx.MockTransport(respond), mode="production")
    results.append(item(file))
    response = client.post("/api/agents/knowledge/search", json={"query": "知识更新"})
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["excerpt"] == "批准后更新索引。"


@pytest.mark.parametrize("url", ["http://192.168.1.10:8765", "https://127.0.0.1:8765",
                                       "http://127.0.0.1:8765/path", "http://user@127.0.0.1:8765",
                                       "http://127.0.0.1:8765?", "http://127.0.0.1:8765#"])
def test_only_exact_loopback_service_is_accepted(tmp_path, url):
    with pytest.raises(ValueError):
        workbench(tmp_path, httpx.MockTransport(lambda request: httpx.Response(200)), url=url)
