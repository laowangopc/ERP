"""Unknown provider usage is a visible reservation, never fabricated billing."""
import httpx
import pytest
from production.model_gateway import ProviderResponseError
from tests.test_cloud_chat import BODY, gateway


def test_pending_attempt_is_visible_in_budget_monitor(tmp_path):
    service, ledger, seen = gateway(tmp_path, lambda _: httpx.Response(503), calls=10)
    service._usage_budget.max_total_tokens = 5000
    with pytest.raises(ProviderResponseError):
        service.chat('admin', BODY, allow_cloud=True)
    status = service.usage_status()
    assert status['total_tokens'] == 0 and status['budget_tokens'] == 4096
    assert status['unsettled_calls'] == 1 and status['remaining_tokens'] == 904
    assert status['status'] == 'warning' and status['usage_percent'] == 81.9
    assert 'usage.jsonl' not in str(status)


def test_successful_chat_settlement_releases_visible_reservation(tmp_path):
    service, ledger, seen = gateway(tmp_path)
    service.chat('people', BODY, allow_cloud=True)
    status = service.usage_status()
    assert status['total_tokens'] == status['budget_tokens'] == 40
    assert status['unsettled_calls'] == 0 and status['entries'] == 1
