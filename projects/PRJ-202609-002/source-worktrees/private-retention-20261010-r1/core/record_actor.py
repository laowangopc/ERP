"""Public actor snapshot scoped to one already-authorized synchronous mutation."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

_actor=ContextVar('erp_record_actor',default=None)


@contextmanager
def record_actor(snapshot):
    # Never retain the login dictionary, tokens or session identifiers here.
    public=None if snapshot is None else {key:deepcopy(snapshot[key]) for key in ('actor','display_name','tenant_id','roles')}
    token=_actor.set(public)
    try:yield
    finally:_actor.reset(token)


def recorded_actor(actor):
    value=_actor.get()
    return deepcopy(value) if value is not None and value['actor']==actor else None
