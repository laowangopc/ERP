"""Owner-recorded delivery, receipt, questions, supplements and final acceptance.

No external sending or third-party authentication. SQLite serializes every command
with its audit/event/files. Every submission retains the exact downloaded ZIP.
"""
from dataclasses import asdict
from datetime import date, datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from uuid import UUID, uuid4
import zipfile

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from finance_receipts.archive.ledger import validate_actor, validate_period
from finance_receipts.audit.service import AuditStore
from finance_receipts.persistence.handover_models import MonthlyHandover, HandoverEvent, HandoverFile
from finance_receipts.persistence.models import ExportPackage
from finance_receipts.persistence.uow import begin_immediate
from finance_receipts.workbench.downloads import delivery_zip

MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
STATES = {"draft": "待交付", "delivered": "待签收", "received": "已签收，待核对", "returned": "待补件", "accepted": "已最终接收"}
ACTIONS = {"create": "建立交接", "submit": "登记交付", "receive": "登记签收", "return": "登记退回问题",
           "answer": "补充答复", "accept": "登记最终接收", "reopen": "重新办理", "upload": "保存交接材料",
           "recipient": "更正接收方"}


class HandoverConflict(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def uid(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise HandoverConflict("记录无效，请返回月度交付重新打开。")


def required(value, label, limit=2000):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit or "\x00" in value:
        raise HandoverConflict(f"请填写{label}，且不超过 {limit} 字。")
    return value.strip()


class HandoverService:
    def __init__(self, packages):
        self.packages, self.engine = packages, packages.engine

    def _row(self, session, handover_id):
        row = session.get(MonthlyHandover, uid(handover_id))
        if row is None:
            raise LookupError("没有找到交接记录，请返回月度交付。")
        return row

    @staticmethod
    def _snapshot(row):
        return dict(id=row.id, period=row.period, version=row.version, **json.loads(row.data_json))

    def for_period(self, period):
        with Session(self.engine) as session:
            row = session.scalar(select(MonthlyHandover).where(MonthlyHandover.period == validate_period(period)))
            return self.detail(row.id) if row else None

    def detail(self, handover_id):
        with Session(self.engine) as session:
            result = self._snapshot(self._row(session, handover_id))
        result["current"] = self._current(result) if result["rounds"] else False
        result["state_label"] = STATES[result["state"]]
        return result

    def listing(self):
        with Session(self.engine) as session:
            rows = session.scalars(select(MonthlyHandover).order_by(MonthlyHandover.period.desc())).all()
            return [dict(id=row.id, period=row.period, state_label=STATES[json.loads(row.data_json)["state"]],
                         recipient=json.loads(row.data_json)["recipient"]) for row in rows]

    def _verified_package(self, package_id, digest, period):
        uid(package_id)
        with Session(self.engine) as session:
            row = session.get(ExportPackage, package_id)
            if row is None or row.period != period or row.manifest_sha256 != digest:
                raise HandoverConflict("所选交付包已变化，请重新选择本月交付包。")
        try:
            raw, filename = delivery_zip(self.packages, package_id)
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            preview = self.packages.preview(period)
            if preview.blockers or [asdict(item) for item in preview.items] != manifest["items"]:
                raise HandoverConflict("本月票据已变化或尚未核对，请重新生成交付包。")
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, HandoverConflict):
                raise
            raise HandoverConflict("交付包或票据需要核对，请回月度交付处理后重试。") from exc
        return raw, filename

    def _current(self, record):
        try:
            with Session(self.engine) as session:
                self._issued_current(session, record["id"], record["period"], record["rounds"][-1])
            return True
        except (ValueError, LookupError):
            return False

    def _issued_current(self, session, owner, period, last):
        """Validate the frozen issued bytes against DB publication and live month.

        Export directories are regenerable and not in the legacy native snapshot.
        Handover-owned issued ZIPs are in SQLite, so restored signoffs still inspect
        the actual delivered bytes rather than depending on a transient directory.
        """
        expected = last["package_file"]
        saved = self._read_file(session, owner, expected["id"])
        if (saved.sha256, saved.byte_size) != (expected["sha256"], expected["byte_size"]):
            raise HandoverConflict("当时交付的月包与记录不一致，请联系维护人员。")
        package = session.get(ExportPackage, last["package_id"])
        if (package is None or package.period != period or package.status != "COMPLETED"
                or package.manifest_sha256 != last["manifest_sha256"]):
            raise HandoverConflict("交付包记录已变化，请回月度交付核对。")
        try:
            with zipfile.ZipFile(BytesIO(saved.body)) as archive:
                manifest_bytes = archive.read("manifest.json")
            manifest = json.loads(manifest_bytes)
            preview = self.packages.preview(period)
            if (sha256(manifest_bytes).hexdigest() != package.manifest_sha256
                    or manifest["package_id"] != package.id or manifest["period"] != period
                    or preview.blockers or [asdict(x) for x in preview.items] != manifest["items"]):
                raise HandoverConflict("本月票据已变化或尚未核对，请重新生成交付包。")
        except (zipfile.BadZipFile, KeyError, TypeError, OSError, json.JSONDecodeError):
            raise HandoverConflict("当时交付的资料无法核对，请联系维护人员。") from None
        references = last["sent"]["file_ids"] + [fid for answer in last["answers"].values() for fid in answer["file_ids"]]
        for fid in references:
            self._read_file(session, owner, fid, support_only=True)

    def _save_event(self, session, row, body, actor, digest, before, event, authorize=None):
        data = json.loads(row.data_json)
        data["history"].append(event)
        row.data_json = canonical(data)
        result = self._snapshot(row)
        session.add(HandoverEvent(command_id=body["key"], handover_id=row.id,
            request_sha256=digest, result_json=canonical(result)))
        if authorize is not None:
            authorize()
        AuditStore(self.engine).append(action="handover." + body["action"], actor_type="human", actor_id=actor,
            object_type="monthly_handover", object_id=row.id, before_version=before, after_version=row.version,
            result="success", correlation_id=body["key"], session=session)
        if authorize is not None:
            authorize()
        session.commit()
        return result

    def command(self, handover_id, body, actor, *, raw=None, filename=None, authorize=None):
        actor = validate_actor(actor)
        uid(body.get("key"))
        action = body.get("action")
        if action not in ACTIONS:
            raise HandoverConflict("请选择交接页面提供的操作。")
        request = dict(body=body, actor=actor, handover_id=handover_id, filename=filename,
                       file_sha256=sha256(raw).hexdigest() if raw is not None else None)
        digest = sha256(canonical(request).encode("utf-8")).hexdigest()
        with Session(self.engine) as session:
            if authorize is not None:
                authorize()
            begin_immediate(session)
            if authorize is not None:
                authorize()
            prior = session.get(HandoverEvent, body["key"])
            if prior:
                if prior.request_sha256 != digest:
                    raise HandoverConflict("这次操作已提交过，请刷新后重新填写。")
                return json.loads(prior.result_json)
            now = datetime.now(timezone.utc).isoformat()
            event = dict(action=action, actor=actor, at=now)
            if action == "create":
                if handover_id is not None:
                    raise HandoverConflict("请从月度交付建立交接。")
                period = validate_period(body.get("period"))
                if session.scalar(select(MonthlyHandover.id).where(MonthlyHandover.period == period)):
                    raise HandoverConflict("本月已有交接，请打开已有记录继续办理。")
                data = dict(recipient=required(body.get("recipient"), "接收机构及联系人", 160), state="draft",
                            rounds=[], issues=[], files=[], history=[])
                row = MonthlyHandover(id=str(uuid4()), period=period, version=1, data_json=canonical(data))
                if authorize is not None:
                    authorize()
                session.add(row)
                session.flush()
                return self._save_event(session, row, body, actor, digest, None, event, authorize)
            row = self._row(session, handover_id)
            data = json.loads(row.data_json)
            before = row.version
            if type(body.get("version")) is not int or body["version"] != before:
                raise HandoverConflict("交接记录已更新，请刷新页面后再办理。")
            if type(body.get("round")) is not int or body["round"] != len(data["rounds"]):
                raise HandoverConflict("交接批次已变化，请打开最新一次交付再办理。")
            event["round"] = len(data["rounds"])
            state = data["state"]
            if action == "upload":
                info = self._file(session, row.id, raw, filename, "support")
                info.update(note=required(body.get("note"), "材料说明"), at=now, actor=actor)
                data["files"].append(info)
                event["file_id"] = info["id"]
            else:
                event["note"] = required(body.get("note"), "办理说明")
                file_ids = body.get("file_ids", [])
                if (not isinstance(file_ids, list) or len(file_ids) > 100
                        or any(not isinstance(x, str) for x in file_ids) or len(set(file_ids)) != len(file_ids)):
                    raise HandoverConflict("请重新选择本次使用的交接材料。")
                for file_id in file_ids:
                    self._read_file(session, row.id, file_id, support_only=True)
                event["file_ids"] = file_ids
                if action == "recipient":
                    if state not in {"draft", "returned"}:
                        raise HandoverConflict("已经交付的接收方不能覆盖，请先退回或重新办理。")
                    event["previous"] = data["recipient"]
                    data["recipient"] = required(body.get("recipient"), "接收机构及联系人", 160)
                    event["recipient"] = data["recipient"]
                elif action == "submit":
                    if state not in {"draft", "returned"}:
                        raise HandoverConflict("请先记录退回问题或重新办理，再次交付。")
                    if any(not issue["answers"] for issue in data["issues"] if not issue.get("closed_at")):
                        raise HandoverConflict("还有退回问题未答复，请逐项补齐后再次交付。")
                    event["person"] = required(body.get("person"), "实际交付人", 100)
                    event["channel"] = required(body.get("channel"), "交付方式", 100)
                    event["occurred_on"] = self._date(body.get("occurred_on"))
                    if data["rounds"] and event["occurred_on"] < data["rounds"][-1]["sent"]["occurred_on"]:
                        raise HandoverConflict("本次交付日期不能早于上次交付，请核对实际日期。")
                    package_id, manifest = body.get("package_id"), body.get("manifest_sha256")
                    package_raw, package_name = self._verified_package(package_id, manifest, row.period)
                    info = self._file(session, row.id, package_raw, package_name, "package")
                    event["round"] += 1
                    current = dict(number=event["round"], recipient=data["recipient"], package_id=package_id, manifest_sha256=manifest,
                        package_file=info, sent=event.copy(), answers={issue["id"]:issue["answers"][-1]
                        for issue in data["issues"] if not issue.get("closed_at")})
                    data["rounds"].append(current)
                    data["state"] = "delivered"
                elif action in {"receive", "accept", "return", "reopen"}:
                    allowed = {"receive": {"delivered"}, "accept": {"received"},
                               "return": {"delivered", "received", "returned"},
                               "reopen": {"accepted", "delivered", "received"}}
                    if state not in allowed[action]:
                        raise HandoverConflict("当前不能这样办理，请刷新查看下一步。")
                    event["person"] = required(body.get("person"), "确认人姓名", 100)
                    event["occurred_on"] = self._date(body.get("occurred_on"))
                    last = data["rounds"][-1]
                    earliest = (last.get("receive", last["sent"]) if action == "accept" else last["sent"])["occurred_on"]
                    if event["occurred_on"] < earliest:
                        raise HandoverConflict("确认日期早于对应交付或签收日期，请核对后重试。")
                    if not file_ids:
                        raise HandoverConflict("请先上传并选择回执或沟通依据，再登记结果。")
                    if action in {"receive", "accept"}:
                        self._issued_current(session, row.id, row.period, last)
                        data["rounds"][-1][action] = event.copy()
                        data["state"] = "received" if action == "receive" else "accepted"
                        if action == "accept":
                            for issue in data["issues"]:
                                if not issue.get("closed_at"):
                                    if issue["id"] not in data["rounds"][-1]["answers"]:
                                        raise HandoverConflict("退回问题尚未随本次交付答复，请补齐后再次交付。")
                                    issue["closed_at"] = now
                    else:
                        data["issues"].append(dict(id=str(uuid4()), question=event.copy(), answers=[]))
                        data["state"] = "returned"
                elif action == "answer":
                    if state != "returned":
                        raise HandoverConflict("请在退回补件时答复问题。")
                    issue = next((x for x in data["issues"] if x["id"] == body.get("issue_id") and not x.get("closed_at")), None)
                    if issue is None:
                        raise HandoverConflict("没有找到待答复问题，请刷新后重新选择。")
                    event["issue_id"] = issue["id"]
                    if not file_ids:
                        event["no_file_reason"] = required(body.get("no_file_reason"), "无需新增附件的原因")
                    issue["answers"].append(event.copy())
            row.version += 1
            row.data_json = canonical(data)
            if authorize is not None:
                authorize()
            session.flush()
            return self._save_event(session, row, body, actor, digest, before, event, authorize)

    @staticmethod
    def _date(value):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value or parsed > date.today():
                raise ValueError()
            return value
        except (TypeError, ValueError):
            raise HandoverConflict("请填写实际发生日期，不能晚于今天。") from None

    def _file(self, session, owner, raw, filename, purpose):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= (MAX_FILE if purpose == "support" else 128*1024*1024):
            raise HandoverConflict("材料为空或过大；附件请控制在 8 MB 内。")
        filename = required(filename, "文件名", 160)
        if (any(ord(c) < 32 or c in '/\\:<>"|?*' for c in filename) or filename.endswith((".", " "))
                or filename.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1,10)], *[f"LPT{i}" for i in range(1,10)]}):
            raise HandoverConflict("文件名不可用，请重命名后再上传。")
        total = session.scalar(select(func.coalesce(func.sum(HandoverFile.byte_size), 0)).where(HandoverFile.handover_id == owner))
        count = session.scalar(select(func.count()).select_from(HandoverFile).where(HandoverFile.handover_id == owner))
        if total + len(raw) > MAX_TOTAL or count >= 1000:
            raise HandoverConflict("本月交接材料已超过 256 MB，请先联系维护人员处理容量，不要删除历史回执。")
        file_id, digest = str(uuid4()), sha256(raw).hexdigest()
        session.add(HandoverFile(id=file_id, handover_id=owner, filename=filename, purpose=purpose,
                                sha256=digest, byte_size=len(raw), body=raw))
        return dict(id=file_id, filename=filename, sha256=digest, byte_size=len(raw), purpose=purpose)

    def _read_file(self, session, owner, file_id, support_only=False):
        item = session.get(HandoverFile, uid(file_id))
        if item is None or item.handover_id != owner or (support_only and item.purpose != "support"):
            raise HandoverConflict("所选材料不属于本次交接，请重新选择。")
        if len(item.body) != item.byte_size or sha256(item.body).hexdigest() != item.sha256:
            raise HandoverConflict("交接材料校验未通过，请联系维护人员，不要继续确认。")
        return item

    def file(self, handover_id, file_id):
        with Session(self.engine) as session:
            self._row(session, handover_id)
            item = self._read_file(session, handover_id, file_id)
            return item.body, item.filename, item.sha256

    def archive(self, handover_id):
        """Historical archive remains available even when native receipts later change."""
        with Session(self.engine) as session:
            record = self._snapshot(self._row(session, handover_id))
            files = list(record["files"]) + [x["package_file"] for x in record["rounds"]]
            output, index = BytesIO(), []
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                raw = canonical(record).encode("utf-8")
                archive.writestr("handover.json", raw)
                index.append(dict(path="handover.json", sha256=sha256(raw).hexdigest(), byte_size=len(raw)))
                for metadata in files:
                    item = self._read_file(session, handover_id, metadata["id"])
                    if item.sha256 != metadata["sha256"] or item.byte_size != metadata["byte_size"]:
                        raise HandoverConflict("交接材料与记录不一致，请联系维护人员。")
                    suffix = ".zip" if item.purpose == "package" else ".bin"
                    path = f"{item.purpose}/{item.id}{suffix}"
                    archive.writestr(path, item.body)
                    index.append(dict(path=path, filename=item.filename, sha256=item.sha256, byte_size=item.byte_size))
                archive.writestr("manifest.json", canonical(dict(schema="monthly-handover/v1", files=index)))
                archive.writestr("README.txt", "月度交接历史包。签收与最终接收均由本人根据沟通依据登记，不是电子签名或记账报税凭证。\n历史交付包不表示当前票据仍有效；请在工作台核对是否需要重新办理。\n".encode("utf-8"))
            return output.getvalue()
