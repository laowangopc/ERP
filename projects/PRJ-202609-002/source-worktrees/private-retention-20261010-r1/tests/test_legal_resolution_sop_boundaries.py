from copy import deepcopy
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest

from tests.test_legal_workflows import fresh, BASE, done_native
from tests.test_legal_resolution_sop import native_and_sop


def test_semantic_graph_rejects_disconnected_contract_even_without_source_comparison(client):
    owner, case, previous, current, raw = native_and_sop(client)
    with ZipFile(BytesIO(raw)) as package:
        ledger = json.loads(package.read(f"contracts/{owner['id']}/resolutions/ledger.json"))
    unrelated = deepcopy(ledger['contracts'][0]); unrelated['id'] = str(uuid4())
    unrelated['data'].pop('previous_id', None); unrelated['data'].pop('replaced_by', None)
    ledger['contracts'].append(unrelated)
    from core.legal_workflow_resolution import lwr_validate
    with pytest.raises(ValueError):
        lwr_validate(ledger, current=True)


def test_unreadable_resolution_json_returns_unknown_not_an_internal_crash_and_no_writes(client, setup):
    owner, case, previous, current, raw = native_and_sop(client)
    legal = setup[1].state.domains['legal']
    with legal.store.connect() as db:
        db.execute('UPDATE records SET data=? WHERE id=?', ('not-json', current['id']))
        before = {table: [tuple(row) for row in db.execute('SELECT * FROM ' + table)] for table in ('records', 'events', 'commands')}
    result = fresh(client, case)
    assert result['business_check']['closed_current'] is False
    assert result['business_check']['problems']
    assert client.get(f"{BASE}/cases/{case['id']}/archive").status_code == 409
    with legal.store.connect() as db:
        assert {table: [tuple(row) for row in db.execute('SELECT * FROM ' + table)] for table in before} == before


def test_absent_decisions_preserve_legacy_completed_stage_shape(client, setup):
    owner, original = done_native(client)
    business = setup[1].state.workflows['legal'].business
    native, current = business.source(dict(domain='legal', kind='contract', id=owner['id']))
    actual = business.stage('legal.contract_archive', native, current)
    expected = dict(result=owner['data'].get('result'), archive_note=owner['data'].get('archive_note'),
                    contract_history=owner['data']['obligation_history'], status=owner['data']['status'])
    assert actual == expected, 'No decision exists: do not invalidate an old completed native-result checkpoint merely by adding the adapter'
