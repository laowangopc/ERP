"""Formal ERP expense accruals sourced from native asset repairs.

The native asset record remains authoritative for the repair facts and
originals. This module creates one version-bound ERP payable accrual after an
independent review, then keeps the native binding for later settlement and
reversal.
"""
from copy import deepcopy
from hashlib import sha256
from uuid import uuid4

from core.store import Conflict, Store, encoded
from .repository import DIMENSIONS, PREFIX, fields, text, day, timestamp
from .services import same_party
from .upstream_rules import ZERO, decimal, money

ASSET_REPAIR_DOCUMENTS = {"asset_repair_accrual", "asset_repair_payment"}


class AssetRepairExpenses:
    def _require_asset_repair_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'asset_repair_accrual':('code','status','native_asset_id','native_asset_version','native_repair_id','asset_card_id','asset_card_version','repair_id','native_basis','native_originals','native_repair','direction','party_id','party_name','title','description','posting_date','references','lines','total','created_by'),
            'asset_repair_payment':('code','status','asset_repair_accrual_id','asset_repair_accrual_version','asset_repair_code','asset_code','asset_title','repair_id','direction','posting_date','bank_account','amount','references','created_by'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史资产维修财务单缺少原生维修、金额、归属、审批或版本快照，请保留原记录并核对。')
        if data.get('status') not in {'draft','returned','pending','approved','posted','cancelled'} or not isinstance(data.get('references'),dict):
            raise Conflict('历史资产维修财务单状态或归属结构无法确认，请保留原记录并核对。')
        if actual=='asset_repair_payment' and data.get('direction') not in {'payment','refund'}:
            raise Conflict('历史资产维修资金方向无法确认，请保留原记录并核对。')
        if data.get('status') in {'posted','cancelled'} and (not isinstance(data.get('approval'),dict) or not data.get('journal_id')):
            raise Conflict('已记账资产维修财务单缺少审批或总账凭证，请保留原记录并核对。')
        return data

    def _asset_repair_source(self, asset_id, repair_id, *, asset_version=None, native_version=None):
        card = self.get(asset_id, "fixed_asset")
        if type(asset_version) is int and card["version"] != asset_version:
            raise Conflict("资产财务卡片已有更新，请重新读取维修来源。")
        native, participant, asset = self.native_asset(card, version=native_version)
        repair = asset["data"].get("repair") or {}
        if repair.get("status") != "closed" or repair.get("id") != repair_id:
            raise Conflict("请选择当前已关闭的原生资产维修记录。")
        cost = decimal(repair.get("cost", "0"))
        if cost <= ZERO:
            raise Conflict("原生维修费用为零，不能形成应付费用凭证。")
        refs = deepcopy(card["data"].get("references", {}))
        actors = {h.get("actor") for h in asset["data"].get("asset_history", [])
                  if isinstance(h.get("actor"), str)}
        basis_data = {
            "asset_id": asset["id"], "asset_version": asset["version"],
            "asset_card_id": card["id"], "asset_card_version": card["version"],
            "repair": repair, "references": refs,
        }
        return {
            "asset": asset, "participant": participant, "card": card,
            "repair": repair, "cost": money(cost), "references": refs,
            "basis": sha256(encoded(basis_data).encode()).hexdigest(),
            "actors": sorted(actors),
            "originals": sorted(set(asset["data"].get("originals", [])) |
                                set(repair.get("evidence_ids", []))),
        }

    def asset_repair_source_choices(self, q="", limit=100):
        self.require("ADMIN", "OPERATOR", "REVIEWER")
        native, participant = self.native_assets()
        cards = {x["data"].get("native_asset_id"): x for x in self.rows("fixed_asset")
                 if x["data"].get("native_asset_id")}
        result = []
        query = q.strip().casefold()
        for raw in self.db.execute(
                f"SELECT * FROM {participant.alias}.records WHERE kind='asset' ORDER BY rowid DESC"):
            asset = participant.store.row(raw)
            data = asset["data"]
            repair = data.get("repair") or {}
            card = cards.get(asset["id"])
            if (card is None or data.get("office_tenant_id") != self.tenant
                    or repair.get("status") != "closed"
                    or decimal(repair.get("cost", "0")) <= ZERO):
                continue
            text_value = " ".join(str(x or "") for x in (
                data.get("code"), data.get("title"), repair.get("id"),
                repair.get("vendor")))
            if query and query not in text_value.casefold():
                continue
            binding = self.asset_repair_binding(repair["id"])
            result.append({
                "id": asset["id"], "version": asset["version"],
                "asset_card_id": card["id"], "asset_card_version": card["version"],
                "repair_id": repair["id"], "asset_code": data.get("code", ""),
                "asset_title": data.get("title", ""), "vendor": repair.get("vendor", ""),
                "repair_closed": repair.get("closed_on"), "cost": money(decimal(repair["cost"])),
                "can_select": not binding or not binding["data"].get("active"),
                "accrual_id": binding["data"].get("document_id") if binding else None,
            })
            if len(result) >= limit:
                break
        return {"items": result}

    def asset_repair_source_detail(self, asset_id, repair_id):
        self.require("ADMIN", "OPERATOR", "REVIEWER")
        source = self._asset_repair_source(asset_id, repair_id)
        repair = source["repair"]
        binding = self.asset_repair_binding(repair_id)
        return {
            "id": source["asset"]["id"], "version": source["asset"]["version"],
            "asset_card_id": source["card"]["id"], "asset_card_version": source["card"]["version"],
            "repair_id": repair["id"], "asset_code": source["asset"]["data"].get("code", ""),
            "asset_title": source["asset"]["data"].get("title", ""),
            "vendor": repair.get("vendor", ""), "repair_closed": repair.get("closed_on"),
            "cost": source["cost"], "references": source["references"],
            "originals": source["originals"], "basis": source["basis"],
            "binding": deepcopy(binding["data"]) if binding else None,
        }

    def asset_repair_accrual_values(self, body, *, exclude=None):
        values = fields(body, (
            "asset_id", "asset_version", "repair_id", "supplier_id",
            "posting_date", "references", "party_relation", "description",
            "invoice_number", "invoice_date",
        ), (
            "asset_id", "asset_version", "repair_id", "supplier_id",
            "posting_date", "references", "description",
        ))
        source = self._asset_repair_source(
            values["asset_id"], values["repair_id"],
            asset_version=values["asset_version"])
        repair = source["repair"]
        existing = [x for x in self.rows("asset_repair_accrual")
                    if x["id"] != exclude and x["data"].get("repair_id") == repair["id"]
                    and x["data"]["status"] in {"pending", "posted"}]
        if existing:
            raise Conflict("该原生维修已有待审批或已入账的应付凭证，请打开原记录。")
        binding = self.asset_repair_binding(repair["id"])
        if binding and binding["data"].get("active") and binding["data"].get("document_id") != exclude:
            raise Conflict("该原生维修已有有效的应付凭证，请打开原记录。")
        posting_date = self.validate_posting_day(values["posting_date"])
        self.chronology(posting_date, repair["closed_on"])
        raw_refs = fields(values["references"], DIMENSIONS)
        raw_refs["supplier"] = None
        refs = self.references(raw_refs)
        refs["supplier"] = self.historical_reference("supplier", values["supplier_id"])
        supplier = refs["supplier"]
        relation = text(values.get("party_relation", ""), "维修服务方与供应商关系说明",
                        maximum=1000, required=False)
        vendor = text(repair.get("vendor", ""), "原生维修服务方", maximum=120)
        if not same_party(supplier["name"], vendor) and len(relation) < 2:
            raise Conflict("供应商与原生维修服务方名称不同，请填写关系说明。")
        invoice_number = text(values.get("invoice_number", ""), "维修发票或结算单号",
                              maximum=100, required=False)
        invoice_date = day(values["invoice_date"]) if values.get("invoice_date") else None
        if bool(invoice_number) != bool(invoice_date):
            raise Conflict("维修发票或结算单号与开具日期请同时填写，尚未取得时可均留空。")
        if invoice_date:
            self.chronology(posting_date, invoice_date)
        total = source["cost"]
        line_id = "repair-" + repair["id"]
        participants = set(source["actors"])
        participants.update(x for x in (
            source["card"]["data"].get("business_owner"),
            source["asset"]["data"].get("created_by", {}).get("username")
            if isinstance(source["asset"]["data"].get("created_by"), dict) else None,
        ) if x)
        return {
            "native_asset_id": source["asset"]["id"],
            "native_asset_version": source["asset"]["version"],
            "native_repair_id": repair["id"],
            "asset_card_id": source["card"]["id"],
            "asset_card_version": source["card"]["version"],
            "repair_id": repair["id"], "asset_code": source["asset"]["data"].get("code", ""),
            "asset_title": source["asset"]["data"].get("title", ""),
            "repair_vendor": vendor, "repair_closed": repair["closed_on"],
            "native_basis": source["basis"], "native_originals": source["originals"],
            "native_repair": deepcopy(repair), "direction": "payable",
            "party_id": supplier["id"], "party_name": supplier["name"],
            "party_relation": relation,
            "title": text(values["description"], "维修费用名称", maximum=160),
            "description": text(values["description"], "维修费用说明", maximum=500),
            "posting_date": posting_date, "invoice_number": invoice_number,
            "invoice_date": invoice_date, "references": refs,
            "lines": [{"id": line_id, "description": text(values["description"], "维修费用说明", maximum=500),
                       "net": total, "tax": "0.00", "gross": total,
                       "repair_id": repair["id"]}],
            "total": total, "net": total, "tax": "0.00",
            "business_participants": sorted(participants),
        }

    def create_asset_repair_accrual(self, body, reason):
        self.require("ADMIN", "OPERATOR")
        return self.new("asset_repair_accrual", {
            **self.asset_repair_accrual_values(body), "status": "draft", "reason": reason,
        })

    def edit_asset_repair_accrual(self, row, body, reason):
        self.require("ADMIN", "OPERATOR")
        self._require_asset_repair_shape(row,"asset_repair_accrual")
        self.editable(row)
        values = self.asset_repair_accrual_values(body, exclude=row["id"])
        return self.save(row, {**row["data"], **values, "status": "draft"}, "edit", reason)

    def validate_asset_repair_accrual(self, row):
        self._require_asset_repair_shape(row,"asset_repair_accrual")
        d = row["data"]
        actual = self.asset_repair_accrual_values({
            "asset_id": d["asset_card_id"], "asset_version": d["asset_card_version"],
            "repair_id": d["repair_id"], "supplier_id": d["party_id"],
            "posting_date": d["posting_date"], "references": {
                k: (d["references"].get(k) or {}).get("id") for k in DIMENSIONS
            }, "party_relation": d["party_relation"], "description": d["description"],
            "invoice_number": d["invoice_number"], "invoice_date": d["invoice_date"],
        }, exclude=row["id"])
        if any(actual[k] != d[k] for k in actual):
            raise Conflict("原生维修、资产卡片或费用归属已有变化，请重新保存应付草稿。")

    def approve_asset_repair_accrual(self, row, reason):
        self._require_asset_repair_shape(row,"asset_repair_accrual")
        self.approve_actor(row)
        if row["data"]["status"] != "pending":
            raise Conflict("请先提交资产维修费用应付审批。")
        self.validate_asset_repair_accrual(row)
        d = row["data"]
        source = {**row, "data": {**d, "approval": self.identity(),
                                  "approval_reason": reason}}
        entries = [
            self.entry("expense", d["net"], summary="资产维修费用", dimensions=d["references"]),
            self.entry("payable", d["total"], debit=False, summary="确认资产维修应付",
                       dimensions=d["references"]),
        ]
        journal = self.post_journal(source, d["posting_date"], entries, reason)
        self.bind_asset_repair_accrual(source, journal, reason)
        return self.save(row, {**source["data"], "status": "posted",
                               "journal_id": journal["id"]}, "post", reason)

    def asset_repair_binding(self, repair_id):
        _, participant = self.native_assets()
        raw = self.db.execute(
            f"SELECT * FROM {participant.alias}.records WHERE kind=? AND dedupe=?",
            ("erp_asset_repair_accrual", "erp-asset-repair-accrual:" + repair_id),
        ).fetchone()
        return participant.store.row(raw) if raw else None

    def bind_asset_repair_accrual(self, source, journal, reason):
        d = source["data"]
        card = self.get(d["asset_card_id"], "fixed_asset")
        _, participant, asset = self.native_asset(card, version=d["native_asset_version"])
        prior = self.asset_repair_binding(d["repair_id"])
        values = {
            "schema": "erp-asset-repair/1", "tenant_id": self.tenant,
            "active": True, "document_id": source["id"],
            "document_code": d["code"], "journal_id": journal["id"],
            "posting_date": d["posting_date"], "amount": d["total"],
            "repair_id": d["repair_id"], "native_asset_id": asset["id"],
            "native_asset_version": asset["version"], "native_basis": d["native_basis"],
            "reversal_id": None, "reversed_on": None,
        }
        event = {"action": "erp.asset_repair.accrue", "at": timestamp(),
                 "actor": self.identity(), "reason": reason,
                 "document_id": source["id"], "journal_id": journal["id"]}
        if prior:
            if prior["data"].get("active") or prior["data"].get("tenant_id") != self.tenant:
                raise Conflict("原生维修费用已有有效 ERP 应付凭证，请打开原记录。")
            history = [*prior["data"].get("history", []), event]
            return participant.change(prior, {**prior["data"], **values,
                                              "history": history},
                                      "erp.asset_repair.accrue")
        return participant.insert(str(uuid4()), "erp_asset_repair_accrual",
                                  {**values, "history": [event]},
                                  dedupe="erp-asset-repair-accrual:" + d["repair_id"])

    def unbind_asset_repair_accrual(self, target, request, when, reason):
        d = target["data"]
        binding = self.asset_repair_binding(d["repair_id"])
        if (not binding or not binding["data"].get("active")
                or binding["data"].get("tenant_id") != self.tenant
                or binding["data"].get("document_id") != target["id"]
                or binding["data"].get("journal_id") != d.get("journal_id")):
            raise Conflict("原生维修与应付凭证关联无法确认，请保留记录并核对。")
        data = deepcopy(binding["data"])
        data.update(active=False, reversal_id=request["id"], reversed_on=when)
        data.setdefault("history", []).append({
            "action": "erp.asset_repair.reverse", "at": timestamp(),
            "actor": self.identity(), "reason": reason,
            "request_id": request["id"], "journal_id": d["journal_id"],
        })
        return self._asset_repair_binding_change(binding, data)

    def _asset_repair_binding_change(self, binding, data):
        _, participant = self.native_assets()
        return participant.change(binding, data, "erp.asset_repair.reverse")

    def reverse_asset_repair_accrual(self, target, request, when, reason):
        self._require_asset_repair_shape(target,"asset_repair_accrual")
        if any(x["data"].get("asset_repair_accrual_id") == target["id"]
               and x["data"]["status"] in {"pending", "approved", "posted"}
               for x in self.rows("asset_repair_payment")):
            raise Conflict("资产维修应付已有付款或退款，请先处理后续资金记录。")
        self.unbind_asset_repair_accrual(target, request, when, reason)

    def asset_repair_payment_position(self, accrual_id, *, exclude=None):
        paid = ZERO
        refunds = ZERO
        pending_pay = ZERO
        pending_refund = ZERO
        for row in self.rows("asset_repair_payment"):
            if row["id"] == exclude or row["data"].get("asset_repair_accrual_id") != accrual_id:
                continue
            amount = decimal(row["data"]["amount"])
            direction = row["data"]["direction"]
            if row["data"]["status"] == "posted":
                if direction == "payment":
                    paid += amount
                else:
                    refunds += amount
            elif row["data"]["status"] == "pending":
                if direction == "payment":
                    pending_pay += amount
                else:
                    pending_refund += amount
        return {
            "paid": paid, "refunds": refunds,
            "net_paid": paid - refunds,
            "pending_pay": pending_pay, "pending_refund": pending_refund,
        }

    def asset_repair_payment_values(self, body, *, exclude=None):
        values = fields(body, (
            "source_id", "source_version", "direction", "posting_date",
            "bank_account", "amount", "original_payment_id",
        ), ("source_id", "source_version", "direction", "posting_date",
            "bank_account", "amount"))
        accrual = self.get(values["source_id"], "asset_repair_accrual")
        d = accrual["data"]
        if d["status"] != "posted":
            raise Conflict("请先完成资产维修费用应付入账，再登记付款或退款。")
        if type(values["source_version"]) is not int or values["source_version"] != accrual["version"]:
            raise Conflict("资产维修应付已有更新，请重新读取当前记录。")
        direction = values["direction"]
        if direction not in {"payment", "refund"}:
            raise Conflict("请选择资产维修付款或退款。")
        posting_date = self.validate_posting_day(values["posting_date"])
        self.chronology(posting_date, d["posting_date"])
        self.account(values["bank_account"], purpose="bank")
        amount = decimal(values["amount"], positive=True)
        position = self.asset_repair_payment_position(accrual["id"], exclude=exclude)
        if direction == "payment":
            if amount + position["pending_pay"] > decimal(d["total"]) - position["net_paid"]:
                raise Conflict("本次维修付款超过应付未付余额，请核对已登记资金和退款。")
            original = None
        else:
            original_id = values.get("original_payment_id")
            if not original_id:
                raise Conflict("维修退款必须选择对应的原付款记录。")
            original = self.get(original_id, "asset_repair_payment")
            od = original["data"]
            if (od["status"] != "posted" or od["direction"] != "payment"
                    or od["asset_repair_accrual_id"] != accrual["id"]):
                raise Conflict("请选择同一维修应付的已登记原付款。")
            self.chronology(posting_date, od["posting_date"])
            used = sum((
                decimal(x["data"]["amount"]) for x in self.rows("asset_repair_payment")
                if x["id"] != exclude and x["data"].get("original_payment_id") == original["id"]
                and x["data"]["status"] in {"pending", "approved", "posted"}
            ), ZERO)
            if amount + used > decimal(od["amount"]):
                raise Conflict("维修退款超过原付款尚未退回金额，请核对原记录。")
            if amount + position["pending_refund"] > position["net_paid"]:
                raise Conflict("维修退款超过已登记净付款，请先核对原付款和既有退款。")
        participants = set(d.get("business_participants", []))
        participants.update(x for x in (
            d.get("created_by", {}).get("username"),
            (d.get("approval") or {}).get("username"),
        ) if x)
        if original:
            participants.update(original["data"].get("business_participants", []))
        return {
            "asset_repair_accrual_id": accrual["id"],
            "asset_repair_accrual_version": accrual["version"],
            "asset_repair_code": d["code"], "asset_code": d["asset_code"],
            "asset_title": d["asset_title"], "repair_id": d["repair_id"],
            "direction": direction, "posting_date": posting_date,
            "bank_account": values["bank_account"], "amount": money(amount),
            "original_payment_id": original["id"] if original else None,
            "references": deepcopy(d["references"]),
            "business_participants": sorted(participants),
        }

    def create_asset_repair_payment(self, body, reason):
        self.require("ADMIN", "OPERATOR")
        return self.new("asset_repair_payment", {
            **self.asset_repair_payment_values(body), "status": "draft", "reason": reason,
        })

    def edit_asset_repair_payment(self, row, body, reason):
        self.require("ADMIN", "OPERATOR")
        self._require_asset_repair_shape(row,"asset_repair_payment")
        self.editable(row)
        values = self.asset_repair_payment_values(body, exclude=row["id"])
        return self.save(row, {**row["data"], **values, "status": "draft"}, "edit", reason)

    def validate_asset_repair_payment(self, row):
        self._require_asset_repair_shape(row,"asset_repair_payment")
        d = row["data"]
        actual = self.asset_repair_payment_values({
            "source_id": d["asset_repair_accrual_id"],
            "source_version": d["asset_repair_accrual_version"],
            "direction": d["direction"], "posting_date": d["posting_date"],
            "bank_account": d["bank_account"], "amount": d["amount"],
            "original_payment_id": d.get("original_payment_id"),
        }, exclude=row["id"])
        if any(actual[k] != d[k] for k in actual):
            raise Conflict("维修应付、付款或退款依据已有变化，请重新保存资金草稿。")

    def approve_asset_repair_payment(self, row, reason):
        self._require_asset_repair_shape(row,"asset_repair_payment")
        self.approve_actor(row)
        if row["data"]["status"] != "pending":
            raise Conflict("请先提交资产维修付款或退款审批。")
        self.validate_asset_repair_payment(row)
        return self.save(row, {**row["data"], "status": "approved",
                               "approval": self.identity(),
                               "approval_reason": reason}, "approve", reason)

    def register_asset_repair_payment(self, row, body, reason):
        self.require("ADMIN", "OPERATOR")
        self._require_asset_repair_shape(row,"asset_repair_payment")
        if row["data"]["status"] != "approved":
            raise Conflict("只有审批通过的维修付款或退款才能登记。")
        if (row["data"].get("approval") or {}).get("username") == self.username:
            raise Conflict("请由其他财务登记人员办理本次维修付款或退款。")
        values = fields(body, ("bank_reference",), ("bank_reference",))
        reference = text(values["bank_reference"], "银行流水或实际支付凭据编号", maximum=120)
        self.check_cash_reference(reference, row["data"]["bank_account"],
                                  row["data"]["posting_date"], "payment",
                                  exclude=row["id"])
        self.validate_asset_repair_payment(row)
        d = row["data"]; payment = d["direction"] == "payment"
        entries = [
            self.entry("payable", d["amount"], debit=payment,
                       summary="资产维修付款" if payment else "资产维修退款冲销应付",
                       dimensions=d["references"]),
            {"id": str(uuid4()), "account": d["bank_account"],
             "summary": "登记资产维修付款" if payment else "登记资产维修退款",
             "debit": "0.00" if payment else d["amount"],
             "credit": d["amount"] if payment else "0.00",
             "dimensions": deepcopy(d["references"])},
        ]
        source = {**row, "data": {**d, "bank_reference": reference,
                                  "bank_reference_key": reference,
                                  "registered_by": self.identity()}}
        journal = self.post_journal(source, d["posting_date"], entries, reason)
        return self.save(row, {**source["data"], "status": "posted",
                               "journal_id": journal["id"]}, "register", reason)

    def reverse_asset_repair_payment(self, target, request, when, reason):
        self._require_asset_repair_shape(target,"asset_repair_payment")
        d = target["data"]
        if d["direction"] == "payment" and any(
                x["data"].get("original_payment_id") == target["id"]
                and x["data"]["status"] in {"pending", "posted"}
                for x in self.rows("asset_repair_payment")):
            raise Conflict("原维修付款已有退款或待审批退款，请先处理后续记录。")
        self.validate_asset_repair_payment(target)

    def asset_repair_payments_at(self, as_of, filters=None):
        result = []
        for row in self.rows("asset_repair_payment"):
            d = row["data"]
            references = d.get("references") or {}
            if d["posting_date"] > as_of or d["status"] not in {"posted", "cancelled"}:
                continue
            if filters and any((references.get(k) or {}).get("id") != v
                               for k, v in filters.items() if v):
                continue
            result.append({"id": row["id"], "code": d["code"],
                           "accrual_id": d["asset_repair_accrual_id"],
                           "repair_id": d["repair_id"], "direction": d["direction"],
                           "posting_date": d["posting_date"], "amount": d["amount"],
                           "bank_reference": d.get("bank_reference", ""),
                           "status": d["status"], "journal_id": d.get("journal_id"),
                           "references": deepcopy(references)})
        return result

    def asset_repair_expenses_at(self, as_of, filters=None):
        result = []
        for row in self.rows("asset_repair_accrual"):
            d = row["data"]
            references = d.get("references") or {}
            if d["posting_date"] > as_of or d["status"] not in {"posted", "cancelled"}:
                continue
            if filters and any((references.get(k) or {}).get("id") != v
                               for k, v in filters.items() if v):
                continue
            position = self.asset_repair_payment_position(row["id"])
            result.append({
                "id": row["id"], "code": d["code"], "version": row["version"],
                "asset_code": d["asset_code"], "asset_title": d["asset_title"],
                "repair_id": d["repair_id"], "vendor": d["repair_vendor"],
                "posting_date": d["posting_date"], "amount": d["total"],
                "paid": money(position["paid"]), "refunded": money(position["refunds"]),
                "outstanding": money(max(decimal(d["total"]) - position["net_paid"], ZERO)),
                "status": d["status"], "journal_id": d.get("journal_id"),
                "references": deepcopy(references),
            })
        return result
