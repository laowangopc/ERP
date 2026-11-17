"""Native cash availability/locks shared with source-bound ERP accounting.

Free cash reservations consume availability. Links backed by an existing native
purchase allocation consume only that allocation's unlinked capacity, never a
second copy of the bank amount. Originals and inactive history are retained.
"""
from decimal import Decimal,InvalidOperation

from core.store import Conflict,Store

KIND='erp_cash_attribution'


def amount(value):
    try:
        if not isinstance(value,str):raise ValueError()
        result=Decimal(value)
        if not result.is_finite() or result<0 or result>Decimal('999999999999.99') or result!=result.quantize(Decimal('.01')):raise ValueError()
        return result
    except (InvalidOperation,ValueError,TypeError):raise Conflict('原资金会计关联金额需要核对，请保留记录并联系财务处理。') from None


def rows(db,entry_id=None,*,alias=None,allocation_id=None):
    if alias not in {None,'business_finance'}:raise ValueError('unexpected cash participant alias')
    table=(alias+'.' if alias else '')+'records';where=['kind=?'];args=[KIND]
    if entry_id is not None:where.append("json_extract(data,'$.entry_id')=?");args.append(entry_id)
    if allocation_id is not None:where.append("json_extract(data,'$.native_allocation_id')=?");args.append(allocation_id)
    result=db.execute('SELECT * FROM '+table+' WHERE '+' AND '.join(where)+' ORDER BY rowid LIMIT 5001',args).fetchall()
    if len(result)>5000:raise Conflict('原资金关联记录较多，请先核对归档安排，不能只使用部分记录继续分配。')
    return [Store.row(x) for x in result]


def usage(db,entry_id):
    total=Decimal(0)
    for row in rows(db,entry_id):
        d=row['data']
        if d['active']:
            if d['coverage']=='free':total+=amount(d['amount'])
            elif d['coverage']!='purchase_allocation':raise Conflict('原资金关联用途不完整，请先核对。')
    return total


def allocation_usage(db,allocation_id,*,alias=None,exclude=None):
    return sum((amount(r['data']['amount']) for r in rows(db,alias=alias,allocation_id=allocation_id)
        if r['id']!=exclude and r['data']['active']),Decimal(0))


def assert_free(db,entry_id):
    if any(x['data']['active'] for x in rows(db,entry_id)):
        raise Conflict('原资金已有待审批或已生效的会计分类或凭证关联，请先撤回、解除或更正原关联，再修改原资金。')


def assert_allocation_free(db,allocation_id):
    if any(x['data']['active'] for x in rows(db,allocation_id=allocation_id)):
        raise Conflict('本采购分配已作为会计凭证依据，请先撤销凭证关联，再解除原分配；原记录和历史保留。')
