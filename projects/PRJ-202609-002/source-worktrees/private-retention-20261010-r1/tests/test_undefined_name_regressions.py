"""Regressions for undefined names found by static analysis (ruff F821).

Each of these code paths used to raise NameError at runtime.
"""
import time
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from app import create_app
from core.platform_identity import PlatformIdentityConfig

PASSWORD = "Synthetic-Test-2026!"


@pytest.fixture
def platform(tmp_path):
    cfg = PlatformIdentityConfig(core_origin="http://127.0.0.1:18081", issuer="http://127.0.0.1:18082/realms/synthetic",
                                 client_id="synthetic-erp", tenant_id="synthetic", workbench_origin="http://127.0.0.1:18872")
    profile = {"tenantId": cfg.tenant_id, "subject": "usr-synthetic-1", "externalSubject": "synthetic-1",
               "issuer": cfg.issuer, "roles": ["ADMIN"], "enabled": True, "displayName": "测试管理员"}
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14), identity_config=cfg,
                     identity_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=profile)))
    cookie = app.state.auth.establish({"access_token": "synthetic-access-token", "id_token": "prevalidated-unit-fixture-only",
                                       "expires_at": time.time() + 3600, "userinfo": {"iss": cfg.issuer, "sub": "synthetic-1"}})
    client = TestClient(app, base_url="http://127.0.0.1:18872")
    client.cookies.set(app.state.auth.cookie_name, cookie)
    return client


def test_attendance_listing_no_longer_references_an_undefined_row(platform):
    response = platform.get("/api/erp/office/people/attendance", params={"starts_on": "2026-09-01", "ends_on": "2026-09-14"})
    assert response.status_code != 500, response.text
    assert response.status_code == 200, response.text


def test_modules_resolve_their_previously_missing_names():
    from core import employee_advance_payroll_offset
    from core.erp_business import budgets, purchase_changes, reporting
    from core.erp_business.repository import PREFIX
    assert employee_advance_payroll_offset.PREFIX == budgets.PREFIX == purchase_changes.PREFIX == PREFIX
    assert reporting.Store.__name__ == "Store"
    source = open(reporting.__file__, encoding="utf-8").read()
    service_chain = source[source.index("def service_chain_at"):]
    service_chain = service_chain[:service_chain.index("\n    def ", 1)]
    assert "def obligation_cash_journal_problems" in service_chain
    assert "def service_advance_apply_journal_problems" in service_chain
