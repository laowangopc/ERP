"""Request-local readers for the native financial planning projection.

The native overview may inspect reimbursements, people, purchases and legal
bases. Rebind those readers on shallow copies, never on the live service graph.
Missing sources must not be initialized by a read. No writer API is delegated.
"""
from contextlib import contextmanager, ExitStack
from copy import copy

from core.reimbursement_summary import _snapshot
from core.store import Store


class _ReadStore:
    row=staticmethod(Store.row)

    def __init__(self,store,domain,mode,reader,*,namespace=''):
        self._store,self._reader=store,reader
        self._domain,self._mode,self._namespace=domain,mode,namespace
        self.path,self.root,self.domain,self.mode=store.path,store.root,store.domain,store.mode
        self.export_format=store.export_format

    def database(self):
        if self.domain!=self._domain or self.mode!=self._mode:
            raise ValueError('planning participant identity mismatch')
        suffix=':production' if self._mode=='production' else ''
        return self._reader(self._store,self._domain+suffix+self._namespace)

    @contextmanager
    def connect(self):
        yield self.database()

    def get(self,identifier,db=None):
        database=self.database()
        if db is not None and db is not database:
            raise ValueError('planning read participant mismatch')
        return self._store.get(identifier,database)


def _files(value,store):
    result=copy(value);result.store=store
    return result


@contextmanager
def planning_snapshot(finance):
    """Yield native planning and its query-only cash connection, under one lock.

    Finance and admin are always required by the native overview. People and
    legal snapshots are acquired and retained only when a current basis needs
    them; unused domains do not manufacture financial data or block an empty
    but otherwise valid financial projection.
    """
    mode=finance.store.mode
    if (mode not in {'synthetic-only','production'} or finance.store.domain!='finance'
            or finance.planning.finance is not finance or finance.planning.store is not finance.store
            or finance.purchases is not finance.people.purchases
            or finance.purchases.store is not finance.people.admin
            or finance.purchases.service is not finance.people):
        raise ValueError('planning service ownership mismatch')
    with finance.lock, ExitStack() as stack:
        databases={}

        def reader(store,identity):
            key=(id(store),identity)
            if key not in databases:
                databases[key]=stack.enter_context(_snapshot(store,identity))
            return databases[key]

        cash=_ReadStore(finance.store,'finance',mode,reader,namespace=':cashbook')
        admin=_ReadStore(finance.people.admin,'admin',mode,reader)
        people=_ReadStore(finance.people.people,'people',mode,reader)
        legal=_ReadStore(finance.purchases.sources.legal,'legal',mode,reader)
        local=copy(finance);local.store=cash
        person=copy(finance.people);person.admin=admin;person.people=people
        purchases=copy(finance.purchases);purchases.service=person;purchases.store=admin
        purchases.sources=copy(finance.purchases.sources);purchases.sources.legal=legal
        purchases.files=_files(finance.purchases.files,admin)
        local.people=person;local.purchases=purchases
        person.purchases=purchases;purchases.finance=local
        local.files=_files(finance.files,cash)
        for name in ('accounts','obligations','reimbursements','planning'):
            original=getattr(finance,name);child=copy(original)
            child.finance=local;child.store=cash
            if hasattr(original,'files'):child.files=_files(original.files,cash)
            setattr(local,name,child)
        database=cash.database()
        admin.database()
        yield local.planning,database
