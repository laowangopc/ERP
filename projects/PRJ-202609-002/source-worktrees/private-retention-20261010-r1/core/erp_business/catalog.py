"""Company book, existing master references, stock catalog and accounting periods."""
from copy import deepcopy
from calendar import monthrange
import re
from hashlib import sha256
from .repository import fields, text, day, timestamp, DIMENSIONS, PREFIX
from .upstream_rules import money, decimal, ZERO
from core.store import Conflict,encoded

# A configurable initial mapping, not a claim of a verified statutory chart.
DEFAULT_ACCOUNTS = [
    ("1002","银行存款","asset","bank"),
    ("1123","预付账款","asset","advance"),
    ("1405","库存商品","asset","inventory"),
    ("220201","暂估应付","liability","grni"),
    ("220202","应付账款","liability","payable"),
    ("222101","待核对进项税额","asset","input_tax"),
    ("6401","采购价差","expense","purchase_variance"),
    ("6602","管理费用","expense","expense"),
    ("6711","存货调整损益","expense","stock_adjustment"),
    ("3001","期初权益","equity","opening_equity"),
    ("6001","主营业务收入","income","revenue"),
    ("1122","应收账款","asset","receivable"),
    ("1601","固定资产","asset","fixed_asset"),
    ("1602","累计折旧","asset","depreciation"),
    ("6712","资产处置损益","expense","asset_disposal"),
    ("2211","应付职工薪酬","liability","payroll_payable"),
    ("2241","应付报销款","liability","expense_payable"),
    ("6402","销售成本","expense","cost_of_sales"),
    ("222102","待核对销项税额","liability","output_tax"),
    ("660201","职工工资费用","expense","payroll_expense"),
    ("660202","单位承担人员费用","expense","payroll_social_expense"),
    ("2242","人员代扣及单位承担待缴款","liability","payroll_deductions"),
    ("2203","预收款项","liability","customer_advance"),
]

# Optional logical purposes: no statutory code or automatic opening account.
# The company administrator supplies its approved account code before use.
OPTIONAL_ACCOUNTS=[('', '结算差额收入', 'income', 'settlement_gain'),('', '结算差额费用', 'expense', 'settlement_loss'),
    ('','员工借款及备用金应收','asset','employee_advance_receivable'),
    ('','其他员工扣款待结算','liability','payroll_other_deductions'),
    ('','损益结转权益科目','equity','profit_result'),
    ('','其他资产','asset','other_asset'),('','其他负债','liability','other_liability'),
    ('','所有者投入与分配','equity','owner_equity'),('','内部资金在途','asset','bank_transfer')]


class Catalog:
    def _require_catalog_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required=('code','name','status','created_by')
        if actual=='item':required+=('unit',)
        if actual=='account':required+=('category','purpose')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史公共主资料缺少编号、名称、状态或来源关系快照，请保留原记录并核对。')
        if data.get('status') not in {'active','inactive'}:
            raise Conflict('历史公共主资料启停状态无法确认，请保留原记录并核对。')
        if actual=='account' and data.get('category') not in {'asset','liability','equity','income','expense'}:
            raise Conflict('历史会计科目类别无法确认，请保留原记录并核对。')
        return data

    def _require_period_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'period' or any(data.get(key) is None for key in ('month','status','created_by')):
            raise Conflict('历史会计月份缺少月份、状态或创建关系快照，请保留原记录并核对。')
        if len(data['month'])!=7 or data['status'] not in {'open','closed'}:
            raise Conflict('历史会计月份状态或月份结构无法确认，请保留原记录并核对。')
        return data

    def _require_period_request_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','period_id','period_version','month','target_status','reason','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'period_request' or any(data.get(key) is None for key in required):
            raise Conflict('历史结账申请缺少月份、原月份版本、目标状态或审批关系快照，请保留原记录并核对。')
        if data['status'] not in {'pending','approved','returned','cancelled'} or data['target_status'] not in {'open','closed'} or type(data['period_version']) is not int:
            raise Conflict('历史结账申请状态或原月份版本无法确认，请保留原记录并核对。')
        if data['status']=='approved' and not isinstance(data.get('approved_by'),dict):
            raise Conflict('已批准结账申请缺少审批封存，请保留原记录并核对。')
        return data

    def initialize(self, body, reason):
        self.require("ADMIN")
        body = fields(body, ("company_name","currency","year","confirmed"), ("company_name","year","confirmed"))
        if body["confirmed"] is not True or body.get("currency","CNY") != "CNY":
            raise Conflict("请核对公司和人民币科目设置后确认。")
        if self.rows("book"):
            raise Conflict("本工作区已有账套，请维护现有设置。")
        year = body["year"]
        if type(year) is not int or not 2000 <= year <= 2100:
            raise Conflict("会计年度不正确，请重新填写。")
        accounts = {}
        for code,name,category,purpose in DEFAULT_ACCOUNTS:
            self.new("account", {"name":name,"category":category,"purpose":purpose,"status":"active"}, code=code)
            accounts[purpose] = code
        row = self.new("book", {"company_name":text(body["company_name"],"公司名称",maximum=120),
                   "currency":"CNY","accounts":accounts,"status":"active",
                   "configuration_reason":reason, "chart_confirmed_by":self.identity()})
        for month in range(1,13):
            value = f"{year}-{month:02}"
            self.new("period", {"month":value,"status":"open"}, code=value)
        return row

    def account_mapping(self, body, reason):
        self.require("ADMIN")
        book = self.settings()
        allowed = tuple(set(book['data']['accounts'])|{x[3] for x in DEFAULT_ACCOUNTS+OPTIONAL_ACCOUNTS})
        values = fields(body, allowed)
        data = deepcopy(book["data"])
        for purpose,code in values.items():
            self.account(code, purpose=purpose)
            previous=data['accounts'].get(purpose)
            if code!=previous and purpose in {"inventory","grni","input_tax","output_tax","payable","receivable","advance","customer_advance","fixed_asset","depreciation","expense_payable","payroll_payable","payroll_deductions","payroll_other_deductions","employee_advance_receivable"}:
                if previous and self.account_balance(previous):
                    raise Conflict("原控制科目仍有余额，请先由财务完成结清或专门的科目迁移。")
                if purpose=="payable" and any(decimal(self.bill_position(b)["balance"],signed=True) for b in self.rows("bill",status="posted")):
                    raise Conflict("仍有未结清应付或退款，请结清后再调整应付科目。")
                if purpose=='receivable' and any(decimal(self.sale_position(r)['balance'],signed=True) for r in self.rows('sale_delivery',status='posted')):
                    raise Conflict('仍有未结清客户应收或退款，请结清后再调整应收科目。')
                if purpose in {'payable','receivable'} and any(decimal(r['outstanding']) or decimal(r['refund_due']) for r in self.services_at('2100-12-31')
                    if r['direction']==purpose):raise Conflict('仍有未结清的服务履约往来，请处理后再调整对应科目。')
                if purpose in {'advance','customer_advance'} and any(decimal(x['advance']) for x in self.service_advances_at('2100-12-31')
                    if x['direction']==('payable' if purpose=='advance' else 'receivable')):raise Conflict('仍有未核销的原预付款或预收款，请结清后再调整科目。')
            data["accounts"][purpose] = code
        return self.save(book,data,"account_mapping",reason)

    def create_catalog(self, kind, body, reason):
        self.require("ADMIN")
        if kind not in {"item","warehouse","account","customer"}:
            raise Conflict("目录类型不正确。")
        allowed = {"code","name","status","unit","specification","location","category","purpose"}
        values = fields(body,allowed,("code","name"))
        code = text(values["code"],"编号",maximum=40)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}",code):
            raise Conflict("编号请使用字母、数字、短横线或点。")
        data = {"name":text(values["name"],"名称",maximum=120),"status":"active","reason":reason}
        if kind == "item":
            data.update(unit=text(values.get("unit"),"计量单位",maximum=20),
                        specification=text(values.get("specification",""),"规格",maximum=200,required=False))
        if kind == "warehouse":
            data["location"] = text(values.get("location",""),"仓库位置",maximum=200,required=False)
        if kind == "account":
            if not isinstance(values.get("category"),str) or values["category"] not in {"asset","liability","equity","income","expense"}:
                raise Conflict("请正确选择科目类别。")
            if not isinstance(values.get("purpose"),str) or values["purpose"] not in {x[3] for x in DEFAULT_ACCOUNTS+OPTIONAL_ACCOUNTS}|set(self.settings()['data']['accounts']):
                raise Conflict("请选择科目的业务用途。")
            expected=next((x[2] for x in DEFAULT_ACCOUNTS+OPTIONAL_ACCOUNTS if x[3]==values['purpose']),None)
            if expected and values['category']!=expected:raise Conflict('科目类别与所选业务用途不符，请按公司核准的科目口径设置。')
            data.update(category=values["category"],purpose=values["purpose"])
        return self.new(kind,data,code=code)

    def edit_catalog(self, row, body, reason):
        self.require("ADMIN")
        self._require_catalog_shape(row,row['kind'].removeprefix(PREFIX))
        values = fields(body,("name","status","location","specification"))
        data = deepcopy(row["data"])
        if "name" in values:
            data["name"] = text(values["name"],"名称",maximum=120)
        if "status" in values:
            if not isinstance(values["status"],str) or values["status"] not in {"active","inactive"}:
                raise Conflict("请选择启用或停用。")
            if row["kind"].endswith("_account") and values["status"] == "inactive":
                if data["code"] in self.settings()["data"]["accounts"].values():
                    raise Conflict("此科目仍在业务映射中，请先调整映射再停用。")
                if self.account_balance(data["code"]):
                    raise Conflict("此科目仍有账面余额，不能停用。")
            data["status"] = values["status"]
        for key in ("location","specification"):
            if key in values:
                data[key] = text(values[key],"资料说明",maximum=200,required=False)
        return self.save(row,data,"catalog_edit",reason)

    def account_balance(self,code):
        return sum((decimal(r["data"]["debit"])-decimal(r["data"]["credit"]) for r in self.rows("gl_entry")
                    if r["data"]["account"]==code),ZERO)

    def active_catalog(self, object_id, kind):
        row = self.get(object_id,kind)
        self._require_catalog_shape(row,kind)
        if row["data"]["status"] != "active":
            raise Conflict("所选品目或仓库已停用，请重新核对。")
        return row

    def validate_references(self, refs, *, supplier_required=True):
        actual = self.references({key: value["id"] if value else None for key,value in refs.items()},
                                 supplier_required=supplier_required)
        if any(actual[k] != refs[k] for k in DIMENSIONS):
            raise Conflict("关联公共资料已有更新，请重新保存草稿并提交审批。")

    def open_year(self, body, reason):
        self.require("ADMIN")
        values = fields(body,("year",),("year",))
        year = values["year"]
        if type(year) is not int or not 2000 <= year <= 2100:
            raise Conflict("会计年度不正确。")
        existing = {x["data"]["month"] for x in self.rows("period")}
        for month in range(1,13):
            name = f"{year}-{month:02}"
            if name not in existing:
                self.new("period",{"month":name,"status":"open","reason":reason},code=name)
        book = self.settings()
        return self.save(book,book["data"],"open_year",reason)

    def period_request(self, row, action, reason):
        self.require("ADMIN","OPERATOR")
        self._require_period_shape(row)
        target = "closed" if action == "close" else "open"
        if row["data"]["status"] == target:
            raise Conflict("该月份已经处于所选状态。")
        pending = [x for x in self.rows("period_request",status="pending") if x["data"]["period_id"] == row["id"]]
        if pending:
            raise Conflict("该月份已有待审批的结账或反结账申请。")
        return self.new("period_request",{"period_id":row["id"],"period_version":row["version"],"month":row["data"]["month"],
                         "target_status":target,"reason":reason,"status":"pending",
                         "business_owner":self.username})

    def approve_period(self, row, reason):
        request_data=self._require_period_request_shape(row)
        self.approve_actor(row)
        if row["data"]["status"] != "pending":
            raise Conflict("此月份申请已经处理。")
        period = self.current(row["data"]["period_id"],"period",row["data"]["period_version"])
        self._require_period_shape(period)
        closing_receipt={}
        if row["data"]["target_status"] == "closed":
            month = period["data"]["month"]
            self.period_pending(month)
            source_position=self.period_require_ready(month)
            source_receipt=self.save_period_source_receipt(source_position,reason)
            profit_close=self.profit_close_for_period(month)
            if any(p["data"]["month"]<month and p["data"]["status"]!="closed" for p in self.rows("period")):
                raise Conflict("请先完成以前月份的结账，再依次办理本月结账。")
            for kind in ("bill","payment","asset_repair_accrual","asset_repair_payment","manual_journal","return","stock_document","void_request","asset_acquisition","asset_depreciation","asset_disposal","expense_accrual","expense_settlement","sale_delivery","sale_invoice","sale_return","sale_collection","payroll_accrual","payroll_settlement"):
                if any(x["data"].get("posting_date","")[:7] == month and
                       x["data"].get("status") == "pending" for x in self.rows(kind)):
                    raise Conflict("本月还有待审批业务，请先处理后再结账。")
            if any(x['data']['month']==month for kind in ('budget','budget_adjustment') for x in self.rows(kind,status='pending')):
                raise Conflict('本月还有待审批预算或调整，请先处理后再结账。')
            if any(x['data']['posting_date'][:7]==month for kind in ('service_accrual','service_credit','obligation_cash','service_advance_apply') for x in self.rows(kind,status='pending')):
                raise Conflict('本月还有待审批的服务履约或抵减，请先处理后再结账。')
            if any(x['data']['posting_date'][:7]==month for x in self.rows('settlement_adjustment',status='pending')):
                raise Conflict('本月仍有待审批的结算差额，请先处理后再结账。')
            if any(x['data']['posting_date'][:7]==month and x['data']['status'] in {'pending','approved'} for kind in ('purchase_advance','purchase_advance_apply','payment','sale_collection','sale_advance','sale_advance_apply','payroll_settlement') for x in self.rows(kind)):
                raise Conflict('本月仍有待审批、待核销或尚未登记结果的资金申请，请先核对后再结账。')
            self.trial_balance(month + "-01", month + "-31", validate_dates=False)
            year,number=map(int,month.split("-"))
            cutoff=month+"-"+str(monthrange(year,number)[1]).zfill(2)
            closing_summary=self.summary(month+"-01",cutoff)
            reconciliation=closing_summary['metrics']
            if reconciliation.get('employee_advance_source_problems',0):raise Conflict('员工借款原往来与会计关联待核对，请先核对归还、核销日期和凭证。')
            if any(decimal(reconciliation[key],signed=True) for key in ("payable_difference","stock_difference","grni_difference","input_tax_difference","output_tax_difference","asset_cost_difference","asset_depreciation_difference","expense_payable_difference","receivable_difference","payroll_payable_difference","payroll_deductions_difference","payroll_other_deductions_difference","employee_advance_difference","service_advance_difference","customer_advance_difference")):
                raise Conflict("业务明细与总账仍有差额，请先核对应收、应付、薪资、库存和资产后再结账。")
            for card in self.rows("fixed_asset",status="active"):
                d=card["data"]
                if decimal(d['cost'])==decimal(d['residual_value']):continue
                if d["depreciation_start"]<=month:
                    history=self.depreciation_history(card["id"],as_of=cutoff)
                    from .assets import month_add
                    expected=min(month,month_add(d["depreciation_start"],d["life_months"]-1))
                    if not history or history[-1][0]["data"]["month"]<expected:
                        raise Conflict("仍有到期未计提折旧的资产，请核对并完成折旧后结账。")
            closing_receipt={'profit_close_id':profit_close['id'],'profit_close_version':profit_close['version'],
                'period_source_receipt_id':source_receipt['id'],'period_source_fingerprint':source_receipt['data']['fingerprint'],
                'profit_close_code':profit_close['data']['code'],'profit_basis_sha256':profit_close['data']['basis_sha256'],
                'ledger_sha256':sha256(encoded(closing_summary['trial_balance']).encode()).hexdigest(),
                'metrics':deepcopy(reconciliation),'balance_sheet':deepcopy(closing_summary['financial_statements']['balance_sheet']),
                'profit_loss':deepcopy(closing_summary['financial_statements']['profit_loss']),'reviewed_at':timestamp()}
        elif any(p["data"]["month"]>period["data"]["month"] and p["data"]["status"]=="closed" for p in self.rows("period")):
            raise Conflict("请从最近已结账的月份依次办理反结账。")
        self.save(period,{**period["data"],"status":row["data"]["target_status"],
                          ('last_closing_request_id' if closing_receipt else 'last_reopening_request_id'):row['id'],
                          "approval":self.identity(),"approval_reason":reason},"period_decision",reason)
        return self.save(row,{**row["data"],"status":"approved","approved_by":self.identity(),
                             **({'closing_receipt':closing_receipt,'profit_close_id':profit_close['id'],'period_source_receipt_id':source_receipt['id']} if closing_receipt else {})},
                         "approve",reason)

