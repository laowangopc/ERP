"""A verified excerpt must still be current when a delayed answer is returned."""

import json
import os

import httpx
import pytest

from tests.test_agent_knowledge import SOURCE, item, workbench, register_knowledge_source


OLD_ANSWER = "应当按旧版知识规则办理。"


def change_source(file, change):
    if change == "replace":
        file.write_text(file.read_text(encoding="utf-8") + "新版办理方式已变更。\n", encoding="utf-8")
    elif change == "retire":
        file.write_text(file.read_text(encoding="utf-8").replace("状态: 生效", "状态: 已替代"), encoding="utf-8")
    elif change == "delete":
        file.unlink()
    elif change == "hardlink":
        os.link(file, file.with_name("synthetic-hardlink.txt"))
    else:
        raise AssertionError(change)


def model_response(outcome):
    if outcome == "unavailable":
        return httpx.Response(503, text="SYNTHETIC_PROVIDER_FAILURE")
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
        "answer": OLD_ANSWER, "citation_indexes": [0], "warnings": [],
        "confidence": "high" if outcome == "high" else "low",
    }, ensure_ascii=False)}}]})


def retrieval(rows):
    def respond(request):
        return httpx.Response(200, json={"query": json.loads(request.content)["query"],
                                         "max_access": "internal", "results": rows})
    return httpx.MockTransport(respond)


def assert_source_conflict(response):
    assert response.status_code == 409, response.text
    assert "重新检索" in response.json()["detail"]
    assert "批准后更新索引" not in response.text
    assert OLD_ANSWER not in response.text
    assert "SYNTHETIC_PROVIDER_FAILURE" not in response.text
    assert "source_hash" not in response.text


@pytest.mark.parametrize("change", ["replace", "retire", "delete", "hardlink"])
@pytest.mark.parametrize("outcome", ["high", "low", "unavailable"])
def test_changed_source_is_not_returned_after_model(tmp_path, change, outcome):
    rows = []
    seen = []

    def answer(request):
        seen.append(json.loads(request.content))
        change_source(file, change)
        return model_response(outcome)

    client, file, _ = workbench(tmp_path, retrieval(rows), model_responder=answer)
    rows.append(item(file))
    assert_source_conflict(client.post("/api/agents/knowledge/search", json={"query": "知识更新"}))
    assert len(seen) == 1


@pytest.mark.parametrize("outcome", ["high", "low", "unavailable"])
def test_unchanged_source_keeps_model_or_retrieval_answer(tmp_path, outcome):
    rows = []
    seen = []

    def answer(request):
        seen.append(json.loads(request.content))
        return model_response(outcome)

    client, file, _ = workbench(tmp_path, retrieval(rows), model_responder=answer)
    rows.append(item(file))
    response = client.post("/api/agents/knowledge/search", json={"query": "知识更新"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["results"][0]["citation"] == SOURCE + ":7"
    assert len(seen) == 1
    if outcome == "high":
        assert result["answer"] == OLD_ANSWER
        assert result["answer_citations"] == [SOURCE + ":7"]
    else:
        assert result["mode"] == "source-verified-local-retrieval"
        assert OLD_ANSWER not in response.text
        assert "批准后更新索引" in response.text


@pytest.mark.parametrize("change", ["replace", "retire", "delete", "hardlink"])
def test_freshness_guard_is_not_only_for_model_requests(tmp_path, monkeypatch, change):
    rows = []
    client, file, app = workbench(tmp_path, retrieval(rows))
    rows.append(item(file))
    gateway = app.state.agent_hub.knowledge
    search = gateway.search

    def delayed(query):
        result = search(query)
        change_source(file, change)
        return result

    monkeypatch.setattr(gateway, "search", delayed)
    assert_source_conflict(client.post("/api/agents/knowledge/search", json={"query": "知识更新"}))


def test_uncited_source_changes_invalidate_the_whole_summary(tmp_path):
    rows = []
    seen = []

    def answer(request):
        seen.append(json.loads(request.content))
        change_source(second, "replace")
        return model_response("high")

    client, file, _ = workbench(tmp_path, retrieval(rows), model_responder=answer)
    second = file.with_name("13-合成费用规则.md")
    second.write_bytes(file.read_bytes())
    register_knowledge_source(second, SOURCE.rsplit("/", 1)[0] + "/" + second.name)
    rows.extend([item(file), item(second, source=SOURCE.rsplit("/", 1)[0] + "/" + second.name)])
    assert_source_conflict(client.post("/api/agents/knowledge/search", json={"query": "知识更新"}))
    assert len(seen) == 1
    assert len(json.loads(seen[0]["messages"][1]["content"])["verified_excerpts"]) == 2


def test_unchanged_retrieval_without_a_model_is_available(tmp_path):
    rows = []
    client, file, _ = workbench(tmp_path, retrieval(rows))
    rows.append(item(file))
    response = client.post("/api/agents/knowledge/search", json={"query": "知识更新"})
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "source-verified-local-retrieval"
    assert response.json()["results"][0]["excerpt"] == "批准后更新索引。"
