"""Purchase orders and source-bound receiving adapted to this ERP transaction.

Receiving calculation and occupied-quantity checks port ruoyi-vue-pro routines
at 4e0818dcd0db060a14427b96b939404a7f259451, Copyright (c) 2021 ruoyi-vue-pro,
MIT. See provenance/erp-business. Local approvals and GL bridge are additions.
"""
from copy import deepcopy
from uuid import uuid4
from core.store import Conflict,Missing
from .repository import fields, text, day, unique_lines, identifier
from .upstream_rules import ZERO, UNIT, decimal, money, quantity, purchase_totals, check_received_quantity


class Procurement:
    def _require_receipt_journal_shape(self,row,data=None):
        """Require a posted receipt voucher to match inventory/GRNI exactly."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账收货入库引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账收货入库的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账收货入库的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list) or not entries:
            raise Conflict('已记账收货入库的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'] for x in self.rows('account')
                  if isinstance(x,dict) and isinstance(x.get('data'),dict)}
        expected_codes=self.settings()['data'].get('accounts') or {}
        amount=sum((decimal(line.get('net','0')) for line in data.get('lines') or []),ZERO)
        expected={'inventory':(amount,ZERO),'grni':(ZERO,amount)}
        for purpose in expected:
            code=expected_codes.get(purpose);account=accounts.get(code)
            if not code or not isinstance(account,dict) or account.get('status')!='active' or account.get('purpose')!=purpose:
                raise Conflict('账套缺少收货入库所需的精确存货或暂估应付科目，请保留原记录并核对。')
        actual={purpose:[ZERO,ZERO] for purpose in expected}
        try:
            debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            for entry in entries:
                debit=decimal(entry.get('debit','0'));credit=decimal(entry.get('credit','0'))
                if not debit and not credit:continue
                account=accounts.get(entry.get('account'));purpose=account.get('purpose') if isinstance(account,dict) else None
                if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账收货入库的总账科目结构与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=debit;actual[purpose][1]+=credit
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账收货入库的总账金额或科目结构不可读，请保留原记录并核对。') from None
        if debit_total!=credit_total:
            raise Conflict('已记账收货入库的总账凭证借贷不平，请保留原记录并核对。')
        for purpose,(debit_expected,credit_expected) in expected.items():
            if tuple(actual[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账收货入库的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_receipt_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','order_id','order_version','order_code','posting_date','delivery_reference','lines','references','business_owner','business_participants')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_receipt' or any(data.get(key) is None for key in required):
            raise Conflict('历史收货单缺少订单、日期、归属或明细快照，不能继续办理，请先核对原记录。')
        if data['status'] not in {'posted','cancelled'} or type(data['order_version']) is not int or data['order_version']<1:
            raise Conflict('历史收货单状态或订单版本无法确认，不能继续办理。')
        if not isinstance(data['references'],dict) or not isinstance(data['business_participants'],list) or not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史收货单归属或明细数组无法确认，不能继续办理。')
        if data['status']=='posted' and not data.get('journal_id'):
            raise Conflict('已入库收货单缺少原总账凭证，不能作为新的应付来源或冲销。')
        try:
            order=self.get(data['order_id'],'order')
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('历史收货单引用的采购订单不存在或不可读，不能继续办理。') from None
        order_data=order.get('data') or {}
        if order_data.get('status') not in {'approved','closed'}:
            raise Conflict('历史收货单引用的采购订单未处于有效审批或结束余量状态，不能继续办理。')
        if data['order_code']!=order_data.get('code') or data['order_version']>order.get('version',0):
            raise Conflict('历史收货单保存的采购订单编号或来源版本与当前订单不一致，不能继续办理。')
        order_lines={line.get('id'):line for line in order_data.get('lines') or [] if isinstance(line,dict) and line.get('id')}
        if not order_lines:
            raise Conflict('历史收货单的采购订单缺少可核对明细，不能继续办理。')
        seen=set()
        for line in data['lines']:
            if (not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen
                    or any(line.get(key) is None for key in ('order_line_id','item_id','warehouse_id','quantity','net'))):
                raise Conflict('历史收货单明细缺少订单行、品目、仓库、数量或金额，不能继续办理。')
            try:decimal(line['quantity'],scale=UNIT,positive=True);decimal(line['net'],positive=True)
            except (Conflict,TypeError,ValueError):raise Conflict('历史收货单明细数量或金额无法确认，不能继续办理。') from None
            source_line=order_lines.get(line['order_line_id'])
            if source_line is None:
                raise Conflict('历史收货单明细无法回到当前采购订单明细，不能继续办理。')
            if line.get('item_id')!=source_line.get('item_id') or line.get('warehouse_id')!=source_line.get('warehouse_id'):
                raise Conflict('历史收货单明细品目或仓库与采购订单不一致，不能继续办理。')
            if line.get('item_version') is not None and line.get('item_version')!=source_line.get('item_version'):
                raise Conflict('历史收货单明细品目来源版本与采购订单不一致，不能继续办理。')
            if line.get('warehouse_version') is not None and line.get('warehouse_version')!=source_line.get('warehouse_version'):
                raise Conflict('历史收货单明细仓库来源版本与采购订单不一致，不能继续办理。')
            if decimal(line['quantity'],scale=UNIT)>decimal(source_line.get('quantity','0'),scale=UNIT):
                raise Conflict('历史收货单明细数量超过采购订单数量，不能继续办理。')
            seen.add(line['id'])
        if data.get('journal_id'):
            try:
                journal=self.get(data['journal_id'],'journal');journal_data=journal.get('data') or {}
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('历史收货单引用的总账凭证不存在或不可读，不能继续办理。') from None
            if (journal_data.get('status')!='posted' or journal_data.get('source_id')!=row['id']
                    or journal_data.get('source_kind')!=row['kind'] or journal_data.get('source_code')!=data['code']
                    or journal_data.get('posting_date')!=data['posting_date']):
                raise Conflict('历史收货单总账凭证来源或日期与原单不一致，不能继续办理。')
            receipt_net=sum((decimal(line['net']) for line in data['lines']),ZERO)
            accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
            inventory_debit=sum((decimal(entry.get('debit','0')) for entry in journal_data.get('entries',[])
                                 if accounts.get(entry.get('account'))=='inventory'),ZERO)
            grni_credit=sum((decimal(entry.get('credit','0')) for entry in journal_data.get('entries',[])
                             if accounts.get(entry.get('account'))=='grni'),ZERO)
            if inventory_debit!=receipt_net or grni_credit!=receipt_net:
                raise Conflict('历史收货单凭证中的存货或暂估应付金额与收货净额不一致，不能继续办理。')
            self._require_receipt_journal_shape(row,data)
        return data

    def _require_order_shape(self,row):
        """New purchase and receiving writes must not infer missing legacy lines."""
        data=row.get('data') or {}
        if row.get('kind')!='erp_business_order':
            raise Conflict('历史采购订单类型无法确认，请保留原记录并核对。')
        lines=data.get('lines')
        if not isinstance(lines,list) or not lines or any(not isinstance(line,dict) or not line.get('id') for line in lines):
            raise Conflict('历史采购订单缺少明细快照，不能重新审批或收货，请先核对原记录。')
        if not isinstance(data.get('references'),dict) or not isinstance((data.get('references') or {}).get('supplier'),dict) or not (data['references']['supplier'] or {}).get('id'):
            raise Conflict('历史采购订单缺少归属快照，不能重新审批或收货，请先核对原记录。')
        if data.get('status') not in {'draft','returned','pending','approved','closed','cancelled'} or data.get('order_date') is None or data.get('expected_date') is None or not isinstance(data.get('totals'),dict) or any(data['totals'].get(key) is None for key in ('net','tax','total')) or not isinstance(data.get('created_by'),dict) or not isinstance(data.get('business_owner'),str):
            raise Conflict('历史采购订单缺少状态、日期或金额快照，不能重新审批或收货，请先核对原记录。')
        seen=set();line_net=ZERO;line_tax=ZERO
        for line in lines:
            if any(line.get(key) is None for key in ('item_id','warehouse_id','item_version','warehouse_version','quantity','unit_price','tax_rate','net','tax')) or line['id'] in seen:
                raise Conflict('历史采购订单明细缺少品目、仓库、版本或金额快照，不能继续办理。')
            try:
                if type(line['item_version']) is not int or type(line['warehouse_version']) is not int or line['item_version']<1 or line['warehouse_version']<1:
                    raise Conflict()
                decimal(line['quantity'],scale=UNIT,positive=True);decimal(line['unit_price'],scale=UNIT,positive=True);decimal(line['tax_rate'],scale=UNIT);net=decimal(line['net'],positive=True);tax=decimal(line['tax'],signed=True)
                if tax<ZERO:raise Conflict()
            except (Conflict,TypeError,ValueError):
                raise Conflict('历史采购订单明细数量、价格、税额或来源版本无法确认，不能继续办理。') from None
            seen.add(line['id']);line_net+=net;line_tax+=tax
        if money(line_net)!=money(data['totals'].get('net')) or money(line_tax)!=money(data['totals'].get('tax')) or money(line_net+line_tax)!=money(data['totals'].get('total')):
            raise Conflict('历史采购订单明细与金额总额不一致，不能继续办理。')
        return data

    def order_values(self, body, *, supplier_required=True):
        values = fields(body,("title","order_date","expected_date","references","lines","note"),
                        ("title","order_date","expected_date","references","lines"))
        order_date,expected_date=day(values["order_date"]),day(values["expected_date"])
        self.chronology(expected_date,order_date)
        refs=self.references(values["references"],supplier_required=supplier_required)
        result=[]
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","item_id","warehouse_id","quantity","unit_price","tax_rate"),
                        ("id","item_id","warehouse_id","quantity","unit_price"))
            product=self.active_catalog(item["item_id"],"item")
            warehouse=self.active_catalog(item["warehouse_id"],"warehouse")
            qty=decimal(item["quantity"],scale=UNIT,positive=True)
            price=decimal(item["unit_price"],scale=UNIT,positive=supplier_required)
            if price<ZERO:
                raise Conflict("未税单价不能为负数，请核对采购金额。")
            tax_rate=decimal(item.get("tax_rate","0"),scale=UNIT)
            if tax_rate < ZERO or tax_rate > 100:
                raise Conflict("税额比例不能为负数或超过百分之百。")
            net=decimal(money(qty*price))
            result.append({"id":text(item["id"],"明细编号",maximum=80),
                "item_id":product["id"],"item_code":product["data"]["code"],"item_name":product["data"]["name"],
                "item_version":product["version"],"unit":product["data"]["unit"],
                "warehouse_id":warehouse["id"],"warehouse_name":warehouse["data"]["name"],
                "warehouse_version":warehouse["version"],
                "quantity":quantity(qty),"unit_price":quantity(price),
                "tax_rate":quantity(tax_rate),"net":money(net),"tax":money(net*tax_rate/100)})
        totals=purchase_totals(result)
        return {"title":text(values["title"],"采购名称",maximum=120),"order_date":order_date,
                "expected_date":expected_date,"references":refs,"lines":result,
                "note":text(values.get("note",""),"备注",maximum=1000,required=False),
                "totals":totals,"currency":"CNY"}

    def create_order(self, body, reason):
        self.require("ADMIN","BUSINESS_USER","OPERATOR")
        self.settings()
        return self.new("order",{**self.order_values(body),"status":"draft","reason":reason})

    def edit_order(self,row,body,reason):
        self.require("ADMIN","BUSINESS_USER","OPERATOR")
        self.editable(row)
        self._require_order_shape(row)
        if row['data'].get('last_change_id'):raise Conflict('本订单已有生效变更，请再次申请订单变更，保留原审批与收货依据。')
        if self.purchase_change_activity(row['id'])[1]:raise Conflict('本订单已有履约或资金历史，请通过订单变更核对剩余约定，保留原单。')
        if any(r["data"]["order_id"]==row["id"] for r in self.rows("receipt",status="posted")):
            raise Conflict("订单已有有效收货，请通过余量、退货或新订单更正，保留原下单明细。")
        values=self.order_values(body)
        if row["data"].get("quotation_id"):
            before={x["id"]:x for x in row["data"]["lines"]}
            keys=("item_id","warehouse_id","quantity","unit_price","tax_rate")
            if ({x["id"] for x in values["lines"]}!=set(before) or any(
                any(x[k]!=before[x["id"]][k] for k in keys) for x in values["lines"]) or
                values["references"]["supplier"]["id"]!=row["data"]["references"]["supplier"]["id"]):
                raise Conflict("报价生成的订单请保留原品目、数量和价格；变更应取得新的有效报价。")
            for line in values["lines"]:
                line["requisition_line_id"]=before[line["id"]]["requisition_line_id"]
                line['quotation_allocations']=self.purchase_quote_parts(row,before[line['id']])
        return self.save(row,{**row["data"],**values,"status":"draft"},"edit",reason)

    def received(self,order_id,*,exclude=None,strict=False):
        totals={}
        for row in self.rows("receipt",status="posted"):
            data=row.get("data") or {}
            if data.get("order_id") != order_id or row["id"] == exclude:
                continue
            if strict:self._require_receipt_shape(row)
            for line in data.get("lines") or []:
                if not isinstance(line,dict) or not line.get("order_line_id") or line.get("quantity") is None:
                    if strict:
                        raise Conflict("历史收货单缺少订单明细或数量快照，不能继续办理采购，请先核对原记录。")
                    continue
                key=line["order_line_id"]
                totals[key]=totals.get(key,ZERO)+decimal(line["quantity"],scale=UNIT)
        for returned in self.rows("return",status="posted"):
            for line in (returned.get("data") or {}).get("lines") or []:
                if not isinstance(line,dict) or not line.get("order_line_id") or line.get("quantity") is None:
                    if strict:
                        raise Conflict("历史退货单缺少订单明细或数量快照，不能继续办理采购，请先核对原记录。")
                    continue
                if line.get("order_id")==order_id:
                    key=line["order_line_id"]
                    totals[key]=totals.get(key,ZERO)-decimal(line["quantity"],scale=UNIT)
        return totals

    def received_net(self,order_id,*,strict=False):
        totals={}
        for row in self.rows("receipt",status="posted"):
            data=row.get("data") or {}
            if data.get("order_id")==order_id:
                if strict:self._require_receipt_shape(row)
                for line in data.get("lines") or []:
                    if not isinstance(line,dict) or not line.get("order_line_id") or line.get("net") is None:
                        if strict:
                            raise Conflict("历史收货单缺少订单明细或金额快照，不能继续办理采购，请先核对原记录。")
                        continue
                    key=line["order_line_id"]
                    totals[key]=totals.get(key,ZERO)+decimal(line["net"])
        for row in self.rows("return",status="posted"):
            for line in (row.get("data") or {}).get("lines") or []:
                if not isinstance(line,dict) or not line.get("order_line_id") or line.get("inventory_net") is None:
                    if strict:
                        raise Conflict("历史退货单缺少订单明细或金额快照，不能继续办理采购，请先核对原记录。")
                    continue
                if line.get("order_id")==order_id:
                    key=line["order_line_id"]
                    totals[key]=totals.get(key,ZERO)-decimal(line["inventory_net"])
        return totals


    def approve_order(self,row,reason):
        self.approve_actor(row)
        self._require_order_shape(row)
        if row["data"]["status"] != "pending":
            raise Conflict("请先提交采购订单审批。")
        if row['data'].get('last_change_id'):
            change=self.get(row['data']['last_change_id'],'order_change')
            if change['data']['status']!='approved' or change['data']['result_terms_basis']!=self.purchase_terms_basis(row):
                raise Conflict('原变更依据与当前订单不一致，请保留记录并重新核对。')
        elif row["data"].get("quotation_id") and not row['data'].get('reopening'):
            quotation=self.get(row["data"]["quotation_id"],"quotation")
            if quotation["data"]["status"]!="approved" or quotation["version"]!=row["data"]["quotation_version"]:
                raise Conflict("原报价已调整，请取消草稿并按新的有效报价生成订单。")
            self.validate_quotation(quotation)
        if row['data'].get('reopening'):
            self.references({k:v['id'] if v else None for k,v in row['data']['references'].items()},supplier_required=True)
        else:self.validate_references(row["data"]["references"])
        accepted=self.received(row['id'],strict=True)
        for line in row["data"]["lines"]:
            if decimal(line['quantity'],scale=UNIT)<=accepted.get(line['id'],ZERO):continue
            self.active_catalog(line["item_id"],"item")
            self.active_catalog(line["warehouse_id"],"warehouse")
        return self.save(row,{**row["data"],"status":"approved","approval":self.identity(),"reopening":False,
                             "approval_reason":reason},"approve",reason)

    def create_receipt(self,body,reason):
        self.require("ADMIN","OPERATOR")
        values=fields(body,("order_id","posting_date","delivery_reference","lines"),
                      ("order_id","posting_date","delivery_reference","lines"))
        order=self.get(values["order_id"],"order")
        self._require_order_shape(order)
        data=order["data"]
        if data["status"] != "approved":
            raise Conflict("采购订单尚未通过审批或已关闭，请先核对订单。")
        posting_date=day(values["posting_date"])
        self.chronology(posting_date,data["order_date"])
        if data.get('last_change_on'):self.chronology(posting_date,data['last_change_on'])
        self.period(posting_date)
        reference=text(values["delivery_reference"],"送货单号",maximum=120)
        if any(r["data"].get("delivery_reference") == reference and r["data"]["order_id"] == order["id"]
               and r["data"]["status"] != "cancelled" for r in self.rows("receipt")):
            raise Conflict("本订单已登记此送货单，请打开原收货记录。")
        order_lines={x["id"]:x for x in data["lines"]}
        occupied=self.received(order["id"],strict=True)
        occupied_net=self.received_net(order["id"],strict=True)
        lines=[]
        seen=set()
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","order_line_id","quantity"),("id","order_line_id","quantity"))
            order_line_id=text(item["order_line_id"],"订单明细",maximum=80)
            original=order_lines.get(order_line_id)
            if original is None or item["order_line_id"] in seen:
                raise Conflict("请选择不重复的订单明细。")
            seen.add(item["order_line_id"])
            qty=decimal(item["quantity"],scale=UNIT,positive=True)
            prior_quantity=occupied.get(original["id"],ZERO)
            remaining_quantity=decimal(original["quantity"],scale=UNIT)-prior_quantity
            if qty>remaining_quantity:
                raise Conflict("本次收货超过订单剩余数量，请重新核对。")
            occupied[original["id"]]=prior_quantity+qty
            remaining_net=decimal(original["net"])-occupied_net.get(original["id"],ZERO)
            # The final receipt receives the exact remaining net amount. This
            # carries the rounding remainder forward and also works after a
            # returned quantity is replenished.
            net=remaining_net if qty==remaining_quantity else min(
                decimal(money(qty*decimal(original["unit_price"],scale=UNIT))),remaining_net)
            if net<0:
                raise Conflict('本次收货金额不能小于零，请核对已收货及退货记录。')
            occupied_net[original["id"]]=occupied_net.get(original["id"],ZERO)+net
            self.active_catalog(original["item_id"],"item")
            self.active_catalog(original["warehouse_id"],"warehouse")
            lines.append({**deepcopy(original),"id":item["id"],"order_line_id":original["id"],
                          "quantity":quantity(qty),"net":money(net),"tax":"0.00"})
        check_received_quantity({k:x["quantity"] for k,x in order_lines.items()},occupied)
        receipt=self.new("receipt",{"status":"posting","order_id":order["id"],"order_version":order["version"],"order_code":data["code"],
            'order_change_id':data.get('last_change_id'),
            "posting_date":posting_date,"delivery_reference":reference,"lines":lines,
            "references":deepcopy(data["references"]),"reason":reason,
            "business_owner":data["business_owner"],"approval":deepcopy(data.get("approval")),
            'business_participants':sorted(set(data.get('business_participants',[]))|set(data.get('fact_editors',[]))|{data['business_owner']})})
        entries=[]
        for line in lines:
            lot=receipt["id"]+":"+line["id"]
            self.stock_move(receipt,line["item_id"],line["warehouse_id"],lot,line["quantity"],line["net"],
                            posting_date,"purchase_receipt",reason)
            entries.extend([self.entry("inventory",line["net"],summary="采购收货入库",dimensions=data["references"]),
                            self.entry("grni",line["net"],debit=False,summary="采购收货暂估应付",
                                       dimensions=data["references"])])
        journal=self.post_business_journal(receipt,posting_date,entries,reason)
        receipt=self.save(receipt,{**receipt['data'],'status':'posted',**self.journal_fields(journal)},
                          "receive",reason)
        self.save(order,{**data,"received":{k:quantity(v) for k,v in occupied.items()}},"receive",reason)
        return receipt

    def close_order(self,row,reason):
        self.require("ADMIN","OPERATOR")
        self._require_order_shape(row)
        self.assert_no_pending_order_change(row['id'])
        self.assert_no_pending_purchase_funds(row['id'])
        if row["data"]["status"] != "approved":
            raise Conflict("仅已批准的订单可以结束余量。")
        return self.save(row,{**row["data"],"status":"closed","close_reason":reason},"close",reason)

    def reopen_order(self,row,reason):
        self.require("ADMIN","BUSINESS_USER","OPERATOR")
        self._require_order_shape(row)
        if row["data"]["status"] != "closed":
            raise Conflict("订单尚未结束余量。")
        # Reopening changes an approved commitment; another reviewer must approve again.
        return self.save(row,{**row["data"],"status":"pending","submitted_by":self.identity(),
                             "reopening":True,"prior_approval":deepcopy(row["data"].get("approval")),
                             "approval":None},"reopen",reason)

    def receipt_line(self,receipt_id,line_id):
        receipt=self.get(receipt_id,"receipt")
        if receipt["data"]["status"] != "posted":
            raise Conflict("来源收货记录尚未入库或已经冲销。")
        self._require_receipt_shape(receipt)
        lines=receipt["data"].get("lines")
        if not isinstance(lines,list) or not lines:
            raise Conflict("历史收货单缺少明细快照，不能作为新的应付来源，请先核对原记录。")
        line=next((x for x in lines if isinstance(x,dict) and x.get("id") == line_id),None)
        if line is None:
            raise Conflict("收货明细不属于所选收货单。")
        return receipt,line

    def submit(self,row,reason):
        kind=row["kind"].removeprefix("erp_business_")
        self._require_reversal_source_shape(row,kind)
        if kind=='requisition':self._require_requisition_shape(row)
        if kind=='quotation':self._require_quotation_shape(row)
        if kind=='bill_correction':self._require_bill_correction_shape(row)
        if kind=='stock_correction':self._require_stock_correction_shape(row)
        if kind=='obligation_conclusion':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_obligation_conclusion(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'native_cash_journal','native_cash_link'}:return self.submit_native_cash(row,reason)
        if kind=='period_source_review':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_period_source_review(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='profit_close':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_profit_close(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'order_change','sale_order_change'}:
            self.require('ADMIN','OPERATOR','BUSINESS_USER');self.editable(row)
            self.validate_order_change(row) if kind=='order_change' else self.validate_sale_order_change(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'sale_advance','sale_advance_apply'}:
            self.require('ADMIN','OPERATOR');self.editable(row)
            if kind=='sale_advance':self.validate_sale_advance(row)
            else:self.validate_sale_advance_apply(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='settlement_adjustment':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_settlement_adjustment(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'purchase_advance','purchase_advance_apply'}:
            self.require('ADMIN','OPERATOR');self.editable(row);getattr(self,'validate_'+kind)(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'service_accrual','service_credit','obligation_cash','service_advance_apply'}:
            self.require('ADMIN','OPERATOR');self.editable(row)
            getattr(self,'validate_'+kind)(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='asset_repair_accrual':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_asset_repair_accrual(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='asset_repair_payment':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_asset_repair_payment(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='employee_advance_expense_clearance':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_employee_advance_clearance(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='employee_advance_payroll_offset':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_employee_advance_payroll_offset(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='employee_advance_legacy_adoption':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_employee_advance_legacy_adoption(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='social_rule':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_social_rule(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='social_enrollment':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_social_enrollment(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='social_contribution':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_social_contribution(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind=='social_settlement':
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_social_settlement(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'payroll_accrual','payroll_settlement'}:
            self.require('ADMIN','OPERATOR');self.editable(row)
            if kind=='payroll_accrual':self.validate_payroll_accrual(row)
            else:self.validate_payroll_settlement(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind in {'budget','budget_adjustment'}:
            self.require('ADMIN','OPERATOR');self.editable(row);self.validate_budget_document(row)
            return self.save(row,{**row['data'],'status':'pending','submitted_by':self.identity()},'submit',reason)
        if kind not in {"requisition","quotation","order","order_change","sale_order_change","bill","bill_correction","payment","return","manual_journal","profit_close","period_source_review","stock_document","stock_correction","asset_acquisition","asset_depreciation","asset_operation","asset_disposal","asset_repair_accrual","asset_repair_payment","expense_accrual","expense_settlement","sale_quotation","sale_order","sale_delivery","sale_invoice","sale_return","sale_collection"}:
            raise Conflict("此记录不能提交审批。")
        self.editable(row)
        if kind in {"requisition","quotation","order","sale_order","sale_order_change"}:
            self.require("ADMIN","BUSINESS_USER","OPERATOR")
            if kind=='sale_order':self.validate_sale_order(row)
            elif kind=='sale_order_change':self.validate_sale_order_change(row)
            else:self.validate_references(row["data"]["references"],supplier_required=kind!="requisition")
        else:
            self.require("ADMIN","OPERATOR")
            if kind!="asset_operation":self.period(row["data"]["posting_date"])
        if kind=="bill":
            self.validate_bill(row)
        if kind=="bill_correction":
            self._require_bill_correction_shape(row)
            self.bill_correction_values({key: row["data"][key] for key in
                ("target_id","target_version","supplier_id","invoice_number","invoice_date",
                 "due_date","posting_date","lines")}, exclude=row["id"])
        if kind=="stock_correction":
            self._require_stock_correction_shape(row)
            self.stock_correction_values({key: row["data"][key] for key in
                ("target_id","target_version","operation","posting_date","references","lines")}, exclude=row["id"])
        if kind=="payment":
            self.validate_payment(row,reserve=True)
        if kind=="return":
            self.validate_return(row)
        if kind=="stock_document":
            self.validate_stock_document(row)
        if kind=="manual_journal":
            self._require_manual_journal_shape(row)
        if kind=="quotation":
            self.validate_quotation(row)
        if kind=="asset_acquisition":self.validate_acquisition(row)
        if kind=="asset_depreciation":self.validate_depreciation(row)
        if kind=="asset_operation":self.validate_asset_operation(row)
        if kind=="asset_disposal":self.validate_asset_disposal(row)
        if kind=="asset_repair_accrual":self.validate_asset_repair_accrual(row)
        if kind=="asset_repair_payment":self.validate_asset_repair_payment(row)
        if kind=="expense_accrual":self.validate_expense_accrual(row)
        if kind=="expense_settlement":self.validate_expense_settlement(row)
        if kind=='sale_delivery':self.validate_sale_delivery(row)
        if kind=='sale_order_change':self.validate_sale_order_change(row)
        if kind=='sale_invoice':self.validate_sale_invoice(row)
        if kind=='sale_return':self.validate_sale_return(row)
        if kind=='sale_collection':self.validate_sale_collection(row)
        return self.save(row,{**row["data"],"status":"pending","submitted_by":self.identity()},
                         "submit",reason)

    def return_for_changes(self,row,reason):
        self.approve_actor(row)
        if row["data"]["status"] not in {"pending","approved"}:
            raise Conflict("此记录不处于可退回的审批阶段。")
        kind=row["kind"].removeprefix("erp_business_")
        # Returning an approval is itself a new state write.  Preserve
        # malformed legacy rows, but do not let a return operation turn them
        # into a fresh editable source for downstream facts.
        self._require_reversal_source_shape(row,kind)
        if kind=='requisition':self._require_requisition_shape(row)
        if kind=='quotation':self._require_quotation_shape(row)
        if kind=='bill_correction':self._require_bill_correction_shape(row)
        if kind=='stock_correction':self._require_stock_correction_shape(row)
        if kind in {'native_cash_journal','native_cash_link'}:
            if row['data'].get('private_originals_policy')=='payroll_admin':self.require('ADMIN')
            if row['data']['status']!='pending':raise Conflict('已入账分类或关联请申请撤销，原审批和凭证继续保留。')
            self.cash_release(row,reason)
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind in {'sale_advance','sale_advance_apply'}:
            if row['data']['status']!='pending':raise Conflict('已登记的客户预收或核销请申请冲销，保留原审批和凭证。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='obligation_conclusion':
            if row['data']['status']!='pending':raise Conflict('已批准终结请先重开原往来并申请撤销，保留原审批。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='period_source_review' and row['data']['status']!='pending':raise Conflict('已批准的期末处理请申请撤销后重新核对，原审批和依据继续保留。')
        if kind=='order':self.assert_no_pending_order_change(row['id'])
        if kind=='order' and self.purchase_change_activity(row['id'])[1]:raise Conflict('本订单已有履约或资金历史，请申请订单变更，不能退回改写原约定。')
        if kind in {'order_change','sale_order_change'}:
            if row['data']['status']!='pending':raise Conflict('已生效的订单变更须另行申请更正，保留原审批和订单历史。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='settlement_adjustment':
            if row['data']['status']!='pending':raise Conflict('已入账差额请办理冲销，保留原核准依据。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind in {'purchase_advance','purchase_advance_apply'}:
            if kind=='purchase_advance_apply' and row['data']['status']!='pending':raise Conflict('已核销的预付款请申请冲销，保留原核销和审批。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind in {'service_accrual','service_credit','obligation_cash','service_advance_apply'}:
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='asset_repair_accrual':
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='asset_repair_payment':
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind in {'payroll_accrual','payroll_settlement'}:
            if kind=='payroll_settlement':self.require('ADMIN')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind in {'budget','budget_adjustment'}:
            if row['data']['status']!='pending':raise Conflict('已批准预算请通过调整申请更正，保留原审批。')
            return self.save(row,{**row['data'],'status':'returned','approval':None,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='sale_order' and row['data'].get('reopening'):
            return self.save(row,{**row['data'],'status':'closed','approval':row['data'].get('prior_approval'),
                'reopening':False,'returned_by':self.identity()},'return_for_changes',reason)
        if kind=='sale_order' and any(x['data']['order_id']==row['id'] and x['data']['status'] in {'pending','posted'} for x in self.rows('sale_delivery')):
            raise Conflict('订单已有交付，请结束未交余量或另建补充订单，不能退回修改原价。')
        if kind=="requisition" and any(o["data"].get("requisition_id")==row["id"] and o["data"]["status"]!="cancelled" for o in self.rows("order")):
            raise Conflict("采购需求已生成订单，请先处理原订单或提出新需求。")
        if kind=="order" and row["data"].get("reopening"):
            return self.save(row,{**row["data"],"status":"closed","approval":row["data"].get("prior_approval"),
                                 "reopening":False,"returned_by":self.identity()},"return_for_changes",reason)
        if kind=="order" and self.received(row["id"]):
            raise Conflict("已有收货的订单请结束余量或办理退货，不能修改原下单内容。")
        if kind=='order' and row['data'].get('last_change_id'):raise Conflict('本订单已有生效变更，请再次申请订单变更，更正后重新审批。')
        if kind not in {"requisition","quotation","order","order_change","sale_order_change","bill","bill_correction","payment","return","manual_journal","profit_close","period_source_review","stock_document","stock_correction","asset_acquisition","asset_depreciation","asset_operation","asset_disposal","asset_repair_accrual","asset_repair_payment","expense_accrual","expense_settlement","sale_quotation","sale_order","sale_delivery","sale_invoice","sale_return","sale_collection"}:
            raise Conflict("此记录不能退回修改。")
        return self.save(row,{**row["data"],"status":"returned","approval":None,
                             "returned_by":self.identity()},"return_for_changes",reason)

    def withdraw(self,row,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER")
        data=row["data"];kind=row["kind"].removeprefix("erp_business_")
        if data.get("status")!="pending" or (data["created_by"]["username"]!=self.username and "ADMIN" not in self.roles):
            raise Conflict("仅原经办人可以撤回尚未处理的审批申请。")
        self._require_reversal_source_shape(row,kind)
        if kind=='requisition':self._require_requisition_shape(row)
        if kind=='quotation':self._require_quotation_shape(row)
        if kind=='bill_correction':self._require_bill_correction_shape(row)
        if kind=='stock_correction':self._require_stock_correction_shape(row)
        if kind in {'native_cash_journal','native_cash_link'}:
            self.cash_release(row,reason)
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind=='obligation_conclusion':return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'order_change','sale_order_change'}:return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind=='settlement_adjustment':return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'purchase_advance','purchase_advance_apply'}:return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'sale_advance','sale_advance_apply'}:return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'service_accrual','service_credit','obligation_cash','service_advance_apply'}:
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind=='asset_repair_accrual':
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind=='asset_repair_payment':
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'budget','budget_adjustment'}:
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind in {'payroll_accrual','payroll_settlement'}:
            return self.save(row,{**data,'status':'draft','approval':None},'withdraw',reason)
        if kind=="order" and data.get("reopening"):
            return self.save(row,{**data,"status":"closed","approval":data.get("prior_approval"),
                                  "reopening":False},"withdraw",reason)
        if kind in {"void_request","period_request"}:
            return self.save(row,{**data,"status":"cancelled"},"withdraw",reason)
        if kind=='sale_order' and data.get('reopening'):
            return self.save(row,{**data,'status':'closed','approval':data.get('prior_approval'),'reopening':False},'withdraw',reason)
        if kind not in {"requisition","quotation","order","order_change","sale_order_change","bill","bill_correction","payment","return","manual_journal","profit_close","period_source_review","stock_document","stock_correction","asset_acquisition","asset_depreciation","asset_operation","asset_disposal","asset_repair_accrual","asset_repair_payment","expense_accrual","expense_settlement","sale_quotation","sale_order","sale_delivery","sale_invoice","sale_return","sale_collection"}:
            raise Conflict("此记录不能撤回审批。")
        return self.save(row,{**data,"status":"draft","approval":None},"withdraw",reason)


    def cancel_draft(self,row,reason):
        self.require("ADMIN","BUSINESS_USER","OPERATOR")
        kind=row["kind"].removeprefix("erp_business_")
        self._require_reversal_source_shape(row,kind)
        if kind=='requisition':self._require_requisition_shape(row)
        if kind=='quotation':self._require_quotation_shape(row)
        if kind=='bill_correction':self._require_bill_correction_shape(row)
        if kind=='stock_correction':self._require_stock_correction_shape(row)
        self.editable(row)
        return self.save(row,{**row["data"],"status":"cancelled"},"cancel",reason)

