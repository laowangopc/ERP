"""Transaction-scoped records in the existing ERP Store; no startup data migration."""
from copy import deepcopy
from datetime import date, datetime, timezone
from uuid import UUID, uuid4
import re

from core.store import Conflict, Missing, encoded
from .upstream_rules import decimal, money, quantity, UNIT, ZERO

PREFIX = "erp_business_"
STAFF = {"ADMIN", "OPERATOR", "REVIEWER"}
DIMENSIONS = ("organization", "supplier", "project", "cost_center")
SUPPLIER_PROFILE_FIELDS = ("tax_id", "address", "payment_terms", "payment_term_days", "bank_account", "bank_name")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def text(value, label, *, maximum=200, required=True):
    if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
        raise Conflict("请核对" + label + "，填写完整且不要超出长度。")
    return value.strip()


def day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise Conflict("日期不正确，请按年、月、日重新填写。") from None


def identifier(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError):
        raise Conflict("所选记录不正确，请返回列表重新选择。") from None


def fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise Conflict("填写内容不完整或包含不支持的项目，请刷新表单后重试。")
    return deepcopy(value)


def unique_lines(value, *, minimum=1, maximum=200):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise Conflict("明细数量不正确，请分批办理并保留原记录。")
    ids = [x.get("id") for x in value if isinstance(x, dict)]
    if (len(ids) != len(value) or any(not isinstance(x,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}",x) for x in ids)
            or len(set(ids)) != len(ids)):
        raise Conflict("明细编号缺失或重复，请重新核对。")
    return deepcopy(value)


class Repository:
    def __init__(self, store, db, actor):
        self.store, self.db = store, db
        self.actor = actor
        self.tenant = actor["tenant_id"]
        self.username = actor["username"]
        self.roles = set(actor["roles"])

    def require(self, *roles):
        if not self.roles.intersection(roles):
            raise Conflict("当前账号没有此办理权限，请联系相应经办人。")

    def identity(self):
        return {k: deepcopy(self.actor[k]) for k in ("tenant_id", "username", "display_name", "roles")}

    def get(self, object_id, kind=None):
        row = self.store.get(identifier(object_id), self.db)
        if (not row["kind"].startswith(PREFIX) or row["data"].get("tenant_id") != self.tenant
                or kind is not None and row["kind"] != PREFIX + kind):
            raise Missing("未找到当前工作区的对应记录，请重新选择。")
        return row

    def rows(self, kind, *, status=None):
        sql = "SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?"
        args = [PREFIX + kind, self.tenant]
        if status is not None:
            sql += " AND json_extract(data,'$.status')=?"
            args.append(status)
        result = self.db.execute(sql + " ORDER BY rowid LIMIT 50001", args).fetchall()
        if len(result) > 50000:
            raise Conflict("单类记录范围过大，请联系维护人员分期归档后再查询。")
        return [self.store.row(r) for r in result]

    def can_read(self, row):
        # Original bytes always go through the owner-bound download adapter.
        # A guessed original ID must not bypass payroll's private-file policy
        # (or another owner's original policy) via the generic detail route.
        if row['kind'].removeprefix(PREFIX).endswith('_original'):
            return False
        if self.roles & STAFF:
            return True
        return ("BUSINESS_USER" in self.roles and row["data"].get("business_owner") == self.username
                and row["kind"] in {PREFIX + x for x in ("requisition", "quotation", "order", "order_change", "receipt", "bill", "return","sale_quotation","sale_order","sale_order_change","sale_delivery")})

    def readable(self, row):
        if not self.can_read(row):
            raise Missing("未找到本人可查看的业务记录。")
        return row

    def new(self, kind, values, *, code=None):
        object_id = str(uuid4())
        payload = deepcopy(values)
        payload.update(schema="erp-business/1", tenant_id=self.tenant, data_mode=self.store.mode,
                       created_at=timestamp(), created_by=self.identity(),
                       business_owner=payload.get("business_owner", self.username))
        if code is None:
            count = self.db.execute("SELECT count(*) FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?",
                                    (PREFIX + kind, self.tenant)).fetchone()[0] + 1
            code = {"order":"PO", "receipt":"GR", "bill":"AP", "payment":"PAY", "journal":"JE",
                    # Legacy sales kind marker remains contiguous for source
                    # compatibility: "sale_quotation","sale_order","sale_delivery"
                    # provenance checks while the change document has its own
                    # code prefix.
                    "return":"RT", "void_request":"RV","sale_quotation":"SQ","sale_order":"SO","sale_order_change":"SOC","sale_advance":"SA","sale_advance_apply":"SAA","sale_delivery":"SD",
                    "sale_invoice":"SI","sale_return":"SR","sale_collection":"SC"}.get(kind, kind.upper()) + "-" + str(count).zfill(7)
        payload["code"] = code
        dedupe = "erp-business:" + encoded([self.tenant, kind, code])
        if self.db.execute("SELECT 1 FROM records WHERE dedupe=?", (dedupe,)).fetchone():
            raise Conflict("编号已存在，请打开原记录或使用其他编号。")
        self.db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                        (object_id, PREFIX + kind, 1, encoded(payload), dedupe))
        self.store.event(self.db, object_id, "created", 1)
        return self.get(object_id, kind)

    def save(self, row, values, action, reason):
        current = self.get(row["id"])
        if current["version"] != row["version"]:
            raise Conflict("记录已被更新，请刷新核对后重试。")
        self.new("revision", {"subject_id":row["id"], "subject_kind":row["kind"],
                 "subject_version":row["version"], "snapshot":deepcopy(row["data"]),
                 "action":action, "reason":reason, "actor":self.identity()})
        data = deepcopy(values)
        if action=='edit':
            data['fact_editors']=sorted(set(row['data'].get('fact_editors',[]))|set(data.get('fact_editors',[]))|{self.username})
        data["updated_at"], data["updated_by"] = timestamp(), self.identity()
        data["last_action"], data["last_reason"] = action, text(reason, "办理说明", maximum=1000)
        result = self.db.execute("UPDATE records SET data=?,version=version+1 WHERE id=? AND version=?",
                                 (encoded(data), row["id"], row["version"]))
        if result.rowcount != 1:
            raise Conflict("记录已被更新，请刷新核对后重试。")
        self.store.event(self.db, row["id"], action, row["version"] + 1)
        return self.get(row["id"])

    def current(self, object_id, kind, version):
        row = self.get(object_id, kind)
        if type(version) is not int or row["version"] != version:
            raise Conflict("记录已改变，请刷新并重新核对。")
        return row

    def editable(self, row):
        if row["data"].get("status") not in {"draft", "returned"}:
            raise Conflict("此记录已进入办理流程，请先退回或办理更正。")
        if row["data"]["created_by"]["username"] != self.username and "ADMIN" not in self.roles:
            raise Conflict("请由原经办人修改此记录。")

    def approve_actor(self, row):
        self.require("REVIEWER")
        people = {row["data"]["created_by"]["username"], row["data"].get("submitted_by", {}).get("username"),row["data"].get("business_owner")}
        people.update(row["data"].get("business_participants",[]))
        people.update(row['data'].get('fact_editors',[]))
        if self.username in people:
            raise Conflict("不能审批本人经办或提交的单据，请由其他审批人办理。")

    def _require_reference_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (data.get('object_type') if isinstance(data,dict) else None)
        required=('code','name','status','object_type','deleted')
        if not isinstance(data,dict) or row.get('kind')!='erp_object' or actual not in DIMENSIONS or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史组织、供应商、项目或成本中心缺少编号、状态或归属快照，请保留原记录并核对。')
        if data.get('status') not in {'active','inactive'} or type(data.get('deleted')) is not bool:
            raise Conflict('历史公共归属资料状态无法确认，请保留原记录并核对。')
        return data

    def references(self, values, *, supplier_required=False):
        refs = fields(values or {}, DIMENSIONS)
        result = {}
        for kind in DIMENSIONS:
            ref = refs.get(kind)
            if not ref:
                result[kind] = None
                continue
            row = self.store.get(identifier(ref), self.db)
            d = self._require_reference_shape(row,kind)
            if (row["kind"] != "erp_object" or d.get("object_type") != kind or d.get("deleted")
                    or d.get("status") != "active"):
                raise Conflict("关联资料已停用或类型不符，请重新选择。")
            result[kind] = {"id":row["id"], "version":row["version"],
                            "code":d["code"], "name":d["name"], "parent_id":d.get("parent_id")}
            if kind == "supplier":
                profile = d.get("supplier_profile") or {}
                result[kind]["profile"] = {key: profile.get(key, "") for key in SUPPLIER_PROFILE_FIELDS}
        if supplier_required and not result["supplier"]:
            raise Conflict("请选择已启用的供应商。")
        project, cost = result["project"], result["cost_center"]
        if project and cost and project.get("parent_id") and project["parent_id"] != cost["id"]:
            raise Conflict("项目与成本中心归属不一致，请重新核对。")
        return result

    def historical_reference(self,kind,object_id):
        """Only for source-bound historical settlement, never new commitments."""
        if kind not in DIMENSIONS:raise Conflict('关联资料类型不正确。')
        row=self.store.get(identifier(object_id),self.db);d=self._require_reference_shape(row,kind)
        if row['kind']!='erp_object' or d.get('object_type')!=kind:
            raise Conflict('原业务关联资料类型不符，请重新核对来源。')
        result = {'id':row['id'],'version':row['version'],'code':d['code'],'name':d['name'],'parent_id':d.get('parent_id')}
        if kind == 'supplier':
            profile = d.get('supplier_profile') or {}
            result['profile'] = {key: profile.get(key, '') for key in SUPPLIER_PROFILE_FIELDS}
        return result

    def settings(self):
        result = self.rows("book")
        if len(result) != 1:
            raise Conflict("请先由管理员配置本公司的业务账套。")
        return result[0]

    def period(self, posting_date):
        posting_date = day(posting_date)
        periods = [r for r in self.rows("period") if r["data"]["month"] == posting_date[:7]]
        if len(periods) != 1 or periods[0]["data"]["status"] != "open":
            raise Conflict("办理日期所在月份尚未开账或已经结账，请核对日期。")
        return periods[0]

    def chronology(self, posting_date, source_date):
        if day(posting_date) < day(source_date):
            raise Conflict("办理日期不能早于来源单据日期。")

    def account(self, code, *, purpose=None, allow_inactive=False):
        candidates = [r for r in self.rows("account") if r["data"]["code"] == code]
        if len(candidates) != 1 or not allow_inactive and candidates[0]["data"]["status"] != "active":
            raise Conflict("所选会计科目不存在或已停用，请联系财务核对。")
        row = candidates[0]
        self._require_catalog_shape(row,'account')
        if purpose and row["data"].get("purpose") != purpose:
            raise Conflict("所选科目不适用于本次业务，请重新选择。")
        if purpose or not allow_inactive:
            from .catalog import DEFAULT_ACCOUNTS,OPTIONAL_ACCOUNTS
            expected=next((x[2] for x in DEFAULT_ACCOUNTS+OPTIONAL_ACCOUNTS if x[3]==row['data'].get('purpose')),None)
            if expected and row['data']['category']!=expected:
                raise Conflict('原科目类别与本次业务用途不符，请由财务核对科目配置，历史记录继续保留。')
        return row

