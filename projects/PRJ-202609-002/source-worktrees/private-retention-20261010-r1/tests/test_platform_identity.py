"""Synthetic identity boundary tests, queued for the post-development test phase.

Mocked /api/me is only an adapter fixture; it does not prove real OIDC/Core integration.
"""
import time

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from core.platform_identity import PlatformAuth, PlatformIdentityConfig, provider_pin


def config(**overrides):
    fields = dict(core_origin="http://127.0.0.1:18081", issuer="http://127.0.0.1:18082/realms/synthetic",
                  client_id="synthetic-erp", tenant_id="synthetic", workbench_origin="http://127.0.0.1:18872")
    fields.update(overrides)
    return PlatformIdentityConfig(**fields)


@pytest.fixture
def signed(tmp_path):
    cfg = config()
    profile = {"tenantId": cfg.tenant_id, "subject": "usr-synthetic-1", "externalSubject": "synthetic-1",
               "issuer": cfg.issuer, "roles": ["BUSINESS_USER"], "enabled": True, "displayName": "测试经办人"}
    control = {"status": 200, "calls": 0}

    def handler(request):
        assert str(request.url) == cfg.core_origin + "/api/me"
        assert request.headers.get("authorization") == "Bearer synthetic-access-token"
        control["calls"] += 1
        return httpx.Response(control["status"], json=profile)

    auth = PlatformAuth(tmp_path / "identity", "Synthetic-Identity-Test-2026!", config=cfg,
                        mode="synthetic-only", transport=httpx.MockTransport(handler))
    token = {"access_token": "synthetic-access-token", "id_token": "prevalidated-unit-fixture-only",
             "expires_at": time.time() + 3600, "userinfo": {"iss": cfg.issuer, "sub": "synthetic-1"}}
    cookie = auth.establish(token)
    return auth, profile, control, cookie, token


def request(auth, cookie, *, path="/api/session", method="GET", csrf=""):
    headers = [(b"host", b"127.0.0.1:18872"), (b"cookie", (auth.cookie_name + "=" + cookie).encode())]
    if csrf:
        headers.extend([(b"x-csrf-token", csrf.encode()), (b"origin", b"http://127.0.0.1:18872")])
    return Request({"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "root_path": "", "query_string": b"", "headers": headers,
        "server": ("127.0.0.1", 18872), "client": ("127.0.0.1", 1234)})


@pytest.mark.parametrize("field,value", [("issuer", "http://example.org/realms/a"),
    ("core_origin", "https://example.org/api"), ("workbench_origin", "http://192.168.1.2:8872"),
    ("workbench_origin", "https://erp.example.org/"), ("workbench_origin", "https://erp.example.org/app"),
    ("issuer", "https://user:secret@example.org"), ("client_id", "user\nrole=ADMIN")])
def test_configuration_rejects_untrusted_or_ambiguous_endpoints(field, value):
    with pytest.raises(ValueError):
        config(**{field: value})


def test_provider_binding_prevents_owner_downgrade_and_cross_tenant_adoption(tmp_path):
    provider_pin(tmp_path / "identity", config())
    provider_pin(tmp_path / "identity", config())
    with pytest.raises(ValueError):
        provider_pin(tmp_path / "identity", None)
    with pytest.raises(ValueError):
        provider_pin(tmp_path / "identity", config(tenant_id="other"))


def test_every_request_refreshes_roles_instead_of_trusting_old_session(signed):
    auth, profile, control, cookie, _ = signed
    assert auth.read(request(auth, cookie))["roles"] == ["BUSINESS_USER"]
    profile["roles"] = ["REVIEWER"]
    assert auth.read(request(auth, cookie))["roles"] == ["REVIEWER"]
    assert control["calls"] == 3  # Establish + two protected reads.


@pytest.mark.parametrize("change", [{"enabled": False}, {"roles": []}, {"tenantId": "other"},
                                  {"externalSubject": "other"}, {"subject": "other"}])
def test_disabled_or_rebound_identity_invalidates_session(signed, change):
    auth, profile, _, cookie, _ = signed
    profile.update(change)
    with pytest.raises(HTTPException) as error:
        auth.read(request(auth, cookie))
    assert error.value.status_code in {401, 403}
    assert not auth.sessions


def test_unavailable_core_denies_business_access_but_allows_local_logout(signed):
    auth, _, control, cookie, _ = signed
    entry = auth.read(request(auth, cookie))
    control["status"] = 503
    with pytest.raises(HTTPException) as error:
        auth.read(request(auth, cookie))
    assert error.value.status_code == 503
    assert auth.logout_identity(request(auth, cookie, path="/api/logout", method="POST", csrf=entry["csrf"]))
    with pytest.raises(HTTPException):
        auth.login("admin", "Synthetic-Identity-Test-2026!", "local")


def test_native_owner_commands_cannot_bypass_business_approval_even_for_admin(signed):
    auth, profile, _, cookie, _ = signed
    profile["roles"] = ["ADMIN"]
    entry = auth.read(request(auth, cookie))
    auth.read(request(auth, cookie, path="/api/finance-operations/reimbursements"))
    for method in (auth.read, auth.write):
        with pytest.raises(HTTPException) as error:
            method(request(auth, cookie, path="/api/finance-operations/reimbursements/x/approve",
                           method="POST", csrf=entry["csrf"]))
        assert error.value.status_code == 403


def test_employee_cannot_read_all_native_records_or_developer_catalog(signed):
    auth, _, _, cookie, _ = signed
    for path in ("/api/legal/records", "/api/erp/development/contracts", "/api/erp/attributions"):
        with pytest.raises(HTTPException) as error:
            auth.read(request(auth, cookie, path=path))
        assert error.value.status_code == 403


def test_builder_catalog_access_does_not_grant_native_data_access(signed):
    auth, profile, _, cookie, _ = signed
    profile["roles"] = ["BUILDER"]
    auth.read(request(auth, cookie, path="/api/erp/development/contracts"))
    with pytest.raises(HTTPException):
        auth.read(request(auth, cookie, path="/api/legal/records"))


def test_expired_token_requires_relogin(signed):
    auth, _, _, cookie, _ = signed
    entry = auth.local_session(request(auth, cookie))
    entry["_token_expires"] = time.time() - 1
    with pytest.raises(HTTPException) as error:
        auth.read(request(auth, cookie))
    assert error.value.status_code == 401
    assert not auth.sessions


def test_prevalidated_id_token_must_match_core_external_subject(signed):
    auth, _, _, _, token = signed
    token["userinfo"]["sub"] = "other"
    with pytest.raises(HTTPException):
        auth.establish(token)


def test_https_lan_workbench_origin_is_accepted():
    assert config(workbench_origin="https://erp.example.internal:8443").workbench_origin == "https://erp.example.internal:8443"


def _plain(host, client, forwarded=None):
    headers = [(b"host", host.encode())]
    if forwarded is not None:
        headers.append((b"x-forwarded-host", forwarded.encode()))
    return Request({"type": "http", "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": "/api/identity/start", "root_path": "", "query_string": b"", "headers": headers,
        "server": (host.split(":")[0], 8000), "client": (client, 1234)})


def test_gateway_forwarded_origin_is_trusted_only_from_loopback_and_exact_match():
    from core.platform_sso import request_origin
    cfg = config(workbench_origin="https://erp.example.internal")
    assert request_origin(_plain("127.0.0.1:8000", "127.0.0.1", "https://erp.example.internal"), cfg) == cfg.workbench_origin
    # Other forwarded values, remote peers, or non-loopback Host never adopt the public origin.
    assert request_origin(_plain("127.0.0.1:8000", "127.0.0.1", "https://evil.example"), cfg) != cfg.workbench_origin
    assert request_origin(_plain("127.0.0.1:8000", "10.0.0.9", "https://erp.example.internal"), cfg) != cfg.workbench_origin
    assert request_origin(_plain("erp.example.internal", "127.0.0.1", "https://erp.example.internal"), cfg) != cfg.workbench_origin
    assert request_origin(_plain("127.0.0.1:8000", "127.0.0.1"), cfg) == "http://127.0.0.1:8000"
