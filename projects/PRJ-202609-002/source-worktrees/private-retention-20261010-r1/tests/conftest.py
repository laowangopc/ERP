from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from datetime import date
import pytest
from fastapi.testclient import TestClient
from app import create_app

PASSWORD = "Synthetic-Test-2026!"

# The ERP foundation is a separate ninth store. Read-only/rollback checks must
# cover it as well as all original native stores, without silently filtering it.
BUSINESS_DATABASE_PATHS = frozenset({
    'erp/test.sqlite3', 'legal/test.sqlite3', 'people/test.sqlite3',
    'admin/test.sqlite3', 'finance/operations/test.sqlite3',
    'admin/workflows/test.sqlite3', 'finance/workflows/test.sqlite3',
    'legal/workflows/test.sqlite3', 'people/workflows/test.sqlite3',
})


def business_stores(app):
    native = app.state.domains['people_admin']
    stores = {'workflow-' + name: engine.store for name, engine in app.state.workflows.items()}
    stores.update(erp=app.state.erp.store, legal=app.state.domains['legal'].store,
                  people=native.people, admin=native.admin, cashbook=app.state.cashbook.store)
    assert len(stores) == len({store.path for store in stores.values()}) == len(BUSINESS_DATABASE_PATHS)
    root = app.state.erp.store.path.parents[1]
    assert {store.path.relative_to(root).as_posix() for store in stores.values()} == BUSINESS_DATABASE_PATHS
    return stores


def business_database_paths(root):
    paths = sorted(root.rglob('*.sqlite3'))
    assert {path.relative_to(root).as_posix() for path in paths} == BUSINESS_DATABASE_PATHS
    return paths


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    (root / "SYNTHETIC_ONLY").write_text("function-agents-integration/1\n", encoding="utf-8")
    app = create_app(root, password=PASSWORD, today=lambda: date(2026, 9, 14))
    client = TestClient(app, base_url="http://127.0.0.1")
    return client, app, root


@pytest.fixture
def client(setup):
    c, _, _ = setup
    response = c.post("/api/login", json={"username": "admin", "password": PASSWORD})
    assert response.status_code == 200
    c.headers["x-csrf-token"] = response.json()["csrf"]
    return c
