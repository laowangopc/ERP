"""Configurable roles (resource x actions x scope x fields), shared dictionary, archive catalog."""
import time
import uuid
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app import create_app
from core import access_grants as grants
from core.platform_identity import PlatformIdentityConfig

ORIGIN = "http://127.0.0.1:18872"
USERS = {"admin": ["ADMIN"], "operator": ["OPERATOR"], "reviewer": ["REVIEWER"], "reader": ["READER"], "staff": ["BUSINESS_USER"]}


@pytest.fixture
def office(tmp_path):
    cfg = PlatformIdentityConfig(core_origin="http://127.0.0.1:18081", issuer="http://127.0.0.1:18082/realms/synthetic",
                                 client_id="synthetic-erp", tenant_id="synthetic", workbench_origin=ORIGIN)

    def handler(request):
        name = request.headers["authorization"].split()[-1].split("-")[0]
        return httpx.Response(200, json={"tenantId": cfg.tenant_id, "subject": "usr-" + name, "externalSubject": "ext-" + name,
                                         "issuer": cfg.issuer, "roles": USERS[name], "enabled": True, "displayName": "测试" + name})

    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password="Synthetic-Test-2026!", today=lambda: date(2026, 9, 14), identity_config=cfg,
                     identity_transport=httpx.MockTransport(handler))
    clients = {}
    for name in USERS:
        cookie = app.state.auth.establish({"access_token": name + "-synthetic-access-token", "id_token": "fixture",
                                           "expires_at": time.time() + 3600, "userinfo": {"iss": cfg.issuer, "sub": "ext-" + name}})
        client = TestClient(app, base_url=ORIGIN)
        client.cookies.set(app.state.auth.cookie_name, cookie)
        session = client.get("/api/session").json()
        client.headers.update({"x-csrf-token": session["csrf"], "origin": ORIGIN})
        client.actor = session["username"]
        clients[name] = client
    return clients


def command(fields, version=0, reason="测试授权调整"):
    return {"key": "k-" + uuid.uuid4().hex, "version": version, "reason": reason, "fields": fields}


def role(code, actors, grant_list, enabled=True):
    return {"code": code, "name": "测试角色 " + code, "enabled": enabled, "grants": grant_list,
            "members": {"actors": actors, "employees": []}}


def test_only_admins_manage_roles_and_see_the_catalog(office):
    catalog = office["admin"].get("/api/erp/office/access/catalog").json()
    keys = {r["key"] for r in catalog["resources"]}
    assert {"ARCHIVE", "CONTRACT", "MOVEMENT", "TRAVEL", "ASSIGNMENT", "REWARD", "VIOLATION", "FILES", "SETTINGS", "people", "payroll"} <= keys
    assert not keys & {"ACCOUNTS", "AUTHORIZATION", "AUDIT"}  # Keycloak and the workbench audit cover these
    for name in ("operator", "reviewer", "reader"):
        assert office[name].get("/api/erp/office/access/catalog").status_code in {403, 409}
        response = office[name].post("/api/erp/office/access/roles", json=command(role("x", [], [])))
        assert response.status_code in {403, 409}


def test_role_grant_with_scope_all_counts_as_the_function_post(office):
    profile = lambda: office["operator"].get("/api/erp/office/people/profile").json()  # noqa: E731
    assert profile()["operator"] is False
    # A department-scoped grant is NOT a company-wide function post.
    saved = office["admin"].post("/api/erp/office/access/roles", json=command(role("dept-hr", [office["operator"].actor], [
        {"resource": "people", "actions": ["READ", "UPDATE"], "scope": {"type": "ALL", "values": []}, "fields": {"*": "WRITE"}},
    ], enabled=False))).json()
    assert profile()["operator"] is False  # disabled role
    office["admin"].post("/api/erp/office/access/roles", json=command({**saved["data"], "enabled": True}, version=saved["version"]))
    assert profile()["operator"] is True
    # Version conflicts are refused.
    stale = office["admin"].post("/api/erp/office/access/roles", json=command({**saved["data"], "enabled": False}, version=saved["version"]))
    assert stale.status_code == 409 and "刷新" in stale.json()["detail"]
    duplicate = office["admin"].post("/api/erp/office/access/roles", json=command(role("dept-hr", [], [])))
    assert duplicate.status_code == 409 and "已存在" in duplicate.json()["detail"]


def test_platform_roles_stay_ceilings(office):
    office["admin"].post("/api/erp/office/access/roles", json=command(role("reader-settings", [office["reader"].actor, office["reviewer"].actor], [
        {"resource": "SETTINGS", "actions": ["MENU", "READ", "UPDATE"], "scope": {"type": "ALL", "values": []}, "fields": {"*": "WRITE"}},
        {"resource": "people", "actions": ["READ", "UPDATE"], "scope": {"type": "ALL", "values": []}, "fields": {"*": "WRITE"}},
    ])))
    me = office["reader"].get("/api/erp/office/access/me").json()
    assert me["resources"]["SETTINGS"]["actions"] == ["MENU", "READ"]  # UPDATE needs OPERATOR
    dictionary = office["reader"].get("/api/erp/office/hr/dictionary").json()
    assert dictionary["can_manage"] is False
    refused = office["reader"].post("/api/erp/office/hr/dictionary/EDUCATION", json=command({"items": []}))
    assert refused.status_code in {403, 409}
    assert office["reviewer"].get("/api/erp/office/people/profile").json()["operator"] is False


def test_dictionary_seeds_updates_and_hides_disabled_items(office):
    categories = {c["category"]: c for c in office["staff"].get("/api/erp/office/hr/dictionary").json()["categories"]}
    assert len(categories["ETHNICITY"]["items"]) == 56 and categories["EDUCATION"]["version"] == 0
    office["admin"].post("/api/erp/office/access/roles", json=command(role("dict", [office["operator"].actor], [
        {"resource": "SETTINGS", "actions": ["MENU", "READ", "UPDATE"], "scope": {"type": "ALL", "values": []}, "fields": {"*": "WRITE"}}])))
    items = [{"value": "博士研究生", "enabled": True}, {"value": "本科", "enabled": True}, {"value": "中专", "enabled": False}]
    saved = office["operator"].post("/api/erp/office/hr/dictionary/EDUCATION", json=command({"items": items}))
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1
    again = office["operator"].post("/api/erp/office/hr/dictionary/EDUCATION", json=command({"items": items}, version=0))
    assert again.status_code == 409
    duplicate = office["operator"].post("/api/erp/office/hr/dictionary/EDUCATION",
                                        json=command({"items": [{"value": "本科", "enabled": True}] * 2}, version=1))
    assert duplicate.status_code == 409 and "重复" in duplicate.json()["detail"]
    staff = {c["category"]: c for c in office["staff"].get("/api/erp/office/hr/dictionary").json()["categories"]}
    assert [x["value"] for x in staff["EDUCATION"]["items"]] == ["博士研究生", "本科"]
    manager = {c["category"]: c for c in office["operator"].get("/api/erp/office/hr/dictionary").json()["categories"]}
    assert [x["value"] for x in manager["EDUCATION"]["items"]] == ["博士研究生", "本科", "中专"]
    assert office["operator"].post("/api/erp/office/hr/dictionary/NOPE", json=command({"items": []})).status_code == 404


def test_archive_catalog_follows_field_grants(office):
    full = office["admin"].get("/api/erp/office/hr/archive-catalog").json()["sections"]
    assert len(full) == 9 and sum(len(s["fields"]) for s in full) == 190
    assert office["reader"].get("/api/erp/office/hr/archive-catalog").json()["sections"] == []
    office["admin"].post("/api/erp/office/access/roles", json=command(role("archive-read", [office["reader"].actor], [
        {"resource": "ARCHIVE", "actions": ["MENU", "READ"], "scope": {"type": "DEPARTMENT", "values": ["研发中心"]},
         "fields": {"employeeNo": "READ", "name": "READ", "profile.idNumber": "MASKED"}}])))
    sections = office["reader"].get("/api/erp/office/hr/archive-catalog").json()["sections"]
    base = next(s for s in sections if s["key"] == "BASE")
    assert {f["key"]: f["mode"] for f in base["fields"]} == {"employeeNo": "READ", "name": "READ", "idNumber": "MASKED"}
    assert all(s["key"] in {"BASE", "CONTACTS"} or s["resource"] == "ARCHIVE" for s in sections)


def test_role_validation_rejects_unknown_actions_scopes_and_fields(office):
    bad = [
        {"resource": "NOPE", "actions": ["READ"]},
        {"resource": "SETTINGS", "actions": ["REVIEW"]},
        {"resource": "SETTINGS", "actions": ["READ"], "scope": {"type": "DEPARTMENT", "values": ["研发"]}},
        {"resource": "ARCHIVE", "actions": ["READ"], "scope": {"type": "EMPLOYEE", "values": []}},
        {"resource": "ARCHIVE", "actions": ["READ"], "fields": {"nope": "READ"}},
        {"resource": "ARCHIVE", "actions": ["READ"], "fields": {"name": "ALL"}},
    ]
    for grant in bad:
        response = office["admin"].post("/api/erp/office/access/roles", json=command(role("bad", [], [grant])))
        assert response.status_code == 409, grant


# ------------------------------------------------------------------ resolver unit tests
def effective(roles, grant_list, bound=None):
    return grants.Effective({"roles": roles}, grant_list, bound)


G = lambda resource, actions, scope="ALL", values=(), fields=None: {  # noqa: E731
    "resource": resource, "actions": list(actions), "scope": {"type": scope, "values": list(values)}, "fields": fields or {"*": "READ"}}


def test_scopes_are_never_combined_across_grants():
    rd = {"id": "e1", "data": {"department": "研发中心", "projects": ["门户二期"]}}
    sales = {"id": "e2", "data": {"department": "华东销售部", "projects": []}}
    e = effective(["OPERATOR"], [G("ARCHIVE", ["READ"], "DEPARTMENT", ["研发中心"]), G("ARCHIVE", ["UPDATE"], "EMPLOYEE", ["e2"])])
    assert e.can("ARCHIVE", "READ", rd) and not e.can("ARCHIVE", "READ", sales)
    assert e.can("ARCHIVE", "UPDATE", sales) and not e.can("ARCHIVE", "UPDATE", rd)
    assert not e.can("ARCHIVE", "READ")  # no company-wide grant
    assert e.filter("ARCHIVE", "READ") == {"employees": set(), "departments": {"研发中心"}, "projects": set(), "self": False, "none": False}
    project = effective(["READER"], [G("ASSIGNMENT", ["READ"], "PROJECT", ["门户二期"])])
    assert project.can("ASSIGNMENT", "READ", rd) and not project.can("ASSIGNMENT", "READ", sales)
    own = effective(["BUSINESS_USER"], [G("ARCHIVE", ["READ"], "SELF")], bound="e2")
    assert own.can("ARCHIVE", "READ", sales) and not own.can("ARCHIVE", "READ", rd)


def test_field_modes_mask_and_write_needs_the_operator_ceiling():
    e = effective(["READER"], [G("ARCHIVE", ["READ"], fields={"name": "WRITE", "profile.idNumber": "MASKED"})])
    modes = e.fields("ARCHIVE")
    assert modes == {"name": "READ", "profile.idNumber": "MASKED"}
    assert grants.project({"name": "张三", "profile.idNumber": "110101199001011234", "email": "x@y"}, modes) == \
        {"name": "张三", "profile.idNumber": "110************234"}
    assert effective(["ADMIN"], []).fields("ARCHIVE")["profile.idNumber"] == "WRITE"
