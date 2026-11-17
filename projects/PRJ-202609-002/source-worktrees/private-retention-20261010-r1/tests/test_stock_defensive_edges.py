"""Three final source-shape and simultaneous native-pending-state checks."""
from copy import deepcopy
import pytest
from tests.conftest import setup, client  # noqa: F401
from tests.test_stock import opening, act, lot
from core.admin_stock_checks import admin_stock_checks
from core.store import encoded


@pytest.mark.parametrize('damage',['blob','deep_json'])
def test_unreadable_stock_serialization_is_unknown_not_an_unhandled_reader_error(client,setup,damage):
    row=opening(client,'1');host=setup[1].state.domains['people_admin']
    malformed=encoded(row['data']).encode('utf-8') if damage=='blob' else '{"nested":'+'['*1100+'0'+']'*1100+'}'
    with host.admin.connect() as db:db.execute('UPDATE records SET data=? WHERE id=?',(malformed,row['id']))
    projected=admin_stock_checks(host)
    assert projected['items'] and projected.get('coverage_complete') is False
    assert projected['items'][0]['step']=='review'


def test_pending_count_keeps_its_priority_and_date_when_threshold_changed_and_purchase_is_pending(client,setup):
    row=opening(client,'1')
    row=act(client,row,'replenish',reference='TEST-COMBINED-REPLENISH',quantity='9',code='TEST-COMBINED-ORDER',
            due='2026-09-20',estimated_unit_price='1',approval_reference='虚构补货核准')
    row=act(client,row,'configure',minimum='0',target='10',location='测试库房')
    row=act(client,row,'count',reference='TEST-COMBINED-COUNT',lot_id=lot(row),counted='1')
    result=admin_stock_checks(setup[1].state.domains['people_admin'])
    current=next(item for item in result['items'] if item.get('id')==row['id'])
    assert current['step']=='count' and current['due']=='2026-09-14'
    assert '盘点' in current['message'] and '采购仍在办' in current['message']
    assert '库存已恢复' not in current['message'],'A changed threshold is not an actual stock increase.'
