"""Object/purpose-bound, memory-only fresh OIDC proof; no local password check.

The OAuth state/nonce/PKCE validation belongs to Authlib in platform_sso.
This manager additionally checks auth_time, same Core subject and current scope.
"""
from hashlib import sha256
import math
import secrets
import time
from urllib.parse import urlencode

from fastapi import HTTPException
from core.store import encoded

SECONDS = 300
FLOW_KEY = 'office_private_fresh'


class PrivateStepUp:
    def __init__(self, auth, authority, audit):
        self.auth, self.authority, self.audit = auth, authority, audit
        self.pending, self.grants, self.attempts = {}, {}, {}
        self.clock = time.monotonic

    def purge(self):
        stamp = self.clock()
        for pool in (self.pending, self.grants):
            for key, value in list(pool.items()):
                entry = self.auth.sessions.get(value['sid'])
                if (entry is None or self.auth._expired(entry) or
                        not 0 <= stamp-value['started'] < SECONDS):
                    pool.pop(key, None)
        self.attempts = {k:[x for x in v if 0 <= stamp-x < 60]
                         for k,v in self.attempts.items() if any(0 <= stamp-x < 60 for x in v)}

    def actor(self, entry):
        return (entry['tenant_id'], entry['username'])

    def proof(self, entry, domain, subject, purpose):
        result = self.authority(entry, domain, subject, purpose)
        return sha256(encoded(result).encode()).hexdigest()

    def begin(self, request, domain, subject, purpose):
        with self.auth.lock:
            entry = self.auth.write(request)
            proof = self.proof(entry, domain, subject, purpose)
            self.purge()
            sid = request.state.sid
            stamp = self.clock()
            # Account/SID bounds initiation; address is not retained in the audit.
            address = request.client.host if request.client else 'local'
            rate_key = sha256(encoded([sid, address]).encode()).hexdigest()
            attempts = self.attempts.get(rate_key, [])
            if len(attempts) >= 5:
                raise HTTPException(429, '验证次数较多，请一分钟后再打开资料。')
            if len(self.pending) >= 1000 or len(self.attempts) >= 2000 and rate_key not in self.attempts:
                raise HTTPException(429, '正在验证的资料较多，请稍后再试。')
            self.attempts[rate_key] = [*attempts, stamp]
            # A fresh request revokes this object's existing proof and pending flows.
            for pool in (self.pending, self.grants):
                for key, value in list(pool.items()):
                    if (value['sid'],value['domain'],value['subject']) == (sid,domain,subject):
                        pool.pop(key, None)
            ticket = secrets.token_urlsafe(32)
            self.pending[ticket] = {'sid':sid, 'actor':self.actor(entry), 'domain':domain,
                'subject':subject, 'purpose':purpose, 'proof':proof,
                'started':stamp, 'wall':time.time(), 'launched':False}
            request.session.clear()
            # Only an opaque one-use reference goes into the signed flow cookie.
            request.session[FLOW_KEY] = ticket
            return {'redirect':'/api/identity/fresh'}

    def launch(self, request):
        with self.auth.lock:
            self.purge()
            entry = self.auth.session(request)
            ticket = request.session.get(FLOW_KEY)
            value = self.pending.get(ticket)
            if (not value or value['launched'] or value['sid'] != request.state.sid or
                    value['actor'] != self.actor(entry) or
                    value['proof'] != self.proof(entry,value['domain'],value['subject'],value['purpose'])):
                raise HTTPException(403, '资料验证已失效，请返回原资料重新打开。')
            value['launched'] = True
            return ticket

    def cancel(self, ticket):
        with self.auth.lock:
            self.pending.pop(ticket, None)

    def finish(self, request, ticket, token):
        with self.auth.lock:
            self.purge()
            # Consume even on mismatch or failed proof; a callback cannot be replayed.
            value = self.pending.pop(ticket, None)
            if not value or not value['launched']:
                raise HTTPException(403, '资料验证已失效，请返回原资料重新打开。')
            entry = self.auth.sessions.get(value['sid'])
            if not entry or self.auth._expired(entry) or self.actor(entry) != value['actor']:
                raise HTTPException(401, '登录已过期，请重新登录后打开资料。')
            if request.cookies.get(self.auth.cookie_name):
                current = self.auth.local_session(request)
                if current is not entry:
                    raise HTTPException(403, '验证账号已有变化，请使用原账号重新打开资料。')
            info, expires = token.get('userinfo'), token.get('expires_at')
            authenticated = info.get('auth_time') if isinstance(info,dict) else None
            now = time.time()
            if (not token.get('id_token') or not isinstance(info,dict) or
                    info.get('iss') != self.auth.provider.issuer or
                    info.get('sub') != entry['_external_subject'] or
                    type(expires) not in {int,float} or not math.isfinite(expires) or expires <= now or
                    type(authenticated) not in {int,float} or not math.isfinite(authenticated) or
                    not value['wall']-30 <= authenticated <= now+30 or now-authenticated > SECONDS+30):
                raise HTTPException(403, '未能确认本次身份验证，请重新打开资料。')
            profile = self.auth.profile(token.get('access_token'))
            if (profile['subject'] != entry['_subject'] or
                    profile['externalSubject'] != entry['_external_subject']):
                raise HTTPException(403, '验证账号与原登录账号不同，请使用原账号重试。')
            # Never revive a revoked/expired original session with the fresh token.
            self.auth.refresh_identity(entry)
            def guard():
                if (self.auth.sessions.get(value['sid']) is not entry or self.auth._expired(entry)):
                    raise HTTPException(401, '登录已过期，请重新登录。')
                self.auth.refresh_identity(entry)
                if self.proof(entry,value['domain'],value['subject'],value['purpose']) != value['proof']:
                    raise HTTPException(403, '资料归属或岗位已有变化，请重新打开资料。')
            guard()
            if len(self.grants) >= 1000:
                raise HTTPException(429, '打开的资料较多，请先锁定不用的资料。')
            self.audit(entry,value,guard)
            guard()
            key = (value['sid'],value['domain'],value['subject'],value['purpose'])
            self.grants[key] = {**value, 'started':self.clock(), 'generation':secrets.token_urlsafe(24)}
            # Navigation hint only. No credential or authorization token in the URL.
            return '/#' + urlencode({'office_private':value['domain'],
                'subject':value['subject'],'purpose':value['purpose']})

    def require(self, request, domain, subject, purpose, lease=None):
        with self.auth.lock:
            entry = self.auth.write(request)
            self.purge()
            key = (request.state.sid,domain,subject,purpose)
            value = self.grants.get(key)
            if (not value or value['actor'] != self.actor(entry) or
                    value['proof'] != self.proof(entry,domain,subject,purpose)):
                self.grants.pop(key, None)
                raise HTTPException(403, '私密资料已锁定，请重新验证身份后打开。')
            current = (*key,value['generation'])
            if lease is not None and current != lease:
                raise HTTPException(403, '本次资料验证已变化，请重新打开资料。')
            return current

    def remaining(self, request, domain, subject, purpose):
        with self.auth.lock:
            try:
                lease = self.require(request,domain,subject,purpose)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return 0
            return max(0,math.ceil(SECONDS-(self.clock()-self.grants[lease[:4]]['started'])))

    def lock(self, request, domain, subject):
        with self.auth.lock:
            self.auth.write(request)
            self.purge()
            for pool in (self.pending,self.grants):
                for key,value in list(pool.items()):
                    if (value['sid'],value['domain'],value['subject']) == (request.state.sid,domain,subject):
                        pool.pop(key,None)
            return {'unlocked':False, 'expires_in':0}
