"""Current authority for legacy administrator ERP routes.

This is a request/transaction guard, not a role directory or an application
authorization provider. Scoped employee routes must use their object policy.
"""
from fastapi import HTTPException

from core.write_authority import protected_write


class ErpAuthority:
    def __init__(self, auth):
        self.auth = auth

    def admin(self, identity):
        if getattr(self.auth, 'identity_mode', 'owner') != 'platform':
            return
        sid = identity.get('_sid') if identity else None
        if (not sid or self.auth.sessions.get(sid) is not identity or
                identity.get('tenant_id') != self.auth.provider.tenant_id):
            raise HTTPException(401, '登录状态已改变，请重新登录后办理。')
        if 'ADMIN' not in identity.get('roles', ()):
            raise HTTPException(403, '请由管理员维护公共资料和全局工作台。')

    def write(self, lock, request, identity, operation):
        self.admin(identity)
        result = protected_write(self.auth, lock, request, identity, operation,
                                 extra_guard=lambda: self.admin(identity))
        self.reader(request, identity)()
        return result

    def reader(self, request, identity):
        """Pin principal/scope before reading; refresh again before returning."""
        self.admin(identity)
        sid = request.state.sid
        actor = identity['username']
        roles = tuple(sorted(identity.get('roles', ())))

        def check():
            current = self.auth.read(request)
            if (request.state.sid != sid or current is not identity or
                    current['username'] != actor):
                raise HTTPException(401, '登录状态已改变，请重新打开页面。')
            self.admin(current)
            if tuple(sorted(current.get('roles', ()))) != roles:
                raise HTTPException(403, '账号权限已有变化，请重新查询。')
        check()
        return check
