"""Identity core adapter (/api/me from OIDC UserInfo)."""
import httpx
from starlette.testclient import TestClient

from core.identity_core import IdentityCoreConfig, create_identity_core

ISSUER = "https://erp.example.internal/auth/realms/erp"
TOKEN = "a" * 40


def make(info, status=200, cache_seconds=15):
    calls = []

    def handler(request):
        calls.append(request.headers.get("authorization"))
        if isinstance(status, Exception):
            raise status
        return httpx.Response(status, json=info)

    cfg = IdentityCoreConfig(issuer=ISSUER, tenant_id="company", cache_seconds=cache_seconds,
                             userinfo_url="http://keycloak:8080/auth/realms/erp/protocol/openid-connect/userinfo")
    return TestClient(create_identity_core(cfg, transport=httpx.MockTransport(handler))), calls


def me(client, token=TOKEN):
    return client.get("/api/me", headers={"Authorization": "Bearer " + token})


def test_maps_userinfo_to_workbench_profile_and_drops_unknown_roles():
    info = {"sub": "kc-1", "preferred_username": "zhang.san", "name": "张三",
            "erp_roles": ["BUSINESS_USER", "REVIEWER", "default-roles-erp", "offline_access"]}
    client, calls = make(info)
    response = me(client)
    assert response.status_code == 200
    assert response.json() == {"enabled": True, "tenantId": "company", "issuer": ISSUER, "subject": "kc-1",
                               "externalSubject": "kc-1", "roles": ["BUSINESS_USER", "REVIEWER"],
                               "displayName": "张三", "username": "zhang.san"}
    assert calls == ["Bearer " + TOKEN]


def test_positive_answers_are_cached_briefly_per_token():
    info = {"sub": "kc-1", "erp_roles": ["ADMIN"]}
    client, calls = make(info)
    assert me(client).json()["roles"] == ["ADMIN"]
    info["erp_roles"] = ["READER"]
    assert me(client).json()["roles"] == ["ADMIN"]  # within cache window
    assert len(calls) == 1
    assert me(client, "b" * 40).json()["roles"] == ["READER"]  # other token, fresh lookup
    uncached, calls = make(info, cache_seconds=0)
    me(uncached), me(uncached)
    assert len(calls) == 2


def test_revoked_or_unavailable_provider_is_never_a_profile():
    revoked, _ = make({"error": "invalid_token"}, status=401)
    assert me(revoked).status_code == 401
    down, _ = make({}, status=500)
    assert me(down).status_code == 503
    unreachable, _ = make({}, status=httpx.ConnectError("refused"))
    assert me(unreachable).status_code == 503
    no_subject, _ = make({"erp_roles": ["ADMIN"]})
    assert me(no_subject).status_code == 401


def test_rejects_missing_or_malformed_bearer_without_calling_provider():
    client, calls = make({"sub": "kc-1", "erp_roles": ["ADMIN"]})
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Basic " + TOKEN}).status_code == 401
    assert me(client, "short").status_code == 401
    assert calls == []


def test_user_without_erp_roles_gets_empty_roles_so_the_workbench_denies():
    client, _ = make({"sub": "kc-2", "erp_roles": ["default-roles-erp"]})
    assert me(client).json()["roles"] == []


def test_workbench_accepts_adapter_profile_end_to_end(tmp_path):
    """The real PlatformAuth validation accepts what the adapter produces."""
    import time
    from core.platform_identity import PlatformAuth, PlatformIdentityConfig
    cfg = PlatformIdentityConfig(core_origin="http://127.0.0.1:8081", issuer=ISSUER, client_id="erp-workbench",
                                 tenant_id="company", workbench_origin="https://erp.example.internal")
    adapter, _ = make({"sub": "kc-1", "name": "张三", "erp_roles": ["OPERATOR"]})

    def forward(request):
        response = adapter.get("/api/me", headers={"Authorization": request.headers["authorization"]})
        return httpx.Response(response.status_code, content=response.content,
                              headers={"content-type": "application/json"})

    auth = PlatformAuth(tmp_path / "identity", "Synthetic-Identity-Test-2026!", config=cfg,
                        mode="synthetic-only", transport=httpx.MockTransport(forward))
    cookie = auth.establish({"access_token": TOKEN, "id_token": "id-token-fixture", "expires_at": time.time() + 600,
                             "userinfo": {"iss": ISSUER, "sub": "kc-1"}})
    entry = next(iter(auth.sessions.values()))
    assert cookie and entry["roles"] == ["OPERATOR"] and entry["display_name"] == "张三"
    assert entry["_id_token"] == "id-token-fixture"
