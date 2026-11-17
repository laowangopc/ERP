"""H-12 approved-version HR policy excerpts and material lookup."""

from fastapi.testclient import TestClient
from urllib.parse import quote

from app import create_app
from core.mode import data_root
from core.store import Store
from tests.test_flows import cmd, key, post
from tests.test_real_mode import connect


BASE = "/api/people/policies"


def draft(client, code="TEST-HR-LEAVE", revision=1, **changes):
    body = {"key": key(), "code": code, "revision": revision,
            "title": "测试请假制度", "source_reference": "测试制度审批记录 HR-01",
            "effective_on": "2026-09-01", "expires_on": None,
            "clauses": [{"heading": "请假材料", "text": "测试请假申请需要填写日期并提交主管确认记录。",
                         "keywords": ["请假", "申请材料"], "materials": ["请假申请", "主管确认记录"]}],
            "synthetic": True}
    return post(client, BASE, {**body, **changes})


def upload(client, row, raw=None, name='测试制度原件.txt', status=200, command_key=None):
    if raw is None:
        raw = ('\n'.join(item['text'] + '\n' + '\n'.join(item['materials']) for item in row['data']['clauses'])).encode('utf-8')
    response = client.post(BASE + '/' + row['id'] + '/originals', content=raw, headers={
        'content-type': 'application/octet-stream', 'x-command-key': command_key or key(),
        'x-record-version': str(row['version']), 'x-file-name': quote(name), 'x-change-reason': quote('上传虚构制度依据')})
    assert response.status_code == status, response.text
    return response.json()


def review(client, row, **changes):
    return post(client, BASE + '/' + row['id'] + '/sources', cmd(row, clauses=[
        {'clause': index, 'original_id': row['data']['originals'][-1], 'locator': '第 1 页测试条款 ' + str(index)}
        for index in range(1, len(row['data']['clauses']) + 1)], confirmed=True, **changes))


def enable(client, row, reference="测试审批记录 HR-APP-01"):
    if not row['data'].get('source_reviews'):
        row = review(client, upload(client, row))
    return post(client, BASE + "/" + row["id"] + "/activate",
                cmd(row, approval_reference=reference, confirmed=True))


def ask(client, question="请假需要什么材料"):
    return post(client, BASE + "/ask", {"question": question})


def test_policy_only_answers_from_active_version_and_cites_exact_text(client, setup):
    assert ask(client) == {"status": "no_policy", "matches": []}
    row = draft(client)
    assert row["data"]["status"] == "draft"
    assert ask(client) == {"status": "no_policy", "matches": []}
    active = enable(client, row)
    assert active["version"] == 4 and active["data"]["status"] == "active"
    result = ask(client)
    assert result["status"] == "found" and len(result["matches"]) == 1
    match = result["matches"][0]
    assert match["text"] == active["data"]["clauses"][0]["text"]
    assert match["materials"] == ["请假申请", "主管确认记录"]
    assert match["code"] == "TEST-HR-LEAVE" and match["revision"] == 1 and match["clause"] == 1
    assert match["source_reference"] == "测试制度审批记录 HR-01"
    assert match["approval_reference"] == "测试审批记录 HR-APP-01"
    assert match['source']['original']['id'] == active['data']['originals'][0]
    assert match['source']['method'] == 'exact-text-and-human'
    semantic = ask(client, "我准备休假，需要提交哪些材料？")
    assert semantic['status'] == 'found' and semantic['matches'][0]['materials'] == ["请假申请", "主管确认记录"]
    assert '请假' in semantic['matches'][0]['matched_terms']
    assert ask(client, "无关问题") == {"status": "no_match", "matches": []}
    assert client.get(BASE + "/" + row["id"]).json() == active

    source = setup[1].state.domains["people_admin"].people.export()
    restored = Store(setup[2].parent / "policy-restored", "people")
    restored.restore_empty(source)
    assert restored.export() == source and restored.get(row["id"]) == active
    again = create_app(setup[2], password="unused-existing-identity", today=setup[1].state.domains["people_admin"].today)
    assert again.state.domains["people_admin"].policies.ask("请假材料")["matches"][0]["revision"] == 1


def test_new_version_atomically_replaces_old_and_retirement_stops_answers(client):
    old = enable(client, draft(client))
    new = draft(client, revision=2, clauses=[{"heading": "请假材料新版本",
        "text": "测试新版要求提交书面请假申请和审批结果记录。",
        "keywords": ["请假", "申请材料"], "materials": ["书面请假申请", "审批结果记录"]}])
    assert ask(client)["matches"][0]["revision"] == 1
    new = enable(client, new, "测试新版审批记录 HR-APP-02")
    assert client.get(BASE + "/" + old["id"]).json()["data"]["status"] == "superseded"
    assert ask(client)["matches"][0]["revision"] == 2
    assert ask(client)["matches"][0]["materials"] == ["书面请假申请", "审批结果记录"]
    post(client, BASE + "/" + old["id"] + "/retire", cmd(old, reason="旧版不能操作", confirmed=True), 409)
    new = post(client, BASE + "/" + new["id"] + "/retire",
               cmd(new, reason="测试制度已撤销", confirmed=True))
    assert new["data"]["status"] == "retired"
    assert ask(client) == {"status": "no_policy", "matches": []}


def test_policy_bounds_duplicate_and_wrong_target(client):
    row = draft(client)
    same = draft(client)
    assert same["id"] == row["id"]
    post(client, BASE, {"key": key(), "code": "TEST-HR-LEAVE", "revision": 1,
        "title": "测试另一制度", "source_reference": "测试审批记录", "effective_on": "2026-09-01",
        "clauses": [{"heading": "测试内容", "text": "测试不同正文应被拒绝。", "keywords": ["测试"],
                     "materials": []}], "synthetic": True}, 409)
    post(client, BASE + "/" + row["id"] + "/activate",
         cmd(row, approval_reference="测试审批记录", confirmed=False), 422)
    active = enable(client, row)
    post(client, BASE + "/" + row["id"] + "/activate",
         cmd(row, approval_reference="旧版本", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/retire",
         cmd(row, reason="旧版本", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/retire",
         cmd(active, reason="测试停用", confirmed=True))
    post(client, BASE + "/" + row["id"] + "/activate",
         cmd(active, approval_reference="不应复活", confirmed=True), 409)
    post(client, BASE + "/" + row["id"] + "/ask", {"question": "请假"}, 404)


def test_future_and_expired_policy_are_not_used(client):
    future = draft(client, code="TEST-HR-FUTURE", effective_on="2026-09-15")
    post(client, BASE + "/" + future["id"] + "/activate",
         cmd(future, approval_reference="测试未来审批", confirmed=True), 409)
    expired = draft(client, code="TEST-HR-EXPIRED", expires_on="2026-09-13")
    post(client, BASE + "/" + expired["id"] + "/activate",
         cmd(expired, approval_reference="测试过期审批", confirmed=True), 409)
    assert ask(client) == {"status": "no_policy", "matches": []}
    current = enable(client, draft(client))
    newer = draft(client, revision=2, effective_on="2026-09-15")
    post(client, BASE + "/" + newer["id"] + "/activate",
         cmd(newer, approval_reference="测试未来审批", confirmed=True), 409)
    assert client.get(BASE + "/" + current["id"]).json()["data"]["status"] == "active"
    assert ask(client)["matches"][0]["revision"] == 1


def test_policy_requires_session_csrf_and_correct_data_mode(client, setup):
    outsider = TestClient(setup[1], base_url="http://127.0.0.1")
    assert outsider.get(BASE).status_code == 401
    post(outsider, BASE + "/ask", {"question": "请假"}, 401)
    post(client, BASE, {"key": key(), "code": "TEST-HR-BAD", "revision": 1,
        "title": "测试制度", "source_reference": "测试依据", "effective_on": "2026-09-01",
        "clauses": [{"heading": "测试材料", "text": "测试制度正文需要十个字以上。",
                     "keywords": ["请假", "请假"], "materials": []}], "synthetic": True}, 422)
    client.headers.pop("x-csrf-token")
    post(client, BASE, {"key": key(), "code": "TEST-HR-01", "revision": 1,
        "title": "测试制度", "source_reference": "测试依据", "effective_on": "2026-09-01",
        "clauses": [{"heading": "测试材料", "text": "测试制度正文需要十个字以上。",
                     "keywords": ["请假"], "materials": []}], "synthetic": True}, 403)


def test_production_mode_accepts_only_production_policy_payload(tmp_path):
    client, _ = connect(data_root(tmp_path / "real-policy", "production", initialize=True))
    body = {"key": key(), "code": "HR-LEAVE", "revision": 1,
            "title": "虚构请假制度", "source_reference": "虚构制度审批记录 HR-01",
            "effective_on": "2026-09-01", "expires_on": None,
            "clauses": [{"heading": "请假材料", "text": "虚构制度要求提交书面请假申请和主管确认记录。",
                         "keywords": ["请假", "申请材料"], "materials": ["书面请假申请", "主管确认记录"]}],
            "synthetic": False}
    post(client, BASE, {**body, "key": key(), "synthetic": True}, 422)
    post(client, BASE, {**body, "key": key(), "code": "TEST-HR-LEAVE"}, 422)
    row = post(client, BASE, body)
    assert ask(client) == {"status": "no_policy", "matches": []}
    active = enable(client, row, "虚构审批记录 HR-APP-01")
    assert active["data"]["status"] == "active"
    answer = ask(client)
    assert answer["matches"][0]["text"] == body["clauses"][0]["text"]
    assert answer["matches"][0]["materials"] == body["clauses"][0]["materials"]
