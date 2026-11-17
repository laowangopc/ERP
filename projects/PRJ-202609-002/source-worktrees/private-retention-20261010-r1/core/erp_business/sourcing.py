"""Requisitions, vendor quotations and source-bound, quantity-limited purchase awards.

First-party workflow/adapter, using the MIT-ported purchase amount and occupied
quantity rules in upstream_rules; not a claim of importing a complete RFQ product.
"""
from copy import deepcopy
from hashlib import sha256
from core.store import Conflict, encoded
from .repository import fields, text, day, unique_lines
from .upstream_rules import ZERO, UNIT, decimal, money, quantity, purchase_totals, check_received_quantity


class Sourcing:
    def _require_requisition_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','title','requested_date','needed_date','references','lines','totals','currency','business_owner','created_by')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_requisition' or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史采购需求缺少日期、归属、明细或经办快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or not isinstance(data['references'],dict) or not isinstance(data['lines'],list) or not data['lines'] or not isinstance(data['totals'],dict) or not isinstance(data['business_owner'],str) or not isinstance(data['created_by'],dict):
            raise Conflict('历史采购需求状态、归属或明细结构无法确认，请保留原记录并核对。')
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen or any(line.get(key) is None for key in ('item_id','warehouse_id','quantity','unit_price','tax_rate','net','tax')):
                raise Conflict('历史采购需求明细缺少品目、仓库、数量或金额快照，请保留原记录并核对。')
            try:
                decimal(line['quantity'],scale=UNIT,positive=True);decimal(line['unit_price'],scale=UNIT);decimal(line['tax_rate'],scale=UNIT);decimal(line['net'],positive=True);decimal(line['tax'],signed=True)
            except (Conflict,TypeError,ValueError):
                raise Conflict('历史采购需求明细数量、价格或税额无法确认，请保留原记录并核对。') from None
            seen.add(line['id'])
        return data

    def _require_quotation_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','requisition_id','requisition_code','requisition_version','requisition_basis','business_owner','references','quoted_date','valid_until','lines','totals','reference','currency','created_by')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_quotation' or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史供应商报价缺少原需求、版本、日期、明细或归属快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or type(data['requisition_version']) is not int or data['requisition_version']<1 or not isinstance(data['references'],dict) or not isinstance(data['lines'],list) or not data['lines'] or not isinstance(data['totals'],dict) or not isinstance(data['created_by'],dict):
            raise Conflict('历史供应商报价状态、原需求版本或明细结构无法确认，请保留原记录并核对。')
        basis=str(data['requisition_basis'])
        if len(basis)!=64:
            raise Conflict('历史供应商报价原需求摘要指纹无法确认，请保留原记录并核对。')
        try:int(basis,16)
        except ValueError:raise Conflict('历史供应商报价原需求摘要指纹无法确认，请保留原记录并核对。') from None
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen or any(line.get(key) is None for key in ('requisition_line_id','quantity','unit_price','tax_rate','net','tax')):
                raise Conflict('历史供应商报价明细缺少需求行、数量或金额快照，请保留原记录并核对。')
            try:
                decimal(line['quantity'],scale=UNIT,positive=True);decimal(line['unit_price'],scale=UNIT,positive=True);decimal(line['tax_rate'],scale=UNIT);decimal(line['net'],positive=True);decimal(line['tax'],signed=True)
            except (Conflict,TypeError,ValueError):
                raise Conflict('历史供应商报价明细数量、价格或税额无法确认，请保留原记录并核对。') from None
            seen.add(line['id'])
        return data

    def requisition_values(self,body):
        values=fields(body,("title","requested_date","needed_date","references","lines","note"),
                      ("title","requested_date","needed_date","references","lines"))
        result=self.order_values({"title":values["title"],"order_date":values["requested_date"],
            "expected_date":values["needed_date"],"references":values["references"],
            "lines":values["lines"],"note":values.get("note","")},supplier_required=False)
        result["requested_date"]=result.pop("order_date")
        result["needed_date"]=result.pop("expected_date")
        return result

    def create_requisition(self,body,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER");self.settings()
        return self.new("requisition",{**self.requisition_values(body),"status":"draft","reason":reason})

    def edit_requisition(self,row,body,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER");self._require_requisition_shape(row);self.editable(row)
        if any(x["data"].get("requisition_id")==row["id"] and x["data"]["status"]!="cancelled" for x in self.rows("order")):
            raise Conflict("需求已生成订单，请保留原申请并通过原订单或新需求办理更正。")
        return self.save(row,{**row["data"],**self.requisition_values(body),"status":"draft"},"edit",reason)

    def approve_requisition(self,row,reason):
        self.approve_actor(row)
        self._require_requisition_shape(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交采购需求审批。")
        self.validate_references(row["data"]["references"],supplier_required=False)
        return self.save(row,{**row["data"],"status":"approved","approval":self.identity(),
                              "approval_reason":reason},"approve",reason)

    @staticmethod
    def requisition_fingerprint(row):
        d=row["data"]
        return sha256(encoded([row["id"],d["title"],d["requested_date"],d["needed_date"],
                               d["references"],d["lines"]]).encode()).hexdigest()

    def quotation_values(self,body,*,exclude=None):
        values=fields(body,("requisition_id","supplier_id","quoted_date","valid_until","lines","reference"),
                      ("requisition_id","supplier_id","quoted_date","valid_until","lines","reference"))
        request=self.get(values["requisition_id"],"requisition");self._require_requisition_shape(request);r=request["data"]
        reference=text(values["reference"],"供应商报价凭据编号",maximum=120)
        for quote in self.rows("quotation"):
            if (quote["id"]!=exclude and quote["data"]["status"]!="cancelled" and
                quote["data"]["requisition_id"]==request["id"] and quote["data"]["reference"]==reference and
                quote["data"]["references"]["supplier"]["id"]==values["supplier_id"]):
                raise Conflict("该供应商的此份报价已经登记，请打开原记录修改或补充依据。")
        if r["status"]!="approved":
            raise Conflict("请先批准采购需求，再录入供应商报价。")
        quoted_date,valid_until=day(values["quoted_date"]),day(values["valid_until"])
        self.chronology(valid_until,quoted_date);self.chronology(quoted_date,r["requested_date"])
        refs=self.references({**{k:v["id"] if v else None for k,v in r["references"].items()},
                              "supplier":values["supplier_id"]},supplier_required=True)
        source={x["id"]:x for x in r["lines"]};lines=[];seen=set()
        for value in unique_lines(values["lines"]):
            value=fields(value,("id","requisition_line_id","quantity","unit_price","tax_rate"),
                         ("id","requisition_line_id","quantity","unit_price"))
            original=source.get(text(value["requisition_line_id"],"需求明细",maximum=80))
            if original is None or original["id"] in seen:
                raise Conflict("报价明细必须来自所选需求且不能重复。")
            seen.add(original["id"])
            qty=decimal(value["quantity"],scale=UNIT,positive=True)
            if qty>decimal(original["quantity"],scale=UNIT):
                raise Conflict("报价数量超过需求数量，请核对。")
            price=decimal(value["unit_price"],scale=UNIT,positive=True)
            tax=decimal(value.get("tax_rate","0"),scale=UNIT)
            if tax<ZERO or tax>100:
                raise Conflict("税额比例不能为负数或超过百分之百。")
            net=decimal(money(qty*price),positive=True)
            lines.append({**deepcopy(original),"id":value["id"],"requisition_line_id":original["id"],
                "quantity":quantity(qty),"unit_price":quantity(price),"tax_rate":quantity(tax),
                "net":money(net),"tax":money(net*tax/100)})
        return {"requisition_id":request["id"],"requisition_code":r["code"],
            "requisition_version":request["version"],"requisition_basis":self.requisition_fingerprint(request),
            "business_owner":r["business_owner"],"references":refs,"quoted_date":quoted_date,
            "valid_until":valid_until,"lines":lines,"totals":purchase_totals(lines),
            "reference":reference,"currency":"CNY"}

    def create_quotation(self,body,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER")
        request=self.readable(self.get(body.get("requisition_id"),"requisition"))
        result=self.quotation_values(body)
        return self.new("quotation",{**result,"status":"draft","reason":reason})

    def edit_quotation(self,row,body,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER");self._require_quotation_shape(row);self.editable(row)
        return self.save(row,{**row["data"],**self.quotation_values(body,exclude=row["id"]),"status":"draft"},"edit",reason)

    def validate_quotation(self,row):
        self._require_quotation_shape(row)
        request=self.get(row["data"]["requisition_id"],"requisition");self._require_requisition_shape(request)
        if request["data"]["status"]!="approved" or self.requisition_fingerprint(request)!=row["data"]["requisition_basis"]:
            raise Conflict("原采购需求已有调整，请重新核对供应商报价。")
        self.validate_references(row["data"]["references"])

    def approve_quotation(self,row,reason):
        self.approve_actor(row)
        self._require_quotation_shape(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交供应商报价审批。")
        self.validate_quotation(row)
        return self.save(row,{**row["data"],"status":"approved","approval":self.identity(),
                             "approval_reason":reason},"approve",reason)

    def award(self,row,body,reason):
        self.require("ADMIN","OPERATOR","BUSINESS_USER")
        self._require_quotation_shape(row)
        q=row["data"]
        if q["status"]!="approved":
            raise Conflict("请选择已经审批的供应商报价。")
        self.validate_quotation(row)
        values=fields(body,("order_date","expected_date","lines"),("order_date","expected_date","lines"))
        order_date=day(values["order_date"]);expected_date=day(values["expected_date"])
        self.chronology(order_date,q["quoted_date"]);self.chronology(expected_date,order_date)
        if order_date>q["valid_until"]:
            raise Conflict("报价已经超过有效日期，请补充有效报价后再下单。")
        request=self.get(q["requisition_id"],"requisition");self._require_requisition_shape(request)
        quoted={x["id"]:x for x in q["lines"]};chosen=[]
        occupied=self.purchase_demand_occupancy(request['id'])
        quote_occupied=self.purchase_quote_occupancy(row['id'])
        for line in unique_lines(values["lines"]):
            line=fields(line,("id","quantity"),("id","quantity"))
            source=quoted.get(line["id"])
            if source is None:
                raise Conflict("所选下单明细不属于此报价。")
            qty=decimal(line["quantity"],scale=UNIT,positive=True)
            if qty>decimal(source["quantity"],scale=UNIT):
                raise Conflict("下单数量超过所选报价数量。")
            req_line=source["requisition_line_id"]
            quote_occupied[source['id']]+=qty
            occupied[req_line]=occupied.get(req_line,ZERO)+qty
            net=decimal(money(qty*decimal(source["unit_price"],scale=UNIT)),positive=True)
            chosen.append({**deepcopy(source),"quantity":quantity(qty),"net":money(net),
                "tax":money(net*decimal(source["tax_rate"],scale=UNIT)/100),
                'quotation_allocations':[{'quotation_id':row['id'],'quotation_version':row['version'],'line_id':source['id'],'quantity':quantity(qty)}]})
        check_received_quantity({x["id"]:x["quantity"] for x in request["data"]["lines"]},occupied)
        check_received_quantity({x['id']:x['quantity'] for x in q['lines']},quote_occupied)
        order=self.new("order",{"status":"draft","title":request["data"]["title"],
            "order_date":order_date,"expected_date":expected_date,"references":deepcopy(q["references"]),
            "lines":chosen,"totals":purchase_totals(chosen),"currency":"CNY","reason":reason,"note":"",
            "requisition_id":request["id"],"requisition_code":request["data"]["code"],
            "quotation_id":row["id"],"quotation_code":q["code"],"quotation_version":row["version"],
            "business_owner":request["data"]["business_owner"]})
        self.save(request,{**request["data"],"last_awarded_order":order["id"]},"award",reason)
        return order

