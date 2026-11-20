"""Container entrypoint observability: access log, request ids, readiness."""
import json
import logging

from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import server


def inner():
    def ok(_request):
        return PlainTextResponse("ok")

    def boom(_request):
        return JSONResponse({"error": "x"}, status_code=500)

    return Starlette(routes=[Route("/api/ok", ok), Route("/api/boom", boom), Route("/health", ok),
                             Route("/api/identity/callback", ok)])


def test_requests_get_an_id_and_one_structured_log_line_without_query(caplog):
    client = TestClient(server.Observed(inner(), slow_ms=10_000))
    with caplog.at_level(logging.INFO, logger="erp.access"):
        response = client.get("/api/identity/callback?code=secret-code&state=s")
        client.get("/health")  # healthy probes are not logged
    assert response.status_code == 200 and len(response.headers["x-request-id"]) == 16
    records = [r for r in caplog.records if r.name == "erp.access"]
    assert len(records) == 1
    fields = records[0].fields
    assert fields["path"] == "/api/identity/callback" and fields["status"] == 200
    assert fields["rid"] == response.headers["x-request-id"]
    assert "secret-code" not in json.dumps(fields) and "secret-code" not in records[0].getMessage()


def test_server_errors_and_slow_requests_raise_the_level(caplog):
    with caplog.at_level(logging.INFO, logger="erp.access"):
        TestClient(server.Observed(inner(), slow_ms=10_000)).get("/api/boom")
        TestClient(server.Observed(inner(), slow_ms=0)).get("/api/ok")
    levels = [(r.fields["path"], r.levelname, r.fields["slow"]) for r in caplog.records if r.name == "erp.access"]
    assert levels == [("/api/boom", "ERROR", False), ("/api/ok", "WARNING", True)]


def test_readiness_reports_database_state(monkeypatch):
    client = TestClient(server.Observed(inner()))
    monkeypatch.setattr(server, "database_ready", lambda: (True, "postgresql"))
    ready = client.get("/health/ready")
    assert ready.status_code == 200 and ready.json() == {"status": "ready", "database": "postgresql"}
    monkeypatch.setattr(server, "database_ready", lambda: (False, "PoolTimeout"))
    down = client.get("/health/ready")
    assert down.status_code == 503 and down.json()["status"] == "unavailable"


def test_json_formatter_emits_one_parseable_object():
    record = logging.LogRecord("erp.access", logging.WARNING, __file__, 1, "GET %s", ("/x",), None)
    record.fields = {"rid": "abc", "ms": 12.5}
    line = server.JsonFormatter().format(record)
    value = json.loads(line)
    assert value["msg"] == "GET /x" and value["level"] == "warning" and value["rid"] == "abc"
    assert "\n" not in line
