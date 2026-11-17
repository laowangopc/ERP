"""Deferred business adapters. No transport, profiles, subprocess or execution.

This protocol does not replace the already existing native Harness. Platform,
DSH and Codex wire mapping will require their own current authorization binding.
"""
from typing import Protocol

from core.erp_runtime_contracts import (RuntimeInvocation, RuntimeControl, RuntimeSessionRef,
    RuntimeSession, RuntimeEventPage, Provider)


class RuntimeNotConnected(RuntimeError):
    pass


class BusinessRuntimeAdapter(Protocol):
    def start(self, request: RuntimeInvocation) -> RuntimeSession: ...
    def turn(self, request: RuntimeInvocation, session: RuntimeSessionRef, expected_revision: int) -> RuntimeSession: ...
    def inspect(self, session: RuntimeSessionRef) -> RuntimeSession: ...
    def events(self, session: RuntimeSessionRef, after: int) -> RuntimeEventPage: ...
    def control(self, request: RuntimeControl) -> RuntimeSession: ...


class DeferredRuntimeAdapter:
    def __init__(self, provider: Provider):
        if provider not in {'platform', 'dsh', 'codex_server'}:
            raise ValueError('没有找到已定义的助手接入方式。')
        self.provider = provider

    def descriptor(self):
        return {'provider': self.provider, 'status': 'contract_only', 'executable': False,
                'network_enabled': False, 'business_write_enabled': False,
                'message': '已定义接入边界，尚未连接执行服务。'}

    def _unavailable(self):
        raise RuntimeNotConnected('助手执行服务尚未接入，请在原业务页面继续办理。')

    def start(self, request: RuntimeInvocation):
        return self._unavailable()

    def turn(self, request: RuntimeInvocation, session: RuntimeSessionRef, expected_revision: int):
        return self._unavailable()

    def inspect(self, session: RuntimeSessionRef):
        return self._unavailable()

    def events(self, session: RuntimeSessionRef, after: int):
        return self._unavailable()

    def control(self, request: RuntimeControl):
        return self._unavailable()
