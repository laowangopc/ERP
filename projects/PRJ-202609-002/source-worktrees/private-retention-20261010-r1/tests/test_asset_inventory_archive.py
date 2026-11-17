"""Desired native inventory archive contract; every fact and original is synthetic."""
from io import BytesIO
import json
from zipfile import ZipFile

import pytest

from tests.test_assets import asset, start, latest, count, finish, BASE


def completed_inventory(client):
    first, second = asset(client), asset(client)
    batch = start(client, first, second)
    for row in (first, second):
        batch = count(client, batch, latest(client, row))
    return finish(client, batch), first, second


def test_closed_inventory_download_retains_both_facts_and_owned_originals(client):
    batch, first, second = completed_inventory(client)
    response = client.get(BASE + 'inventories/' + batch['id'] + '/archive')
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as packet:
        manifest = json.loads(packet.read('manifest.json'))
        assert manifest['format'] == 'function-asset-inventory-archive/1'
        assert manifest['historical_only'] is True
        assert manifest['current_asset_validated'] is False
        assert manifest['professional_approval_verified'] is False
        record = json.loads(packet.read('inventory/record.json'))
        assert record['inventory'] == batch
        assert set(record['inventory']['data']['items']) == {first['id'], second['id']}
        assert len(record['originals']) == 2
        assert {row['owner_id'] for row in record['originals']} == {first['id'], second['id']}
        assert set(packet.namelist()) == {'manifest.json', 'inventory/record.json', 'README.md', 'Verify-Archive.py',
            *[row['path'] for row in record['originals']]}


@pytest.mark.parametrize('cancelled', [False, True])
def test_unfinished_or_cancelled_inventory_has_no_completion_archive(client, cancelled):
    row = asset(client)
    batch = start(client, row)
    if cancelled:
        batch = finish(client, batch, action='cancel')
    response = client.get(BASE + 'inventories/' + batch['id'] + '/archive')
    assert response.status_code == 409, response.text


def test_existing_native_inventory_close_keeps_final_facts_and_every_count(client):
    batch, first, second = completed_inventory(client)
    assert batch['data']['status'] == 'closed'
    assert batch['version'] == 4
    for row in (first, second):
        item = batch['data']['items'][row['id']]
        assert len(item['counts']) == 1
        assert item['final'] == item['counts'][0]['expected']
        assert item['counts'][0]['evidence_ids'] == row['data']['originals']
