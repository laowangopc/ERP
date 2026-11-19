"""Private account conversations reusing the native deterministic SOP guide."""
from copy import deepcopy
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from agents.conversations import AgentConversations
from core.contracts import Input, Command
from core.erp_attribution import Kind
from core.erp_office_policy import actor_snapshot, owner
from core.erp_office_workflows import PREFIX
from core.store import Conflict, Missing, encoded, store_exists
from core.write_authority import protected_write


class OfficeConversationStart(Input):
    key: str = Field(min_length=8, max_length=128)
    synthetic: bool = Field(strict=True)


class OfficeConversationTurn(Command):
    question: str = Field(min_length=2, max_length=2000)
    focus: Literal['next', 'missing', 'blockers', 'progress', 'history'] | None = None
    synthetic: bool = Field(strict=True)


class OfficeConversations:
    def __init__(self, flows, root):
        self.flows, self.root, self.services = flows, Path(root), {}
        auth = flows.auth
        self.router = APIRouter(prefix=PREFIX, dependencies=[Depends(auth.read)])

        @self.router.get('/{kind}/cases/{case_id}/conversations')
        def listing(kind: Kind, case_id: UUID, request: Request, before: UUID | None = None,
                    limit: int = Query(default=25, ge=1, le=100), identity=Depends(auth.read)):
            check = flows.items.reader(request, identity)
            with flows.office.lock:
                case = self.case(kind, str(case_id), identity)
                service = self.service(kind)
                if service is None:
                    result = {'items': [], 'next': None}
                else:
                    where, args = self.scope(str(case_id), identity)
                    with service.store.connect() as db:
                        cursor = None
                        if before:
                            raw = db.execute('SELECT rowid FROM records WHERE id=? AND ' + where, [str(before), *args]).fetchone()
                            if raw is None:raise Missing('对话列表位置已失效，请重新查询。')
                            cursor = raw['rowid']
                        rows = db.execute("SELECT id,version,json_array_length(json_extract(data,'$.turns')) AS turn_count,"
                            "json_extract(data,'$.turns[#-1].at') AS last_at FROM records WHERE " + where +
                            ' AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT ?', [*args, cursor, cursor, limit+1]).fetchall()
                        items = [dict(row) for row in rows[:limit]]
                        result = {'items': items, 'next': items[-1]['id'] if len(rows)>limit else None}
            check()
            return result

        @self.router.post('/{kind}/cases/{case_id}/conversations')
        def start(kind: Kind, case_id: UUID, body: OfficeConversationStart, request: Request, identity=Depends(auth.write)):
            flows.items.current(identity); flows.office.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))

            def execute(guard):
                case = self.case(kind, str(case_id), identity)
                service = self.service(kind, create=True)

                def current():
                    guard(); flows.items.same_roles(identity, roles); flows.require_case(kind, case, identity)

                def persist(db):
                    where, args = self.scope(str(case_id), identity, own_only=True)
                    if db.execute('SELECT count(*) FROM records WHERE ' + where, args).fetchone()[0] >= 100:
                        raise Conflict('本账号在这条流程的对话已达 100 条，请保留原对话并联系维护人员分包。')
                    identifier = str(uuid4())
                    data = {'case_id': str(case_id), 'turns': [], 'created_by': identity['username'],
                        'office_schema': 1, 'office_owner': actor_snapshot(identity),
                        'office_source': deepcopy(case['data']['office_source'])}
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)', (identifier, 'agent_conversation', 1, encoded(data)))
                    service.store.event(db, identifier, 'created', 1)
                    return service.store.get(identifier, db)
                row = service.store.command(body.key, ['office.conversation.start', kind, str(case_id),
                    body.model_dump(mode='json'), identity['username'], identity['tenant_id']], persist, guard=current)
                self.require_conversation(row, case, identity)
                result = service.get(row['id']); current()
                return result
            return protected_write(auth, flows.office.lock, request, identity, execute)

        @self.router.get('/{kind}/cases/{case_id}/conversations/{conversation_id}')
        def detail(kind: Kind, case_id: UUID, conversation_id: UUID, request: Request, identity=Depends(auth.read)):
            check = flows.items.reader(request, identity)
            with flows.office.lock:
                case = self.case(kind, str(case_id), identity)
                service = self.existing(kind)
                row = self.load(service, str(conversation_id), str(case_id), identity)
                self.require_conversation(row, case, identity)
                result = service.get(row['id'])
            check()
            return result

        @self.router.post('/{kind}/cases/{case_id}/conversations/{conversation_id}/turns')
        def turn(kind: Kind, case_id: UUID, conversation_id: UUID, body: OfficeConversationTurn,
                 request: Request, identity=Depends(auth.write)):
            flows.items.current(identity); flows.office.erp._check_mode(body.synthetic)
            roles = tuple(sorted(identity['roles']))

            def execute(guard):
                case = self.case(kind, str(case_id), identity); service = self.existing(kind)
                row = self.load(service, str(conversation_id), str(case_id), identity)
                self.require_conversation(row, case, identity, write=True)

                def current():
                    guard(); flows.items.same_roles(identity, roles)
                    # Current source access is required even for historical-only replies.
                    flows.require_case(kind, case, identity)
                    self.require_conversation(row, case, identity, write=True)
                result = service.answer(row['id'], body.version, body.key, body.question, body.focus, guard=current)
                current()
                return result
            return protected_write(auth, flows.office.lock, request, identity, execute)

    def service(self, kind, *, create=False):
        domain = self.flows.engine(kind).domain
        if domain not in self.services:
            database = self.root / domain / 'agent-conversations' / (
                'test.sqlite3' if self.flows.office.erp.mode == 'synthetic-only' else 'records.sqlite3')
            if not create and not store_exists(database):return None
            self.services[domain] = AgentConversations(self.root, domain, self.flows.engine(kind), mode=self.flows.office.erp.mode)
        return self.services[domain]

    def existing(self, kind):
        service = self.service(kind)
        if service is None:raise Missing('没有找到本人可查看的对话。')
        return service

    def case(self, kind, identifier, identity):
        row = self.flows.raw(kind, identifier)
        self.flows.require_case(kind, row, identity)
        return row

    @staticmethod
    def scope(case_id, identity, *, own_only=False):
        where = ("kind='agent_conversation' AND json_extract(data,'$.office_schema')=1 AND "
            "json_extract(data,'$.case_id')=? AND json_extract(data,'$.office_owner.tenant_id')=? AND "
            "json_extract(data,'$.created_by')=json_extract(data,'$.office_owner.actor')")
        args = [case_id, identity['tenant_id']]
        if own_only or 'ADMIN' not in identity['roles']:
            where += " AND json_extract(data,'$.office_owner.actor')=?"; args.append(identity['username'])
        return where, args

    def load(self, service, identifier, case_id, identity):
        where, args = self.scope(case_id, identity)
        with service.store.connect() as db:
            return service.store.row(db.execute('SELECT * FROM records WHERE id=? AND ' + where, [identifier, *args]).fetchone())

    @staticmethod
    def require_conversation(row, case, identity, *, write=False):
        data = row['data']
        if (row['kind'] != 'agent_conversation' or not owner(row) or data.get('created_by') != owner(row) or
                data['office_owner'].get('tenant_id') != identity['tenant_id'] or data.get('case_id') != case['id'] or
                data.get('office_source') != case['data']['office_source'] or
                owner(row) != identity['username'] and 'ADMIN' not in identity['roles']):
            raise Missing('没有找到本人可查看的对话，原历史仍保留。')
        if write and owner(row) != identity['username']:
            raise HTTPException(403, '请新建本人对话，不代替其他账号追加提问。')
