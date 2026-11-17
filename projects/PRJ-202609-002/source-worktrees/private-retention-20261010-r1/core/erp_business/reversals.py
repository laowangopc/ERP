"""Reasoned, separately approved cancellations; originals and posting lines are retained."""
from copy import deepcopy
from core.store import Conflict
from .repository import fields, day
from .upstream_rules import ZERO, UNIT, decimal, money, quantity


class Reversals:
    def _require_reversal_source_shape(self,row,kind):
        if kind in {'bill','payment','return'}:
            return self._require_purchase_reversal_shape(row,kind)
        if kind=='order':return self._require_order_shape(row)
        if kind=='receipt':return self._require_receipt_shape(row)
        if kind=='stock_document':return self._require_stock_document_shape(row,posted=True)
        if kind=='stock_correction':return self._require_stock_correction_shape(row)
        if kind=='manual_journal':return self._require_manual_journal_shape(row)
        if kind=='order_change':return self._require_order_change_shape(row)
        if kind in {'purchase_advance','purchase_advance_apply'}:return self._require_advance_shape(row,application=kind=='purchase_advance_apply')
        if kind in {'sale_order','sale_delivery','sale_invoice','sale_return','sale_collection','sale_advance','sale_advance_apply'}:
            return self._require_sales_document_shape(row,kind)
        if kind=='employee_advance_expense_clearance':return self._require_clearance_shape(row)
        if kind=='employee_advance_payroll_offset':return self._require_payroll_offset_shape(row)
        if kind=='employee_advance_legacy_adoption':return self._require_legacy_adoption_shape(row)
        if kind in {'asset_acquisition','asset_depreciation','asset_disposal'}:
            return self._require_asset_source_shape(row,kind)
        if kind in {'expense_accrual','expense_settlement'}:
            return self._require_expense_document_shape(row,kind)
        if kind in {'payroll_accrual','payroll_settlement'}:
            return self._require_payroll_document_shape(row,kind)
        if kind in {'service_accrual','service_credit'}:
            return self._require_service_document_shape(row,kind)
        if kind in {'obligation_cash','service_advance_apply'}:
            return self._require_obligation_cash_shape(row,kind)
        if kind in {'asset_repair_accrual','asset_repair_payment'}:
            return self._require_asset_repair_shape(row,kind)
        if kind=='settlement_adjustment':return self._require_settlement_shape(row)
        if kind=='profit_close':return self._require_profit_close_shape(row)
        if kind=='obligation_conclusion':return self._require_conclusion_shape(row)
        if kind=='period_source_review':return self._require_period_review_shape(row)
        if kind in {'native_cash_journal','native_cash_link'}:return self._require_native_cash_shape(row)
        return None

    def _require_purchase_reversal_shape(self,target,kind):
        """Keep malformed legacy purchase rows readable but never reverse guessed facts."""
        data=target.get('data') or {}
        if kind=='bill' and (not isinstance(data.get('lines'),list) or not data.get('lines') or any(not isinstance(line,dict) or not line.get('id') for line in data.get('lines') or []) or data.get('paid_total') is None or data.get('credit_total') is None
                              or not isinstance(data.get('paid_lines'),dict) or not isinstance(data.get('credited_lines'),dict)):
            raise Conflict('历史应付发票缺少明细或结算余额快照，不能直接冲销，请先核对原记录。')
        if kind=='payment' and (not isinstance(data.get('allocations'),list) or not data.get('allocations') or any(not isinstance(allocation,dict) or not isinstance(allocation.get('slices'),list) or not allocation.get('slices') for allocation in data.get('allocations') or []) or data.get('direction') not in {'pay','refund'}):
            raise Conflict('历史付款或退款缺少分配明细或办理方向，不能直接冲销，请先核对原记录。')
        if kind=='return' and (not isinstance(data.get('lines'),list) or not data.get('lines') or not isinstance(data.get('credited_lines'),dict) or data.get('credit_total') is None):
            raise Conflict('历史退货记录缺少明细快照，不能直接冲销，请先核对原记录。')
        return data

    def request_void(self,row,body,reason):
        self.require("ADMIN","OPERATOR")
        if row['data'].get('employee_advance_request_id'):self.advance_authority('operator')
        self.period_review_dependencies(row['id']);self.cash_dependencies(row);self.conclusion_guard(row)
        allowed={"order","receipt","bill","payment","return","manual_journal","stock_document","asset_acquisition","asset_depreciation","asset_disposal","asset_repair_accrual","asset_repair_payment","expense_accrual","expense_settlement","sale_order","sale_delivery","sale_invoice","sale_return","sale_collection","payroll_accrual","payroll_settlement"}
        kind=row["kind"].removeprefix("erp_business_")
        if kind in {'sale_order','sale_delivery','sale_invoice','sale_return','sale_collection','sale_advance','sale_advance_apply'}:
            self._require_sales_document_shape(row,kind)
        if kind=='employee_advance_expense_clearance':self._require_clearance_shape(row)
        if kind=='employee_advance_payroll_offset':self._require_payroll_offset_shape(row)
        if kind=='employee_advance_legacy_adoption':self._require_legacy_adoption_shape(row)
        self._require_reversal_source_shape(row,kind)
        if kind in {'bill','service_accrual','sale_delivery'}:self.settlement_guard_credit(kind,row['id'])
        if kind=='order':self.assert_no_pending_order_change(row['id'])
        allowed.update({'service_accrual','service_credit','obligation_cash','service_advance_apply','employee_advance_expense_clearance','employee_advance_payroll_offset','employee_advance_legacy_adoption'})
        allowed.update({'purchase_advance','purchase_advance_apply','sale_advance','sale_advance_apply'})
        allowed.add('settlement_adjustment')
        allowed.add('profit_close')
        allowed.update({'period_source_review','obligation_conclusion'});allowed.update({'native_cash_journal','native_cash_link'})
        if kind in {'purchase_advance','purchase_advance_apply','sale_advance','sale_advance_apply'} and row['data']['status']!='posted':raise Conflict('尚未登记或核销的申请请退回取消，无需冲销凭证。')
        if kind not in allowed or row["data"]["status"] not in {"approved","closed","posted"}:
            raise Conflict("此记录不能申请冲销；草稿请直接取消。")
        values=fields(body,("posting_date",),("posting_date",))
        posting_date=day(values["posting_date"])
        if self.finance_service and posting_date>self.finance_service.today().isoformat():
            raise Conflict('冲销日期不能晚于今天，请按实际办理日期重新填写。')
        source_date=row["data"].get("posting_date",row["data"].get("order_date"))
        self.chronology(posting_date,source_date)
        self.period(posting_date)
        if kind=='profit_close':self.profit_posting_guard(posting_date,{'kind':'erp_business_void_request','data':{'target_kind':kind,'target_id':row['id']}})
        if kind=='period_source_review':
            if posting_date!=row['data']['posting_date']:raise Conflict('请先反结账并处理结转，再按原核对月份末日申请撤销期末处理。')
            self.profit_posting_guard(posting_date,{'kind':'erp_business_void_request','data':{'target_kind':kind,'target_id':row['id']}})
        if any(x["data"]["target_id"]==row["id"] for x in self.rows("void_request",status="pending")):
            raise Conflict("此记录已有待审批的冲销申请。")
        return self.new("void_request",{"target_id":row["id"],"target_version":row["version"],
            "target_kind":kind,"target_code":row["data"]["code"],"posting_date":posting_date,
            "status":"pending","reason":reason,"business_owner":self.username,
            "business_participants":sorted(set(row["data"].get("business_participants",[]))|set(row['data'].get('fact_editors',[]))|{row["data"]["business_owner"]})})

    def approve_void(self,request,reason):
        self.approve_actor(request)
        if request["data"]["status"]!="pending":
            raise Conflict("冲销申请已经处理。")
        target=self.current(request["data"]["target_id"],request["data"]["target_kind"],
                            request["data"]["target_version"])
        self.period_review_dependencies(target['id']);self.cash_dependencies(target);self.conclusion_guard(target)
        d=target["data"];kind=request["data"]["target_kind"];when=request["data"]["posting_date"]
        if kind in {'sale_order','sale_delivery','sale_invoice','sale_return','sale_collection','sale_advance','sale_advance_apply'}:
            self._require_sales_document_shape(target,kind)
        if kind=='employee_advance_expense_clearance':self._require_clearance_shape(target)
        if kind=='employee_advance_payroll_offset':self._require_payroll_offset_shape(target)
        if kind=='employee_advance_legacy_adoption':self._require_legacy_adoption_shape(target)
        self._require_reversal_source_shape(target,kind)
        if kind in {'bill','payment','return'}:
            d=self._require_purchase_reversal_shape(target,kind)
        self.period(when)
        if d["status"] not in {"approved","closed","posted"}:
            raise Conflict("原业务状态已经改变，请重新核对后申请。")
        source={**request,"data":{**request["data"],"approval":self.identity()}}
        if kind=='profit_close':self.profit_posting_guard(when,source)
        if kind=='period_source_review':
            if when!=d['posting_date']:raise Conflict('期末处理撤销日期应为原月份末日，请重新核对。')
            self.profit_posting_guard(when,source)
        if kind in {'bill','service_accrual','sale_delivery'}:self.settlement_guard_credit(kind,target['id'])
        if kind in {'return','service_credit','sale_return'}:
            changed={}
            for target_kind,target_id,line_id,value in self.settlement_effects(target):
                if value:changed.setdefault((target_kind,target_id),set()).add(line_id)
            for (target_kind,target_id),line_ids in changed.items():self.settlement_guard_credit(target_kind,target_id,line_ids)
        if kind!='settlement_adjustment':self.settlement_guard_event(target,when,reverse=True)
        if kind=="order":
            self.assert_no_pending_order_change(target['id'])
            self.assert_no_pending_purchase_funds(target['id'])
            if any(x['data']['order_id']==target['id'] and x['data']['direction']=='pay' and
                decimal(self.purchase_advance_position(x)['unused']) for x in self.rows('purchase_advance',status='posted')):
                raise Conflict('原订单仍有未用预付款，请先办理原资金退回或核销，再冲销订单。')
            if any(x["data"]["order_id"]==target["id"] for x in self.rows("receipt",status="posted")):
                raise Conflict("订单已有有效收货，请先处理对应收货记录。")
        elif kind=="receipt":
            for bill in self.rows("bill"):
                if bill["data"].get("status") in {"pending","posted"} and any(
                    x.get("receipt_id")==target["id"] for x in bill["data"].get("lines") or []):
                    raise Conflict("收货已有发票或待审批开票，请先处理发票。")
            for returned in self.rows("return"):
                if returned["data"].get("status") in {"pending","posted"} and any(
                    x.get("receipt_id")==target["id"] for x in returned["data"].get("lines") or []):
                    raise Conflict("收货已有退货，请先处理退货记录。")
            self.reverse_stock(target,source,when,reason)
        elif kind=="bill":
            self.purchase_bill_reversal_date(target['id'],when)
            if any(x['data'].get('status') in {'pending','posted'} and any(p.get('bill_id')==target['id'] for p in x['data'].get('lines') or []) for x in self.rows('return')):
                raise Conflict('原发票仍有关联退货，请先处理退货；零金额单据的实物和原单关系也须保留。')
            if any(x['data'].get('bill_id')==target['id'] for x in self.rows('purchase_advance_apply') if x['data'].get('status') in {'pending','posted'}):
                raise Conflict('原发票仍关联采购预付款核销，请先处理相关申请与核销凭证。')
            if any(p.get('bill_id')==target['id'] for x in self.rows('purchase_advance') if x['data'].get('direction')=='refund' and x['data'].get('status') in {'pending','approved','posted'} for p in x['data'].get('applications') or []):
                raise Conflict('原发票仍有关联的预付款退款，请先处理相关退款。')
            if decimal(d["paid_total"]) or decimal(d["credit_total"]):
                raise Conflict("发票已有付款或退货抵扣，请先冲销对应资金和退货记录。")
            if any(x["data"].get("status") in {"pending","approved"} and any(
                p.get("bill_id")==target["id"] for p in x["data"].get("allocations") or []) for x in self.rows("payment")):
                raise Conflict("发票还有待审批或待登记付款，请先退回并取消对应申请。")
            if any(x['data'].get('status')=="pending" and any(
                p.get("bill_id")==target["id"] for p in x["data"].get('lines') or []) for x in self.rows("return")):
                raise Conflict("发票还有待审批退货，请先处理该申请。")
        elif kind=="payment":
            if d["status"]!="posted":
                raise Conflict("未登记的付款请退回取消，无需冲销凭证。")
            allocations=d.get('allocations') or []
            if d.get('direction')=='pay':
                paid_bills={allocation.get('bill_id') for allocation in allocations if allocation.get('bill_id')}
                for refund in self.rows('payment'):
                    rd=refund['data']
                    if rd.get('direction')!='refund':
                        continue
                    linked=any(a.get('refund_of')==target['id'] or
                               not a.get('refund_of') and a.get('bill_id') in paid_bills for a in rd.get('allocations') or [])
                    if not linked:
                        continue
                    if rd.get('status') in {'pending','approved','posted'}:
                        raise Conflict('这笔付款还有关联退款或待核对的历史退款，请先处理退款，再冲销付款。')
                    if rd.get('journal_id') and rd.get('void_request_id'):
                        self.chronology(when,self.get(rd['void_request_id'],'void_request')['data']['posting_date'])
            sign=1 if d["direction"]=="pay" else -1
            effects=[(bill_id,line_id,-amount) for bill_id,line_id,amount in self.purchase_paid_effects(target)]
            for allocation in allocations:self.purchase_bill_timeline(self.get(allocation['bill_id'],'bill'),extra=(when,effects))
            for allocation in allocations:
                bill=self.get(allocation["bill_id"],"bill");bd=deepcopy(bill["data"])
                for part in allocation.get("slices") or []:
                    amount=decimal(bd["paid_lines"].get(part["bill_line_id"],"0"))-sign*decimal(part["amount"])
                    if amount<0:
                        raise Conflict("此付款已有后续退款，请先冲销退款登记。")
                    bd["paid_lines"][part["bill_line_id"]]=money(amount)
                bd["paid_total"]=money(decimal(bd["paid_total"])-sign*decimal(allocation["amount"]))
                self.bill_position({"data":bd})
                self.save(bill,bd,"payment_reverse",reason)
        elif kind=="return":
            billed={x["bill_id"] for x in d["lines"] if x.get("bill_id")}
            if any(x["data"].get("status") in {'pending','approved','posted'} and x["data"].get("direction")=="refund" and
                   any(a.get("bill_id") in billed for a in x["data"].get("allocations") or []) for x in self.rows("payment")):
                raise Conflict("退货对应发票已有供应商退款，请先冲销退款。")
            if any(p.get('bill_id') in billed for x in self.rows('purchase_advance') if x['data'].get('direction')=='refund' and x['data'].get('status') in {'pending','approved','posted'} for p in x['data'].get('applications') or []):
                raise Conflict('原抵减已有预付款核销款退款，请先处理对应退款，再更正退货。')
            self.reverse_stock(target,source,when,reason)
            for line in d["lines"]:
                if not line.get("bill_id"):
                    continue
                bill=self.get(line["bill_id"],"bill");bd=deepcopy(bill["data"])
                old=bd["credited_lines"].get(line["bill_line_id"],{})
                qty=decimal(old.get("quantity","0"),scale=UNIT)-decimal(line["quantity"],scale=UNIT)
                net=decimal(old.get("net","0"))-decimal(line["net"])
                tax=decimal(old.get("tax","0"))-decimal(line["tax"])
                if min(qty,net,tax)<0:
                    raise Conflict("原退货抵扣记录不一致，请保留资料并核对。")
                bd["credited_lines"][line["bill_line_id"]]={"quantity":quantity(qty),"net":money(net),"tax":money(tax)}
                bd["credit_total"]=money(decimal(bd["credit_total"])-decimal(line["net"])-decimal(line["tax"]))
                remaining=[r["data"]["posting_date"] for r in self.rows("return",status="posted")
                    if r["id"]!=target["id"] and any(x.get("bill_id")==bill["id"] for x in r["data"].get('lines') or [])]
                bd["last_credit_date"]=max(remaining,default=bd["posting_date"])
                self.save(bill,bd,"supplier_credit_reverse",reason)
        elif kind=="stock_document":
            self.reverse_stock(target,source,when,reason)
        elif kind in {"asset_acquisition","asset_depreciation","asset_disposal"}:
            self.reverse_asset_posting(target,source,when,reason)
        elif kind=='asset_repair_accrual':
            self.reverse_asset_repair_accrual(target,request,when,reason)
        elif kind=='asset_repair_payment':
            self.reverse_asset_repair_payment(target,request,when,reason)
        elif kind in {"expense_accrual","expense_settlement"}:
            self.reverse_expense_posting(target,source,when,reason)
        elif kind in {'sale_order','sale_delivery','sale_invoice','sale_return','sale_collection'}:
            self.void_sales(target,source,when,reason)
        elif kind in {'payroll_accrual','payroll_settlement'}:
            self.reverse_payroll(target,source,when,reason)
        elif kind in {'service_accrual','service_credit'}:
            self.reverse_service(target,source,when,reason)
        elif kind=='employee_advance_expense_clearance':
            self.reverse_employee_advance_clearance(target,source,when,reason)
        elif kind=='employee_advance_payroll_offset':
            self.reverse_employee_advance_payroll_offset(target,source,when,reason)
        elif kind=='employee_advance_legacy_adoption':
            self.reverse_employee_advance_legacy_adoption(target,request,reason)
        elif kind in {'obligation_cash','service_advance_apply'}:
            self.reverse_obligation_cash(target,source,when,reason)
        elif kind in {'purchase_advance','purchase_advance_apply'}:
            self.reverse_purchase_advance(target,source,when,reason)
        elif kind in {'sale_advance','sale_advance_apply'}:
            self.reverse_sale_advance(target,source,when,reason)
        elif kind=='settlement_adjustment':self.reverse_settlement_adjustment(target,source,when,reason)
        if kind=='obligation_conclusion':self.reverse_obligation_conclusion(target,request,when,reason)
        if kind in {'native_cash_journal','native_cash_link'}:
            if d.get('employee_advance_return_of'):
                self.advance_return_reverse(target,request,reason)
            self.advance_reverse(target,request,reason)
            self.cash_release(target,reason,request=request)
        reversal=None
        if d.get("journal_id"):
            reversal=self.reverse_journal(d["journal_id"],source,when,reason)
        target=self.save(target,{**d,"status":"cancelled","void_request_id":request["id"],
             "reversal_journal_id":reversal["id"] if reversal else None},"void",reason)
        affected=set()
        if kind=="receipt":
            affected.add(d["order_id"])
        if kind=="return":
            affected.update(x["order_id"] for x in d["lines"])
        for order_id in affected:
            order=self.get(order_id,"order")
            self.save(order,{**order["data"],"received":{k:quantity(v) for k,v in self.received(order_id).items()}},
                      "source_reverse",reason)
        return self.save(request,{**source["data"],"status":"approved","result_target_version":target["version"],
              "reversal_journal_id":reversal["id"] if reversal else None},"approve",reason)

    def reverse_stock(self,target,source,posting_date,reason):
        if target['kind']=='erp_business_return':self._require_return_shape(target)
        moves=[r for r in self.rows("stock_move") if (r.get("data") or {}).get("source_id")==target["id"]]
        if not moves:
            raise Conflict("原单没有可反向的库存流水，请先核对原单与库存来源；不自动补造反向流水。")
        code=target["data"].get("code")
        if any(r["data"].get("status")!='posted' for r in moves):
            raise Conflict("原单库存流水存在未记账记录，请先核对库存来源后再冲销。")
        if code and any(r["data"].get("source_code")!=code for r in moves):
            raise Conflict("原单库存流水来源编号与原单不一致，请先保留记录并核对。")
        if any(r["data"].get('source_kind') is not None and r["data"].get('source_kind')!=target['kind'] for r in moves):
            raise Conflict("原单库存流水来源类型与原单不一致，请先保留记录并核对。")
        if any(r["data"].get('source_version') is not None and
               (type(r["data"].get('source_version')) is not int or r["data"].get('source_version')>target['version']) for r in moves):
            raise Conflict("原单库存流水来源版本无效，请先保留记录并核对。")
        for movement in reversed(moves):
            self._require_stock_move_shape(movement)
            d=movement["data"]
            self.stock_move(source,d["item_id"],d["warehouse_id"],d["lot_id"],
                quantity(-decimal(d["quantity"],scale=UNIT,signed=True)),
                money(-decimal(d["value"],signed=True)),posting_date,"reversal",reason,references=d.get("references",{}))

    def reject_request(self,row,reason):
        self.approve_actor(row)
        if row["data"]["status"]!="pending" or row["kind"].removeprefix("erp_business_") not in {"void_request","period_request"}:
            raise Conflict("此申请不能退回。")
        return self.save(row,{**row["data"],"status":"rejected","reviewed_by":self.identity()},"reject",reason)

