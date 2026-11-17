"""Each historical discrepancy decision survives later counts, not only the final one."""
from tests.test_assets import asset, start, latest, count, finish, act, BASE


def repeated_differences(client):
    row = asset(client)
    batch = start(client, row)
    batch = count(client, batch, latest(client, row), location='测试实物位置 B')
    current = latest(client, row)
    first = act(client, current, 'resolve', outcome='working', location='测试实物位置 B',
                approval_reference='TEST-COUNT-DECISION-A')
    batch = count(client, batch, first, location='测试实物位置 C')
    second = act(client, latest(client, row), 'resolve', outcome='working', location='测试实物位置 C',
                 approval_reference='TEST-COUNT-DECISION-B')
    batch = finish(client, batch)
    return batch, row, first, second


def test_each_discrepancy_keeps_its_own_decision_before_recount_and_close(client):
    batch, row, first, second = repeated_differences(client)
    counts = batch['data']['items'][row['id']]['counts']
    assert len(counts) == 2 and all(item['mismatch'] for item in counts)
    assert counts[0]['resolution'] == first['data']['inventory_issue']
    assert counts[1]['resolution'] == second['data']['inventory_issue']
    assert counts[0]['resolution']['approval_reference'] == 'TEST-COUNT-DECISION-A'
    assert counts[1]['resolution']['approval_reference'] == 'TEST-COUNT-DECISION-B'
    assert counts[0]['resolution']['id'] != counts[1]['resolution']['id']
    assert batch['data']['items'][row['id']]['resolution'] == counts[1]['resolution']
    assert batch['version'] == 4
