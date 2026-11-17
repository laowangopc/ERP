"""Financial agent reads must neither create sources nor reserve writer paths."""
from datetime import date
import json
import sqlite3

from app import create_app
from core.mode import data_root
from core.store import Store
import pytest

from tests.test_cashbook import confirmed
from tests.test_finance_planning import classify, line, plan
from tests.test_flows import active as employee
from tests.test_obligations import active as payable
from tests.test_reimbursements import approve, submitted

METHODS=('spending_analysis','spending_metrics')


def read(app,method):
    return getattr(app.state.agent_hub.read_tools,method)()


def no_writers(monkeypatch):
    def forbidden(*args,**kwargs):
        raise AssertionError('A financial agent read opened a native writer connection')
    monkeypatch.setattr(Store,'connect',forbidden)


def graph(app):
    cash=app.state.cashbook
    return tuple(id(item) for item in (cash.store,cash.people,cash.purchases,cash.planning,
        cash.planning.finance,cash.reimbursements,cash.reimbursements.finance,
        cash.obligations,cash.obligations.finance,cash.purchases.sources.legal,
        cash.people.admin,cash.people.people))


def unavailable(result):
    assert result['available'] is False and result['mutated'] is False
    assert not result.get('actual') and not result.get('totals') and not result.get('rows')
    assert '核对' in result['message']
    assert not any(word in result['message'] for word in ('sqlite','identity','records','SELECT','Traceback'))


@pytest.mark.parametrize('method',METHODS)
def test_valid_empty_native_source_remains_available(setup,method):
    result=read(setup[1],method)
    assert result['available'] is True and result['mutated'] is False


@pytest.mark.parametrize('method',METHODS)
def test_even_valid_empty_projection_never_opens_a_writer(setup,monkeypatch,method):
    app=setup[1];before=graph(app);no_writers(monkeypatch)
    assert read(app,method)['available'] is True
    assert graph(app)==before


@pytest.mark.parametrize('method',METHODS)
def test_missing_finance_source_is_not_created_or_reported_as_zero(setup,method):
    app=setup[1];store=app.state.cashbook.store;original=store.path
    absent=original.with_name('missing-finance.sqlite3');assert not absent.exists()
    store.path=absent
    try:
        unavailable(read(app,method))
        assert not absent.exists()
    finally:store.path=original


@pytest.mark.parametrize('method',METHODS)
def test_wrong_finance_identity_is_not_a_valid_zero_report(setup,method):
    app=setup[1];path=app.state.cashbook.store.path
    with sqlite3.connect(path) as db:db.execute("UPDATE identity SET domain='legal'")
    unavailable(read(app,method))
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        assert db.execute('SELECT domain FROM identity').fetchall()==[('legal',)]


@pytest.mark.parametrize('method',METHODS)
def test_missing_required_admin_source_is_not_created(setup,method):
    app=setup[1];store=app.state.cashbook.people.admin;original=store.path
    absent=original.with_name('missing-admin.sqlite3');assert not absent.exists()
    store.path=absent
    try:
        unavailable(read(app,method))
        assert not absent.exists()
    finally:store.path=original


@pytest.mark.parametrize('method',METHODS)
def test_wrong_admin_identity_fails_closed_without_changing_it(setup,method):
    app=setup[1];path=app.state.cashbook.people.admin.path
    with sqlite3.connect(path) as db:db.execute("UPDATE identity SET domain='people'")
    unavailable(read(app,method))
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        assert db.execute('SELECT domain FROM identity').fetchall()==[('people',)]


@pytest.mark.parametrize('method',METHODS)
def test_current_cash_and_budget_values_survive_query_only_read(client,setup,monkeypatch,method):
    payment=confirmed(client,amount='50')
    classify(client,payment,[line('office','50')])
    plan(client,outflow='40',lines=[line('office','40')])
    app=setup[1];before=graph(app);no_writers(monkeypatch)
    result=read(app,method)
    assert result['available'] is True
    amounts=result['actual'] if method=='spending_analysis' else result['totals']
    assert amounts['net_outflow']=='50.00'
    assert graph(app)==before
    encoded=json.dumps(result)
    assert 'entry_id' not in encoded and 'issue_fingerprint' not in encoded


@pytest.mark.parametrize('method',METHODS)
def test_approved_employee_claim_uses_read_only_nested_people_and_admin(client,setup,monkeypatch,method):
    person=employee(client)
    approve(client,submitted(client,claimant_kind='employee',claimant=person['data']['name'],employee_id=person['id']))
    app=setup[1];before=graph(app);no_writers(monkeypatch)
    result=read(app,method)
    assert result['available'] is True and result['mutated'] is False
    assert graph(app)==before


@pytest.mark.parametrize('method',METHODS)
def test_contract_payable_uses_read_only_nested_legal_source(client,setup,monkeypatch,method):
    payable(client)
    app=setup[1];before=graph(app);no_writers(monkeypatch)
    result=read(app,method)
    assert result['available'] is True and result['mutated'] is False
    assert graph(app)==before


@pytest.mark.parametrize('method',METHODS)
def test_sql_write_is_denied_by_connection_not_only_a_prompt(setup,monkeypatch,method):
    app=setup[1];native=app.state.cashbook.planning.overview
    def attempt(period,db):
        db.execute('INSERT INTO records(id,kind,version,data,dedupe) VALUES(?,?,?,?,?)',
            ('read-only-sql-probe','synthetic_probe',1,'{}',None))
        return native(period,db)
    monkeypatch.setattr(app.state.cashbook.planning,'overview',attempt)
    unavailable(read(app,method))
    path=app.state.cashbook.store.path
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        assert db.execute("SELECT COUNT(*) FROM records WHERE id='read-only-sql-probe'").fetchone()==(0,)


@pytest.mark.parametrize('method',METHODS)
def test_production_mode_synthetic_fixture_uses_matching_read_identity(tmp_path,monkeypatch,method):
    # Local fictitious fixture only, never a deployed production directory.
    root=data_root(tmp_path/'mode-fixture','production',initialize=True)
    app=create_app(root,password='Synthetic-Production-Mode-Only!',
        today=lambda:date(2026,9,14),mode='production')
    no_writers(monkeypatch)
    assert read(app,method)['available'] is True


@pytest.mark.parametrize('method',METHODS)
@pytest.mark.parametrize('source',('finance','admin'))
@pytest.mark.parametrize('entry',('ask','token'))
def test_public_queries_explain_unavailable_sources_without_a_500(client,setup,method,source,entry):
    app=setup[1]
    token=client.post('/api/tools/token/finance').json()['token'] if entry=='token' else None
    store=app.state.cashbook.store if source=='finance' else app.state.cashbook.people.admin
    with sqlite3.connect(store.path) as db:db.execute("UPDATE identity SET domain='wrong-identity'")
    if entry=='token':
        response=client.post('/api/finance/tools/run',headers={'Authorization':'Bearer '+token},
            json={'name':'finance.'+method})
    else:
        question='本月费用和预算有何异常？' if method=='spending_analysis' else '请看最近几个月费用趋势和环比'
        response=client.post('/api/agents/finance/ask',json={'question':question,'synthetic':True})
    assert response.status_code==200,response.text
    result=response.json()
    tool=result if entry=='token' else result['analysis' if method=='spending_analysis' else 'metrics']
    unavailable(tool)
    if entry=='ask':
        assert '核对' in result['answer'] and result['mutated'] is False
        assert not any(word in result['answer'] for word in ('sqlite','wrong-identity','Traceback'))
