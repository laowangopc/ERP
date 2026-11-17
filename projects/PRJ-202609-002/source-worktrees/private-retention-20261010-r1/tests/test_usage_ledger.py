import pytest

from production.usage_ledger import UsageBudget, UsageBudgetExceeded, UsageLedger, UsageLedgerError


def record_args(**overrides):
    values = dict(
        request_hash="a" * 64,
        domain="finance",
        kind="vision",
        provider="siliconflow",
        model="Qwen/Qwen3.5-9B",
        attempted_models=("Qwen/Qwen3.5-9B",),
        fallback_used=False,
        usage={"total_tokens": 9},
    )
    values.update(overrides)
    return values


def test_ledger_is_redacted_and_hash_chained(tmp_path):
    path = tmp_path / "usage.jsonl"
    ledger = UsageLedger(path)
    first = ledger.record(**record_args())
    second = ledger.record(**record_args(request_hash="b" * 64, kind="text", usage={"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}))

    raw = path.read_text(encoding="utf-8")
    assert "prompt text" not in raw
    assert "api-secret" not in raw
    assert "content bytes" not in raw
    assert first["prev_hash"] == ""
    assert second["prev_hash"] == first["event_hash"]
    assert ledger.verify() == {"valid": True, "entries": 2, "bytes": len(raw.encode()), "last_hash": second["event_hash"]}


def test_tampering_fails_closed(tmp_path):
    path = tmp_path / "usage.jsonl"
    ledger = UsageLedger(path)
    ledger.record(**record_args())
    raw = path.read_text(encoding="utf-8").replace('"total_tokens":9', '"total_tokens":10')
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(UsageLedgerError):
        ledger.verify()
    with pytest.raises(UsageLedgerError):
        UsageLedger(path)


def test_size_bound_is_enforced(tmp_path):
    ledger = UsageLedger(tmp_path / "usage.jsonl", max_bytes=1024)
    with pytest.raises(UsageLedgerError):
        for index in range(20):
            token = f"{index:064x}"
            ledger.record(**record_args(request_hash=token))


def test_usage_summary_and_budget_guard(tmp_path):
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    ledger.record(**record_args(usage={"prompt_tokens": 3, "completion_tokens": 4}))
    assert ledger.usage_summary()["total_tokens"] == 7
    assert UsageBudget(ledger, max_total_tokens=10, reserve_tokens=3).check()["allowed"] is True
    with pytest.raises(UsageBudgetExceeded):
        UsageBudget(ledger, max_total_tokens=9, reserve_tokens=3).check()
    with pytest.raises(UsageBudgetExceeded):
        UsageBudget(ledger, max_calls=1, reserve_tokens=1).check(attempts=2)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"request_hash": "short"},
        {"domain": "unknown"},
        {"kind": "audio"},
        {"usage": {"total_tokens": True}},
    ],
)
def test_record_rejects_invalid_or_unsafe_values(tmp_path, kwargs):
    ledger = UsageLedger(tmp_path / "usage.jsonl")
    with pytest.raises(UsageLedgerError):
        ledger.record(**record_args(**kwargs))
