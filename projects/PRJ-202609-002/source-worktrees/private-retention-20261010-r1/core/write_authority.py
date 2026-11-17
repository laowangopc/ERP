"""Request-bound authority across an existing guarded Store transaction.

No auth mutex during domain/SQLite queue waits. A busy auth mutex aborts the
unmutated transaction; domain is released BEFORE waiting and retrying the same
request. Once BEGIN succeeds and the first Store guard acquires auth without
blocking, hold it through commit/receipt return; expiry/CSRF is still rechecked
by every Store guard. Does not change Store, auth or business/idempotency rules.
"""
from fastapi import HTTPException


class _RetryAuthority(RuntimeError):
    """Internal unmutated transaction retry; never a caller-visible result."""


def protected_write(auth,domain_lock,request,identity,operation,*,extra_guard=None):
    sid=request.state.sid;actor=identity['username']
    def check():
        current=auth.write(request)
        if request.state.sid!=sid or current['username']!=actor:
            raise HTTPException(401,'登录状态已改变，请重新登录后再办理。')
        return current
    while True:
        check()
        held=[False]
        def transaction_guard():
            # Only passed to Store.command/change: first invocation is after
            # actual BEGIN, before reading a cached receipt or mutating facts.
            if not held[0]:
                if not auth.lock.acquire(blocking=False):raise _RetryAuthority()
                held[0]=True
            current=check()
            if extra_guard is not None:extra_guard()
            return current
        try:
            with domain_lock:
                try:
                    return operation(transaction_guard)
                finally:
                    if held[0]:auth.lock.release()
        except _RetryAuthority:
            # Store has rolled back and domain_lock has been released. Never
            # wait on auth while blocking an existing auth-first native route.
            with auth.lock:check()
