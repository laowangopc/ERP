"""Account-bound HTTP adapter for the integrated ERP business module."""
from copy import deepcopy
from typing import Literal
from uuid import UUID
from urllib.parse import quote, unquote
import base64
from hashlib import sha256
from html import escape
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from core.contracts import Input
from core.record_evidence import RecordEvidence, EvidenceUpload
from core.write_authority import protected_write
from core.erp_attribution_documents import workbook
from core.store import Conflict,Missing
from .service import BusinessService, BusinessUnit, BusinessEvidenceStore, DOCUMENTS, CATALOGS
from core.social_payroll import SOCIAL_DOCUMENTS
from .repository import PREFIX, STAFF
from .reporting import LABELS
from .payroll_sources import PAYROLL_DOCUMENTS
from .expense_budget import ExpenseBudgetBridge

Kind=Literal["obligation_conclusion","native_cash_journal","native_cash_link","requisition","quotation","order","order_change","receipt","bill","bill_correction","payment","return","manual_journal","stock_document","stock_correction",
    "asset_acquisition","asset_depreciation","asset_operation","asset_disposal","asset_repair_accrual","asset_repair_payment","fixed_asset",
    "expense_accrual","expense_settlement",
    "sale_quotation","sale_order","sale_order_change","sale_advance","sale_advance_apply","sale_delivery","sale_invoice","sale_return","sale_collection","customer",
    "budget","budget_adjustment","budget_usage",
    "payroll_accrual","payroll_settlement","social_rule","social_enrollment","social_contribution","social_settlement",
    "service_accrual","service_credit","obligation_cash","service_advance_apply","employee_advance_expense_clearance","employee_advance_payroll_offset","employee_advance_legacy_adoption","purchase_advance","purchase_advance_apply",
    "settlement_adjustment","expense_commitment","profit_close","period_source_review","period_source_receipt","void_request","period_request","period","journal","item","warehouse","account","book","report"]


class BusinessCommand(Input):
    key:str=Field(min_length=8,max_length=128)
    version:int=Field(default=0,ge=0,strict=True)
    reason:str=Field(min_length=2,max_length=1000)
    fields:dict=Field(default_factory=dict)


class OfficeBusiness:
    def __init__(self,office):
        self.office,self.auth=office,office.auth
        self.service=BusinessService(office.erp.store,asset_service=office.people.assets,finance_service=office.finance)
        self.expense_budget=ExpenseBudgetBridge(self.service,office)
        office.finance.reimbursements.office_budget_bridge=self.expense_budget
        self.router=APIRouter(prefix="/api/erp/office/business-core",dependencies=[Depends(self.auth.read)])
        self._files={}
        router=self.router;auth=self.auth

        @router.get("/profile")
        def profile(request:Request,identity=Depends(auth.read)):
            result=self.read(request,identity,"selectors")
            result['payroll_operator']=office.functions.allows(identity,'payroll','operator')
            result['payroll_reviewer']=office.functions.allows(identity,'payroll','reviewer')
            result['payroll_access']=result['payroll_operator'] or result['payroll_reviewer']
            return result

        @router.get("/asset-employees")
        def asset_employees(request:Request,q:str=Query(default="",max_length=160),before:UUID|None=None,
                            limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,"asset_employees",q=q,before=str(before) if before else None,limit=limit)

        @router.get('/obligation-conclusion-basis/{source_id}')
        def conclusion_basis(source_id:UUID,request:Request,exclude:UUID|None=None,identity=Depends(auth.read)):
            return self.read(request,identity,'conclusion_position',source_id=str(source_id),exclude=str(exclude) if exclude else None)

        @router.get('/cash-sources')
        def cash_sources(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                         limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'cash_source_choices',q=q,before=str(before) if before else None,limit=limit)

        @router.get('/cash-sources/{source_id}')
        def cash_source(source_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'cash_source_detail',source_id=str(source_id))

        @router.get('/cash-parents/{source_id}')
        def cash_parents(source_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'cash_parent_choices',source_id=str(source_id))

        @router.get('/employee-advance-return-options/{funding_id}')
        def employee_advance_return_options(funding_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'employee_advance_return_options',funding_id=str(funding_id))

        @router.get('/employee-advance-clearance-options/{funding_id}')
        def employee_advance_clearance_options(funding_id:UUID,request:Request,
                                               q:str=Query(default='',max_length=160),before:UUID|None=None,
                                               limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'employee_advance_clearance_options',funding_id=str(funding_id),
                             q=q,before=str(before) if before else None,limit=limit)

        @router.get('/employee-advance-payroll-offset-options/{funding_id}')
        def employee_advance_payroll_offset_options(funding_id:UUID,request:Request,
                                                     q:str=Query(default='',max_length=160),before:UUID|None=None,
                                                     limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'employee_advance_payroll_offset_options',funding_id=str(funding_id),
                             q=q,before=str(before) if before else None,limit=limit)

        @router.get('/employee-advance-legacy-options/{loan_id}')
        def employee_advance_legacy_options(loan_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'employee_advance_legacy_options',loan_id=str(loan_id))

        @router.get("/expense-sources")
        def expense_sources(request:Request,q:str=Query(default="",max_length=160),before:UUID|None=None,
                            limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,"expense_source_choices",q=q,before=str(before) if before else None,limit=limit)

        @router.get("/expense-sources/{claim_id}")
        def expense_source_detail(claim_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,"expense_source_detail",claim_id=str(claim_id))

        @router.get('/bill-evidence/{bill_id}')
        def bill_evidence(bill_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'bill_evidence_position',bill_id=str(bill_id))

        @router.get('/supplier-refund-sources/{bill_id}')
        def supplier_refund_sources(bill_id:UUID,request:Request,q:str=Query(default='',max_length=80),
                                    identity=Depends(auth.read)):
            return self.read(request,identity,'supplier_refund_sources',bill_id=str(bill_id),q=q)

        @router.get('/payroll-sources')
        def payroll_sources(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                           limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'payroll_source_choices',q=q,before=str(before) if before else None,limit=limit)

        @router.get('/payroll-sources/{release_id}')
        def payroll_source(release_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'payroll_source_detail',release_id=str(release_id))

        @router.get('/service-sources')
        def service_sources(request:Request,q:str=Query(default='',max_length=160),before:UUID|None=None,
                            limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'service_source_choices',q=q,before=str(before) if before else None,limit=limit)

        @router.get('/service-sources/{source_id}')
        def service_source(source_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'service_source_detail',source_id=str(source_id))

        @router.get('/service-cash-sources/{allocation_id}')
        def service_cash_source(allocation_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'service_cash_source',allocation_id=str(allocation_id))

        @router.get('/purchase-advances/{advance_id}/basis')
        def purchase_advance_basis(advance_id:UUID,request:Request,q:str=Query(default='',max_length=160),
                                   limit:int=Query(default=100,ge=1,le=100),identity=Depends(auth.read)):
            return self.read(request,identity,'purchase_advance_basis',advance_id=str(advance_id),q=q,limit=limit)

        @router.get('/settlement-basis/{target_kind}/{target_id}')
        def settlement_basis(target_kind:Literal['bill','service_accrual','sale_delivery'],target_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'settlement_basis',target_kind=target_kind,target_id=str(target_id))

        @router.get("/summary")
        def summary(request:Request,date_from:str,date_to:str,
                    organization:UUID|None=None,supplier:UUID|None=None,
                    project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            self.require(identity);roles=tuple(sorted(identity['roles']))
            coverage=self.expense_budget.coverage(identity)
            result=self.read(request,identity,"summary",date_from=date_from,date_to=date_to,filters=filters)
            result['expense_budget_coverage']=coverage
            self.office.read_guard(request,identity,roles)
            return result

        @router.get("/bank-reconciliation-summary")
        def bank_reconciliation_summary(request:Request,date_from:str,date_to:str,
                                        identity=Depends(auth.read)):
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由财务或审批人员查看银行对账。")
            result=self.read(request,identity,"bank_reconciliation_summary",
                             date_from=date_from,date_to=date_to)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-chain")
        def purchase_chain(request:Request,date_from:str,date_to:str,
                           organization:UUID|None=None,supplier:UUID|None=None,
                           project:UUID|None=None,cost_center:UUID|None=None,
                           identity=Depends(auth.read)):
            """Return the version-aware order-to-payment audit without mutating native records."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-chain/download/{format}")
        def purchase_chain_report(format:Literal["xlsx","html","md"],request:Request,
                                   date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Download the filtered purchase-to-GL chain as one immutable report.

            The report is built from the same read-only projection as the overview
            and keeps source links, inclusion basis and blocking findings visible.
            It never creates a business record or rewrites an original report.
            """
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由财务或审批人员下载采购链路汇总报告。")

            def value(raw):
                if raw is None or raw=='': return '—'
                if isinstance(raw,(list,tuple,set)): return '、'.join(value(x) for x in raw)
                if isinstance(raw,dict): return json.dumps(raw,ensure_ascii=False,sort_keys=True)
                return str(raw)

            rows=[['采购订单','供应商','原单关联','收货/退货/净收/开票数量','收货净额','应付含税','已付款净额',
                   '三单匹配','链路状态','来源版本快照','计入依据','异常原因']]
            basis=result.get('basis','') if isinstance(result,dict) else ''
            for item in (result.get('items',[]) if isinstance(result,dict) else []):
                source_links=[item.get('requisition_code') or '无需求',item.get('quotation_code') or '无报价',
                              item.get('order_code') or '无订单',item.get('receipt_code') or '未收货',
                              *(item.get('return_codes') or []),*(item.get('bill_codes') or []),
                              *(item.get('payment_codes') or []),*(item.get('advance_codes') or []),
                              *(item.get('advance_application_codes') or [])]
                source_versions=item.get('source_versions') or {}
                problems='；'.join(item.get('problems') or []) or '当前链路关系可核对'
                rows.append([
                    value(item.get('order_code')),value(item.get('supplier') or item.get('supplier_name') or item.get('supplier_id')),
                    value(source_links),value(' / '.join(value(item.get(k)) for k in ('receipt_quantity','returned_quantity','net_receipt_quantity','billed_quantity'))),
                    value(item.get('received_value')),value(item.get('billed_total')),value(item.get('paid_total')),
                    value(item.get('three_way_status')),value(item.get('stage')),value(source_versions),value(item.get('basis') or basis),problems,
                ])
            rows.append(['报告范围','—',f'{date_from} 至 {date_to}',f'筛选条件：{value(filters)}','—','—','—','—','—','—',basis,'—'])

            if format=='xlsx':
                raw=workbook([('采购链路汇总',rows)])
                mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            elif format=='md':
                lines=['# 采购链路汇总报告','',f'统计期间：{date_from} 至 {date_to}','',
                       '| '+' | '.join(rows[0])+' |','| '+' | '.join('---' for _ in rows[0])+' |']
                lines.extend('| '+' | '.join(value(x).replace('|','\\|').replace('\n',' ') for x in row)+' |' for row in rows[1:])
                raw='\n'.join(lines).encode('utf-8');mime='text/markdown; charset=utf-8'
            else:
                header=''.join('<th>'+escape(str(v))+'</th>' for v in rows[0])
                body=''.join('<tr>'+''.join('<td>'+escape(str(v))+'</td>' for v in row)+'</tr>' for row in rows[1:])
                raw=('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>采购链路汇总报告</title>'
                     '<style>body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#202020}table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #ddd;padding:8px;vertical-align:top;white-space:pre-wrap}</style>'
                     '<h1>采购链路汇总报告</h1><table><thead><tr>'+header+'</tr></thead><tbody>'+body+'</tbody></table></html>').encode('utf-8')
                mime='text/html; charset=utf-8'
            self.office.read_guard(request,identity,tuple(sorted(identity['roles'])))
            filename=f'采购链路汇总-{date_from}-{date_to}.{format}'
            return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe=''),'X-Content-SHA256':sha256(raw).hexdigest()})

        @router.get("/purchase-chain/{order_id}")
        def purchase_chain_detail(order_id:UUID,request:Request,date_from:str,date_to:str,
                                  organization:UUID|None=None,supplier:UUID|None=None,
                                  project:UUID|None=None,cost_center:UUID|None=None,
                                  identity=Depends(auth.read)):
            """Return one retained purchase order's full downstream chain without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_chain",date_from=date_from,date_to=date_to,
                             filters=filters,order_id=str(order_id))
            items=result.get('items',[]) if isinstance(result,dict) else []
            item=next((value for value in items if value.get('order_id')==str(order_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的采购订单链路，请核对日期、归属和订单版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/purchase-chain/{order_id}/download/{format}")
        def purchase_chain_download(order_id:UUID,format:Literal["xlsx","html","md"],
                                    request:Request,date_from:str,date_to:str,
                                    organization:UUID|None=None,supplier:UUID|None=None,
                                    project:UUID|None=None,cost_center:UUID|None=None,
                                    identity=Depends(auth.read)):
            """Download one retained purchase chain without creating a new business record.

            The export is generated from the same as-of chain read used by the
            workbench.  It keeps the original versions, journal bindings,
            inclusion basis and anomalies visible while leaving source rows and
            historical reports untouched.
            """
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_chain",date_from=date_from,date_to=date_to,
                             filters=filters,order_id=str(order_id))
            items=result.get('items',[]) if isinstance(result,dict) else []
            item=next((value for value in items if value.get('order_id')==str(order_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的采购订单链路，请核对日期、归属和订单版本。')
            self.require(identity)
            if not set(identity['roles']) & STAFF:
                raise HTTPException(403,'请由财务或审批人员下载采购链路报告。')

            def value(raw):
                if raw is None or raw=='': return '—'
                if isinstance(raw,(list,tuple,set)): return '、'.join(value(x) for x in raw)
                if isinstance(raw,dict): return json.dumps(raw,ensure_ascii=False,sort_keys=True)
                return str(raw)

            j=item.get('journal_ids') or {}
            journal_ids=[j.get('receipt'),*(j.get('bills') or []),*(j.get('payments') or []),*(j.get('returns') or []),*(item.get('advance_journal_ids') or [])]
            rows=[['字段','内容','计入依据','异常']]
            basis=item.get('basis') or result.get('basis','')
            problems='；'.join(item.get('problems') or []) or '当前链路关系可核对'
            fields=(
                ('采购需求',item.get('requisition_code') or '无需求'),('供应商报价',item.get('quotation_code') or '无报价'),
                ('采购订单',item.get('order_code')),('订单变更',item.get('change_codes')),
                ('收货单',item.get('receipt_code') or '未收货'),('退货单',item.get('return_codes')),
                ('库存流水',[*item.get('stock_move_ids',[]),*item.get('return_stock_move_ids',[])]),
                ('应付发票',item.get('bill_codes')),('付款登记',item.get('payment_codes')),
                ('付款资金凭据',item.get('payment_references')),('预付与核销',[*item.get('advance_codes',[]),*item.get('advance_application_codes',[])]),
                ('收货 / 退货 / 净收 / 开票数量',' / '.join(value(item.get(k)) for k in ('receipt_quantity','returned_quantity','net_receipt_quantity','billed_quantity'))),
                ('收货净额',item.get('received_value')),('应付含税',item.get('billed_total')),('已付款净额',item.get('paid_total')),
                ('三单匹配',item.get('three_way_status')),('总账凭证',journal_ids),
                ('凭证来源版本',item.get('journal_source_versions')),('来源版本快照',item.get('source_versions')),
                ('链路状态',item.get('stage')),
            )
            for name,raw in fields:
                rows.append([name,value(raw),basis,problems if name in {'链路状态','三单匹配'} else '—'])
            rows.append(['报告范围',f'{date_from} 至 {date_to}',f'筛选条件：{value(filters)}','—'])

            if format=='xlsx':
                raw=workbook([('采购订单链路',rows)])
                mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            elif format=='md':
                lines=['# 采购订单链路报告','',f'统计期间：{date_from} 至 {date_to}','',
                       '| 字段 | 内容 | 计入依据 | 异常 |','| --- | --- | --- | --- |']
                for row in rows[1:]:
                    lines.append('| '+' | '.join(value(x).replace('|','\\|').replace('\n',' ') for x in row)+' |')
                raw='\n'.join(lines).encode('utf-8');mime='text/markdown; charset=utf-8'
            else:
                body=''.join('<tr>'+''.join('<th>'+escape(str(v))+'</th>' for v in rows[0])+'</tr>')
                body+=''.join('<tr>'+''.join('<td>'+escape(str(v))+'</td>' for v in row)+'</tr>' for row in rows[1:])
                raw=('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>采购订单链路报告</title>'
                     '<style>body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#202020}table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #ddd;padding:8px;vertical-align:top}</style>'
                     '<h1>采购订单链路报告</h1><table>'+body+'</table></html>').encode('utf-8')
                mime='text/html; charset=utf-8'
            office.read_guard(request,identity,tuple(sorted(identity['roles'])))
            code=item.get('order_code') or str(order_id)
            filename=f'采购订单链路-{code}.{format}'
            return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe=''),'X-Content-SHA256':sha256(raw).hexdigest()})

        @router.get("/purchase-source-integrity")
        def purchase_source_integrity(request:Request,date_from:str,date_to:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      identity=Depends(auth.read)):
            """Return retained procurement source/version integrity across periods without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/sales-chain")
        def sales_chain(request:Request,date_from:str,date_to:str,
                        organization:UUID|None=None,supplier:UUID|None=None,
                        project:UUID|None=None,cost_center:UUID|None=None,
                        identity=Depends(auth.read)):
            """Return the version-aware order-to-collection audit without mutating business records."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"sales_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/sales-chain/{order_id}")
        def sales_chain_detail(order_id:UUID,request:Request,date_from:str,date_to:str,
                               organization:UUID|None=None,supplier:UUID|None=None,
                               project:UUID|None=None,cost_center:UUID|None=None,
                               identity=Depends(auth.read)):
            """Return one retained sales order's full downstream chain without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"sales_chain",date_from=date_from,date_to=date_to,
                             filters=filters,order_id=str(order_id))
            items=result.get('items',[]) if isinstance(result,dict) else []
            item=next((value for value in items if value.get('order_id')==str(order_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的销售订单链路，请核对日期、归属和订单版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/sales-chain/{order_id}/download/{format}")
        def sales_chain_download(order_id:UUID,format:Literal["xlsx","html","md"],
                                 request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,
                                 project:UUID|None=None,cost_center:UUID|None=None,
                                 identity=Depends(auth.read)):
            """Download one retained sales chain as a read-only report snapshot."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"sales_chain",date_from=date_from,date_to=date_to,
                             filters=filters,order_id=str(order_id))
            items=result.get('items',[]) if isinstance(result,dict) else []
            item=next((value for value in items if value.get('order_id')==str(order_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的销售订单链路，请核对日期、归属和订单版本。')
            self.require(identity)
            if not set(identity['roles']) & STAFF:
                raise HTTPException(403,'请由财务或审批人员下载销售链路报告。')

            def value(raw):
                if raw is None or raw=='': return '—'
                if isinstance(raw,(list,tuple,set)): return '、'.join(value(x) for x in raw)
                if isinstance(raw,dict): return json.dumps(raw,ensure_ascii=False,sort_keys=True)
                return str(raw)

            journals=item.get('journal_ids') or {}
            journal_ids=[journals.get('delivery'),*(journals.get('returns') or []),*(journals.get('collections') or [])]
            versions=item.get('journal_source_versions') or {}
            journal_versions=[versions.get('delivery'),*(versions.get('returns') or []),*(versions.get('collections') or [])]
            basis=item.get('basis') or result.get('basis','')
            problems='；'.join(item.get('problems') or []) or '当前链路关系可核对'
            fields=(
                ('销售订单',item.get('order_code')),('客户',item.get('customer')),
                ('订单变更',item.get('change_codes')),('交付单',item.get('delivery_code') or '未交付'),
                ('销售发票',item.get('invoice_codes')),('销售退回',item.get('return_codes')),
                ('客户收退款',item.get('collection_codes')),('资金凭据',item.get('collection_references')),
                ('交付 / 退回 / 开票数量',' / '.join(value(item.get(k)) for k in ('delivery_quantity','returned_quantity','invoiced_quantity'))),
                ('交付金额',item.get('delivered_value')),('退回金额',item.get('returned_value')),
                ('开票金额',item.get('invoiced_total')),('收退款净额',item.get('collected_total')),
                ('应收未收',item.get('outstanding')),('总账凭证',journal_ids),
                ('凭证来源版本',journal_versions),('链路状态',item.get('stage')),
                ('报告范围',f'{date_from} 至 {date_to}'),('筛选条件',filters),
            )
            rows=[['字段','内容','计入依据','异常']]
            for name,raw in fields:
                rows.append([name,value(raw),basis,problems if name in {'链路状态'} else '—'])
            if format=='xlsx':
                raw=workbook([('销售订单链路',rows)])
                mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            elif format=='md':
                lines=['# 销售订单链路报告','',f'统计期间：{date_from} 至 {date_to}','',
                       '| 字段 | 内容 | 计入依据 | 异常 |','| --- | --- | --- | --- |']
                for row in rows[1:]:
                    lines.append('| '+' | '.join(value(x).replace('|','\\|').replace('\n',' ') for x in row)+' |')
                raw='\n'.join(lines).encode('utf-8');mime='text/markdown; charset=utf-8'
            else:
                head=''.join('<th>'+escape(str(v))+'</th>' for v in rows[0])
                body=''.join('<tr>'+''.join('<td>'+escape(value(v))+'</td>' for v in row)+'</tr>' for row in rows[1:])
                raw=('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>销售订单链路报告</title>'
                     '<style>body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#202020}table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #ddd;padding:8px;vertical-align:top}</style>'
                     '<h1>销售订单链路报告</h1><table><thead><tr>'+head+'</tr></thead><tbody>'+body+'</tbody></table></html>').encode('utf-8')
                mime='text/html; charset=utf-8'
            self.office.read_guard(request,identity,tuple(sorted(identity['roles'])))
            code=item.get('order_code') or str(order_id)
            filename=f'销售订单链路-{code}.{format}'
            return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe=''),'X-Content-SHA256':sha256(raw).hexdigest()})

        @router.get("/sales-source-integrity")
        def sales_source_integrity(request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Return retained sales source/version integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"sales_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/sales-reversal-integrity")
        def sales_reversal_integrity(request:Request,date_from:str,date_to:str,
                                     organization:UUID|None=None,supplier:UUID|None=None,
                                     project:UUID|None=None,cost_center:UUID|None=None,
                                     identity=Depends(auth.read)):
            """Return sales cancellation/void-request/reversal-journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"sales_reversal_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/finance-reversal-integrity")
        def finance_reversal_integrity(request:Request,date_from:str,date_to:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      identity=Depends(auth.read)):
            """Return cross-functional cancellation/void-request/reversal-journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"finance_reversal_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/expense-chain")
        def expense_chain(request:Request,date_from:str,date_to:str,
                          organization:UUID|None=None,supplier:UUID|None=None,
                          project:UUID|None=None,cost_center:UUID|None=None,
                          identity=Depends(auth.read)):
            """Return the version-aware expense accrual-to-settlement audit without mutating claims."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"expense_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/expense-chain/{expense_id}")
        def expense_chain_detail(expense_id:UUID,request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,
                                 project:UUID|None=None,cost_center:UUID|None=None,
                                 identity=Depends(auth.read)):
            """Return one retained expense accrual with its claim, cash and journals."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"expense_chain",date_from=date_from,date_to=date_to,
                             filters=filters)
            item=next((value for value in result.get('items',[]) if value.get('id')==str(expense_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的报销连续链路，请核对日期、归属和原申请版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/expense-chain/{expense_id}/download/{format}")
        def expense_chain_download(expense_id:UUID,format:Literal["xlsx","html","md"],
                                   request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Download a read-only expense-chain snapshot without rewriting claims or history."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"expense_chain",date_from=date_from,date_to=date_to,
                             filters=filters)
            item=next((value for value in result.get('items',[]) if value.get('id')==str(expense_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的报销连续链路，请核对日期、归属和原申请版本。')
            self.require(identity)
            if not set(identity['roles']) & STAFF:
                raise HTTPException(403,'请由财务或审批人员下载报销链路报告。')
            def value(raw):
                if raw is None or raw=='': return '—'
                if isinstance(raw,(list,tuple,set)): return '、'.join(value(x) for x in raw)
                if isinstance(raw,dict): return json.dumps(raw,ensure_ascii=False,sort_keys=True)
                return str(raw)
            journals=item.get('journal_ids') or {}
            journal_ids=[journals.get('accrual'),*(journals.get('settlements') or [])]
            basis=item.get('basis') or result.get('basis','')
            problems='；'.join(item.get('problems') or []) or '当前链路关系可核对'
            fields=(
                ('费用入账',item.get('code')),('原报销申请',item.get('native_claim_code') or item.get('native_claim_id')),
                ('原报销申请版本',item.get('native_claim_version')),('报销人',item.get('claimant')),
                ('申请名称',item.get('title')),('核准金额',item.get('total')),
                ('付款合计',item.get('payment_total')),('退款合计',item.get('refund_total')),
                ('已付款净额',item.get('paid')),('应付未付',item.get('outstanding')),
                ('资金登记',item.get('settlement_codes')),('资金凭据',item.get('payment_references')),
                ('总账凭证',journal_ids),('凭证来源版本',item.get('journal_source_versions')),
                ('链路状态',item.get('stage')),('待核对',item.get('problems')),
                ('报告范围',f'{date_from} 至 {date_to}'),('筛选条件',filters),
            )
            rows=[['字段','内容','计入依据','异常']]
            for name,raw in fields:
                rows.append([name,value(raw),basis,problems if name in {'链路状态','待核对'} else '—'])
            if format=='xlsx':
                raw=workbook([('报销连续链路',rows)])
                mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            elif format=='html':
                head=''.join('<th>'+escape(str(h))+'</th>' for h in rows[0])
                body=''.join('<tr>'+''.join('<td>'+escape(value(c))+'</td>' for c in row)+'</tr>' for row in rows[1:])
                raw=('<!doctype html><meta charset="utf-8"><title>报销连续链路</title><h1>报销连续链路</h1><table border="1"><thead><tr>'+head+'</tr></thead><tbody>'+body+'</tbody></table>').encode('utf-8')
                mime='text/html; charset=utf-8'
            else:
                raw=('# 报销连续链路\n\n'+'\n'.join(f'- **{name}**：{value(raw)}' for name,raw in fields)+'\n').encode('utf-8')
                mime='text/markdown; charset=utf-8'
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            suffix={'xlsx':'xlsx','html':'html','md':'md'}[format]
            return Response(raw,media_type=mime,headers={'Cache-Control':'no-store',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote('报销连续链路-'+str(item.get('code') or expense_id)+'.'+suffix,safe='')})

        @router.get("/expense-source-integrity")
        def expense_source_integrity(request:Request,date_from:str,date_to:str,
                                     organization:UUID|None=None,supplier:UUID|None=None,
                                     project:UUID|None=None,cost_center:UUID|None=None,
                                     identity=Depends(auth.read)):
            """Return retained expense source/budget/cash/journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"expense_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/asset-chain")
        def asset_chain(request:Request,date_from:str,date_to:str,
                        organization:UUID|None=None,supplier:UUID|None=None,
                        project:UUID|None=None,cost_center:UUID|None=None,
                        identity=Depends(auth.read)):
            """Return the version-aware fixed-asset lifecycle audit without changing asset cards."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/asset-chain/{asset_id}")
        def asset_chain_detail(asset_id:UUID,request:Request,date_from:str,date_to:str,
                               organization:UUID|None=None,supplier:UUID|None=None,
                               project:UUID|None=None,cost_center:UUID|None=None,
                               identity=Depends(auth.read)):
            """Return one retained fixed-asset lifecycle row without changing the asset card."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get("items",[]) if value.get("id")==str(asset_id)),None)
            if item is None:
                raise Missing("没有找到当前权限范围内的固定资产链路，请核对日期、归属和资产版本。")
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {"item":item,"date_from":date_from,"date_to":date_to,"filters":filters,
                    "basis":result.get("basis","")}

        @router.get("/asset-chain/{asset_id}/download/{format}")
        def asset_chain_download(asset_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                 cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get('items',[]) if value.get('id')==str(asset_id)),None)
            if item is None: raise Missing('没有找到当前权限范围内的固定资产链路，请核对日期、归属和资产版本。')
            return self._download_integrity_item(request,identity,format,'固定资产链路报告','固定资产链路-'+(item.get('code') or str(asset_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/asset-source-integrity")
        def asset_source_integrity(request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Return fixed-asset source/version/repair/journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/payroll-chain")
        def payroll_chain(request:Request,date_from:str,date_to:str,
                          organization:UUID|None=None,supplier:UUID|None=None,
                          project:UUID|None=None,cost_center:UUID|None=None,
                          identity=Depends(auth.read)):
            """Return the version-aware payroll accrual-to-settlement audit without copying employee rows."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"payroll_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/payroll-chain/{accrual_id}")
        def payroll_chain_detail(accrual_id:UUID,request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,
                                 project:UUID|None=None,cost_center:UUID|None=None,
                                 identity=Depends(auth.read)):
            """Return one retained payroll accrual lifecycle row without exposing employee lines."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"payroll_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get("items",[]) if value.get("id")==str(accrual_id)),None)
            if item is None:
                raise Missing("没有找到当前权限范围内的工资连续链路，请核对日期、归属和工资入账版本。")
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {"item":item,"date_from":date_from,"date_to":date_to,"filters":filters,
                    "basis":result.get("basis","")}

        @router.get("/payroll-chain/{accrual_id}/download/{format}")
        def payroll_chain_download(accrual_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                   cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"payroll_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get('items',[]) if value.get('id')==str(accrual_id)),None)
            if item is None: raise Missing('没有找到当前权限范围内的工资连续链路，请核对日期、归属和工资入账版本。')
            return self._download_integrity_item(request,identity,format,'工资连续链路报告','工资连续链路-'+(item.get('code') or str(accrual_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/service-chain")
        def service_chain(request:Request,date_from:str,date_to:str,
                          organization:UUID|None=None,supplier:UUID|None=None,
                          project:UUID|None=None,cost_center:UUID|None=None,
                          identity=Depends(auth.read)):
            """Return the version-aware service performance-to-settlement audit without changing contracts."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"service_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/service-chain/{accrual_id}")
        def service_chain_detail(accrual_id:UUID,request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,
                                 project:UUID|None=None,cost_center:UUID|None=None,
                                 identity=Depends(auth.read)):
            """Return one retained service performance-to-settlement row without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"service_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get("items",[]) if value.get("id")==str(accrual_id)),None)
            if item is None:
                raise Missing("没有找到当前权限范围内的服务履约链路，请核对日期、归属和履约版本。")
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {"item":item,"date_from":date_from,"date_to":date_to,"filters":filters,
                    "basis":result.get("basis","")}

        @router.get("/service-chain/{accrual_id}/download/{format}")
        def service_chain_download(accrual_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                   cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"service_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((value for value in result.get('items',[]) if value.get('id')==str(accrual_id)),None)
            if item is None: raise Missing('没有找到当前权限范围内的服务履约链路，请核对日期、归属和履约版本。')
            return self._download_integrity_item(request,identity,format,'服务履约链路报告','服务履约链路-'+(item.get('code') or str(accrual_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/service-source-integrity")
        def service_source_integrity(request:Request,date_from:str,date_to:str,
                                     organization:UUID|None=None,supplier:UUID|None=None,
                                     project:UUID|None=None,cost_center:UUID|None=None,
                                     identity=Depends(auth.read)):
            """Return retained service source/cash/settlement/journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"service_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/budget-control")
        def budget_control(request:Request,date_from:str,date_to:str,
                           organization:UUID|None=None,supplier:UUID|None=None,
                           project:UUID|None=None,cost_center:UUID|None=None,
                           identity=Depends(auth.read)):
            """Return the current monthly budget occupancy and violations without writing usage records."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"budget_control",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/budget-control/detail/{budget_id}")
        def budget_control_detail(budget_id:UUID,request:Request,date_from:str,date_to:str,
                                  organization:UUID|None=None,supplier:UUID|None=None,
                                  project:UUID|None=None,cost_center:UUID|None=None,
                                  identity=Depends(auth.read)):
            """Return one retained budget occupancy projection without changing usage history."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"budget_control",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(budget_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的预算占用记录，请核对月份、归属和预算版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/budget-control/detail/{budget_id}/download/{format}")
        def budget_control_download(budget_id:UUID,format:Literal["xlsx","html","md"],request:Request,
                                    date_from:str,date_to:str,organization:UUID|None=None,
                                    supplier:UUID|None=None,project:UUID|None=None,
                                    cost_center:UUID|None=None,identity=Depends(auth.read)):
            """Download one retained budget occupancy projection as a read-only report."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"budget_control",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(budget_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的预算占用记录，请核对月份、归属和预算版本。')
            basis=item.get('basis') or result.get('basis','')
            violations='；'.join(item.get('violations') or []) or '当前预算占用可核对'
            rows=[['字段','内容','异常','计入依据'],
                  ['预算单号',item.get('code',''),'—',basis],
                  ['预算名称',item.get('title',''),'—',basis],
                  ['预算月份',item.get('month',''),'—',basis],
                  ['用途',item.get('purpose_label') or item.get('purpose',''),'—',basis],
                  ['状态',item.get('status',''),'—',basis],
                  ['额度',item.get('limit','0.00'),'—',basis],
                  ['已预留',item.get('reserved','0.00'),'—',basis],
                  ['已核算',item.get('recognized','0.00'),'—',basis],
                  ['当前占用',item.get('used','0.00'),'—',basis],
                  ['可用额度',item.get('remaining','0.00'),violations if item.get('violations') else '—',basis],
                  ['筛选范围占用',item.get('selected_used','0.00'),'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)],
                  ['预算明细数',item.get('source_count',0),violations if item.get('violations') else '—',basis],
                  ['归属与明细',item.get('lines') or item.get('references') or [],violations,basis],
                  ['报告范围',f"{date_from} 至 {date_to}",'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'预算占用核对报告',
                                        '预算占用核对-'+(item.get('code') or str(budget_id)),rows)

        @router.get("/purchase-budget-preview/{order_id}")
        def purchase_budget_preview(order_id:UUID,request:Request,identity=Depends(auth.read)):
            """Return the retained purchase-order budget decision without writes."""
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由采购、财务或审批人员查看采购预算预检。")
            result=self.read(request,identity,"purchase_budget_preview",order_id=str(order_id))
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/voucher-gl-integrity")
        def voucher_gl_integrity(request:Request,date_from:str,date_to:str,
                                 organization:UUID|None=None,supplier:UUID|None=None,
                                 project:UUID|None=None,cost_center:UUID|None=None,
                                 identity=Depends(auth.read)):
            """Return voucher/source/GL-detail integrity without repairing accounting history."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"voucher_gl_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/voucher-gl-integrity/detail/{journal_id}")
        def voucher_gl_integrity_detail(journal_id:UUID,request:Request,date_from:str,date_to:str,
                                        organization:UUID|None=None,supplier:UUID|None=None,
                                        project:UUID|None=None,cost_center:UUID|None=None,
                                        identity=Depends(auth.read)):
            """Return one retained voucher/GL integrity item without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"voucher_gl_integrity",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('journal_id')==str(journal_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的凭证总账核对记录，请核对日期、归属和凭证版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/voucher-gl-integrity/detail/{journal_id}/download/{format}")
        def voucher_gl_integrity_download(journal_id:UUID,format:Literal["xlsx","html","md"],
                                          request:Request,date_from:str,date_to:str,
                                          organization:UUID|None=None,supplier:UUID|None=None,
                                          project:UUID|None=None,cost_center:UUID|None=None,
                                          identity=Depends(auth.read)):
            """Download one retained voucher/GL integrity item as an immutable read projection."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"voucher_gl_integrity",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('journal_id')==str(journal_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的凭证总账核对记录，请核对日期、归属和凭证版本。')
            basis=item.get('basis') or result.get('basis','')
            problems='；'.join(item.get('problems') or []) or '当前凭证与总账明细可核对'
            rows=[['字段','内容','异常','计入依据'],
                  ['凭证',item.get('journal_code',''),'—',basis],
                  ['日期',item.get('posting_date',''),'—',basis],
                  ['状态',item.get('status',''),'—',basis],
                  ['来源原单',item.get('source_code',''),'—',basis],
                  ['来源类型',item.get('source_kind',''),'—',basis],
                  ['来源版本',item.get('source_version'),'—',basis],
                  ['借方',item.get('debit','0.00'),'—',basis],
                  ['贷方',item.get('credit','0.00'),'—',basis],
                  ['分录 / 总账明细',f"{item.get('entry_count',0)} / {item.get('gl_entry_count',0)}",'—',basis],
                  ['核对结论','异常' if item.get('problems') else '通过',problems,basis],
                  ['报告范围',f"{date_from} 至 {date_to}",'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'凭证总账核对报告',
                                        '凭证总账核对-'+(item.get('journal_code') or str(journal_id)),rows)

        @router.get("/inventory-valuation-integrity")
        def inventory_valuation_integrity(request:Request,date_from:str,date_to:str,
                                          organization:UUID|None=None,supplier:UUID|None=None,
                                          project:UUID|None=None,cost_center:UUID|None=None,
                                          identity=Depends(auth.read)):
            """Return stock movement/source/valuation integrity without repairing inventory history."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_valuation_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/inventory-valuation-integrity/detail/{movement_id}")
        def inventory_valuation_integrity_detail(movement_id:UUID,request:Request,date_from:str,date_to:str,
                                                 organization:UUID|None=None,supplier:UUID|None=None,
                                                 project:UUID|None=None,cost_center:UUID|None=None,
                                                 identity=Depends(auth.read)):
            """Return one retained stock movement valuation-integrity item without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_valuation_integrity",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(movement_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的库存流水估值核对记录，请核对日期、来源和流水版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/inventory-valuation-integrity/detail/{movement_id}/download/{format}")
        def inventory_valuation_integrity_download(movement_id:UUID,format:Literal["xlsx","html","md"],
                                                   request:Request,date_from:str,date_to:str,
                                                   organization:UUID|None=None,supplier:UUID|None=None,
                                                   project:UUID|None=None,cost_center:UUID|None=None,
                                                   identity=Depends(auth.read)):
            """Download one retained stock movement valuation-integrity item."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_valuation_integrity",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(movement_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的库存流水估值核对记录，请核对日期、来源和流水版本。')
            basis=item.get('basis') or result.get('basis','')
            problems='；'.join(item.get('problems') or []) or '当前库存流水、来源和存货凭证可核对'
            rows=[['字段','内容','异常','计入依据'],
                  ['流水ID',item.get('id',''),'—',basis],
                  ['日期',item.get('posting_date',''),'—',basis],
                  ['操作',item.get('operation',''),'—',basis],
                  ['品目',(item.get('item_code','')+' · '+item.get('item_name','')).strip(' ·'),'—',basis],
                  ['仓库',item.get('warehouse_name',''),'—',basis],
                  ['批次',item.get('lot_id',''),'—',basis],
                  ['数量',item.get('quantity','0.0000'),'—',basis],
                  ['金额',item.get('value','0.00'),'—',basis],
                  ['来源单',item.get('source_code',''),'—',basis],
                  ['来源版本',item.get('source_version'),'—',basis],
                  ['总账凭证',item.get('journal_id') or '未记账','—',basis],
                  ['凭证来源版本',item.get('journal_source_version'),'—',basis],
                  ['核对结论','异常' if item.get('problems') else '通过',problems,basis],
                  ['报告范围',f"{date_from} 至 {date_to}",'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'库存流水估值核对报告',
                                        '库存流水估值核对-'+(item.get('source_code') or str(movement_id)),rows)

        @router.get("/stock-correction-integrity")
        def stock_correction_integrity(request:Request,date_from:str,date_to:str,
                                       organization:UUID|None=None,supplier:UUID|None=None,
                                       project:UUID|None=None,cost_center:UUID|None=None,
                                       identity=Depends(auth.read)):
            """Return retained stock-correction source integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"stock_correction_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/inventory-position")
        def inventory_position(request:Request,as_of:str,
                               organization:UUID|None=None,supplier:UUID|None=None,
                               project:UUID|None=None,cost_center:UUID|None=None,
                               item_id:UUID|None=None,warehouse_id:UUID|None=None,
                               lot_id:str|None=None,identity=Depends(auth.read)):
            """Return an as-of stock position and retained lot/source trace without writes."""
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由采购、仓储、财务或审批人员查看库存余额。")
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_position",as_of=as_of,filters=filters,
                             item_id=str(item_id) if item_id else None,
                             warehouse_id=str(warehouse_id) if warehouse_id else None,lot_id=lot_id)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/inventory-position/detail/{item_id}")
        def inventory_position_detail(item_id:UUID,request:Request,as_of:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      warehouse_id:UUID|None=None,lot_id:str|None=None,
                                      identity=Depends(auth.read)):
            """Return one item's retained as-of inventory position without writes."""
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由采购、仓储、财务或审批人员查看库存余额。")
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_position",as_of=as_of,filters=filters,
                             item_id=str(item_id),warehouse_id=str(warehouse_id) if warehouse_id else None,lot_id=lot_id)
            items=result.get('items',[])
            if not items:
                raise Missing('没有找到当前权限范围内的库存品目余额，请核对日期、仓库、批次和归属。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'items':items,'item':items[0] if len(items)==1 else None,'as_of':as_of,
                    'filters':filters,'basis':result.get('basis',''),'totals':result.get('totals',{})}

        @router.get("/inventory-position/detail/{item_id}/download/{format}")
        def inventory_position_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,as_of:str,
                                        organization:UUID|None=None,supplier:UUID|None=None,
                                        project:UUID|None=None,cost_center:UUID|None=None,
                                        warehouse_id:UUID|None=None,lot_id:str|None=None,
                                        identity=Depends(auth.read)):
            """Download one retained item's as-of inventory position."""
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由采购、仓储、财务或审批人员下载库存余额报告。")
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"inventory_position",as_of=as_of,filters=filters,
                             item_id=str(item_id),warehouse_id=str(warehouse_id) if warehouse_id else None,lot_id=lot_id)
            items=result.get('items',[])
            if not items:
                raise Missing('没有找到当前权限范围内的库存品目余额，请核对日期、仓库、批次和归属。')
            basis=result.get('basis','')
            rows=[['品目','仓库','批次','数量','金额','来源单号','异常','计入依据']]
            for item in items:
                rows.append([item.get('item_code') or item.get('item_name',''),item.get('warehouse_name',''),item.get('lot_id',''),
                             item.get('quantity','0.0000'),item.get('value','0.00'),'、'.join(item.get('source_codes') or []),
                             '；'.join(item.get('problems') or []) or '当前库存余额可核对',basis])
            rows.append(['报告日期',as_of,'','','','','',json.dumps(filters,ensure_ascii=False,sort_keys=True)])
            return self._download_table(request,identity,format,'库存余额报告',
                                        '库存余额-'+(items[0].get('item_code') or str(item_id)),rows)

        @router.get("/native-purchase-bridge")
        def native_purchase_bridge(request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Project native office purchases into the ERP read model without copying facts."""
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由采购、财务或审批人员查看原生行政采购桥接。")
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"native_purchase_bridge",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/employee-advance-chain")
        def employee_advance_chain(request:Request,date_from:str,date_to:str,
                                   organization:UUID|None=None,supplier:UUID|None=None,
                                   project:UUID|None=None,cost_center:UUID|None=None,
                                   identity=Depends(auth.read)):
            """Return the read-only employee-advance source/funding/receivable audit."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"employee_advance_chain",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/employee-advance-chain/detail/{item_id}")
        def employee_advance_chain_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                          organization:UUID|None=None,supplier:UUID|None=None,
                                          project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"employee_advance_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(item_id)),None)
            if item is None: raise Missing('没有找到当前权限范围内的员工借款连续链路，请核对日期、归属和版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/employee-advance-chain/detail/{item_id}/download/{format}")
        def employee_advance_chain_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                            organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                            cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"employee_advance_chain",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==str(item_id)),None)
            if item is None: raise Missing('没有找到当前权限范围内的员工借款连续链路，请核对日期、归属和版本。')
            return self._download_integrity_item(request,identity,format,'员工借款连续链路报告','员工借款链路-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/employee-advance-source-integrity")
        def employee_advance_source_integrity(request:Request,date_from:str,date_to:str,
                                              organization:UUID|None=None,supplier:UUID|None=None,
                                              project:UUID|None=None,cost_center:UUID|None=None,
                                              identity=Depends(auth.read)):
            """Return native employee receivable/funding/legacy-adoption source integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"employee_advance_source_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/financial-close-integrity")
        def financial_close_integrity(request:Request,date_from:str,date_to:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      identity=Depends(auth.read)):
            """Return management-statement, profit-close and period-source readiness audit."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"financial_close_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/financial-close-integrity/{month}")
        def financial_close_integrity_detail(month:str,request:Request,date_from:str,date_to:str,
                                             organization:UUID|None=None,supplier:UUID|None=None,
                                             project:UUID|None=None,cost_center:UUID|None=None,
                                             identity=Depends(auth.read)):
            """Return one month-level close snapshot without changing period state."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"financial_close_integrity",date_from=date_from,date_to=date_to,filters=filters)
            if result.get('month')!=month:
                raise HTTPException(422,'结账月份与统计区间不一致，请重新选择。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':result,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/financial-close-integrity/{month}/download/{format}")
        def financial_close_integrity_download(month:str,format:Literal["xlsx","html","md"],
                                               request:Request,date_from:str,date_to:str,
                                               organization:UUID|None=None,supplier:UUID|None=None,
                                               project:UUID|None=None,cost_center:UUID|None=None,
                                               identity=Depends(auth.read)):
            """Download a month-level close snapshot without writing a report row."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"financial_close_integrity",date_from=date_from,date_to=date_to,filters=filters)
            if result.get('month')!=month:
                raise HTTPException(422,'结账月份与统计区间不一致，请重新选择。')
            self.require(identity)
            if not set(identity['roles']) & STAFF:
                raise HTTPException(403,'请由财务或审批人员下载结账完整性报告。')
            def value(raw):
                if raw is None or raw=='': return '—'
                if isinstance(raw,(list,tuple,set)): return '、'.join(value(x) for x in raw)
                if isinstance(raw,dict): return json.dumps(raw,ensure_ascii=False,sort_keys=True)
                return str(raw)
            statements=result.get('financial_statements') or {}
            balance=(statements.get('balance_sheet') or {}).get('closing') or {}
            profit=(statements.get('profit_loss') or {}).get('period') or {}
            bank=(result.get('bank_reconciliation') or {}).get('metrics') or {}
            problems='；'.join(result.get('problems') or []) or '当前结账链路可核对'
            rows=[['项目','内容','计入依据','异常'],
                  ['结账月份',result.get('month'),result.get('basis',''),'—'],
                  ['统计范围',f"{date_from} 至 {date_to}",value(filters),'—'],
                  ['试算平衡','通过' if result.get('trial_balanced') else '待核对',result.get('basis',''),problems if not result.get('trial_balanced') else '—'],
                  ['资产负债权益差额',result.get('statement_difference'),result.get('basis',''),problems if result.get('statement_difference') not in {'0','0.00','0.0000'} else '—'],
                  ['期末来源','可结账' if result.get('period_ready') else '待处理',result.get('basis',''),problems if not result.get('period_ready') else '—'],
                  ['损益结转',value(result.get('profit_close_codes')),result.get('basis',''),problems if result.get('profit_close_count')!=1 else '—'],
                  ['损益结转凭证来源版本',result.get('profit_close_journal_source_version'),result.get('basis',''),'—'],
                  ['银行对账可读','可读' if (result.get('bank_reconciliation') or {}).get('available') else '待核对',value(bank),'—'],
                  ['管理资产负债汇总',value({k:balance.get(k) for k in ('assets','liabilities','equity','difference')}),statements.get('basis',''),'—'],
                  ['管理收支利润汇总',value({k:profit.get(k) for k in ('income','expense','profit')}),statements.get('profit_basis',''),'—'],
                  ['异常',problems,result.get('basis',''),problems],]
            if format=='xlsx':
                raw=workbook([('财务结账完整性',rows)])
                mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            elif format=='md':
                lines=['# 财务结账完整性报告','',f'结账月份：{month}','', '| 项目 | 内容 | 计入依据 | 异常 |','| --- | --- | --- | --- |']
                for row in rows[1:]: lines.append('| '+' | '.join(value(x).replace('|','\\|').replace('\n',' ') for x in row)+' |')
                raw='\n'.join(lines).encode('utf-8');mime='text/markdown; charset=utf-8'
            else:
                head=''.join('<th>'+escape(str(x))+'</th>' for x in rows[0])
                body=''.join('<tr>'+''.join('<td>'+escape(value(x))+'</td>' for x in row)+'</tr>' for row in rows[1:])
                raw=('<!doctype html><meta charset="utf-8"><title>财务结账完整性</title><h1>财务结账完整性</h1><table border="1"><thead><tr>'+head+'</tr></thead><tbody>'+body+'</tbody></table>').encode('utf-8')
                mime='text/html; charset=utf-8'
            self.office.read_guard(request,identity,tuple(sorted(identity['roles'])))
            filename=f'财务结账完整性-{month}.{format}'
            return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe=''),'X-Content-SHA256':sha256(raw).hexdigest()})

        @router.get("/payroll-receipt-audit")
        def payroll_receipt_audit(request:Request,date_from:str,date_to:str,
                                  organization:UUID|None=None,supplier:UUID|None=None,
                                  project:UUID|None=None,cost_center:UUID|None=None,
                                  identity=Depends(auth.read)):
            """Return bounded payroll receipt linkage counts without employee rows."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"payroll_receipt_audit",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/supplier-refund-audit")
        def supplier_refund_audit(request:Request,date_from:str,date_to:str,
                                  organization:UUID|None=None,supplier:UUID|None=None,
                                  project:UUID|None=None,cost_center:UUID|None=None,
                                  identity=Depends(auth.read)):
            """Return historical supplier refund/original-payment integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"supplier_refund_audit",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-payment-integrity")
        def purchase_payment_integrity(request:Request,date_from:str,date_to:str,
                                       organization:UUID|None=None,supplier:UUID|None=None,
                                       project:UUID|None=None,cost_center:UUID|None=None,
                                       identity=Depends(auth.read)):
            """Return AP payment/refund and purchase-advance settlement integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_payment_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-reversal-integrity")
        def purchase_reversal_integrity(request:Request,date_from:str,date_to:str,
                                        organization:UUID|None=None,supplier:UUID|None=None,
                                        project:UUID|None=None,cost_center:UUID|None=None,
                                        identity=Depends(auth.read)):
            """Return purchase-side cancellation/request/reversal-journal integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_reversal_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-change-integrity")
        def purchase_change_integrity(request:Request,date_from:str,date_to:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      identity=Depends(auth.read)):
            """Return purchase-order change/snapshot/quotation integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_change_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/purchase-settlement-integrity")
        def purchase_settlement_integrity(request:Request,date_from:str,date_to:str,
                                          organization:UUID|None=None,supplier:UUID|None=None,
                                          project:UUID|None=None,cost_center:UUID|None=None,
                                          identity=Depends(auth.read)):
            """Return AP non-cash settlement adjustment integrity without writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"purchase_settlement_integrity",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        def integrity_detail(audit_kind,item_id,request,identity,date_from,date_to,filters):
            result=self.read(request,identity,audit_kind,date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('id')==item_id),None)
            if item is None:
                raise Missing('没有找到当前日期范围内的采购核对记录，请核对日期、归属和版本。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result,item

        @router.get("/supplier-refund-audit/detail/{item_id}")
        def supplier_refund_audit_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                         organization:UUID|None=None,supplier:UUID|None=None,
                                         project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('supplier_refund_audit',str(item_id),request,identity,date_from,date_to,filters)
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/supplier-refund-audit/detail/{item_id}/download/{format}")
        def supplier_refund_audit_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                           organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                           cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('supplier_refund_audit',str(item_id),request,identity,date_from,date_to,filters)
            return self._download_integrity_item(request,identity,format,'供应商退款来源核对报告','供应商退款核对-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/purchase-payment-integrity/detail/{item_id}")
        def purchase_payment_integrity_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                              organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                              cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_payment_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/purchase-payment-integrity/detail/{item_id}/download/{format}")
        def purchase_payment_integrity_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                                organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                                cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_payment_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return self._download_integrity_item(request,identity,format,'采购付款与预付款核对报告','采购付款核对-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/purchase-reversal-integrity/detail/{item_id}")
        def purchase_reversal_integrity_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                               organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                               cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_reversal_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/purchase-reversal-integrity/detail/{item_id}/download/{format}")
        def purchase_reversal_integrity_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                                 organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                                 cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_reversal_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return self._download_integrity_item(request,identity,format,'采购冲销与反向凭证核对报告','采购冲销核对-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/purchase-change-integrity/detail/{item_id}")
        def purchase_change_integrity_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                             organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                             cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_change_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/purchase-change-integrity/detail/{item_id}/download/{format}")
        def purchase_change_integrity_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                               organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                               cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_change_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return self._download_integrity_item(request,identity,format,'采购订单变更核对报告','采购订单变更核对-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/purchase-settlement-integrity/detail/{item_id}")
        def purchase_settlement_integrity_detail(item_id:UUID,request:Request,date_from:str,date_to:str,
                                                 organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                                 cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_settlement_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/purchase-settlement-integrity/detail/{item_id}/download/{format}")
        def purchase_settlement_integrity_download(item_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_from:str,date_to:str,
                                                   organization:UUID|None=None,supplier:UUID|None=None,project:UUID|None=None,
                                                   cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result,item=integrity_detail('purchase_settlement_integrity',str(item_id),request,identity,date_from,date_to,filters)
            return self._download_integrity_item(request,identity,format,'采购非现金结算核对报告','采购结算核对-'+(item.get('code') or str(item_id)),item,result,filters,f'{date_from} 至 {date_to}')

        @router.get("/cash-link-audit")
        def cash_link_audit(request:Request,date_from:str,date_to:str,identity=Depends(auth.read)):
            """Return bank-source to ERP cash-document linkage audit without writes."""
            result=self.read(request,identity,"cash_link_audit",date_from=date_from,date_to=date_to)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/cash-link-audit/detail/{item_id}")
        def cash_link_audit_detail(item_id:str,request:Request,date_from:str,date_to:str,
                                   identity=Depends(auth.read)):
            result=self.read(request,identity,"cash_link_audit",date_from=date_from,date_to=date_to)
            item=next((x for x in result.get('items',[]) if x.get('id')==item_id),None)
            if item is None:
                raise Missing('没有找到当前日期范围内的资金关联核对记录。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'basis':result.get('basis','')}

        @router.get("/cash-link-audit/detail/{item_id}/download/{format}")
        def cash_link_audit_download(item_id:str,format:Literal["xlsx","html","md"],request:Request,
                                     date_from:str,date_to:str,identity=Depends(auth.read)):
            result=self.read(request,identity,"cash_link_audit",date_from=date_from,date_to=date_to)
            item=next((x for x in result.get('items',[]) if x.get('id')==item_id),None)
            if item is None:
                raise Missing('没有找到当前日期范围内的资金关联核对记录。')
            basis=item.get('basis') or result.get('basis','');problems='；'.join(item.get('problems') or []) or '当前资金关联可核对'
            rows=[['字段','内容','异常','计入依据'],['类型',item.get('kind',''),'—',basis],['编号',item.get('code',''),'—',basis],
                  ['金额',item.get('amount','0.00'),'—',basis],['核对结论','异常' if item.get('problems') else '通过',problems,basis],
                  ['报告范围',f"{date_from} 至 {date_to}",'—',basis]]
            return self._download_table(request,identity,format,'银行资金关联核对报告','银行资金关联核对-'+item_id,rows)

        @router.get("/grni-reconciliation")
        def grni_reconciliation(request:Request,date_to:str,
                                organization:UUID|None=None,supplier:UUID|None=None,
                                project:UUID|None=None,cost_center:UUID|None=None,
                                identity=Depends(auth.read)):
            """Return the cutoff GRNI reconciliation for received purchase lines."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"grni_reconciliation",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/grni-reconciliation/detail/{item_key}")
        def grni_reconciliation_detail(item_key:str,request:Request,date_to:str,
                                       organization:UUID|None=None,supplier:UUID|None=None,
                                       project:UUID|None=None,cost_center:UUID|None=None,
                                       identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"grni_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if f"{x.get('receipt_id','')}:{x.get('receipt_line_id','')}"==item_key),None)
            if item is None: raise Missing('没有找到当前日期范围内的收货暂估核对记录。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/grni-reconciliation/detail/{item_key}/download/{format}")
        def grni_reconciliation_download(item_key:str,format:Literal["xlsx","html","md"],request:Request,date_to:str,
                                        organization:UUID|None=None,supplier:UUID|None=None,
                                        project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"grni_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if f"{x.get('receipt_id','')}:{x.get('receipt_line_id','')}"==item_key),None)
            if item is None: raise Missing('没有找到当前日期范围内的收货暂估核对记录。')
            basis=item.get('basis') or result.get('basis','');problems='；'.join(item.get('problems') or []) or '当前收货暂估关系可核对'
            rows=[['字段','内容','异常','计入依据'],['收货单',item.get('receipt_code',''),'—',basis],['收货行',item.get('receipt_line_id',''),'—',basis],['品目',item.get('item_name',''),'—',basis],['数量',item.get('quantity','0.0000'),'—',basis],['收货净额',item.get('received_net','0.00'),'—',basis],['应核销暂估',item.get('expected_grni','0.00'),'—',basis],['已核销暂估',item.get('cleared_grni','0.00'),'—',basis],['未核销暂估',item.get('open_grni','0.00'),problems,basis],['应付单',item.get('bill_codes') or [],problems,basis],['退货单',item.get('return_codes') or [],problems,basis],['总账凭证',item.get('journal_id') or '未记账',problems,basis],['报告日期',date_to,'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'收货暂估核对报告','收货暂估核对-'+item_key.replace(':','-'),rows)

        @router.get("/input-tax-reconciliation")
        def input_tax_reconciliation(request:Request,date_to:str,
                                     organization:UUID|None=None,supplier:UUID|None=None,
                                     project:UUID|None=None,cost_center:UUID|None=None,
                                     identity=Depends(auth.read)):
            """Return the cutoff AP input-tax reconciliation without tax-system writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"input_tax_reconciliation",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/input-tax-reconciliation/detail/{bill_id}")
        def input_tax_reconciliation_detail(bill_id:UUID,request:Request,date_to:str,
                                            organization:UUID|None=None,supplier:UUID|None=None,
                                            project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"input_tax_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('bill_id')==str(bill_id)),None)
            if item is None: raise Missing('没有找到当前日期范围内的进项税核对记录。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/input-tax-reconciliation/detail/{bill_id}/download/{format}")
        def input_tax_reconciliation_download(bill_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_to:str,
                                              organization:UUID|None=None,supplier:UUID|None=None,
                                              project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"input_tax_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('bill_id')==str(bill_id)),None)
            if item is None: raise Missing('没有找到当前日期范围内的进项税核对记录。')
            basis=item.get('basis') or result.get('basis','');problems='；'.join(item.get('problems') or []) or '当前进项税关系可核对'
            rows=[['字段','内容','异常','计入依据'],['应付单',item.get('bill_code',''),'—',basis],['发票号码',item.get('invoice_number',''),'—',basis],['发票税额',item.get('invoice_tax','0.00'),'—',basis],['退货冲回税额',item.get('return_tax','0.00'),'—',basis],['净进项税',item.get('net_input_tax','0.00'),problems,basis],['退货单',item.get('return_codes') or [],problems,basis],['总账凭证',item.get('journal_id') or '未记账',problems,basis],['报告日期',date_to,'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'进项税核对报告','进项税核对-'+(item.get('bill_code') or str(bill_id)),rows)

        @router.get("/output-tax-reconciliation")
        def output_tax_reconciliation(request:Request,date_to:str,
                                      organization:UUID|None=None,supplier:UUID|None=None,
                                      project:UUID|None=None,cost_center:UUID|None=None,
                                      identity=Depends(auth.read)):
            """Return the cutoff sales output-tax reconciliation without tax-system writes."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"output_tax_reconciliation",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/output-tax-reconciliation/detail/{delivery_id}")
        def output_tax_reconciliation_detail(delivery_id:UUID,request:Request,date_to:str,
                                             organization:UUID|None=None,supplier:UUID|None=None,
                                             project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"output_tax_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('delivery_id')==str(delivery_id)),None)
            if item is None: raise Missing('没有找到当前日期范围内的销项税核对记录。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_to':date_to,'filters':filters,'basis':result.get('basis','')}

        @router.get("/output-tax-reconciliation/detail/{delivery_id}/download/{format}")
        def output_tax_reconciliation_download(delivery_id:UUID,format:Literal["xlsx","html","md"],request:Request,date_to:str,
                                               organization:UUID|None=None,supplier:UUID|None=None,
                                               project:UUID|None=None,cost_center:UUID|None=None,identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items() if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"output_tax_reconciliation",date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('delivery_id')==str(delivery_id)),None)
            if item is None: raise Missing('没有找到当前日期范围内的销项税核对记录。')
            basis=item.get('basis') or result.get('basis','');problems='；'.join(item.get('problems') or []) or '当前销项税关系可核对'
            rows=[['字段','内容','异常','计入依据'],['交付单',item.get('delivery_code',''),'—',basis],['交付税额',item.get('delivery_tax','0.00'),'—',basis],['退回冲回税额',item.get('return_tax','0.00'),'—',basis],['净销项税',item.get('net_output_tax','0.00'),problems,basis],['退回单',item.get('return_codes') or [],problems,basis],['总账凭证',item.get('journal_id') or '未记账',problems,basis],['报告日期',date_to,'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'销项税核对报告','销项税核对-'+(item.get('delivery_code') or str(delivery_id)),rows)

        @router.get("/supplier-settlement")
        def supplier_settlement(request:Request,date_from:str,date_to:str,
                                organization:UUID|None=None,supplier:UUID|None=None,
                                project:UUID|None=None,cost_center:UUID|None=None,
                                identity=Depends(auth.read)):
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"supplier_settlement",date_from=date_from,date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/supplier-settlement/detail/{supplier_id}")
        def supplier_settlement_detail(supplier_id:UUID,request:Request,date_from:str,date_to:str,
                                       organization:UUID|None=None,supplier:UUID|None=None,
                                       project:UUID|None=None,cost_center:UUID|None=None,
                                       identity=Depends(auth.read)):
            """Return one supplier settlement projection without changing AP or payment history."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"supplier_settlement",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('supplier_id')==str(supplier_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的供应商结算记录，请核对日期、供应商和归属。')
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return {'item':item,'date_from':date_from,'date_to':date_to,'filters':filters,
                    'basis':result.get('basis','')}

        @router.get("/supplier-settlement/detail/{supplier_id}/download/{format}")
        def supplier_settlement_download(supplier_id:UUID,format:Literal["xlsx","html","md"],request:Request,
                                         date_from:str,date_to:str,organization:UUID|None=None,
                                         supplier:UUID|None=None,project:UUID|None=None,
                                         cost_center:UUID|None=None,identity=Depends(auth.read)):
            """Download one supplier settlement projection as a read-only report."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"supplier_settlement",date_from=date_from,date_to=date_to,filters=filters)
            item=next((x for x in result.get('items',[]) if x.get('supplier_id')==str(supplier_id)),None)
            if item is None:
                raise Missing('没有找到当前权限范围内的供应商结算记录，请核对日期、供应商和归属。')
            basis=item.get('basis') or result.get('basis','')
            problems='当前供应商结算关系可核对'
            rows=[['字段','内容','异常','计入依据'],
                  ['供应商',item.get('supplier',''),'—',basis],
                  ['供应商采购档案',item.get('supplier_profile_label','未补充供应商采购档案'),'—',basis],
                  ['应付单数',item.get('bill_count',0),'—',basis],
                  ['应付总额',item.get('total','0.00'),'—',basis],
                  ['已付款净额',item.get('paid','0.00'),'—',basis],
                  ['退货抵减',item.get('credit','0.00'),'—',basis],
                  ['非现金结算差额',item.get('settlement','0.00'),'—',basis],
                  ['未付',item.get('outstanding','0.00'),'—',basis],
                  ['待退款',item.get('refund_due','0.00'),'—',basis],
                  ['逾期未付',item.get('overdue','0.00'),'—',basis],
                  ['应付单',item.get('bill_codes') or [],problems,basis],
                  ['付款资金凭据',item.get('payment_references') or [],problems,basis],
                  ['预付资金凭据',item.get('advance_references') or [],problems,basis],
                  ['退货单',item.get('return_codes') or [],problems,basis],
                  ['总账凭证来源版本',item.get('journal_source_versions') or [],problems,basis],
                  ['报告范围',f"{date_from} 至 {date_to}",'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]]
            return self._download_table(request,identity,format,'供应商结算核对报告',
                                        '供应商结算核对-'+(item.get('supplier') or str(supplier_id)),rows)

        @router.get("/asset-repair-costs")
        def asset_repair_costs(request:Request,date_to:str,
                               organization:UUID|None=None,supplier:UUID|None=None,
                               project:UUID|None=None,cost_center:UUID|None=None,
                               identity=Depends(auth.read)):
            """Expose native repair cost facts for finance review without posting them."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_repair_costs",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/asset-inventories")
        def asset_inventories(request:Request,date_to:str,
                              organization:UUID|None=None,supplier:UUID|None=None,
                              project:UUID|None=None,cost_center:UUID|None=None,
                              identity=Depends(auth.read)):
            """Expose native physical-count status for finance and operations review."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"asset_inventories",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.get("/inventory-counts")
        def inventory_counts(request:Request,date_to:str,
                             organization:UUID|None=None,supplier:UUID|None=None,
                             project:UUID|None=None,cost_center:UUID|None=None,
                             identity=Depends(auth.read)):
            """Expose native consumable stock and count status as a read-only ERP projection."""
            filters={k:str(v) for k,v in locals().copy().items()
                     if k in {"organization","supplier","project","cost_center"} and v is not None}
            result=self.read(request,identity,"native_inventory",date_to=date_to,filters=filters)
            self.office.read_guard(request,identity,tuple(sorted(identity["roles"])))
            return result

        @router.post("/inventory-adjustments")
        def inventory_adjustment(body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            """Create a draft stock document bound to an exact native count version."""
            return self.change(request,identity,"create","stock_document",None,body)

        @router.get("/asset-repair-sources")
        def asset_repair_sources(request:Request,q:str=Query(default="",max_length=160),
                                 identity=Depends(auth.read)):
            return self.read(request,identity,"asset_repair_sources",q=q)

        @router.get("/asset-repair-sources/{asset_id}/{repair_id}")
        def asset_repair_source(asset_id:UUID,repair_id:UUID,request:Request,
                                identity=Depends(auth.read)):
            return self.read(request,identity,"asset_repair_source",
                             asset_id=str(asset_id),repair_id=str(repair_id))

        @router.get("/documents/{kind}")
        @router.get("/lists/{kind}")
        def listing(kind:Kind,request:Request,q:str=Query(default="",max_length=160),
                    status:str=Query(default="",max_length=30),before:UUID|None=None,
                    limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
            result=self.read(request,identity,"listing",kind=kind,q=q,status=status,
                             before=str(before) if before else None,limit=limit)
            result["items"]=[self.project(row) for row in result["items"]]
            return result

        @router.get("/receipt-basis/{receipt_id}")
        def receipt_basis(receipt_id:UUID,request:Request,posting_date:str,identity=Depends(auth.read)):
            return self.read(request,identity,"receipt_basis",receipt_id=str(receipt_id),posting_date=posting_date)

        @router.get('/sale-delivery-basis/{delivery_id}')
        def sale_delivery_basis(delivery_id:UUID,request:Request,identity=Depends(auth.read)):
            return self.read(request,identity,'sale_delivery_basis',delivery_id=str(delivery_id))

        @router.get("/record/{object_id}")
        def detail(object_id:UUID,request:Request,identity=Depends(auth.read)):
            result=self.read(request,identity,"detail",object_id=str(object_id))
            result["record"]=self.project(result["record"])
            return result

        # Typed operational surfaces keep the existing generic create/action
        # protocol as the write authority while making the core ERP chain
        # discoverable to frontends and integrations.  Each alias still uses
        # the same tenant, role, version and history checks as /documents and
        # /record; it does not create a second business data path.
        operational_surfaces=(
            ('/procurement/orders','order','采购订单'),
            ('/procurement/receipts','receipt','采购收货入库'),
            ('/procurement/returns','return','供应商退货'),
            ('/finance/bills','bill','应付发票'),
            ('/finance/payments','payment','采购付款与退款'),
            ('/finance/journals','journal','总账凭证'),
            ('/inventory/documents','stock_document','库存单据'),
            ('/inventory/corrections','stock_correction','库存单更正'),
        )
        def operational_list(kind):
            def endpoint(request:Request,q:str=Query(default='',max_length=160),
                         status:str=Query(default='',max_length=30),before:UUID|None=None,
                         limit:int=Query(default=50,ge=1,le=100),identity=Depends(auth.read)):
                return self._operational_list(request,identity,kind,q=q,status=status,
                                              before=str(before) if before else None,limit=limit)
            return endpoint
        def operational_detail(kind):
            def endpoint(record_id:UUID,request:Request,identity=Depends(auth.read)):
                return self._operational_detail(request,identity,kind,str(record_id))
            return endpoint
        def operational_download(kind,title):
            def endpoint(record_id:UUID,format:Literal['xlsx','html','md'],request:Request,
                         identity=Depends(auth.read)):
                return self._download_operational_record(request,identity,kind,str(record_id),format,title)
            return endpoint
        for path,kind,title in operational_surfaces:
            router.add_api_route(path,operational_list(kind),methods=['GET'],name=kind+'_operational_list')
            router.add_api_route(path+'/{record_id}',operational_detail(kind),methods=['GET'],name=kind+'_operational_detail')
            router.add_api_route(path+'/{record_id}/download/{format}',operational_download(kind,title),methods=['GET'],name=kind+'_operational_download')

        @router.get('/period-sources')
        def period_sources(request:Request,month:str=Query(pattern=r'^\d{4}-\d{2}$'),identity=Depends(auth.read)):
            return self.read(request,identity,'period_source_position',month=month)

        @router.get('/period-sources/{month}/detail/{source_key}')
        def period_source_detail(month:str,source_key:str,request:Request,identity=Depends(auth.read)):
            result=self.read(request,identity,'period_source_position',month=month)
            item=next((x for x in result.get('items',[]) if x.get('key')==source_key),None)
            if item is None:
                raise Missing('没有找到当前月份的期末来源记录，请刷新清单后重试。')
            return {'item':item,'month':month,'basis':result.get('basis',''),'pending_count':result.get('pending_count',0)}

        @router.get('/period-sources/{month}/detail/{source_key}/download/{format}')
        def period_source_download(month:str,source_key:str,format:Literal['xlsx','html','md'],request:Request,identity=Depends(auth.read)):
            result=self.read(request,identity,'period_source_position',month=month)
            item=next((x for x in result.get('items',[]) if x.get('key')==source_key),None)
            if item is None:
                raise Missing('没有找到当前月份的期末来源记录，请刷新清单后重试。')
            return self._download_integrity_item(request,identity,format,'期末来源核对报告','期末来源-'+month+'-'+source_key.replace(':','-'),item,result,{},month)

        @router.post("/create/{kind}")
        def create(kind:Kind,body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(request,identity,"create",kind,None,body)

        @router.post("/book/{operation}")
        def configure(operation:Literal["open_year","account_mapping","report"],body:BusinessCommand,
                      request:Request,identity=Depends(auth.write)):
            return self.change(request,identity,operation,"book",None,body)

        @router.post("/record/{kind}/{object_id}/actions/{operation}")
        def action(kind:Kind,object_id:UUID,operation:Literal["edit","submit","approve","return","cancel",
                   "register","close","reopen","withdraw","award","request_void","close_period","reopen_period"],
                   body:BusinessCommand,request:Request,identity=Depends(auth.write)):
            return self.change(request,identity,operation,kind,str(object_id),body)

        @router.post("/record/{kind}/{object_id}/originals")
        async def upload(kind:Kind,object_id:UUID,request:Request,x_command_key:str=Header(),
                         x_record_version:int=Header(),x_file_name:str=Header(),x_change_reason:str=Header(),
                         identity=Depends(auth.write)):
            self.require(identity)
            if kind in PAYROLL_DOCUMENTS and 'ADMIN' not in identity['roles']:
                raise HTTPException(403,'薪资原件请由有薪资资料权限的管理员保管和上传。')
            if kind not in DOCUMENTS or kind in {"void_request","period_request"}:
                raise HTTPException(422,"请从具体业务单据上传原件。")
            if request.headers.get("content-type")!="application/octet-stream":
                raise HTTPException(415,"请选择文件后上传。")
            try:
                body=EvidenceUpload(key=x_command_key,version=x_record_version,
                    filename=unquote(x_file_name,errors="strict"),reason=unquote(x_change_reason,errors="strict"))
            except (ValidationError,UnicodeError):
                raise HTTPException(422,"请核对文件名和上传说明。") from None
            raw=await request.body()
            def execute():
                self.require_write(identity,"edit",kind)
                evidence=self.evidence(kind,identity,allow_posted=kind=='bill')
                return self.project(protected_write(auth,office.lock,request,identity,
                    lambda guard:evidence.upload(str(object_id),body,raw,identity["username"],guard=guard),
                    extra_guard=lambda:(self.require_write(identity,"edit",kind),self.require_original(identity,kind))))
            return await run_in_threadpool(execute)

        @router.get("/record/{kind}/{object_id}/originals/{original_id}")
        def original(kind:Kind,object_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity);roles=tuple(sorted(identity["roles"]))
            if kind in PAYROLL_DOCUMENTS and 'ADMIN' not in identity['roles']:
                raise HTTPException(403,'薪资原件只向有薪资资料权限的管理员开放；核准汇总可在当前单据查看。')
            with self.service.store.connect() as db:
                unit=BusinessUnit(self.service.store,db,self.actor(identity))
                source=unit.get(str(object_id),kind);unit.readable(source)
                if source['data'].get('private_originals_policy')=='payroll_admin':unit.require('ADMIN')
                metadata,raw=self.evidence(kind,identity).read(str(object_id),str(original_id),db)
            office.read_guard(request,identity,roles)
            return Response(raw,media_type=metadata["mime"],headers={"Cache-Control":"no-store",
                "X-Content-Type-Options":"nosniff",
                "Content-Disposition":"attachment; filename*=UTF-8''"+quote(metadata["filename"],safe="")})

        @router.get('/cash-originals/{document_id}/{original_id}')
        def cash_original(document_id:UUID,original_id:UUID,request:Request,identity=Depends(auth.read)):
            self.require(identity);roles=tuple(sorted(identity['roles']))
            if not set(roles)&STAFF:raise HTTPException(403,'请由财务或审批人员查看本单资金依据。')
            from core.reimbursement_summary import _snapshot
            with self.service.store.readonly() as db:
                unit=self.service.unit(db,self.actor(identity));row=unit.get(str(document_id));unit.readable(row)
                if row['kind'] not in {PREFIX+'native_cash_journal',PREFIX+'native_cash_link'}:raise Missing('未找到本单资金依据。')
                d=row['data'];saved=next((x for x in d['native_originals'] if x['id']==str(original_id)),None)
                if not saved:raise Missing('原件不属于本次资金分类或关联。')
                if (d.get('target_kind')=='payroll_settlement' or d.get('private_originals_policy')=='payroll_admin') and 'ADMIN' not in roles:raise HTTPException(403,'薪资资金原件请由有薪资资料权限的管理员核对。')
            finance=self.service.finance_service;store=finance.store
            if store.mode!=self.service.store.mode:raise Conflict('原资金工作区不符，请先核对。')
            expected='finance'+(':production' if store.mode=='production' else '')+':cashbook'
            with _snapshot(store,expected) as db:
                cash=finance.entry(d['native_cash_id'],db)
                if cash['data'].get('office_tenant_id',identity['tenant_id'])!=identity['tenant_id']:raise Missing('未找到当前工作区的原资金。')
                metadata,raw=finance.files.read(cash['id'],str(original_id),db)
                if any(metadata[k]!=saved[k] for k in ('sha256','size','owner_id')):raise Conflict('原资金依据已变化，请保留本单并重新核对。')
            office.read_guard(request,identity,roles)
            return Response(raw,media_type=metadata['mime'],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(metadata['filename'],safe='')})

        @router.get("/reports/{report_id}/{format}")
        def download(report_id:UUID,format:Literal["xlsx","html","md"],request:Request,identity=Depends(auth.read)):
            self.require(identity)
            if not set(identity["roles"]) & STAFF:
                raise HTTPException(403,"请由财务或审批人员下载报告。")
            roles=tuple(sorted(identity["roles"]))
            with self.service.store.connect() as db:
                unit=BusinessUnit(self.service.store,db,self.actor(identity))
                row=unit.get(str(report_id),"report");file=row["data"]["files"][format]
                raw=base64.b64decode(file["content_base64"],validate=True)
                if len(raw)!=file["size"] or sha256(raw).hexdigest()!=file["sha256"]:
                    raise Conflict("报告完整性检查未通过，请保留记录并重新生成。")
            office.read_guard(request,identity,roles)
            mime={"xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                  "html":"text/html; charset=utf-8","md":"text/markdown; charset=utf-8"}[format]
            filename="采购与财务报告-"+row["data"]["code"]+"."+format
            return Response(raw,media_type=mime,headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                "Content-Disposition":"attachment; filename*=UTF-8''"+quote(filename,safe=""),
                "X-Content-SHA256":file["sha256"]})

    @staticmethod
    def _report_value(raw):
        if raw is None or raw=='': return '—'
        if isinstance(raw,(list,tuple,set)):
            return '、'.join(OfficeBusiness._report_value(x) for x in raw)
        if isinstance(raw,dict):
            return json.dumps(raw,ensure_ascii=False,sort_keys=True)
        return str(raw)

    def _operational_list(self,request,identity,kind,**kwargs):
        result=self.read(request,identity,'listing',kind=kind,**kwargs)
        result['items']=[self.project(row) for row in result.get('items',[])]
        result['surface']={'kind':kind,'read_only':True,'history_preserved':True}
        return result

    def _operational_detail(self,request,identity,kind,record_id):
        result=self.read(request,identity,'detail',object_id=record_id)
        record=result.get('record') or {}
        if record.get('kind')!=PREFIX+kind:
            raise Missing('当前业务入口与记录类型不一致，请从对应业务清单重新打开。')
        result['record']=self.project(record)
        result['surface']={'kind':kind,'read_only':True,'history_preserved':True}
        return result

    def _download_operational_record(self,request,identity,kind,record_id,format,title):
        result=self._operational_detail(request,identity,kind,record_id)
        record=result['record'];data=record.get('data') or {}
        basis='按当前租户、角色、记录版本、来源单据、审批和历史快照只读生成；导出不修改原单或历史。'
        status=data.get('status','待核对')
        rows=[['字段','内容','状态','计入依据'],
              ['记录编号',data.get('code',record_id),status,basis],
              ['记录类型',kind,'—',basis],
              ['当前版本',record.get('version',1),'—',basis],
              ['可办理动作',result.get('actions') or [],'—',basis],
              ['关联记录数',len(result.get('related') or []),'—',basis],
              ['历史修改数',len(result.get('history') or []),'—','原修改记录继续保留'],
              ['原件数量',len(result.get('originals') or []),'—','原件索引继续保留']]
        for key,value in sorted(data.items()):
            if key in {'schema','tenant_id','data_mode','created_at','created_by','updated_at','updated_by',
                       'history','originals','source_snapshot','files'}:continue
            rows.append([key,self._report_value(value),status,basis])
        return self._download_table(request,identity,format,title,title+'-'+str(data.get('code',record_id)),rows)

    def _download_integrity_item(self,request,identity,format,title,filename,item,result,filters,scope):
        basis=item.get('basis') or result.get('basis','')
        problems='；'.join(item.get('problems') or []) or '当前采购核对关系可核对'
        rows=[['字段','内容','异常','计入依据']]
        for key,value in item.items():
            if key in {'basis','problems'}:continue
            rows.append([key,value,problems if key in {'status','amount','journal_id','journal_source_version'} and item.get('problems') else '—',basis])
        rows.extend([['异常',item.get('problems') or '当前可核对',problems,basis],['报告范围',scope,'—',json.dumps(filters,ensure_ascii=False,sort_keys=True)]])
        return self._download_table(request,identity,format,title,filename,rows)

    def _download_table(self,request,identity,format,title,filename,rows):
        """Return a staff-only immutable xlsx/html/markdown projection.

        The source audit is computed before this helper is called. The helper
        only serializes that read projection and never inserts a report row or
        mutates stock, vouchers, source versions or history.
        """
        self.require(identity)
        if not set(identity['roles']) & STAFF:
            raise HTTPException(403,'请由财务或审批人员下载业务核对报告。')
        value=self._report_value
        if format=='xlsx':
            raw=workbook([(title,rows)])
            mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        elif format=='md':
            lines=[f'# {title}','','| '+' | '.join(value(x) for x in rows[0])+' |',
                   '| '+' | '.join('---' for _ in rows[0])+' |']
            lines.extend('| '+' | '.join(value(x).replace('|','\\|').replace('\n',' ') for x in row)+' |' for row in rows[1:])
            raw='\n'.join(lines).encode('utf-8');mime='text/markdown; charset=utf-8'
        else:
            header=''.join('<th>'+escape(value(x))+'</th>' for x in rows[0])
            body=''.join('<tr>'+''.join('<td>'+escape(value(x))+'</td>' for x in row)+'</tr>' for row in rows[1:])
            raw=(f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{escape(title)}</title>'
                 '<style>body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#202020}table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #ddd;padding:8px;vertical-align:top;white-space:pre-wrap}</style>'
                 f'<h1>{escape(title)}</h1><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></html>').encode('utf-8')
            mime='text/html; charset=utf-8'
        self.office.read_guard(request,identity,tuple(sorted(identity['roles'])))
        safe_filename=filename+'.'+format
        digest=sha256(raw).hexdigest()
        return Response(raw,media_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'Content-Disposition':"attachment; filename*=UTF-8''"+quote(safe_filename,safe=''),
            'X-Content-SHA256':digest})

    def require(self,identity):
        self.office.require()
        self.office.policy.principal(identity)
        if not set(identity["roles"]) & (STAFF|{"BUSINESS_USER"}):
            raise HTTPException(403,"当前账号尚无业务办理权限。")

    def require_write(self,identity,operation,kind):
        self.require(identity)
        allowed={"REVIEWER"} if operation in {"approve","return"} else (
            {"ADMIN"} if kind in CATALOGS|{"book"} and operation!="report" else {"ADMIN","OPERATOR"})
        if kind in {"requisition","quotation","order","order_change","sale_quotation","sale_order","sale_order_change"} and operation in {"create","edit","submit","cancel","withdraw","reopen","award"}:
            allowed.add("BUSINESS_USER")
        if operation=="report":
            allowed=STAFF
        if not set(identity["roles"]) & allowed:
            raise HTTPException(403,"此操作需要相应经办、审批或财务权限。")
        if kind=='payroll_settlement' and operation in {'approve','return'} and 'ADMIN' not in identity['roles']:
            raise HTTPException(403,'工资资金申请请由有薪资资料权限的审批人核对原件。')

    @staticmethod
    def require_original(identity,kind):
        if kind in PAYROLL_DOCUMENTS and 'ADMIN' not in identity['roles']:
            raise HTTPException(403,'薪资原件请由有薪资资料权限的管理员保管和上传。')

    @staticmethod
    def actor(identity):
        return {k:deepcopy(identity[k]) for k in ("tenant_id","username","display_name","roles")}

    def read(self,request,identity,operation,**kwargs):
        self.require(identity);roles=tuple(sorted(identity["roles"]))
        result=self.service.read(self.actor(identity),operation,**kwargs)
        self.office.read_guard(request,identity,roles)
        return result

    def change(self,request,identity,operation,kind,object_id,body):
        self.require_write(identity,operation,kind)
        result=protected_write(self.auth,self.office.lock,request,identity,
            lambda guard:self.service.execute(operation,kind,object_id,body,lambda:self.actor(identity),guard=guard),
            extra_guard=lambda:self.require_write(identity,operation,kind))
        return self.project(result)

    @staticmethod
    def project(row):
        result=deepcopy(row)
        if result["kind"]==PREFIX+"report":
            result["data"].pop("files",None);result["data"].pop("snapshot",None)
        return result

    def evidence(self,kind,identity,*,allow_posted=False):
        def check(row,db):
            self.require_original(identity,kind)
            unit=BusinessUnit(self.service.store,db,self.actor(identity))
            unit.readable(unit.get(row["id"],kind))
            if not (allow_posted and kind=='bill' and row['data'].get('status') in {'pending','approved','posted'}):
                unit.editable(row)
            if row['data'].get('private_originals_policy')=='payroll_admin':unit.require('ADMIN')
            if kind in {'period_source_review','obligation_conclusion','native_cash_journal','native_cash_link'}:unit.require('ADMIN','OPERATOR')
            else:unit.require("ADMIN","OPERATOR","BUSINESS_USER")
        store=BusinessEvidenceStore(self.service,kind,lambda:self.actor(identity))
        return RecordEvidence(store,PREFIX+kind,self.office.lock,upload_guard=check)

