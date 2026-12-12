import pytest
from core.employee_advance_sources import KIND, EmployeeAdvanceSources
from core.store import Conflict


def row(**over):
    data = {'tenant_id': 't1', 'fields': {}, 'status': 'draft', 'created_by': {}, 'originals': [], 'history': [], 'root_id': 'a1',
            'replaces_id': None, 'fact_editors': []}
    data.update(over)
    return {'id': 'a1', 'kind': KIND, 'data': {k: v for k, v in data.items() if v is not ...}}


def test_new_request_without_predecessor_is_valid():
    assert EmployeeAdvanceSources._require_application_shape(None, row())['replaces_id'] is None


def test_missing_relationship_key_or_other_snapshot_is_rejected():
    with pytest.raises(Conflict):
        EmployeeAdvanceSources._require_application_shape(None, row(replaces_id=...))
    with pytest.raises(Conflict):
        EmployeeAdvanceSources._require_application_shape(None, row(root_id=None))
