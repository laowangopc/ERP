"""Version-pinned, human-evidenced SOP runs in separate per-domain stores.

This engine records work; it never pretends that a completed checklist executed
a payment, signature, account operation, or another domain's business command.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from uuid import uuid4
import base64
from contextlib import nullcontext

from core.store import Store, Conflict, Missing, encoded
from core.workflow_models import Definition, validate_materials
from core.workflow_files import validate_file, unpack_attachment, MAX_CASE_BYTES
from core.workflow_metrics import execution_metrics


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class Workflows:
    def __init__(self, root, domain, *, mode="synthetic-only", today=date.today, business=None):
        self.store = Store(root, domain, mode=mode, namespace="workflow")
        self.domain, self.mode, self.today = domain, mode, today
        self.business = business
        self.policy_context = None

    def _lock(self):
        return self.business.lock if self.business else nullcontext()

    def _business_check(self, data, db=None):
        if not self.business or not hasattr(self.business, 'inspect_case'):
            return None
        if getattr(self.business, 'transactional_inspection', False):
            return self.business.inspect_case(data, db)
        return self.business.inspect_case(data)

    def _validate_actions(self, definition):
        for step in definition['steps']:
            action = step.get('action', 'record')
            if action != 'record' and (not self.business or not action.startswith(self.domain + '.')):
                raise ValueError('此职能不支持该办理动作，请修改流程模板。')
        if self.business and hasattr(self.business,'validate_definition'):
            self.business.validate_definition(definition)

    def subjects(self):
        return self.business.subjects(self.domain) if self.business else []

    def _typed(self, object_id, kind, db=None):
        row = self.store.get(object_id, db)
        if row["kind"] != kind:
            raise Missing("没有找到这条流程记录，请刷新列表。")
        return row

    def _insert(self, db, kind, data, *, dedupe=None):
        object_id = str(uuid4())
        db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (object_id, kind, 1, encoded(data), dedupe))
        self.store.event(db, object_id, "created", 1)
        return self.store.get(object_id, db)

    def _replace(self, db, row, data, action):
        version = row["version"] + 1
        db.execute("UPDATE records SET version=?,data=? WHERE id=?", (version, encoded(data), row["id"]))
        self.store.event(db, row["id"], action, version)

    def templates(self):
        return self.store.list("workflow_template")

    def template_reviews(self):
        """Return active template governance checkpoints without mutating state.

        A missing or malformed review date is surfaced as ``missing`` rather
        than silently treated as current.  The caller can then open the
        template and explicitly record a review; this is deliberately not a
        background scheduler or an automatic approval.
        """
        items = []
        for row in self.templates():
            data = row["data"]
            if data.get("status") != "active":
                continue
            governance = data.get("governance") or {}
            due = governance.get("review_due")
            state = "missing"
            days = None
            if isinstance(due, str):
                try:
                    days = (date.fromisoformat(due) - self.today()).days
                except ValueError:
                    days = None
                if days is not None:
                    state = "overdue" if days < 0 else "due" if days == 0 else "upcoming"
            items.append({
                "template_id": row["id"],
                "domain": self.domain,
                "code": data["definition"].get("code"),
                "name": data["definition"].get("name"),
                "revision": data.get("revision"),
                "responsible": governance.get("responsible") or data["definition"].get("responsible"),
                "policy_reference": governance.get("policy_reference") or data["definition"].get("policy_reference"),
                "review_due": due,
                "reviewed_by": governance.get("reviewed_by"),
                "reviewed_at": governance.get("reviewed_at"),
                "state": state,
                "days_until_due": days,
            })
        return sorted(items, key=lambda item: (
            {"missing": 0, "overdue": 1, "due": 2, "upcoming": 3}.get(item["state"], 4),
            item["review_due"] or "9999-12-31", item["template_id"]))

    def template(self, object_id):
        return self._typed(object_id, "workflow_template")

    def create_template(self, body, actor, *, guard=None, record_check=None, command_context=None):
        definition = body.definition.model_dump(mode="json")
        self._validate_actions(definition)

        def operation(db):
            revisions = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_template'")]
            family = [r for r in revisions if r["data"]["definition"]["code"] == definition["code"]]
            prior = self._typed(body.previous_id, "workflow_template", db) if body.previous_id else None
            # Keep responsibility explicit and version-pinned.  A revision
            # inherits the prior owner only when the caller did not provide a
            # new one; an ordinary draft defaults to the authenticated owner.
            if not definition.get("responsible"):
                definition["responsible"] = ((prior or {}).get("data", {}).get("definition", {}).get("responsible")
                                               or actor)
            definition["responsible"] = definition["responsible"].strip()
            if definition.get("policy_reference"):
                definition["policy_reference"] = definition["policy_reference"].strip()
            if family and (not prior or prior["id"] not in {r["id"] for r in family}):
                raise Conflict("这个流程已有版本，请从已有模板创建新版。")
            if prior and (not family or prior["data"]["status"] == "draft"):
                raise Conflict("请先完成当前草稿，不要从草稿创建新版。")
            if any(r["data"]["status"] == "draft" for r in family):
                raise Conflict("已有待确认的新版本，请先处理该草稿。")
            revision = max((r["data"]["revision"] for r in family), default=0) + 1
            data = {
                "definition": definition, "revision": revision, "status": "draft",
                "previous_id": body.previous_id, "created_by": actor, "created_at": timestamp(),
                "approval": None, "history": [],
            }
            if record_check is not None:record_check(data)
            return self._insert(db, "workflow_template", data)
        payload = ["workflow-template", body.model_dump(mode="json"), actor]
        if command_context is not None:payload.append(command_context)
        return self.store.command(body.key, payload, operation, guard=guard)

    def edit_template(self, object_id, version, key, definition, actor):
        definition = Definition.model_validate(definition).model_dump(mode="json")
        self._validate_actions(definition)

        def change(row, db):
            if row["kind"] != "workflow_template" or row["data"]["status"] != "draft":
                raise Conflict("已启用的模板不能直接修改，请创建新版本。")
            if definition["code"] != row["data"]["definition"]["code"]:
                raise Conflict("模板编号不能修改，请另建流程。")
            if not definition.get("responsible"):
                definition["responsible"] = row["data"]["definition"].get("responsible") or actor
            definition["responsible"] = definition["responsible"].strip()
            if definition.get("policy_reference"):
                definition["policy_reference"] = definition["policy_reference"].strip()
            data = deepcopy(row["data"])
            data["history"].append({"action": "edited", "actor": actor, "at": timestamp(), "previous": data["definition"]})
            data["definition"] = definition
            return data
        return self.store.change(object_id, version, "template.edited", key, [definition, actor], change)

    def act_template(self, object_id, body, actor, *, guard=None, record_check=None):
        def change(row, db):
            if row["kind"] != "workflow_template":
                raise Missing("流程模板不存在，请刷新列表。")
            data = deepcopy(row["data"])
            if body.action == "publish":
                if data["status"] != "draft":
                    raise Conflict("只有草稿可以启用，请核对当前版本。")
                # Normalize older drafts that predate governance fields before
                # they can become active.  This is an in-record upgrade, not a
                # silent rewrite of any already published historical version.
                normalized = Definition.model_validate(data["definition"]).model_dump(mode="json")
                if not normalized.get("responsible"):
                    normalized["responsible"] = actor
                normalized["responsible"] = normalized["responsible"].strip()
                data["definition"] = normalized
                self._validate_actions(data['definition'])
                family = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_template'")]
                for other in family:
                    if other["id"] != object_id and other["data"]["definition"]["code"] == data["definition"]["code"]:
                        if other["data"]["revision"] > data["revision"] and other["data"]["status"] == "active":
                            raise Conflict("已有较新版本启用，请重新核对。")
                        if other["data"]["status"] == "active":
                            retired = deepcopy(other["data"])
                            retired["status"] = "retired"
                            retired["history"].append({"action": "replaced", "actor": actor, "at": timestamp(), "replacement": object_id})
                            self._replace(db, other, retired, "template.replaced")
                data["status"] = "active"
                reviewed_at = timestamp()
                cycle = int(data["definition"].get("review_cycle_days", 180))
                review_due = (self.today() + timedelta(days=cycle)).isoformat()
                data["governance"] = {
                    "responsible": data["definition"].get("responsible") or actor,
                    "policy_reference": data["definition"].get("policy_reference"),
                    "review_cycle_days": cycle,
                    "reviewed_by": actor,
                    "reviewed_at": reviewed_at,
                    "review_due": review_due,
                }
                data["governance_history"] = [deepcopy(data["governance"])]
                data["approval"] = {"actor": actor, "at": reviewed_at, "note": body.note,
                                     "governance": deepcopy(data["governance"])}
            elif body.action == "retire":
                if data["status"] != "active":
                    raise Conflict("此模板未启用，不需要停用。")
                data["status"] = "retired"
            elif body.action == "review":
                if data["status"] != "active":
                    raise Conflict("只有已启用模板可以登记复核，请先核对当前版本。")
                # Explicit review is the only operation that advances the
                # governance due date without creating a new SOP revision.
                # Normalize legacy active rows while the owner is looking at
                # them; published historical versions remain untouched.
                normalized = Definition.model_validate(data["definition"]).model_dump(mode="json")
                if not normalized.get("responsible"):
                    normalized["responsible"] = actor
                normalized["responsible"] = normalized["responsible"].strip()
                data["definition"] = normalized
                self._validate_actions(data["definition"])
                reviewed_at = timestamp()
                cycle = int(normalized.get("review_cycle_days", 180))
                governance = {
                    "responsible": normalized.get("responsible") or actor,
                    "policy_reference": normalized.get("policy_reference"),
                    "review_cycle_days": cycle,
                    "reviewed_by": actor,
                    "reviewed_at": reviewed_at,
                    "review_due": (self.today() + timedelta(days=cycle)).isoformat(),
                }
                data["governance"] = governance
                data.setdefault("governance_history", []).append(deepcopy(governance))
            data["history"].append({"action": body.action, "actor": actor, "at": timestamp(), "note": body.note})
            if record_check is not None:record_check(data)
            return data
        return self.store.change(object_id, body.version, "template." + body.action, body.key, [body.model_dump(), actor], change, guard=guard)

    def create_case(self, body, actor):
        if body.synthetic != (self.mode == "synthetic-only"):
            raise ValueError("资料类型与当前工作区不一致，请切换到正确的工作区。")
        with self._lock():
            return self.store.command(body.key, ["workflow-case", body.model_dump(mode="json"), actor],
                                      lambda db: self._create_case(db, body, actor))

    def _create_case(self, db, body, actor, *, recurrence=None, record_check=None):
        """The same native gates inside an existing workflow transaction."""
        if body.synthetic != (self.mode == "synthetic-only"):
            raise ValueError("资料类型与当前工作区不一致，请切换到正确的工作区。")
        template = self._typed(body.template_id, "workflow_template", db)
        if template["data"]["status"] != "active":
            raise Conflict("请先核对并启用流程模板，再开始办理。")
        definition = deepcopy(template["data"]["definition"])
        self._validate_actions(definition)
        bound = any(s.get('action', 'record') != 'record' for s in definition['steps'])
        if bound and not body.subject_id:
            raise ValueError('此流程需要关联实际业务，请先选择办理对象。')
        if body.subject_id and not self.business:
            raise ValueError('此职能暂不支持关联办理对象。')
        binding = self.business.binding(db, self.domain, body.subject_id) if body.subject_id else None
        if binding and hasattr(self.business,'validate_binding'):
            self.business.validate_binding(definition,binding)
        values = validate_materials(definition, body.materials)
        day = self.today()
        data = {
            "title": body.title, "status": "active", "template_id": template["id"],
            "template_revision": template["data"]["revision"], "definition": definition,
            "materials": values, "created_by": actor, "created_at": timestamp(),
            "steps": {step["key"]: {"status": "pending", "evidence": [], "result": None,
                "due": (day + timedelta(days=step["due_days"])).isoformat(), "history": []}
                for step in definition["steps"]},
            "history": [], "closed_at": None, "closed_by": None,
            "execution_mode": "human-recorded", "external_action_performed": False,
            "binding": binding,
        }
        if recurrence is not None:
            data['recurrence'] = deepcopy(recurrence)
        if record_check is not None:record_check(data)
        return self._insert(db, "workflow_case", data)

    @staticmethod
    def _dependent_keys(data, seeds):
        affected = set(seeds)
        while True:
            more = {step["key"] for step in data["definition"]["steps"] if affected.intersection(step["depends_on"])}
            if more <= affected:
                return affected
            affected.update(more)

    @staticmethod
    def condition_terms(condition):
        if not condition:
            return []
        return condition['conditions'] if 'conditions' in condition else [condition]

    @staticmethod
    def condition_state(data, term):
        selected = data['materials'].get(term['material'])
        if not selected:
            return 'undecided'
        if 'equals' in term:
            return 'active' if selected == term['equals'] else 'inactive'
        field = next((item for item in data.get('definition', {}).get('materials', [])
                      if item['key'] == term['material']), None)
        if not field or field['kind'] not in {'money', 'date'}:
            return 'undecided'
        try:
            left = Decimal(selected) if field['kind'] == 'money' else date.fromisoformat(selected)
            right = Decimal(term['value']) if field['kind'] == 'money' else date.fromisoformat(term['value'])
            comparisons = {'eq': left == right, 'ne': left != right, 'gt': left > right,
                           'gte': left >= right, 'lt': left < right, 'lte': left <= right}
            return 'active' if comparisons[term['compare']] else 'inactive'
        except (InvalidOperation, ValueError, KeyError, TypeError):
            return 'undecided'

    @staticmethod
    def applicability(data, step):
        condition = step.get('when')
        if not condition:
            return 'active'
        states = [Workflows.condition_state(data, term) for term in Workflows.condition_terms(condition)]
        if condition.get('operator') == 'any':
            return 'active' if 'active' in states else 'undecided' if 'undecided' in states else 'inactive'
        return 'inactive' if 'inactive' in states else 'undecided' if 'undecided' in states else 'active'

    @staticmethod
    def undecided_conditions(data, step):
        return list(dict.fromkeys(term['material'] for term in Workflows.condition_terms(step.get('when'))
                                  if Workflows.condition_state(data, term) == 'undecided'))

    @staticmethod
    def _invalidate(data, keys, actor, reason):
        if any((data['steps'][key].get('result') or {}).get('business') and not data['steps'][key]['result']['business'].get('observational') for key in keys):
            raise Conflict('相关步骤已更新业务台账，不能直接退回或替换材料。请另建纠正事项并保留原记录。')
        for key in keys:
            step = data["steps"][key]
            if step["status"] != "pending":
                step["history"].append({"status": step["status"], "evidence": deepcopy(step["evidence"]),
                    "result": deepcopy(step["result"]), "invalidated_by": actor, "at": timestamp(), "reason": reason})
                step.update(status="pending", evidence=[], result=None)

    def update_materials(self, object_id, body, actor):
        def change(row, db):
            if row["kind"] != "workflow_case" or row["data"]["status"] != "active":
                raise Conflict("请先恢复或重新打开办理，再修改材料。")
            data = deepcopy(row["data"])
            incoming = validate_materials(data["definition"], body.materials)
            changed = {key for key, value in incoming.items() if data["materials"].get(key, "") != value}
            seeds = {step["key"] for step in data["definition"]["steps"]
                     if changed.intersection(step["materials"]) or changed.intersection(
                         term['material'] for term in self.condition_terms(step.get('when')))}
            self._invalidate(data, self._dependent_keys(data, seeds), actor, body.reason)
            data["history"].append({"action": "materials.updated", "actor": actor, "at": timestamp(),
                "reason": body.reason, "previous": {key: data["materials"].get(key) for key in changed}})
            data["materials"].update(incoming)
            return data
        return self.store.change(object_id, body.version, "case.materials", body.key, [body.model_dump(), actor], change)

    def upload_attachment(self, object_id, material_key, body, raw, actor):
        metadata = validate_file(body.filename, raw)
        def change(row, db):
            if row['kind'] != 'workflow_case' or row['data']['status'] != 'active':
                raise Conflict('请先恢复办理，再上传材料。')
            data = deepcopy(row['data'])
            field = next((m for m in data['definition']['materials'] if m['key'] == material_key), None)
            if field is None or field['kind'] != 'file':
                raise ValueError('此项材料不接受原件，请核对流程要求。')
            existing = self._attachments(db, object_id)
            if len(existing) >= 160 or sum(a['data']['size'] for a in existing) + len(raw) > MAX_CASE_BYTES:
                raise Conflict('本次办理原件及历史已达容量上限，请另建关联事项保存后续资料。')
            affected = {s['key'] for s in data['definition']['steps'] if material_key in s['materials']}
            self._invalidate(data, self._dependent_keys(data, affected), actor, body.reason)
            previous = data['materials'].get(material_key)
            attachment = self._insert(db, 'workflow_attachment', {**metadata,
                'case_id': object_id, 'material_key': material_key, 'previous_id': previous,
                'created_by': actor, 'created_at': timestamp(), 'content_base64': base64.b64encode(raw).decode('ascii')})
            data['materials'][material_key] = attachment['id']
            data['history'].append({'action': 'attachment.uploaded', 'actor': actor, 'at': timestamp(),
                'material_key': material_key, 'attachment_id': attachment['id'], 'previous_id': previous, 'reason': body.reason})
            return data
        return self.store.change(object_id, body.version, 'case.attachment', body.key, [material_key, body.model_dump(), metadata, actor], change)

    def _attachments(self, db, object_id):
        return [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_attachment' AND json_extract(data,'$.case_id')=? ORDER BY rowid", (object_id,))]

    def attachment(self, object_id, attachment_id, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.attachment(object_id, attachment_id, connection)
        self._typed(object_id, 'workflow_case', db)
        row = self._typed(attachment_id, 'workflow_attachment', db)
        if row['data'].get('case_id') != object_id:
            raise Missing('该材料不属于本次办理，请从办理记录打开。')
        return unpack_attachment(row, object_id)

    def _verify_files(self, object_id, data, keys, db):
        for field in data['definition']['materials']:
            reference = data['materials'].get(field['key'])
            if field['key'] in keys and field['kind'] == 'file' and reference:
                meta, _ = self.attachment(object_id, reference, db)
                if meta['material_key'] != field['key']:
                    raise Conflict('原件与材料项目不一致，请重新上传正确原件。')

    def rebind(self, object_id, body, actor, *, guard=None, record_check=None, command_context=None):
        def change(row, db):
            if row['kind'] != 'workflow_case' or row['data']['status'] != 'active' or not self.business:
                raise Conflict('当前事项不能变更办理对象，请恢复办理后核对。')
            data = deepcopy(row['data'])
            # Once an action happened, do not silently transfer its result to a different person/asset.
            self._invalidate(data, set(data['steps']), actor, body.reason)
            previous = data.get('binding')
            data['binding'] = self.business.binding(db, self.domain, body.subject_id)
            if hasattr(self.business,'validate_binding'):
                self.business.validate_binding(data['definition'],data['binding'])
            data['history'].append({'action': 'binding.updated', 'previous': previous,
                'actor': actor, 'at': timestamp(), 'reason': body.reason})
            if record_check is not None:record_check(data)
            return data
        with self._lock():
            payload = [body.model_dump(), actor]
            if command_context is not None:payload.append(command_context)
            return self.store.change(object_id, body.version, 'case.binding', body.key, payload, change, guard=guard)

    @staticmethod
    def blockers(data, step):
        fields = {field["key"]: field["label"] for field in data["definition"]["materials"]}
        kinds = {field["key"]: field["kind"] for field in data["definition"]["materials"]}
        def condition_message(key):
            return ('请先选择：' if kinds[key] == 'choice' else '请先填写：') + fields[key]
        titles = {item["key"]: item["title"] for item in data["definition"]["steps"]}
        applicability = Workflows.applicability(data, step)
        if applicability == 'inactive':
            return ['按本次条件，这一步不适用。']
        if applicability == 'undecided':
            return [condition_message(key) for key in Workflows.undecided_conditions(data, step)]
        definitions = {item['key']: item for item in data['definition']['steps']}
        messages = []
        for key in step['depends_on']:
            parent_state = Workflows.applicability(data, definitions[key])
            if parent_state == 'undecided':
                messages.extend(condition_message(field) for field in
                                Workflows.undecided_conditions(data, definitions[key]))
            elif parent_state == 'active' and data['steps'][key]['status'] not in {'done', 'skipped'}:
                messages.append('请先完成：' + titles[key])
        messages.extend("请补充：" + fields[key] for key in step["materials"] if not data["materials"].get(key))
        return messages

    def act_case(self, object_id, body, actor, *, guard=None, record_check=None):
        def change(row, db):
            if row["kind"] != "workflow_case":
                raise Missing("办理记录不存在，请刷新列表。")
            data = deepcopy(row["data"])
            action, state = body.action, data["status"]
            source = self._business_check(data, db)
            receipt = None
            policy_check = self.policy_context.inspect(self, object_id, data, db) if self.policy_context else None
            if self.policy_context:
                self.policy_context.guard(policy_check, body)
            if source and action in {'complete_step','skip_step','close'}:
                if source.get('problems'):raise Conflict(source['problems'][0])
                if body.source_fingerprint!=source['fingerprint']:
                    raise Conflict('关联业务结果已变化，请重新打开流程核对后再确认。')
                if source['stale_steps']:
                    raise Conflict('此前核对的业务结果已变化，请先退回相关步骤重新核对。')
            step_action = action in {"complete_step", "skip_step", "reopen_step"}
            if not step_action and (body.step is not None or body.evidence):
                raise ValueError("本次操作不需要步骤材料，请返回后重新操作。")
            if step_action:
                if state != "active":
                    raise Conflict("请先恢复或重新打开办理，再处理步骤。")
                definition = next((s for s in data["definition"]["steps"] if s["key"] == body.step), None)
                if definition is None:
                    raise Missing("步骤不存在，请刷新流程。")
                step = data["steps"][body.step]
                if action == "reopen_step":
                    if body.evidence:
                        raise ValueError("退回时请填写原因；新的办理依据请在重新完成时记录。")
                    if step["status"] == "pending":
                        raise Conflict("这一步尚未完成，无需重新办理。")
                    self._invalidate(data, self._dependent_keys(data, {body.step}), actor, body.note)
                else:
                    branch_state = self.applicability(data, definition)
                    if branch_state == 'undecided':
                        raise Conflict('请先补齐条件材料，再核对这一步是否适用。')
                    if branch_state == 'inactive':
                        raise Conflict('按本次条件，这一步不适用。')
                    if step["status"] != "pending":
                        raise Conflict("这一步已经处理，请刷新查看结果。")
                    blockers = self.blockers(data, definition)
                    # Skipping optional work still requires predecessors, not its inputs.
                    if action == "skip_step":
                        if not definition["optional"]:
                            raise Conflict("这一步为必办事项，不能跳过。")
                        blockers = [m for m in blockers if m.startswith(("请先完成", "请先选择"))]
                    if blockers:
                        raise Conflict("；".join(blockers[:3]))
                    if action == "complete_step" and not body.evidence:
                        raise Conflict("请填写本次办理的结果依据，再确认完成。")
                    if action == 'complete_step':
                        self._verify_files(object_id, data, definition['materials'], db)
                    step["status"] = "done" if action == "complete_step" else "skipped"
                    step["evidence"] = [e.model_dump() for e in body.evidence]
                    step["result"] = {"actor": actor, "at": timestamp(), "note": body.note, "method": "human-confirmed"}
                    if policy_check:
                        step['result']['policy_fingerprint'] = policy_check['fingerprint']
                    if action == 'complete_step' and definition.get('action', 'record') != 'record':
                        if not self.business or not data.get('binding'):
                            raise Conflict('办理对象未关联，请核对后重试。')
                        receipt = self.business.execute(db, self.domain, data['binding'], definition,
                            data['materials'], object_id, body.step, actor, body.note)
                        data['binding']['version'] = receipt['version']
                        step['result']['business'] = receipt
            elif action == "pause" and state == "active":
                data["status"] = "paused"
            elif action == "resume" and state == "paused":
                data["status"] = "active"
            elif action == "cancel" and state in {"active", "paused"}:
                data["status"] = "cancelled"
            elif action == "reopen" and state in {"completed", "cancelled"}:
                data.update(status="active", closed_at=None, closed_by=None)
            elif action == "close" and state == "active":
                if self.unresolved_incidents(object_id, db):
                    raise Conflict('还有异常未解决，请先核对当前办理记录、填写处理依据并确认解决后再结案。')
                if any(self.applicability(data, definition) == 'undecided' for definition in data['definition']['steps']):
                    raise Conflict('请先选择办理情况，再核对适用步骤。')
                if any(data['steps'][definition['key']]['status'] == 'pending' and
                       self.applicability(data, definition) == 'active' for definition in data['definition']['steps']):
                    raise Conflict("还有步骤未处理，请全部办理或明确跳过选办项后再结案。")
                missing = [field["label"] for field in data["definition"]["materials"] if field["required"] and not data["materials"].get(field["key"])]
                if missing:
                    raise Conflict("结案前请补齐：" + "、".join(missing[:4]))
                self._verify_files(object_id, data, set(data['materials']), db)
                for attachment in self._attachments(db, object_id):
                    unpack_attachment(attachment, object_id)
                if data.get('binding'):
                    if not self.business:
                        raise Conflict('当前工作区未连接业务台账，请在完整工作台核对后结案。')
                    self.business.verify(db, self.domain, data['binding'])
                data.update(status="completed", closed_at=timestamp(), closed_by=actor)
            else:
                raise Conflict("当前状态不能进行这项操作，请刷新后查看。")
            if source and action in {'complete_step','close'}:
                final_source = self._business_check(data, db)
                if final_source.get('problems'):
                    raise Conflict('关联业务资料在核对时发生变化，请刷新后重新核对；本次结果未保存。')
                if final_source['fingerprint'] != source['fingerprint']:
                    validate = getattr(self.business, 'validate_transaction_result', None)
                    if action != 'complete_step' or receipt is None or not callable(validate):
                        raise Conflict('关联业务资料在核对时发生变化，请刷新后重新核对；本次结果未保存。')
                    # Only an adapter's exact before/after native-write proof
                    # may acknowledge its own change. Observational adapters
                    # retain their original unchanged-source requirement.
                    validate(db, source, final_source, data, definition, receipt)
            if policy_check and action in {'complete_step', 'skip_step', 'close'}:
                final_policy = self.policy_context.inspect(self, object_id, data, db)
                if final_policy['fingerprint'] != policy_check['fingerprint']:
                    raise Conflict('制度依据在核对时发生变化，请刷新后重新核对；本次结果未保存。')
            data["history"].append({"action": action, "step": body.step, "actor": actor, "at": timestamp(), "note": body.note})
            if record_check is not None:record_check(data)
            return data
        with self._lock():
            payload=body.model_dump()
            if body.source_fingerprint is None:payload.pop('source_fingerprint',None)
            if body.policy_fingerprint is None:payload.pop('policy_fingerprint',None)
            return self.store.change(object_id, body.version, "case." + body.action, body.key, [payload, actor], change, guard=guard)

    def incidents(self, case_id=None):
        """List bounded exception records, newest first.

        Incidents are deliberately separate records so a recovery attempt never
        mutates a completed step or silently executes a connected business
        action.  They can be exported with their parent workflow for review.
        """
        if case_id is not None:
            self._typed(case_id, 'workflow_case')
        rows = self.store.list('workflow_incident')
        return [row for row in rows if case_id is None or row['data'].get('case_id') == case_id]

    def incident(self, object_id):
        return self._typed(object_id, 'workflow_incident')

    def unresolved_incidents(self, case_id, db=None):
        """Read this case's unresolved exceptions; a label alone is not proof.

        The caller of a close action supplies its existing transaction so an
        exception report and a close cannot both succeed against the same
        case. Historical exceptions are included, not hidden by case version.
        """
        if db is None:
            with self._lock(), self.store.connect() as connection:
                return self.unresolved_incidents(case_id, connection)
        self._typed(case_id, 'workflow_case', db)
        rows = [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind='workflow_incident' "
            "AND json_extract(data,'$.case_id')=? ORDER BY rowid DESC", (case_id,))]
        unresolved = []
        for row in rows:
            data = row['data']
            if data.get('case_id') != case_id:
                continue
            resolution = data.get('resolution')
            evidence = resolution.get('evidence') if isinstance(resolution, dict) else None
            verified = (data.get('status') == 'resolved' and data.get('resolution_confirmed') is True
                        and isinstance(evidence, list) and bool(evidence)
                        and all(isinstance(item, dict) and isinstance(item.get('description'), str)
                                and bool(item['description'].strip()) for item in evidence))
            if not verified:
                unresolved.append(row)
        return unresolved

    def incident_check(self, case, db):
        """Bound exception observations, using the same proof gate as closeout.

        Notes, actors, attachments and resolution contents never leave this
        projection. The digest still binds every matching record, including
        omitted and resolved history, so a recovery change invalidates advice
        even when the parent's case version has not changed.
        """
        rows = [self.store.row(row) for row in db.execute(
            "SELECT * FROM records WHERE kind='workflow_incident' "
            "AND json_extract(data,'$.case_id')=? ORDER BY rowid DESC", (case['id'],))]
        if not rows:
            return None
        unresolved = {row['id'] for row in self.unresolved_incidents(case['id'], db)}
        items = []
        for row in rows[:20]:
            data = row['data']
            status = data.get('status')
            if status not in {'open', 'retry_pending', 'human_takeover', 'resolved'} or (
                    status == 'resolved' and row['id'] in unresolved):
                status = 'needs_review'
            step = data.get('step')
            items.append({'id': row['id'], 'version': row['version'], 'status': status,
                          'step': step if step in case['data']['steps'] else None,
                          'needs_resolution_review': row['id'] in unresolved})
        return {'total_count': len(rows), 'unresolved_count': len(unresolved),
                'items': items, 'omitted_count': max(0, len(rows) - len(items)),
                'source_token': sha256(encoded(rows).encode('utf-8')).hexdigest()}

    def create_incident(self, case_id, body, actor):
        """Report an exception against the exact case version supplied by UI."""
        def operation(db):
            case = self._typed(case_id, 'workflow_case', db)
            data = case['data']
            if case['version'] != body.version:
                raise Conflict('办理记录已更新，请刷新后再登记异常。')
            if data['status'] not in {'active', 'paused'}:
                raise Conflict('已结案或已取消的办理不能新增异常，请重新打开后再登记。')
            if body.step is not None and body.step not in data['steps']:
                raise Missing('步骤不存在，请刷新流程后再登记异常。')
            now = timestamp()
            history = [{
                'action': 'reported', 'actor': actor, 'at': now, 'note': body.note,
                'kind': body.kind, 'step': body.step,
                'evidence': [item.model_dump() for item in body.evidence],
            }]
            return self._insert(db, 'workflow_incident', {
                'case_id': case['id'], 'case_version': case['version'],
                'case_status': data['status'], 'case_title': data['title'],
                'template_id': data['template_id'], 'template_revision': data['template_revision'],
                'template_code': data['definition']['code'],
                'kind': body.kind, 'step': body.step, 'note': body.note,
                'status': 'open', 'attempt_limit': 3, 'attempts': [],
                'assignee': None, 'resolution': None,
                'requires_human_confirmation': True,
                'external_action_performed': False,
                'created_by': actor, 'created_at': now,
                'last_action': 'reported', 'history': history,
            })
        with self._lock():
            return self.store.command(body.key, ['workflow-incident', case_id, body.model_dump(mode='json'), actor], operation)

    def act_incident(self, object_id, body, actor):
        """Apply a human-confirmed retry/takeover/resolve/reopen transition.

        Retry is a recorded request, not an automatic invocation.  The case
        version is checked again before every transition so a stale incident
        cannot be used to overwrite newer business evidence.
        """
        def change(row, db):
            if row['kind'] != 'workflow_incident':
                raise Missing('异常记录不存在，请刷新后重试。')
            data = deepcopy(row['data'])
            case = self._typed(data['case_id'], 'workflow_case', db)
            if body.case_version is not None and body.case_version != case['version']:
                raise Conflict('办理记录已更新，请重新打开原记录，核对当前材料后再处理这条异常。')
            if body.case_version is None and case['version'] != data['case_version']:
                raise Conflict('关联办理已更新，请重新登记异常后再恢复。')
            if case['data']['status'] in {'completed', 'cancelled'}:
                raise Conflict('关联办理已结案或取消，不能继续恢复这条异常。')
            action = body.action
            status = data['status']
            allowed = {
                'retry': {'open', 'retry_pending', 'human_takeover'},
                'takeover': {'open', 'retry_pending'},
                'resolve': {'open', 'retry_pending', 'human_takeover'},
                'reopen': {'resolved'},
            }
            if status not in allowed[action]:
                raise Conflict('当前异常状态不能进行这项恢复操作，请刷新后查看。')
            evidence = [item.model_dump() for item in body.evidence]
            now = timestamp()
            if action == 'retry':
                attempts = data['attempts']
                if len(attempts) >= data['attempt_limit']:
                    raise Conflict('本条异常已达到最多 3 次重试，请人工接管或重新登记。')
                attempts.append({
                    'number': len(attempts) + 1, 'actor': actor, 'at': now,
                    'note': body.note, 'status': 'requested',
                    'case_version': case['version'],
                    'external_action_performed': False,
                })
                target = 'retry_pending'
            elif action == 'takeover':
                data['assignee'] = actor
                target = 'human_takeover'
            elif action == 'resolve':
                if not evidence:
                    raise Conflict('解决异常前请填写至少一条结果依据。')
                data['resolution'] = {'actor': actor, 'at': now, 'note': body.note, 'evidence': evidence,
                                      'case_version': case['version'],
                                      'external_action_performed': False}
                data['resolution_confirmed'] = True
                target = 'resolved'
            else:  # reopen
                data['resolution_reopened_at'] = now
                data['resolution_reopened_by'] = actor
                target = 'open'
            data['history'].append({
                'action': action, 'actor': actor, 'at': now, 'note': body.note,
                'previous_status': status, 'status': target, 'evidence': evidence,
                'case_version': case['version'],
            })
            data['status'] = target
            data['last_action'] = action
            data['last_action_at'] = now
            data['requires_human_confirmation'] = target != 'resolved'
            # This flag is intentionally never set true by this API: a retry or
            # recovery record cannot claim that a payment, signature, account
            # operation, or other external action was executed.
            data['external_action_performed'] = False
            return data
        with self._lock():
            payload = body.model_dump(mode='json')
            if body.case_version is None:
                payload.pop('case_version', None)
            return self.store.change(object_id, body.version, 'incident.' + body.action, body.key,
                                     [payload, actor], change)

    def deadline(self, object_id, body, actor):
        def change(row, db):
            if row['kind'] != 'workflow_case' or row['data']['status'] != 'active':
                raise Conflict('请先恢复办理，再调整期限。')
            data = deepcopy(row['data'])
            if body.step not in data['steps']:
                raise Missing('步骤不存在，请刷新后重试。')
            step = data['steps'][body.step]
            if step['status'] != 'pending':
                raise Conflict('这一步已经处理，不需要调整期限。')
            data['history'].append({'action': 'deadline.changed', 'actor': actor, 'at': timestamp(),
                'step': body.step, 'previous': step['due'], 'due': body.due.isoformat(), 'note': body.reason})
            step['due'] = body.due.isoformat()
            return data
        return self.store.change(object_id, body.version, 'case.deadline', body.key,
                                 [body.model_dump(mode='json'), actor], change)

    def create_feedback(self, body, actor):
        if body.synthetic != (self.mode == 'synthetic-only'):
            raise ValueError('资料类型与当前工作区不一致，请切换到正确的工作区。')

        def operation(db):
            case = self._typed(str(body.case_id), 'workflow_case', db)
            data = case['data']
            return self._insert(db, 'workflow_feedback', {
                'case_id': case['id'], 'case_version': case['version'],
                'template_id': data['template_id'], 'template_revision': data['template_revision'],
                'template_code': data['definition']['code'], 'template_name': data['definition']['name'],
                'category': body.category, 'note': body.note, 'status': 'open',
                'created_by': actor, 'created_at': timestamp(),
                'resolution_template_id': None, 'history': [],
            })
        return self.store.command(body.key, ['workflow-feedback', body.model_dump(mode='json'), actor], operation)

    def feedback(self, object_id):
        return self._typed(object_id, 'workflow_feedback')

    def feedbacks(self, case_id=None):
        if case_id is not None:
            self._typed(case_id, 'workflow_case')
        rows = self.store.list('workflow_feedback')
        return [row for row in rows if case_id is None or row['data']['case_id'] == case_id]

    def act_feedback(self, object_id, body, actor):
        def change(row, db):
            if row['kind'] != 'workflow_feedback':
                raise Missing('没有找到这条流程反馈，请刷新后重试。')
            data = deepcopy(row['data'])
            if body.action == 'reopen':
                if data['status'] == 'open' or body.resolution_template_id is not None:
                    raise Conflict('这条反馈已在待处理列表，请核对后重试。')
                target, resolution = 'open', None
            elif body.action == 'dismiss':
                if data['status'] != 'open' or body.resolution_template_id is not None:
                    raise Conflict('请先打开待处理反馈，再决定是否采纳。')
                target, resolution = 'dismissed', None
            else:
                if data['status'] != 'open' or body.resolution_template_id is None:
                    raise Conflict('请选择已启用的新版流程，再标记改版完成。')
                template = self._typed(str(body.resolution_template_id), 'workflow_template', db)
                revised = template['data']
                if (revised['definition']['code'] != data['template_code']
                        or revised['revision'] <= data['template_revision']
                        or revised['status'] not in {'active', 'retired'}):
                    raise Conflict('所选流程不是这条反馈对应的已启用新版，请重新核对。')
                target, resolution = 'resolved', template['id']
            data['history'].append({'action': body.action, 'actor': actor, 'at': timestamp(),
                                    'note': body.note, 'previous_status': data['status'],
                                    'resolution_template_id': resolution})
            data['status'] = target
            data['resolution_template_id'] = resolution
            return data
        return self.store.change(object_id, body.version, 'feedback.' + body.action, body.key,
                                 [body.model_dump(mode='json'), actor], change)

    def export_case(self, object_id):
        # One transaction snapshot: the exported row and events cannot race an edit.
        with self._lock(),self.store.connect() as db:
            row = self.project(self._typed(object_id, 'workflow_case', db), db)
            attachments = self._attachments(db, object_id)
            for attachment in attachments:
                unpack_attachment(attachment, object_id)
            attachment_events = [dict(e) for a in attachments for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (a['id'],))]
            events = [dict(e) for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (object_id,))]
            reminders = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_reminder' AND json_extract(data,'$.case_id')=? ORDER BY rowid", (object_id,))]
            reminder_events = [dict(e) for r in reminders for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (r['id'],))]
            feedback = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_feedback' AND json_extract(data,'$.case_id')=? ORDER BY rowid", (object_id,))]
            feedback_events = [dict(e) for r in feedback for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (r['id'],))]
            incidents = [self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_incident' AND json_extract(data,'$.case_id')=? ORDER BY rowid", (object_id,))]
            incident_events = [dict(e) for r in incidents for e in db.execute('SELECT * FROM events WHERE object_id=? ORDER BY seq', (r['id'],))]
            # Per-object histories can interleave after several records change.
            # Export every original event in global ledger order, not grouped
            # by object; strict archive checks must keep their chronology gate.
            for history in (attachment_events, reminder_events, feedback_events, incident_events):
                history.sort(key=lambda event: event['seq'])
            business_snapshot=self.business.export_snapshot(row['data']['binding']) if row['data'].get('binding') and self.business and hasattr(self.business,'export_snapshot') else None
            policy_snapshot = self.policy_context.export(row['data'], db) if self.policy_context and self.policy_context.references(row['data']) else None
        payload = {'format': 'function-workflow-case/1', 'domain': self.domain, 'mode': self.mode,
                   'case': row, 'events': events, 'attachments': attachments, 'attachment_events': attachment_events,
                   'reminders': reminders, 'reminder_events': reminder_events,
                   'feedback': feedback, 'feedback_events': feedback_events,
                   'incidents': incidents, 'incident_events': incident_events}
        if business_snapshot is not None:payload['business_snapshot']=business_snapshot
        if policy_snapshot is not None:payload['policy_snapshot']=policy_snapshot
        return {'payload': payload, 'sha256': sha256(encoded(payload).encode()).hexdigest()}

    def metrics(self):
        with self._lock(), self.store.connect() as db:
            rows = [self.project(self.store.row(r), db) for r in db.execute(
                "SELECT * FROM records WHERE kind='workflow_case' ORDER BY rowid DESC")]
            feedback = [self.store.row(r) for r in db.execute(
                "SELECT * FROM records WHERE kind='workflow_feedback' ORDER BY rowid DESC")]
            incidents = [self.store.row(r) for r in db.execute(
                "SELECT * FROM records WHERE kind='workflow_incident' ORDER BY rowid DESC")]
            return execution_metrics(self.domain, rows, self._tasks(rows), feedback, incidents)

    def case(self, object_id):
        return self.project(self._typed(object_id, "workflow_case"))

    def closeout_summary(self, object_id):
        """Return a bounded, read-only closeout and archive preflight.

        The existing case projection already contains the facts needed to
        perform a close action.  This projection makes those gates explicit
        before the user submits a close or downloads a domain archive.  It
        never changes a case, refreshes reminders, or performs a business
        action; the final close/archive endpoint remains the authoritative
        re-check.
        """
        row = self.project(self._typed(object_id, "workflow_case"))
        data = row["data"]
        definitions = {step["key"]: step for step in data["definition"]["steps"]}
        pending = []
        evidence_missing = []
        for key, state in data["steps"].items():
            definition = definitions.get(key)
            if definition is None:
                continue
            applicable = row.get("applicability", {}).get(key, "active")
            if applicable == "inactive":
                continue
            if state.get("status") == "pending":
                pending.append({
                    "key": key,
                    "title": definition["title"],
                    "due": state.get("due"),
                    "optional": bool(definition.get("optional")),
                    "blockers": list(row.get("step_checks", {}).get(key, []))[:3],
                })
            elif state.get("status") == "done" and not state.get("evidence"):
                evidence_missing.append(definition["title"])

        missing_materials = [field["label"] for field in row.get("missing_materials", [])]
        stale_business = list(row.get("business_check", {}).get("stale_steps", []))
        stale_policy = list(row.get("policy_check", {}).get("stale_steps", []))
        binding_check = row.get("business_check") or row.get("binding_check")
        current_binding = True
        if data.get("binding"):
            current_binding = bool(binding_check and (
                binding_check.get("closed_current") is True or
                binding_check.get("current") is True
            ))
        # Every supported function can now produce a bounded workflow-only
        # archive.  Linked finance/legal/people/admin cases may additionally
        # use their stronger domain archive, but the endpoint remains useful
        # for generic or unbound templates without pretending to include
        # professional business evidence.
        archive_supported = self.domain in {"finance", "legal", "people", "admin"}
        unresolved_incident_count = len(self.unresolved_incidents(object_id))
        blockers = []
        if data["status"] != "completed":
            blockers.append("流程尚未结案")
        if pending:
            blockers.append("仍有步骤待办理")
        if missing_materials:
            blockers.append("仍有必填材料缺失")
        if evidence_missing:
            blockers.append("已有步骤缺少结果依据")
        if unresolved_incident_count:
            blockers.append("仍有异常未解决，请核对当前记录并保留处理依据")
        if stale_business:
            blockers.append("关联业务结果已变化，需重新核对")
        if stale_policy:
            blockers.append("制度依据已变化，需重新核对")
        if data.get("binding") and not current_binding:
            blockers.append("关联业务台账当前不可核对")
        archive_ready = not blockers and archive_supported
        return {
            "available": True,
            "mode": "deterministic-read-only",
            "mutated": False,
            "requires_human_confirmation": True,
            "case_status": data["status"],
            "case_version": row["version"],
            "template_revision": data["template_revision"],
            "progress": row["progress"],
            "pending_steps": pending[:40],
            "missing_materials": missing_materials[:40],
            "evidence_missing": evidence_missing[:40],
            "stale_business_steps": stale_business[:40],
            "stale_policy_steps": stale_policy[:40],
            "unresolved_incident_count": unresolved_incident_count,
            "open_feedback_count": sum(
                item["data"].get("status") == "open"
                for item in self.feedbacks(object_id)
            ),
            "archive_supported": archive_supported,
            "archive_ready": archive_ready,
            "blockers": blockers[:12],
            "data_boundary": "仅汇总本流程当前投影、材料、步骤和受限关联核对结果；不代替本人结案、专业审核或线下业务结果。",
        }

    def cases(self):
        return [self.project(row) for row in self.store.list("workflow_case")]

    def project(self, row, db=None):
        if db is None:
            with self._lock(),self.store.connect() as connection:
                return self.project(row, connection)
        row = deepcopy(row)
        data = row["data"]
        incident_check = self.incident_check(row, db)
        if incident_check:
            row['incident_check'] = incident_check
        policy_check = self.policy_context.inspect(self, row['id'], data, db) if self.policy_context else None
        if policy_check:row['policy_check'] = policy_check
        business_check = self._business_check(data, db)
        if business_check:row['business_check']=business_check
        # Older generic bound cases have no stage-specific inspector. Observe
        # their existing version guard as well; a linked asset can change while
        # the workflow's own version stays unchanged. Never advance the binding
        # or replace saved business facts during this read-only projection.
        binding_check = None
        if business_check is None and data.get('binding') and self.business:
            try:
                subject = self.business.verify(db, self.domain, data['binding'])
                binding_check = {'current': True, 'id': subject['id'], 'kind': subject['kind'],
                    'version': subject['version'], 'status': subject['data']['status'], 'problems': []}
            except (Conflict, Missing) as error:
                binding_check = {'current': False, 'id': data['binding']['id'], 'problems': [str(error)]}
            row['binding_check'] = binding_check
        row['attachments'] = {}
        for field in data['definition']['materials']:
            reference = data['materials'].get(field['key'])
            if field['kind'] == 'file' and reference:
                try:
                    meta, _ = self.attachment(row['id'], reference, db)
                    if meta['material_key'] != field['key']:
                        raise Conflict('原件与材料项目不一致，请重新上传。')
                    row['attachments'][field['key']] = meta
                except (Conflict, Missing) as error:
                    row['attachments'][field['key']] = {'id': reference, 'error': str(error)}
        row['applicability'] = {step['key']: self.applicability(data, step) for step in data['definition']['steps']}
        row["progress"] = {"total": sum(state != 'inactive' for state in row['applicability'].values()),
                           "handled": sum(data['steps'][key]['status'] != 'pending' for key, state in row['applicability'].items()
                                          if state != 'inactive')}
        row["ready_steps"] = []
        row["missing_materials"] = [field for field in data["definition"]["materials"] if field["required"] and not data["materials"].get(field["key"])]
        row["step_checks"] = {}
        for step in data["definition"]["steps"]:
            blocked = self.blockers(data, step)
            if binding_check:
                blocked.extend(binding_check['problems'])
            if policy_check:
                blocked.extend(self.policy_context.blockers(policy_check, step['key']))
            if business_check:
                blocked.extend(business_check['stages'].get(step['key'],{}).get('problems',[]))
                if business_check['stale_steps']:blocked.append('此前业务结果已变化，请退回相关步骤重新核对。')
            blocked.extend(row['attachments'][key]['error'] for key in step['materials']
                           if key in row['attachments'] and 'error' in row['attachments'][key])
            row["step_checks"][step["key"]] = blocked
            if (data["status"] == "active" and row['applicability'][step['key']] == 'active'
                    and data["steps"][step["key"]]["status"] == "pending" and not blocked):
                row["ready_steps"].append(step["key"])
        return row

    def reminder_sources(self,db):
        rows=[self.store.row(r) for r in db.execute("SELECT * FROM records WHERE kind='workflow_case'")]
        if self.policy_context:
            for row in rows:
                data = row['data']
                check = self.policy_context.inspect(self, row['id'], data, db)
                if not check or data['status'] == 'cancelled':continue
                if check['stale_steps'] and data['status'] == 'completed':data['status'] = 'active'
                for key in check['stale_steps']:
                    data['steps'][key].update(status='pending', notify_on=self.today().isoformat(), cycle=check['fingerprint'])
        if self.business and hasattr(self.business,'inspect_case'):
            for row in rows:
                data=row['data'];check=self.business.inspect_case(data)
                if not check or data['status']=='cancelled':continue
                if check['stale_steps'] and data['status']=='completed':data['status']='active'
                for key in check['stale_steps']:
                    step=data['steps'][key]
                    step.update(status='pending',notify_on=self.today().isoformat(),cycle=check['fingerprint'])
                if check.get('problems'):
                    for step in data['steps'].values():
                        if step['status']=='pending':step.update(notify_on=self.today().isoformat(),cycle=check['fingerprint'])
        for row in rows:
            data = row['data']
            for definition in data['definition']['steps']:
                condition = definition.get('when')
                if not condition:
                    continue
                step = data['steps'][definition['key']]
                selected = [data['materials'].get(term['material']) or ''
                            for term in self.condition_terms(condition)]
                # Existing single-choice reminders used a scalar in the epoch. Keep
                # that shape so an upgrade does not re-notify an unchanged source.
                step['cycle'] = [step.get('cycle'), selected[0] if len(selected) == 1 else selected]
                if self.applicability(data, definition) != 'active':
                    step['status'] = 'skipped'
        return rows

    def tasks(self):
        return self._tasks(self.cases())

    def _tasks(self, rows):
        tasks = []
        for row in rows:
            stale=set(row.get('business_check',{}).get('stale_steps',[])) | set(row.get('policy_check',{}).get('stale_steps',[]))
            if row["data"]["status"] != "active" and not (row['data']['status']=='completed' and stale):
                continue
            for definition in row["data"]["definition"]["steps"]:
                step = row["data"]["steps"][definition["key"]]
                if row.get('applicability', {}).get(definition['key']) != 'active':
                    continue
                needs_review=definition['key'] in stale
                if step["status"] != "pending" and not needs_review:
                    continue
                tasks.append({"id": row["id"] + ":" + definition["key"], "case_id": row["id"], "domain": self.domain,
                    "case_title": row["data"]["title"], "step": definition["key"], "title": definition["title"],
                    "due": step["due"], "overdue": date.fromisoformat(step["due"]) < self.today(),
                    "ready": definition["key"] in row["ready_steps"], "blockers": row["step_checks"][definition["key"]],
                    "needs_review":needs_review})
        return sorted(tasks, key=lambda t: (not t["ready"], t["due"], t["id"]))
