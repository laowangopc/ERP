"""Domain assembly in the current application; all writes use the existing Store command."""
from copy import deepcopy
from hashlib import sha256
import json
from .repository import Repository, PREFIX, STAFF, fields, text, identifier, day
from .catalog import Catalog
from .ledger import Ledger
from .procurement import Procurement
from .stock import Stock
from .payables import Payables
from .reversals import Reversals
from .reporting import Reporting
from .sourcing import Sourcing
from .assets import FixedAssets
from .asset_repair_expenses import AssetRepairExpenses, ASSET_REPAIR_DOCUMENTS
from .expenses import Expenses
from .expense_sources import ExpenseSourceReader, EXPENSE_DOCUMENTS
from .sales import Sales, SALES_DOCUMENTS
from .sale_documents import SaleDocuments
from .receivables import Receivables,SALE_ADVANCE_DOCUMENTS
from .budgets import Budgets, BUDGET_DOCUMENTS
from .payroll import Payroll
from .payroll_sources import PayrollSourceReader, PAYROLL_DOCUMENTS
from .services import Services
from .service_sources import ServiceSourceReader, SERVICE_DOCUMENTS
from .obligation_cash import ObligationCash
from .purchase_changes import PurchaseChanges
from .purchase_advances import PurchaseAdvances,PURCHASE_ADVANCE_DOCUMENTS
from .settlements import Settlements
from .financial_costs import FinancialCosts
from .financial_reports import FinancialReports
from .profit_closing import ProfitClosing
from .period_sources import PeriodSources,PeriodSourceReader
from .cash_sources import CashSourceReader,CASH_DOCUMENTS
from .bank_reconciliation import BankReconciliation
from .native_cash import NativeCash
from core.employee_advance_clearance import EmployeeAdvanceClearance,KIND as EMPLOYEE_ADVANCE_CLEARANCE
from core.employee_advance_payroll_offset import EmployeeAdvancePayrollOffset,KIND as EMPLOYEE_ADVANCE_PAYROLL_OFFSET
from core.employee_advance_legacy_adoption import EmployeeAdvanceLegacyAdoption,KIND as EMPLOYEE_ADVANCE_LEGACY_ADOPTION
from core.social_payroll import SocialPayroll, SOCIAL_DOCUMENTS
from .obligation_conclusions import ObligationConclusions
from core.store import Conflict, Missing, encoded

ASSET_DOCUMENTS={"asset_acquisition","asset_depreciation","asset_operation","asset_disposal"}
DOCUMENTS={"requisition","quotation","order","order_change","receipt","bill","bill_correction","payment","return","manual_journal","stock_document","stock_correction","void_request","period_request","settlement_adjustment","profit_close","period_source_review","obligation_conclusion",EMPLOYEE_ADVANCE_CLEARANCE,EMPLOYEE_ADVANCE_PAYROLL_OFFSET,EMPLOYEE_ADVANCE_LEGACY_ADOPTION}|SOCIAL_DOCUMENTS|ASSET_DOCUMENTS|ASSET_REPAIR_DOCUMENTS|EXPENSE_DOCUMENTS|SALES_DOCUMENTS|BUDGET_DOCUMENTS|PAYROLL_DOCUMENTS|SERVICE_DOCUMENTS|PURCHASE_ADVANCE_DOCUMENTS|SALE_ADVANCE_DOCUMENTS|CASH_DOCUMENTS
CATALOGS={"item","warehouse","account","customer"}


class BusinessUnit(SocialPayroll,EmployeeAdvanceLegacyAdoption,EmployeeAdvancePayrollOffset,EmployeeAdvanceClearance,ObligationConclusions, NativeCash, BankReconciliation, Reporting, FinancialReports, FinancialCosts, ProfitClosing, PeriodSources, Settlements, PurchaseAdvances, PurchaseChanges, ObligationCash, AssetRepairExpenses, Services, Payroll, Budgets, Receivables, SaleDocuments, Sales, Expenses, FixedAssets, Sourcing, Procurement, Payables, Stock, Reversals, Ledger, Catalog, Repository):
    def __init__(self,store,db,actor,*,asset_service=None,finance_service=None):
        super().__init__(store,db,actor)
        self.asset_service=asset_service
        self.finance_service=finance_service
        self.expense_sources=ExpenseSourceReader(finance_service) if finance_service else None
        self.payroll_sources=PayrollSourceReader(finance_service.people) if finance_service else None

    def edit(self,row,body,reason):
        kind=row["kind"].removeprefix(PREFIX)
        self._require_reversal_source_shape(row,kind)
        if kind=='social_rule':
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.social_rule_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind=='social_enrollment':
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.social_enrollment_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind=='social_contribution':
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self._contribution_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind=='social_settlement':
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.social_settlement_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind=='obligation_conclusion':
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.conclusion_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind in CASH_DOCUMENTS:
            self.require('ADMIN','OPERATOR');self.editable(row)
            if row['data'].get('employee_advance_request_id') or row['data'].get('employee_advance_return_of'):
                self.advance_authority('operator')
                if body.get('employee_advance_request_id')!=row['data'].get('employee_advance_request_id') or body.get('employee_advance_return_of')!=row['data'].get('employee_advance_return_of'):raise Conflict('原员工资金关联保留，请取消错误草稿后另建对应办理。')
            if row['data'].get('private_originals_policy')=='payroll_admin':self.require('ADMIN')
            values=self.native_cash_values(kind,body,exclude=row['id'])
            return self.save(row,{**row['data'],**values,'status':'draft'},'edit',reason)
        if kind==EMPLOYEE_ADVANCE_CLEARANCE:
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.clearance_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind==EMPLOYEE_ADVANCE_PAYROLL_OFFSET:
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.payroll_offset_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind==EMPLOYEE_ADVANCE_LEGACY_ADOPTION:
            self.require('ADMIN','OPERATOR');self.editable(row)
            return self.save(row,{**row['data'],**self.legacy_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind in BUDGET_DOCUMENTS:return self.edit_budget_document(row,body,reason)
        if kind=='period_source_review':return self.edit_period_source_review(row,body,reason)
        if kind=="requisition":
            return self.edit_requisition(row,body,reason)
        if kind=="quotation":
            return self.edit_quotation(row,body,reason)
        if kind=="order":
            return self.edit_order(row,body,reason)
        if kind=='order_change':return self.edit_order_change(row,body,reason)
        if kind=="bill":
            return self.edit_bill(row,body,reason)
        if kind=="bill_correction":
            return self.edit_bill_correction(row,body,reason)
        if kind=="stock_correction":
            return self.edit_stock_correction(row,body,reason)
        if kind=="payment":
            return self.edit_payment(row,body,reason)
        if kind=="asset_repair_accrual":
            return self.edit_asset_repair_accrual(row,body,reason)
        if kind=="asset_repair_payment":
            return self.edit_asset_repair_payment(row,body,reason)
        if kind=="sale_quotation":
            return self.edit_sale_quotation(row,body,reason)
        if kind=="sale_order":
            return self.edit_sale_order(row,body,reason)
        if kind=="sale_order_change":
            return self.edit_sale_order_change(row,body,reason)
        if kind=='sale_advance':
            self.require('ADMIN','OPERATOR');self.editable(row);return self.save(row,{**row['data'],**self.sale_advance_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind=='sale_advance_apply':
            self.require('ADMIN','OPERATOR');self.editable(row);return self.save(row,{**row['data'],**self.sale_advance_apply_values(body,exclude=row['id']),'status':'draft'},'edit',reason)
        if kind in CATALOGS:
            return self.edit_catalog(row,body,reason)
        self.require("ADMIN","OPERATOR");self.editable(row)
        if kind=="return":
            values=self.return_values(body,exclude=row["id"])
        elif kind=="stock_document":
            values=self.stock_document_values(body,exclude=row["id"])
        elif kind=="manual_journal":
            values=self.manual_journal_values(body)
        elif kind=='profit_close':values=self.profit_close_values(body,exclude=row['id'])
        elif kind=="asset_acquisition":
            values=self.acquisition_values(body,exclude=row["id"])
        elif kind=="asset_depreciation":
            values=self.depreciation_values(body,exclude=row["id"])
        elif kind=="asset_operation":
            values=self.asset_operation_values(body)
        elif kind=="asset_disposal":
            values=self.disposal_values(body,exclude=row["id"])
        elif kind=="expense_accrual":
            values=self.expense_accrual_values(body,exclude=row["id"])
        elif kind=="expense_settlement":
            values=self.expense_settlement_values(body,exclude=row["id"])
        elif kind=='payroll_accrual':values=self.payroll_accrual_values(body,exclude=row['id'])
        elif kind=='payroll_settlement':values=self.payroll_settlement_values(body,exclude=row['id'])
        elif kind=='service_accrual':values=self.service_accrual_values(body,exclude=row['id'])
        elif kind=='asset_repair_accrual':values=self.asset_repair_accrual_values(body,exclude=row['id'])
        elif kind=='asset_repair_payment':values=self.asset_repair_payment_values(body,exclude=row['id'])
        elif kind=='service_credit':values=self.service_credit_values(body,exclude=row['id'])
        elif kind=='obligation_cash':values=self.obligation_cash_values(body,exclude=row['id'])
        elif kind=='service_advance_apply':values=self.service_advance_apply_values(body,exclude=row['id'])
        elif kind=='purchase_advance':values=self.purchase_advance_values(body,exclude=row['id'])
        elif kind=='purchase_advance_apply':values=self.purchase_advance_apply_values(body,exclude=row['id'])
        elif kind=='settlement_adjustment':values=self.settlement_values(body,exclude=row['id'])
        elif kind=="sale_delivery":values=self.sale_delivery_values(body,exclude=row['id'])
        elif kind=="sale_invoice":values=self.sale_invoice_values(body,exclude=row['id'])
        elif kind=="sale_return":values=self.sale_return_values(body,exclude=row['id'])
        elif kind=="sale_collection":values=self.sale_collection_values(body,exclude=row['id'])
        else:
            raise Conflict("此记录不能直接修改，请办理更正。")
        return self.save(row,{**row["data"],**values,"status":"draft"},"edit",reason)

    def approve(self,row,reason):
        kind=row["kind"].removeprefix(PREFIX)
        self._require_reversal_source_shape(row,kind)
        if kind=='social_rule':return self.approve_social_rule(row,reason)
        if kind=='social_enrollment':return self.approve_social_enrollment(row,reason)
        if kind=='social_contribution':return self.approve_social_contribution(row,reason)
        if kind=='social_settlement':return self.approve_social_settlement(row,reason)
        handler={"requisition":self.approve_requisition,"quotation":self.approve_quotation,
                 "order":self.approve_order,"bill":self.approve_bill,"bill_correction":self.approve_bill_correction,"stock_correction":self.approve_stock_correction,"payment":self.approve_payment,
                 "return":self.approve_return,"manual_journal":self.approve_manual,
                 "stock_document":self.approve_stock_document,
                 "asset_acquisition":self.approve_acquisition,"asset_depreciation":self.approve_depreciation,
                 "asset_operation":self.approve_asset_operation,"asset_disposal":self.approve_asset_disposal,
                 "expense_accrual":self.approve_expense_accrual,"expense_settlement":self.approve_expense_settlement,
                 "sale_quotation":self.approve_sale_quotation,"sale_order":self.approve_sale_order,"sale_order_change":self.approve_sale_order_change,"sale_delivery":self.approve_sale_delivery,
                 "sale_invoice":self.approve_sale_invoice,"sale_return":self.approve_sale_return,"sale_collection":self.approve_sale_collection,
                 "void_request":self.approve_void,"period_request":self.approve_period}.get(kind)
        if kind==EMPLOYEE_ADVANCE_CLEARANCE:handler=self.approve_employee_advance_clearance
        if kind==EMPLOYEE_ADVANCE_PAYROLL_OFFSET:handler=self.approve_employee_advance_payroll_offset
        if kind==EMPLOYEE_ADVANCE_LEGACY_ADOPTION:handler=self.approve_employee_advance_legacy_adoption
        if kind in CASH_DOCUMENTS:handler=self.approve_native_cash
        if kind in BUDGET_DOCUMENTS:handler=self.approve_budget_document
        if kind=='payroll_accrual':handler=self.approve_payroll_accrual
        if kind=='payroll_settlement':handler=self.approve_payroll_settlement
        if kind=='service_accrual':handler=self.approve_service_accrual
        if kind=='asset_repair_accrual':handler=self.approve_asset_repair_accrual
        if kind=='asset_repair_payment':handler=self.approve_asset_repair_payment
        if kind=='service_credit':handler=self.approve_service_credit
        if kind=='obligation_cash':handler=self.approve_obligation_cash
        if kind=='service_advance_apply':handler=self.approve_service_advance_apply
        if kind=='order_change':handler=self.approve_order_change
        if kind=='purchase_advance':handler=self.approve_purchase_advance
        if kind=='purchase_advance_apply':handler=self.approve_purchase_advance_apply
        if kind=='settlement_adjustment':handler=self.approve_settlement_adjustment
        if kind=='sale_advance':handler=self.approve_sale_advance
        if kind=='sale_advance_apply':handler=self.approve_sale_advance_apply
        if kind=='profit_close':handler=self.approve_profit_close
        if kind=='obligation_conclusion':handler=self.approve_obligation_conclusion
        if kind=='period_source_review':handler=self.approve_period_source_review
        if handler is None:
            raise Conflict("此记录没有待审批事项。")
        return handler(row,reason)

    def action(self,operation,kind,target,values,reason):
        if operation in {"submit","approve","return","withdraw","cancel","close","reopen","close_period","reopen_period"}:
            fields(values,())
        if target is not None:
            self.readable(target)
            if kind in SALES_DOCUMENTS|SALE_ADVANCE_DOCUMENTS:
                self._require_sales_document_shape(target,kind)
        advance_target=self.get(target['data']['target_id']) if target is not None and kind=='void_request' else target
        if values.get('employee_advance_request_id') or values.get('employee_advance_return_of') or advance_target is not None and (advance_target['data'].get('employee_advance_request_id') or advance_target['data'].get('employee_advance_return_of')):
            self.advance_authority('reviewer' if operation in {'approve','return','reject'} else 'operator')
            if operation=='edit' and target is not None and (values.get('employee_advance_request_id')!=target['data'].get('employee_advance_request_id') or values.get('employee_advance_return_of')!=target['data'].get('employee_advance_return_of')):raise Conflict('原员工资金关联保留，请取消错误草稿后另建对应办理。')
        if operation=="create":
            if kind=='social_rule':return self.create_social_rule(values,reason)
            if kind=='social_enrollment':return self.create_social_enrollment(values,reason)
            if kind=='social_contribution':return self.create_social_contribution(values,reason)
            if kind=='social_settlement':return self.create_social_settlement(values,reason)
            if kind=='obligation_conclusion':return self.create_obligation_conclusion(values,reason)
            if kind in CASH_DOCUMENTS:return self.create_native_cash(kind,values,reason)
            if kind==EMPLOYEE_ADVANCE_CLEARANCE:return self.create_employee_advance_clearance(values,reason)
            if kind==EMPLOYEE_ADVANCE_PAYROLL_OFFSET:return self.create_employee_advance_payroll_offset(values,reason)
            if kind==EMPLOYEE_ADVANCE_LEGACY_ADOPTION:return self.create_employee_advance_legacy_adoption(values,reason)
            if kind in CATALOGS:
                return self.create_catalog(kind,values,reason)
            handler={"requisition":self.create_requisition,"quotation":self.create_quotation,
                     "order":self.create_order,"receipt":self.create_receipt,"bill":self.create_bill,
                     "bill_correction":self.create_bill_correction,"stock_correction":self.create_stock_correction,
                     "payment":self.create_payment,"return":self.create_return,
                     "asset_repair_accrual":self.create_asset_repair_accrual,
                     "asset_repair_payment":self.create_asset_repair_payment,
                     "manual_journal":self.manual_journal,"stock_document":self.create_stock_document,
                     "asset_acquisition":self.create_acquisition,"asset_depreciation":self.create_depreciation,
                     "asset_operation":self.create_asset_operation,"asset_disposal":self.create_asset_disposal,
                     "expense_accrual":self.create_expense_accrual,"expense_settlement":self.create_expense_settlement,
                      "sale_quotation":self.create_sale_quotation,"sale_order":self.create_sale_order,"sale_order_change":self.create_sale_order_change,"sale_delivery":self.create_sale_delivery,
                     "sale_invoice":self.create_sale_invoice,"sale_return":self.create_sale_return,"sale_collection":self.create_sale_collection,
                     "book":self.initialize}.get(kind)
            if kind=='budget':handler=self.create_budget
            if kind=='budget_adjustment':handler=self.create_budget_adjustment
            if kind=='payroll_accrual':handler=self.create_payroll_accrual
            if kind=='payroll_settlement':handler=self.create_payroll_settlement
            if kind=='service_accrual':handler=self.create_service_accrual
            if kind=='asset_repair_accrual':handler=self.create_asset_repair_accrual
            if kind=='asset_repair_payment':handler=self.create_asset_repair_payment
            if kind=='service_credit':handler=self.create_service_credit
            if kind=='obligation_cash':handler=self.create_obligation_cash
            if kind=='service_advance_apply':handler=self.create_service_advance_apply
            if kind=='order_change':handler=self.create_order_change
            if kind=='purchase_advance':handler=self.create_purchase_advance
            if kind=='purchase_advance_apply':handler=self.create_purchase_advance_apply
            if kind=='settlement_adjustment':handler=self.create_settlement_adjustment
            if kind=='sale_advance':handler=self.create_sale_advance
            if kind=='sale_advance_apply':handler=self.create_sale_advance_apply
            if kind=='profit_close':handler=self.create_profit_close
            if kind=='period_source_review':handler=self.create_period_source_review
            if handler is None:
                raise Conflict("此类型不能从新建入口登记。")
            return handler(values,reason)
        if operation=="open_year":
            return self.open_year(values,reason)
        if operation=="account_mapping":
            return self.account_mapping(values,reason)
        if operation=="report":
            return self.save_report(values,reason)
        if operation=="edit":
            return self.edit(target,values,reason)
        if operation=="submit":
            return self.submit(target,reason)
        if operation=="withdraw":
            return self.withdraw(target,reason)
        if operation=="approve":
            return self.approve(target,reason)
        if operation=="return":
            if kind in {"void_request","period_request"}:
                return self.reject_request(target,reason)
            return self.return_for_changes(target,reason)
        if operation=="cancel":
            return self.cancel_draft(target,reason)
        if operation=="register" and kind=="payment":
            return self.register_payment(target,values,reason)
        if operation=="register" and kind=="sale_collection":return self.register_sale_collection(target,values,reason)
        if operation=='register' and kind=='sale_advance':return self.register_sale_advance(target,values,reason)
        if operation=='register' and kind=='payroll_settlement':return self.register_payroll_settlement(target,values,reason)
        if operation=='register' and kind=='purchase_advance':return self.register_purchase_advance(target,values,reason)
        if operation=='register' and kind=='asset_repair_payment':return self.register_asset_repair_payment(target,values,reason)
        if operation=="award" and kind=="quotation":
            return self.award(target,values,reason)
        if operation=="award" and kind=="sale_quotation":
            return self.award_sale_quotation(target,values,reason)
        if operation=="close" and kind=="order":
            return self.close_order(target,reason)
        if operation=="reopen" and kind=="order":
            return self.reopen_order(target,reason)
        if operation=="close" and kind=="sale_order":return self.close_sale_order(target,reason)
        if operation=="reopen" and kind=="sale_order":return self.reopen_sale_order(target,reason)
        if operation=="request_void":
            return self.request_void(target,values,reason)
        if operation in {"close_period","reopen_period"} and kind=="period":
            return self.period_request(target,"close" if operation=="close_period" else "open",reason)
        raise Conflict("办理入口不正确，请刷新记录后重试。")

    def actions_for(self,row):
        d=row["data"];kind=row["kind"].removeprefix(PREFIX);result=[]
        creator=d["created_by"]["username"]
        can_prepare=bool(self.roles & {"ADMIN","OPERATOR"} or
                         kind in {"requisition","quotation","order","order_change","sale_quotation","sale_order","sale_order_change"} and "BUSINESS_USER" in self.roles)
        editable=d.get("status") in {"draft","returned"} and (creator==self.username or "ADMIN" in self.roles)
        if d.get("status")=="pending" and (creator==self.username or "ADMIN" in self.roles):
            result.append("withdraw")
        if can_prepare and editable and kind in DOCUMENTS:
            result.extend(["edit","submit","cancel"])
        can_review='REVIEWER' in self.roles and self.username not in {
            creator,d.get('submitted_by',{}).get('username'),d.get('business_owner'),*d.get('business_participants',[]),*d.get('fact_editors',[])}
        if can_review and d.get('status')=='pending':
            result.extend(["approve","return"])
        if self.roles & {"ADMIN","OPERATOR"}:
            if kind=="order" and d.get("status")=="approved":
                result.extend(["receive","close","request_void"])
            if kind=="order" and d.get("status")=="closed":
                result.extend(["reopen","request_void"])
            if kind=='sale_order' and d.get('status')=='approved':result.extend(['deliver','close','request_void'])
            if kind=='sale_order' and d.get('status')=='closed':result.extend(['reopen','request_void'])
            if kind in {"payment","asset_repair_payment","sale_collection","sale_advance","payroll_settlement","purchase_advance"} and d.get("status")=="approved":
                if (d.get("approval") or {}).get("username")!=self.username:
                    result.append("register")
            if kind in ({"receipt","bill","payment","return","manual_journal","stock_document","asset_acquisition","asset_depreciation","asset_disposal","asset_repair_accrual","expense_accrual","expense_settlement",EMPLOYEE_ADVANCE_CLEARANCE,EMPLOYEE_ADVANCE_PAYROLL_OFFSET,EMPLOYEE_ADVANCE_LEGACY_ADOPTION}|SOCIAL_DOCUMENTS) and d.get("status")=="posted":
                result.append("request_void")
            if kind in SALES_DOCUMENTS-{'sale_order'} and d.get('status')=='posted':result.append('request_void')
            if kind in PAYROLL_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind in SERVICE_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind in ASSET_REPAIR_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind in PURCHASE_ADVANCE_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind in SALE_ADVANCE_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind=='settlement_adjustment' and d.get('status')=='posted':result.append('request_void')
            if kind=='profit_close' and d.get('status')=='posted':result.append('request_void')
            if kind in CASH_DOCUMENTS and d.get('status')=='posted':result.append('request_void')
            if kind=='obligation_conclusion' and d.get('status')=='approved':result.append('request_void')
            if kind=='period_source_review' and d.get('status')=='approved':result.append('request_void')
            if kind=="period":
                result.append("close_period" if d["status"]=="open" else "reopen_period")
        if can_review and kind in {'payment','asset_repair_payment','sale_collection','payroll_settlement','purchase_advance'} and d.get('status')=='approved':result.append('return')
        if kind=='payroll_settlement' and 'ADMIN' not in self.roles:
            result=[x for x in result if x not in {'approve','return'}]
        if d.get('private_originals_policy')=='payroll_admin' and 'ADMIN' not in self.roles:
            result=[x for x in result if x not in {'edit','submit','approve','return'}]
        if kind in CATALOGS and "ADMIN" in self.roles:
            result.append("edit")
        if kind=='sale_quotation' and d.get('status')=='approved' and self.roles & {"ADMIN","OPERATOR","BUSINESS_USER"}:
            result.append('award')
        if kind=="quotation" and d["status"]=="approved" and self.roles & {"ADMIN","OPERATOR","BUSINESS_USER"}:
            result.append("award")
        return self.advance_actions(row,result)

    def listing(self,kind,*,q="",status="",before=None,limit=50):
        if kind not in DOCUMENTS|CATALOGS|{"period","journal","report","fixed_asset","budget_usage","expense_commitment"}:
            raise Conflict("列表类型不正确。")
        staff=bool(self.roles & STAFF)
        if not staff and kind not in {"requisition","quotation","order","order_change","sale_order_change","receipt","item","warehouse","sale_quotation","sale_order","sale_delivery","sale_advance","sale_advance_apply"}:
            raise Conflict("请由财务或审批人员查看此业务列表。")
        sql="SELECT * FROM records WHERE kind=? AND json_extract(data,'$.tenant_id')=?"
        args=[PREFIX+kind,self.tenant]
        if not staff and kind in DOCUMENTS:
            sql+=" AND json_extract(data,'$.business_owner')=?";args.append(self.username)
        if status:
            sql+=" AND json_extract(data,'$.status')=?";args.append(status)
        if q.strip():
            sql+=" AND instr(lower(coalesce(json_extract(data,'$.code'),'')||' '||coalesce(json_extract(data,'$.title'),'')||' '||coalesce(json_extract(data,'$.name'),'')||' '||coalesce(json_extract(data,'$.customer.name'),'')||' '||coalesce(json_extract(data,'$.invoice_number'),'')),lower(?))>0"
            args.append(q.strip())
        if before:
            cursor=self.db.execute("SELECT rowid FROM records WHERE id=? AND kind=? AND json_extract(data,'$.tenant_id')=?",
                                   (identifier(before),PREFIX+kind,self.tenant)).fetchone()
            if cursor is None:
                raise Missing("列表位置已改变，请回到首页重新查询。")
            sql+=" AND rowid<?";args.append(cursor["rowid"])
        rows=[self.store.row(x) for x in self.db.execute(sql+" ORDER BY rowid DESC LIMIT ?",[*args,limit+1])]
        return {"items":[{**x,"actions":self.actions_for(x)} for x in rows[:limit]],
                "next":rows[limit-1]["id"] if len(rows)>limit else None}

    def detail(self,object_id):
        row=self.get(object_id);self.readable(row)
        result={"record":row,"actions":self.actions_for(row),"related":[],"history":[]}
        if row["kind"].removeprefix(PREFIX) in DOCUMENTS:
            from core.record_evidence import RecordEvidence
            if (row['kind'].removeprefix(PREFIX) in PAYROLL_DOCUMENTS or row['data'].get('private_originals_policy')=='payroll_admin') and 'ADMIN' not in self.roles:
                result['originals']=[];result['private_originals']=True
            else:result["originals"]=RecordEvidence(self.store,row["kind"],None).metadata(row,self.db)
        for revision in self.rows("revision"):
            if revision["data"]["subject_id"]==row["id"]:
                result["history"].append(revision)
        related_ids={row["id"]}
        parents={row["data"].get(k) for k in ("requisition_id","quotation_id","order_id","source_id","target_id","journal_id","asset_id","asset_card_id","acquisition_id","disposal_id","accrual_id","budget_id","cause_id","last_adjustment_id","cash_id","last_change_id","prior_change_id","order_change_id","new_quotation_id","advance_id","bill_id","budget_commitment_id","profit_close_id","last_closing_request_id","last_reopening_request_id","period_id","period_source_receipt_id","target_document_id","linked_journal_id","refund_of","correction_of","correction_request_id","replacement_id","reversal_journal_id")}
        parents.update(x.get("asset_id") for x in row["data"].get("lines",[]))
        parents.update(x.get("receipt_id") for x in row["data"].get("lines",[]))
        parents.update(x.get("bill_id") for x in row["data"].get("lines",[]))
        parents.update(x.get("bill_id") for x in row["data"].get("allocations",[]))
        parents.update(x.get('delivery_id') for x in row['data'].get('lines',[]))
        parents.update(x.get('invoice_id') for x in row['data'].get('lines',[]))
        parents.update(x.get('delivery_id') for x in row['data'].get('allocations',[]))
        parents.update(x.get('refund_of') for x in row['data'].get('allocations',[]))
        parents.update(x.get(k) for x in row['data'].get('applications',[]) for k in ('accrual_id','application_id','bill_id'))
        parents.update(p['quotation_id'] for x in row['data'].get('lines',[]) for p in x.get('quotation_allocations',[]))
        if row['kind']==PREFIX+'obligation_conclusion':parents.update(row['data']['document_ids'])
        if row['kind']==PREFIX+'profit_close':
            parents.update(row['data']['source_ids']);parents.update(row['data']['source_journal_ids'])
        if row['kind'] in {PREFIX+'period_source_review',PREFIX+'period_source_receipt'}:
            parents.update(row['data']['document_ids']);parents.update(row['data'].get('review_ids',[]))
        for parent_id in parents-{None}:
            parent=self.get(parent_id)
            if self.can_read(parent) and parent["id"] not in related_ids:
                result["related"].append(parent);related_ids.add(parent["id"])
        for kind in DOCUMENTS|{"journal","stock_move","fixed_asset","budget_usage","expense_commitment"}:
            for linked in self.rows(kind):
                d=linked["data"]
                identifiers={d.get("order_id"),d.get("source_id"),d.get("target_id"),d.get('budget_id'),d.get('cause_id'),d.get('correction_of'),d.get('correction_request_id'),d.get('replacement_id'),d.get('reversal_journal_id'),
                             d.get("journal_id"),d.get("period_id"),d.get("requisition_id"),d.get("quotation_id"),d.get("asset_id"),d.get("asset_card_id"),d.get("acquisition_id"),d.get("disposal_id"),d.get("accrual_id"),d.get("cash_id"),d.get("last_change_id"),d.get("prior_change_id"),d.get("order_change_id"),d.get("new_quotation_id"),d.get("advance_id"),d.get("bill_id"),d.get("budget_commitment_id")}
                identifiers.update(x.get("asset_id") for x in d.get("lines",[]) if isinstance(x,dict))
                identifiers.add(d.get('profit_close_id'))
                if kind=='obligation_conclusion':identifiers.update(d['document_ids'])
                if kind=='profit_close':identifiers.update(d['source_ids']);identifiers.update(d['source_journal_ids'])
                identifiers.update(d.get(k) for k in ('target_document_id','linked_journal_id','refund_of'))
                identifiers.add(d.get('period_source_receipt_id'))
                if kind in {'period_source_review','period_source_receipt'}:identifiers.update(d['document_ids']);identifiers.update(d.get('review_ids',[]))
                identifiers.update(x.get("receipt_id") for x in d.get("lines",[]) if isinstance(x,dict))
                identifiers.update(x.get("bill_id") for x in d.get("lines",[]) if isinstance(x,dict))
                identifiers.update(x.get("bill_id") for x in d.get("allocations",[]) if isinstance(x,dict))
                identifiers.update(x.get('delivery_id') for x in d.get('lines',[]))
                identifiers.update(x.get('invoice_id') for x in d.get('lines',[]))
                identifiers.update(x.get('delivery_id') for x in d.get('allocations',[]))
                identifiers.update(x.get('refund_of') for x in d.get('allocations',[]))
                identifiers.add(d.get('quotation_id'))
                identifiers.update(x.get(k) for x in d.get('applications',[]) for k in ('accrual_id','application_id','bill_id'))
                identifiers.update(p['quotation_id'] for x in d.get('lines',[]) for p in x.get('quotation_allocations',[]))
                if row["id"] in identifiers and self.can_read(linked) and linked["id"] not in related_ids:
                    result["related"].append(linked)
                    related_ids.add(linked["id"])
        if row["kind"]==PREFIX+"bill":
            result["balance"]=self.bill_position(row)
        if row["kind"]==PREFIX+"order":
            from .upstream_rules import quantity
            result["received"]={k:quantity(v) for k,v in self.received(row["id"]).items()}
            used,activity=self.purchase_change_activity(row['id'])
            result['change_constraints']={'has_activity':activity,'lines':{k:{'protected':v['ever'],'minimum':quantity(v['quantity'])} for k,v in used.items()}}
            if self.roles&STAFF:
                from .upstream_rules import decimal,money,ZERO
                used_cash=self.purchase_order_cash_used(row['id'])
                result['purchase_cash_position']={'used_and_reserved':money(used_cash),'available':money(max(decimal(row['data']['totals']['total'])-used_cash,ZERO))}
                try:
                    result['purchase_budget_preview']=self.purchase_budget_preview(row)
                except Conflict as error:
                    # Historical orders remain readable even when their
                    # source data is incomplete; the preflight surfaces the
                    # diagnostic instead of making the detail page unusable.
                    result['purchase_budget_preview']={'order_id':row['id'],'order_code':row['data'].get('code',''),
                        'order_version':row.get('version'),'month':row['data'].get('order_date','')[:7],
                        'decision':'error','problem_count':1,'problems':[str(error)],'plans':[],'sources':[],
                        'basis':'采购预算预检无法重建完整来源；请保留原单并在采购来源完整性审计中核对。'}
        if row['kind']==PREFIX+'sale_order':
            from .upstream_rules import quantity
            result['fulfilled']={k:quantity(v['quantity']) for k,v in self.sale_fulfilled(row['id']).items()}
        if row['kind']==PREFIX+'sale_delivery':result['receivable']=self.sale_position(row)
        if row['kind']==PREFIX+'sale_advance' and row['data'].get('status')=='posted' and row['data'].get('direction')=='receive':
            result['sale_advance_position']=self.sale_advance_position(row)
        if row['kind']==PREFIX+'service_accrual' and row['data']['status']=='posted':
            result['service_positions']=self.service_line_positions(row)
            # Keep the approved non-cash settlement as an explicit, source-
            # bound sidecar.  Native cash remaining and the original
            # obligation stay authoritative for payment/contract facts.
            result['service_settlement_sidecars']=self.settlement_sidecars(row['id'])
        if row['kind']==PREFIX+'obligation_cash' and row['data']['status']=='posted' and not self.cash_refund(row):
            result['cash_position']=self.obligation_cash_position(row)
        if row['kind']==PREFIX+'purchase_advance' and row['data']['status']=='posted' and row['data']['direction']=='pay':
            result['purchase_advance_position']=self.purchase_advance_position(row)
        if row['kind']==PREFIX+'payroll_accrual' and row['data']['status']=='posted':
            data=row['data'];salary=self.payroll_paid(row['id'],'salary');withheld=self.payroll_paid(row['id'],'withheld')
            from .upstream_rules import decimal,money
            result['payroll_balance']={'salary_due':data['net'],'salary_paid':money(salary),'salary_outstanding':money(decimal(data['net'])-salary),
                'withheld_due':data['withheld_due'],'withheld_paid':money(withheld),'withheld_outstanding':money(decimal(data['withheld_due'])-withheld)}
        if row['kind']==PREFIX+'budget':result['budget_position']=self.budget_position(row)
        if row['kind']==PREFIX+'budget_usage':result['budget_usage']=deepcopy(row['data']['snapshot'])
        if row['kind']==PREFIX+'stock_move':
            product=self.get(row['data']['item_id'],'item')['data'];warehouse=self.get(row['data']['warehouse_id'],'warehouse')['data']
            result['stock_movement']={'item_code':product['code'],'item_name':product['name'],'unit':product['unit'],'warehouse':warehouse['name']}
        if row["kind"]==PREFIX+"fixed_asset":
            _,_,native=self.native_asset(row)
            result["native_asset"]={"id":native["id"],"version":native["version"],
                "data":{k:deepcopy(native["data"].get(k)) for k in ("code","title","status","location","serial","condition","asset_history","disposal","repair","employee_id","office_custodian")}}
        return result


class BusinessService:
    def __init__(self,store,*,asset_service=None,finance_service=None):
        self.store,self.asset_service,self.finance_service=store,asset_service,finance_service
        self.expense_sources=ExpenseSourceReader(finance_service) if finance_service else None
        self.payroll_sources=PayrollSourceReader(finance_service.people) if finance_service else None
        self.service_sources=ServiceSourceReader(finance_service) if finance_service else None
        self.period_sources=PeriodSourceReader(store,finance_service)
        self.cash_sources=CashSourceReader(finance_service,store.mode)

    def unit(self,db,actor):
        return BusinessUnit(self.store,db,actor,asset_service=self.asset_service,finance_service=self.finance_service)

    def execute(self,operation,kind,object_id,body,actor,*,guard):
        reason=text(body.reason,"办理原因",maximum=1000)
        payload=body.model_dump(mode="json")
        signature=["erp-business/1",operation,kind,object_id,payload]
        if kind in EXPENSE_DOCUMENTS|PAYROLL_DOCUMENTS|{EMPLOYEE_ADVANCE_PAYROLL_OFFSET}|SOCIAL_DOCUMENTS|SERVICE_DOCUMENTS|CASH_DOCUMENTS|{'settlement_adjustment','void_request','bill_correction','stock_correction','profit_close','period_source_review','period_request','obligation_conclusion'} or operation=='report':
            with self.store.connect() as db:
                cached=db.execute('SELECT 1 FROM commands WHERE key=?',(body.key,)).fetchone()
            if cached:
                # Replaying a completed command does not require the former
                # source version to remain current. command() still rechecks
                # current authority, fingerprint and current result scope.
                def missing_cached(unit,db):
                    raise Conflict('原办理结果已改变，请核对原记录。')
                return self.command(body.key,signature,actor,missing_cached,guard=guard)
        cash_snapshot=None
        if kind in CASH_DOCUMENTS and operation in {'create','edit','submit','approve','withdraw','return'} or kind=='void_request' and operation=='approve':
            who=actor() if callable(actor) else actor;cash_source=None;cash_document=None
            correction=operation in {'withdraw','return'} or kind=='void_request'
            if kind in CASH_DOCUMENTS and operation in {'create','edit'}:cash_source=payload['fields'].get('source_id')
            else:
                with self.store.readonly() as db:
                    unit=self.unit(db,who);previous=unit.current(object_id,kind,body.version);unit.readable(previous)
                    if kind=='void_request':previous=unit.get(previous['data']['target_id']);unit.readable(previous)
                    if previous['kind'].removeprefix(PREFIX) in CASH_DOCUMENTS:cash_source=previous['data']['native_cash_id'];cash_document=previous['id']
            if cash_source:cash_snapshot=self.cash_sources.load(cash_source,who,correction=correction,document_id=cash_document)
        period_snapshot=None
        if kind in {'profit_close','period_source_review'} and operation in {'create','edit','submit','approve'}:
            if operation in {'create','edit'}:period_month=payload['fields'].get('month')
            else:
                with self.store.readonly() as db:
                    previous=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)
                    period_month=previous['data']['month']
            period_snapshot=self.period_sources.load(actor() if callable(actor) else actor,period_month)
        elif kind=='period_request' and operation=='approve':
            with self.store.readonly() as db:
                previous=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)
            if previous['data']['target_status']=='closed':period_snapshot=self.period_sources.load(actor() if callable(actor) else actor,previous['data']['month'])
        elif operation=='report':period_snapshot=self.period_sources.load(actor() if callable(actor) else actor,day(payload['fields'].get('date_to'))[:7])
        snapshot=None
        payroll_snapshot=None
        service_snapshot=None
        if kind=='void_request' and operation=='approve':
            with self.store.readonly() as db:
                current=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)
                target=self.unit(db,actor() if callable(actor) else actor).get(current['data']['target_id'])
                release_id=self.unit(db,actor() if callable(actor) else actor).get(target['data']['source_id'],'payroll_accrual')['data']['release_id'] if target['kind']==PREFIX+EMPLOYEE_ADVANCE_PAYROLL_OFFSET else None
            if target['kind']==PREFIX+EMPLOYEE_ADVANCE_CLEARANCE:
                snapshot=self.expense_sources.load('expense_accrual',target['data']['source_id'],actor() if callable(actor) else actor)
            if target['kind']==PREFIX+EMPLOYEE_ADVANCE_PAYROLL_OFFSET:
                payroll_snapshot=self.payroll_sources.load(release_id,actor() if callable(actor) else actor)
        if kind=='obligation_conclusion' and operation in {'create','edit','submit','approve'}:
            if operation in {'create','edit'}:native_id=payload['fields'].get('source_id')
            else:
                with self.store.readonly() as db:native_id=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)['data']['native_obligation_id']
            service_snapshot=self.service_sources.load(native_id,actor() if callable(actor) else actor,noncash=True)
        elif kind=='void_request' and operation=='approve':
            with self.store.readonly() as db:
                unit=self.unit(db,actor() if callable(actor) else actor);request=unit.current(object_id,kind,body.version);target=unit.get(request['data']['target_id'])
            if target['kind']==PREFIX+'obligation_conclusion':service_snapshot=self.service_sources.load_correction(target['data']['native_obligation_id'],actor() if callable(actor) else actor)
        if kind=='settlement_adjustment' and operation in {'create','edit','submit','approve','request_void'} or kind=='void_request' and operation=='approve':
            with self.store.connect() as db:
                who=actor() if callable(actor) else actor;unit=self.unit(db,who)
                if kind=='settlement_adjustment' and operation in {'create','edit'}:
                    target_kind=payload['fields'].get('target_kind');target_id=payload['fields'].get('target_id')
                else:
                    current=unit.current(object_id,kind,body.version);unit.readable(current)
                    if kind=='void_request':
                        current=unit.get(current['data']['target_id']);unit.readable(current)
                    target_kind=current['data'].get('target_kind') if current['kind']==PREFIX+'settlement_adjustment' else None
                    target_id=current['data'].get('target_id') if target_kind else None
                native_id=None
                if target_kind=='service_accrual':
                    source=unit.get(target_id,'service_accrual');unit.readable(source);native_id=source['data']['native_obligation_id']
            if native_id:
                if not self.service_sources:raise Conflict('公司往来来源暂不可用，请稍后重试。')
                identity=actor() if callable(actor) else actor
                service_snapshot=(self.service_sources.load(native_id,identity,noncash=True) if kind=='settlement_adjustment' and operation in {'create','edit','submit','approve'}
                    else self.service_sources.load_correction(native_id,identity))
        if kind in {'service_accrual','obligation_cash'} and operation in {'create','edit','submit','approve'}:
            if not self.service_sources:raise Conflict('公司往来来源暂不可用，请稍后重试。')
            if operation in {'create','edit'}:source_id=payload['fields'].get('source_id')
            else:
                with self.store.connect() as db:
                    d=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)['data']
                    source_id=d['native_obligation_id' if kind=='service_accrual' else 'native_allocation_id']
            service_snapshot=(self.service_sources.load_cash if kind=='obligation_cash' else self.service_sources.load)(source_id,actor() if callable(actor) else actor)
        if kind=='payroll_accrual' and operation in {'create','edit','submit','approve'}:
            if not self.payroll_sources:raise Conflict('薪资来源暂不可用，请稍后重试。')
            if operation in {'create','edit'}:release_id=payload['fields'].get('release_id')
            else:
                with self.store.connect() as db:
                    release_id=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)['data']['release_id']
            payroll_snapshot=self.payroll_sources.load(release_id,actor() if callable(actor) else actor)
        if kind==EMPLOYEE_ADVANCE_PAYROLL_OFFSET and operation in {'create','edit','submit','approve'}:
            if not self.payroll_sources:raise Conflict('薪资来源暂不可用，请稍后重试。')
            if operation in {'create','edit'}:accrual_id=payload['fields'].get('source_id')
            else:
                with self.store.connect() as db:accrual_id=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)['data']['source_id']
            with self.store.connect() as db:release_id=self.unit(db,actor() if callable(actor) else actor).get(accrual_id,'payroll_accrual')['data']['release_id']
            payroll_snapshot=self.payroll_sources.load(release_id,actor() if callable(actor) else actor)
        if kind in (EXPENSE_DOCUMENTS|{EMPLOYEE_ADVANCE_CLEARANCE}) and operation in {"create","edit","submit","approve"}:
            if self.expense_sources is None:raise Conflict("报销来源暂不可用，请稍后重试。")
            if operation in {"create","edit"}:
                source_id=payload["fields"].get("source_id")
            else:
                # Close this connection before native validation. Never open a
                # native write transaction while its attached file is locked.
                with self.store.connect() as db:
                    previous=self.unit(db,actor() if callable(actor) else actor).current(object_id,kind,body.version)
                    source_id=previous["data"]["native_claim_id" if kind=="expense_accrual" else "native_allocation_id"]
            snapshot=self.expense_sources.load('expense_accrual' if kind==EMPLOYEE_ADVANCE_CLEARANCE else kind,source_id,actor() if callable(actor) else actor)
        def scoped_guard():
            guard()
            if snapshot:self.expense_sources.check_external(snapshot)
            if period_snapshot:self.period_sources.check_external(period_snapshot)
        def transact(unit,db):
            unit.cash_source_snapshot=cash_snapshot
            unit.period_source_snapshot=period_snapshot
            if period_snapshot:unit.period_snapshot()
            unit.expense_source_snapshot=snapshot
            unit.payroll_source_snapshot=payroll_snapshot
            unit.service_source_snapshot=service_snapshot
            target=unit.current(object_id,kind,body.version) if object_id else None
            result=unit.action(operation,kind,target,payload["fields"],reason)
            if operation not in {'withdraw','return','cancel'}:unit.conclusion_guard(result)
            unit.budget_checkpoint(result,operation,reason)
            return result
        return self.command(body.key,signature,actor,transact,guard=scoped_guard)

    def command(self,key,payload,actor,operation,*,guard):
        # Follow the existing Store command protocol, but authorize current
        # object scope BEFORE decoding a cached result. Role changes must not
        # leave a former administrator holding an old, broader actor snapshot.
        if not isinstance(key,str) or not 8<=len(key)<=128:
            raise Conflict("请刷新表单后重试。")
        actor_factory=actor if callable(actor) else lambda:actor
        initial=actor_factory()
        fingerprint=sha256(encoded([initial["tenant_id"],initial["username"],payload]).encode()).hexdigest()
        with self.store.connect() as db:
            guard()
            current=actor_factory()
            if (current["tenant_id"],current["username"])!=(initial["tenant_id"],initial["username"]):
                raise Conflict("当前账号已改变，请重新登录后办理。")
            unit=self.unit(db,current)
            prior=db.execute("SELECT * FROM commands WHERE key=?",(key,)).fetchone()
            if prior:
                if prior["fingerprint"]!=fingerprint:
                    raise Conflict("同次办理内容已改变，请刷新后核对原记录。")
                result=json.loads(prior["result"])
                unit.readable(unit.get(result["id"]))
                guard()
                return result
            result=operation(unit,db)
            db.execute("INSERT INTO commands VALUES(?,?,?)",(key,fingerprint,encoded(result)))
            guard()
            return result

    def read(self,actor,operation,**kwargs):
        if operation=='employee_advance_clearance_options':
            with self.store.connect() as db:
                return self.unit(db,actor).clearance_options(kwargs['funding_id'],kwargs.get('q',''),kwargs.get('before'),kwargs.get('limit',50))
        if operation=='employee_advance_payroll_offset_options':
            with self.store.connect() as db:
                return self.unit(db,actor).payroll_offset_options(kwargs['funding_id'],kwargs.get('q',''),kwargs.get('before'),kwargs.get('limit',50))
        if operation=='employee_advance_legacy_options':
            with self.store.connect() as db:return self.unit(db,actor).legacy_options(kwargs['loan_id'])
        if operation=='employee_advance_return_options':
            with self.store.connect() as db:
                return self.unit(db,actor).advance_return_options(kwargs['funding_id'])
        if operation=='bank_reconciliation_summary':
            with self.store.connect() as db:
                return self.unit(db,actor).bank_reconciliation_summary(kwargs['date_from'],kwargs['date_to'])
        if operation=='purchase_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_chain_at(
                    kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'),kwargs.get('order_id'))
        if operation=='purchase_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='sales_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).sales_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'),kwargs.get('order_id'))
        if operation=='sales_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).sales_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='sales_reversal_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).sales_reversal_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='finance_reversal_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).finance_reversal_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='expense_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).expense_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='expense_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).expense_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='asset_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).asset_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='asset_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).asset_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='payroll_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).payroll_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='service_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).service_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='service_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).service_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='budget_control':
            with self.store.connect() as db:
                return self.unit(db,actor).budget_control_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='purchase_budget_preview':
            with self.store.connect() as db:
                unit=self.unit(db,actor)
                return unit.purchase_budget_preview(unit.get(kwargs['order_id'],'order'))
        if operation=='voucher_gl_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).voucher_gl_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='inventory_valuation_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).inventory_valuation_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='stock_correction_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).stock_correction_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='inventory_position':
            with self.store.connect() as db:
                return self.unit(db,actor).inventory_position_at(kwargs['as_of'],kwargs.get('filters'),
                    item_id=kwargs.get('item_id'),warehouse_id=kwargs.get('warehouse_id'),lot_id=kwargs.get('lot_id'))
        if operation=='native_purchase_bridge':
            with self.store.connect() as db:
                return self.unit(db,actor).native_purchase_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='employee_advance_chain':
            with self.store.connect() as db:
                return self.unit(db,actor).employee_advance_chain_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='employee_advance_source_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).employee_advance_source_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='financial_close_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).financial_close_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='payroll_receipt_audit':
            with self.store.connect() as db:
                return self.unit(db,actor).payroll_receipt_audit_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='supplier_refund_audit':
            with self.store.connect() as db:
                return self.unit(db,actor).supplier_refund_audit_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='purchase_payment_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_payment_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='purchase_reversal_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_reversal_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='purchase_change_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_change_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='purchase_settlement_integrity':
            with self.store.connect() as db:
                return self.unit(db,actor).purchase_settlement_integrity_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='cash_link_audit':
            with self.store.connect() as db:
                return self.unit(db,actor).cash_link_audit_at(kwargs['date_from'],kwargs['date_to'])
        if operation=='grni_reconciliation':
            with self.store.connect() as db:
                return self.unit(db,actor).grni_reconciliation_at(kwargs['date_to'],kwargs.get('filters'))
        if operation=='input_tax_reconciliation':
            with self.store.connect() as db:
                return self.unit(db,actor).input_tax_reconciliation_at(kwargs['date_to'],kwargs.get('filters'))
        if operation=='output_tax_reconciliation':
            with self.store.connect() as db:
                return self.unit(db,actor).output_tax_reconciliation_at(kwargs['date_to'],kwargs.get('filters'))
        if operation=='supplier_settlement':
            with self.store.connect() as db:
                return self.unit(db,actor).supplier_settlement_at(kwargs['date_from'],kwargs['date_to'],kwargs.get('filters'))
        if operation=='asset_repair_costs':
            with self.store.connect() as db:
                return {'items':self.unit(db,actor).asset_repair_costs_at(kwargs['date_to'],kwargs.get('filters')),
                    'basis':'只读原生资产维修结果，并投影现有 ERP 维修应付、付款/退款及来源版本；不会自动创建或改写应付、付款或总账凭证。'}
        if operation=='asset_inventories':
            with self.store.connect() as db:
                return {'items':self.unit(db,actor).asset_inventories_at(kwargs['date_to'],kwargs.get('filters')),
                    'basis':'只读原生资产盘点批次、逐件记录和差异状态；不改写原资产或历史报告。'}
        if operation=='native_inventory':
            with self.store.connect() as db:
                return self.unit(db,actor).native_inventory_at(kwargs['date_to'],kwargs.get('filters'))
        if operation=='asset_repair_sources':
            with self.store.connect() as db:
                return self.unit(db,actor).asset_repair_source_choices(kwargs.get('q',''))
        if operation=='asset_repair_source':
            with self.store.connect() as db:
                return self.unit(db,actor).asset_repair_source_detail(
                    kwargs['asset_id'],kwargs['repair_id'])
        if operation=='supplier_refund_sources':
            with self.store.connect() as db:
                return self.unit(db,actor).supplier_refund_sources(kwargs['bill_id'],kwargs.get('q',''))
        if operation=='bill_evidence_position':
            with self.store.connect() as db:
                return self.unit(db,actor).bill_evidence_position(kwargs['bill_id'])
        if operation=='conclusion_position':
            snap=self.service_sources.load(kwargs['source_id'],actor,noncash=True)
            with self.store.connect() as db:
                unit=self.unit(db,actor);unit.service_source_snapshot=snap
                return unit.conclusion_position(**kwargs)
        if operation=='cash_source_choices':return self.cash_sources.choices(actor,**kwargs)
        if operation=='cash_source_detail':return self.cash_sources.public(self.cash_sources.load(kwargs['source_id'],actor))
        if operation in {'service_source_choices','service_source_detail','service_cash_source'}:
            if not self.service_sources:raise Conflict('公司往来来源暂不可用，请稍后重试。')
            if operation=='service_source_choices':return self.service_sources.choices(actor,**kwargs)
            if operation=='service_cash_source':
                snap=self.service_sources.load_cash(kwargs['allocation_id'],actor)
                return {'obligation':self.service_sources.public(snap),'allocation':deepcopy(snap['allocation']),
                    'cash':{'id':snap['cash']['id'],'version':snap['cash']['version'],'facts':deepcopy(snap['cash']['data']['facts'])}}
            # The detail projection includes the independently approved
            # non-cash sidecars and keeps native cash remaining separate.
            return self.service_sources.public(self.service_sources.load(kwargs['source_id'],actor,noncash=True))
        if operation in {'payroll_source_choices','payroll_source_detail'}:
            if not self.payroll_sources:raise Conflict('薪资来源暂不可用，请稍后重试。')
            if operation=='payroll_source_choices':return self.payroll_sources.choices(actor,**kwargs)
            return self.payroll_sources.load(kwargs['release_id'],actor)['public']
        if operation in {"expense_source_choices","expense_source_detail"}:
            if not self.expense_sources:raise Conflict("报销来源暂不可用，请稍后重试。")
            if operation=="expense_source_choices":return self.expense_sources.choices(actor,**kwargs)
            snapshot=self.expense_sources.load('expense_accrual',kwargs['claim_id'],actor)
            row=snapshot['claim'];d=row['data'];f=d['facts']
            with self.store.readonly() as db:commitment=self.unit(db,actor).expense_commitment(row['id'])
            return {'source':{'id':row['id'],'version':row['version'],'code':f['code'],'title':f['title'],
                'claimant':f['claimant'],'submitted_on':f['submitted_on'],'approved':snapshot['check']['approved'],
                'accounting_active':bool((snapshot['accrual_binding'] or {}).get('data',{}).get('active'))},
                'lines':deepcopy(f['lines']),'approved_amounts':deepcopy(d['approval']['amounts']),
                'budget_commitment':{'id':commitment['id'],'version':commitment['version'],'references':deepcopy(commitment['data']['references']),'month':commitment['data']['month'],'status':commitment['data']['status']} if commitment else None,
                'settlements':[{'id':x['id'],'version':x['version'],'reference':x['data']['reference'],
                    'direction':'payment' if x['data']['direction']=='payment' else 'refund',
                    'amount':x['data']['amount'],'occurred_on':x['data']['occurred_on'],
                    'accounting_active':bool((snapshot['settlement_bindings'].get(x['id']) or {}).get('data',{}).get('active'))}
                    for x in snapshot['check']['settlements'] if x['data']['status']=='active']}
        period_snapshot=None
        if operation in {'summary','period_source_position'}:
            month=day(kwargs['date_to'])[:7] if operation=='summary' else kwargs['month']
            period_snapshot=self.period_sources.load(actor,month)
            self.period_sources.check_external(period_snapshot)
        with self.store.connect() as db:
            unit=self.unit(db,actor)
            unit.period_source_snapshot=period_snapshot
            if period_snapshot:unit.period_snapshot()
            result=getattr(unit,operation)(**kwargs)
            if period_snapshot:self.period_sources.check_external(period_snapshot)
            return result


class BusinessEvidenceStore:
    """Use the scoped command/revision protocol for the shared evidence adapter."""
    def __init__(self,service,kind,actor_factory):
        self.service,self.kind,self.actor_factory=service,kind,actor_factory

    def __getattr__(self,name):
        return getattr(self.service.store,name)

    def change(self,object_id,version,action,key,payload,change,*,guard=None):
        reason=payload[0]["reason"]
        def operation(unit,db):
            row=unit.current(object_id,self.kind,version)
            unit.readable(row);unit.editable(row)
            if self.kind in {'period_source_review','obligation_conclusion'} or self.kind in CASH_DOCUMENTS:unit.require('ADMIN','OPERATOR')
            if row['data'].get('private_originals_policy')=='payroll_admin':unit.require('ADMIN')
            data=change(row,db)
            if self.kind in {'period_source_review','obligation_conclusion'} or self.kind in CASH_DOCUMENTS:data['fact_editors']=sorted(set(data.get('fact_editors',[]))|{unit.username})
            return unit.save(row,data,action,reason)
        return self.service.command(key,["erp-business-evidence/1",object_id,version,action,payload],
            self.actor_factory,operation,guard=guard)

