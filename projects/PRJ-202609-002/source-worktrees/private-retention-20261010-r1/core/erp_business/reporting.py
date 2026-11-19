"""As-of financial/stock snapshots and immutable Chinese exports in the current Store."""
import base64
from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
from html import escape
from collections import defaultdict

from core.erp_attribution_documents import workbook
from core.store import Conflict, Missing, Store, encoded
from .repository import fields, day, identifier, PREFIX, STAFF, DIMENSIONS, SUPPLIER_PROFILE_FIELDS, timestamp
from .upstream_rules import ZERO, UNIT, decimal, money, quantity
from .catalog import DEFAULT_ACCOUNTS,OPTIONAL_ACCOUNTS

LABELS={"requisition":"采购需求","quotation":"供应商报价","order":"采购订单","receipt":"收货入库","bill":"应付发票","bill_correction":"应付发票更正","payment":"付款与退款",
        "return":"供应商退货","manual_journal":"记账凭证","stock_document":"库存单","stock_correction":"库存单更正",
        "void_request":"冲销申请","period_request":"月份结账申请","journal":"记账凭证",
        "fixed_asset":"资产财务卡片","asset_acquisition":"资产入账","asset_depreciation":"资产折旧",
        "asset_operation":"资产保管与处置办理","asset_disposal":"资产处置核销",
        "expense_accrual":"报销费用入账","expense_settlement":"报销资金入账",
        "customer":"客户资料","sale_quotation":"销售报价","sale_order":"销售订单","sale_order_change":"销售订单变更","sale_delivery":"销售交付",
        "sale_invoice":"销售发票登记","sale_return":"销售退回","sale_collection":"客户收款与退款"}
LABELS.update(budget='月度预算',budget_adjustment='预算调整',budget_usage='预算占用记录')
LABELS.update(payroll_accrual='薪资汇总入账',payroll_settlement='薪资付款与收回')
LABELS.update(social_rule='社保公积金规则',social_enrollment='员工参保基数',social_contribution='社保公积金缴费批次',social_settlement='社保公积金缴费结果')
LABELS.update(service_accrual='服务履约入账',service_credit='服务履约抵减')
LABELS.update(obligation_cash='公司资金归属入账',service_advance_apply='预付预收核销',sale_advance='客户预收与退款',sale_advance_apply='客户预收核销')
LABELS.update(order_change='采购订单变更')
LABELS.update(purchase_advance='采购预付与退回',purchase_advance_apply='采购预付核销')
LABELS.update(settlement_adjustment='非现金结算差额')
LABELS.update(expense_commitment='报销预算预留')
LABELS.update(profit_close='损益结转')
LABELS.update(obligation_conclusion='往来余量取消与最终结清')
LABELS.update(native_cash_journal='原资金分类入账',native_cash_link='原资金关联已有入账')
LABELS.update(period='会计月份')
LABELS.update(period_source_review='期末来源处理',period_source_receipt='期末来源核对记录')
LABELS.update(asset_repair='资产维修费用来源')
LABELS.update(asset_repair_accrual='资产维修费用应付')
LABELS.update(asset_repair_payment='资产维修付款与退款')
LABELS.update(employee_advance_expense_clearance='员工借款报销核销',employee_advance_payroll_offset='员工借款工资抵扣',employee_advance_legacy_adoption='旧员工借款采用')
STATES={"saved":"已保存","draft":"草稿","returned":"已退回","pending":"待审批","approved":"已批准",
        "posted":"已记账","cancelled":"已取消或冲销","closed":"已结束","rejected":"未通过",
        "open":"未结账","reversed":"已冲销","active":"启用","inactive":"停用","disposed":"已处置"}
STATES.update(reserved='预算预留',released='已释放')


class Reporting:
    @staticmethod
    def supplier_profile(reference):
        """Return a stable supplier-profile snapshot from a business reference.

        Older records have no profile field; the empty shape keeps exports and
        Agent consumers deterministic without rewriting those historical rows.
        """
        profile = (reference or {}).get('profile') or {}
        return {key: profile.get(key, '') for key in SUPPLIER_PROFILE_FIELDS}

    @classmethod
    def supplier_profile_label(cls, reference, *, mask_account=True):
        profile = cls.supplier_profile(reference)
        account = profile['bank_account']
        if mask_account and account:
            account = '****' + account[-4:] if len(account) > 4 else '****'
        return '；'.join(filter(None, [
            '税号：' + profile['tax_id'] if profile['tax_id'] else '',
            '地址：' + profile['address'] if profile['address'] else '',
            '结算条款：' + profile['payment_terms'] if profile['payment_terms'] else '',
            '账期：' + str(profile['payment_term_days']) + ' 天' if profile.get('payment_term_days') else '',
            '开户行：' + profile['bank_name'] if profile['bank_name'] else '',
            '收款账户：' + account if account else '',
        ])) or '未补充供应商采购档案'

    def active_at(self,row,as_of):
        d=row["data"]
        if d.get("posting_date","9999-12-31")>as_of:
            return False
        if d.get("status")=="posted":
            return True
        if d.get("status")=="cancelled" and d.get("void_request_id"):
            request=self.get(d["void_request_id"],"void_request")
            return request["data"]["posting_date"]>as_of
        return False

    def payable_at(self,as_of,filters=None):
        as_of=day(as_of)
        payments=[r for r in self.rows("payment") if self.active_at(r,as_of)]
        returns=[r for r in self.rows("return") if self.active_at(r,as_of)]
        paid=defaultdict(lambda:ZERO);credit=defaultdict(lambda:ZERO);adjustments=defaultdict(lambda:ZERO)
        for row in payments:
            sign=1 if row["data"]["direction"]=="pay" else -1
            for allocation in row["data"].get("allocations") or []:
                for part in allocation.get("slices") or []:
                    paid[(allocation["bill_id"],part["bill_line_id"])]+=sign*decimal(part["amount"])
        for kind in ('purchase_advance','purchase_advance_apply'):
            for row in self.rows(kind):
                if self.active_at(row,as_of):
                    for bill_id,line_id,amount in self.purchase_paid_effects(row):paid[(bill_id,line_id)]+=amount
        for row in returns:
            for line in row["data"].get("lines") or []:
                if line.get("bill_id"):
                    credit[(line["bill_id"],line["bill_line_id"])]+=decimal(line["net"])+decimal(line["tax"])
        for row in self.rows('settlement_adjustment'):
            d=row['data']
            if d['target_kind']=='bill' and self.active_at(row,as_of):
                sign=1 if d['direction']=='reduce_due' else -1
                for line in d.get('lines') or []:adjustments[(d['target_id'],line['source_line_id'])]+=sign*decimal(line['amount'])
        result=[]
        for bill in self.rows("bill"):
            if not self.active_at(bill,as_of):
                continue
            d=bill["data"];total=paid_total=credits=settlement=ZERO;included=0
            for line in d.get("lines") or []:
                line_references={**(d.get('references') or {}),**(line.get('references') or {})}
                if filters and any((line_references.get(k) or {}).get("id")!=v for k,v in filters.items() if v):
                    continue
                total+=decimal(line["net"])+decimal(line["tax"])
                paid_total+=paid[(bill["id"],line["id"])]
                credits+=credit[(bill["id"],line["id"])]
                settlement+=adjustments[(bill["id"],line["id"])]
                included+=1
            if not included:
                continue
            balance=total-paid_total-credits-settlement
            late=max((date.fromisoformat(as_of)-date.fromisoformat(d["due_date"])).days,0)
            references = d.get("references") or {}
            supplier_reference = references.get("supplier") or {}
            result.append({"id":bill["id"],"version":bill["version"],"code":d["code"],
                "invoice_number":d["invoice_number"],"supplier":supplier_reference.get("name", "历史供应商"),
                "supplier_id":supplier_reference.get("id"),"due_date":d["due_date"],
                "supplier_profile":self.supplier_profile(supplier_reference),
                "supplier_profile_label":self.supplier_profile_label(supplier_reference),
                "total":money(total),"paid":money(paid_total),"credit":money(credits),"settlement":money(settlement),"balance":money(balance),
                "outstanding":money(max(balance,ZERO)),"refund_due":money(max(-balance,ZERO)),
                "overdue_days":late,"basis":"按所选截止日发票、实际资金与预付核销、退货、非现金差额及冲销重建；各项分列一次",
                "included_lines":included})
        return result

    def supplier_settlement_at(self,date_from,date_to,filters=None):
        """Aggregate supplier AP settlement while retaining source-level references."""
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        bills=self.payable_at(date_to,filters);bill_by_id={x['id']:x for x in bills};supplier_names={x['supplier_id']:x['supplier'] for x in bills};supplier_profiles={x['supplier_id']:x.get('supplier_profile',{}) for x in bills};supplier_profile_labels={x['supplier_id']:x.get('supplier_profile_label','未补充供应商采购档案') for x in bills};activity=set();payment_refs=defaultdict(set);advance_refs=defaultdict(set);returns=defaultdict(set);journals=defaultdict(set);journal_versions=defaultdict(dict)
        def add_journal(supplier_id,row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return
            journals[supplier_id].add(journal_id)
            try:journal_versions[supplier_id][journal_id]=self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):journal_versions[supplier_id][journal_id]=None
        for bill in bills:
            bill_row=self.get(bill['id'],'bill')
            if date_from<=bill_row['data']['posting_date']<=date_to:
                activity.add(bill['supplier_id'])
            add_journal(bill['supplier_id'],bill_row)
        for row in self.rows('payment'):
            d=row['data']
            if not self.active_at(row,date_to) or not date_from<=d.get('posting_date','')<=date_to:continue
            for allocation in d.get('allocations',[]):
                bill=bill_by_id.get(allocation.get('bill_id'))
                if not bill:continue
                sid=bill['supplier_id'];activity.add(sid);payment_refs[sid].add(d['code']+'→'+(d.get('bank_reference') or '未登记'))
                payment_profile=d.get('supplier_reference') or {}
                if any(self.supplier_profile(payment_profile).values()) and not any((supplier_profiles.get(sid) or {}).values()):
                    supplier_profiles[sid]=self.supplier_profile(payment_profile)
                    supplier_profile_labels[sid]=self.supplier_profile_label(payment_profile)
                add_journal(sid,row)
        for row in self.rows('return'):
            d=row['data']
            if not self.active_at(row,date_to) or not date_from<=d.get('posting_date','')<=date_to:continue
            for line in d.get('lines',[]):
                bill=bill_by_id.get(line.get('bill_id'))
                if bill:
                    sid=bill['supplier_id'];activity.add(sid);returns[sid].add(d['code'])
                    add_journal(sid,row)
        for kind in ('purchase_advance','purchase_advance_apply'):
            for row in self.rows(kind):
                d=row['data']
                if not self.active_at(row,date_to) or not date_from<=d.get('posting_date','')<=date_to:continue
                sid=d.get('supplier_id') or (d.get('references') or {}).get('supplier',{}).get('id')
                if kind=='purchase_advance_apply':sid=(bill_by_id.get(d.get('bill_id')) or {}).get('supplier_id',sid)
                if not sid:continue
                refs=d.get('references') or {}
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                supplier_names[sid]=((d.get('references') or {}).get('supplier') or {}).get('name',supplier_names.get(sid,sid))
                candidate_profile=self.supplier_profile((d.get('references') or {}).get('supplier'))
                if any(candidate_profile.values()) and not any((supplier_profiles.get(sid) or {}).values()):
                    supplier_profiles[sid]=candidate_profile
                    supplier_profile_labels[sid]=self.supplier_profile_label((d.get('references') or {}).get('supplier'))
                activity.add(sid)
                if kind=='purchase_advance':advance_refs[sid].add(d['code']+'→'+(d.get('bank_reference') or '未登记'))
                add_journal(sid,row)
        from core.record_evidence import RecordEvidence
        evidence=RecordEvidence(self.store,PREFIX+'bill',None)
        result=[]
        for sid in sorted(activity):
            selected=[x for x in bills if x['supplier_id']==sid]
            supplier=supplier_names.get(sid,sid);result.append({'supplier_id':sid,'supplier':supplier,'supplier_profile':deepcopy(supplier_profiles.get(sid,{})),'supplier_profile_label':supplier_profile_labels.get(sid,'未补充供应商采购档案'),'bill_count':len(selected),
                'total':money(sum((decimal(x['total']) for x in selected),ZERO)),'paid':money(sum((decimal(x['paid']) for x in selected),ZERO)),
                'credit':money(sum((decimal(x['credit']) for x in selected),ZERO)),'settlement':money(sum((decimal(x.get('settlement','0')) for x in selected),ZERO)),
                'outstanding':money(sum((decimal(x['outstanding']) for x in selected),ZERO)),'refund_due':money(sum((decimal(x['refund_due']) for x in selected),ZERO)),
                'overdue':money(sum((decimal(x['outstanding']) for x in selected if x['overdue_days']>0),ZERO)),
                'bill_evidence_missing':sum(not any(not item.get('error') for item in evidence.metadata(self.get(x['id'],'bill'),self.db)) for x in selected),
                'bill_codes':[x['code'] for x in selected],'bill_ids':[x['id'] for x in selected],'payment_references':sorted(payment_refs[sid]),'advance_references':sorted(advance_refs[sid]),
                 'return_codes':sorted(returns[sid]),'journal_ids':sorted(journals[sid]),'journal_source_versions':[{'journal_id':journal_id,'version':journal_versions[sid].get(journal_id)} for journal_id in sorted(journals[sid])],
                'basis':'按所选日期内发生的发票、退货、付款、采购预付或预付核销动作聚合；截止日前余额保留，原单和历史不改写。'})
        return {'date_from':date_from,'date_to':date_to,'items':result,'basis':'供应商级应付结算汇总只聚合现有应付、退货、付款和采购预付来源，并保留应付来源中的供应商采购档案快照；不复制金额、不创建付款或凭证。'}

    def bill_evidence_at(self,as_of,filters=None):
        """List retained AP invoice originals at the reporting cutoff."""
        from core.record_evidence import RecordEvidence
        evidence = RecordEvidence(self.store, PREFIX + 'bill', None)
        result=[]
        for bill in self.rows('bill'):
            if not self.active_at(bill,as_of):
                continue
            if filters and not any(all((((bill['data'].get('references') or {}).get(k) or (line.get('references') or {}).get(k) or {}).get('id')==v)
                                       for k,v in filters.items() if v)
                                   for line in bill['data'].get('lines',[])):
                continue
            originals=evidence.metadata(bill,self.db)
            valid=[x for x in originals if not x.get('error')]
            result.append({'id':bill['id'],'version':bill['version'],'code':bill['data']['code'],
                'invoice_number':bill['data']['invoice_number'],'invoice_date':bill['data']['invoice_date'],
                'status':bill['data']['status'],'ready':bool(valid),'original_count':len(valid),
                'originals':deepcopy(originals),
                'basis':'应付发票原件由当前应付记录的原件入口保存；缺失或完整性异常只列待补证据，不改变原应付金额、审批或总账。'})
        return result

    def inventory_at(self,as_of,filters=None):
        as_of=day(as_of);lots={}
        items={r["id"]:r["data"] for r in self.rows("item")}
        warehouses={r["id"]:r["data"] for r in self.rows("warehouse")}
        for row in self.rows("stock_move"):
            d=row["data"]
            if d["posting_date"]>as_of:
                continue
            if filters:
                groups=[d.get('references') or {}]
                try:
                    source=self.get(d.get('source_id'));groups.append(source['data'].get('references') or {})
                    groups.extend(line.get('references') or {} for line in source['data'].get('lines',[]))
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    pass
                if not any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups):continue
            key=(d.get("item_id") or "历史品目",d.get("warehouse_id") or "历史仓库",d.get("lot_id") or "历史批次")
            value=lots.setdefault(key,{"quantity":ZERO,"value":ZERO,"source_codes":set(),"source_ids":set()})
            value["quantity"]+=decimal(d.get("quantity","0"),scale=UNIT,signed=True)
            value["value"]+=decimal(d.get("value","0"),signed=True)
            value["source_codes"].add(d.get("source_code","历史库存流水"))
            if d.get('source_id'):value['source_ids'].add(d.get('source_id'))
        result=[]
        for (item_id,warehouse_id,lot_id),values in lots.items():
            product=items.get(item_id,{});warehouse=warehouses.get(warehouse_id,{})
            problems=[]
            if not product:problems.append('库存品目资料已删除或不可读；仍保留历史数量和金额')
            if not warehouse:problems.append('库存仓库资料已删除或不可读；仍保留历史数量和金额')
            if values['quantity']<ZERO:problems.append('库存数量为负')
            if values['value']<ZERO:problems.append('库存金额为负')
            if values['quantity']==ZERO and values['value']!=ZERO:problems.append('库存数量已清但金额未清')
            result.append({"item_id":item_id,"item_code":product.get("code",'历史品目'),"item_name":product.get("name",'历史品目'),
                "unit":product.get("unit",''),"warehouse_id":warehouse_id,"warehouse_name":warehouse.get("name",'历史仓库'),
                "lot_id":lot_id,"quantity":quantity(values["quantity"]),"value":money(values["value"]),
                "source_codes":sorted(values["source_codes"]),'source_ids':sorted(values['source_ids']),'problems':problems})
        return result

    def inventory_position_at(self,as_of,filters=None,*,item_id=None,warehouse_id=None,lot_id=None):
        """Return an as-of inventory position with retained lot/source trace.

        This is a read-only inquiry over the same valued stock movements used
        by the business summary.  It does not create an inventory document,
        recalculate or rewrite a cost, or collapse historical lots.  Optional
        item/warehouse/lot filters only narrow the returned projection.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        as_of=day(as_of)
        rows=self.inventory_at(as_of,filters)
        if item_id:rows=[x for x in rows if x['item_id']==item_id]
        if warehouse_id:rows=[x for x in rows if x['warehouse_id']==warehouse_id]
        if lot_id:rows=[x for x in rows if x['lot_id']==lot_id]
        total_quantity=sum((decimal(x['quantity'],scale=UNIT) for x in rows),ZERO)
        total_value=sum((decimal(x['value']) for x in rows),ZERO)
        return {'as_of':as_of,'items':rows,'item_count':len(rows),
            'problem_count':sum(bool(x.get('problems')) for x in rows),
            'totals':{'quantity':quantity(total_quantity),'value':money(total_value)},
            'filters':{'item_id':item_id,'warehouse_id':warehouse_id,'lot_id':lot_id,**(filters or {})},
            'basis':'按截至日期的保留库存流水重建品目、仓库和批次余额；数量、金额、来源单号和历史异常只读展示，不新增库存办理或改写原流水。'}

    def native_purchase_at(self,date_from,date_to,filters=None):
        """Project native office purchases into the ERP read model.

        The office purchase ledger remains authoritative.  This bridge only
        reads its retained procurement history and, when available, the
        existing finance reconciliation; it never creates ERP orders, stock
        moves, AP documents or cash entries from a native purchase row.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        finance=getattr(self,'finance_service',None)
        admin=getattr(getattr(finance,'people',None),'admin',None) if finance else None
        if not finance or not admin or admin.mode!=self.store.mode:
            return {'available':False,'filter_supported':not bool(filters),'items':[],'problem_count':0,'date_from':date_from,'date_to':date_to,
                'basis':'原生行政采购台账与当前 ERP 工作区模式不一致，未猜测迁移或复制采购事实。'}
        if filters and any(filters.values()):
            return {'available':True,'filter_supported':False,'items':[],'problem_count':0,'date_from':date_from,'date_to':date_to,
                'filters':dict(filters),'basis':'原生行政采购尚未保存 ERP 组织、供应商、项目或成本中心归属快照；归属筛选不纳入原生采购金额，避免把未绑定记录错误计入。'}
        purchases=getattr(getattr(finance,'people',None),'purchases',None)
        erp_cash_index=defaultdict(list)
        for kind in ('native_cash_journal','native_cash_link'):
            for cash_row in self.rows(kind):
                cash_data=cash_row['data']
                if cash_data.get('native_purchase_id') and cash_data.get('status') not in {'cancelled','rejected'}:
                    erp_cash_index[cash_data['native_purchase_id']].append(cash_row)
        result=[];problem_count=0
        # Report-only read: never reserve the native admin writer from inside a report.
        with admin.readonly() as adb:
            raw_rows=adb.execute("SELECT * FROM records WHERE kind='purchase' ORDER BY rowid DESC").fetchall()
            for raw in raw_rows:
                row=admin.row(raw);d=row['data'];owner=d.get('office_owner') if isinstance(d.get('office_owner'),dict) else {}
                tenant=owner.get('tenant_id') or d.get('office_tenant_id')
                if tenant and tenant!=self.tenant:continue
                procurement=d.get('procurement') or {}
                history=procurement.get('history') or []
                dates=[str(x.get('occurred_on',''))[:10] for x in history if x.get('occurred_on')]
                if dates and not any(date_from<=value<=date_to for value in dates):continue
                problems=[]
                if not dates:problems.append('原生采购缺少可用于范围筛选的办理日期')
                try:
                    totals=purchases.totals(procurement) if purchases else {'accepted_value':'0.00'}
                except Exception as exc:
                    totals={'accepted_value':'0.00'};problems.append('原生采购金额无法重建：'+str(exc))
                finance_view=None
                if purchases and procurement:
                    try:finance_view=finance.summary(row,adb,read_only=True)
                    except Exception as exc:problems.append('原生采购财务核对不可读取：'+str(exc))
                order=procurement.get('order') or {}
                expected=(finance_view or {}).get('expected',totals.get('accepted_value','0.00'))
                paid=(finance_view or {}).get('paid','0.00');refunded=(finance_view or {}).get('refunded','0.00')
                net_paid=(finance_view or {}).get('net_paid','0.00')
                problems.extend((finance_view or {}).get('problems',[]))
                erp_cash_rows=erp_cash_index.get(row['id'],[])
                erp_cash_codes=sorted({x['data'].get('code','') for x in erp_cash_rows if x['data'].get('code')})
                erp_journal_ids=sorted({x['data'].get('journal_id') or x['data'].get('linked_journal_id') for x in erp_cash_rows
                                        if x['data'].get('journal_id') or x['data'].get('linked_journal_id')})
                if finance_view and (decimal(paid)!=ZERO or decimal(refunded)!=ZERO) and not erp_cash_rows:
                    problems.append('原生采购已有付款或退款事实，但 ERP 未发现对应原资金/总账关联')
                refs=[x for x in procurement.get('references',[]) if x.get('status')=='active']
                item={'id':row['id'],'version':row['version'],'code':d.get('code',''),'title':d.get('title',''),
                    'status':d.get('status',''),'financial_status':procurement.get('financial_status','pending'),
                    'amount':d.get('amount','0.00'),'expected':expected,'paid':paid,'refunded':refunded,
                    'net_paid':net_paid,'difference':(finance_view or {}).get('difference','0.00'),
                    'unsettled':money(max(decimal(expected)-decimal(net_paid),ZERO)),
                    'erp_cash_count':len(erp_cash_rows),'erp_cash_codes':erp_cash_codes,'erp_journal_ids':erp_journal_ids,
                    'settled_current':bool((finance_view or {}).get('settled_current')),
                    'order_status':order.get('status',''),'order_date':order.get('occurred_on') or order.get('ordered_on',''),
                    'history_count':len(history),'source_ids':[x.get('source',{}).get('id') for x in refs if x.get('source',{}).get('id')],
                    'source_kinds':sorted({x.get('source',{}).get('kind','') for x in refs if x.get('source',{}).get('kind')}),
                    'problems':sorted(set(str(x) for x in problems if x)),
                    'basis':'原生行政采购台账、验收历史及现有财务核对结果的只读投影；不把原生采购自动复制为 ERP 订单、库存、应付或付款。'}
                if item['problems']:problem_count+=1
                result.append(item)
        return {'available':True,'filter_supported':True,'items':result,'problem_count':problem_count,
            'date_from':date_from,'date_to':date_to,
            'totals':{'expected':money(sum((decimal(x['expected']) for x in result),ZERO)),
                      'paid':money(sum((decimal(x['paid']) for x in result),ZERO)),
                      'refunded':money(sum((decimal(x['refunded']) for x in result),ZERO)),
                      'unsettled':money(sum((max(decimal(x['expected'])-decimal(x['net_paid']),ZERO) for x in result),ZERO))},
            'basis':'按当前公司归属读取原生行政采购的需求、报价、订单、验收、退货、原件和财务核对投影；原生记录、原件、修改审批历史和财务分配不被复制或改写。'}

    def inventory_valuation_integrity_at(self,date_from,date_to,filters=None):
        """Audit valued stock movements, source documents and inventory GL without rewriting history."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        items={row['id']:{**row['data'],'_version':row['version']} for row in self.rows('item')}
        warehouses={row['id']:{**row['data'],'_version':row['version']} for row in self.rows('warehouse')}
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        all_moves=[row for row in self.rows('stock_move',status='posted')
                   if row['data'].get('posting_date','')<=date_to]

        def scoped(move):
            if not filters:return True
            data=move['data'];groups=[data.get('references') or {}]
            try:
                source=self.get(data.get('source_id'))
                groups.append(source['data'].get('references') or {})
                groups.extend(line.get('references') or {} for line in source['data'].get('lines',[]))
            except (Missing,TypeError,KeyError,ValueError):
                pass
            return any(all((group.get(key) or {}).get('id')==value
                           for key,value in filters.items() if value) for group in groups)

        selected=[row for row in all_moves if date_from<=row['data'].get('posting_date','')<=date_to and scoped(row)]
        if not selected:
            return {'items':[],'problem_count':0,'movement_count':0,'date_from':date_from,'date_to':date_to,
                    'totals':{'quantity':'0.0000','value':'0.00'},
                    'basis':'按所选期间和归属读取库存流水；没有符合条件的已记账库存流水，不推断库存已完成核对。'}

        # Rebuild every lot from the beginning of the retained history so a
        # period slice cannot hide an earlier negative quantity or value.
        running=defaultdict(lambda:{'quantity':ZERO,'value':ZERO})
        total_running=defaultdict(lambda:{'quantity':ZERO})
        negative_ids=set();balance_mismatch_ids=set()
        timeline=sorted(all_moves,key=lambda row:(row['data'].get('posting_date',''),row.get('created_at',''),row['id']))
        for row in timeline:
            data=row['data'];key=(data.get('item_id'),data.get('warehouse_id'),data.get('lot_id'))
            position=running[key]
            position['quantity']+=decimal(data.get('quantity','0'),scale=UNIT,signed=True)
            position['value']+=decimal(data.get('value','0'),signed=True)
            total_position=total_running[(data.get('item_id'),data.get('warehouse_id'))]
            total_position['quantity']+=decimal(data.get('quantity','0'),scale=UNIT,signed=True)
            if position['quantity']<ZERO or position['value']<ZERO or position['quantity']==ZERO and position['value']!=ZERO:
                negative_ids.add(row['id'])
            if data.get('balance_quantity') not in (None,'') and data.get('balance_quantity')!=quantity(total_position['quantity']):
                balance_mismatch_ids.add(row['id'])

        source_moves=defaultdict(list)
        for row in all_moves:
            source_moves[row['data'].get('source_id')].append(row)
        source_problems={};source_journals={};source_journal_versions={};source_snapshots={}
        valid_operations={'purchase_receipt','supplier_return','sale_delivery','sale_return','issue','loss','transfer','transfer_in','gain','opening','reversal'}
        positive_operations={'purchase_receipt','sale_return','transfer_in','gain','opening'}
        negative_operations={'supplier_return','sale_delivery','issue','loss','transfer'}
        for source_id,moves in source_moves.items():
            problems=[];source=None
            try:
                source=self.get(source_id)
            except (Missing,TypeError,KeyError,ValueError):
                problems.append('库存流水来源原单不存在或不可读')
            values=sum((decimal(row['data'].get('value','0'),signed=True) for row in moves),ZERO)
            if source is not None:
                sd=source['data']
                is_reversal=any(row['data'].get('operation')=='reversal' for row in moves)
                target=None
                if is_reversal:
                    reversal_kind=source['kind']
                    if reversal_kind not in {PREFIX+'void_request',PREFIX+'stock_correction'} or sd.get('status')!='approved':
                        problems.append('库存反向流水来源不是已批准的冲销或库存更正申请')
                    target_kind=sd.get('target_kind') or ('stock_document' if reversal_kind==PREFIX+'stock_correction' else None)
                    try:
                        target=self.get(sd.get('target_id'),target_kind)
                    except (Missing,TypeError,KeyError,ValueError,Conflict):
                        problems.append('库存反向流水缺少可读取的原库存单')
                    if target is not None:
                        td=target['data']
                        if td.get('status')!='cancelled':problems.append('库存反向流水原单尚未冲销')
                        if sd.get('target_code') and sd.get('target_code')!=td.get('code'):
                            problems.append('冲销申请保存的库存原单编号不一致')
                        if sd.get('result_target_version') is not None and sd.get('result_target_version')!=target['version']:
                            problems.append('冲销申请保存的库存原单结果版本不一致')
                    if any(row['data'].get('source_code')!=sd.get('code') for row in moves):
                        problems.append('库存反向流水保存的更正或冲销申请编号不一致')
                else:
                    source_cancelled_valid=False
                    if sd.get('status')=='cancelled':
                        correction_id=sd.get('correction_request_id')
                        if correction_id:
                            try:
                                correction=self.get(correction_id,'stock_correction');cd=correction['data']
                                source_cancelled_valid=cd.get('status')=='approved' and cd.get('target_id')==source['id']
                            except (Missing,TypeError,KeyError,ValueError,Conflict):
                                source_cancelled_valid=False
                            if not source_cancelled_valid:problems.append('库存流水来源原单已取消但缺少已批准库存更正申请')
                        else:
                            try:
                                void=self.get(sd.get('void_request_id'),'void_request')
                                source_cancelled_valid=void['data'].get('status')=='approved'
                            except (Missing,TypeError,KeyError,ValueError,Conflict):
                                source_cancelled_valid=False
                            if not source_cancelled_valid:problems.append('库存流水来源原单已取消但缺少已批准冲销申请')
                    elif sd.get('status')!='posted':
                        problems.append('库存流水来源原单不是已记账状态')
                    if any(row['data'].get('source_code')!=sd.get('code') for row in moves):
                        problems.append('库存流水保存的来源编号与原单不一致')
                for move in moves:
                    saved_kind=move['data'].get('source_kind')
                    if saved_kind is None:
                        problems.append('库存流水缺少来源类型')
                    elif saved_kind!=source['kind']:
                        problems.append('库存流水来源类型与原单不一致')
                    saved_version=move['data'].get('source_version')
                    if type(saved_version) is not int or saved_version<1:
                        problems.append('库存流水缺少来源原单版本')
                    elif saved_version>source['version']:
                        problems.append('库存流水来源原单版本高于当前记录')
                snapshot_source=target if is_reversal and target is not None and target['kind']==PREFIX+'stock_document' else source if source['kind']==PREFIX+'stock_document' else None
                if snapshot_source is not None:
                    snapshot_data=snapshot_source['data']
                    source_snapshots[source_id]=next((line for line in snapshot_data.get('lines',[])
                                                      if line.get('item_id') in {m['data'].get('item_id') for m in moves}
                                                      and line.get('warehouse_id') in {m['data'].get('warehouse_id') for m in moves}),{})
                    for line in snapshot_data.get('lines',[]):
                        item_id=line.get('item_id');warehouse_id=line.get('warehouse_id')
                        if item_id and item_id in items:
                            if type(line.get('item_version')) is not int:
                                problems.append('库存单缺少品目来源版本快照')
                            elif line['item_version']>items[item_id].get('_version',0):
                                problems.append('库存单品目来源版本高于当前资料')
                        if warehouse_id and warehouse_id in warehouses:
                            if type(line.get('warehouse_version')) is not int:
                                problems.append('库存单缺少仓库来源版本快照')
                            elif line['warehouse_version']>warehouses[warehouse_id].get('_version',0):
                                problems.append('库存单仓库来源版本高于当前资料')
                        target_id=line.get('to_warehouse_id')
                        if target_id:
                            target=warehouses.get(target_id)
                            if not target:
                                problems.append('调入仓库来源不存在或不可读')
                            elif type(line.get('to_warehouse_version')) is not int:
                                problems.append('库存单缺少调入仓库来源版本快照')
                            elif line['to_warehouse_version']>target.get('_version',0):
                                problems.append('库存单调入仓库来源版本高于当前资料')
                journal_id=sd.get('reversal_journal_id') if is_reversal else sd.get('journal_id')
                if not journal_id:problems.append('库存流水来源原单缺少总账凭证')
                else:
                    try:
                        journal=self.get(journal_id,'journal');source_journals[source_id]=journal_id
                        jd=journal['data']
                        source_journal_versions[source_id]=jd.get('source_version')
                        if jd.get('status')!='posted':problems.append('库存流水来源凭证不是已记账状态')
                        if jd.get('source_id')!=source_id or jd.get('source_kind')!=source['kind'] or jd.get('source_code')!=sd.get('code'):
                            problems.append('库存流水来源凭证与原单来源不一致')
                        if jd.get('source_version') is not None and (type(jd['source_version']) is not int or jd['source_version']<1 or jd['source_version']>source['version']):
                            problems.append('库存流水来源凭证来源版本缺失或高于当前原单')
                        if any(move['data'].get('posting_date')!=jd.get('posting_date') for move in moves):
                            problems.append('库存流水日期与来源凭证日期不一致')
                        if is_reversal:
                            target_journal=(target['data'].get('journal_id') if target is not None else None)
                            if target_journal and jd.get('reverses_id')!=target_journal:
                                problems.append('库存反向凭证未指向原库存来源凭证')
                        entries=journal['data'].get('entries') or []
                        debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
                        credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
                        if debit_total!=credit_total:
                            problems.append('库存来源凭证借贷合计不平')
                        gl_value=sum((decimal(entry.get('debit','0'))-decimal(entry.get('credit','0'))
                                      for entry in entries if accounts.get(entry.get('account'))=='inventory'),ZERO)
                        if gl_value!=values:
                            problems.append('库存流水金额与凭证存货科目变动不一致')
                    except (Missing,TypeError,KeyError,ValueError):
                        problems.append('库存流水来源凭证不存在或不可读')
            source_problems[source_id]=problems

        result=[];problem_count=0;total_qty=ZERO;total_value=ZERO
        for row in selected:
            data=row['data'];problems=list(source_problems.get(data.get('source_id'),[]));operation=data.get('operation','')
            quantity_value=decimal(data.get('quantity','0'),scale=UNIT,signed=True)
            value=decimal(data.get('value','0'),signed=True)
            if operation not in valid_operations:problems.append('库存流水操作类型不受支持')
            if quantity_value==ZERO or value!=ZERO and (quantity_value>ZERO)!=(value>ZERO):
                problems.append('库存数量与金额方向不一致')
            if operation in positive_operations and quantity_value<ZERO:problems.append('入库类库存流水数量方向错误')
            if operation in negative_operations and quantity_value>ZERO:problems.append('出库类库存流水数量方向错误')
            if row['id'] in negative_ids:problems.append('该流水会造成批次数量或金额为负')
            if row['id'] in balance_mismatch_ids:problems.append('保存的批次余额与按历史流水重建结果不一致')
            item=items.get(data.get('item_id'),{});warehouse=warehouses.get(data.get('warehouse_id'),{})
            source_snapshot=source_snapshots.get(data.get('source_id'),{})
            if not item:problems.append('库存品目不存在或不可读')
            if not warehouse:problems.append('库存仓库不存在或不可读')
            if problems:problem_count+=1
            total_qty+=quantity_value;total_value+=value
            result.append({'id':row['id'],'posting_date':data.get('posting_date',''),'operation':operation,
                'source_id':data.get('source_id'),'source_kind':data.get('source_kind'),'source_code':data.get('source_code',''),
                'source_version':data.get('source_version'),
                'item_id':data.get('item_id'),'item_code':item.get('code',''),'item_name':item.get('name',''),
                'warehouse_id':data.get('warehouse_id'),'warehouse_name':warehouse.get('name',''),
                'source_item_version':source_snapshot.get('item_version'),'source_warehouse_version':source_snapshot.get('warehouse_version'),
                'source_to_warehouse_version':source_snapshot.get('to_warehouse_version'),'source_to_warehouse_name':source_snapshot.get('to_warehouse_name',''),
                'lot_id':data.get('lot_id',''),'quantity':quantity(quantity_value),'value':money(value),
                 'journal_id':source_journals.get(data.get('source_id')),'journal_source_version':source_journal_versions.get(data.get('source_id')),'problems':problems,
                'basis':'按保留库存流水、来源原单、批次历史余额和总账存货科目变动重建；只读报告不改写原流水、原单、凭证或历史报告。'})
        return {'items':result,'problem_count':problem_count,'movement_count':len(result),
            'date_from':date_from,'date_to':date_to,
            'totals':{'quantity':quantity(total_qty),'value':money(total_value)},
            'basis':'库存价值完整性审计覆盖采购收货、供应商退货、销售出库/退回、领用/盘亏/调拨、盘盈和期初登记；逐笔核对来源凭证、方向、批次余额及存货科目金额，不按缺失来源补造库存。'}

    def stock_correction_integrity_at(self,date_from,date_to,filters=None):
        """Audit retained stock-correction requests and replacement postings."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(line.get('references') or {} for line in data.get('lines',[]) if isinstance(line,dict))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value) for group in groups)

        def reference_ids(value):
            return {key:((item or {}).get('id') if isinstance(item,dict) else item)
                    for key,item in (value or {}).items()}

        def line_core(line):
            return {key:line.get(key) for key in ('id','item_id','warehouse_id','lot_id','quantity','to_warehouse_id','unit_cost')
                    if key in line}

        result=[];problem_count=0
        for row in self.rows('stock_correction'):
            data=row['data'];when=data.get('posting_date','')
            if not date_from<=when<=date_to or not scoped(data):continue
            issues=[];target=None;replacement=None
            try:target=self.get(data.get('target_id'),'stock_document')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('库存更正原库存单不存在或不可读')
            status=data.get('status','')
            if status in {'draft','pending','returned'}:
                issues.append('库存更正申请尚未完成审批或记账')
            elif status=='approved':
                if target is not None:
                    td=target['data']
                    if td.get('status')!='cancelled':issues.append('原库存单未保存为已取消状态')
                    if td.get('correction_request_id')!=row['id']:issues.append('原库存单未指向当前更正申请')
                    if data.get('result_target_version')!=target['version']:issues.append('原库存单结果版本与更正申请不一致')
                    if data.get('target_code') and data.get('target_code')!=td.get('code'):issues.append('更正申请保存的原库存编号不一致')
                try:replacement=self.get(data.get('replacement_id'),'stock_document')
                except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('库存更正替换库存单不存在或不可读')
                if replacement is not None:
                    rd=replacement['data']
                    if rd.get('status')!='posted':issues.append('替换库存单不是已记账状态')
                    if rd.get('correction_request_id')!=row['id']:issues.append('替换库存单未指向当前更正申请')
                    if rd.get('correction_of')!=data.get('target_id'):issues.append('替换库存单未指向原库存单')
                    if rd.get('operation')!=data.get('operation') or rd.get('posting_date')!=data.get('posting_date'):
                        issues.append('替换库存单类型或日期与更正申请不一致')
                    if reference_ids(rd.get('references'))!=reference_ids(data.get('references')):
                        issues.append('替换库存单归属与更正申请不一致')
                    if [line_core(x) for x in rd.get('lines',[])]!=[line_core(x) for x in data.get('lines',[])]:
                        issues.append('替换库存单明细与更正申请不一致')
                reversal_journal=None
                try:reversal_journal=self.get(data.get('reversal_journal_id'),'journal')
                except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('库存更正缺少反向总账凭证')
                if reversal_journal is not None:
                    jd=reversal_journal['data'];target_journal=target['data'].get('journal_id') if target else None
                    if jd.get('status')!='posted' or jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind']:
                        issues.append('反向总账凭证来源与库存更正申请不一致')
                    if jd.get('source_code')!=data.get('code'):issues.append('反向总账凭证来源编号与更正申请不一致')
                    if target_journal and jd.get('reverses_id')!=target_journal:issues.append('反向总账凭证未指向原库存凭证')
                original_moves=[x for x in self.rows('stock_move') if x['data'].get('source_id')==data.get('target_id')]
                reversal_moves=[x for x in self.rows('stock_move') if x['data'].get('source_id')==row['id'] and x['data'].get('operation')=='reversal']
                expected=sorted((x['data'].get('item_id'),x['data'].get('warehouse_id'),x['data'].get('lot_id'),
                                 quantity(-decimal(x['data'].get('quantity','0'),scale=UNIT,signed=True)),
                                 money(-decimal(x['data'].get('value','0'),signed=True))) for x in original_moves)
                actual=sorted((x['data'].get('item_id'),x['data'].get('warehouse_id'),x['data'].get('lot_id'),
                               x['data'].get('quantity'),x['data'].get('value')) for x in reversal_moves)
                if expected!=actual:issues.append('反向库存流水未逐行反转原库存流水')
            elif status not in {'cancelled'}:
                issues.append('库存更正状态不受支持')
            if issues:problem_count+=1
            result.append({'id':row['id'],'code':data.get('code',''),'status':status,
                'posting_date':when,'target_id':data.get('target_id'),'target_code':data.get('target_code',''),
                'target_version':data.get('target_version'),'result_target_version':data.get('result_target_version'),
                'replacement_id':data.get('replacement_id'),'replacement_code':data.get('replacement_code',''),
                'reversal_journal_id':data.get('reversal_journal_id'),'problems':sorted(set(issues)),
                'basis':'按库存更正申请、原库存单版本、原库存流水、反向总账凭证和替换库存单逐项核对；不修改库存、凭证或历史报告。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'库存更正来源完整性审计覆盖申请状态、原单取消关系、替换库存单明细、反向库存流水、反向总账凭证和版本链；异常只进入工作台、Agent、报告和期末来源，不自动修复。'}

    def grni_reconciliation_at(self,as_of,filters=None):
        """Reconcile received inventory, uninvoiced returns and GRNI clearing."""
        as_of=day(as_of)
        receipts=[r for r in self.rows('receipt') if self.active_at(r,as_of)]
        returns=[r for r in self.rows('return') if self.active_at(r,as_of)]
        bills=[r for r in self.rows('bill') if self.active_at(r,as_of)]
        bill_lines=defaultdict(list);seen_bill_lines=set()
        for bill in bills:
            for line in bill['data'].get('lines',[]):
                bill_lines[(line.get('receipt_id'),line.get('receipt_line_id'))].append((bill,line))
        return_lines=defaultdict(list)
        for returned in returns:
            for line in returned['data'].get('lines',[]):
                return_lines[(line.get('receipt_id'),line.get('receipt_line_id'))].append((returned,line))
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_source_version(row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def grni_journal_problems(row,label,debit_expected,credit_expected):
            data=row['data'];jid=data.get('journal_id')
            if not jid:return [label+'缺少总账凭证']
            try:
                journal=self.get(jid,'journal');jd=journal['data'];entries=jd.get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'总账凭证不存在或不可读']
            problems=[]
            if jd.get('status')!='posted':problems.append(label+'总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                problems.append(label+'总账凭证来源不一致')
            source_version=jd.get('source_version')
            if source_version is not None and (type(source_version) is not int or source_version<1 or source_version>row['version']):
                problems.append(label+'总账凭证来源版本缺失或高于当前原单')
            if jd.get('posting_date')!=data.get('posting_date'):
                problems.append(label+'总账凭证日期与业务日期不一致')
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            if debit!=credit:problems.append(label+'总账凭证借贷合计不平')
            grni_debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))=='grni'),ZERO)
            grni_credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))=='grni'),ZERO)
            if grni_debit!=decimal(debit_expected) or grni_credit!=decimal(credit_expected):
                problems.append(label+'GRNI科目借贷方向或金额与业务重建不一致')
            return problems
        receipt_journal_problems={receipt['id']:grni_journal_problems(
            receipt,'收货GRNI',sum((decimal(line.get('net','0')) for line in receipt['data'].get('lines',[])),ZERO),ZERO)
            for receipt in receipts}
        bill_journal_problems={bill['id']:grni_journal_problems(
            bill,'应付发票GRNI',sum((decimal(line.get('clearing','0')) for line in bill['data'].get('lines',[])),ZERO),ZERO)
            for bill in bills}
        return_journal_problems=defaultdict(list)
        for returned in returns:
            unbilled_total=sum((decimal(line.get('inventory_net','0')) for line in returned['data'].get('lines',[]) if not line.get('bill_id')),ZERO)
            issues=grni_journal_problems(returned,'供应商退货GRNI',unbilled_total,ZERO)
            for line in returned['data'].get('lines',[]):
                return_journal_problems[(line.get('receipt_id'),line.get('receipt_line_id'))].extend(issues)
        result=[];expected_total=cleared_total=open_total=ZERO
        for receipt in receipts:
            rd=receipt['data']
            for line in rd.get('lines',[]):
                refs=line.get('references') or rd.get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):
                    continue
                key=(receipt['id'],line['id'])
                source_net=decimal(line.get('net','0'))
                unbilled_returns=sum((decimal(item.get('inventory_net','0')) for _,item in return_lines[key] if not item.get('bill_id')),ZERO)
                clearing=sum((decimal(item.get('clearing','0')) for bill,item in bill_lines[key]),ZERO)
                bill_codes=[]
                for bill,item in bill_lines[key]:
                    seen_bill_lines.add((bill['id'],item['id']))
                    bill_codes.append(bill['data']['code'])
                return_codes=[row['data']['code'] for row,_ in return_lines[key]]
                expected=max(source_net-unbilled_returns,ZERO)
                open_amount=expected-clearing
                problems=[]
                if not rd.get('journal_id'):problems.append('收货缺少入库凭证')
                problems.extend(receipt_journal_problems.get(receipt['id'],[]))
                problems.extend(return_journal_problems.get(key,[]))
                for bill,item in bill_lines[key]:
                    problems.extend(bill_journal_problems.get(bill['id'],[]))
                if unbilled_returns>source_net:problems.append('未开票退货金额超过收货暂估')
                if open_amount<ZERO:problems.append('发票核销暂估超过可核销收货金额')
                expected_total+=expected;cleared_total+=clearing;open_total+=open_amount
                linked_versions=[(bill['data'].get('code','')+'：'+(str(journal_source_version(bill)) if journal_source_version(bill) is not None else '历史缺来源版本')) for bill,_ in bill_lines[key] if bill['data'].get('journal_id')]
                linked_versions.extend((returned['data'].get('code','')+'：'+(str(journal_source_version(returned)) if journal_source_version(returned) is not None else '历史缺来源版本')) for returned,_ in return_lines[key] if returned['data'].get('journal_id'))
                result.append({'receipt_id':receipt['id'],'receipt_code':rd['code'],'receipt_version':receipt['version'],
                    'receipt_line_id':line['id'],'item_name':line.get('item_name',''),'quantity':line.get('quantity','0.000000'),
                    'received_net':money(source_net),'unbilled_return':money(unbilled_returns),'expected_grni':money(expected),
                    'cleared_grni':money(clearing),'open_grni':money(open_amount),'bill_codes':sorted(set(bill_codes)),
                    'return_codes':sorted(set(return_codes)),'journal_id':rd.get('journal_id'),'journal_source_version':journal_source_version(receipt),'linked_journal_source_versions':sorted(set(linked_versions)),'problems':problems,
                    'basis':'收货净额扣除未开票退货后形成应核销暂估；应付发票只按保存的 clearing 金额冲销 GRNI，已开票退货单独冲减应付。'})
        for bill in bills:
            for line in bill['data'].get('lines',[]):
                if (bill['id'],line['id']) in seen_bill_lines:continue
                refs=line.get('references') or bill['data'].get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                orphan_clearing=decimal(line.get('clearing','0'))
                cleared_total+=orphan_clearing
                open_total-=orphan_clearing
                result.append({'receipt_id':line.get('receipt_id',''),'receipt_code':line.get('receipt_code','未找到收货'),
                    'receipt_version':line.get('receipt_version',''),'receipt_line_id':line.get('receipt_line_id',''),
                    'item_name':line.get('item_name',''),'quantity':line.get('quantity','0.000000'),'received_net':'0.00',
                    'unbilled_return':'0.00','expected_grni':'0.00','cleared_grni':money(orphan_clearing),
                    'open_grni':money(-orphan_clearing),'bill_codes':[bill['data']['code']],
                    'return_codes':[],'journal_id':bill.get('data',{}).get('journal_id'),'journal_source_version':journal_source_version(bill),'linked_journal_source_versions':[],'problems':['应付明细缺少有效收货来源',*bill_journal_problems.get(bill['id'],[])],
                    'basis':'应付发票明细未找到截止日有效收货来源，不能把其 clearing 金额认定为已闭合的收货暂估。'})
        return {'as_of':as_of,'items':result,'totals':{'expected_grni':money(expected_total),
            'cleared_grni':money(cleared_total),'open_grni':money(open_total),
            'problem_count':sum(bool(x['problems']) for x in result)},
            'basis':'只读截止日有效收货、未开票退货和应付发票 clearing 关系；原收货、退货、应付凭证和总账历史不改写。'}

    def input_tax_reconciliation_at(self,as_of,filters=None):
        """Reconcile AP input tax, supplier-return reversals and the tax control account."""
        as_of=day(as_of)
        bills=[r for r in self.rows('bill') if self.active_at(r,as_of)]
        bill_by_id={r['id']:r for r in bills};return_tax=defaultdict(lambda:ZERO);return_codes=defaultdict(set)
        return_problems=defaultdict(list);checked_return_journals=set()
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_source_version(row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def tax_journal_problems(row,label,purpose,debit_expected,credit_expected):
            data=row['data'];jid=data.get('journal_id')
            if not jid:return [label+'缺少总账凭证']
            try:
                journal=self.get(jid,'journal');jd=journal['data'];entries=jd.get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'总账凭证不存在或不可读']
            problems=[]
            if jd.get('status')!='posted':problems.append(label+'总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                problems.append(label+'总账凭证来源不一致')
            source_version=jd.get('source_version')
            if source_version is not None and (type(source_version) is not int or source_version<1 or source_version>row['version']):
                problems.append(label+'总账凭证来源版本缺失或高于当前原单')
            if jd.get('posting_date')!=data.get('posting_date'):
                problems.append(label+'总账凭证日期与业务日期不一致')
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            if debit!=credit:problems.append(label+'总账凭证借贷合计不平')
            tax_debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
            tax_credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
            if tax_debit!=decimal(debit_expected) or tax_credit!=decimal(credit_expected):
                problems.append(label+purpose+'科目借贷方向或金额与税额不一致')
            return problems
        problems=[]
        for returned in self.rows('return'):
            if not self.active_at(returned,as_of):continue
            for line in returned['data'].get('lines',[]):
                bill_id=line.get('bill_id')
                if not bill_id:continue
                bill=bill_by_id.get(bill_id)
                if bill is None:
                    problems.append(returned['data']['code']+' 关联的应付发票不存在或不在截止范围')
                    continue
                refs=line.get('references') or bill['data'].get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                return_tax[bill_id]+=decimal(line.get('tax','0'));return_codes[bill_id].add(returned['data']['code'])
                if returned['id'] not in checked_return_journals:
                    return_tax_total=sum((decimal(x.get('tax','0')) for x in returned['data'].get('lines',[]) if x.get('bill_id')),ZERO)
                    journal_problems=tax_journal_problems(returned,'供应商退货进项税','input_tax',ZERO,return_tax_total)
                    for target_bill_id in {x.get('bill_id') for x in returned['data'].get('lines',[]) if x.get('bill_id')}:
                        return_problems[target_bill_id].extend(journal_problems)
                    checked_return_journals.add(returned['id'])
        rows=[];invoice_tax=credit_tax=ZERO
        for bill in bills:
            d=bill['data'];tax=ZERO;included=0
            for line in d.get('lines',[]):
                refs=line.get('references') or d.get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                tax+=decimal(line.get('tax','0'));included+=1
            if not included:continue
            credit=return_tax[bill['id']];invoice_tax+=tax;credit_tax+=credit
            row_problems=[]
            if not d.get('journal_id'):row_problems.append('应付发票缺少进项税凭证')
            if credit>tax:row_problems.append('退货冲回税额超过原发票税额')
            full_tax=sum((decimal(line.get('tax','0')) for line in d.get('lines',[])),ZERO)
            row_problems.extend(tax_journal_problems(bill,'应付发票进项税','input_tax',full_tax,ZERO))
            row_problems.extend(return_problems[bill['id']])
            return_versions=sorted(set(returned['data'].get('code','')+'：'+(str(journal_source_version(returned)) if journal_source_version(returned) is not None else '历史缺来源版本') for returned in self.rows('return') if self.active_at(returned,as_of) and any(x.get('bill_id')==bill['id'] for x in returned['data'].get('lines',[]) if x.get('bill_id')) and returned['data'].get('journal_id')))
            rows.append({'bill_id':bill['id'],'bill_code':d['code'],'bill_version':bill['version'],
                'invoice_number':d.get('invoice_number',''),'invoice_tax':money(tax),'return_tax':money(credit),
                'net_input_tax':money(tax-credit),'return_codes':sorted(return_codes[bill['id']]),
                'journal_id':d.get('journal_id'),'journal_source_version':journal_source_version(bill),'return_journal_source_versions':return_versions,'problems':row_problems,
                'basis':'按截止日有效应付发票税额扣除已记账供应商退货冲回；不读取外部税务申报状态，不自动确认抵扣资格。'})
        return {'as_of':as_of,'items':rows,'totals':{'invoice_tax':money(invoice_tax),'return_tax':money(credit_tax),
            'net_input_tax':money(invoice_tax-credit_tax),'problem_count':len(problems)+sum(bool(x['problems']) for x in rows)},
            'problems':sorted(set(problems)),
            'basis':'只读当前账套的应付发票、已记账退货和进项税凭证关系；原发票、退货、凭证及历史报告不改写。'}

    def output_tax_reconciliation_at(self,as_of,filters=None):
        """Reconcile posted sales delivery tax, customer returns and output tax GL."""
        as_of=day(as_of)
        deliveries=[r for r in self.rows('sale_delivery') if self.active_at(r,as_of)]
        delivery_by_id={r['id']:r for r in deliveries};return_tax=defaultdict(lambda:ZERO);return_codes=defaultdict(set)
        return_problems=defaultdict(list);checked_return_journals=set()
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_source_version(row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def tax_journal_problems(row,label,purpose,debit_expected,credit_expected):
            data=row['data'];jid=data.get('journal_id')
            if not jid:return [label+'缺少总账凭证']
            try:
                journal=self.get(jid,'journal');jd=journal['data'];entries=jd.get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'总账凭证不存在或不可读']
            problems=[]
            if jd.get('status')!='posted':problems.append(label+'总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                problems.append(label+'总账凭证来源不一致')
            source_version=jd.get('source_version')
            if source_version is not None and (type(source_version) is not int or source_version<1 or source_version>row['version']):
                problems.append(label+'总账凭证来源版本缺失或高于当前原单')
            if jd.get('posting_date')!=data.get('posting_date'):
                problems.append(label+'总账凭证日期与业务日期不一致')
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            if debit!=credit:problems.append(label+'总账凭证借贷合计不平')
            tax_debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
            tax_credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
            if tax_debit!=decimal(debit_expected) or tax_credit!=decimal(credit_expected):
                problems.append(label+purpose+'科目借贷方向或金额与税额不一致')
            return problems
        problems=[]
        for returned in self.rows('sale_return'):
            if not self.active_at(returned,as_of):continue
            for line in returned['data'].get('lines',[]):
                delivery_id=line.get('delivery_id');delivery=delivery_by_id.get(delivery_id)
                if delivery is None:
                    problems.append(returned['data']['code']+' 关联的销售交付不存在或不在截止范围')
                    continue
                refs=line.get('references') or delivery['data'].get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                return_tax[delivery_id]+=decimal(line.get('tax','0'));return_codes[delivery_id].add(returned['data']['code'])
                if returned['id'] not in checked_return_journals:
                    return_tax_total=sum((decimal(x.get('tax','0')) for x in returned['data'].get('lines',[])),ZERO)
                    journal_problems=tax_journal_problems(returned,'销售退回销项税','output_tax',return_tax_total,ZERO)
                    for target_delivery_id in {x.get('delivery_id') for x in returned['data'].get('lines',[]) if x.get('delivery_id')}:
                        return_problems[target_delivery_id].extend(journal_problems)
                    checked_return_journals.add(returned['id'])
        rows=[];delivery_tax=credit_tax=ZERO
        for delivery in deliveries:
            d=delivery['data'];tax=ZERO;included=0
            for line in d.get('lines',[]):
                refs=line.get('references') or d.get('references',{})
                if filters and any((refs.get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
                tax+=decimal(line.get('tax','0'));included+=1
            if not included:continue
            credit=return_tax[delivery['id']];delivery_tax+=tax;credit_tax+=credit
            row_problems=[]
            if not d.get('journal_id'):row_problems.append('销售交付缺少销项税凭证')
            if credit>tax:row_problems.append('销售退回冲回税额超过原交付税额')
            full_tax=sum((decimal(line.get('tax','0')) for line in d.get('lines',[])),ZERO)
            row_problems.extend(tax_journal_problems(delivery,'销售交付销项税','output_tax',ZERO,full_tax))
            row_problems.extend(return_problems[delivery['id']])
            return_versions=sorted(set(returned['data'].get('code','')+'：'+(str(journal_source_version(returned)) if journal_source_version(returned) is not None else '历史缺来源版本') for returned in self.rows('sale_return') if self.active_at(returned,as_of) and any(x.get('delivery_id')==delivery['id'] for x in returned['data'].get('lines',[]) if x.get('delivery_id')) and returned['data'].get('journal_id')))
            rows.append({'delivery_id':delivery['id'],'delivery_code':d['code'],'delivery_version':delivery['version'],
                'delivery_tax':money(tax),'return_tax':money(credit),'net_output_tax':money(tax-credit),
                'return_codes':sorted(return_codes[delivery['id']]),'journal_id':d.get('journal_id'),'journal_source_version':journal_source_version(delivery),'return_journal_source_versions':return_versions,'problems':row_problems,
                'basis':'按截止日有效销售交付税额扣除已记账客户退回冲回；销售发票登记只保留来源，不重复生成销项税凭证。'})
        return {'as_of':as_of,'items':rows,'totals':{'delivery_tax':money(delivery_tax),'return_tax':money(credit_tax),
            'net_output_tax':money(delivery_tax-credit_tax),'problem_count':len(problems)+sum(bool(x['problems']) for x in rows)},
            'problems':sorted(set(problems)),
            'basis':'只读当前账套的销售交付、销售退回和销项税凭证关系；原交付、退回、凭证和历史报告不改写。'}

    def native_inventory_at(self,as_of,filters=None):
        """Read the native consumable stocktake projection without copying stock facts."""
        as_of=day(as_of)
        native=getattr(getattr(self.finance_service,'people',None),'stock',None) if self.finance_service else None
        if native is None:
            return {'available':False,'filter_supported':not bool(filters),'date_to':as_of,'items':[],
                    'basis':'当前工作区未连接原生耗材库存来源，不推断库存数量或盘点状态。'}
        if native.store.mode!=self.store.mode:
            raise Conflict('原生耗材库存工作区与业务账套不一致，请先核对工作区。')
        if filters and any(filters.values()):
            return {'available':True,'filter_supported':False,'date_to':as_of,'items':[],
                    'basis':'原生耗材库存只按当前公司读取，未保存 ERP 组织、供应商、项目或成本中心归属；归属筛选不纳入原生库存数量。'}
        adjustments=defaultdict(list)
        for document in self.rows('stock_document'):
            source=document['data'].get('native_stock_source') or {}
            if document['data'].get('status')!='cancelled' and source.get('stock_id') and source.get('count_id'):
                adjustments[(source['stock_id'],source['count_id'])].append(document)
        rows=[]
        # Pure read of the native admin store. The business transaction may already
        # hold this file attached, so a second BEGIN IMMEDIATE would wait on itself.
        with native.store.readonly() as db:
            raw_rows=db.execute("SELECT * FROM records WHERE kind='stock_item' AND (json_extract(data,'$.office_tenant_id') IS NULL OR json_extract(data,'$.office_tenant_id')=?) ORDER BY rowid",(self.tenant,)).fetchall()
            for raw in raw_rows:
                row=native.store.row(raw);data=row['data'];history=list(data.get('history',[]))
                usable=[event for event in history if event.get('occurred_on','')<=as_of]
                current_qty=sum((Decimal(lot.get('remaining','0')) for lot in data.get('lots',[])),ZERO)
                prior_qty=Decimal(usable[-1].get('after','0')) if usable else ZERO
                count=data.get('count') or {};count_on=count.get('occurred_on','')
                count_view=count if count_on and count_on<=as_of else {}
                replenishment=data.get('replenishment') or {};replenishment_on=replenishment.get('due','')
                replenishment_view=replenishment if replenishment_on and replenishment_on<=as_of else {}
                minimum=Decimal(data.get('minimum','0'));target=Decimal(data.get('target','0'))
                expected=Decimal(count_view['expected']) if count_view.get('expected') not in (None,'') else None
                counted=Decimal(count_view['counted']) if count_view.get('counted') not in (None,'') else None
                count_difference=counted-expected if counted is not None and expected is not None else ZERO
                linked=adjustments.get((row['id'],count_view.get('id')),[])
                adjustment_status='ERP调整已记账' if any(x['data'].get('status')=='posted' for x in linked) else 'ERP调整办理中' if linked else '待核准盘点' if count_view.get('status')=='pending' else '待形成ERP调整' if count_view.get('status')=='resolved' and count_difference else '无需调整' if count_view.get('status')=='resolved' else '已撤销' if count_view.get('status')=='cancelled' else '未盘点'
                linked_adjustment=next((x for x in reversed(linked) if x['data'].get('status')=='posted'),None) or (linked[-1] if linked else None)
                rows.append({'id':row['id'],'version':row['version'],'code':data.get('code',''),'title':data.get('title',''),
                    'specification':data.get('specification',''),'unit':data.get('unit',''),'location':data.get('location',''),
                    'status':data.get('status',''),'current_quantity':quantity(current_qty),'as_of_quantity':quantity(prior_qty),
                    'minimum':quantity(minimum),'target':quantity(target),'low_stock':prior_qty<minimum,
                    'count_status':count_view.get('status','none'),'count_id':count_view.get('id',''),'stock_version':row['version'],'count_reference':count_view.get('reference',''),
                    'count_expected':count_view.get('expected',''),'counted':count_view.get('counted',''),
                    'count_on':count_view.get('occurred_on',''),'count_history':len(data.get('count_history',[])),
                    'count_difference':quantity(count_difference),'adjustment_status':adjustment_status,
                    'adjustment_document_id':linked_adjustment['id'] if linked_adjustment else '','adjustment_document_code':linked_adjustment['data'].get('code','') if linked_adjustment else '',
                    'replenishment_status':replenishment_view.get('status','none'),'replenishment_needed':replenishment_view.get('needed','0'),
                    'replenishment_due':replenishment_view.get('due',''),'replenishment_purchase_count':len(replenishment_view.get('purchase_ids',[])),
                    'history_count':len(history),'original_count':len(data.get('originals',[])),
                    'last_activity':usable[-1].get('occurred_on','') if usable else ''})
        pending=sum(x['count_status']=='pending' for x in rows)
        low=sum(x['low_stock'] for x in rows)
        adjustments=sum(x['adjustment_status']=='待形成ERP调整' for x in rows)
        return {'available':True,'filter_supported':True,'date_to':as_of,'items':rows,'pending_count':pending,'low_stock_count':low,'adjustment_pending_count':adjustments,
                'basis':'只读原生耗材库存目录、截至日期前的库存事件和盘点状态；已核准盘点差异列为待形成 ERP 调整，可由工作台人工核对后生成绑定版本的 ERP 草稿，不复制原件、领用人或原生历史，不自动过账库存流水。'}

    def native_inventory_adjustments_at(self,as_of):
        """List ERP drafts and postings bound to native stocktake versions."""
        as_of=day(as_of);result=[]
        for row in self.rows('stock_document'):
            data=row['data'];source=data.get('native_stock_source') or {}
            if not source or data.get('posting_date','')>as_of:
                continue
            result.append({'id':row['id'],'version':row['version'],'code':data['code'],'status':data.get('status',''),
                'operation':data.get('operation',''),'posting_date':data.get('posting_date',''),'journal_id':data.get('journal_id'),
                'stock_id':source.get('stock_id',''),'stock_version':source.get('stock_version',''),'count_id':source.get('count_id',''),
                'expected':source.get('expected',''),'counted':source.get('counted',''),'difference':source.get('difference',''),
                'basis':'ERP库存调整草稿或凭证绑定原生耗材盘点的库存记录版本；原生记录、审批和总账凭证分别保留。'})
        return sorted(result,key=lambda x:(x['posting_date'],x['code']))

    def stock_trace_at(self,date_from,date_to,filters=None):
        sources=set();movements=[]
        items={r['id']:r['data'] for r in self.rows('item')}
        warehouses={r['id']:r['data'] for r in self.rows('warehouse')}
        def scoped(row):
            if not filters:return True
            data=row['data'];groups=[data.get('references') or {}]
            try:
                source=self.get(data.get('source_id'));groups.append(source['data'].get('references') or {})
                groups.extend(line.get('references') or {} for line in source['data'].get('lines',[]))
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                pass
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
        for row in self.rows('stock_move'):
            d=row['data'];when=d.get('posting_date','')
            if not when:continue
            if d['posting_date']>date_to or not scoped(row):continue
            if d.get('source_id'):sources.add(d.get('source_id'))
            if when<date_from:continue
            # Keep the historical-source hook text while reading missing IDs safely.
            item=items.get(d.get('item_id'),{'code':'历史品目','name':'历史品目','unit':''})
            warehouse=warehouses.get(d.get('warehouse_id'),{'name':'历史仓库'})
            # Legacy hook: item=items.get(d['item_id'],{'code':'历史品目','name':'历史品目','unit':''})
            # Legacy hook: warehouse=warehouses.get(d['warehouse_id'],{'name':'历史仓库'})
            movements.append({'id':row['id'],'source_id':d.get('source_id'),'source_kind':d.get('source_kind'),'source_version':d.get('source_version'),'source_code':d.get('source_code','历史库存流水'),
                'posting_date':when,'item_code':item.get('code','历史品目'),'item_name':item.get('name','历史品目'),
                'unit':item.get('unit',''),'warehouse':warehouse.get('name','历史仓库'),
                'quantity':d.get('quantity','0.0000'),'value':d.get('value','0.00'),'lot_id':d.get('lot_id','历史批次'),'operation':d.get('operation','历史库存流水')})
        return sorted(sources),movements

    def cash_link_audit_at(self,date_from,date_to):
        """Audit bank-source rows against tenant ERP cash documents read-only."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        bank=self.bank_reconciliation_summary(date_from,date_to)
        items=[];problem_count=0
        # A confirmed native cash entry is a source fact, not an accounting
        # result.  Require an explicit, tenant-owned attribution before the
        # period can be treated as complete; never infer one from amount,
        # party or bank reference alone.
        finance=getattr(self,'finance_service',None)
        if finance is not None:
            if finance.store.mode!=self.store.mode:
                raise Conflict('原资金工作区与业务账套不一致，请先核对工作区。')
            from core import cash_attribution
            # Cash-link integrity is a read-only projection.  Use a read-only
            # connection while it is called from the period-source reader;
            # reserving a writer here can deadlock the coordinator transaction.
            with finance.store.readonly() as fdb:
                raw_cash=fdb.execute(
                    "SELECT * FROM records WHERE kind='cash_entry' "
                    "AND json_extract(data,'$.status')='confirmed' "
                    "AND json_extract(data,'$.facts.occurred_on')>=? "
                    "AND json_extract(data,'$.facts.occurred_on')<=? "
                    "AND (json_extract(data,'$.office_tenant_id')=? "
                    "OR json_extract(data,'$.office_tenant_id') IS NULL) "
                    "ORDER BY rowid",(date_from,date_to,self.tenant)).fetchall()
                for raw in raw_cash:
                    cash=finance.store.row(raw);data=cash['data'];facts=data.get('facts') or {}
                    attrs=cash_attribution.rows(fdb,cash['id'])
                    active=[x for x in attrs if x['data'].get('active') and
                            x['data'].get('tenant_id')==self.tenant]
                    problems=[]
                    if not active:
                        problems.append('已确认原资金尚未形成有效分类或原单关联')
                    else:
                        if len(active)>1:
                            problems.append('同一原资金存在多条有效分类或原单关联')
                        total=sum((decimal(x['data'].get('amount','0')) for x in active),ZERO)
                        if total>decimal(facts.get('amount','0')):
                            problems.append('原资金有效分类或原单关联金额超过原始金额')
                        try:
                            source_fp=finance.source(cash,fdb)
                        except (Conflict,Missing,ValueError,TypeError,KeyError):
                            source_fp=None;problems.append('原资金账户或原件来源不可重建')
                        for attr in active:
                            ad=attr['data']
                            if ad.get('entry_id')!=cash['id']:
                                problems.append('原资金关联保存的来源 ID 不一致')
                            if source_fp and ad.get('source_fingerprint')!=source_fp:
                                problems.append('原资金分类或原单关联保存的来源指纹已变化')
                            document_id=ad.get('document_id');document_kind=ad.get('document_kind')
                            if not document_id or not document_kind:
                                problems.append('原资金关联缺少目标原单类型或编号');continue
                            try:
                                target=self.get(document_id,document_kind)
                                td=target['data']
                                if td.get('status') not in {'posted','cancelled'}:
                                    problems.append('原资金关联目标原单尚未完成记账')
                                if ad.get('document_code') and ad.get('document_code')!=td.get('code'):
                                    problems.append('原资金关联目标原单编号已变化')
                                target_journal=ad.get('target_journal_id') or ad.get('journal_id')
                                if target_journal and td.get('journal_id') and target_journal!=td.get('journal_id'):
                                    problems.append('原资金关联目标凭证与目标原单不一致')
                            except (Conflict,Missing,TypeError,KeyError,ValueError):
                                problems.append('原资金关联目标原单不存在或不可读')
                    if not problems:
                        continue
                    items.append({'kind':'native_cash_entry','id':cash['id'],'code':facts.get('reference',''),
                        'amount':facts.get('amount','0.00'),'problems':sorted(set(problems)),
                        'basis':'按已确认原资金、租户归属、显式会计关联、目标原单/凭证和来源指纹逐笔核对；不按金额、对方或银行凭据猜测关联，不修改原资金或会计历史。'})
                    problem_count+=1
        native_links=[];target_links=defaultdict(list)
        link_statuses={'pending','approved','posted','cancelled'}
        for link in self.rows('native_cash_link'):
            data=link['data'];status=data.get('status','');when=data.get('posting_date') or data.get('linked_posting_date','')
            if status not in link_statuses or not when or not date_from<=when<=date_to:
                if status in {'pending','approved','posted'} and data.get('target_document_id'):
                    target_links[data['target_document_id']].append(link)
                continue
            problems=[];target=None;target_kind=data.get('target_kind')
            if not data.get('native_cash_id') or type(data.get('native_cash_version')) is not int:
                problems.append('原资金关联缺少原资金 ID 或版本')
            if not data.get('native_cash_basis') or not data.get('native_originals'):
                problems.append('原资金关联缺少来源指纹或原件依据')
            if not data.get('target_document_id') or not target_kind:
                problems.append('原资金关联缺少目标原单或目标类型')
            else:
                try:
                    target=self.get(data['target_document_id'],target_kind)
                    target_data=target['data']
                    if data.get('target_code')!=target_data.get('code'):
                        problems.append('原资金关联保存的目标原单编号不一致')
                    if target_data.get('status') not in {'posted','cancelled'}:
                        problems.append('原资金关联目标原单尚未完成记账')
                    if data.get('linked_posting_date') and target_data.get('posting_date') and data['linked_posting_date']!=target_data['posting_date']:
                        problems.append('原资金关联记账日期与目标原单不一致')
                    if data.get('posting_date') and target_data.get('posting_date') and data['posting_date']<target_data['posting_date']:
                        problems.append('原资金关联日期早于目标原单日期')
                    target_links[target['id']].append(link)
                    if status in {'pending','approved','posted'}:
                        linked_journal=data.get('linked_journal_id')
                        target_journal=target_data.get('journal_id')
                        if not linked_journal or not target_journal:
                            problems.append('原资金关联缺少目标凭证')
                        elif linked_journal!=target_journal:
                            problems.append('原资金关联保存的目标凭证与原单不一致')
                        else:
                            try:
                                journal=self.get(linked_journal,'journal');jd=journal['data']
                                if jd.get('status')!='posted' or jd.get('source_id')!=target['id'] or jd.get('source_kind')!=target['kind']:
                                    problems.append('原资金关联目标凭证来源不一致')
                            except (Conflict,Missing,TypeError,KeyError,ValueError):
                                problems.append('原资金关联目标凭证不存在或不可读')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append('原资金关联目标原单不存在或不可读')
            if status in {'pending','approved'}:
                problems.append('原资金关联仍未完成实际入账')
            native_links.append({'row':link,'problems':problems})
        for target_id,links in target_links.items():
            active=[x for x in links if x['data'].get('status') in {'pending','approved','posted'}]
            if len(active)>1:
                for link in native_links:
                    if link['row']['id'] in {x['id'] for x in active}:
                        link['problems'].append('同一目标原单存在重复有效原资金关联')
        for link in native_links:
            if not link['problems']:
                continue
            row=link['row'];data=row['data'];native_links_item={'kind':'native_cash_link','id':row['id'],'code':data.get('code',''),
                'amount':data.get('total','0.00'),'problems':sorted(set(link['problems'])),
                'basis':'按原资金 ID/版本、原件指纹、目标业务原单、目标总账凭证、日期和重复关联重建；只读列异常，不改原资金、目标凭证或历史。'}
            items.append(native_links_item);problem_count+=1
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        for row in self.rows('native_cash_journal'):
            data=row['data'];when=data.get('posting_date','')
            if data.get('status') not in {'posted','cancelled'} or not date_from<=when<=date_to:continue
            problems=[];journal_id=data.get('journal_id')
            if not data.get('native_cash_id') or type(data.get('native_cash_version')) is not int:problems.append('原资金分类缺少原生资金 ID 或版本')
            if not data.get('native_cash_basis') or not data.get('native_originals'):problems.append('原资金分类缺少来源指纹或原件依据')
            if data.get('status')=='posted' and not journal_id:problems.append('原资金分类入账缺少总账凭证')
            if not data.get('bank_account') or accounts.get(data.get('bank_account'))!='bank':problems.append('原资金分类缺少有效银行科目')
            for slot in data.get('cash_slots',[]):
                account=slot.get('account');purpose=accounts.get(account)
                if not account or purpose is None:problems.append('原资金分类存在不存在或不可读的分类科目')
                elif purpose=='bank':problems.append('原资金分类明细不应再次使用银行科目')
            if journal_id:
                try:
                    journal=self.get(journal_id,'journal');jd=journal['data'];entries=jd.get('entries',[])
                    if jd.get('status')!='posted':problems.append('原资金分类入账凭证不是已记账状态')
                    if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):problems.append('原资金分类入账凭证来源不一致')
                    if jd.get('posting_date')!=when:problems.append('原资金分类入账凭证日期与业务日期不一致')
                    def signature(entry):return (entry.get('id'),entry.get('account'),entry.get('summary'),entry.get('debit','0.00'),entry.get('credit','0.00'),encoded(entry.get('dimensions',{})))
                    if sorted(signature(x) for x in entries)!=sorted(signature(x) for x in data.get('entries',[])):problems.append('原资金分类保存分录与总账凭证分录不一致')
                    expected=decimal(data.get('total','0'));debit=sum((decimal(x.get('debit','0')) for x in entries),ZERO);credit=sum((decimal(x.get('credit','0')) for x in entries),ZERO)
                    if debit!=expected or credit!=expected:problems.append('原资金分类凭证借贷合计与资金金额不一致')
                    bank_net=sum((decimal(x.get('debit','0'))-decimal(x.get('credit','0')) for x in entries if accounts.get(x.get('account'))=='bank' or x.get('account')==data.get('bank_account')),ZERO)
                    incoming=data.get('direction') in {'receipt','refund_in'};expected_bank=expected if incoming else -expected
                    if bank_net!=expected_bank:problems.append('原资金分类银行科目方向或金额与资金方向不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):problems.append('原资金分类入账凭证不存在或不可读')
            if problems:
                items.append({'kind':'native_cash_journal','id':row['id'],'code':data.get('code',''),'amount':data.get('total','0.00'),'problems':sorted(set(problems)),'basis':'按原资金分类保存分录、总账凭证、银行科目方向和来源日期重建；不改原资金、原凭证或历史报告。'});problem_count+=1
        if not bank.get('available'):
            items.insert(0,{'kind':'bank_source','id':'cash-source:'+date_to,'code':'BANK-SOURCE-'+date_to,
                'amount':'0.00','problems':['银行流水工作区暂不可读取，不能认定资金已完成对账'],
                'basis':bank.get('basis','当前未连接银行流水工作区。')})
            return {'items':items,'problem_count':problem_count+1,'date_from':date_from,'date_to':date_to,
                'basis':'银行流水来源不可读取时只列待核对异常；同时核对已有原资金关联的目标原单、目标凭证和重复关系，不把缺失来源当作零金额或已完成对账。'}
        for batch in bank.get('batches',[]):
            problems=list(batch.get('problems',[]))
            if problems:
                problem_count+=1
                items.append({'kind':'bank_batch','id':batch['id'],'code':batch.get('filename',''),'amount':'0.00',
                    'problems':problems,'basis':'银行原文件、匹配历史或当前来源校验异常，不能把批次视为已完成对账。'})
        for row in bank.get('rows',[]):
            problems=[]
            if row.get('scope')!='tenant_or_unassigned':problems.append('银行流水归属不属于当前租户')
            if row.get('remaining') is not None and decimal(row.get('remaining','0'))!=ZERO and row.get('status')!='excluded':problems.append('银行流水仍有未匹配金额')
            if problems:
                problem_count+=1
                items.append({'kind':'bank_row','id':row['id'],'code':row.get('number',''),'amount':row.get('amount','0.00'),
                    'problems':problems,'basis':'按银行流水逐笔匹配金额、租户归属和 ERP 原资金关联；不自动创建资金单据。'})
        unlinked=bank.get('metrics',{}).get('unlinked','0.00')
        if decimal(unlinked):
            problem_count+=1
            items.append({'kind':'erp_cash_link','id':'cash-link:'+date_to,'code':'ERP-CASH-LINK-'+date_to,
                'amount':unlinked,'problems':['银行流水已有匹配来源但尚未关联 ERP 资金单据'],
                'basis':'银行匹配记录与 ERP 资金凭证分开保留，未关联金额只列异常，不自动补记付款或收款。'})
        return {'items':items,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读核对银行原文件、逐笔匹配/排除历史、当前租户归属、ERP 资金单据以及原资金关联目标原单/目标凭证；不修改银行流水、不新增会计凭证。'}

    def purchase_chain_at(self,date_from,date_to,filters=None,order_id=None):
        """Audit the retained order -> receipt -> bill -> payment chain."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def in_scope(data):
            if not filters:return True
            groups=[data.get('references',{})]+[x.get('references',{}) for x in data.get('lines',[])]
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
        def journal_binding(row,label):
            """Return source-link problems for a retained business journal.

            The audit checks identity/date/status and the optional source
            version snapshot. Amount equality belongs to the voucher/GL audit
            because purchase bills can contain GRNI clearing and price-variance lines.
            """
            d=row.get('data') or {};journal_id=d.get('journal_id')
            if not journal_id:
                return [label+'缺少凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal.get('data') or {}
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'引用的凭证不存在或不可读']
            issues=[]
            if jd.get('status')!='posted':
                issues.append(label+'引用的凭证不是已记账状态')
            if jd.get('source_id')!=row.get('id') or jd.get('source_kind')!=row.get('kind'):
                issues.append(label+'凭证来源原单或来源类型不一致')
            if d.get('code') and jd.get('source_code')!=d.get('code'):
                issues.append(label+'凭证保存的原单编号不一致')
            source_version=jd.get('source_version')
            if source_version is not None and (
                    type(source_version) is not int or source_version<1
                    or type(row.get('version')) is int and source_version>row['version']):
                issues.append(label+'凭证保存的业务来源版本缺失或高于当前原单')
            if d.get('posting_date') and jd.get('posting_date')!=d.get('posting_date'):
                issues.append(label+'凭证日期与业务记账日期不一致')
            return issues
        def payment_journal_account_problems(row,label):
            """Expose broken payment control-account directions in this chain."""
            data=row.get('data') or {};journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                entries=self.get(journal_id,'journal').get('data',{}).get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return []
            accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
            expected=decimal(data.get('total','0'));bank_code=data.get('bank_account')
            bank_debit=sum((decimal(entry.get('debit','0')) for entry in entries
                            if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            bank_credit=sum((decimal(entry.get('credit','0')) for entry in entries
                             if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            payable_debit=sum((decimal(entry.get('debit','0')) for entry in entries
                               if accounts.get(entry.get('account'))=='payable'),ZERO)
            payable_credit=sum((decimal(entry.get('credit','0')) for entry in entries
                                if accounts.get(entry.get('account'))=='payable'),ZERO)
            if data.get('direction')=='pay':
                bank_ok=bank_debit==ZERO and bank_credit==expected
                payable_ok=payable_debit==expected and payable_credit==ZERO
            else:
                bank_ok=bank_debit==expected and bank_credit==ZERO
                payable_ok=payable_credit==expected and payable_debit==ZERO
            problems=[]
            if not bank_ok:problems.append(label+'银行科目借贷方向或金额与付款登记不一致')
            if not payable_ok:problems.append(label+'应付科目借贷方向或金额与付款登记不一致')
            return problems
        def payment_journal_shape_problems(row,label):
            """Reuse the write-side payment gate for posted purchase-chain rows.

            The chain report keeps the historical row and surfaces the exact
            failure message when a posted payment/refund no longer matches the
            canonical voucher shape (source/version, balance, account codes,
            and the saved bank account).  Older malformed rows therefore remain
            visible while blocking trust in the chain.
            """
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_payment_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def bill_journal_shape_problems(row,label):
            """Reuse the write-side AP invoice voucher gate in the chain."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_bill_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def advance_journal_shape_problems(row,label,*,application=False):
            """Reuse the write-side purchase-advance voucher gate in the chain."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_advance_journal_shape(row,application=application)
            except Conflict as exc:return [label+str(exc)]
            return []
        def before(later,earlier,message):
            return bool(later and earlier and later<earlier), message
        def native_link_binding(row,expected_kind):
            """Check optional NativeCash links for a purchase-chain target."""
            links=[x for x in self.rows('native_cash_link')
                   if x['data'].get('target_document_id')==row['id']
                   and x['data'].get('status') in {'pending','approved','posted'}]
            issues=[];codes=[x['data'].get('code','') for x in links]
            if len(links)>1:issues.append('同一采购资金原单存在重复有效原资金关联')
            for link in links:
                ld=link['data']
                if ld.get('target_kind')!=expected_kind:issues.append('采购链原资金关联目标类型不一致')
                if ld.get('target_code')!=row['data'].get('code'):issues.append('采购链原资金关联目标编号不一致')
                if not ld.get('native_cash_id') or type(ld.get('native_cash_version')) is not int:
                    issues.append('采购链原资金关联缺少原资金 ID 或版本')
                if not ld.get('native_cash_basis') or not ld.get('native_originals'):
                    issues.append('采购链原资金关联缺少来源指纹或原件')
                if ld.get('status') in {'pending','approved'}:issues.append('采购链原资金关联尚未完成实际入账')
                if row['data'].get('journal_id') and ld.get('linked_journal_id')!=row['data'].get('journal_id'):
                    issues.append('采购链原资金关联目标凭证不一致')
            return sorted(set(issues)),codes
        def version_snapshot(order, changes=(), receipt=None, returns=(), bills=(), payments=(), advances=(), applications=(), requisition=None, quotation=None, pending_payments=()):
            """Expose the exact retained source versions used by this chain row.

            A version snapshot is diagnostic metadata only.  Missing versions
            on imported historical rows remain ``None`` so the report can show
            that the source is incomplete without inventing a new fact.
            """
            def item(row, fallback=''):
                data=row.get('data') or {}
                return {'id':row.get('id'), 'code':data.get('code', fallback), 'version':row.get('version')}
            return {
                'requisition':item(requisition) if requisition is not None else None,
                'quotation':item(quotation) if quotation is not None else None,
                'order':item(order),
                'changes':[item(row) for row in changes],
                'receipt':item(receipt) if receipt is not None else None,
                'returns':[item(row) for row in returns],
                'bills':[item(row) for row in bills],
                'payments':[item(row) for row in payments],
                'pending_payments':[item(row) for row in pending_payments],
                'advances':[item(row) for row in advances],
                'advance_applications':[item(row) for row in applications],
            }
        def journal_version_snapshot(rows):
            result=[]
            for row in rows:
                journal_id=(row.get('data') or {}).get('journal_id')
                if not journal_id:continue
                try:version=self.get(journal_id,'journal')['data'].get('source_version')
                except (Conflict,Missing,TypeError,KeyError,ValueError):version=None
                result.append({'journal_id':journal_id,'code':(row.get('data') or {}).get('code',''),'version':version})
            return result
        orders={r['id']:r for r in self.rows('order') if r['data'].get('status') in {'approved','closed'}
                and r['data'].get('order_date','')<=date_to and in_scope(r['data'])
                and (not order_id or r['id']==order_id)}
        order_changes=[r for r in self.rows('order_change') if r['data'].get('status')=='approved'
                       and r['data'].get('effective_on','')<=date_to]
        receipts=[r for r in self.rows('receipt') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        returns=[r for r in self.rows('return') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        bills=[r for r in self.rows('bill') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        payments=[r for r in self.rows('payment') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        payment_requests=[r for r in self.rows('payment') if r['data'].get('status') in {'pending','approved'} and r['data'].get('posting_date','')<=date_to]
        payment_by_id={r['id']:r for r in payments}
        advances=[r for r in self.rows('purchase_advance') if r['data'].get('status')=='posted' and
                  r['data'].get('posting_date','')<=date_to]
        advance_applications=[r for r in self.rows('purchase_advance_apply')
                              if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        result=[];problems=[]
        for order in orders.values():
            od=order['data'];order_receipts=[r for r in receipts if r['data'].get('order_id')==order['id']]
            try:
                budget_preview=self.purchase_budget_preview(order)
            except Conflict as error:
                budget_preview={'decision':'error','problem_count':1,'problems':[str(error)],'plans':[]}
            budget_codes=[x.get('code','') for x in budget_preview.get('plans',[])]
            budget_matched=money(sum((decimal(x.get('matched_amount','0.00')) for x in budget_preview.get('plans',[])),ZERO))
            budget_remaining=money(min((decimal(x.get('remaining','0.00')) for x in budget_preview.get('plans',[])),default=ZERO)) if budget_preview.get('plans') else '0.00'
            budget_block_problems=sorted(set(budget_preview.get('problems',[]))) if budget_preview.get('decision') in {'blocked','error'} else []
            changes=[r for r in order_changes if r['data'].get('order_id')==order['id']]
            order_advances=[r for r in advances if r['data'].get('order_id')==order['id']]
            order_advance_apps=[r for r in advance_applications if r['data'].get('order_id')==order['id']]
            order_date_problems=[]
            order_date=od.get('order_date','')
            if before(od.get('expected_date',''),order_date,'采购计划到货日期早于采购订单日期')[0]:
                order_date_problems.append('采购计划到货日期早于采购订单日期')
            for change in changes:
                if before(change['data'].get('effective_on',''),order_date,'采购订单变更生效日期早于采购订单日期')[0]:
                    order_date_problems.append('采购订单变更生效日期早于采购订单日期')
            for advance in order_advances:
                if before(advance['data'].get('posting_date',''),order_date,'采购预付日期早于采购订单日期')[0]:
                    order_date_problems.append(advance['data'].get('code','采购预付')+' 日期早于采购订单日期')
                if advance['data'].get('direction')=='refund' and advance['data'].get('advance_id'):
                    original=next((x for x in advances if x['id']==advance['data'].get('advance_id')),None)
                    if original and before(advance['data'].get('posting_date',''),original['data'].get('posting_date',''),'采购预付款退回日期早于原预付日期')[0]:
                        order_date_problems.append(advance['data'].get('code','采购预付款退回')+' 日期早于原预付日期')
            for application in order_advance_apps:
                source=next((x for x in order_advances if x['id']==application['data'].get('advance_id')),None)
                if source and before(application['data'].get('posting_date',''),source['data'].get('posting_date',''),'采购预付核销日期早于原预付日期')[0]:
                    order_date_problems.append(application['data'].get('code','采购预付核销')+' 日期早于原预付日期')
            receipt_ids={r['id'] for r in order_receipts}
            order_returns=[r for r in returns if any(x.get('receipt_id') in receipt_ids for x in r['data'].get('lines',[]))]
            order_bill_ids={b['id'] for b in bills if any(x.get('receipt_id') in receipt_ids for x in b['data'].get('lines',[]))}
            order_payments=[p for p in payments if any(a.get('bill_id') in order_bill_ids for a in p['data'].get('allocations',[]))]
            order_pending_payments=[p for p in payment_requests if any(a.get('bill_id') in order_bill_ids for a in p['data'].get('allocations',[]))]
            activity_dates=[od.get('order_date','')]
            activity_dates.extend(r['data'].get('effective_on','') for r in changes)
            activity_dates.extend(r['data'].get('posting_date','') for r in order_receipts+order_returns)
            activity_dates.extend(b['data'].get('posting_date','') for b in bills if b['id'] in order_bill_ids)
            activity_dates.extend(p['data'].get('posting_date','') for p in order_payments)
            activity_dates.extend(p['data'].get('posting_date','') for p in order_pending_payments)
            activity_dates.extend(r['data'].get('posting_date','') for r in order_advances+order_advance_apps)
            if not any(date_from<=when<=date_to for when in activity_dates if when):
                continue
            source_problems=list(order_date_problems);requisition=None;quotation=None
            order_supplier_id=(od.get('references',{}).get('supplier') or {}).get('id')
            order_supplier_reference=(od.get('references',{}).get('supplier') or {})
            order_supplier_profile=self.supplier_profile(order_supplier_reference)
            order_supplier_profile_label=self.supplier_profile_label(order_supplier_reference)
            requisition_id=od.get('requisition_id');quotation_id=od.get('quotation_id')
            if requisition_id:
                try:
                    requisition=self.get(requisition_id,'requisition')
                    if requisition['data'].get('status') not in {'approved','closed'}:
                        source_problems.append('采购需求不是有效审批状态')
                    if od.get('requisition_code') and od.get('requisition_code')!=requisition['data'].get('code'):
                        source_problems.append('订单保存的采购需求编号与原需求不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    source_problems.append('订单关联的采购需求不存在或不可读')
            elif od.get('requisition_code'):
                source_problems.append('订单只有采购需求编号，缺少原需求关联')
            if quotation_id:
                try:
                    quotation=self.get(quotation_id,'quotation');qd=quotation['data']
                    if qd.get('status')!='approved':source_problems.append('订单关联的供应商报价不是有效审批状态')
                    if od.get('quotation_code') and od.get('quotation_code')!=qd.get('code'):
                        source_problems.append('订单保存的供应商报价编号与原报价不一致')
                    if od.get('quotation_version') is not None and od.get('quotation_version')!=quotation['version']:
                        source_problems.append('订单保存的供应商报价版本与原报价不一致')
                    if requisition_id and qd.get('requisition_id')!=requisition_id:
                        source_problems.append('供应商报价与订单采购需求不一致')
                    if (od.get('references',{}).get('supplier') or {}).get('id')!=(qd.get('references',{}).get('supplier') or {}).get('id'):
                        source_problems.append('订单供应商与供应商报价不一致')
                    if before(order_date,qd.get('quoted_date',''),'采购订单日期早于供应商报价日期')[0]:
                        source_problems.append('采购订单日期早于供应商报价日期')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    source_problems.append('订单关联的供应商报价不存在或不可读')
            elif od.get('quotation_code'):
                source_problems.append('订单只有供应商报价编号，缺少原报价关联')
            order_advance_refunds=[r for r in order_advances if r['data'].get('direction')=='refund']
            order_advance_payments=[r for r in order_advances if r['data'].get('direction')=='pay']
            advance_cash_total=sum((decimal(r['data'].get('total','0')) *
                                    (1 if r['data'].get('direction')=='pay' else -1)
                                    for r in order_advances),ZERO)
            if od.get('last_change_id') and not any(r['id']==od['last_change_id'] for r in changes):
                problems.append(order['id'])
            if not order_receipts:
                result.append({'order_id':order['id'],'order_code':od['code'],'order_version':order['version'],
                    'supplier_profile':order_supplier_profile,'supplier_profile_label':order_supplier_profile_label,
                    'requisition_code':od.get('requisition_code',''),'quotation_code':od.get('quotation_code',''),
                    'change_codes':[r['data']['code'] for r in changes],
                    'receipt_id':None,'receipt_code':'','stock_move_ids':[],'stock_move_quantity':'0.0000','stock_move_value':'0.00','return_stock_move_ids':[],'return_stock_move_quantity':'0.0000','return_stock_move_value':'0.00','bill_codes':[],'return_codes':[],'payment_codes':[],'pending_payment_codes':[r['data']['code'] for r in order_pending_payments],'payment_origins':[],'legacy_refund_codes':[],'stage':'待收货',
                    'advance_codes':[r['data']['code'] for r in order_advance_payments],
                    'advance_references':[r['data']['code']+'→'+(r['data'].get('bank_reference') or '未登记') for r in order_advances],
                    'advance_native_cash_link_codes':[x['data'].get('code','') for r in order_advances for x in self.rows('native_cash_link') if x['data'].get('target_document_id')==r['id'] and x['data'].get('status') in {'pending','approved','posted'}],
                    'payment_references':[],
                    'advance_refund_codes':[r['data']['code'] for r in order_advance_refunds],
                    'advance_application_codes':[r['data']['code'] for r in order_advance_apps],
                    'advance_journal_ids':[r['data'].get('journal_id') for r in order_advances if r['data'].get('journal_id')],
                    'source_versions':version_snapshot(order,changes,advances=order_advances,applications=order_advance_apps,
                                                       requisition=requisition,quotation=quotation,pending_payments=order_pending_payments),
                    'prepayment_total':money(advance_cash_total),'receipt_quantity':'0.0000','billed_quantity':'0.0000',
                    'ordered_total':od.get('totals',{}).get('total','0.00'),'received_value':'0.00','returned_value':'0.00','returned_quantity':'0.0000','net_receipt_quantity':'0.0000',
                    'billed_total':'0.00','billed_net_total':'0.00','clearing_net_total':'0.00','invoice_price_variance':'0.00','unbilled_net':'0.00','credited_total':'0.00','paid_total':'0.00','three_way_status':'无收货，无法三单核对',
                    'journal_ids':{'receipt':None,'bills':[],'payments':[],'returns':[]},
                     'journal_source_versions':{'receipt':[],'bills':[],'payments':[],'returns':[],'advances':journal_version_snapshot(order_advances)},
                    'source_ids':{'requisition':requisition_id,'quotation':quotation_id},
                    'budget_decision':budget_preview.get('decision','error'),'budget_codes':budget_codes,
                    'budget_matched_amount':budget_matched,'budget_remaining':budget_remaining,
                    'budget_problems':sorted(set(budget_preview.get('problems',[]))),
                    'problems':source_problems+budget_block_problems+['订单尚无有效收货记录'],'date_order_problems':sorted({p for p in source_problems if '日期早于' in p}),
                    'supplier_problems':sorted({p for p in source_problems if '供应商' in p}),'basis':'订单已批准或结束，但当前统计截止日前没有有效收货；不把承诺金额计作库存、应付或付款。'})
                problems.append(order['id'])
                continue
            for receipt in order_receipts:
                rd=receipt['data'];receipt_bills=[b for b in bills if any(x.get('receipt_id')==receipt['id'] for x in b['data'].get('lines',[]))]
                receipt_bills=[b for b in receipt_bills if in_scope(b['data'])]
                supplier_profile=order_supplier_profile
                supplier_profile_label=order_supplier_profile_label
                if not any(supplier_profile.values()):
                    for bill in receipt_bills:
                        candidate=self.supplier_profile((bill['data'].get('references') or {}).get('supplier'))
                        if any(candidate.values()):
                            supplier_profile=candidate
                            supplier_profile_label=self.supplier_profile_label((bill['data'].get('references') or {}).get('supplier'))
                            break
                receipt_bill_keys={(b['id'],line['id']) for b in receipt_bills for line in b['data'].get('lines',[]) if line.get('receipt_id')==receipt['id']}
                receipt_bill_ids={bill_id for bill_id,_ in receipt_bill_keys}
                selected_bill_slice=lambda bill_id,part:(bill_id,part.get('bill_line_id')) in receipt_bill_keys
                receipt_returns=[r for r in returns if any(x.get('receipt_id')==receipt['id'] for x in r['data'].get('lines',[]))]
                receipt_moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==receipt['id'] and m['data'].get('posting_date','')<=date_to]
                receipt_return_ids={r['id'] for r in receipt_returns}
                return_moves=[m for m in self.rows('stock_move') if m['data'].get('source_id') in receipt_return_ids and m['data'].get('posting_date','')<=date_to]
                receipt_payments=[p for p in payments if any(a.get('bill_id') in receipt_bill_ids and
                    any(selected_bill_slice(a.get('bill_id'),part) for part in a.get('slices',[]))
                    for a in p['data'].get('allocations',[]))]
                if not any(supplier_profile.values()):
                    for payment in receipt_payments:
                        candidate=self.supplier_profile(payment['data'].get('supplier_reference'))
                        if any(candidate.values()):
                            supplier_profile=candidate
                            supplier_profile_label=self.supplier_profile_label(payment['data'].get('supplier_reference'))
                            break
                receipt_pending_payments=[p for p in payment_requests if any(a.get('bill_id') in receipt_bill_ids and
                    any(selected_bill_slice(a.get('bill_id'),part) for part in a.get('slices',[]))
                    for a in p['data'].get('allocations',[]))]
                receipt_advance_applications=[a for a in advance_applications
                                              if a['data'].get('bill_id') in receipt_bill_ids and
                                              any(selected_bill_slice(a['data'].get('bill_id'),part) for part in a['data'].get('slices',[]))]
                receipt_advance_ids={a['data'].get('advance_id') for a in receipt_advance_applications}
                receipt_advances=[a for a in order_advances if a['id'] in receipt_advance_ids]
                application_ids={a['id'] for a in receipt_advance_applications}
                receipt_advance_refunds=[a for a in order_advance_refunds
                                         if any(x.get('application_id') in application_ids and
                                                any(selected_bill_slice(x.get('bill_id'),part) for part in x.get('slices',[]))
                                                for x in a['data'].get('applications',[]))]
                chain_problems=list(source_problems)+budget_block_problems
                if before(rd.get('posting_date',''),od.get('order_date',''),'收货日期早于采购订单日期')[0]:
                    chain_problems.append('收货日期早于采购订单日期')
                for returned in receipt_returns:
                    returned_supplier=(returned['data'].get('references',{}).get('supplier') or {}).get('id') or returned['data'].get('supplier_id')
                    if order_supplier_id and returned_supplier and returned_supplier!=order_supplier_id:
                        chain_problems.append(returned['data'].get('code','退货')+' 供应商与采购订单不一致')
                    if before(returned['data'].get('posting_date',''),rd.get('posting_date',''),'退货日期早于收货日期')[0]:
                        chain_problems.append(returned['data'].get('code','退货')+' 日期早于收货日期')
                    for returned_line in returned['data'].get('lines',[]):
                        if returned_line.get('receipt_id')!=receipt['id']:continue
                        if returned_line.get('receipt_version')!=receipt['version']:
                            chain_problems.append(returned['data'].get('code','退货')+' 保存的收货版本与当前来源不一致')
                        if returned_line.get('bill_id'):
                            source_bill=next((x for x in receipt_bills if x['id']==returned_line.get('bill_id')),None)
                            if source_bill is not None and returned_line.get('bill_version')!=source_bill['version']:
                                chain_problems.append(returned['data'].get('code','退货')+' 保存的应付发票版本与当前来源不一致')
                # Historical rows may predate the current command validators.  Re-check
                # every retained receiving line against the exact order line snapshot so
                # a copied order-line ID, item, or warehouse cannot make the chain look
                # complete.  This is diagnostic only; no source row is repaired here.
                order_lines={line.get('id'):line for line in od.get('lines',[]) if line.get('id')}
                receipt_line_ids=set()
                for receipt_line in rd.get('lines',[]):
                    line_id=receipt_line.get('id')
                    if line_id in receipt_line_ids:
                        chain_problems.append('收货存在重复明细编号')
                    if line_id:
                        receipt_line_ids.add(line_id)
                    order_line=order_lines.get(receipt_line.get('order_line_id'))
                    if order_line is None:
                        chain_problems.append('收货明细未关联当前采购订单明细')
                        continue
                    if receipt_line.get('item_id')!=order_line.get('item_id'):
                        chain_problems.append('收货明细品目与采购订单明细不一致')
                    if receipt_line.get('warehouse_id')!=order_line.get('warehouse_id'):
                        chain_problems.append('收货明细仓库与采购订单明细不一致')
                    if receipt_line.get('item_version') is not None and order_line.get('item_version') is not None and receipt_line.get('item_version')!=order_line.get('item_version'):
                        chain_problems.append('收货明细保存的品目版本与采购订单不一致')
                    if receipt_line.get('warehouse_version') is not None and order_line.get('warehouse_version') is not None and receipt_line.get('warehouse_version')!=order_line.get('warehouse_version'):
                        chain_problems.append('收货明细保存的仓库版本与采购订单不一致')
                receive_revision=next((revision for revision in self.rows('revision')
                                       if revision['data'].get('subject_id')==order['id']
                                       and revision['data'].get('subject_kind')==order['kind']
                                       and revision['data'].get('subject_version')==rd.get('order_version')
                                       and revision['data'].get('action')=='receive'),None)
                if receive_revision is None:
                    chain_problems.append('收货缺少对应的订单收货修订记录')
                if rd.get('order_change_id') and not any(change['id']==rd['order_change_id'] for change in changes):
                    chain_problems.append('收货保存的订单变更关系缺失')
                chain_problems.extend(journal_binding(receipt,'收货'))
                if not receipt_moves:chain_problems.append('收货缺少库存流水')
                invalid_receipt_moves=[m for m in receipt_moves if m['data'].get('source_kind') not in {None,receipt['kind']} or m['data'].get('source_code')!=rd['code'] or m['data'].get('operation')!='purchase_receipt']
                if invalid_receipt_moves:chain_problems.append('库存流水来源与收货不一致')
                if any(type(m['data'].get('source_version')) is not int or m['data'].get('source_version')>receipt['version'] for m in receipt_moves):
                    chain_problems.append('收货库存流水来源版本缺失或高于当前收货')
                stock_move_quantity=sum((decimal(m['data'].get('quantity','0'),scale=UNIT,signed=True) for m in receipt_moves),ZERO)
                stock_move_value=sum((decimal(m['data'].get('value','0')) for m in receipt_moves),ZERO)
                receipt_value=sum((decimal(line.get('net','0')) for line in rd.get('lines',[])),ZERO)
                receipt_quantity=sum((decimal(line.get('quantity','0'),scale=UNIT) for line in rd.get('lines',[])),ZERO)
                if receipt_moves and stock_move_quantity!=receipt_quantity:
                    chain_problems.append('库存流水数量与收货数量不一致')
                if receipt_moves and stock_move_value!=receipt_value:
                    chain_problems.append('库存流水金额与收货净额不一致')
                invalid_return_moves=[m for m in return_moves if m['data'].get('source_kind') not in {None,'erp_business_return'} or m['data'].get('source_code') not in {r['data'].get('code') for r in receipt_returns} or m['data'].get('operation')!='supplier_return']
                if receipt_returns and not return_moves:
                    chain_problems.append('退货缺少库存流水')
                if invalid_return_moves:
                    chain_problems.append('退货库存流水来源与退货单不一致')
                for returned in receipt_returns:
                    returned_moves=[m for m in return_moves if m['data'].get('source_id')==returned['id']]
                    if any(type(m['data'].get('source_version')) is not int or m['data'].get('source_version')>returned['version'] for m in returned_moves):
                        chain_problems.append(returned['data'].get('code','退货')+' 库存流水来源版本缺失或高于当前退货')
                for bill in receipt_bills:
                    bd=bill['data']
                    bill_supplier_id=(bd.get('references',{}).get('supplier') or {}).get('id')
                    if order_supplier_id and bill_supplier_id and bill_supplier_id!=order_supplier_id:
                        chain_problems.append(bd.get('code','应付发票')+' 供应商与采购订单不一致')
                    if quotation and bill_supplier_id and bill_supplier_id!=(quotation['data'].get('references',{}).get('supplier') or {}).get('id'):
                        chain_problems.append(bd.get('code','应付发票')+' 供应商与供应商报价不一致')
                    if before(bd.get('posting_date',''),rd.get('posting_date',''),'应付发票日期早于收货日期')[0]:
                        chain_problems.append(bd.get('code','应付发票')+' 日期早于收货日期')
                    chain_problems.extend(journal_binding(bill,bd['code']+' 应付'))
                    chain_problems.extend(bill_journal_shape_problems(bill,bd['code']+' 应付'))
                    for line in bd.get('lines',[]):
                        if line.get('receipt_id')!=receipt['id']:
                            continue
                        if line.get('receipt_version')!=receipt['version']:
                            chain_problems.append(bd['code']+' 保存的收货版本与当前收货不一致')
                        if line.get('receipt_line_id') not in receipt_line_ids:
                            chain_problems.append(bd['code']+' 引用的收货明细不存在')
                        else:
                            receipt_line=next((x for x in rd.get('lines',[]) if x.get('id')==line.get('receipt_line_id')),None)
                            if receipt_line and line.get('item_id') and line.get('item_id')!=receipt_line.get('item_id'):
                                chain_problems.append(bd['code']+' 应付明细品目与收货明细不一致')
                            if receipt_line is not None:
                                try:
                                    billed_quantity=decimal(line.get('quantity','0'),scale=UNIT)
                                    receipt_quantity=decimal(receipt_line.get('quantity','0'),scale=UNIT)
                                    unit_price=decimal(line.get('unit_price','0'),scale=UNIT)
                                    tax_rate=decimal(line.get('tax_rate','0'),scale=UNIT)
                                    net=decimal(line.get('net','0'));tax=decimal(line.get('tax','0'));clearing=decimal(line.get('clearing','0'))
                                    if billed_quantity<=ZERO or billed_quantity>receipt_quantity:
                                        chain_problems.append(bd['code']+' 应付明细开票数量超过来源收货行')
                                    if tax_rate<ZERO or tax_rate>100:
                                        chain_problems.append(bd['code']+' 应付明细税率超出有效范围')
                                    if money(net)!=money(billed_quantity*unit_price):
                                        chain_problems.append(bd['code']+' 应付明细未税金额与数量单价不一致')
                                    if money(tax)!=money(net*tax_rate/100):
                                        chain_problems.append(bd['code']+' 应付明细税额与税率不一致')
                                    if clearing<ZERO or clearing>decimal(receipt_line.get('net','0')):
                                        chain_problems.append(bd['code']+' 应付明细暂估核销超过来源收货净额')
                                except (TypeError,ValueError,ArithmeticError):
                                    chain_problems.append(bd['code']+' 应付明细金额或数量格式不可核对')
                native_cash_link_codes=[];advance_native_cash_link_codes=[]
                for payment in receipt_payments:
                    pd=payment['data']
                    payment_code=pd.get('code','付款登记')
                    bill_dates=[bill['data'].get('posting_date','') for bill in receipt_bills
                                if bill['id'] in {a.get('bill_id') for a in pd.get('allocations',[])}]
                    if any(before(pd.get('posting_date',''),bill_date,'付款日期早于应付发票日期')[0] for bill_date in bill_dates):
                        chain_problems.append(payment_code+' 日期早于应付发票日期')
                    if pd.get('direction')=='refund':
                        for allocation in pd.get('allocations',[]):
                            original=payment_by_id.get(allocation.get('refund_of'))
                            if original and before(pd.get('posting_date',''),original['data'].get('posting_date',''),'供应商退款日期早于原付款日期')[0]:
                                chain_problems.append(payment_code+' 日期早于原付款日期')
                    chain_problems.extend(journal_binding(payment,payment_code))
                    chain_problems.extend(payment_journal_account_problems(
                        payment,payment_code))
                    chain_problems.extend(payment_journal_shape_problems(
                        payment,payment_code))
                    link_problems,link_codes=native_link_binding(payment,'payment')
                    chain_problems.extend(link_problems);native_cash_link_codes.extend(link_codes)
                    if not pd.get('bank_reference'):
                        chain_problems.append(payment_code+' 缺少银行流水或实际支付凭据')
                    for allocation in pd.get('allocations',[]):
                        if allocation.get('bill_id') not in receipt_bill_ids:
                            continue
                        bill=next((x for x in receipt_bills if x['id']==allocation.get('bill_id')),None)
                        if bill is None:
                            chain_problems.append(payment_code+' 引用的应付发票不在当前收货链路中')
                            continue
                        bill_supplier_id=(bill['data'].get('references',{}).get('supplier') or {}).get('id')
                        if bill_supplier_id and pd.get('supplier_id') and pd.get('supplier_id')!=bill_supplier_id:
                            chain_problems.append(payment_code+' 供应商与应付发票不一致')
                        saved_version=allocation.get('bill_version')
                        try:
                            version_ok=saved_version is not None and self.bill_version_matches(bill,saved_version)
                        except (Conflict,Missing,TypeError,KeyError,ValueError):
                            version_ok=False
                        if not version_ok:
                            chain_problems.append(payment_code+' 保存的应付发票版本与当前原单不一致')
                        bill_lines={line.get('id'):line for line in bill['data'].get('lines',[]) if line.get('id')}
                        slice_ids=set();slice_total=ZERO
                        for part in allocation.get('slices',[]):
                            line_id=part.get('bill_line_id')
                            if line_id in slice_ids:
                                chain_problems.append(payment_code+' 付款分配存在重复应付明细')
                            if line_id:
                                slice_ids.add(line_id)
                            if line_id not in bill_lines:
                                chain_problems.append(payment_code+' 付款分配引用的应付明细不存在')
                            slice_total+=decimal(part.get('amount','0'))
                        if money(slice_total)!=money(decimal(allocation.get('amount','0'))):
                            chain_problems.append(payment_code+' 付款分配金额与明细切片合计不一致')
                        if pd.get('direction')=='refund':
                            original_id=allocation.get('refund_of')
                            original=payment_by_id.get(original_id)
                            if original is None:
                                chain_problems.append(payment_code+' 退款缺少可核对的原付款记录')
                            else:
                                original_data=original['data']
                                if original_data.get('direction')!='pay':
                                    chain_problems.append(payment_code+' 退款关联的原付款方向不正确')
                                if original_data.get('supplier_id')!=pd.get('supplier_id'):
                                    chain_problems.append(payment_code+' 退款与原付款供应商不一致')
                                if type(allocation.get('refund_of_version')) is not int or original['version']!=allocation.get('refund_of_version'):
                                    chain_problems.append(payment_code+' 退款保存的原付款版本与当前原单不一致')
                        elif allocation.get('refund_of'):
                            chain_problems.append(payment_code+' 付款登记不应关联供应商退款原付款')
                for application in receipt_advance_applications:
                    source=next((x for x in receipt_advances if x['id']==application['data'].get('advance_id')),None)
                    bill_for_application=next((x for x in receipt_bills if x['id']==application['data'].get('bill_id')),None)
                    application_supplier_id=application['data'].get('supplier_id')
                    if bill_for_application and application_supplier_id:
                        bill_supplier_id=(bill_for_application['data'].get('references',{}).get('supplier') or {}).get('id')
                        if bill_supplier_id and application_supplier_id!=bill_supplier_id:
                            chain_problems.append(application['data'].get('code','采购预付核销')+' 供应商与应付发票不一致')
                    if source and before(application['data'].get('posting_date',''),source['data'].get('posting_date',''),'采购预付核销日期早于原预付日期')[0]:
                        chain_problems.append(application['data'].get('code','采购预付核销')+' 日期早于原预付日期')
                    related_bill=next((x for x in receipt_bills if x['id']==application['data'].get('bill_id')),None)
                    if related_bill and before(application['data'].get('posting_date',''),related_bill['data'].get('posting_date',''),'采购预付核销日期早于应付发票日期')[0]:
                        chain_problems.append(application['data'].get('code','采购预付核销')+' 日期早于应付发票日期')
                    chain_problems.extend(journal_binding(application,application['data']['code']+' 预付核销'))
                    chain_problems.extend(advance_journal_shape_problems(application,application['data']['code']+' 预付核销',application=True))
                for advance in receipt_advances+receipt_advance_refunds:
                    if order_supplier_id and advance['data'].get('supplier_id') and advance['data'].get('supplier_id')!=order_supplier_id:
                        chain_problems.append(advance['data'].get('code','采购预付')+' 供应商与采购订单不一致')
                    if advance['data'].get('direction')=='refund' and advance['data'].get('advance_id'):
                        original=next((x for x in order_advances if x['id']==advance['data'].get('advance_id')),None)
                        if original and before(advance['data'].get('posting_date',''),original['data'].get('posting_date',''),'采购预付款退回日期早于原预付日期')[0]:
                            chain_problems.append(advance['data'].get('code','采购预付款退回')+' 日期早于原预付日期')
                    chain_problems.extend(journal_binding(advance,advance['data']['code']+' 预付款'))
                    chain_problems.extend(advance_journal_shape_problems(advance,advance['data']['code']+' 预付款'))
                    link_problems,link_codes=native_link_binding(advance,'purchase_advance')
                    chain_problems.extend(link_problems);advance_native_cash_link_codes.extend(link_codes)
                for returned in receipt_returns:
                    chain_problems.extend(journal_binding(returned,returned['data']['code']+' 退货'))
                received_value=sum((decimal(x.get('net','0')) for x in rd.get('lines',[])),ZERO)
                returned_value=sum((decimal(x.get('inventory_net','0')) for returned in receipt_returns
                                    for x in returned['data'].get('lines',[])),ZERO)
                returned_quantity=sum((decimal(x.get('quantity','0'),scale=UNIT) for returned in receipt_returns
                                       for x in returned['data'].get('lines',[])),ZERO)
                return_stock_move_quantity=sum((decimal(m['data'].get('quantity','0'),scale=UNIT,signed=True) for m in return_moves),ZERO)
                return_stock_move_value=sum((decimal(m['data'].get('value','0'),signed=True) for m in return_moves),ZERO)
                if return_moves and -return_stock_move_quantity!=returned_quantity:
                    chain_problems.append('退货库存流水数量与退货数量不一致')
                if return_moves and -return_stock_move_value!=returned_value:
                    chain_problems.append('退货库存流水金额与退货净额不一致')
                billed_lines=[(bill,line) for bill in receipt_bills for line in bill['data'].get('lines',[])
                              if line.get('receipt_id')==receipt['id']]
                billed_total=sum((decimal(line.get('net','0'))+decimal(line.get('tax','0')) for _,line in billed_lines),ZERO)
                billed_net_total=sum((decimal(line.get('net','0')) for _,line in billed_lines),ZERO)
                billed_quantity=sum((decimal(line.get('quantity','0'),scale=UNIT) for _,line in billed_lines),ZERO)
                if billed_quantity>receipt_quantity:
                    chain_problems.append('开票数量超过收货数量')
                clearing_net_total=sum((decimal(line.get('clearing','0')) for _,line in billed_lines),ZERO)
                credited_total=sum((decimal(x.get('net','0'))+decimal(x.get('tax','0')) for returned in receipt_returns
                                    for x in returned['data'].get('lines',[]) if x.get('bill_id')),ZERO)
                selected_payment_parts=[(payment,allocation,part) for payment in receipt_payments
                                        for allocation in payment['data'].get('allocations',[])
                                        for part in allocation.get('slices',[])
                                        if selected_bill_slice(allocation.get('bill_id'),part)]
                payment_net=sum((decimal(part.get('amount','0'))*(1 if payment['data'].get('direction')=='pay' else -1)
                                 for payment,_,part in selected_payment_parts),ZERO)
                selected_advance_application_total=sum((decimal(part.get('amount','0'))
                                                         for application in receipt_advance_applications
                                                         for part in application['data'].get('slices',[])
                                                         if selected_bill_slice(application['data'].get('bill_id'),part)),ZERO)
                selected_advance_refund_total=sum((decimal(part.get('amount','0'))
                                                   for refund in receipt_advance_refunds
                                                   for application in refund['data'].get('applications',[])
                                                   for part in application.get('slices',[])
                                                   if selected_bill_slice(application.get('bill_id'),part)),ZERO)
                paid_total=payment_net+selected_advance_application_total-selected_advance_refund_total
                prepayment_total=selected_advance_application_total-selected_advance_refund_total
                prepayment_total=max(prepayment_total,ZERO)
                payment_origins=[payment['data']['code']+'→'+(payment_by_id[allocation['refund_of']]['data']['code'] if allocation.get('refund_of') in payment_by_id else '原付款缺失')
                                 for payment,allocation,_ in selected_payment_parts if allocation.get('refund_of')]
                pending_payment_codes=[p['data']['code'] for p in receipt_pending_payments]
                payment_references=sorted({payment['data']['code']+'→'+(payment['data'].get('bank_reference') or '未登记')
                                           for payment,_,_ in selected_payment_parts} | {'原资金关联:'+code for code in native_cash_link_codes} | {'待登记:'+code for code in pending_payment_codes})
                advance_references=[a['data']['code']+'→'+(a['data'].get('bank_reference') or '未登记') for a in receipt_advances+receipt_advance_refunds]
                advance_references.extend('原资金关联:'+code for code in advance_native_cash_link_codes)
                if any(allocation.get('refund_of') and allocation['refund_of'] not in payment_by_id
                       for _,allocation,_ in selected_payment_parts):
                    chain_problems.append('退款关联的原付款记录缺失')
                legacy_refunds=[p for p in receipt_payments
                                if p['data'].get('direction')=='refund'
                                and any(not allocation.get('refund_of') and
                                        any(selected_bill_slice(allocation.get('bill_id'),part) for part in allocation.get('slices',[]))
                                        for allocation in p['data'].get('allocations',[]))]
                if legacy_refunds:
                    payment_origins.extend(p['data']['code']+'→原付款未记录（旧退款，按同票历史占用）'
                                           for p in legacy_refunds)
                    chain_problems.extend(p['data']['code']+' 缺少原付款关联，按同票历史占用保守核对'
                                          for p in legacy_refunds)
                received_value-=returned_value
                invoice_price_variance=billed_net_total-clearing_net_total
                unbilled_net=max(received_value-clearing_net_total,ZERO)
                if not receipt_bills:
                    three_way_status='已收货待开票'
                elif invoice_price_variance:
                    three_way_status='发票价差待核对'
                    chain_problems.append('发票净额与收货暂估差额 '+money(invoice_price_variance)+' 元')
                elif unbilled_net:
                    three_way_status='部分开票'
                else:
                    three_way_status='收货、发票三单一致'
                effective_billed=max(billed_total-credited_total,ZERO)
                if paid_total>effective_billed:
                    chain_problems.append('实际付款超过可结算应付')
                stage='已收货待开票' if not receipt_bills else '退货或抵减已结清' if effective_billed==ZERO and credited_total else '付款办理中' if pending_payment_codes and paid_total<effective_billed else '已开票待付款' if paid_total<effective_billed else '付款已登记'
                if chain_problems:problems.append(receipt['id'])
                result.append({'order_id':order['id'],'order_code':od['code'],'order_version':order['version'],
                    'supplier_profile':supplier_profile,'supplier_profile_label':supplier_profile_label,
                    'requisition_code':od.get('requisition_code',''),'quotation_code':od.get('quotation_code',''),
                    'change_codes':[r['data']['code'] for r in changes],
                    'receipt_id':receipt['id'],'receipt_code':rd['code'],'receipt_version':receipt['version'],
                    'stock_move_ids':[m['id'] for m in receipt_moves],
                    'stock_move_quantity':quantity(stock_move_quantity),
                    'stock_move_value':money(stock_move_value),
                    'return_stock_move_ids':[m['id'] for m in return_moves],
                    'return_stock_move_quantity':quantity(-return_stock_move_quantity),
                    'return_stock_move_value':money(-return_stock_move_value),
                    'bill_codes':[b['data']['code'] for b in receipt_bills],
                    'return_codes':[r['data']['code'] for r in receipt_returns],
                     'advance_codes':[r['data']['code'] for r in receipt_advances if r['data'].get('direction')=='pay'],
                    'advance_references':advance_references,'advance_native_cash_link_codes':sorted(set(advance_native_cash_link_codes)),
                     'advance_refund_codes':[r['data']['code'] for r in receipt_advance_refunds],
                     'advance_application_codes':[r['data']['code'] for r in receipt_advance_applications],
                     'advance_journal_ids':[r['data'].get('journal_id') for r in receipt_advances+receipt_advance_refunds
                                            if r['data'].get('journal_id')],
                    'source_versions':version_snapshot(order,changes,receipt,receipt_returns,receipt_bills,
                                                       receipt_payments,receipt_advances+receipt_advance_refunds,
                                                       receipt_advance_applications,requisition,quotation,receipt_pending_payments),
                    'prepayment_total':money(prepayment_total),
                    'stage':stage,'ordered_total':od.get('totals',{}).get('total','0.00'),
                    'receipt_quantity':quantity(receipt_quantity),'returned_quantity':quantity(returned_quantity),'net_receipt_quantity':quantity(receipt_quantity-returned_quantity),'billed_quantity':quantity(billed_quantity),
                    'received_value':money(received_value),'returned_value':money(returned_value),
                    'billed_total':money(billed_total),'billed_net_total':money(billed_net_total),'clearing_net_total':money(clearing_net_total),
                    'invoice_price_variance':money(invoice_price_variance),'unbilled_net':money(unbilled_net),'credited_total':money(credited_total),'paid_total':money(paid_total),
                    'three_way_status':three_way_status,
                    'journal_ids':{'receipt':rd.get('journal_id'),
                                   'bills':[b['data'].get('journal_id') for b in receipt_bills if b['data'].get('journal_id')],
                                   'payments':[p['data'].get('journal_id') for p in receipt_payments if p['data'].get('journal_id')]
                                               +[a['data'].get('journal_id') for a in receipt_advance_applications if a['data'].get('journal_id')],
                                   'returns':[r['data'].get('journal_id') for r in receipt_returns if r['data'].get('journal_id')]},
                     'journal_source_versions':{'receipt':journal_version_snapshot([receipt]),
                                                'bills':journal_version_snapshot(receipt_bills),
                                                'payments':journal_version_snapshot(receipt_payments+receipt_advance_applications),
                                                'returns':journal_version_snapshot(receipt_returns),
                                                'advances':journal_version_snapshot(receipt_advances+receipt_advance_refunds)},
                    'source_ids':{'requisition':requisition_id,'quotation':quotation_id},
                    'payment_codes':[p['data']['code'] for p in receipt_payments]
                                   +[a['data']['code'] for a in receipt_advance_applications],
                    'pending_payment_codes':pending_payment_codes,
                    'payment_references':payment_references,'native_cash_link_codes':sorted(set(native_cash_link_codes)),
                    'payment_origins':payment_origins,
                    'legacy_refund_codes':[p['data']['code'] for p in legacy_refunds],
                    'budget_decision':budget_preview.get('decision','error'),'budget_codes':budget_codes,
                    'budget_matched_amount':budget_matched,'budget_remaining':budget_remaining,
                    'budget_problems':sorted(set(budget_preview.get('problems',[]))),
                    'problems':chain_problems,'date_order_problems':sorted({p for p in chain_problems if '日期早于' in p}),
                    'supplier_problems':sorted({p for p in chain_problems if '供应商' in p}),
                    'basis':'按保存的订单、收货、应付发票、付款登记和凭证来源版本重建；承诺、实物、应付和实际付款分列，不复制金额。'})
        return {'items':result,'problem_count':len(problems),'basis':'连续链路审计只读现有订单、收货、原预付款、预付核销、发票、付款、凭证关系和随供应商来源保存的采购档案快照，并核对订单、收货、发票、资金和退款的业务日期顺序；原记录与历史版本不变。'}

    def purchase_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit procurement source identity across period boundaries.

        The purchase-chain audit proves amounts and stages.  This companion
        audit follows each retained source/version from requisition and quote
        through receiving, stock, AP, cash and vouchers.  It is read-only so
        imported history, originals, approvals and old reports remain intact.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        statuses={
            'requisition':{'approved','closed'},'quotation':{'approved','awarded'},
            'order':{'approved','closed'},'order_change':{'approved'},
            'receipt':{'posted','cancelled'},'return':{'posted','cancelled'},
            'bill':{'posted','cancelled'},'payment':{'posted','cancelled'},
            'purchase_advance':{'posted','cancelled'},'purchase_advance_apply':{'posted','cancelled'},
        }

        def in_scope(data):
            if not filters:return True
            groups=[data.get('references') or {},data.get('supplier_reference') or {}]
            groups.extend(x.get('references') or {} for x in data.get('lines',[]))
            groups.extend(x.get('references') or {} for x in data.get('allocations',[]))
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v)
                       for group in groups if isinstance(group,dict))

        def doc_date(data):
            return data.get('posting_date') or data.get('effective_on') or data.get('order_date') \
                or data.get('requested_date') or data.get('quoted_date') or data.get('invoice_date') \
                or data.get('actual_on') or ''

        source_kinds={'requisition_id':'requisition','quotation_id':'quotation','order_id':'order',
                      'order_change_id':'order_change','receipt_id':'receipt','bill_id':'bill',
                      'advance_id':'purchase_advance','refund_of':'payment'}

        def find(kind,identifier_value):
            if not identifier_value:return None
            try:return all_rows.get(kind,{}).get(str(identifier_value)) or self.get(str(identifier_value),kind)
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None

        all_rows={kind:{row['id']:row for row in self.rows(kind)} for kind in statuses}

        def selected(row):
            data=row['data'];when=doc_date(data)
            if when and date_from<=when<=date_to and in_scope(data):return True
            for key,kind in source_kinds.items():
                source_id=data.get(key)
                if source_id:
                    source=find(kind,source_id)
                    source_when=doc_date(source['data']) if source else ''
                    if source_when and date_from<=source_when<=date_to and in_scope(source['data']):return True
            for group in (data.get('allocations') or data.get('applications') or []):
                for key,kind in source_kinds.items():
                    source=find(kind,group.get(key))
                    source_when=doc_date(source['data']) if source else ''
                    if source_when and date_from<=source_when<=date_to and in_scope(source['data']):return True
            return False

        def cross_period(row):
            data=row['data'];when=doc_date(data)
            if when and date_from<=when<=date_to:return False
            for key,kind in source_kinds.items():
                source=find(kind,data.get(key))
                source_when=doc_date(source['data']) if source else ''
                if source_when and date_from<=source_when<=date_to:return True
            for group in (data.get('allocations') or data.get('applications') or []):
                for key,kind in source_kinds.items():
                    source=find(kind,group.get(key))
                    source_when=doc_date(source['data']) if source else ''
                    if source_when and date_from<=source_when<=date_to:return True
            return False

        selected_rows={}
        for kind,allowed in statuses.items():
            selected_rows[kind]=[row for row in all_rows[kind].values()
                                 if row['data'].get('status') in allowed and selected(row)]
        items=[];problem_count=0

        def add(row,kind,problems,source_ids):
            nonlocal problem_count
            problems=sorted(set(problems))
            if problems:problem_count+=1
            data=row['data'];items.append({'id':row['id'],'kind':kind,'code':data.get('code',''),
                'status':data.get('status',''),'posting_date':doc_date(data),'version':row['version'],
                'cross_period':cross_period(row),
                'source_ids':sorted({str(value) for value in source_ids if value}),
                'problems':problems,
                'basis':'按采购需求、供应商报价、订单/变更、收货库存、应付发票、付款/退款、采购预付和总账凭证的保存来源版本重建；跨期间来源只读保留，不改写原单、原件、审批或历史报告。'})

        def master_reference_problems(data,problems,source_ids):
            for kind,ref in (data.get('references') or {}).items():
                if not ref:continue
                identifier_value=ref.get('id');source_ids.append(identifier_value)
                if not identifier_value:
                    problems.append(kind+'缺少来源编号');continue
                try:
                    master=self.store.get(str(identifier_value),self.db)
                    md=master['data']
                    if master['kind']!='erp_object' or md.get('object_type')!=kind:
                        problems.append(kind+'来源类型不一致')
                    elif ref.get('code')!=md.get('code') or ref.get('name')!=md.get('name'):
                        problems.append(kind+'来源快照与公共主数据不一致')
                    if type(ref.get('version')) is not int or ref.get('version')<1:
                        problems.append(kind+'来源快照缺少有效版本')
                    elif ref.get('version')>master['version']:
                        problems.append(kind+'来源快照版本高于当前公共主数据')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append(kind+'来源公共主数据不存在')

        def journal_problems(row,label):
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return [label+'缺少总账凭证']
            try:journal=self.get(journal_id,'journal');jd=journal['data']
            except (Conflict,Missing,TypeError,KeyError,ValueError):return [label+'引用的总账凭证不存在或不可读']
            problems=[]
            if jd.get('status')!='posted':problems.append(label+'引用的总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                problems.append(label+'总账凭证来源原单或来源类型不一致')
            if jd.get('source_version') is not None and (
                    type(jd['source_version']) is not int or jd['source_version']<1
                    or jd['source_version']>row['version']):
                problems.append(label+'总账凭证来源版本缺失或高于当前原单')
            if jd.get('posting_date')!=data.get('posting_date'):
                problems.append(label+'总账凭证日期与业务记账日期不一致')
            entries=jd.get('entries',[])
            if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                problems.append(label+'总账凭证借贷合计不平')
            return problems

        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[]
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems
        def obligation_cash_journal_problems(row,label):
            """Report the exact posted service-cash voucher shape."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_obligation_cash_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def service_advance_apply_journal_problems(row,label):
            """Report the exact posted advance-application voucher shape."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_service_advance_apply_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        def payment_journal_account_problems(row,label):
            """Validate the retained bank and payable control accounts."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return []
            expected=decimal(data.get('total','0'));bank_code=data.get('bank_account')
            bank_debit=sum((decimal(entry.get('debit','0')) for entry in entries
                            if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            bank_credit=sum((decimal(entry.get('credit','0')) for entry in entries
                             if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            payable_debit=sum((decimal(entry.get('debit','0')) for entry in entries
                               if accounts.get(entry.get('account'))=='payable'),ZERO)
            payable_credit=sum((decimal(entry.get('credit','0')) for entry in entries
                                if accounts.get(entry.get('account'))=='payable'),ZERO)
            if data.get('direction')=='pay':
                bank_ok=bank_debit==ZERO and bank_credit==expected
                payable_ok=payable_debit==expected and payable_credit==ZERO
            else:
                bank_ok=bank_debit==expected and bank_credit==ZERO
                payable_ok=payable_credit==expected and payable_debit==ZERO
            problems=[]
            if not bank_ok:problems.append(label+'银行科目借贷方向或金额与付款登记不一致')
            if not payable_ok:problems.append(label+'应付科目借贷方向或金额与付款登记不一致')
            return problems
        def payment_journal_shape_problems(row,label):
            """Apply the canonical payment/refund voucher gate in source audit."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_payment_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def bill_journal_shape_problems(row,label):
            """Apply the canonical AP invoice voucher gate in source audit."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_bill_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def advance_journal_shape_problems(row,label,*,application=False):
            """Apply the canonical purchase-advance voucher gate in source audit."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_advance_journal_shape(row,application=application)
            except Conflict as exc:return [label+str(exc)]
            return []

        for row in selected_rows['requisition']:
            d=row['data'];problems=[];source_ids=[];master_reference_problems(d,problems,source_ids)
            if not d.get('lines'):problems.append('采购需求缺少明细')
            for line in d.get('lines',[]):
                if not line.get('item_id') or not line.get('warehouse_id'):
                    problems.append('采购需求明细缺少品目或仓库来源')
                source_ids.extend((line.get('item_id'),line.get('warehouse_id')))
            add(row,'requisition',problems,source_ids)

        for row in selected_rows['quotation']:
            d=row['data'];problems=[];source_ids=[d.get('requisition_id')];master_reference_problems(d,problems,source_ids)
            request=find('requisition',d.get('requisition_id'))
            if request is None:problems.append('供应商报价引用的采购需求不存在')
            else:
                rd=request['data']
                if d.get('requisition_code')!=rd.get('code'):problems.append('供应商报价保存的采购需求编号不一致')
                if d.get('requisition_version')!=request['version']:problems.append('供应商报价保存的采购需求版本不一致')
                if d.get('requisition_basis') and d['requisition_basis']!=self.requisition_fingerprint(request):
                    problems.append('供应商报价保存的采购需求快照已变化')
                source_lines={x.get('id'):x for x in rd.get('lines',[])}
                for line in d.get('lines',[]):
                    if line.get('requisition_line_id') not in source_lines:problems.append('供应商报价明细无法回到采购需求明细')
            if not d.get('lines'):problems.append('供应商报价缺少明细')
            add(row,'quotation',problems,source_ids)

        for row in selected_rows['order']:
            d=row['data'];problems=[];source_ids=[d.get('requisition_id'),d.get('quotation_id')];master_reference_problems(d,problems,source_ids)
            request=find('requisition',d.get('requisition_id'))
            if d.get('requisition_id') and request is None:problems.append('采购订单引用的采购需求不存在')
            elif request is not None and d.get('requisition_code')!=request['data'].get('code'):
                problems.append('采购订单保存的采购需求编号不一致')
            quote=find('quotation',d.get('quotation_id'))
            if d.get('quotation_id') and quote is None:problems.append('采购订单引用的供应商报价不存在')
            elif quote is not None:
                source_ids.append(quote['id'])
                if d.get('quotation_code')!=quote['data'].get('code'):problems.append('采购订单保存的供应商报价编号不一致')
                if d.get('quotation_version')!=quote['version']:problems.append('采购订单保存的供应商报价版本不一致')
                if (d.get('references',{}).get('supplier') or {}).get('id')!=(quote['data'].get('references',{}).get('supplier') or {}).get('id'):
                    problems.append('采购订单供应商与供应商报价不一致')
                allowed_quotes={quote['id']:quote}
                change=find('order_change',d.get('last_change_id')) if d.get('last_change_id') else None
                if change is not None and change['data'].get('status')=='approved' and change['data'].get('new_quotation_id'):
                    changed_quote=find('quotation',change['data'].get('new_quotation_id'))
                    if changed_quote is not None:allowed_quotes[changed_quote['id']]=changed_quote;source_ids.append(changed_quote['id'])
                quote_allocations=defaultdict(lambda:ZERO);quote_lines_by_source={}
                for source_quote in allowed_quotes.values():
                    quote_lines_by_source.update((line.get('id'),(source_quote,line)) for line in source_quote['data'].get('lines',[]) if line.get('id'))
                for order_line in d.get('lines',[]):
                    allocations=order_line.get('quotation_allocations') or []
                    if not allocations:problems.append('采购订单明细缺少报价数量来源')
                    allocation_total=ZERO
                    for allocation in allocations:
                        allocation_source=allowed_quotes.get(allocation.get('quotation_id'));allocation_line=quote_lines_by_source.get(allocation.get('line_id'))
                        source_ids.extend((allocation.get('quotation_id'),allocation.get('line_id')))
                        if allocation_source is None:problems.append('采购订单明细报价来源不在原报价或已批准变更报价中');continue
                        if type(allocation.get('quotation_version')) is not int or allocation.get('quotation_version')!=allocation_source['version']:
                            problems.append('采购订单明细保存的报价来源版本不一致')
                        if allocation_line is None or allocation_line[0]['id']!=allocation.get('quotation_id'):
                            problems.append('采购订单明细报价行不存在或来源不一致');continue
                        qline=allocation_line[1]
                        if any(order_line.get(key)!=qline.get(key) for key in ('item_id','warehouse_id','unit_price','tax_rate')):
                            problems.append('采购订单明细品目、仓库、单价或税率与报价行不一致')
                        try:
                            allocated=decimal(allocation.get('quantity','0'),scale=UNIT,positive=True);allocation_total+=allocated;quote_allocations[(allocation.get('quotation_id'),qline['id'])]+=allocated
                            if allocated>decimal(qline.get('quantity','0'),scale=UNIT):problems.append('采购订单明细报价占用数量超过报价行')
                        except (Conflict,TypeError,KeyError,ValueError):problems.append('采购订单明细报价占用数量不可读')
                    try:
                        if allocation_total!=decimal(order_line.get('quantity','0'),scale=UNIT):problems.append('采购订单明细报价占用合计与订单数量不一致')
                    except (Conflict,TypeError,KeyError,ValueError):problems.append('采购订单明细数量不可读')
                for (quote_id,line_id),allocated in quote_allocations.items():
                    source_quote=allowed_quotes.get(quote_id);source_line=next((x for x in source_quote['data'].get('lines',[]) if x.get('id')==line_id),None) if source_quote else None
                    if source_line is not None and allocated>decimal(source_line.get('quantity','0'),scale=UNIT):problems.append('采购订单跨明细占用报价数量超过报价总量')
            for line in d.get('lines',[]):
                if not line.get('item_id') or not line.get('warehouse_id'):problems.append('采购订单明细缺少品目或仓库来源')
                source_ids.extend((line.get('item_id'),line.get('warehouse_id')))
            if d.get('last_change_id') and not find('order_change',d.get('last_change_id')):
                problems.append('采购订单最新变更关系缺失')
            add(row,'order',problems,source_ids)

        for row in selected_rows['order_change']:
            d=row['data'];problems=[];source_ids=[d.get('order_id'),d.get('new_quotation_id')];order=find('order',d.get('order_id'))
            if order is None:problems.append('采购订单变更引用的原订单不存在')
            else:
                if d.get('order_code')!=order['data'].get('code'):problems.append('采购订单变更保存的原订单编号不一致')
                if type(d.get('source_version')) is not int:problems.append('采购订单变更缺少申请时原订单版本')
                snapshot=d.get('order_snapshot') or {}
                if snapshot.get('version')!=d.get('source_version') or (snapshot.get('data') or {}).get('code')!=d.get('order_code'):
                    problems.append('采购订单变更原订单快照与申请版本不一致')
                if d.get('status')=='approved' and order['data'].get('last_change_id')!=row['id'] and not any(x['data'].get('prior_change_id')==row['id'] and x['data'].get('status')=='approved' for x in self.rows('order_change')):
                    problems.append('已批准采购订单变更未接入当前订单或后续变更链')
            add(row,'order_change',problems,source_ids)

        for row in selected_rows['receipt']:
            d=row['data'];problems=[];source_ids=[d.get('order_id'),d.get('order_change_id')];order=find('order',d.get('order_id'))
            if order is None:problems.append('收货引用的采购订单不存在')
            else:
                od=order['data']
                if d.get('order_code')!=od.get('code'):problems.append('收货保存的订单编号与来源不一致')
                if type(d.get('order_version')) is not int or d.get('order_version')>order['version']:problems.append('收货订单来源版本无效')
                if d.get('order_change_id') and not find('order_change',d.get('order_change_id')):problems.append('收货保存的订单变更关系不存在')
                order_lines={x.get('id'):x for x in od.get('lines',[])}
                for line in d.get('lines',[]):
                    source=order_lines.get(line.get('order_line_id'));source_ids.append(line.get('order_line_id'))
                    if source is None:problems.append('收货明细无法回到采购订单明细')
                    elif line.get('item_id')!=source.get('item_id') or line.get('warehouse_id')!=source.get('warehouse_id'):
                        problems.append('收货明细品目或仓库与采购订单不一致')
            moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==row['id']]
            source_ids.extend(m['id'] for m in moves)
            if d.get('status')=='posted' and not moves:problems.append('已记账收货缺少库存流水')
            if any(m['data'].get('source_kind') not in {None,row['kind']} or m['data'].get('source_code')!=d.get('code') or m['data'].get('operation')!='purchase_receipt' for m in moves):
                problems.append('收货库存流水来源类型、编号或操作类型不一致')
            problems.extend(journal_problems(row,'收货'))
            if d.get('status')=='posted' and d.get('journal_id'):
                receipt_net=sum((decimal(line.get('net','0')) for line in d.get('lines',[])),ZERO)
                problems.extend(journal_account_problems(row,[('inventory',receipt_net,ZERO),('grni',ZERO,receipt_net)],'收货'))
            add(row,'receipt',problems,source_ids)

        for row in selected_rows['return']:
            d=row['data'];problems=[];source_ids=[];moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==row['id']];source_ids.extend(m['id'] for m in moves)
            for line in d.get('lines',[]):
                source_ids.extend((line.get('receipt_id'),line.get('bill_id')))
                receipt=find('receipt',line.get('receipt_id'))
                if receipt is None:problems.append('供应商退货明细无法回到收货记录')
                elif line.get('receipt_version')!=receipt['version']:problems.append('供应商退货保存的收货版本与当前来源不一致')
                if line.get('bill_id'):
                    bill=find('bill',line.get('bill_id'))
                    if bill is None:problems.append('供应商退货引用的应付发票不存在')
                    elif line.get('bill_version')!=bill['version']:problems.append('供应商退货保存的应付发票版本与当前来源不一致')
            if d.get('status')=='posted' and not d.get('journal_id'):problems.append('已记账供应商退货缺少总账凭证')
            if d.get('status')=='posted' and not moves:problems.append('已记账供应商退货缺少库存流水')
            if any(m['data'].get('source_kind') not in {None,row['kind']} or m['data'].get('source_code')!=d.get('code') or m['data'].get('operation')!='supplier_return' for m in moves):problems.append('供应商退货库存流水来源类型、编号或操作类型不一致')
            problems.extend(journal_problems(row,'供应商退货'))
            if d.get('status')=='posted' and d.get('journal_id'):
                expectations=[]
                for line in d.get('lines',[]):
                    inventory_net=decimal(line.get('inventory_net','0'));expectations.append(('inventory',ZERO,inventory_net))
                    if line.get('bill_id'):
                        net=decimal(line.get('net','0'));tax=decimal(line.get('tax','0'));gross=net+tax
                        expectations.extend([('payable',gross,ZERO),('input_tax',ZERO,tax)])
                        variance=net-inventory_net
                        if variance:expectations.append(('purchase_variance',abs(variance) if variance<ZERO else ZERO,ZERO if variance<ZERO else abs(variance)))
                    else:
                        expectations.append(('grni',inventory_net,ZERO))
                problems.extend(journal_account_problems(row,expectations,'供应商退货'))
            add(row,'return',problems,source_ids)

        for row in selected_rows['bill']:
            d=row['data'];problems=[];source_ids=[];refs=d.get('references') or {};master_reference_problems(d,problems,source_ids);seen=set()
            for line in d.get('lines',[]):
                receipt=find('receipt',line.get('receipt_id'));source_ids.append(line.get('receipt_id'))
                if receipt is None or receipt['data'].get('status')!='posted':problems.append('应付发票明细未关联有效收货');continue
                if line.get('receipt_version')!=receipt['version']:problems.append('应付发票保存的收货版本与当前来源不一致')
                if (refs.get('supplier') or {}).get('id')!=(receipt['data'].get('references',{}).get('supplier') or {}).get('id'):problems.append('应付发票供应商与收货供应商不一致')
                pair=(receipt['id'],line.get('receipt_line_id'))
                if pair in seen:problems.append('应付发票重复引用同一收货明细')
                seen.add(pair)
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'应付发票'))
                problems.extend(bill_journal_shape_problems(row,'应付发票'))
                if d.get('journal_id'):
                    expectations=[]
                    for line in d.get('lines',[]):
                        clearing=decimal(line.get('clearing','0'));tax=decimal(line.get('tax','0'));net=decimal(line.get('net','0'))
                        expectations.extend([('grni',clearing,ZERO),('input_tax',tax,ZERO),('payable',ZERO,net+tax)])
                        variance=net-clearing
                        if variance:expectations.append(('purchase_variance',abs(variance) if variance>ZERO else ZERO,ZERO if variance>ZERO else abs(variance)))
                    problems.extend(journal_account_problems(row,expectations,'应付发票'))
            add(row,'bill',problems,source_ids)

        for row in selected_rows['payment']:
            d=row['data'];problems=[];source_ids=[];supplier_id=None
            for allocation in d.get('allocations',[]):
                bill=find('bill',allocation.get('bill_id'));source_ids.append(allocation.get('bill_id'))
                if bill is None:problems.append('采购付款分配的应付发票不存在');continue
                supplier=(bill['data'].get('references',{}).get('supplier') or {}).get('id')
                if supplier_id and supplier_id!=supplier:problems.append('采购付款跨供应商分配')
                supplier_id=supplier
                if allocation.get('bill_version') is None or not self.bill_version_matches(bill,allocation.get('bill_version')):problems.append('采购付款保存的应付发票版本与当前来源不一致')
            saved_supplier=(d.get('supplier_reference') or {}).get('id')
            if saved_supplier and supplier_id and saved_supplier!=supplier_id:problems.append('采购付款供应商快照与应付发票不一致')
            if d.get('status')=='posted' and not d.get('bank_reference'):problems.append('已登记采购付款缺少银行资金凭据')
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'采购付款'))
                problems.extend(payment_journal_account_problems(
                    row,'采购付款' if d.get('direction')=='pay' else '供应商退款'))
                problems.extend(payment_journal_shape_problems(
                    row,'采购付款' if d.get('direction')=='pay' else '供应商退款'))
            if d.get('direction')=='refund':
                for allocation in d.get('allocations',[]):
                    if allocation.get('refund_of') and find('payment',allocation.get('refund_of')) is None:problems.append('供应商退款原付款来源不存在')
            add(row,'payment',problems,source_ids)

        for row in selected_rows['purchase_advance']:
            d=row['data'];problems=[];source_ids=[d.get('order_id')];master_reference_problems(d,problems,source_ids)
            if d.get('order_id') and find('order',d.get('order_id')) is None:problems.append('采购预付引用的订单不存在')
            if d.get('direction')=='refund' and d.get('advance_id') and find('purchase_advance',d.get('advance_id')) is None:problems.append('采购预付款退回原预付来源不存在')
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'采购预付'))
                problems.extend(advance_journal_shape_problems(row,'采购预付'))
            add(row,'purchase_advance',problems,source_ids)

        for row in selected_rows['purchase_advance_apply']:
            d=row['data'];problems=[];source_ids=[d.get('advance_id'),d.get('bill_id')]
            advance=find('purchase_advance',d.get('advance_id'));bill=find('bill',d.get('bill_id'))
            if advance is None:problems.append('采购预付核销缺少原预付来源')
            if bill is None:problems.append('采购预付核销缺少应付发票来源')
            if advance is not None and d.get('advance_version')!=advance['version']:problems.append('采购预付核销保存的原预付版本不一致')
            if bill is not None and d.get('bill_version')!=bill['version']:problems.append('采购预付核销保存的应付发票版本不一致')
            if advance is not None and bill is not None and advance['data'].get('supplier_id')!=(bill['data'].get('references',{}).get('supplier') or {}).get('id'):
                problems.append('采购预付核销供应商与应付发票不一致')
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'采购预付核销'))
                problems.extend(advance_journal_shape_problems(row,'采购预付核销',application=True))
            add(row,'purchase_advance_apply',problems,source_ids)

        return {'items':items,'problem_count':problem_count,'cross_period_count':sum(bool(x.get('cross_period')) for x in items),'date_from':date_from,'date_to':date_to,
            'basis':'只读审计采购需求、供应商报价、订单/变更、收货库存、应付发票、付款/退款、采购预付/核销的来源编号、版本、供应商快照、库存流水和总账凭证；跨期间来源进入当前范围，不自动改写业务或历史报告。'}

    def sales_chain_at(self,date_from,date_to,filters=None,order_id=None):
        """Audit the retained sales order -> delivery -> invoice -> collection chain."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)
        def sale_collection_journal_problems(row,label):
            """Check the concrete bank account saved on a customer cash row."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                entries=(self.get(journal_id,'journal')['data'] or {}).get('entries',[])
                accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
                amount=decimal(data.get('total','0'),positive=True)
                bank_account=data.get('bank_account')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            if accounts.get(bank_account)!='bank':
                return [label+'指定银行科目用途不一致']
            try:
                bank_accounts={entry.get('account') for entry in entries
                               if accounts.get(entry.get('account'))=='bank'
                               and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            if bank_accounts!={bank_account}:
                return [label+'实际银行科目与原单指定科目不一致']
            received=data.get('direction')=='receipt'
            expectations=(('receivable',ZERO,amount),('bank',amount,ZERO)) if received else (('receivable',amount,ZERO),('bank',ZERO,amount))
            problems=[]
            try:
                for purpose,debit_expected,credit_expected in expectations:
                    debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                    credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                    if debit!=debit_expected or credit!=credit_expected:
                        problems.append(label+purpose+'科目借贷方向或金额与原单不一致')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            return problems

        def in_scope(data):
            if not filters:return True
            groups=[data.get('references',{})]+[x.get('references',{}) for x in data.get('lines',[])]+[x.get('references',{}) for x in data.get('allocations',[])]
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
        orders={r['id']:r for r in self.rows('sale_order') if r['data'].get('status') in {'approved','closed'}
                and r['data'].get('order_date','')<=date_to and in_scope(r['data'])
                and (order_id is None or r['id']==str(order_id))}
        order_changes=[r for r in self.rows('sale_order_change') if r['data'].get('status')=='approved'
                       and r['data'].get('effective_on','')<=date_to]
        deliveries=[r for r in self.rows('sale_delivery') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        invoices=[r for r in self.rows('sale_invoice') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        returns=[r for r in self.rows('sale_return') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        collections=[r for r in self.rows('sale_collection') if r['data'].get('status')=='posted' and r['data'].get('posting_date','')<=date_to]
        collection_by_id={r['id']:r for r in collections}
        result=[];problem_ids=[]
        for order in orders.values():
            od=order['data'];order_deliveries=[r for r in deliveries if r['data'].get('order_id')==order['id']]
            changes=[r for r in order_changes if r['data'].get('order_id')==order['id']]
            activity_dates=[od.get('order_date','')]
            activity_dates.extend(r['data'].get('posting_date','') for r in order_deliveries)
            activity_dates.extend(r['data'].get('effective_on','') for r in changes)
            order_delivery_ids={r['id'] for r in order_deliveries}
            activity_dates.extend(r['data'].get('posting_date','') for r in invoices
                                  if any(x.get('delivery_id') in order_delivery_ids for x in r['data'].get('lines',[])))
            activity_dates.extend(r['data'].get('posting_date','') for r in returns
                                  if any(x.get('delivery_id') in order_delivery_ids for x in r['data'].get('lines',[])))
            activity_dates.extend(r['data'].get('posting_date','') for r in collections
                                  if any(x.get('delivery_id') in order_delivery_ids for x in r['data'].get('allocations',[])))
            if not any(date_from<=when<=date_to for when in activity_dates if when):
                continue
            if not order_deliveries:
                order_problems=[]
                if od.get('last_change_id') and not any(r['id']==od['last_change_id'] for r in changes):order_problems.append('销售订单最新变更关系缺失')
                result.append({'order_id':order['id'],'order_code':od['code'],'order_version':order['version'],
                    'customer':od.get('customer',{}).get('name',''),'delivery_id':None,'delivery_code':'',
                    'change_codes':[r['data']['code'] for r in changes],'invoice_codes':[],'return_codes':[],'collection_codes':[],'collection_references':[],
                    'delivery_quantity':'0.0000','returned_quantity':'0.0000','invoiced_quantity':'0.0000',
                    'delivered_value':'0.00','returned_value':'0.00','invoiced_total':'0.00','collected_total':'0.00',
                    'outstanding':'0.00','stage':'待交付','journal_ids':{'delivery':None,'returns':[],'collections':[]},'journal_source_versions':{'delivery':None,'returns':[],'collections':[]},
                    'problems':order_problems+['订单尚无有效交付记录'],'basis':'订单已批准或结束，但当前统计截止日前没有有效销售交付；不把销售承诺计作收入、应收或收款。'})
                problem_ids.append(order['id'])
                continue
            for delivery in order_deliveries:
                dd=delivery['data'];delivery_invoices=[r for r in invoices if any(x.get('delivery_id')==delivery['id'] for x in r['data'].get('lines',[]))]
                delivery_returns=[r for r in returns if any(x.get('delivery_id')==delivery['id'] for x in r['data'].get('lines',[]))]
                delivery_collections=[r for r in collections if any(x.get('delivery_id')==delivery['id'] for x in r['data'].get('allocations',[]))]
                delivery_moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==delivery['id'] and m['data'].get('posting_date','')<=date_to]
                return_ids={r['id'] for r in delivery_returns}
                return_moves=[m for m in self.rows('stock_move') if m['data'].get('source_id') in return_ids and m['data'].get('posting_date','')<=date_to]
                chain_problems=[]
                if od.get('last_change_id') and not any(r['id']==od['last_change_id'] for r in changes):chain_problems.append('销售订单最新变更关系缺失')
                if dd.get('order_change_id') and not any(r['id']==dd['order_change_id'] for r in changes):chain_problems.append('销售交付保存的订单变更关系缺失')
                if not dd.get('journal_id'):chain_problems.append('销售交付缺少收入及应收凭证')
                delivery_journal_source_version=journal_source_version(dd.get('journal_id'))
                if dd.get('journal_id') and not source_version_valid(delivery_journal_source_version,delivery['version']):chain_problems.append('销售交付凭证来源版本缺失或高于当前交付')
                invalid_moves=[m for m in delivery_moves if m['data'].get('source_kind') not in {None,delivery['kind']} or m['data'].get('source_code')!=dd['code'] or m['data'].get('operation')!='sale_delivery']
                if any(x['line_type']=='goods' for x in dd.get('lines',[])) and not delivery_moves:
                    chain_problems.append('销售交付缺少库存出库流水')
                if invalid_moves:chain_problems.append('销售出库流水来源与交付不一致')
                if any(type(m['data'].get('source_version')) is not int or m['data'].get('source_version')>delivery['version'] for m in delivery_moves):
                    chain_problems.append('销售交付库存流水来源版本缺失或高于当前交付')
                delivery_quantity=sum((decimal(x.get('quantity','0'),scale=UNIT) for x in dd.get('lines',[]) if x.get('line_type')=='goods'),ZERO)
                delivery_value=sum((decimal(x.get('inventory_net','0')) for x in dd.get('lines',[]) if x.get('line_type')=='goods'),ZERO)
                move_quantity=sum((decimal(m['data'].get('quantity','0'),scale=UNIT,signed=True) for m in delivery_moves),ZERO)
                move_value=sum((decimal(m['data'].get('value','0'),signed=True) for m in delivery_moves),ZERO)
                if delivery_moves and -move_quantity!=delivery_quantity:chain_problems.append('销售出库流水数量与交付数量不一致')
                if delivery_moves and -move_value!=delivery_value:chain_problems.append('销售出库流水金额与交付成本不一致')
                for invoice in delivery_invoices:
                    if any(x.get('delivery_version')!=delivery['version'] for x in invoice['data'].get('lines',[]) if x.get('delivery_id')==delivery['id']):
                        chain_problems.append(invoice['data']['invoice_number']+' 保存的交付版本与当前交付不一致')
                for returned in delivery_returns:
                    if not returned['data'].get('journal_id'):chain_problems.append(returned['data']['code']+' 缺少销售退回凭证')
                    return_version=journal_source_version(returned['data'].get('journal_id'))
                    if returned['data'].get('journal_id') and not source_version_valid(return_version,returned['version']):chain_problems.append(returned['data']['code']+' 凭证来源版本缺失或高于当前销售退回')
                invalid_return_moves=[m for m in return_moves if m['data'].get('source_kind') not in {None,'erp_business_sale_return'} or m['data'].get('source_code') not in {r['data'].get('code') for r in delivery_returns} or m['data'].get('operation')!='sale_return']
                if delivery_returns and any(x.get('line_type')=='goods' for r in delivery_returns for x in r['data'].get('lines',[])) and not return_moves:
                    chain_problems.append('销售退回缺少库存入库流水')
                if invalid_return_moves:chain_problems.append('销售退回库存流水来源与退回单不一致')
                for returned in delivery_returns:
                    returned_moves=[m for m in return_moves if m['data'].get('source_id')==returned['id']]
                    if any(type(m['data'].get('source_version')) is not int or m['data'].get('source_version')>returned['version'] for m in returned_moves):
                        chain_problems.append(returned['data'].get('code','销售退回')+' 库存流水来源版本缺失或高于当前退回')
                native_cash_link_codes=[]
                for collection in delivery_collections:
                    cd=collection['data']
                    if not cd.get('journal_id'):chain_problems.append(cd['code']+' 缺少客户收退款凭证')
                    collection_version=journal_source_version(cd.get('journal_id'))
                    if cd.get('journal_id') and not source_version_valid(collection_version,collection['version']):chain_problems.append(cd['code']+' 凭证来源版本缺失或高于当前客户收退款')
                    links=[x for x in self.rows('native_cash_link')
                           if x['data'].get('target_document_id')==collection['id']
                           and x['data'].get('status') in {'pending','approved','posted'}]
                    native_cash_link_codes.extend(x['data'].get('code','') for x in links)
                    if len(links)>1:chain_problems.append(cd['code']+' 存在重复有效原资金关联')
                    for link in links:
                        ld=link['data']
                        if ld.get('target_kind')!='sale_collection':chain_problems.append(cd['code']+' 原资金关联目标类型不一致')
                        if ld.get('target_code')!=cd.get('code'):chain_problems.append(cd['code']+' 原资金关联目标编号不一致')
                        if not ld.get('native_cash_id') or type(ld.get('native_cash_version')) is not int:
                            chain_problems.append(cd['code']+' 原资金关联缺少原资金 ID 或版本')
                        if not ld.get('native_cash_basis') or not ld.get('native_originals'):
                            chain_problems.append(cd['code']+' 原资金关联缺少来源指纹或原件')
                        if ld.get('status') in {'pending','approved'}:chain_problems.append(cd['code']+' 原资金关联尚未完成实际入账')
                        if ld.get('linked_journal_id')!=cd.get('journal_id'):chain_problems.append(cd['code']+' 原资金关联目标凭证不一致')
                    if cd.get('direction')=='refund':
                        allocations=[x for x in cd.get('allocations',[]) if x.get('delivery_id')==delivery['id']]
                        for allocation in allocations:
                            original=collection_by_id.get(allocation.get('refund_of'))
                            if original is None:
                                chain_problems.append(cd['code']+' 缺少原收款关联')
                                continue
                            if original['data'].get('direction')!='receipt' or original['data'].get('customer',{}).get('id')!=dd.get('customer',{}).get('id'):
                                chain_problems.append(cd['code']+' 原收款方向或客户不一致')
                                continue
                            if type(allocation.get('refund_of_version')) is not int or original['version']!=allocation.get('refund_of_version'):
                                chain_problems.append(cd['code']+' 退款保存的原收款版本与当前原单不一致')
                            original_amount=sum((decimal(x.get('amount','0')) for x in original['data'].get('allocations',[])
                                                 if x.get('delivery_id')==delivery['id']),ZERO)
                            refund_amount=sum((decimal(x.get('amount','0')) for refund in collections
                                               if refund['data'].get('direction')=='refund'
                                               for x in refund['data'].get('allocations',[])
                                               if x.get('delivery_id')==delivery['id'] and x.get('refund_of')==original['id']),ZERO)
                            if refund_amount>original_amount:
                                chain_problems.append(cd['code']+' 退款超过原收款金额')
                    chain_problems.extend(sale_collection_journal_problems(collection,cd['code']))
                returned_quantity=sum((decimal(x.get('quantity','0'),scale=UNIT) for returned in delivery_returns for x in returned['data'].get('lines',[]) if x.get('line_type')=='goods'),ZERO)
                returned_value=sum((decimal(x.get('inventory_net','0')) for returned in delivery_returns for x in returned['data'].get('lines',[]) if x.get('line_type')=='goods'),ZERO)
                return_move_quantity=sum((decimal(m['data'].get('quantity','0'),scale=UNIT,signed=True) for m in return_moves),ZERO)
                return_move_value=sum((decimal(m['data'].get('value','0'),signed=True) for m in return_moves),ZERO)
                if return_moves and return_move_quantity!=returned_quantity:chain_problems.append('销售退回库存流水数量与退回数量不一致')
                if return_moves and return_move_value!=returned_value:chain_problems.append('销售退回库存流水金额与退回成本不一致')
                delivered_total=sum((decimal(x.get('net','0'))+decimal(x.get('tax','0')) for x in dd.get('lines',[])),ZERO)
                invoiced_quantity=sum((decimal(x.get('quantity','0'),scale=UNIT) for invoice in delivery_invoices for x in invoice['data'].get('lines',[]) if x.get('delivery_id')==delivery['id']),ZERO)
                invoiced_total=sum((decimal(x.get('net','0'))+decimal(x.get('tax','0')) for invoice in delivery_invoices for x in invoice['data'].get('lines',[]) if x.get('delivery_id')==delivery['id']),ZERO)
                returned_total=sum((decimal(x.get('net','0'))+decimal(x.get('tax','0')) for returned in delivery_returns for x in returned['data'].get('lines',[])),ZERO)
                collected_total=sum((decimal(x.get('amount','0'))*(1 if collection['data'].get('direction')=='receipt' else -1)
                                     for collection in delivery_collections for x in collection['data'].get('allocations',[]) if x.get('delivery_id')==delivery['id']),ZERO)
                position=self.sale_position(delivery,as_of=date_to)
                if invoiced_quantity>delivery_quantity:chain_problems.append('销售开票数量超过交付数量')
                if collected_total>max(delivered_total-returned_total,ZERO):chain_problems.append('客户收款超过可结算应收')
                stage='退回已结清' if returned_total and delivered_total<=returned_total else '已交付待开票' if not delivery_invoices else '已开票待收款' if decimal(position['outstanding']) else '收款已登记'
                if chain_problems:problem_ids.append(delivery['id'])
                result.append({'order_id':order['id'],'order_code':od['code'],'order_version':order['version'],'customer':dd['customer']['name'],
                    'delivery_id':delivery['id'],'delivery_code':dd['code'],'delivery_version':delivery['version'],'change_codes':[r['data']['code'] for r in changes],
                    'invoice_codes':[r['data']['invoice_number'] for r in delivery_invoices],'return_codes':[r['data']['code'] for r in delivery_returns],
                    'collection_codes':[r['data']['code'] for r in delivery_collections],
                    'collection_references':[r['data']['code']+'→'+(r['data'].get('bank_reference') or '未登记') for r in delivery_collections],
                    'native_cash_link_codes':sorted(set(native_cash_link_codes)),
                    'delivery_quantity':quantity(delivery_quantity),'returned_quantity':quantity(returned_quantity),'invoiced_quantity':quantity(invoiced_quantity),
                    'delivered_value':money(delivered_total),'returned_value':money(returned_total),'invoiced_total':money(invoiced_total),
                    'collected_total':money(collected_total),'outstanding':position['outstanding'],'stage':stage,
                    'journal_ids':{'delivery':dd.get('journal_id'),'returns':[r['data'].get('journal_id') for r in delivery_returns if r['data'].get('journal_id')],
                                   'collections':[r['data'].get('journal_id') for r in delivery_collections if r['data'].get('journal_id')]},
                    'journal_source_versions':{'delivery':{'journal_id':dd.get('journal_id'),'version':delivery_journal_source_version} if dd.get('journal_id') else None,
                                               'returns':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in delivery_returns if r['data'].get('journal_id')],
                                               'collections':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in delivery_collections if r['data'].get('journal_id')]},
                    'problems':chain_problems,'basis':'按保存的销售订单、交付、发票、销售退回、客户收退款和凭证关系重建；收入、库存成本、应收和实际资金分别核对，原记录与历史版本不变。'})
        return {'items':result,'problem_count':len(problem_ids),'basis':'销售连续链路审计只读现有销售订单、交付、销售发票、退回、客户收退款、库存流水和凭证关系，原记录与历史版本不变。'}

    def sales_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit sales source snapshots and every downstream document reference.

        ``sales_chain_at`` proves the commercial amounts.  This companion audit
        checks the retained source identity/version at document boundaries so a
        later master edit or a malformed imported record cannot silently change
        the meaning of an invoice, return, receipt or refund.  It is deliberately
        read-only; retained rows, revisions, originals and reports are untouched.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')

        def in_scope(data):
            if not filters:return True
            groups=[data.get('references',{}),data.get('customer',{})]
            groups.extend(x.get('references',{}) for x in data.get('lines',[]))
            groups.extend(x.get('references',{}) for x in data.get('allocations',[]))
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v)
                       for group in groups if isinstance(group,dict))

        def doc_date(data):
            return data.get('posting_date') or data.get('effective_on') or data.get('order_date') or data.get('quoted_on') or data.get('invoice_date') or ''

        def selected(row):
            when=doc_date(row['data'])
            if when and date_from<=when<=date_to and in_scope(row['data']):return True
            # Include a downstream record when its source occurred in the range;
            # this keeps cross-period source breaks visible at the period edge.
            for key in ('order_id','delivery_id','correction_of','refund_of'):
                source_id=row['data'].get(key)
                if source_id:
                    for kind in ('sale_order','sale_delivery','sale_collection'):
                        try:
                            source=self.get(source_id,kind)
                        except (Conflict,Missing,TypeError,KeyError,ValueError):
                            continue
                        source_when=doc_date(source['data'])
                        if source_when and date_from<=source_when<=date_to and in_scope(source['data']):return True
            return False

        shape_issues=[]
        def shape_filter(kind):
            valid=[]
            for candidate in self.rows(kind):
                try:
                    self._require_sales_document_shape(candidate,kind)
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    shape_issues.append((candidate,kind,'销售来源结构不完整，未参与金额或来源推断'))
                    continue
                valid.append(candidate)
            return valid

        quotation_rows=shape_filter('sale_quotation');order_rows=shape_filter('sale_order')
        order_change_rows=shape_filter('sale_order_change');delivery_rows=shape_filter('sale_delivery')
        invoice_rows=shape_filter('sale_invoice');return_rows=shape_filter('sale_return')
        collection_rows=shape_filter('sale_collection');advance_rows=shape_filter('sale_advance')
        advance_app_rows=shape_filter('sale_advance_apply')
        quotations=[r for r in quotation_rows if r['data'].get('status') in {'approved','awarded'} and selected(r)]
        orders=[r for r in order_rows if r['data'].get('status') in {'approved','closed'} and selected(r)]
        order_changes=[r for r in order_change_rows if r['data'].get('status')=='approved' and selected(r)]
        deliveries=[r for r in delivery_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        invoices=[r for r in invoice_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        returns=[r for r in return_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        collections=[r for r in collection_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        sale_advances=[r for r in advance_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        sale_advance_apps=[r for r in advance_app_rows if r['data'].get('status') in {'posted','cancelled'} and selected(r)]
        all_deliveries={r['id']:r for r in delivery_rows}
        all_orders={r['id']:r for r in order_rows}
        all_quotations={r['id']:r for r in quotation_rows}
        all_collections={r['id']:r for r in collection_rows}
        all_advances={r['id']:r for r in advance_rows}
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        items=[];problem_count=0

        def journal_source_version(row):
            journal_id=row.get('data',{}).get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None

        def add(row,kind,problems,source_ids):
            nonlocal problem_count
            problems=sorted(set(problems))
            if problems:problem_count+=1
            data=row['data'];items.append({'id':row['id'],'kind':kind,'code':data.get('code',''),
                'status':data.get('status',''),'posting_date':doc_date(data),'version':row['version'],
                'journal_source_version':journal_source_version(row),
                'source_ids':sorted({str(x) for x in source_ids if x}),
                'problems':problems,'basis':'按销售原单、来源版本、客户主数据、库存流水、银行凭据和总账凭证重建；原记录、原件、审批与历史报告继续保留。'})

        for bad_row,bad_kind,message in shape_issues:
            add(bad_row,bad_kind,[message],[])

        def journal_problems(row,label):
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return [label+'缺少总账凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal['data']
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'引用的总账凭证不存在或不可读']
            problems=[]
            if jd.get('status')!='posted':problems.append(label+'引用的总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                problems.append(label+'总账凭证来源原单或来源类型不一致')
            if jd.get('posting_date')!=data.get('posting_date'):
                problems.append(label+'总账凭证日期与业务记账日期不一致')
            source_version=jd.get('source_version')
            if (type(source_version) is not int or source_version<1
                    or source_version>row['version']):
                problems.append(label+'总账凭证来源版本缺失或高于当前销售单据')
            entries=jd.get('entries',[])
            if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                problems.append(label+'总账凭证借贷合计不平')
            return problems

        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[]
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems

        def sale_advance_apply_journal_problems(row,label):
            """Audit the exact voucher shape for a customer prepayment application."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                jd=self.get(journal_id,'journal')['data'] or {}
                source_version=jd.get('source_version')
                amount=decimal(data.get('total','0'),positive=True)
                entries=jd.get('entries')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证来源版本、金额或明细不可读']
            problems=[]
            if (type(source_version) is not int or source_version<1
                    or type(row.get('version')) is int and source_version>row['version']):
                problems.append(label+'总账凭证来源版本无效')
            if not isinstance(entries,list):
                return [*problems,label+'总账凭证明细不可读']
            try:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
                active=[(entry,accounts.get(entry.get('account')),
                         decimal(entry.get('debit','0')),decimal(entry.get('credit','0')))
                        for entry in entries
                        if decimal(entry.get('debit','0')) or decimal(entry.get('credit','0'))]
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [*problems,label+'凭证金额或科目不可读']
            if debit!=credit:
                problems.append(label+'总账凭证借贷合计不平')
            expected_codes={purpose:self.settings()['data']['accounts'].get(purpose)
                            for purpose in ('customer_advance','receivable')}
            if len(active)!=2 or {purpose for _,purpose,_,_ in active}!={'customer_advance','receivable'}:
                problems.append(label+'总账科目结构与业务登记不一致')
            else:
                actual={}
                for entry,purpose,entry_debit,entry_credit in active:
                    if entry.get('account')!=expected_codes.get(purpose) or purpose in actual:
                        problems.append(label+'总账科目结构与业务登记不一致')
                        break
                    actual[purpose]=(entry_debit,entry_credit)
                if actual.get('customer_advance')!=(amount,ZERO) or actual.get('receivable')!=(ZERO,amount):
                    problems.append(label+'客户预收或应收科目借贷方向、金额与业务登记不一致')
            return problems

        def sale_collection_journal_problems(row,label):
            """Report a customer cash row using a different bank account than saved."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                entries=(self.get(journal_id,'journal')['data'] or {}).get('entries',[])
                amount=decimal(data.get('total','0'),positive=True)
                bank_account=data.get('bank_account')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            if accounts.get(bank_account)!='bank':
                return [label+'指定银行科目用途不一致']
            try:
                bank_accounts={entry.get('account') for entry in entries
                               if accounts.get(entry.get('account'))=='bank'
                               and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            if bank_accounts!={bank_account}:
                return [label+'实际银行科目与原单指定科目不一致']
            received=data.get('direction')=='receipt'
            expectations=(('receivable',ZERO,amount),('bank',amount,ZERO)) if received else (('receivable',amount,ZERO),('bank',ZERO,amount))
            problems=[]
            try:
                for purpose,debit_expected,credit_expected in expectations:
                    debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                    credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                    if debit!=debit_expected or credit!=credit_expected:
                        problems.append(label+purpose+'科目借贷方向或金额与原单不一致')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            return problems

        def sale_advance_bank_problems(row,label):
            """Report a prepayment/refund whose voucher uses another bank account."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:
                entries=(self.get(journal_id,'journal')['data'] or {}).get('entries',[])
                bank_account=data.get('bank_account')
                bank_accounts={entry.get('account') for entry in entries
                               if accounts.get(entry.get('account'))=='bank'
                               and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return [label+'凭证金额或科目不可读']
            if accounts.get(bank_account)!='bank':
                return [label+'指定银行科目用途不一致']
            return [] if bank_accounts=={bank_account} else [label+'实际银行科目与原单指定科目不一致']

        for row in orders:
            d=row['data'];problems=[];source_ids=[];customer=d.get('customer') or {};customer_id=customer.get('id')
            if not customer_id:
                problems.append('销售订单缺少客户快照')
            else:
                source_ids.append(customer_id)
                try:
                    master=self.get(customer_id,'customer');md=master['data']
                    if customer.get('code')!=md.get('code') or customer.get('name')!=md.get('name'):
                        problems.append('销售订单客户快照与客户主数据不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append('销售订单引用的客户主数据不存在')
            if not d.get('lines'):problems.append('销售订单缺少明细')
            for line in d.get('lines',[]):
                if line.get('line_type')=='goods' and (not line.get('item_id') or not line.get('warehouse_id')):
                    problems.append('商品订单明细缺少品目或仓库来源')
            quotation_id=d.get('quotation_id')
            if quotation_id:
                source_ids.append(quotation_id)
                quotation=all_quotations.get(quotation_id)
                if quotation is None:
                    try:quotation=self.get(quotation_id,'sale_quotation')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):quotation=None
                if quotation is None:
                    problems.append('销售订单引用的销售报价不存在')
                else:
                    qd=quotation['data'];qcustomer=qd.get('customer') or {}
                    if qd.get('status') not in {'approved','awarded'}:
                        problems.append('销售订单引用的销售报价不是有效审批状态')
                    if d.get('quotation_code') and d.get('quotation_code')!=qd.get('code'):
                        problems.append('销售订单保存的销售报价编号与原报价不一致')
                    saved_version=d.get('quotation_version')
                    accepted_versions={quotation['version']}
                    if qd.get('status')=='awarded' and qd.get('awarded_order_id')==row['id'] and quotation['version']>1:
                        accepted_versions.add(quotation['version']-1)
                    if saved_version not in accepted_versions:
                        problems.append('销售订单保存的销售报价版本与原报价不一致')
                    if qcustomer.get('id')!=customer.get('id'):
                        problems.append('销售订单客户与销售报价不一致')
                    quote_lines={x.get('id'):x for x in qd.get('lines',[]) if x.get('id')}
                    if set(quote_lines)!=set(x.get('id') for x in d.get('lines',[]) if x.get('id')):
                        problems.append('销售订单明细集合与销售报价不一致')
                    else:
                        for line in d.get('lines',[]):
                            qline=quote_lines.get(line.get('id'))
                            if qline and any(line.get(key)!=qline.get(key) for key in ('line_type','quantity','unit_price','tax_rate','item_id','warehouse_id','item_name','unit')):
                                problems.append('销售订单明细条款与销售报价不一致')
            add(row,'sale_order',problems,source_ids)

        for row in order_changes:
            d=row['data'];problems=[];source_ids=[d.get('order_id')];order=all_orders.get(d.get('order_id'))
            snapshot=d.get('order_snapshot') or {};snapshot_data=snapshot.get('data') or {}
            if order is None:
                try:order=self.get(d.get('order_id'),'sale_order')
                except (Conflict,Missing,TypeError,KeyError,ValueError):order=None
            if order is None:problems.append('销售订单变更引用的原订单不存在')
            else:
                if d.get('order_code')!=order['data'].get('code'):problems.append('销售订单变更保存的原订单编号不一致')
                if type(d.get('source_version')) is not int:problems.append('销售订单变更缺少申请时原订单版本')
                if snapshot_data.get('code')!=d.get('order_code') or snapshot.get('version')!=d.get('source_version'):
                    problems.append('销售订单变更原订单快照与申请版本不一致')
                if d.get('status')=='approved' and order['data'].get('last_change_id')!=row['id']:
                    if not any(x['data'].get('prior_change_id')==row['id'] and x['data'].get('status')=='approved' for x in self.rows('sale_order_change')):
                        problems.append('已批准销售订单变更未接入当前订单或后续变更链')
                if d.get('approval_source_version') is not None and d.get('approval_source_version')>order['version']:
                    problems.append('销售订单变更审批时原订单版本高于当前订单')
            add(row,'sale_order_change',problems,source_ids)

        for row in quotations:
            d=row['data'];problems=[];source_ids=[];customer=d.get('customer') or {};customer_id=customer.get('id')
            if not customer_id:
                problems.append('销售报价缺少客户快照')
            else:
                source_ids.append(customer_id)
                try:
                    master=self.get(customer_id,'customer');md=master['data']
                    if customer.get('code')!=md.get('code') or customer.get('name')!=md.get('name'):
                        problems.append('销售报价客户快照与客户主数据不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append('销售报价引用的客户主数据不存在')
            if not d.get('lines'):problems.append('销售报价缺少明细')
            if d.get('status')=='awarded':
                order=all_orders.get(d.get('awarded_order_id'))
                if order is None:
                    try:order=self.get(d.get('awarded_order_id'),'sale_order')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):order=None
                if order is None or order['data'].get('quotation_id')!=row['id']:
                    problems.append('已生成订单的销售报价缺少订单反向关联')
                else:
                    if d.get('awarded_order_version') and d['awarded_order_version']>order['version']:
                        problems.append('销售报价保存的订单版本无效')
            add(row,'sale_quotation',problems,source_ids)

        for row in deliveries:
            d=row['data'];problems=[];source_ids=[d.get('order_id')];order=all_orders.get(d.get('order_id'))
            if order is None:
                try:order=self.get(d.get('order_id'),'sale_order')
                except (Conflict,Missing,TypeError,KeyError,ValueError):order=None
            if order is None:
                problems.append('销售交付引用的销售订单不存在')
            else:
                od=order['data'];saved=od.get('customer') or {};current=d.get('customer') or {}
                if d.get('order_code')!=od.get('code'):problems.append('销售交付保存的订单编号与来源不一致')
                if d.get('order_version') is None or d.get('order_version')>order['version']:
                    problems.append('销售交付订单来源版本无效')
                if current.get('id')!=saved.get('id') or current.get('id')!=d.get('customer',{}).get('id'):
                    problems.append('销售交付客户与订单来源不一致')
                order_lines={x.get('id'):x for x in od.get('lines',[])};used=defaultdict(lambda:ZERO)
                for line in d.get('lines',[]):
                    source=order_lines.get(line.get('order_line_id'))
                    if source is None:problems.append('销售交付明细未能回到销售订单明细')
                    else:
                        used[line.get('order_line_id')]+=decimal(line.get('quantity','0'),scale=UNIT)
                        if used[line.get('order_line_id')]>decimal(source.get('quantity','0'),scale=UNIT):
                            problems.append('销售交付累计数量超过订单明细')
            moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==row['id']]
            source_ids.extend(m['id'] for m in moves)
            if any(x.get('line_type')=='goods' for x in d.get('lines',[])) and not moves:
                problems.append('商品销售交付缺少库存流水')
            if any(m['data'].get('source_kind') not in {None,row['kind']} or m['data'].get('source_code')!=d.get('code') or m['data'].get('operation')!='sale_delivery' for m in moves):
                problems.append('销售交付库存流水来源类型、编号或操作类型不一致')
            if d.get('status')=='posted' and not d.get('journal_id'):problems.append('已记账销售交付缺少总账凭证')
            if d.get('status')=='posted' and d.get('journal_id'):
                expectations=[]
                for line in d.get('lines',[]):
                    net=decimal(line.get('net','0'));tax=decimal(line.get('tax','0'));gross=net+tax
                    expectations.extend([('revenue',ZERO,net),('output_tax',ZERO,tax),('receivable',gross,ZERO)])
                    if line.get('line_type')=='goods':
                        cost=decimal(line.get('inventory_net','0'));expectations.extend([('cost_of_sales',cost,ZERO),('inventory',ZERO,cost)])
                problems.extend(journal_account_problems(row,expectations,'销售交付'))
            add(row,'sale_delivery',problems,source_ids)

        for row in invoices:
            d=row['data'];problems=[];source_ids=[];customer=d.get('customer') or {}
            seen=set()
            for line in d.get('lines',[]):
                delivery=all_deliveries.get(line.get('delivery_id'))
                source_ids.append(line.get('delivery_id'))
                if delivery is None:
                    try:delivery=self.get(line.get('delivery_id'),'sale_delivery')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):delivery=None
                if delivery is None or delivery['data'].get('status')!='posted':
                    problems.append('销售发票明细未关联有效销售交付');continue
                dd=delivery['data'];source_ids.append(delivery['data'].get('order_id'))
                if line.get('delivery_version')!=delivery['version']:problems.append('销售发票保存的交付版本与当前交付不一致')
                if customer.get('id')!=dd.get('customer',{}).get('id'):problems.append('销售发票客户与交付客户不一致')
                pair=(delivery['id'],line.get('delivery_line_id'))
                if pair in seen:problems.append('销售发票重复引用同一交付明细');continue
                seen.add(pair)
                if not any(x.get('id')==line.get('delivery_line_id') for x in dd.get('lines',[])):
                    problems.append('销售发票明细不存在于销售交付')
            add(row,'sale_invoice',problems,source_ids)

        for row in returns:
            d=row['data'];problems=[];source_ids=[]
            moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==row['id']];source_ids.extend(m['id'] for m in moves)
            for line in d.get('lines',[]):
                delivery=all_deliveries.get(line.get('delivery_id'));source_ids.append(line.get('delivery_id'))
                if delivery is None:
                    try:delivery=self.get(line.get('delivery_id'),'sale_delivery')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):delivery=None
                if delivery is None:
                    problems.append('销售退回明细未关联销售交付');continue
                if line.get('delivery_version')!=delivery['version']:problems.append('销售退回保存的交付版本与当前交付不一致')
                if d.get('customer',{}).get('id')!=delivery['data'].get('customer',{}).get('id'):
                    problems.append('销售退回客户与交付客户不一致')
                if line.get('invoice_id'):
                    invoice=next((x for x in invoices if x['id']==line.get('invoice_id')),None)
                    if invoice is None:
                        try:invoice=self.get(line.get('invoice_id'),'sale_invoice')
                        except (Conflict,Missing,TypeError,KeyError,ValueError):invoice=None
                    source_ids.append(line.get('invoice_id'))
                    if invoice is None or invoice['data'].get('status')!='posted':problems.append('销售退回引用的原销售发票不存在或未登记')
            if d.get('status')=='posted' and not d.get('journal_id'):problems.append('已记账销售退回缺少总账凭证')
            if any(x.get('line_type')=='goods' for x in d.get('lines',[])) and not moves:problems.append('商品销售退回缺少库存入库流水')
            if any(m['data'].get('source_kind') not in {None,row['kind']} or m['data'].get('source_code')!=d.get('code') or m['data'].get('operation')!='sale_return' for m in moves):
                problems.append('销售退回库存流水来源类型、编号或操作类型不一致')
            if d.get('status')=='posted' and d.get('journal_id'):
                expectations=[]
                for line in d.get('lines',[]):
                    net=decimal(line.get('net','0'));tax=decimal(line.get('tax','0'));gross=net+tax
                    expectations.extend([('revenue',net,ZERO),('output_tax',tax,ZERO),('receivable',ZERO,gross)])
                    if line.get('line_type')=='goods':
                        cost=decimal(line.get('inventory_net','0'));expectations.extend([('inventory',cost,ZERO),('cost_of_sales',ZERO,cost)])
                problems.extend(journal_account_problems(row,expectations,'销售退回'))
            add(row,'sale_return',problems,source_ids)

        for row in collections:
            d=row['data'];problems=[];source_ids=[];customer=d.get('customer') or {};seen=set()
            if d.get('direction') not in {'receipt','refund'}:problems.append('客户收退款方向不受支持')
            for allocation in d.get('allocations',[]):
                delivery=all_deliveries.get(allocation.get('delivery_id'));source_ids.append(allocation.get('delivery_id'))
                if delivery is None:
                    try:delivery=self.get(allocation.get('delivery_id'),'sale_delivery')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):delivery=None
                if delivery is None or delivery['data'].get('status')!='posted':problems.append('客户收退款未关联有效销售交付');continue
                if allocation.get('delivery_version')!=delivery['version']:problems.append('客户收退款保存的交付版本与当前交付不一致')
                if customer.get('id')!=delivery['data'].get('customer',{}).get('id'):problems.append('客户收退款客户与交付客户不一致')
                key=allocation.get('delivery_id')
                if key in seen:problems.append('客户收退款重复分配同一交付');seen.add(key)
                if d.get('direction')=='refund':
                    original=all_collections.get(allocation.get('refund_of'))
                    source_ids.append(allocation.get('refund_of'))
                    if original is None or original['data'].get('status')!='posted' or original['data'].get('direction')!='receipt':
                        problems.append('客户退款缺少有效原收款或原收款方向不一致')
                    elif type(allocation.get('refund_of_version')) is not int or original['version']!=allocation.get('refund_of_version'):
                        problems.append('客户退款保存的原收款版本与当前原单不一致')
            if d.get('status')=='posted' and not d.get('bank_reference'):problems.append('已记账客户收退款缺少银行资金凭据')
            if d.get('status')=='posted' and not d.get('journal_id'):problems.append('已记账客户收退款缺少总账凭证')
            if d.get('status')=='posted' and d.get('journal_id'):
                amount=decimal(d.get('total','0'));received=d.get('direction')=='receipt'
                problems.extend(journal_account_problems(row,[('receivable',ZERO,amount) if received else ('receivable',amount,ZERO),
                                                              ('bank',amount,ZERO) if received else ('bank',ZERO,amount)],'客户收退款'))
                problems.extend(sale_collection_journal_problems(row,'客户收退款'))
            add(row,'sale_collection',problems,source_ids)

        for row in sale_advances:
            d=row['data'];problems=[];source_ids=[];customer=d.get('customer') or {};customer_id=customer.get('id')
            if not customer_id:
                problems.append('客户预收缺少客户快照')
            else:
                source_ids.append(customer_id)
                try:
                    master=self.get(customer_id,'customer');md=master['data']
                    if customer.get('code')!=md.get('code') or customer.get('name')!=md.get('name'):
                        problems.append('客户预收客户快照与客户主数据不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append('客户预收引用的客户主数据不存在')
            if d.get('direction') not in {'receive','refund'}:problems.append('客户预收方向不正确')
            if d.get('direction')=='receive':
                if d.get('advance_id') or d.get('advance_version'):
                    problems.append('新客户预收不应带原预收退款来源')
            else:
                advance_id=d.get('advance_id');source_ids.append(advance_id);source=all_advances.get(advance_id)
                if source is None:
                    try:source=self.get(advance_id,'sale_advance')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):source=None
                if source is None:
                    problems.append('客户预收退款缺少原预收来源')
                else:
                    sd=source['data']
                    if sd.get('direction')!='receive' or sd.get('status')!='posted':problems.append('客户预收退款原来源不是已登记预收')
                    if d.get('advance_version')!=source['version']:problems.append('客户预收退款保存的原预收版本与当前原单不一致')
                    if customer_id!=sd.get('customer',{}).get('id'):problems.append('客户预收退款客户与原预收不一致')
            source_ids.append(d.get('correction_of'))
            if d.get('correction_of'):
                try:
                    original=self.get(d['correction_of'],'sale_advance')
                    if original['data'].get('status')!='cancelled':problems.append('客户预收更正来源不是已冲销原登记')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    problems.append('客户预收更正来源不存在或不可读')
            if d.get('status')=='posted' and not d.get('bank_reference'):problems.append('已登记客户预收缺少银行资金凭据')
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'客户预收'))
                if d.get('journal_id'):
                    amount=decimal(d.get('total','0'));received=d.get('direction')=='receive'
                    problems.extend(journal_account_problems(row,[('customer_advance',ZERO,amount) if received else ('customer_advance',amount,ZERO),
                                                                  ('bank',amount,ZERO) if received else ('bank',ZERO,amount)],'客户预收'))
                    problems.extend(sale_advance_bank_problems(row,'客户预收'))
            add(row,'sale_advance',problems,source_ids)

        for row in sale_advance_apps:
            d=row['data'];problems=[];source_ids=[d.get('advance_id'),d.get('delivery_id')]
            advance=all_advances.get(d.get('advance_id'))
            if advance is None:
                try:advance=self.get(d.get('advance_id'),'sale_advance')
                except (Conflict,Missing,TypeError,KeyError,ValueError):advance=None
            if advance is None:
                problems.append('客户预收核销缺少原预收来源')
            else:
                ad=advance['data']
                if ad.get('direction')!='receive' or ad.get('status')!='posted':problems.append('客户预收核销原来源不是已登记预收')
                if d.get('advance_version')!=advance['version']:problems.append('客户预收核销保存的原预收版本与当前原单不一致')
            try:delivery=self.get(d.get('delivery_id'),'sale_delivery')
            except (Conflict,Missing,TypeError,KeyError,ValueError):delivery=None
            if delivery is None:
                problems.append('客户预收核销缺少销售交付应收来源')
            else:
                dd=delivery['data']
                if dd.get('status')!='posted':problems.append('客户预收核销交付应收不是已记账状态')
                if d.get('delivery_version')!=delivery['version']:problems.append('客户预收核销保存的交付版本与当前原单不一致')
                if advance is not None and dd.get('customer',{}).get('id')!=advance['data'].get('customer',{}).get('id'):
                    problems.append('客户预收核销客户与交付客户不一致')
            if d.get('status')=='posted':
                problems.extend(journal_problems(row,'客户预收核销'))
                problems.extend(sale_advance_apply_journal_problems(row,'客户预收核销'))
                if d.get('journal_id'):
                    amount=decimal(d.get('total','0'));problems.extend(journal_account_problems(row,[('customer_advance',amount,ZERO),('receivable',ZERO,amount)],'客户预收核销'))
            add(row,'sale_advance_apply',problems,source_ids)

        return {'items':items,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读审计销售订单客户来源、交付订单版本、发票/退回来源、客户收退款、客户预收/核销来源、库存流水、银行凭据和总账凭证；不自动改写销售、应收、资金或历史报告。'}

    def sales_reversal_integrity_at(self,date_from,date_to,filters=None):
        """Audit sales cancellations against retained void requests and reversal journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        kinds=('sale_order','sale_delivery','sale_invoice','sale_return','sale_collection','sale_advance','sale_advance_apply')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {},data.get('customer') or {}]
            groups.extend(line.get('references') or {} for line in data.get('lines',[]))
            groups.extend(part.get('references') or {} for part in data.get('allocations',[]))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value)
                       for group in groups if isinstance(group,dict))

        def source_date(data):
            return data.get('posting_date') or data.get('order_date') or data.get('invoice_date') or ''
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)

        result=[];problem_count=0
        for kind in kinds:
            for row in self.rows(kind):
                try:
                    self._require_sales_document_shape(row,kind)
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    data=row.get('data') if isinstance(row,dict) and isinstance(row.get('data'),dict) else {}
                    original_date=source_date(data)
                    if not any(date_from<=when<=date_to for when in [original_date] if when):
                        continue
                    problem_count+=1
                    result.append({'kind':kind,'id':row.get('id'),'code':data.get('code',''),'status':data.get('status',''),
                        'posting_date':original_date,'void_request_id':data.get('void_request_id'),'void_posting_date':'',
                        'journal_id':data.get('journal_id'),'journal_source_version':None,
                        'reversal_journal_id':data.get('reversal_journal_id'),'reversal_journal_source_version':None,
                        'problems':['销售来源结构不完整，未参与冲销关系推断'],
                        'basis':'原销售记录保留；结构不完整时只列冲销来源异常，不自动补冲销或推断反向凭证。'})
                    continue
                data=row['data'];original_date=source_date(data);void_id=data.get('void_request_id');void_date=''
                try:
                    void_date=self.get(void_id,'void_request')['data'].get('posting_date','') if void_id else ''
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    void_date=''
                activity=[original_date,void_date]
                if not any(date_from<=when<=date_to for when in activity if when) or not scoped(data):continue
                issues=[];request=None;reversal_id=data.get('reversal_journal_id');qd={}
                original_journal_source_version=journal_source_version(data.get('journal_id'))
                reversal_journal_source_version=journal_source_version(reversal_id)
                if data.get('journal_id') and not source_version_valid(original_journal_source_version,row['version']):
                    issues.append('销售原凭证来源版本缺失或高于销售原单版本')
                if data.get('status')=='cancelled':
                    if not void_id:
                        issues.append('已冲销销售单据缺少冲销申请')
                    else:
                        try:
                            request=self.get(void_id,'void_request');qd=request['data']
                            if qd.get('status')!='approved':issues.append('销售冲销申请不是已批准状态')
                            if qd.get('target_id')!=row['id'] or qd.get('target_kind')!=kind:
                                issues.append('销售冲销申请目标原单不一致')
                            if qd.get('target_code')!=data.get('code'):
                                issues.append('销售冲销申请保存的原单编号不一致')
                            if qd.get('target_version') is None or qd.get('target_version')>=row['version']:
                                issues.append('销售冲销申请目标版本未落在原单更正前版本')
                            if original_date and qd.get('posting_date','')<original_date:
                                issues.append('销售冲销日期早于原单发生或记账日期')
                            reversal_id=reversal_id or qd.get('reversal_journal_id')
                        except (Conflict,Missing,TypeError,KeyError,ValueError):
                            issues.append('销售冲销申请不存在或不可读')
                    if data.get('journal_id'):
                        if not reversal_id:
                            issues.append('销售原单有总账凭证但缺少冲销凭证')
                        else:
                            try:
                                reversal=self.get(reversal_id,'journal');rd=reversal['data']
                                reversal_journal_source_version=rd.get('source_version')
                                if rd.get('status')!='posted':issues.append('销售冲销凭证不是已记账状态')
                                if rd.get('reverses_id')!=data.get('journal_id'):issues.append('销售冲销凭证未指向原总账凭证')
                                if rd.get('source_kind')!='erp_business_void_request' or rd.get('source_id')!=void_id:
                                    issues.append('销售冲销凭证来源不是当前冲销申请')
                                if rd.get('source_code')!=qd.get('code'):
                                    issues.append('销售冲销凭证来源编号与冲销申请不一致')
                                entries=rd.get('entries',[])
                                if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                                    issues.append('销售冲销凭证借贷合计不平')
                                if original_date and rd.get('posting_date','')<original_date:issues.append('销售冲销凭证日期早于原凭证日期')
                                if not source_version_valid(reversal_journal_source_version,request['version'] if request is not None else 1):
                                    issues.append('销售冲销凭证来源版本缺失或高于冲销申请版本')
                            except (Conflict,Missing,TypeError,KeyError,ValueError):
                                issues.append('销售冲销凭证不存在或不可读')
                    elif reversal_id:
                        issues.append('无金额销售原单不应保存冲销凭证')
                elif void_id:
                    issues.append('有效销售单据不应已经写入冲销申请关联')
                if data.get('status')=='cancelled' and data.get('journal_id'):
                    try:
                        journal=self.get(data['journal_id'],'journal');jd=journal['data']
                        if jd.get('status')!='reversed' or jd.get('reversed_by')!=reversal_id:
                            issues.append('销售原总账凭证未标记为已由当前冲销凭证冲销')
                        if not source_version_valid(jd.get('source_version'),row['version']):
                            issues.append('销售原总账凭证来源版本缺失或高于销售原单版本')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('销售原总账凭证不存在或不可读')
                if issues:problem_count+=1
                result.append({'kind':kind,'id':row['id'],'code':data.get('code',''),'status':data.get('status',''),
                    'posting_date':original_date,'void_request_id':void_id,'void_posting_date':void_date,
                    'journal_id':data.get('journal_id'),'journal_source_version':original_journal_source_version,
                    'reversal_journal_id':reversal_id,'reversal_journal_source_version':reversal_journal_source_version,
                    'problems':sorted(set(issues)),'basis':'按保留销售原单、冲销申请、原总账凭证和反向凭证核对目标、版本、状态与日期；不自动补冲销、不覆盖销售、应收或历史报告。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'销售订单、交付、发票、退回和客户收退款的冲销只读审计；已冲销单据必须能回到已批准申请和匹配反向凭证，原审批与历史继续独立保留。'}

    def finance_reversal_integrity_at(self,date_from,date_to,filters=None):
        """Audit reversals for expense, asset, payroll, service and other finance documents.

        This is deliberately read-only.  It verifies that a cancelled source row
        still points to its approved void request and (when the original carried
        a journal) to the matching posted reversal journal.  Original rows,
        versions, approval history and reports are never rewritten.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        kinds=('expense_accrual','expense_settlement','asset_acquisition','asset_depreciation','asset_disposal',
               'asset_repair_accrual','asset_repair_payment','payroll_accrual','payroll_settlement',
               'service_accrual','service_credit','obligation_cash','service_advance_apply',
               'native_cash_journal','native_cash_link',
               'employee_advance_expense_clearance','employee_advance_payroll_offset','employee_advance_legacy_adoption',
               'settlement_adjustment','profit_close','obligation_conclusion')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {},data.get('customer') or {}]
            groups.extend(x.get('references') or {} for x in data.get('lines',[]) if isinstance(x,dict))
            groups.extend(x.get('references') or {} for x in data.get('allocations',[]) if isinstance(x,dict))
            groups.extend(x.get('references') or {} for x in data.get('applications',[]) if isinstance(x,dict))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value)
                       for group in groups if isinstance(group,dict))

        def source_date(data):
            return data.get('posting_date') or data.get('effective_on') or data.get('performance_on') \
                or data.get('actual_on') or (data.get('period','')+'-01' if data.get('period') else '') \
                or (data.get('month','')+'-01' if data.get('month') else '')
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            # A finance reversal audit must distinguish legacy rows whose
            # journal source version is absent from a verified source.  Missing
            # versions remain readable and are reported as integrity issues;
            # they must never be treated as implicitly valid for a new close
            # or reversal decision.
            return type(value) is int and value>=1 and value<=source_version

        result=[];problem_count=0
        for kind in kinds:
            for row in self.rows(kind):
                try:
                    self._require_reversal_source_shape(row,kind)
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    data=row.get('data') if isinstance(row,dict) and isinstance(row.get('data'),dict) else {}
                    original_date=source_date(data)
                    if not any(date_from<=when<=date_to for when in [original_date] if when):
                        continue
                    problem_count+=1
                    result.append({'kind':kind,'id':row.get('id'),'code':data.get('code',''),'status':data.get('status',''),
                        'posting_date':original_date,'void_request_id':data.get('void_request_id'),'void_posting_date':'',
                        'journal_id':data.get('journal_id'),'journal_source_version':None,
                        'reversal_journal_id':data.get('reversal_journal_id'),'reversal_journal_source_version':None,
                        'problems':['职能财务单来源结构不完整，未参与冲销关系推断'],
                        'basis':'职能财务原单保留；结构不完整时只列冲销来源异常，不自动补反向凭证或改写历史。'})
                    continue
                data=row['data'];status=data.get('status','')
                if status not in {'approved','closed','posted','cancelled'}:continue
                original_date=source_date(data);void_id=data.get('void_request_id');void_date='';request=None
                try:
                    void_date=self.get(void_id,'void_request')['data'].get('posting_date','') if void_id else ''
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    void_date=''
                if not any(date_from<=when<=date_to for when in (original_date,void_date) if when) or not scoped(data):continue
                issues=[];reversal_id=data.get('reversal_journal_id');qd={}
                original_journal_source_version=journal_source_version(data.get('journal_id'))
                reversal_journal_source_version=journal_source_version(reversal_id)
                if data.get('journal_id') and not source_version_valid(original_journal_source_version,row['version']):
                    issues.append('原职能凭证来源版本缺失或高于原职能单据版本')
                if status=='cancelled':
                    if not void_id:
                        issues.append('已冲销职能单据缺少冲销申请')
                    else:
                        try:
                            request=self.get(void_id,'void_request');qd=request['data']
                            if qd.get('status')!='approved':issues.append('冲销申请不是已批准状态')
                            if qd.get('target_id')!=row['id'] or qd.get('target_kind')!=kind:
                                issues.append('冲销申请目标原单不一致')
                            if qd.get('target_code')!=data.get('code'):
                                issues.append('冲销申请保存的原单编号不一致')
                            if qd.get('target_version') is None or qd.get('target_version')>=row['version']:
                                issues.append('冲销申请目标版本未落在原单更正前版本')
                            if original_date and qd.get('posting_date','')<original_date:
                                issues.append('冲销日期早于原单发生或记账日期')
                            reversal_id=reversal_id or qd.get('reversal_journal_id')
                        except (Conflict,Missing,TypeError,KeyError,ValueError):
                            issues.append('冲销申请不存在或不可读')
                    if data.get('journal_id'):
                        if not reversal_id:
                            issues.append('原职能单据有总账凭证但缺少冲销凭证')
                        else:
                            try:
                                reversal=self.get(reversal_id,'journal');rd=reversal['data']
                                reversal_journal_source_version=rd.get('source_version')
                                if rd.get('status')!='posted':issues.append('冲销凭证不是已记账状态')
                                if rd.get('reverses_id')!=data.get('journal_id'):issues.append('冲销凭证未指向原总账凭证')
                                if rd.get('source_kind')!='erp_business_void_request' or rd.get('source_id')!=void_id:
                                    issues.append('冲销凭证来源不是当前冲销申请')
                                if rd.get('source_code')!=qd.get('code'):
                                    issues.append('冲销凭证来源编号与冲销申请不一致')
                                entries=rd.get('entries',[])
                                if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                                    issues.append('冲销凭证借贷合计不平')
                                if original_date and rd.get('posting_date','')<original_date:
                                    issues.append('冲销凭证日期早于原凭证日期')
                                if not source_version_valid(reversal_journal_source_version,request['version'] if request is not None else 1):
                                    issues.append('冲销凭证来源版本缺失或高于冲销申请版本')
                            except (Conflict,Missing,TypeError,KeyError,ValueError):
                                issues.append('冲销凭证不存在或不可读')
                    elif reversal_id:
                        issues.append('无金额职能原单不应保存冲销凭证')
                elif void_id:
                    issues.append('有效职能单据不应已经写入冲销申请关联')
                if status=='cancelled' and data.get('journal_id'):
                    try:
                        journal=self.get(data['journal_id'],'journal');jd=journal['data']
                        if jd.get('status')!='reversed' or jd.get('reversed_by')!=reversal_id:
                            issues.append('原总账凭证未标记为已由当前冲销凭证冲销')
                        if not source_version_valid(jd.get('source_version'),row['version']):
                            issues.append('原总账凭证来源版本缺失或高于原职能单据版本')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('原总账凭证不存在或不可读')
                if issues:problem_count+=1
                result.append({'kind':kind,'id':row['id'],'code':data.get('code',''),'status':status,
                    'posting_date':original_date,'void_request_id':void_id,'void_posting_date':void_date,
                    'journal_id':data.get('journal_id'),'journal_source_version':original_journal_source_version,
                    'reversal_journal_id':reversal_id,'reversal_journal_source_version':reversal_journal_source_version,
                    'problems':sorted(set(issues)),
                    'basis':'按保留职能原单、冲销申请、原总账凭证和反向凭证核对目标、版本、状态与日期；不自动补冲销、不覆盖原记录或历史报告。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'报销、资产、工资、服务履约、资金归属、非现金结算及其他职能单据的冲销只读审计；异常只进入工作台、报告与期末来源清单，原审批与历史继续独立保留。'}

    def expense_chain_at(self,date_from,date_to,filters=None):
        """Audit approved expense accruals, settlements and retained journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def in_scope(data):
            if not filters:return True
            groups=[data.get('references',{})]+[x.get('references',{}) for x in data.get('lines',[])]
            return any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
        accruals=[r for r in self.rows('expense_accrual') if r['data'].get('status')=='posted'
                  and r['data'].get('posting_date','')<=date_to and in_scope(r['data'])]
        settlements=[r for r in self.rows('expense_settlement') if r['data'].get('status')=='posted'
                     and r['data'].get('posting_date','')<=date_to]
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)
        def expense_accrual_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_expense_accrual_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def expense_settlement_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_expense_settlement_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        result=[];problem_ids=[]
        for accrual in accruals:
            d=accrual['data'];related=[r for r in settlements if r['data'].get('accrual_id')==accrual['id']]
            activity=[d.get('posting_date','')]+[r['data'].get('posting_date','') for r in related]
            if not any(date_from<=when<=date_to for when in activity if when):continue
            problems=[]
            if not d.get('journal_id'):problems.append(d['code']+' 缺少费用入账凭证')
            problems.extend(expense_accrual_journal_problems(accrual,d['code']+' '))
            accrual_journal_source_version=journal_source_version(d.get('journal_id'))
            if d.get('journal_id') and not source_version_valid(accrual_journal_source_version,accrual['version']):problems.append(d['code']+' 费用入账凭证来源版本缺失或高于当前费用单据')
            if not d.get('native_claim_id') or type(d.get('native_claim_version')) is not int:
                problems.append(d['code']+' 缺少原报销申请版本关联')
            payment_total=sum((decimal(r['data'].get('total','0')) for r in related if r['data'].get('direction')=='payment'),ZERO)
            refund_total=sum((decimal(r['data'].get('total','0')) for r in related if r['data'].get('direction')=='refund'),ZERO)
            for settlement in related:
                sd=settlement['data']
                if not sd.get('journal_id'):problems.append(sd['code']+' 缺少报销资金凭证')
                problems.extend(expense_settlement_journal_problems(settlement,sd['code']+' '))
                settlement_journal_source_version=journal_source_version(sd.get('journal_id'))
                if sd.get('journal_id') and not source_version_valid(settlement_journal_source_version,settlement['version']):problems.append(sd['code']+' 报销资金凭证来源版本缺失或高于当前资金单据')
                if sd.get('native_claim_id')!=d.get('native_claim_id'):problems.append(sd['code']+' 原报销关联不一致')
                if sd.get('direction') not in {'payment','refund'}:problems.append(sd['code']+' 资金方向不正确')
                if not sd.get('native_cash_id') or not sd.get('native_allocation_id'):
                    problems.append(sd['code']+' 缺少原资金归属关联')
            total=decimal(d.get('total','0'))
            paid_net=payment_total-refund_total
            if refund_total>payment_total:problems.append(d['code']+' 退款超过已付款金额')
            if paid_net>total:problems.append(d['code']+' 实际付款超过核准报销金额')
            outstanding=max(total-paid_net,ZERO);refund_due=max(-paid_net,ZERO)
            stage='费用已入账待付款' if paid_net==ZERO else '部分付款' if outstanding else '已结清'
            if problems:problem_ids.append(accrual['id'])
            result.append({'id':accrual['id'],'code':d['code'],'native_claim_id':d.get('native_claim_id'),
                'native_claim_code':d.get('native_claim_code',''),'native_claim_version':d.get('native_claim_version'),
                'title':d.get('title',''),'claimant':d.get('claimant',''),'total':money(total),
                'paid':money(paid_net),'payment_total':money(payment_total),'refund_total':money(refund_total),
                'outstanding':money(outstanding),'refund_due':money(refund_due),'stage':stage,
                'settlement_codes':[r['data']['code'] for r in related],
                'payment_references':[r['data'].get('native_cash_reference','未登记') for r in related],
                'native_original_count':len(d.get('native_originals',[])),'journal_ids':{'accrual':d.get('journal_id'),
                    'settlements':[r['data'].get('journal_id') for r in related if r['data'].get('journal_id')]},
                'journal_source_versions':{'accrual':{'journal_id':d.get('journal_id'),'version':accrual_journal_source_version} if d.get('journal_id') else None,
                                           'settlements':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related if r['data'].get('journal_id')]},
                'references':deepcopy(d.get('references',{})),'problems':problems,
                'basis':'按原报销申请版本、核准费用入账、实际资金归属和付款/退款凭证重建；原申请、原件、审批和历史报告继续保留。'})
        return {'items':result,'problem_count':len(problem_ids),
            'basis':'费用连续链路审计只读现有报销费用入账、资金归属、付款/退款和总账凭证关系，不改写原申请或历史。'}

    def expense_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit expense source snapshots, budget commitments and cash bindings."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(line.get('references') or {} for line in data.get('lines',[]))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value)
                       for group in groups)

        def journal_source_version(row):
            journal_id=row.get('data',{}).get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None

        def journal_issues(row,role):
            data=row['data'];issues=[];journal_id=data.get('journal_id')
            if not journal_id:return [role+'缺少总账凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal['data']
                if jd.get('status') not in {'posted','reversed'}:issues.append(role+'关联总账凭证状态不正确')
                if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                    issues.append(role+'与总账凭证来源不一致')
                if jd.get('posting_date')!=data.get('posting_date'):
                    issues.append(role+'总账凭证日期与业务记账日期不一致')
                source_version=jd.get('source_version')
                if (type(source_version) is not int or source_version<1
                        or source_version>row['version']):
                    issues.append(role+'总账凭证来源版本缺失或高于当前费用单据')
                entries=jd.get('entries',[])
                if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                    issues.append(role+'总账凭证借贷合计不平')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                issues.append(role+'关联总账凭证不存在或不可读')
            return issues

        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[]
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems

        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[]
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems

        def expense_accrual_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_expense_accrual_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        def expense_settlement_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_expense_settlement_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        accruals={r['id']:r for r in self.rows('expense_accrual') if r['data'].get('status') in {'posted','cancelled'}}
        settlements=[r for r in self.rows('expense_settlement') if r['data'].get('status') in {'posted','cancelled'}]
        result=[];problem_count=0
        for row in accruals.values():
            data=row['data'];when=data.get('posting_date','');void_date=''
            if data.get('void_request_id'):
                try:void_date=self.get(data['void_request_id'],'void_request')['data'].get('posting_date','')
                except (Conflict,Missing,TypeError,KeyError,ValueError):void_date=''
            if not any(date_from<=x<=date_to for x in (when,void_date) if x) or not scoped(data):continue
            issues=[];source_ids=[data.get('native_claim_id'),data.get('budget_commitment_id'),data.get('journal_id')]
            if not data.get('native_claim_id') or type(data.get('native_claim_version')) is not int:
                issues.append('费用入账缺少原报销申请版本关联')
            if not data.get('native_basis'):issues.append('费用入账缺少原报销来源指纹')
            if not data.get('budget_commitment_id'):issues.append('费用入账缺少预算预留来源')
            if data.get('status')=='posted':
                issues.extend(journal_issues(row,'费用入账'))
                issues.extend(expense_accrual_journal_problems(row,'费用入账'))
                if data.get('journal_id'):
                    accrual_amount=decimal(data.get('total','0'));issues.extend(journal_account_problems(row,[('expense',accrual_amount,ZERO),('expense_payable',ZERO,accrual_amount)],'费用入账'))
            total=decimal(data.get('total','0'));line_total=ZERO
            for line in data.get('lines',[]):
                amount=decimal(line.get('amount','0'));line_total+=amount
                if amount<ZERO:issues.append('费用明细金额不能为负数')
                if line.get('references')!=data.get('references'):issues.append('费用明细归属与费用入账归属不一致')
            if line_total!=total:issues.append('费用明细合计与费用入账总额不一致')
            commitment=None
            try:commitment=self.get(data.get('budget_commitment_id'),'expense_commitment')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('费用预算预留不存在或不可读')
            if commitment is not None:
                cd=commitment['data'];source_ids.append(commitment['id'])
                if cd.get('claim_id')!=data.get('native_claim_id'):issues.append('预算预留与原报销申请不一致')
                if decimal(cd.get('total','0'))!=total:issues.append('预算预留金额与费用入账金额不一致')
                if cd.get('references')!=data.get('references'):issues.append('预算预留归属与费用入账归属不一致')
                if cd.get('status') not in {'reserved','released'}:issues.append('预算预留状态不在可追溯范围')
            related=[x for x in settlements if x['data'].get('accrual_id')==row['id']]
            paid=refund=ZERO;settlement_codes=[]
            for settlement in related:
                sd=settlement['data'];settlement_codes.append(sd.get('code',''));source_ids.extend([settlement['id'],sd.get('native_allocation_id'),sd.get('native_cash_id'),sd.get('journal_id')])
                if sd.get('native_claim_id')!=data.get('native_claim_id'):issues.append(sd.get('code','资金单')+'原报销关联不一致')
                if sd.get('direction') not in {'payment','refund'}:issues.append(sd.get('code','资金单')+'资金方向不正确')
                amount=decimal(sd.get('total','0'))
                if amount<=ZERO:issues.append(sd.get('code','资金单')+'资金金额必须为正数')
                if sd.get('references')!=data.get('references'):issues.append(sd.get('code','资金单')+'归属与费用入账不一致')
                if not sd.get('native_allocation_id') or type(sd.get('native_allocation_version')) is not int:issues.append(sd.get('code','资金单')+'缺少原资金归属版本')
                if not sd.get('native_cash_id') or not sd.get('native_cash_reference'):issues.append(sd.get('code','资金单')+'缺少原资金及凭据关联')
                if sd.get('status')=='posted':
                    issues.extend(journal_issues(settlement,'报销资金'))
                    issues.extend(expense_settlement_journal_problems(settlement,'报销资金'))
                    if sd.get('journal_id'):
                        paid_direction=sd.get('direction')=='payment'
                        issues.extend(journal_account_problems(settlement,[('expense_payable',amount if paid_direction else ZERO,amount if not paid_direction else ZERO),('bank',ZERO,amount) if paid_direction else ('bank',amount,ZERO)],'报销资金'))
                if sd.get('direction')=='payment':paid+=amount
                elif sd.get('direction')=='refund':refund+=amount
            if refund>paid:issues.append('报销退款超过已付款金额')
            if paid-refund>total:issues.append('报销净付款超过核准费用金额')
            if issues:problem_count+=1
            result.append({'id':row['id'],'kind':'expense_accrual','code':data.get('code',''),'status':data.get('status',''),
                'posting_date':when,'void_posting_date':void_date,'native_claim_id':data.get('native_claim_id'),
                'native_claim_code':data.get('native_claim_code',''),'budget_commitment_id':data.get('budget_commitment_id'),
                'settlement_codes':settlement_codes,'paid':money(paid),'refund':money(refund),'total':money(total),
                'journal_source_version':journal_source_version(row),
                'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),
                'basis':'按原报销申请版本、预算预留、费用明细、原生资金归属、银行凭据和总账来源重建；原申请、原件、审批、资金和历史报告继续保留。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读审计报销费用入账与资金入账的原报销、预算、来源指纹、明细归属、原生资金和总账关系；不自动补预算、不新增资金、不修复历史。'}

    def asset_chain_at(self,date_from,date_to,filters=None):
        """Audit fixed-asset capitalization, depreciation and disposal journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def in_scope(data):
            if not filters:return True
            refs=data.get('references',{})
            return all((refs.get(k) or {}).get('id')==v for k,v in filters.items() if v)
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)
        def asset_acquisition_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_acquisition_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def asset_depreciation_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_depreciation_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def asset_disposal_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_disposal_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        result=[];problem_ids=[]
        for card in self.rows('fixed_asset'):
            d=card['data']
            try:
                acquisition=self.get(d.get('acquisition_id'),'asset_acquisition')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                when=d.get('posting_date','')
                if not in_scope(d) or not date_from<=when<=date_to:continue
                problem_ids.append(card['id'])
                result.append({'id':card['id'],'code':d.get('asset_code',d.get('code','')),'title':d.get('title',''),
                    'acquisition_code':'','acquisition_version':None,'depreciation_codes':[],'disposal_code':None,
                    'cost':d.get('cost','0.00'),'depreciation':'0.00','carrying_value':d.get('cost','0.00'),
                    'residual_value':d.get('residual_value','0.00'),'disposal_proceeds':'0.00','stage':'待核对',
                    'journal_ids':{'acquisition':None,'depreciation':[],'disposal':[]},'journal_source_versions':{'acquisition':None,'depreciation':[],'disposal':[]},'references':deepcopy(d.get('references',{})),
                    'problems':['资产资本化来源不存在或不可读'],'basis':'资产卡片保留但资本化来源不可读；原卡片、原件和历史记录继续保留，需回原资料核对。'})
                continue
            if acquisition['data'].get('status')!='posted' or acquisition['data'].get('posting_date','')>date_to or not in_scope(d):continue
            depreciation=[r for r in self.rows('asset_depreciation',status='posted') if any(x.get('asset_id')==card['id'] for x in r['data'].get('lines',[])) and r['data'].get('posting_date','')<=date_to]
            disposals=[r for r in self.rows('asset_disposal',status='posted') if r['data'].get('asset_id')==card['id'] and r['data'].get('posting_date','')<=date_to]
            activity=[acquisition['data'].get('posting_date','')]+[r['data'].get('posting_date','') for r in depreciation+disposals]
            if not any(date_from<=when<=date_to for when in activity if when):continue
            problems=[]
            if not acquisition['data'].get('journal_id'):problems.append(acquisition['data']['code']+' 缺少资产资本化凭证')
            problems.extend(asset_acquisition_journal_problems(acquisition,acquisition['data']['code']+' '))
            acquisition_journal_source_version=journal_source_version(acquisition['data'].get('journal_id'))
            if acquisition['data'].get('journal_id') and not source_version_valid(acquisition_journal_source_version,acquisition['version']):problems.append(acquisition['data']['code']+' 资产资本化凭证来源版本缺失或高于当前入账单据')
            if d.get('acquisition_id')!=acquisition['id']:problems.append(d['code']+' 资产卡片来源不一致')
            depreciation_total=ZERO;depreciation_codes=[];depreciation_journals=[]
            for row in depreciation:
                if not row['data'].get('journal_id'):problems.append(row['data']['code']+' 缺少折旧凭证')
                problems.extend(asset_depreciation_journal_problems(row,row['data']['code']+' '))
                depreciation_journal_source_version=journal_source_version(row['data'].get('journal_id'))
                if row['data'].get('journal_id') and not source_version_valid(depreciation_journal_source_version,row['version']):problems.append(row['data']['code']+' 折旧凭证来源版本缺失或高于当前折旧单据')
                depreciation_total+=sum((decimal(x.get('amount','0')) for x in row['data'].get('lines',[]) if x.get('asset_id')==card['id']),ZERO)
                depreciation_codes.append(row['data']['code'])
                if row['data'].get('journal_id'):depreciation_journals.append(row['data']['journal_id'])
            disposal=disposals[-1] if disposals else None
            if len(disposals)>1:problems.append(d['code']+' 存在多份有效处置核销')
            if disposal and not disposal['data'].get('journal_id'):problems.append(disposal['data']['code']+' 缺少资产处置凭证')
            if disposal:problems.extend(asset_disposal_journal_problems(disposal,disposal['data']['code']+' '))
            disposal_journal_source_version=journal_source_version(disposal['data'].get('journal_id')) if disposal and disposal['data'].get('journal_id') else None
            if disposal and disposal['data'].get('journal_id') and not source_version_valid(disposal_journal_source_version,disposal['version']):problems.append(disposal['data']['code']+' 资产处置凭证来源版本缺失或高于当前处置单据')
            cost=decimal(d.get('cost','0'));residual=decimal(d.get('residual_value','0'))
            if depreciation_total>cost-residual:problems.append(d['code']+' 累计折旧超过可折旧金额')
            carrying=max(cost-depreciation_total,ZERO)
            disposal_value=decimal(disposal['data'].get('proceeds','0')) if disposal else ZERO
            stage='已处置' if disposal else '在用'
            if problems:problem_ids.append(card['id'])
            result.append({'id':card['id'],'code':d.get('asset_code',d.get('code','')),'title':d.get('title',''),
                'acquisition_code':acquisition['data']['code'],'acquisition_version':acquisition['version'],
                'depreciation_codes':depreciation_codes,'disposal_code':disposal['data']['code'] if disposal else None,
                'cost':money(cost),'depreciation':money(depreciation_total),'carrying_value':money(ZERO if disposal else carrying),
                'residual_value':money(residual),'disposal_proceeds':money(disposal_value),'stage':stage,
                'journal_ids':{'acquisition':acquisition['data'].get('journal_id'),'depreciation':depreciation_journals,
                               'disposal':[disposal['data'].get('journal_id')] if disposal and disposal['data'].get('journal_id') else []},
                'journal_source_versions':{'acquisition':{'journal_id':acquisition['data'].get('journal_id'),'version':acquisition_journal_source_version} if acquisition['data'].get('journal_id') else None,
                                           'depreciation':[{'journal_id':row['data'].get('journal_id'),'version':journal_source_version(row['data'].get('journal_id'))} for row in depreciation if row['data'].get('journal_id')],
                                           'disposal':[{'journal_id':disposal['data'].get('journal_id'),'version':disposal_journal_source_version}] if disposal and disposal['data'].get('journal_id') else []},
                'references':deepcopy(d.get('references',{})),'problems':problems,
                'basis':'按固定资产资本化、逐月折旧、处置核销和总账凭证关系重建；资产卡片、原件、审批版本与历史报告继续保留。'})
        return {'items':result,'problem_count':len(problem_ids),
            'basis':'固定资产连续链路审计只读资产资本化、折旧、处置和总账凭证关系，不改写资产卡片或历史。'}

    def asset_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit fixed-asset source versions, repair payables and cash journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(x.get('references') or {} for x in data.get('lines',[]) if isinstance(x,dict))
            groups.extend(x.get('references') or {} for x in data.get('allocations',[]) if isinstance(x,dict))
            return any(all((refs.get(key) or {}).get('id')==value for key,value in filters.items() if value)
                       for refs in groups)

        def journal_source_version(row):
            journal_id=row.get('data',{}).get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None

        def journal_issues(row,role):
            data=row['data'];issues=[];journal_id=data.get('journal_id')
            if not journal_id:return [role+'缺少总账凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal['data']
                if jd.get('status') not in {'posted','reversed'}:issues.append(role+'关联总账凭证状态不正确')
                if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                    issues.append(role+'与总账凭证来源不一致')
                if jd.get('posting_date')!=data.get('posting_date'):
                    issues.append(role+'总账凭证日期与业务记账日期不一致')
                source_version=jd.get('source_version')
                if (type(source_version) is not int or source_version<1
                        or source_version>row['version']):
                    issues.append(role+'总账凭证来源版本缺失或高于当前资产单据')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                issues.append(role+'关联总账凭证不存在或不可读')
            return issues

        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:
                entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return []
            problems=[]
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries
                           if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries
                            if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems

        def asset_acquisition_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_acquisition_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        def asset_depreciation_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_depreciation_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        def asset_disposal_journal_problems(row,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_asset_disposal_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []

        result=[];problem_count=0
        for card in self.rows('fixed_asset'):
            d=card['data'];acq=None;issues=[];source_ids=[card['id'],d.get('acquisition_id')]
            try:acq=self.get(d.get('acquisition_id'),'asset_acquisition')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('资产卡片入账来源不存在或不可读')
            if acq is None:
                when=d.get('posting_date','')
                if date_from<=when<=date_to and scoped(d):
                    problem_count+=1
                    result.append({'id':card['id'],'kind':'fixed_asset','code':d.get('asset_code',d.get('code','')),'status':d.get('status','needs_review'),
                        'posting_date':when,'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),
                        'basis':'资产卡片仍保留但资本化来源不可读；原卡片、原件和历史版本继续保留，等待回原资料核对。'})
                continue
            acquisition_date=acq['data'].get('posting_date','');
            if acq['data'].get('status') not in {'posted','cancelled'}:issues.append('资产入账来源状态不在可追溯范围')
            if acq['data'].get('asset_id') not in {None,card['id']}:issues.append('资产入账记录与资产卡片不一致')
            if d.get('acquisition_id')!=acq['id']:issues.append('资产卡片入账来源ID不一致')
            if acq['data'].get('status')=='posted':
                issues.extend(journal_issues(acq,'资产资本化'))
                issues.extend(asset_acquisition_journal_problems(acq,'资产资本化'))
                if acq['data'].get('journal_id'):
                    cost=decimal(acq['data'].get('cost','0'));issues.extend(journal_account_problems(acq,[('fixed_asset',cost,ZERO),('inventory',ZERO,cost)],'资产资本化'))
            moves=[m for m in self.rows('stock_move') if m['data'].get('source_id')==acq['id']]
            source_ids.extend(m['id'] for m in moves)
            if decimal(d.get('cost','0')) and not moves:issues.append('资产资本化缺少库存转出流水')
            if any(m['data'].get('operation')!='asset_capitalization' for m in moves):issues.append('资产资本化库存流水操作类型不一致')
            depreciation=[r for r in self.rows('asset_depreciation') if r['data'].get('status') in {'posted','cancelled'} and any(x.get('asset_id')==card['id'] for x in r['data'].get('lines',[]))]
            disposal=[r for r in self.rows('asset_disposal') if r['data'].get('status') in {'posted','cancelled'} and r['data'].get('asset_id')==card['id']]
            repair_accruals=[r for r in self.rows('asset_repair_accrual') if r['data'].get('status') in {'posted','cancelled'} and r['data'].get('asset_card_id')==card['id']]
            repair_ids={r['id'] for r in repair_accruals};repair_payments=[r for r in self.rows('asset_repair_payment') if r['data'].get('asset_repair_accrual_id') in repair_ids and r['data'].get('status') in {'posted','cancelled'}]
            activity=[acquisition_date]+[r['data'].get('posting_date','') for r in depreciation+disposal+repair_accruals+repair_payments]
            if not any(date_from<=x<=date_to for x in activity if x) or not scoped(d):continue
            for row in depreciation:
                source_ids.append(row['id']);
                for line in row['data'].get('lines',[]):
                    if line.get('asset_id')==card['id'] and (type(line.get('asset_version')) is not int or line.get('asset_version')>card['version']):issues.append(row['data'].get('code','折旧单')+'保存的资产版本无效')
                if row['data'].get('status')=='posted':
                    issues.extend(journal_issues(row,'资产折旧'))
                    issues.extend(asset_depreciation_journal_problems(row,'资产折旧'))
                    if row['data'].get('journal_id'):
                        amount=sum((decimal(line.get('amount','0')) for line in row['data'].get('lines',[]) if line.get('asset_id')==card['id']),ZERO)
                        issues.extend(journal_account_problems(row,[('expense',amount,ZERO),('depreciation',ZERO,amount)],'资产折旧'))
            if len(disposal)>1:issues.append('同一资产存在多份有效处置记录')
            for row in disposal:
                source_ids.append(row['id'])
                if type(row['data'].get('asset_version')) is not int or row['data'].get('asset_version')>card['version']:issues.append(row['data'].get('code','处置单')+'保存的资产版本无效')
                if row['data'].get('status')=='posted':
                    issues.extend(journal_issues(row,'资产处置'))
                    issues.extend(asset_disposal_journal_problems(row,'资产处置'))
                    if row['data'].get('journal_id'):
                        proceeds=decimal(row['data'].get('proceeds','0'));loss=decimal(row['data'].get('carrying_value','0'))-proceeds;expectations=[('depreciation',decimal(row['data'].get('depreciation','0')),ZERO),('fixed_asset',ZERO,decimal(row['data'].get('cost','0'))),('asset_disposal',abs(loss) if loss>=ZERO else ZERO,ZERO if loss>=ZERO else abs(loss))]
                        if proceeds:expectations.append(('bank',proceeds,ZERO))
                        issues.extend(journal_account_problems(row,expectations,'资产处置'))
                if decimal(row['data'].get('proceeds','0')) and not row['data'].get('bank_reference'):issues.append(row['data'].get('code','处置单')+'缺少处置收款凭据')
            for row in repair_accruals:
                rd=row['data'];source_ids.extend([row['id'],rd.get('native_repair_id')])
                if type(rd.get('asset_card_version')) is not int or rd.get('asset_card_version')>card['version']:issues.append(rd.get('code','维修应付')+'保存的资产卡片版本无效')
                if rd.get('native_asset_id')!=d.get('native_asset_id'):
                    issues.append(rd.get('code','维修应付')+'原生资产来源ID与资产卡片不一致')
                if type(rd.get('native_asset_version')) is not int or rd.get('native_asset_version')<1:
                    issues.append(rd.get('code','维修应付')+'保存的原生资产版本无效')
                if rd.get('native_repair_id')!=rd.get('repair_id') or not rd.get('repair_id'):
                    issues.append(rd.get('code','维修应付')+'缺少原生维修来源ID')
                if not rd.get('native_basis') or not isinstance(rd.get('native_originals'),list) or not rd.get('native_originals'):
                    issues.append(rd.get('code','维修应付')+'缺少原生维修来源指纹或原件依据')
                if rd.get('status')=='posted':
                    issues.extend(journal_issues(row,'资产维修应付'))
                    if rd.get('journal_id'):
                        issues.extend(journal_account_problems(row,[('expense',decimal(rd.get('net','0')),ZERO),
                                                                    ('payable',ZERO,decimal(rd.get('total','0')))],'资产维修应付'))
            paid=refund=ZERO
            for row in repair_payments:
                pd=row['data'];source_ids.extend([row['id'],pd.get('journal_id'),pd.get('original_payment_id')]);amount=decimal(pd.get('amount','0'))
                if pd.get('direction') not in {'payment','refund'}:issues.append(pd.get('code','维修资金')+'资金方向不正确')
                if pd.get('asset_repair_accrual_id') not in repair_ids:issues.append(pd.get('code','维修资金')+'未绑定资产维修应付来源')
                accrual=next((x for x in repair_accruals if x['id']==pd.get('asset_repair_accrual_id')),None)
                if accrual and pd.get('asset_repair_accrual_version')!=accrual['version']:
                    issues.append(pd.get('code','维修资金')+'保存的维修应付版本与当前不一致')
                if amount<=ZERO:issues.append(pd.get('code','维修资金')+'资金金额必须为正数')
                if accounts.get(pd.get('bank_account'))!='bank':issues.append(pd.get('code','维修资金')+'银行科目不可读或用途不是银行')
                if pd.get('status')=='posted':
                    issues.extend(journal_issues(row,'资产维修资金'))
                    if pd.get('journal_id'):
                        payment_direction=pd.get('direction')=='payment'
                        issues.extend(journal_account_problems(row,[('payable',amount if payment_direction else ZERO,
                                                                     amount if not payment_direction else ZERO),
                                                                    ('bank',ZERO,amount) if payment_direction else ('bank',amount,ZERO)],'资产维修资金'))
                if not pd.get('bank_reference'):issues.append(pd.get('code','维修资金')+'缺少银行资金凭据')
                if pd.get('direction')=='payment':paid+=amount
                elif pd.get('direction')=='refund':refund+=amount
                if pd.get('direction')=='refund':
                    if not pd.get('original_payment_id'):issues.append(pd.get('code','维修退款')+'缺少原付款关联')
                    else:
                        try:
                            original=self.get(pd.get('original_payment_id'),'asset_repair_payment');od=original['data']
                            if od.get('direction')!='payment' or od.get('status') not in {'posted','cancelled'}:issues.append(pd.get('code','维修退款')+'原付款状态或方向不正确')
                            if od.get('asset_repair_accrual_id')!=pd.get('asset_repair_accrual_id'):issues.append(pd.get('code','维修退款')+'原付款与维修应付来源不一致')
                            if od.get('posting_date','')>pd.get('posting_date',''):issues.append(pd.get('code','维修退款')+'退款日期早于原付款日期')
                        except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append(pd.get('code','维修退款')+'原付款记录不存在或不可读')
            if refund>paid:issues.append('资产维修退款超过已付款金额')
            if issues:problem_count+=1
            result.append({'id':card['id'],'kind':'fixed_asset','code':d.get('code',d.get('asset_code','')),'status':d.get('status',''),
                'posting_date':acquisition_date,'asset_version':card['version'],'acquisition_code':acq['data'].get('code',''),
                'depreciation_codes':[r['data'].get('code','') for r in depreciation],'disposal_codes':[r['data'].get('code','') for r in disposal],
                'repair_codes':[r['data'].get('code','') for r in repair_accruals],'repair_payment_codes':[r['data'].get('code','') for r in repair_payments],
                'journal_source_version':journal_source_version(acq),
                'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),
                'basis':'按资产入账来源、资产卡片版本、库存资本化流水、折旧/处置、维修应付与付款和总账凭证重建；资产原件、审批、修改和历史报告继续保留。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读审计固定资产来源版本、库存资本化、折旧、处置、维修费用应付/付款和总账关系；不自动补凭证、不修复资产或历史。'}

    def payroll_chain_at(self,date_from,date_to,filters=None):
        """Audit released payroll accruals, liability settlements and journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        from .payables import invoice_key
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def in_scope(data):
            if not filters:return True
            refs=data.get('references',{})
            return all((refs.get(k) or {}).get('id')==v for k,v in filters.items() if v)
        accruals=[r for r in self.rows('payroll_accrual') if r['data'].get('status')=='posted'
                  and r['data'].get('posting_date','')<=date_to and in_scope(r['data'])]
        settlements=[r for r in self.rows('payroll_settlement') if r['data'].get('status')=='posted'
                     and r['data'].get('posting_date','')<=date_to]
        # Registration blocks duplicate bank references for new data, but retained
        # or imported history can still contain them. Build a read-only as-of
        # duplicate index so payroll reports and the Agent show cross-batch reuse
        # instead of silently treating both payments as settled.
        reference_groups=defaultdict(list)
        for settlement in settlements:
            sd=settlement['data'];reference=sd.get('bank_reference');bank_account=sd.get('bank_account')
            if not reference or not bank_account:continue
            reference_key=invoice_key(reference)
            if reference_key:reference_groups[(bank_account,reference_key)].append(settlement)
        duplicate_groups={key:rows for key,rows in reference_groups.items() if len(rows)>1}
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        liability_accounts={'salary':'payroll_payable','withheld':'payroll_deductions','other_deductions':'payroll_other_deductions'}
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:
                journal=self.get(journal_id,'journal');jd=journal['data'];entries=jd.get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[];data=row['data']
            if jd.get('status')!='posted':problems.append(label+'总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):problems.append(label+'总账凭证来源不一致')
            if jd.get('posting_date')!=data.get('posting_date'):problems.append(label+'总账凭证日期与业务日期不一致')
            if not source_version_valid(jd.get('source_version'),row['version']):problems.append(label+'总账凭证来源版本缺失或高于当前工资单据')
            if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                problems.append(label+'工资总账凭证借贷合计不平')
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems
        def payroll_bank_account_problems(row,amount,pay_direction,label):
            """Use the settlement's saved bank account, not any bank line."""
            data=row['data'];journal_id=data.get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            bank_code=data.get('bank_account')
            debit=sum((decimal(entry.get('debit','0')) for entry in entries
                       if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries
                        if entry.get('account')==bank_code and accounts.get(entry.get('account'))=='bank'),ZERO)
            expected_debit=ZERO if pay_direction else decimal(amount)
            expected_credit=decimal(amount) if pay_direction else ZERO
            bank_accounts={entry.get('account') for entry in entries
                           if accounts.get(entry.get('account'))=='bank'
                           and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
            if accounts.get(bank_code)!='bank' or bank_accounts!={bank_code}:
                return [label+'实际银行科目与工资资金登记不一致']
            return [] if debit==expected_debit and credit==expected_credit else [label+'指定银行科目借贷方向或金额与工资资金登记不一致']
        def payroll_journal_shape_problems(row,actual,label):
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_payroll_journal_shape(row,actual,row['data'])
            except Conflict as exc:return [label+str(exc)]
            return []
        result=[];problem_ids=[]
        for accrual in accruals:
            d=accrual['data'];related=[r for r in settlements if r['data'].get('accrual_id')==accrual['id']]
            activity=[d.get('posting_date','')]+[r['data'].get('posting_date','') for r in related]
            if not any(date_from<=when<=date_to for when in activity if when):continue
            problems=[]
            if not d.get('journal_id'):problems.append(d['code']+' 缺少工资费用凭证')
            if not d.get('release_id') or type(d.get('release_version')) is not int:problems.append(d['code']+' 缺少核准工资汇总版本关联')
            if not d.get('release_summary_sha256'):problems.append(d['code']+' 缺少核准汇总校验依据')
            try:
                binding=self.payroll_binding(d['release_id'])
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                binding=None
            if not binding or not binding['data'].get('active'):
                problems.append(d['code']+' 缺少有效原生工资入账绑定')
            else:
                bd=binding['data']
                if bd.get('document_id')!=accrual['id'] or bd.get('document_code')!=d.get('code'):
                    problems.append(d['code']+' 原生工资绑定来源原单不一致')
                if bd.get('release_version')!=d.get('release_version') or bd.get('summary_sha256')!=d.get('release_summary_sha256'):
                    problems.append(d['code']+' 原生工资绑定汇总版本或摘要不一致')
                if bd.get('source_kind')!=accrual['kind'] or bd.get('source_code')!=d.get('code') or bd.get('posting_date')!=d.get('posting_date'):
                    problems.append(d['code']+' 原生工资绑定来源类型、编号或日期不一致')
                if bd.get('journal_id')!=d.get('journal_id'):
                    problems.append(d['code']+' 原生工资绑定凭证与工资入账凭证不一致')
            totals={liability:decimal(d.get(key,'0')) for liability,key in {'salary':'net','withheld':'withheld_due','other_deductions':'other_deductions'}.items()}
            if d.get('journal_id'):
                expense_net=decimal(d.get('gross','0'))-decimal(d.get('expense_reduction','0'));employer=decimal(d.get('employer_contribution','0'))
                problems.extend(payroll_journal_shape_problems(accrual,'payroll_accrual',d['code']+' '))
                problems.extend(journal_account_problems(accrual,[('payroll_expense',expense_net,ZERO),('payroll_social_expense',employer,ZERO),('payroll_payable',ZERO,totals['salary']),('payroll_deductions',ZERO,totals['withheld']+employer),('payroll_other_deductions',ZERO,totals['other_deductions'])],'工资费用'))
            paid={liability:ZERO for liability in totals};refund={liability:ZERO for liability in totals}
            settlement_codes={liability:[] for liability in totals};references={liability:[] for liability in totals};journals=[]
            for settlement in related:
                sd=settlement['data'];liability=sd.get('liability');direction=sd.get('direction')
                duplicate_group=[]
                if sd.get('bank_reference') and sd.get('bank_account'):
                    duplicate_group=duplicate_groups.get((sd.get('bank_account'),invoice_key(sd.get('bank_reference'))),[])
                duplicate_codes=sorted({item['data'].get('code','') for item in duplicate_group})
                if len(duplicate_codes)>1:
                    problems.append(sd['code']+' 工资资金凭据在多条工资资金登记中重复出现：'+'、'.join(duplicate_codes))
                if not sd.get('journal_id'):problems.append(sd['code']+' 缺少工资资金凭证')
                if sd.get('accrual_version')!=accrual['version']:problems.append(sd['code']+' 保存的工资入账版本与当前不一致')
                if liability not in totals or direction not in {'pay','refund'}:problems.append(sd['code']+' 工资资金类别或方向不正确')
                else:
                    amount=decimal(sd.get('total','0'));target=paid if direction=='pay' else refund;target[liability]+=amount
                    settlement_codes[liability].append(sd['code']);references[liability].append(sd.get('bank_reference','未登记'))
                if sd.get('journal_id'):journals.append(sd['journal_id'])
                if sd.get('journal_id') and liability in liability_accounts:
                    amount=decimal(sd.get('total','0'));pay_direction=direction=='pay'
                    problems.extend(payroll_journal_shape_problems(settlement,'payroll_settlement',sd['code']+' '))
                    problems.extend(journal_account_problems(settlement,[(liability_accounts[liability],amount if pay_direction else ZERO,amount if not pay_direction else ZERO),('bank',ZERO,amount) if pay_direction else ('bank',amount,ZERO)],'工资资金'))
                    problems.extend(payroll_bank_account_problems(settlement,amount,pay_direction,'工资资金'))
                if not sd.get('bank_reference'):problems.append(sd['code']+' 缺少工资实际资金凭据')
                if direction=='refund':
                    original=next((x for x in related if x['id']==sd.get('refund_of')),None)
                    if original is None:
                        problems.append(sd['code']+' 收回缺少原工资付款关联')
                    else:
                        od=original['data']
                        if od.get('direction')!='pay' or od.get('status')!='posted' or od.get('liability')!=liability:
                            problems.append(sd['code']+' 收回原工资付款状态、方向或类别不一致')
                        if od.get('posting_date','')>sd.get('posting_date',''):
                            problems.append(sd['code']+' 收回日期早于原工资付款日期')
            net={liability:paid[liability]-refund[liability] for liability in totals}
            for liability in totals:
                if refund[liability]>paid[liability]:problems.append(d['code']+' '+liability+'收回超过已付款金额')
                if net[liability]>totals[liability]:problems.append(d['code']+' '+liability+'付款超过核准金额')
            total_due=sum(totals.values(),ZERO);total_paid=sum(net.values(),ZERO)
            stage='工资入账待付款' if total_paid==ZERO else '部分付款' if total_paid<total_due else '已结清'
            if problems:problem_ids.append(accrual['id'])
            duplicate_payment_references=sorted({
                item['data'].get('code','') for settlement in related
                for item in duplicate_groups.get((settlement['data'].get('bank_account'),invoice_key(settlement['data'].get('bank_reference',''))),[])
                if settlement['data'].get('bank_reference') and settlement['data'].get('bank_account')
            })
            result.append({'id':accrual['id'],'code':d['code'],'release_code':d.get('release_code',''),'release_version':d.get('release_version'),
                'payroll_period':d.get('payroll_period',''),'gross':d.get('gross','0.00'),'net_due':money(totals['salary']),
                'withheld_due':money(totals['withheld']),'other_due':money(totals['other_deductions']),
                'salary_paid':money(net['salary']),'withheld_paid':money(net['withheld']),'other_paid':money(net['other_deductions']),
                'salary_outstanding':money(max(totals['salary']-net['salary'],ZERO)),'withheld_outstanding':money(max(totals['withheld']-net['withheld'],ZERO)),
                'other_outstanding':money(max(totals['other_deductions']-net['other_deductions'],ZERO)),'stage':stage,
                'settlement_codes':sorted({code for values in settlement_codes.values() for code in values}),
                'payment_references':sorted({reference for values in references.values() for reference in values}),
                'duplicate_payment_references':duplicate_payment_references,
                'journal_ids':{'accrual':d.get('journal_id'),'settlements':journals},
                'journal_source_versions':{'accrual':{'journal_id':d.get('journal_id'),'version':journal_source_version(d.get('journal_id'))} if d.get('journal_id') else None,
                                           'settlements':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related if r['data'].get('journal_id')]},
                'references':deepcopy(d.get('references',{})),
                'problems':problems,'basis':'按核准工资汇总版本、工资费用入账、工资净额/待缴款/其他扣款资金登记和总账凭证重建；人事原批次、员工明细、原件与审批历史继续保留。'})
        duplicate_reference_groups=[{'bank_account':bank_account,'bank_reference':rows[0]['data'].get('bank_reference',''),
            'settlement_codes':sorted({row['data'].get('code','') for row in rows}),
            'accrual_ids':sorted({row['data'].get('accrual_id') for row in rows if row['data'].get('accrual_id')}),
            'directions':sorted({row['data'].get('direction','') for row in rows}),
            'liabilities':sorted({row['data'].get('liability','') for row in rows})}
            for (bank_account,_reference_key),rows in sorted(duplicate_groups.items(),key=lambda item:(item[0][0],item[0][1]))]
        return {'items':result,'problem_count':len(problem_ids),'duplicate_reference_count':len(duplicate_reference_groups),
            'duplicate_reference_groups':duplicate_reference_groups,
            'basis':'工资连续链路审计只读核准汇总、费用入账、实际付款/收回和总账凭证关系，不复制员工明细或修改原工资资料。'}

    def service_chain_at(self,date_from,date_to,filters=None):
        """Audit actual service performance, credits, cash and non-cash settlement."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def in_scope(data):
            if not filters:return True
            refs=data.get('references',{})
            return all((refs.get(k) or {}).get('id')==v for k,v in filters.items() if v)
        accruals=[r for r in self.rows('service_accrual',status='posted') if r['data'].get('posting_date','')<=date_to and in_scope(r['data'])]
        credits=[r for r in self.rows('service_credit',status='posted') if r['data'].get('posting_date','')<=date_to]
        cash=[r for r in self.rows('obligation_cash',status='posted') if r['data'].get('posting_date','')<=date_to]
        advances=[r for r in self.rows('service_advance_apply',status='posted') if r['data'].get('posting_date','')<=date_to]
        adjustments=[r for r in self.rows('settlement_adjustment',status='posted') if r['data'].get('posting_date','')<=date_to and r['data'].get('target_kind')=='service_accrual']
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def source_version_valid(value,source_version):
            return value is None or (type(value) is int and value>=1 and value<=source_version)
        def journal_account_problems(row,expectations,label):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:
                journal=self.get(journal_id,'journal');jd=journal['data'];entries=jd.get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            problems=[];data=row['data']
            if jd.get('status')!='posted':problems.append(label+'总账凭证不是已记账状态')
            if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):problems.append(label+'总账凭证来源不一致')
            if jd.get('posting_date')!=data.get('posting_date'):problems.append(label+'总账凭证日期与业务日期不一致')
            if not source_version_valid(jd.get('source_version'),row['version']):problems.append(label+'总账凭证来源版本缺失或高于当前服务单据')
            if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                problems.append(label+'服务总账凭证借贷合计不平')
            for purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):problems.append(label+purpose+'科目借贷方向或金额与业务登记不一致')
            return problems
        def obligation_cash_journal_problems(row,label):
            """Report the exact posted service-cash voucher shape."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_obligation_cash_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        def service_advance_apply_journal_problems(row,label):
            """Report the exact posted advance-application voucher shape."""
            if row.get('data',{}).get('status')!='posted':return []
            try:self._require_service_advance_apply_journal_shape(row)
            except Conflict as exc:return [label+str(exc)]
            return []
        result=[];problem_ids=[]
        for accrual in accruals:
            d=accrual['data'];related_credits=[r for r in credits if r['data'].get('accrual_id')==accrual['id']]
            related_cash=[r for r in cash if any(x.get('accrual_id')==accrual['id'] for x in r['data'].get('applications',[]))]
            related_advances=[r for r in advances if r['data'].get('accrual_id')==accrual['id']]
            related_adjustments=[r for r in adjustments if r['data'].get('target_id')==accrual['id']]
            activity=[d.get('posting_date','')]+[r['data'].get('posting_date','') for r in related_credits+related_cash+related_advances+related_adjustments]
            if not any(date_from<=when<=date_to for when in activity if when):continue
            problems=[]
            if not d.get('journal_id'):problems.append(d['code']+' 缺少履约凭证')
            accrual_journal_source_version=journal_source_version(d.get('journal_id'))
            if d.get('journal_id') and not source_version_valid(accrual_journal_source_version,accrual['version']):problems.append(d['code']+' 履约凭证来源版本缺失或高于当前履约单据')
            if type(d.get('native_obligation_version')) is not int:problems.append(d['code']+' 缺少原往来版本关联')
            if d.get('journal_id'):
                payable=d.get('direction')=='payable';net=sum((decimal(line.get('net','0')) for line in d.get('lines',[])),ZERO);tax=sum((decimal(line.get('tax','0')) for line in d.get('lines',[])),ZERO);gross=net+tax
                problems.extend(journal_account_problems(accrual,[('expense',net,ZERO),('input_tax',tax,ZERO),('payable',ZERO,gross)] if payable else [('revenue',ZERO,net),('output_tax',ZERO,tax),('receivable',gross,ZERO)],'服务履约'))
            credit_total=sum((decimal(x.get('gross','0')) for r in related_credits for x in r['data'].get('lines',[])),ZERO)
            paid_total=ZERO
            for row in related_credits:
                credit_journal_source_version=journal_source_version(row['data'].get('journal_id'))
                if row['data'].get('journal_id') and not source_version_valid(credit_journal_source_version,row['version']):problems.append(row['data']['code']+' 抵减凭证来源版本缺失或高于当前抵减单据')
                if row['data'].get('journal_id'):
                    credit=row['data'];payable=credit.get('direction')=='payable';net=sum((decimal(line.get('net','0')) for line in credit.get('lines',[])),ZERO);tax=sum((decimal(line.get('tax','0')) for line in credit.get('lines',[])),ZERO);gross=net+tax
                    problems.extend(journal_account_problems(row,[('payable',gross,ZERO),('expense',ZERO,net),('input_tax',ZERO,tax)] if payable else [('receivable',ZERO,gross),('revenue',net,ZERO),('output_tax',tax,ZERO)],'服务履约抵减'))
            for row in related_cash:
                if not row['data'].get('journal_id'):problems.append(row['data']['code']+' 缺少实际资金凭证')
                cash_journal_source_version=journal_source_version(row['data'].get('journal_id'))
                if row['data'].get('journal_id') and not source_version_valid(cash_journal_source_version,row['version']):problems.append(row['data']['code']+' 实际资金凭证来源版本缺失或高于当前资金单据')
                sign=-1 if row['data'].get('direction') in {'refund_in','refund_out'} else 1
                paid_total+=sign*sum((decimal(x.get('amount','0')) for x in row['data'].get('applications',[]) if x.get('accrual_id')==accrual['id']),ZERO)
                if row['data'].get('journal_id'):
                    cash=row['data'];applied=sum((decimal(x.get('amount','0')) for x in cash.get('applications',[]) if x.get('accrual_id')==accrual['id']),ZERO);advance=decimal(cash.get('advance','0'));refund=cash.get('direction') in {'refund_in','refund_out'};payable=cash.get('obligation_direction')=='payable';control_debit=payable!=refund
                    problems.extend(journal_account_problems(row,[('payable' if payable else 'receivable',applied if control_debit else ZERO,ZERO if control_debit else applied),('advance' if payable else 'customer_advance',advance if control_debit else ZERO,ZERO if control_debit else advance),('bank',ZERO,decimal(cash.get('total','0'))) if control_debit else ('bank',decimal(cash.get('total','0')),ZERO)],'服务资金'))
                    problems.extend(obligation_cash_journal_problems(row,'服务资金'))
            for row in related_advances:
                if not row['data'].get('journal_id'):problems.append(row['data']['code']+' 缺少预付款核销凭证')
                advance_journal_source_version=journal_source_version(row['data'].get('journal_id'))
                if row['data'].get('journal_id') and not source_version_valid(advance_journal_source_version,row['version']):problems.append(row['data']['code']+' 预付款核销凭证来源版本缺失或高于当前核销单据')
                paid_total+=decimal(row['data'].get('total','0'))
                if row['data'].get('journal_id'):
                    amount=decimal(row['data'].get('total','0'));payable=row['data'].get('direction')=='payable';problems.extend(journal_account_problems(row,[('payable' if payable else 'receivable',amount if payable else ZERO,ZERO if payable else amount),('advance' if payable else 'customer_advance',ZERO if payable else amount,amount if payable else ZERO)],'服务预付核销'))
                    problems.extend(service_advance_apply_journal_problems(row,'服务预付核销'))
            adjustment_total=ZERO
            for row in related_adjustments:
                if not row['data'].get('journal_id'):problems.append(row['data']['code']+' 缺少结算差额凭证')
                settlement_journal_source_version=journal_source_version(row['data'].get('journal_id'))
                if row['data'].get('journal_id') and not source_version_valid(settlement_journal_source_version,row['version']):problems.append(row['data']['code']+' 结算差额凭证来源版本缺失或高于当前结算单据')
                sign=1 if row['data'].get('direction')=='reduce_due' else -1
                adjustment_total+=sign*decimal(row['data'].get('total','0'))
                if row['data'].get('journal_id'):
                    adjustment=row['data'];amount=decimal(adjustment.get('total','0'));control_debit=(adjustment.get('domain')=='payable')==(adjustment.get('direction')=='reduce_due');control='payable' if adjustment.get('domain')=='payable' else 'receivable';purpose=accounts.get(adjustment.get('difference_account'));problems.extend(journal_account_problems(row,[(control,amount if control_debit else ZERO,ZERO if control_debit else amount),(purpose,ZERO,amount) if control_debit else (purpose,amount,ZERO)],'服务非现金结算'))
            total=decimal(d.get('total','0'));balance=total-credit_total-paid_total-adjustment_total
            if credit_total>total:problems.append(d['code']+' 履约抵减超过履约金额')
            if balance<ZERO and d.get('direction')=='payable':problems.append(d['code']+' 应付履约付款或抵减超过可结算金额')
            stage='待收付款' if paid_total==ZERO else '部分结算' if balance>ZERO else '已结清'
            if problems:problem_ids.append(accrual['id'])
            result.append({'id':accrual['id'],'code':d['code'],'native_obligation_code':d.get('native_obligation_code',''),
                'direction':d.get('direction'),'party':d.get('party_name',''),'title':d.get('title',''),'total':money(total),
                'credit':money(credit_total),'paid':money(paid_total),'settlement':money(adjustment_total),'balance':money(balance),
                'outstanding':money(max(balance,ZERO)),'refund_due':money(max(-balance,ZERO)),'stage':stage,
                'credit_codes':[r['data']['code'] for r in related_credits],'cash_codes':[r['data']['code'] for r in related_cash],
                'advance_codes':[r['data']['code'] for r in related_advances],'settlement_codes':[r['data']['code'] for r in related_adjustments],
                'journal_ids':{'accrual':d.get('journal_id'),'credits':[r['data'].get('journal_id') for r in related_credits if r['data'].get('journal_id')],
                    'cash':[r['data'].get('journal_id') for r in related_cash if r['data'].get('journal_id')],'advances':[r['data'].get('journal_id') for r in related_advances if r['data'].get('journal_id')],
                    'settlements':[r['data'].get('journal_id') for r in related_adjustments if r['data'].get('journal_id')]},
                'journal_source_versions':{'accrual':{'journal_id':d.get('journal_id'),'version':accrual_journal_source_version} if d.get('journal_id') else None,
                                           'credits':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related_credits if r['data'].get('journal_id')],
                                           'cash':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related_cash if r['data'].get('journal_id')],
                                           'advances':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related_advances if r['data'].get('journal_id')],
                                           'settlements':[{'journal_id':r['data'].get('journal_id'),'version':journal_source_version(r['data'].get('journal_id'))} for r in related_adjustments if r['data'].get('journal_id')]},
                'references':deepcopy(d.get('references',{})),'problems':problems,
                'basis':'按实际履约、红字/抵减、实际资金、预付款核销、非现金结算差额和冲销凭证重建；原往来、合同依据、原件、审批和历史报告继续保留。'})
        return {'items':result,'problem_count':len(problem_ids),
            'basis':'服务履约连续链路审计只读实际履约、抵减、应收/应付资金、预付款核销和结算差额凭证，不把合同约定直接当作收入或费用。'}

    def service_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit service source versions, native cash bindings and journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def scoped(data):
            if not filters:return True
            refs=data.get('references') or {}
            return all((refs.get(key) or {}).get('id')==value for key,value in filters.items() if value)
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def journal_issues(row,role):
            data=row['data'];issues=[];jid=data.get('journal_id')
            if not jid:return [role+'缺少总账凭证']
            try:
                journal=self.get(jid,'journal');jd=journal['data']
                if jd.get('status') not in {'posted','reversed'}:issues.append(role+'关联总账凭证状态不正确')
                if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                    issues.append(role+'与总账凭证来源不一致')
                if jd.get('posting_date')!=data.get('posting_date'):
                    issues.append(role+'服务来源总账凭证日期与业务日期不一致')
                source_version=jd.get('source_version')
                if (type(source_version) is not int or source_version<1
                        or source_version>row['version']):
                    # A legacy voucher without a pinned business version stays
                    # readable, but cannot be treated as a trustworthy current
                    # service fact for source-integrity or close reporting.
                    issues.append(role+'总账凭证来源版本缺失或高于当前服务单据')
                entries=jd.get('entries',[])
                if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                    issues.append(role+'服务来源总账凭证借贷合计不平')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append(role+'关联总账凭证不存在或不可读')
            return issues
        def exact_journal_issues(row,role):
            """Add exact control-account checks for newly posted service facts."""
            if row.get('data',{}).get('status')!='posted':return []
            try:
                if row.get('kind')==PREFIX+'obligation_cash':self._require_obligation_cash_journal_shape(row)
                elif row.get('kind')==PREFIX+'service_advance_apply':self._require_service_advance_apply_journal_shape(row)
                else:return []
            except Conflict as exc:return [role+str(exc)]
            return []
        accruals={r['id']:r for r in self.rows('service_accrual') if r['data'].get('status') in {'posted','cancelled'}}
        credits=[r for r in self.rows('service_credit') if r['data'].get('status') in {'posted','cancelled'}]
        cash=[r for r in self.rows('obligation_cash') if r['data'].get('status') in {'posted','cancelled'}]
        advances=[r for r in self.rows('service_advance_apply') if r['data'].get('status') in {'posted','cancelled'}]
        adjustments=[r for r in self.rows('settlement_adjustment') if r['data'].get('target_kind')=='service_accrual' and r['data'].get('status') in {'posted','cancelled'}]
        result=[];problem_count=0
        for row in accruals.values():
            d=row['data'];related_credits=[r for r in credits if r['data'].get('accrual_id')==row['id']]
            related_cash=[r for r in cash if any(x.get('accrual_id')==row['id'] for x in r['data'].get('applications',[]))]
            related_advances=[r for r in advances if r['data'].get('accrual_id')==row['id']]
            related_adjustments=[r for r in adjustments if r['data'].get('target_id')==row['id']]
            activity=[d.get('posting_date','')]+[r['data'].get('posting_date','') for r in related_credits+related_cash+related_advances+related_adjustments]
            if not any(date_from<=x<=date_to for x in activity if x) or not scoped(d):continue
            issues=[];source_ids=[row['id'],d.get('native_obligation_id'),d.get('journal_id')]
            if not d.get('native_obligation_id') or type(d.get('native_obligation_version')) is not int:issues.append('履约入账缺少原往来版本关联')
            if not d.get('native_basis'):issues.append('履约入账缺少原往来来源指纹')
            if d.get('status')=='posted':issues.extend(journal_issues(row,'履约入账'))
            line_total=sum((decimal(x.get('gross','0')) for x in d.get('lines',[])),ZERO)
            if line_total!=decimal(d.get('total','0')):issues.append('履约明细合计与履约入账总额不一致')
            for related,role in ((related_credits,'履约抵减'),(related_advances,'预付款核销'),(related_adjustments,'非现金结算')):
                for child in related:
                    cd=child['data'];source_ids.extend([child['id'],cd.get('journal_id')])
                    if cd.get('status')=='posted':issues.extend(journal_issues(child,role));issues.extend(exact_journal_issues(child,role))
                    if cd.get('accrual_id') and cd.get('accrual_id')!=row['id']:issues.append(cd.get('code',role)+'原履约关联不一致')
                    if cd.get('native_basis') and cd.get('native_basis')!=d.get('native_basis'):issues.append(cd.get('code',role)+'原往来来源指纹不一致')
            for child in related_cash:
                cd=child['data'];source_ids.extend([child['id'],cd.get('native_allocation_id'),cd.get('native_cash_id'),cd.get('journal_id')])
                if cd.get('status')=='posted':issues.extend(journal_issues(child,'履约资金'));issues.extend(exact_journal_issues(child,'履约资金'))
                if not cd.get('native_allocation_id') or not cd.get('native_cash_id'):issues.append(cd.get('code','履约资金')+'缺少原生资金归属')
                if not cd.get('native_basis') or cd.get('native_basis')!=d.get('native_basis'):issues.append(cd.get('code','履约资金')+'原往来来源指纹不一致')
                if cd.get('direction') not in {'payment','receipt','refund_in','refund_out'}:issues.append(cd.get('code','履约资金')+'资金方向不正确')
            if issues:problem_count+=1
            result.append({'id':row['id'],'kind':'service_accrual','code':d.get('code',''),'status':d.get('status',''),'posting_date':d.get('posting_date',''),
                'native_obligation_code':d.get('native_obligation_code',''),'native_obligation_version':d.get('native_obligation_version'),
                'credit_codes':[r['data'].get('code','') for r in related_credits],'cash_codes':[r['data'].get('code','') for r in related_cash],
                'advance_codes':[r['data'].get('code','') for r in related_advances],'settlement_codes':[r['data'].get('code','') for r in related_adjustments],
                'journal_source_version':(journal_source_version(d.get('journal_id')) if d.get('journal_id') else None),
                'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),
                'basis':'按原往来版本与来源指纹、实际履约、抵减、实际资金、预付款核销、非现金结算和总账凭证重建；原合同依据、原件、审批和历史报告继续保留。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读审计服务履约入账与后续抵减、资金、预付款核销、非现金结算的原往来版本、来源指纹和总账关系；不把合同约定直接转成收入或费用，不修复历史。'}

    def budget_control_at(self,date_from,date_to,filters=None):
        """Expose monthly budget occupancy and violations as a bounded read audit."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        plans=self.budget_overview(day(date_from),day(date_to),filters)
        items=[];problem_count=0
        for plan in plans:
            violations=list(plan.get('violations',[]));problem_count+=len(violations)
            items.append({'id':plan['id'],'version':plan['version'],'code':plan['code'],'title':plan['title'],
                'month':plan['month'],'purpose':plan['purpose'],'purpose_label':plan['purpose_label'],
                'status':plan['status'],'limit':plan['limit'],'reserved':plan['reserved'],'recognized':plan['recognized'],
                'used':plan['used'],'remaining':plan['remaining'],'selected_used':plan['selected_used'],
                'violations':violations,'source_count':len(plan.get('sources',[])),'basis':plan['basis'],
                'control_scope':plan['control_scope'],'references':[deepcopy(x.get('references') or {}) for x in plan.get('lines',[])],
                'lines':deepcopy(plan.get('lines',[]))})
        return {'items':items,'problem_count':problem_count,'date_from':day(date_from),'date_to':day(date_to),
            'basis':'按批准预算的整月采购承诺、费用入账和预留释放重建当前占用；归属筛选只影响来源明细，预算总额和历史占用继续保留。'}

    def voucher_gl_integrity_at(self,date_from,date_to,filters=None):
        """Audit posted vouchers against their source records and GL detail without repairing history."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        journals=[row for row in self.rows('journal') if row['data'].get('posting_date','')<=date_to
                  and row['data'].get('status') in {'posted','reversed'}]
        gl_entries=self.rows('gl_entry')
        accounts={row['data'].get('code') for row in self.rows('account')}
        result=[];problem_count=0
        def signature(line):
            return encoded({'account':line.get('account'),'debit':money(decimal(line.get('debit','0'))),
                'credit':money(decimal(line.get('credit','0'))),'summary':line.get('summary',''),
                'dimensions':line.get('dimensions',{})})
        for journal in journals:
            d=journal['data'];problems=[]
            journal_details=[x['data'] for x in gl_entries if x['data'].get('journal_id')==journal['id']]
            if filters:
                detail_match=any(all(((line.get('dimensions') or {}).get(k) or {}).get('id')==v
                                     for k,v in filters.items() if v) for line in journal_details)
                source_match=False
                try:
                    source_for_filter=self.get(d.get('source_id'));groups=[source_for_filter['data'].get('references') or {}]
                    groups.extend(line.get('references') or {} for line in source_for_filter['data'].get('lines',[]))
                    source_match=any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    pass
                if not detail_match and not source_match:continue
            if d.get('posting_date','')<date_from and filters is None:
                continue
            entries=d.get('entries') or []
            debit=sum((decimal(x.get('debit','0')) for x in entries),ZERO)
            credit=sum((decimal(x.get('credit','0')) for x in entries),ZERO)
            if debit!=credit or money(debit)!=d.get('total','0.00'):
                problems.append('凭证借贷不平或合计金额不一致')
            if any(x.get('account') not in accounts for x in entries):
                problems.append('凭证引用的会计科目不存在')
            detail=journal_details
            if len(detail)!=len(entries) or sorted(signature(x) for x in detail)!=sorted(signature(x) for x in entries):
                problems.append('总账明细与凭证分录未完整对应')
            if any(detail_line.get(key)!=d.get(key) for detail_line in detail for key in ('posting_date','source_id','source_kind','source_code','source_version')):
                problems.append('总账明细来源日期或来源元数据与凭证不一致')
            source=None
            source_id=d.get('source_id')
            if not source_id:
                problems.append('凭证缺少来源原单编号')
            else:
                try:
                    source=self.get(source_id)
                except (Missing,TypeError,KeyError,ValueError):
                    problems.append('凭证来源原单不存在或不可读')
            if source is not None:
                if source['kind']!=d.get('source_kind') or source['data'].get('code')!=d.get('source_code'):
                    problems.append('凭证来源类型或编号与原单不一致')
                if d.get('source_version') is not None and (
                        type(d['source_version']) is not int or d['source_version']<1
                        or d['source_version']>source['version']):
                    problems.append('凭证保存的业务来源版本缺失或高于当前原单')
                if source['data'].get('posting_date') and source['data'].get('posting_date')!=d.get('posting_date'):
                    problems.append('凭证日期与来源原单记账日期不一致')
                if source['data'].get('journal_id') and source['data'].get('journal_id')!=journal['id']:
                    problems.append('原单保存的凭证编号与当前凭证不一致')
            if problems:problem_count+=1
            result.append({'journal_id':journal['id'],'journal_code':journal['data'].get('code',''),
                'posting_date':d.get('posting_date',''),'status':d.get('status',''),
                'source_id':d.get('source_id'),'source_kind':d.get('source_kind',''),
                'source_code':d.get('source_code',''),'source_version':d.get('source_version'),
                'debit':money(debit),'credit':money(credit),
                'entry_count':len(entries),'gl_entry_count':len(detail),'problems':problems,
                'basis':'按保留的会计凭证、来源原单和总账明细逐笔核对；异常只进入审计与结账来源，不修改原凭证、原单或历史报告。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读核对截止日内全部有效凭证的借贷平衡、科目存在性、来源原单和总账明细多重对应关系；不自动修复或补记凭证。'}

    def employee_advance_chain_at(self,date_from,date_to,filters=None):
        """Audit employee-advance source, funding, native receivable and follow-up facts read-only."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        if self.finance_service is None:
            return {'available':False,'items':[],'unmapped':[],'problem_count':0,
                'date_from':date_from,'date_to':date_to,
                'basis':'当前账套未连接原生员工资金来源，不推断员工借款、发放或余额。'}
        positions=self.employee_advance_positions(date_to,filters)
        unmapped=self.employee_advance_unmapped(date_to)
        items=[];problem_count=0
        for item in positions:
            activity=[item.get('actual_on',''),item.get('posting_date','')]
            if not any(date_from<=when<=date_to for when in activity if when):
                continue
            problems=list(item.get('source_problems',[]))
            problem_count+=bool(problems)
            items.append({**deepcopy(item),'stage':'待核对' if problems else '已关联实际发放，待核对归还/核销','problems':problems,
                'basis':'按批准申请、已确认原付款、原生员工应收及保留的归还/核销/工资抵扣事实读取；申请批准不提前形成债权，不按姓名或金额猜测历史借款。'})
        scoped_unmapped=[{**deepcopy(item),'stage':'原员工借款待明确采用','problems':[item.get('issue','原员工借款来源待核对')]}
                         for item in unmapped if date_from<=item.get('booked_on','')<=date_to]
        problem_count+=len(scoped_unmapped)
        return {'available':True,'items':items,'unmapped':scoped_unmapped,'problem_count':problem_count,
            'date_from':date_from,'date_to':date_to,
            'basis':'只读串联员工借款申请、实际发放、原生员工应收和后续归还、报销核销、工资抵扣及历史采用状态；原申请、资金、原件、应收和历史报告继续分开保留。'}

    def employee_advance_source_integrity_at(self,date_from,date_to,filters=None):
        """Audit native employee receivable bindings and explicit legacy adoption.

        The audit validates the retained native obligation, exact ERP document
        binding, source version/basis and original evidence.  It never creates
        an employee receivable and never guesses an unmapped old loan.
        """
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        if self.finance_service is None:
            return {'available':False,'items':[],'problem_count':0,'date_from':date_from,'date_to':date_to,
                'basis':'当前账套未连接原生员工资金来源，不推断员工借款、发放或余额。'}
        from core.attached_store import AttachedStore
        from core.employee_advance_funding import BINDING,funding_binding_shape
        from core.employee_advance_legacy_adoption import LEGACY_BINDING,StoreParticipant
        from core.obligation_noncash import KIND as NONCASH_KIND,SCHEMA as NONCASH_SCHEMA
        finance=AttachedStore(self.db,self.finance_service.store)
        rows=[Store.row(x) for x in self.db.execute('SELECT * FROM '+finance.alias+'.records WHERE kind IN (?,?) AND json_extract(data,\'$.tenant_id\')=? ORDER BY rowid',(BINDING,LEGACY_BINDING,self.tenant)).fetchall()]
        noncash_rows=[Store.row(x) for x in self.db.execute('SELECT * FROM '+finance.alias+'.records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? AND json_extract(data,\'$.domain\')=? ORDER BY rowid',(NONCASH_KIND,self.tenant,'employee_advance')).fetchall()]
        active_by_loan=defaultdict(list);active_noncash_by_loan=defaultdict(list);noncash_by_document=defaultdict(list);items=[];problem_count=0

        def in_scope(data):
            if not filters:return True
            refs=data.get('references') or {}
            return all((refs.get(k) or {}).get('id')==v for k,v in filters.items() if v)

        def activity(row):
            d=row['data'];values=[d.get('actual_on',''),d.get('posting_date',''),d.get('reversed_on','')]
            values.extend(x.get('at','')[:10] for x in d.get('history',[]) if isinstance(x,dict))
            return [x for x in values if x]

        # Employee advance applications live in the attached finance store.
        # Keep their retained request facts visible beside funding bindings so
        # a malformed historical request cannot disappear from the audit.
        application_roots=defaultdict(list)
        office=getattr(self.finance_service,'employee_advance_office',None)
        if office is not None:
            from core.record_evidence import unpack_original
            people=AttachedStore(self.db,self.finance_service.people.people)
            application_rows=[Store.row(x) for x in self.db.execute(
                'SELECT * FROM '+finance.alias+'.records WHERE kind=? AND json_extract(data,\'$.tenant_id\')=? ORDER BY rowid',
                ('erp_employee_advance_request',self.tenant)).fetchall()]
            def short(value):return value[:10] if isinstance(value,str) else ''
            def application_row(object_id):
                if not isinstance(object_id,str):return None
                raw=self.db.execute('SELECT * FROM '+finance.alias+'.records WHERE id=?',(object_id,)).fetchone()
                return Store.row(raw) if raw else None
            for application in application_rows:
                data=application['data'] if isinstance(application.get('data'),dict) else {}
                dates=[]
                fields_data=data.get('fields') if isinstance(data.get('fields'),dict) else {}
                dates.extend(x for x in (fields_data.get('requested_on'),short(data.get('created_at'))) if isinstance(x,str) and x)
                dates.extend(short(x.get('at')) for x in data.get('history',[]) if isinstance(x,dict) and short(x.get('at')))
                if isinstance(data.get('approved'),dict) and data['approved'].get('at'):
                    dates.append(short(data['approved']['at']))
                if not any(date_from<=value<=date_to for value in dates):
                    continue
                issues=[]
                try:
                    office._require_application_shape(application,approved=data.get('status')=='approved')
                except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
                    issues.append(str(error))
                required_fields=('code','name','employee_id','category','currency','amount','requested_on','expected_payment_on','return_by','purpose')
                if not all(fields_data.get(key) not in (None,'') for key in required_fields):
                    issues.append('员工借款申请业务字段不完整')
                try:
                    amount=decimal(fields_data.get('amount','0'),positive=True)
                    if amount<=ZERO:issues.append('员工借款申请金额必须为正数')
                except (TypeError,KeyError,ValueError):
                    issues.append('员工借款申请金额不可读')
                employee_id=fields_data.get('employee_id')
                if not isinstance(employee_id,str) or not employee_id:
                    issues.append('员工借款申请缺少员工关联')
                else:
                    raw_employee=self.db.execute('SELECT * FROM '+people.alias+'.records WHERE id=?',(employee_id,)).fetchone()
                    if not raw_employee:
                        issues.append('员工借款申请关联员工不存在或不可读')
                    else:
                        employee=Store.row(raw_employee)
                        if employee['kind']!='employee':issues.append('员工借款申请关联对象不是员工档案')
                        if employee['data'].get('office_tenant_id') not in {None,self.tenant}:
                            issues.append('员工借款申请关联员工不属于当前租户')
                originals=data.get('originals') if isinstance(data.get('originals'),list) else []
                if len(originals)!=len({str(x) for x in originals}):issues.append('员工借款申请原件引用重复')
                for original_id in originals:
                    if not isinstance(original_id,str):
                        issues.append('员工借款申请原件编号不可读');continue
                    raw_original=self.db.execute('SELECT * FROM '+finance.alias+'.records WHERE id=?',(original_id,)).fetchone()
                    if not raw_original:
                        issues.append('员工借款申请原件不存在或不可读');continue
                    original=Store.row(raw_original)
                    try:
                        unpack_original(original,application['id'],office.files.kind)
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('员工借款申请原件归属或完整性待核对')
                root_id=data.get('root_id');replaces_id=data.get('replaces_id')
                if not isinstance(root_id,str) or not root_id:issues.append('员工借款申请缺少根版本关系')
                elif root_id!=application['id']:
                    root=application_row(root_id)
                    if root is None or root['kind']!='erp_employee_advance_request' or root['data'].get('tenant_id')!=self.tenant:
                        issues.append('员工借款申请根版本不存在或租户不一致')
                if replaces_id and not isinstance(replaces_id,str):
                    issues.append('员工借款申请更正前版本编号不可读')
                elif replaces_id:
                    previous=application_row(replaces_id)
                    if previous is None or previous['kind']!='erp_employee_advance_request' or previous['data'].get('tenant_id')!=self.tenant:
                        issues.append('员工借款申请更正前版本不存在或租户不一致')
                    elif previous['data'].get('root_id')!=root_id:
                        issues.append('员工借款申请更正前版本不属于同一版本根')
                history=data.get('history') if isinstance(data.get('history'),list) else []
                for event in history:
                    if not isinstance(event,dict) or not event.get('action') or type(event.get('previous_version')) is not int or not isinstance(event.get('previous'),dict):
                        issues.append('员工借款申请修改历史结构不完整');break
                if data.get('status')=='approved':
                    try:office.approved(application)
                    except (Conflict,Missing,TypeError,KeyError,ValueError) as error:issues.append(str(error))
                if isinstance(root_id,str) and root_id:application_roots[root_id].append(application)
                if issues:problem_count+=1
                items.append({'id':application['id'],'kind':'application','code':fields_data.get('code',''),'status':data.get('status','待核对'),
                    'posting_date':fields_data.get('requested_on') or short(data.get('created_at')),'loan_id':None,'employee_id':employee_id,
                    'journal_id':None,'journal_source_version':None,'source_ids':sorted({str(x) for x in [application['id'],root_id,replaces_id,*originals] if x}),
                    'problems':sorted(set(issues)),'basis':'按保留的员工借款申请、原件归属、员工档案、根版本、更正前版本、修改历史和批准封存读取；申请批准本身不形成员工应收，不改写原申请或历史报告。'})
            for root_id,family in application_roots.items():
                live=[row for row in family if row['data'].get('status') in {'pending','approved','revocation_pending'}]
                if len(live)<=1:continue
                for application in live:
                    for item in items:
                        if item['id']==application['id']:
                            item['problems']=sorted(set(item['problems']+['同一员工借款申请版本根存在多条有效待办或批准分支']))
                            problem_count+=1

        for binding in rows:
            d=binding['data'];erp_id=d.get('document_id') or d.get('adoption_id');erp=None
            journal_id=d.get('journal_id');journal_source_version=None
            if journal_id:
                try:journal_source_version=self.get(journal_id,'journal')['data'].get('source_version')
                except (Conflict,Missing,TypeError,KeyError,ValueError):journal_source_version=None
            if erp_id:
                try:erp=self.get(erp_id)
                except (Conflict,Missing,TypeError,KeyError,ValueError):erp=None
            if erp is not None and not in_scope(erp['data']):continue
            if not any(date_from<=when<=date_to for when in activity(binding)):continue
            issues=[];source_ids=[binding['id'],d.get('loan_id'),d.get('obligation_id'),erp_id]
            if binding['kind']==BINDING and not funding_binding_shape(binding):
                issues.append('员工发放原生应收关联历史字段不完整')
            loan_id=d.get('loan_id') or d.get('obligation_id')
            loan=None
            if not loan_id:
                issues.append('员工借款关联缺少原生往来ID')
            else:
                try:
                    loan=finance.get(loan_id)
                    facts=loan['data'].get('facts') or {}
                    if loan['kind']!='obligation':issues.append('员工借款来源不是原生往来记录')
                    if facts.get('employee_category')!='loan' or facts.get('direction')!='receivable' or facts.get('currency')!='CNY':
                        issues.append('原生员工借款方向、类别或币种不符合来源边界')
                    if not facts.get('employee_id'):issues.append('原生员工借款缺少员工关联')
                    if d.get('loan_version') is not None and d.get('loan_version')!=loan['version']:
                        issues.append('保存的原生员工借款版本与当前记录不一致')
                    if d.get('amount') is not None and decimal(d.get('amount'))!=decimal(facts.get('amount','0')):
                        issues.append('采用或发放金额与原生员工借款金额不一致')
                    if d.get('remaining') is not None and decimal(d.get('remaining'))<ZERO:
                        issues.append('原生员工借款剩余金额为负')
                    if not d.get('originals') and not loan['data'].get('originals'):
                        issues.append('员工借款来源缺少原件依据')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    issues.append('原生员工借款记录不存在或不可读')
            if loan_id:active_by_loan[loan_id].append(binding)
            if binding['kind']==LEGACY_BINDING:
                if not d.get('adoption_id'):issues.append('旧员工借款采用缺少采用记录ID')
                if erp is None:issues.append('旧员工借款采用记录不存在或不可读')
                elif erp['data'].get('status') not in {'posted','cancelled'}:issues.append('旧员工借款采用记录状态不在可追溯范围')
                if loan is not None:
                    try:
                        context=self.legacy_context(loan['id'],StoreParticipant(self.db,self.finance_service.store))
                        if d.get('basis_sha256')!=context['basis']:issues.append('旧员工借款采用来源指纹与原件或版本不一致')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('旧员工借款采用依据无法重新核对')
            else:
                if not d.get('document_id'):issues.append('员工发放关联缺少ERP资金单据ID')
                if erp is None:issues.append('员工发放ERP资金单据不存在或不可读')
                elif erp['data'].get('status') not in {'posted','cancelled'}:issues.append('员工发放ERP资金单据状态不在可追溯范围')
                if d.get('source_kind') is None:issues.append('员工发放绑定缺少来源类型')
                elif erp is not None and d.get('source_kind')!=erp['kind']:issues.append('员工发放绑定来源类型与ERP资金单据不一致')
                if d.get('source_code') is None:issues.append('员工发放绑定缺少来源编号')
                elif erp is not None and d.get('source_code')!=erp['data'].get('code'):issues.append('员工发放绑定来源编号与ERP资金单据不一致')
                if d.get('posting_date') is None:issues.append('员工发放绑定缺少入账日期')
                elif erp is not None and d.get('posting_date')!=erp['data'].get('posting_date'):issues.append('员工发放绑定日期与ERP资金单据不一致')
                if erp is not None and d.get('journal_id')!=erp['data'].get('journal_id'):
                    issues.append('员工发放绑定凭证与ERP资金单据不一致')
                if journal_source_version is not None and (type(journal_source_version) is not int or journal_source_version<1 or erp is not None and journal_source_version>erp['version']):
                    issues.append('员工发放总账凭证来源版本不可读或高于ERP资金单据版本')
                if loan is not None:
                    try:
                        if d.get('loan_basis_sha256')!=self.advance_loan_basis(loan,StoreParticipant(self.db,self.finance_service.store)):
                            issues.append('员工发放保存的原生应收来源指纹不一致')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('员工发放原生应收来源无法重新核对')
            if issues:problem_count+=1
            items.append({'id':binding['id'],'kind':'legacy_adoption' if binding['kind']==LEGACY_BINDING else 'funding',
                'code':(erp or {}).get('data',{}).get('code','') if erp else d.get('document_code',''),
                'status':'active' if d.get('active') else 'reversed','posting_date':d.get('posting_date') or d.get('actual_on',''),
                'loan_id':loan_id,'employee_id':d.get('employee_id') or ((loan or {}).get('data',{}).get('facts') or {}).get('employee_id'),
                'journal_id':journal_id,'journal_source_version':journal_source_version,
                'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),
                'basis':'按原生员工应收、实际发放或旧借款采用绑定、ERP原单版本、来源指纹和原件关系重建；未明确关联的旧借款只列待核对，不按姓名或金额猜测。'})

        for noncash in noncash_rows:
            d=noncash['data'];erp_id=d.get('document_id');erp=None
            if erp_id:
                try:erp=self.get(erp_id)
                except (Conflict,Missing,TypeError,KeyError,ValueError):erp=None
            if erp is not None and not in_scope(erp['data']):continue
            dates=activity(noncash)
            if erp is not None:
                dates.extend(x for x in (erp['data'].get('posting_date'),erp['data'].get('reversed_on')) if x)
            if not any(date_from<=when<=date_to for when in dates):continue
            issues=[];source_ids=[noncash['id'],erp_id,d.get('obligation_id'),d.get('employee_advance_funding_id'),d.get('journal_id')]
            journal_id=d.get('journal_id');journal_source_version=None
            if d.get('tenant_id')!=self.tenant:issues.append('员工借款非现金绑定租户不一致')
            if d.get('schema')!=NONCASH_SCHEMA:issues.append('员工借款非现金绑定版本不受支持')
            if type(d.get('active')) is not bool:issues.append('员工借款非现金绑定办理状态不可读')
            if d.get('direction')!='reduce_due' or d.get('domain')!='employee_advance':issues.append('员工借款非现金绑定方向或业务域不一致')
            if not d.get('document_id'):issues.append('员工借款非现金绑定缺少ERP来源单据ID')
            if erp is None:issues.append('员工借款非现金ERP来源单据不存在或不可读')
            else:
                if erp['data'].get('status') not in {'posted','cancelled'}:issues.append('员工借款非现金ERP来源单据状态不在可追溯范围')
                if d.get('active') and erp['data'].get('status')=='cancelled':issues.append('员工借款非现金绑定仍有效但ERP来源单据已取消')
                if d.get('source_kind') is None:issues.append('员工借款非现金绑定缺少来源类型')
                elif d.get('source_kind')!=erp['kind']:issues.append('员工借款非现金绑定来源类型与ERP原单不一致')
                if d.get('source_code') is None:issues.append('员工借款非现金绑定缺少来源编号')
                elif d.get('source_code')!=erp['data'].get('code'):issues.append('员工借款非现金绑定来源编号与ERP原单不一致')
                if d.get('source_posting_date') is None:issues.append('员工借款非现金绑定缺少来源日期')
                elif d.get('source_posting_date')!=erp['data'].get('posting_date'):issues.append('员工借款非现金绑定来源日期与ERP原单不一致')
                if d.get('journal_id') is None:issues.append('员工借款非现金绑定缺少总账凭证ID')
                elif d.get('journal_id')!=erp['data'].get('journal_id'):issues.append('员工借款非现金绑定凭证与ERP原单不一致')
            loan_id=d.get('obligation_id');loan=None
            if not loan_id:issues.append('员工借款非现金绑定缺少原生往来ID')
            else:
                try:
                    loan=finance.get(loan_id);facts=loan['data'].get('facts') or {}
                    if loan['kind']!='obligation':issues.append('员工借款非现金原生来源不是往来记录')
                    if facts.get('employee_category')!='loan' or facts.get('direction')!='receivable' or facts.get('currency')!='CNY':issues.append('员工借款非现金原生往来方向、类别或币种不符合来源边界')
                    if not facts.get('employee_id'):issues.append('员工借款非现金原生往来缺少员工关联')
                    if d.get('employee_id')!=facts.get('employee_id'):issues.append('员工借款非现金绑定员工与原生往来不一致')
                    if not loan['data'].get('originals'):issues.append('员工借款非现金原生往来缺少原件依据')
                    if d.get('native_basis')!=self.advance_loan_basis(loan,StoreParticipant(self.db,self.finance_service.store)):issues.append('员工借款非现金保存的原生应收来源指纹不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    issues.append('员工借款非现金原生往来不存在或不可读')
            funding_id=d.get('employee_advance_funding_id');funding=None
            if not funding_id:issues.append('员工借款非现金绑定缺少实际发放绑定ID')
            else:
                try:
                    funding=finance.get(funding_id)
                    if funding['kind']!=BINDING:issues.append('员工借款非现金关联的发放记录不是原生员工应收绑定')
                    elif funding['data'].get('obligation_id')!=loan_id:issues.append('员工借款非现金关联的发放绑定与原生往来不一致')
                    if d.get('active') and not funding['data'].get('active'):issues.append('员工借款非现金仍有效但实际发放绑定已失效')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    issues.append('员工借款非现金实际发放绑定不存在或不可读')
            approval=d.get('approval') or {};excluded={d.get('prepared_by'),d.get('submitted_by'),*(d.get('business_participants') or []),*(d.get('fact_editors') or [])}
            if approval.get('tenant_id')!=self.tenant or 'REVIEWER' not in (approval.get('roles') or []) or not approval.get('username'):
                issues.append('员工借款非现金绑定缺少独立审批依据')
            elif approval.get('username') in excluded:issues.append('员工借款非现金绑定审批人与经办参与人重复')
            try:
                total=decimal(d.get('total','0'),positive=True);line_total=ZERO;seen_lines=set();term_keys={x.get('key') for x in ((loan or {}).get('data',{}).get('facts',{}).get('terms') or [])}
                for line in d.get('lines') or []:
                    if not line.get('term_key') or line.get('term_key') not in term_keys or not line.get('source_line_id') or line['source_line_id'] in seen_lines:raise ValueError()
                    seen_lines.add(line['source_line_id']);line_total+=decimal(line.get('amount','0'),positive=True)
                if not seen_lines or line_total!=total:issues.append('员工借款非现金绑定明细与合计不一致')
            except (Conflict,TypeError,KeyError,ValueError):issues.append('员工借款非现金绑定分期或金额不可读')
            if d.get('journal_id'):
                try:
                    journal=self.get(d['journal_id'],'journal');jd=journal['data'];entries=jd.get('entries',[])
                    journal_source_version=jd.get('source_version')
                    if jd.get('status')!='posted':issues.append('员工借款非现金关联总账凭证不是已记账状态')
                    if jd.get('source_id')!=erp_id or jd.get('source_kind')!=d.get('source_kind') or jd.get('source_code')!=d.get('source_code') or jd.get('posting_date')!=d.get('source_posting_date'):
                        issues.append('员工借款非现金关联总账凭证来源或日期不一致')
                    if journal_source_version is not None and (type(journal_source_version) is not int or journal_source_version<1 or erp is not None and journal_source_version>erp['version']):
                        issues.append('员工借款非现金总账凭证来源版本不可读或高于ERP来源单据版本')
                    if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):issues.append('员工借款非现金关联总账凭证借贷合计不平')
                except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('员工借款非现金关联总账凭证不存在或不可读')
            if d.get('active'):
                active_noncash_by_loan[loan_id].append(noncash);noncash_by_document[erp_id].append(noncash)
            if issues:problem_count+=1
            items.append({'id':noncash['id'],'kind':'noncash','code':(erp or {}).get('data',{}).get('code','') if erp else d.get('source_code',''),'status':'active' if d.get('active') else 'reversed','posting_date':d.get('source_posting_date') or d.get('posting_date') or (erp or {}).get('data',{}).get('posting_date',''),'loan_id':loan_id,'employee_id':d.get('employee_id') or ((loan or {}).get('data',{}).get('facts') or {}).get('employee_id'),'journal_id':journal_id,'journal_source_version':journal_source_version,'source_ids':sorted({str(x) for x in source_ids if x}),'problems':sorted(set(issues)),'basis':'按员工借款报销核销或工资抵扣的非现金结算、实际发放绑定、原生员工应收、审批、分期明细、来源凭证和总账凭证重建；原核销、工资、借款、原件与历史版本继续保留。'})
        for loan_id,bound in active_by_loan.items():
            if len(bound)>1:
                for binding in bound:
                    for item in items:
                        if item['id']==binding['id']:item['problems']=sorted(set(item['problems']+['同一原生员工借款存在多条有效采用或发放绑定']));problem_count+=1
        for loan_id,bound in active_noncash_by_loan.items():
            if len(bound)>1:
                for noncash in bound:
                    for item in items:
                        if item['id']==noncash['id']:item['problems']=sorted(set(item['problems']+['同一原生员工借款存在多条有效非现金核销绑定']));problem_count+=1
        for document_id,bound in noncash_by_document.items():
            if document_id and len(bound)>1:
                for noncash in bound:
                    for item in items:
                        if item['id']==noncash['id']:item['problems']=sorted(set(item['problems']+['同一ERP来源单据存在多条有效员工借款非现金绑定']));problem_count+=1
        unmapped=self.employee_advance_unmapped(date_to)
        for old in unmapped:
            if date_from<=old.get('booked_on','')<=date_to:
                problem_count+=1;items.append({'id':old['id'],'kind':'unmapped','code':old['code'],'status':'unmapped','posting_date':old['booked_on'],'loan_id':old['id'],'employee_id':None,'journal_id':None,'journal_source_version':None,'source_ids':[old['id']],
                    'problems':[old.get('issue','原员工借款来源待核对')],'basis':'原生员工借款尚未有明确发放或旧借款采用绑定，保留原记录并等待逐笔核对。'})
        return {'available':True,'items':items,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读核对员工借款实际发放、旧借款采用、原生员工应收、来源指纹、原件和ERP原单绑定；不创建债权、不重算余额、不自动采用未明确关联的历史借款。'}

    def financial_close_integrity_at(self,date_from,date_to,filters=None,*,_period_gate=False):
        """Audit management statements, profit closing and period-source readiness read-only."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        trial=self.trial_balance(date_from,date_to,filters=filters)
        statements=self.financial_statements(trial,filters)
        month=date_to[:7]
        try:
            bank_reconciliation=self.bank_reconciliation_summary(date_from,date_to)
        except (Conflict,Missing,TypeError,KeyError,ValueError) as error:
            bank_reconciliation={'available':False,'basis':str(error),'metrics':{},'rows':[],'batches':[],'erp_links':[]}
        if _period_gate:
            position={'ready':True,'pending_count':0}
        else:
            try:
                position=self.period_source_position(month)
            except Conflict as error:
                position={'ready':False,'pending_count':1,'error':str(error)}
        closings=[row for row in self.rows('profit_close') if row['data'].get('month')==month and row['data'].get('status')=='posted']
        problems=[]
        if not trial.get('balanced'):problems.append('试算平衡未通过')
        if not statements['balance_sheet']['closing']['balanced']:problems.append('资产负债权益报表不平衡')
        if len(closings)!=1:problems.append('本月损益结转记录不是唯一已记账版本')
        profit_close_journal_source_version=None
        if len(closings)==1:
            close=closings[0];d=close['data'];journal_id=d.get('journal_id')
            if not journal_id:problems.append('本月损益结转缺少总账凭证')
            else:
                try:
                    journal=self.get(journal_id,'journal');jd=journal['data']
                    if jd.get('status')!='posted':problems.append('本月损益结转总账凭证不是已记账状态')
                    profit_close_journal_source_version=jd.get('source_version')
                    if jd.get('source_id')!=close['id'] or jd.get('source_kind')!=close['kind'] or jd.get('source_code')!=d.get('code'):
                        problems.append('本月损益结转总账凭证来源不一致')
                    if profit_close_journal_source_version is not None and (
                            type(profit_close_journal_source_version) is not int or profit_close_journal_source_version<1
                            or profit_close_journal_source_version>close['version']):
                        problems.append('本月损益结转总账凭证来源版本缺失或高于当前结转单')
                    if jd.get('posting_date')!=d.get('posting_date'):problems.append('本月损益结转总账凭证日期不一致')
                    def signature(entry):
                        return (entry.get('id'),entry.get('account'),entry.get('summary'),entry.get('debit','0.00'),entry.get('credit','0.00'),encoded(entry.get('dimensions',{})))
                    if sorted(signature(x) for x in jd.get('entries',[]))!=sorted(signature(x) for x in d.get('entries',[])):
                        problems.append('本月损益结转保存分录与总账凭证分录不一致')
                    expected=decimal(d.get('total','0.00'));debit=sum((decimal(x.get('debit','0')) for x in jd.get('entries',[])),ZERO);credit=sum((decimal(x.get('credit','0')) for x in jd.get('entries',[])),ZERO)
                    if debit!=expected or credit!=expected:problems.append('本月损益结转凭证借贷合计与结转金额不一致')
                except (Conflict,Missing,TypeError,KeyError,ValueError):problems.append('本月损益结转总账凭证不存在或不可读')
        if not position['ready']:problems.append(position.get('error') or '期末来源仍有待处理事项')
        if bank_reconciliation.get('available') and bank_reconciliation.get('metrics',{}).get('duplicate_reference_count',0):
            problems.append('银行流水存在重复编号，请先逐笔核对后再结账')
        return {'date_from':date_from,'date_to':date_to,'month':month,'problem_count':len(problems),
            'problems':problems,'trial_balanced':trial.get('balanced',False),
            'statement_difference':statements['balance_sheet']['closing']['difference'],
            'period_ready':position['ready'],'period_pending_count':position['pending_count'],
            'profit_close_count':len(closings),'profit_close_codes':[row['data'].get('code','') for row in closings],
            'profit_close_journal_source_version':profit_close_journal_source_version,
            'financial_statements':statements,'bank_reconciliation':bank_reconciliation,
            'basis':'按保留总账、管理资产负债表、收支利润、损益结转、期末来源和银行流水重复编号核对；只读报告与结账依据，不补记凭证、不覆盖历史报告。'}

    def payroll_receipt_audit_at(self,date_from,date_to,filters=None):
        """Audit approved private payroll-receipt linkage as bounded aggregates."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        items=[];problem_count=0
        for accrual in self.rows('payroll_accrual',status='posted'):
            d=accrual['data'];posting=d.get('posting_date','')
            if not date_from<=posting<=date_to:continue
            if filters and any((d.get('references',{}).get(k) or {}).get('id')!=v for k,v in filters.items() if v):continue
            try:
                position=self.payroll_receipt_position(accrual,date_to)
            except (Conflict,Missing,ValueError,KeyError,TypeError) as error:
                position={'available':False,'basis':str(error)}
            problems=[]
            if not position.get('available'):problems.append(position.get('basis','工资到账来源暂不可读'))
            elif position.get('unlinked_count',0):
                problems.append('存在 '+str(position['unlinked_count'])+' 条已核准工资到账未关联原付款或零净额来源')
                problems.extend(str(reason)+'：'+str(count)+' 条' for reason,count in sorted((position.get('unlinked_reasons') or {}).items()))
            problem_count+=bool(problems)
            items.append({'id':accrual['id'],'code':d.get('code',''),'release_id':d.get('release_id',''),
                'payroll_period':d.get('payroll_period',''),'posting_date':posting,
                'available':position.get('available',False),'receipt_count':position.get('receipt_count',0),
                'linked_count':position.get('linked_count',0),'unlinked_count':position.get('unlinked_count',0),
                'zero_net_count':position.get('zero_net_count',0),'linked_net_paid':position.get('linked_net_paid','0.00'),
                'unlinked_reasons':position.get('unlinked_reasons',{}),
                'problems':problems,'basis':position.get('basis','')})
        return {'items':items,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读核对已记账工资入账与人事侧已核准到账、实际工资付款和零净额工资来源；不复制员工行、不改工资批次、不把未关联到账计作已付款。'}

    def supplier_refund_audit_at(self,date_from,date_to,filters=None):
        """Audit historical supplier refunds against original posted payments."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        payments=[row for row in self.rows('payment') if row['data'].get('status')=='posted' and row['data'].get('posting_date','')<=date_to]
        by_id={row['id']:row for row in payments};all_refunds=[row for row in payments if row['data'].get('direction')=='refund']
        refunds=[row for row in all_refunds if date_from<=row['data'].get('posting_date','')<=date_to]
        cumulative=defaultdict(lambda:ZERO)
        for refund in all_refunds:
            if refund['data'].get('posting_date','')>=date_from:continue
            for allocation in refund['data'].get('allocations',[]):
                if allocation.get('refund_of'):cumulative[allocation['refund_of']]+=decimal(allocation.get('amount','0'))
        def journal_source(row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return None,['供应商退款缺少总账凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal['data'];issues=[]
                if jd.get('status')!='posted':issues.append('供应商退款关联总账凭证不是已记账状态')
                if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=row['data'].get('code'):
                    issues.append('供应商退款与总账凭证来源不一致')
                version=jd.get('source_version')
                if version is not None and (type(version) is not int or version<1 or version>row['version']):
                    issues.append('供应商退款总账凭证来源版本缺失或高于当前原单')
                if jd.get('posting_date')!=row['data'].get('posting_date'):
                    issues.append('供应商退款与总账凭证记账日期不一致')
                return version,issues
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return None,['供应商退款关联总账凭证不存在或不可读']
        items=[];problem_count=0
        for refund in refunds:
            d=refund['data'];problems=[];original_ids=set();amount=ZERO
            journal_source_version,journal_issues=journal_source(refund);problems.extend(journal_issues)
            supplier_id=d.get('supplier_id')
            if filters:
                if filters.get('supplier') and supplier_id!=filters['supplier']:continue
                scoped=False
                for allocation in d.get('allocations',[]):
                    for part in allocation.get('slices',[]):
                        refs=part.get('references') or {}
                        if all((not value) or (refs.get(key) or {}).get('id')==value for key,value in filters.items()):
                            scoped=True;break
                    if scoped:break
                if any(key!='supplier' and value for key,value in filters.items()) and not scoped:continue
            for allocation in d.get('allocations',[]):
                amount+=decimal(allocation.get('amount','0'))
                original_id=allocation.get('refund_of')
                if not original_id:
                    problems.append('退款缺少原付款关联（历史旧退款）');continue
                original_ids.add(original_id);original=by_id.get(original_id)
                if original is None:
                    problems.append('退款关联的原付款不存在或不在截止范围');continue
                od=original['data']
                if od.get('direction')!='pay' or od.get('supplier_id')!=supplier_id:
                    problems.append('退款原付款方向或供应商不一致')
                original_amount=sum((decimal(part.get('amount','0')) for allocation2 in od.get('allocations',[])
                                     for part in allocation2.get('slices',[])),ZERO)
                cumulative[original_id]+=decimal(allocation.get('amount','0'))
                if cumulative[original_id]>original_amount:
                    problems.append('累计退款超过原付款明细金额')
            problem_count+=bool(problems)
            items.append({'id':refund['id'],'code':d.get('code',''),'posting_date':d.get('posting_date',''),
                'supplier_id':supplier_id,'supplier_reference':deepcopy(d.get('supplier_reference') or {}),'bank_reference':d.get('bank_reference',''),'bank_account':d.get('bank_account',''),'journal_id':d.get('journal_id'),
                'journal_source_version':journal_source_version,'amount':money(amount),'original_payment_codes':[by_id[x]['data'].get('code','') for x in original_ids if x in by_id],
                'original_payment_versions':[by_id[x].get('version') for x in sorted(original_ids) if x in by_id],
                'problems':sorted(set(problems)),'basis':'按保存的供应商退款、原付款和退款明细累计金额核对；历史旧退款不自动补原付款指针，原记录与历史报告继续保留。'})
        return {'items':items,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,
            'basis':'只读审计供应商退款与原付款的方向、供应商、明细和累计金额关系；不自动新增付款、退款或历史关联。'}

    def purchase_payment_integrity_at(self,date_from,date_to,filters=None):
        """Audit posted AP payments, supplier refunds and purchase-advance settlement facts."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        bills={row['id']:row for row in self.rows('bill') if row['data'].get('status') in {'posted','cancelled'}
               if row['data'].get('posting_date','')<=date_to}
        payments={row['id']:row for row in self.rows('payment',status='posted')
                  if row['data'].get('posting_date','')<=date_to}
        payment_history={row['id']:row for row in self.rows('payment')
                         if row['data'].get('posting_date','')<=date_to}
        payment_requests=[row for row in self.rows('payment') if row['data'].get('status') in {'pending','approved'}
                          and row['data'].get('posting_date','')<=date_to]
        advances={row['id']:row for row in self.rows('purchase_advance',status='posted')
                  if row['data'].get('posting_date','')<=date_to}
        applications={row['id']:row for row in self.rows('purchase_advance_apply',status='posted')
                      if row['data'].get('posting_date','')<=date_to}
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        from .payables import invoice_key
        bank_reference_rows=defaultdict(list)
        for row in [*payments.values(),*advances.values()]:
            data=row['data'];reference=data.get('bank_reference');account=data.get('bank_account')
            if reference and account:
                bank_reference_rows[(account,invoice_key(reference))].append(row)
        duplicate_bank_reference_ids={row['id'] for rows in bank_reference_rows.values() if len(rows)>1 for row in rows}
        effects=defaultdict(lambda:ZERO);effect_dates=defaultdict(list)
        pay_slices=defaultdict(lambda:ZERO);refund_slices=defaultdict(lambda:ZERO)
        problems_by_key=defaultdict(list);records=[]
        totals={'payment':'0.00','refund':'0.00','purchase_advance':'0.00','purchase_advance_apply':'0.00'}

        def bill_usable(bill):
            if bill['data'].get('status')=='posted':return True
            if bill['data'].get('status')!='cancelled':return False
            try:return self.active_at(bill,date_to)
            except (Conflict,Missing,TypeError,KeyError,ValueError):return False

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(part.get('references') or {} for allocation in data.get('allocations',[]) for part in allocation.get('slices',[]))
            groups.extend(part.get('references') or {} for part in data.get('applications',[]) for slice_ in part.get('slices',[]) for part in [slice_])
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value)
                       for group in groups)

        def bill_line(bill,line_id):
            return next((line for line in bill['data'].get('lines',[]) if line.get('id')==line_id),None)

        def refs_match(left,right):
            return all((left.get(key) or {}).get('id')==(right.get(key) or {}).get('id') for key in DIMENSIONS)

        def journal_problems(row,expected_total=None,direction=None,*,check_total=False):
            data=row['data'];issues=[];journal_id=data.get('journal_id')
            if not journal_id:
                return ['资金办理缺少总账凭证']
            try:
                journal=self.get(journal_id,'journal');jd=journal['data']
                if jd.get('status')!='posted':issues.append('关联总账凭证不是已记账状态')
                if jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind'] or jd.get('source_code')!=data.get('code'):
                    issues.append('资金办理与总账凭证来源不一致')
                if jd.get('source_version') is not None and (
                        type(jd['source_version']) is not int or jd['source_version']<1
                        or jd['source_version']>row['version']):
                    issues.append('资金办理总账凭证来源版本缺失或高于当前原单')
                if jd.get('posting_date')!=data.get('posting_date'):
                    issues.append('资金办理与总账凭证记账日期不一致')
                entries=jd.get('entries',[])
                debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
                credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
                if debit_total!=credit_total:
                    issues.append('资金办理总账凭证借贷合计不平')
                if expected_total is not None:
                    bank_entries=[entry for entry in entries if entry.get('account')==data.get('bank_account')]
                    bank_net=sum((decimal(entry.get('debit','0'))-decimal(entry.get('credit','0')) for entry in bank_entries),ZERO)
                    expected=decimal(expected_total)
                    expected_sign=-1 if direction=='pay' else 1
                    if abs(bank_net)!=expected or bank_net!=expected_sign*expected:
                        issues.append('资金办理总额与银行科目凭证金额或方向不一致')
                    if sum((abs(decimal(entry.get('debit','0'))-decimal(entry.get('credit','0'))) for entry in bank_entries),ZERO)!=expected:
                        issues.append('资金办理银行科目分录合计与登记金额不一致')
                if check_total and expected_total is not None:
                    expected=decimal(expected_total)
                    debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
                    credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
                    if debit!=expected or credit!=expected:
                        issues.append('采购预付款核销总账借贷合计与核销金额不一致')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                issues.append('关联总账凭证不存在或不可读')
            return issues

        def journal_source_version(row):
            journal_id=row['data'].get('journal_id')
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None

        def journal_purpose_problems(row,expectations):
            """Check the business control-account side of a retained cash journal.

            The bank-side amount is checked above.  This companion check keeps a
            payment, advance or advance application from looking complete when
            its journal points at the bank correctly but posts the counter-entry
            to an unrelated account purpose.
            """
            journal_id=row['data'].get('journal_id')
            if not journal_id:return []
            try:entries=self.get(journal_id,'journal')['data'].get('entries',[])
            except (Conflict,Missing,TypeError,KeyError,ValueError):return []
            issues=[]
            for label,purpose,debit_expected,credit_expected in expectations:
                debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit!=decimal(debit_expected) or credit!=decimal(credit_expected):
                    issues.append(label+'科目凭证借贷方向或金额与业务登记不一致')
            return issues

        def bank_problem(data,required=True):
            issues=[]
            if required and not data.get('bank_reference'):issues.append('实际资金登记缺少银行或支付凭据')
            if not data.get('bank_account') or accounts.get(data.get('bank_account'))!='bank':issues.append('资金登记缺少有效银行科目')
            return issues

        def payment_correction_problems(data):
            """Keep payment corrections bound to one approved voided source."""
            correction_id=data.get('correction_of')
            if not correction_id:
                return [],None,None
            original=payment_history.get(correction_id)
            if original is None:
                return ['付款更正原单不存在或不在截止范围'],None,None
            original_data=original.get('data') or {}
            issues=[]
            if original_data.get('status')!='cancelled' or not original_data.get('void_request_id') or not original_data.get('reversal_journal_id'):
                issues.append('付款更正原单未保留已批准冲销和反向凭证')
            if original_data.get('direction')!=data.get('direction'):
                issues.append('付款更正方向与原付款单不一致')
            if type(data.get('correction_of_version')) is not int or data.get('correction_of_version')!=original.get('version'):
                issues.append('付款更正保存的原单版本与当前原付款不一致')
            if data.get('posting_date','')<original_data.get('posting_date',''):
                issues.append('付款更正日期早于原付款登记日期')
            return issues,original_data.get('code'),original.get('version')

        def cash_link_problems(row,expected_kind):
            """Check optional native-cash links when a payment family row has one.

            Direct ERP payment records remain valid with their own bank reference.
            When a native cash link is present, it must point to this exact
            target and journal, so a source attribution cannot silently become
            a second payment fact.
            """
            links=[x for x in self.rows('native_cash_link')
                   if x['data'].get('target_document_id')==row['id']
                   and x['data'].get('status') in {'pending','approved','posted'}]
            issues=[];codes=[x['data'].get('code','') for x in links]
            if len(links)>1:issues.append('同一采购资金单存在重复有效原资金关联')
            for link in links:
                ld=link['data']
                if ld.get('target_kind')!=expected_kind:issues.append('原资金关联目标类型与采购资金单不一致')
                if ld.get('target_code')!=row['data'].get('code'):issues.append('原资金关联目标编号与采购资金单不一致')
                if not ld.get('native_cash_id') or type(ld.get('native_cash_version')) is not int:
                    issues.append('采购资金原资金关联缺少原资金 ID 或版本')
                if not ld.get('native_cash_basis') or not ld.get('native_originals'):
                    issues.append('采购资金原资金关联缺少来源指纹或原件')
                if ld.get('status') in {'pending','approved'}:issues.append('采购资金原资金关联尚未完成实际入账')
                if row['data'].get('journal_id') and ld.get('linked_journal_id')!=row['data'].get('journal_id'):
                    issues.append('采购资金原资金关联目标凭证与采购资金单不一致')
            return sorted(set(issues)),codes

        def selected(data):
            return date_from<=data.get('posting_date','')<=date_to and scoped(data)

        for row in payments.values():
            data=row['data'];direction=data.get('direction');issues=journal_problems(row, data.get('total'), direction)
            correction_issues,correction_code,correction_version=payment_correction_problems(data);issues.extend(correction_issues)
            if row['id'] in duplicate_bank_reference_ids:
                issues.append('同一银行科目和凭据存在重复有效采购资金单（付款、退款或预付款）')
            link_issues,link_codes=cash_link_problems(row,'payment');issues.extend(link_issues)
            if direction not in {'pay','refund'}:issues.append('付款登记方向不受支持')
            elif data.get('journal_id'):
                amount=decimal(data.get('total','0'));issues.extend(journal_purpose_problems(row,[('应付','payable',amount if direction=='pay' else ZERO,amount if direction=='refund' else ZERO)]))
            issues.extend(bank_problem(data))
            allocation_total=ZERO
            seen_payment_lines=set()
            for allocation in data.get('allocations',[]):
                amount=decimal(allocation.get('amount','0'));allocation_total+=amount
                bill=bills.get(allocation.get('bill_id'))
                if bill is None:
                    issues.append('付款明细关联的应付发票不存在或不在截止范围');continue
                if not bill_usable(bill):
                    issues.append('付款明细关联的应付发票在截止日前已冲销')
                if data.get('posting_date','')<bill['data'].get('posting_date',''):
                    issues.append('付款日期早于应付发票记账日期')
                if type(allocation.get('bill_version')) is not int or not self.bill_version_matches(bill,allocation.get('bill_version')):
                    issues.append('付款保存的应付发票版本与当前原单不一致')
                supplier=(bill['data'].get('references',{}).get('supplier') or {}).get('id')
                if data.get('supplier_id')!=supplier:issues.append('付款登记供应商与应付发票不一致')
                slice_total=ZERO
                for part in allocation.get('slices',[]):
                    value=decimal(part.get('amount','0'));slice_total+=value;line=bill_line(bill,part.get('bill_line_id'))
                    if value<=ZERO:issues.append('付款明细金额必须为正数');continue
                    if line is None:
                        issues.append('付款明细引用的应付发票行不存在');continue
                    if not refs_match(part.get('references') or {},line.get('references') or {}):issues.append('付款明细归属与应付发票行不一致')
                    key=(bill['id'],line['id'])
                    if key in seen_payment_lines:issues.append('付款登记存在重复应付明细')
                    seen_payment_lines.add(key)
                    sign=1 if direction=='pay' else -1;effects[key]+=sign*value
                    effect_dates[key].append(data.get('posting_date',''))
                    if direction=='pay':pay_slices[(row['id'],key)]+=value
                    elif allocation.get('refund_of'):refund_slices[(row['id'],allocation.get('refund_of'),key)]+=value
                if slice_total!=amount:issues.append('付款分配金额与明细切片合计不一致')
                if direction=='refund' and not allocation.get('refund_of'):issues.append('供应商退款缺少原付款关联')
                if direction=='pay' and allocation.get('refund_of'):issues.append('采购付款不应保存退款原付款关联')
                if allocation.get('refund_of'):
                    original=payments.get(allocation.get('refund_of'))
                    if original is None or original['data'].get('direction')!='pay' or original['data'].get('supplier_id')!=data.get('supplier_id'):
                        issues.append('退款原付款不存在、方向错误或供应商不一致')
                    elif type(allocation.get('refund_of_version')) is not int or original['version']!=allocation.get('refund_of_version'):
                        issues.append('退款保存的原付款版本与当前原单不一致')
                    elif data.get('posting_date','')<original['data'].get('posting_date',''):
                        issues.append('供应商退款日期早于原付款登记日期')
            if allocation_total!=decimal(data.get('total','0')):issues.append('付款总额与分配合计不一致')
            if direction in {'pay','refund'}:
                totals[direction]=money(decimal(totals[direction])+decimal(data.get('total','0')))
            if selected(data):records.append({'kind':'payment','id':row['id'],'code':data.get('code',''),'posting_date':data.get('posting_date',''),
                'status':data.get('status','posted'),'direction':direction,'amount':money(decimal(data.get('total','0'))),'supplier_id':data.get('supplier_id'),
                'bill_versions':sorted({a.get('bill_version') for a in data.get('allocations',[]) if a.get('bill_version') is not None}),
                'refund_of_versions':sorted({a.get('refund_of_version') for a in data.get('allocations',[]) if a.get('refund_of_version') is not None}),
                'refund_of_codes':sorted({(payments.get(a.get('refund_of')) or {}).get('data',{}).get('code','') for a in data.get('allocations',[]) if a.get('refund_of') and (payments.get(a.get('refund_of')) or {}).get('data',{}).get('code')}),
                 'correction_of_code':correction_code,'correction_of_version':correction_version,
                'supplier_reference':deepcopy(data.get('supplier_reference') or {}),
                'bank_reference':data.get('bank_reference',''),'bank_account':data.get('bank_account',''),
                'journal_id':data.get('journal_id'),'journal_source_version':journal_source_version(row),'native_cash_link_codes':link_codes,'problems':issues,'basis':'按已记账付款/退款、应付发票明细、应付发票版本、原付款版本、银行凭据、原资金关联和总账来源重建；历史旧退款不自动补关联。'})
            if issues:problems_by_key[('payment',row['id'])].extend(issues)

        for row in payment_requests:
            data=row['data'];direction=data.get('direction');issues=[]
            issues.append('付款申请尚未完成实际资金登记，不计入已付款金额')
            correction_issues,correction_code,correction_version=payment_correction_problems(data);issues.extend(correction_issues)
            link_issues,link_codes=cash_link_problems(row,'payment');issues.extend(link_issues)
            for allocation in data.get('allocations',[]):
                bill=bills.get(allocation.get('bill_id'))
                if bill is None:
                    issues.append('待登记付款明细关联的应付发票不存在或不在截止范围');continue
                if not bill_usable(bill):
                    issues.append('待登记付款明细关联的应付发票在截止日前已冲销')
                if allocation.get('bill_version') is not None and not self.bill_version_matches(bill,allocation.get('bill_version')):
                    issues.append('待登记付款保存的应付发票版本与当前原单不一致')
                if decimal(allocation.get('amount','0'))<=ZERO:
                    issues.append('待登记付款明细金额必须为正数')
            if selected(data):records.append({'kind':'payment','id':row['id'],'code':data.get('code',''),'posting_date':data.get('posting_date',''),
                'status':data.get('status',''),'direction':direction,'amount':money(decimal(data.get('total','0'))),'supplier_id':data.get('supplier_id'),
                'bill_versions':sorted({a.get('bill_version') for a in data.get('allocations',[]) if a.get('bill_version') is not None}),
                'refund_of_versions':sorted({a.get('refund_of_version') for a in data.get('allocations',[]) if a.get('refund_of_version') is not None}),
                'refund_of_codes':sorted({(payments.get(a.get('refund_of')) or {}).get('data',{}).get('code','') for a in data.get('allocations',[]) if a.get('refund_of') and (payments.get(a.get('refund_of')) or {}).get('data',{}).get('code')}),
                 'correction_of_code':correction_code,'correction_of_version':correction_version,
                'supplier_reference':deepcopy(data.get('supplier_reference') or {}),
                'bank_reference':data.get('bank_reference',''),'bank_account':data.get('bank_account',''),
                'journal_id':data.get('journal_id'),'journal_source_version':journal_source_version(row),'native_cash_link_codes':link_codes,'problems':sorted(set(issues)),
                'basis':'按待审批或已批准但尚未登记实际资金的采购付款申请、应付版本和原资金关联重建；申请金额不计入已付款或应付结清。'})
            problems_by_key[('payment',row['id'])].extend(issues)

        for (refund_id,original_id,key),amount in refund_slices.items():
            if amount>pay_slices[(original_id,key)]:
                problems_by_key[('payment',refund_id)].append('累计退款超过对应原付款明细金额')

        for row in advances.values():
            data=row['data'];direction=data.get('direction');issues=journal_problems(row, data.get('total'), direction);issues.extend(bank_problem(data))
            link_issues,link_codes=cash_link_problems(row,'purchase_advance');issues.extend(link_issues)
            order=None
            try:order=self.get(data.get('order_id'),'order')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('采购预付款原订单不存在或不可读')
            if order is not None:
                if data.get('supplier_id')!=(order['data'].get('references',{}).get('supplier') or {}).get('id'):issues.append('采购预付款供应商与原订单不一致')
            if direction=='refund':
                source=advances.get(data.get('advance_id'))
                if source is None or type(data.get('advance_version')) is not int or source['version']!=data.get('advance_version'):
                    issues.append('预付款退回保存的原预付款版本与当前原单不一致')
                elif data.get('posting_date','')<source['data'].get('posting_date',''):
                    issues.append('预付款退回日期早于原预付款登记日期')
            if direction not in {'pay','refund'}:issues.append('采购预付款方向不受支持')
            application_total=ZERO
            for application in data.get('applications',[]):
                application_row=applications.get(application.get('application_id'))
                if application_row is None or application_row['data'].get('advance_id')!=data.get('advance_id'):
                    issues.append('预付款退款引用的核销单不存在、未记账或不属于同一原预付')
                elif application.get('application_code')!=application_row['data'].get('code'):
                    issues.append('预付款退款保存的核销单编号与当前原单不一致')
                elif application.get('bill_id')!=application_row['data'].get('bill_id'):
                    issues.append('预付款退款保存的核销发票与当前原核销单不一致')
                elif data.get('posting_date','')<application_row['data'].get('posting_date',''):
                    issues.append('预付款退款日期早于原预付款核销日期')
                refund_line_totals=defaultdict(lambda:ZERO)
                application_line_limits=defaultdict(lambda:ZERO)
                if application_row is not None:
                    application_bill=bills.get(application_row['data'].get('bill_id'))
                    if application_bill is None:
                        issues.append('预付款退款原核销单的应付发票不存在或不在截止范围')
                    elif type(application_row['data'].get('bill_version')) is not int or not self.bill_version_matches(application_bill,application_row['data'].get('bill_version')):
                        issues.append('预付款退款原核销单保存的应付发票版本与当前来源不一致')
                    for original_part in application_row['data'].get('slices',[]):application_line_limits[original_part.get('bill_line_id')]+=decimal(original_part.get('amount','0'))
                seen_refund_lines=set()
                for part in application.get('slices',[]):
                    value=decimal(part.get('amount','0'));application_total+=value;bill=bills.get(application.get('bill_id'))
                    line_id=part.get('bill_line_id')
                    if value<=ZERO:issues.append('预付款退款明细金额必须为正数')
                    if line_id in seen_refund_lines:issues.append('预付款退款存在重复应付明细')
                    if line_id:seen_refund_lines.add(line_id)
                    if bill is None:issues.append('预付款退款核销的应付发票不存在或不在截止范围');continue
                    if not bill_usable(bill):issues.append('预付款退款关联的应付发票在截止日前已冲销')
                    line=bill_line(bill,part.get('bill_line_id'))
                    if line is None:issues.append('预付款退款核销引用的应付发票行不存在');continue
                    if application_row is not None and line_id not in application_line_limits:
                        issues.append('预付款退款明细未出现在原预付款核销单中')
                    if application_row is not None:
                        refund_line_totals[line_id]+=value
                        existing_refunded=sum((decimal(old_part.get('amount','0')) for refund_row in advances.values() if refund_row['id']!=row['id'] and refund_row['data'].get('direction')=='refund' for old_application in refund_row['data'].get('applications',[]) if old_application.get('application_id')==application_row['id'] for old_part in old_application.get('slices',[]) if old_part.get('bill_line_id')==line_id),ZERO)
                        if refund_line_totals[line_id]+existing_refunded>application_line_limits[line_id]:
                            issues.append('预付款退款超过原核销明细可退金额')
                    if not refs_match(part.get('references') or {},line.get('references') or {}):issues.append('预付款退款归属与应付发票行不一致')
                    if data.get('posting_date','')<bill['data'].get('posting_date',''):
                        issues.append('预付款退款日期早于原应付发票记账日期')
                    key=(bill['id'],line['id']);effects[key]-=value;effect_dates[key].append(data.get('posting_date',''))
            if direction=='refund':
                source=advances.get(data.get('advance_id'))
                if source is None or source['data'].get('direction')!='pay':issues.append('预付款退回缺少原预付款或原单方向错误')
                if decimal(data.get('unused_refund','0'))+application_total!=decimal(data.get('total','0')):issues.append('预付款退回未用款与核销款合计不等于退款总额')
            elif data.get('advance_id') or data.get('applications'):issues.append('普通采购预付款不应引用退款或核销明细')
            if direction=='pay' and data.get('journal_id'):
                issues.extend(journal_purpose_problems(row,[('预付','advance',decimal(data.get('total','0')),ZERO)]))
            elif direction=='refund' and data.get('journal_id'):
                issues.extend(journal_purpose_problems(row,[('预付','advance',ZERO,decimal(data.get('unused_refund','0'))),('应付','payable',ZERO,application_total)]))
            totals['purchase_advance']=money(decimal(totals['purchase_advance'])+decimal(data.get('total','0')))
            if selected(data):records.append({'kind':'purchase_advance','id':row['id'],'code':data.get('code',''),'posting_date':data.get('posting_date',''),
                'direction':direction,'amount':money(decimal(data.get('total','0'))),'supplier_id':data.get('supplier_id'),
                'advance_version':data.get('advance_version'),'bill_versions':sorted({p.get('bill_version') for a in data.get('applications',[]) for p in a.get('slices',[]) if p.get('bill_version') is not None}),
                'supplier_reference':deepcopy((data.get('references') or {}).get('supplier') or {}),'bank_reference':data.get('bank_reference',''),'bank_account':data.get('bank_account',''),
                'journal_id':data.get('journal_id'),'journal_source_version':journal_source_version(row),'native_cash_link_codes':link_codes,'problems':issues,'basis':'按采购预付款、原订单、原预付款版本、原银行凭据、原资金关联、未用款退回和已核销款退款关系重建；原预付款和后续核销历史分开保留。'})
            if issues:problems_by_key[('purchase_advance',row['id'])].extend(issues)

        for row in applications.values():
            data=row['data'];issues=journal_problems(row,data.get('total'),check_total=True)
            if data.get('journal_id'):
                issues.extend(journal_purpose_problems(row,[('预付','advance',ZERO,decimal(data.get('total','0'))),('应付','payable',decimal(data.get('total','0')),ZERO)]))
            if data.get('bank_reference'):issues.append('预付款核销不应再次登记银行凭据')
            source=advances.get(data.get('advance_id'));bill=bills.get(data.get('bill_id'))
            if source is None or source['data'].get('direction')!='pay':issues.append('预付款核销缺少有效原预付款')
            if bill is None:issues.append('预付款核销缺少有效应付发票')
            if bill is not None and not bill_usable(bill):
                issues.append('预付款核销关联的应付发票在截止日前已冲销')
            if source is not None and data.get('posting_date','')<source['data'].get('posting_date',''):
                issues.append('预付款核销日期早于原预付款登记日期')
            if bill is not None and data.get('posting_date','')<bill['data'].get('posting_date',''):
                issues.append('预付款核销日期早于应付发票记账日期')
            if source is not None and (type(data.get('advance_version')) is not int or source['version']!=data.get('advance_version')):
                issues.append('预付款核销保存的原预付款版本与当前原单不一致')
            if bill is not None and (type(data.get('bill_version')) is not int or not self.bill_version_matches(bill,data.get('bill_version'))):
                issues.append('预付款核销保存的应付发票版本与当前原单不一致')
            if source is not None and bill is not None:
                if source['data'].get('supplier_id')!=(bill['data'].get('references',{}).get('supplier') or {}).get('id'):issues.append('预付款与应付发票供应商不一致')
                if source['data'].get('order_id')!=data.get('order_id'):issues.append('预付款核销订单与原预付款不一致')
            slice_total=ZERO
            seen_application_lines=set()
            for part in data.get('slices',[]):
                value=decimal(part.get('amount','0'));slice_total+=value
                if value<=ZERO:issues.append('预付款核销明细金额必须为正数')
                if bill is not None:
                    line=bill_line(bill,part.get('bill_line_id'))
                    if line is None:issues.append('预付款核销引用的应付发票行不存在');continue
                    if part.get('bill_line_id') in seen_application_lines:issues.append('预付款核销存在重复应付明细')
                    if part.get('bill_line_id'):seen_application_lines.add(part.get('bill_line_id'))
                    if not refs_match(part.get('references') or {},line.get('references') or {}):issues.append('预付款核销归属与应付发票行不一致')
                    key=(bill['id'],line['id']);effects[key]+=value;effect_dates[key].append(data.get('posting_date',''))
            if slice_total!=decimal(data.get('total','0')):issues.append('预付款核销总额与明细切片合计不一致')
            totals['purchase_advance_apply']=money(decimal(totals['purchase_advance_apply'])+decimal(data.get('total','0')))
            if selected(data):records.append({'kind':'purchase_advance_apply','id':row['id'],'code':data.get('code',''),'posting_date':data.get('posting_date',''),
                'direction':'apply','amount':money(decimal(data.get('total','0'))),'supplier_id':data.get('supplier_id'),
                'advance_version':data.get('advance_version'),'bill_version':data.get('bill_version'),
                'supplier_reference':deepcopy((data.get('references') or {}).get('supplier') or {}),'bank_reference':data.get('bank_reference',''),'bank_account':data.get('bank_account',''),
                'journal_id':data.get('journal_id'),'journal_source_version':journal_source_version(row),'problems':issues,'basis':'按已记账预付款核销、原预付款版本、应付发票版本、应付发票明细和总账来源重建；核销不生成银行付款。'})
            if issues:problems_by_key[('purchase_advance_apply',row['id'])].extend(issues)

        # Compare the retained bill paid_lines against every posted payment,
        # advance application and advance refund up to the cutoff.
        for bill in bills.values():
            bd=bill['data'];bill_issues=[]
            for line in bd.get('lines',[]):
                key=(bill['id'],line['id']);stored=decimal((bd.get('paid_lines') or {}).get(line['id'],'0'),signed=True);expected=effects[key]
                if stored!=expected:bill_issues.append(line['id']+' 已结算金额与付款/预付核销历史不一致')
                credit=bd.get('credited_lines',{}).get(line['id'],{});limit=decimal(line.get('net','0'))+decimal(line.get('tax','0'))-decimal(credit.get('net','0'))-decimal(credit.get('tax','0'))-decimal((bd.get('settlement_lines') or {}).get(line['id'],'0'),signed=True)
                if stored<ZERO or stored>limit:bill_issues.append(line['id']+' 已结算金额超出应付明细可结算范围')
            if bill_issues:
                activity=[bd.get('posting_date','')]+[when for line in bd.get('lines',[]) for when in effect_dates.get((bill['id'],line.get('id')),[])]
                if any(date_from<=when<=date_to for when in activity if when) and (not filters or scoped(bd)):
                    records.append({'kind':'bill_settlement_state','id':bill['id'],'code':bd.get('code',''),'posting_date':bd.get('posting_date',''),
                        'direction':'state','amount':bd.get('totals',{}).get('total','0.00'),'supplier_id':(bd.get('references',{}).get('supplier') or {}).get('id'),
                        'journal_id':bd.get('journal_id'),'journal_source_version':journal_source_version(bill),'problems':bill_issues,'basis':'按应付发票保存的已结算行、付款/退款、预付款核销和核销抵减重建；不自动修正历史应付或付款。'})

        for key,issues in problems_by_key.items():
            for item in records:
                if item['kind']==key[0] and item['id']==key[1]:item['problems']=sorted(set(item['problems']+issues))
        return {'items':records,'problem_count':sum(bool(x.get('problems')) for x in records),
            'date_from':date_from,'date_to':date_to,'totals':totals,
            'basis':'只读核对采购付款、供应商退款、采购预付款、预付款核销与应付发票行的方向、归属、金额、银行凭据、原付款关系、原资金关联和总账来源；异常只进入工作台、报告与期末来源，不新增资金、不修复历史。'}

    def purchase_reversal_integrity_at(self,date_from,date_to,filters=None):
        """Audit purchase-side cancellations against retained void requests and reversal journals."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        kinds=('order','receipt','bill','payment','return','stock_document','purchase_advance','purchase_advance_apply')

        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(line.get('references') or {} for line in data.get('lines',[]))
            groups.extend(part.get('references') or {} for allocation in data.get('allocations',[]) for part in allocation.get('slices',[]))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value) for group in groups)

        def source_date(data):return data.get('posting_date') or data.get('order_date') or data.get('effective_on','')
        def journal_source_version(journal_id):
            if not journal_id:return None
            try:return self.get(journal_id,'journal')['data'].get('source_version')
            except (Conflict,Missing,TypeError,KeyError,ValueError):return None
        def journal_reversal_problems(row,reversal,request):
            original_id=row['data'].get('journal_id')
            if not original_id:return []
            try:
                original=self.get(original_id,'journal');od=original['data'];rd=reversal['data']
                def signatures(entries,reverse=False):
                    result=[]
                    for entry in entries:
                        debit=decimal(entry.get('debit','0'));credit=decimal(entry.get('credit','0'))
                        if reverse:debit,credit=credit,debit
                        result.append((entry.get('account'),money(debit),money(credit),encoded(entry.get('dimensions',{}))))
                    return sorted(result)
                reversal_debit=sum((decimal(entry.get('debit','0')) for entry in rd.get('entries',[])),ZERO)
                reversal_credit=sum((decimal(entry.get('credit','0')) for entry in rd.get('entries',[])),ZERO)
                if reversal_debit!=reversal_credit:
                    return ['冲销凭证借贷合计不平']
                if signatures(od.get('entries',[]),reverse=True)!=signatures(rd.get('entries',[])):
                    return ['冲销凭证分录不是原总账凭证的逐行借贷反转']
                problems=[]
                original_version=od.get('source_version')
                if original_version is None:
                    problems.append('原总账凭证缺少业务来源版本')
                elif type(original_version) is not int or original_version<1 or original_version>row['version']:
                    problems.append('原总账凭证保存的业务来源版本无效或高于当前原单')
                reversal_version=rd.get('source_version')
                if reversal_version is None:
                    problems.append('冲销凭证缺少冲销申请来源版本')
                elif type(reversal_version) is not int or reversal_version<1 or reversal_version>request['version']:
                    problems.append('冲销凭证保存的冲销申请来源版本无效或高于当前申请')
                return problems
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                return ['冲销凭证原凭证分录不存在或不可重建']
            return []
        def stock_reversal_problems(row,request):
            if row['kind'] not in {'receipt','return','stock_document'}:return []
            original=[x for x in self.rows('stock_move') if x['data'].get('source_id')==row['id']]
            reversal=[x for x in self.rows('stock_move') if x['data'].get('source_id')==request['id'] and x['data'].get('operation')=='reversal']
            issues=[]
            if original and len(reversal)!=len(original):issues.append('库存反向流水数量与原库存流水数量不一致')
            if not original:issues.append('已冲销库存原单缺少原库存流水')
            if original:
                expected=sorted((x['data'].get('item_id'),x['data'].get('warehouse_id'),x['data'].get('lot_id'),quantity(-decimal(x['data'].get('quantity','0'),scale=UNIT,signed=True)),money(-decimal(x['data'].get('value','0'),signed=True))) for x in original)
                actual=sorted((x['data'].get('item_id'),x['data'].get('warehouse_id'),x['data'].get('lot_id'),x['data'].get('quantity'),x['data'].get('value')) for x in reversal)
                if expected!=actual:issues.append('库存反向流水未逐行反转原数量和金额')
            for move in reversal:
                md=move['data']
                if md.get('source_kind') not in {None,PREFIX+'void_request'}:issues.append('库存反向流水来源类型不是冲销申请')
                if md.get('source_code')!=request['data'].get('code'):issues.append('库存反向流水来源编号与冲销申请不一致')
                if md.get('source_version') is not None and (
                        type(md['source_version']) is not int or md['source_version']<1
                        or md['source_version']>request['version']):
                    issues.append('库存反向流水来源版本缺失或高于冲销申请')
            return sorted(set(issues))
        result=[];problem_count=0
        for kind in kinds:
            for row in self.rows(kind):
                data=row['data'];original_date=source_date(data);void_id=data.get('void_request_id');void_date=''
                try:
                    void_date=self.get(void_id,'void_request')['data'].get('posting_date','') if void_id else ''
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    void_date=''
                activity=[original_date,void_date]
                if not any(date_from<=when<=date_to for when in activity if when) or not scoped(data):continue
                issues=[];request=None;reversal=None
                if data.get('status')=='cancelled':
                    if not void_id:
                        issues.append('已冲销采购单据缺少冲销申请')
                    else:
                        try:
                            request=self.get(void_id,'void_request');qd=request['data']
                            if qd.get('status')!='approved':issues.append('冲销申请不是已批准状态')
                            if qd.get('target_id')!=row['id'] or qd.get('target_kind')!=kind:
                                issues.append('冲销申请目标原单不一致')
                            if qd.get('target_code')!=data.get('code'):
                                issues.append('冲销申请保存的原单编号不一致')
                            if qd.get('target_version') is None or qd.get('target_version')>=row['version']:
                                issues.append('冲销申请目标版本未落在原单更正前版本')
                            if original_date and qd.get('posting_date','')<original_date:
                                issues.append('冲销日期早于原单发生或记账日期')
                            reversal_id=data.get('reversal_journal_id') or qd.get('reversal_journal_id')
                            if data.get('journal_id'):
                                if not reversal_id:issues.append('原单有总账凭证但缺少冲销凭证')
                                else:
                                    try:
                                        reversal=self.get(reversal_id,'journal');rd=reversal['data']
                                        if rd.get('status')!='posted':issues.append('冲销凭证不是已记账状态')
                                        if rd.get('reverses_id')!=data.get('journal_id'):issues.append('冲销凭证未指向原总账凭证')
                                        if rd.get('source_kind')!='erp_business_void_request' or rd.get('source_id')!=void_id:
                                            issues.append('冲销凭证来源不是当前冲销申请')
                                        if rd.get('source_code')!=qd.get('code'):
                                            issues.append('冲销凭证来源编号与冲销申请不一致')
                                        if qd.get('posting_date') and rd.get('posting_date')!=qd.get('posting_date'):
                                            issues.append('冲销凭证日期与冲销申请日期不一致')
                                        if original_date and rd.get('posting_date','')<original_date:issues.append('冲销凭证日期早于原凭证日期')
                                        issues.extend(journal_reversal_problems(row,reversal,request))
                                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                                        issues.append('冲销凭证不存在或不可读')
                            elif reversal_id:
                                issues.append('无金额原单不应保存冲销凭证')
                            issues.extend(stock_reversal_problems(row,request))
                        except (Conflict,Missing,TypeError,KeyError,ValueError):
                            issues.append('冲销申请不存在或不可读')
                elif void_id:
                    issues.append('有效采购单据不应已经写入冲销申请关联')
                if data.get('status')=='cancelled' and data.get('journal_id'):
                    try:
                        journal=self.get(data['journal_id'],'journal');jd=journal['data']
                        if jd.get('status')!='reversed' or jd.get('reversed_by')!=data.get('reversal_journal_id'):
                            issues.append('原总账凭证未标记为已由当前冲销凭证冲销')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):
                        issues.append('原总账凭证不存在或不可读')
                if issues:problem_count+=1
                result.append({'kind':kind,'id':row['id'],'code':data.get('code',''),'status':data.get('status',''),
                    'posting_date':original_date,'void_request_id':void_id,'void_posting_date':void_date,
                    'cross_period':bool(original_date and void_date and ((date_from<=original_date<=date_to)!=(date_from<=void_date<=date_to))),
                    'journal_id':data.get('journal_id'),'journal_source_version':journal_source_version(data.get('journal_id')),
                    'reversal_journal_id':data.get('reversal_journal_id') or (request or {}).get('data',{}).get('reversal_journal_id'),
                    'reversal_journal_source_version':journal_source_version(data.get('reversal_journal_id') or (request or {}).get('data',{}).get('reversal_journal_id')),
                    'problems':sorted(set(issues)),'basis':'按保留采购原单、冲销申请、原总账凭证和反向凭证核对目标、版本、状态与日期；不自动补冲销、不覆盖原记录或历史报告。'})
        return {'items':result,'problem_count':problem_count,'cross_period_count':sum(bool(x.get('cross_period')) for x in result),'date_from':date_from,'date_to':date_to,
            'basis':'采购收货、应付、付款/退款、预付款、库存及订单冲销只读审计；已冲销单据必须能回到已批准的冲销申请和匹配反向凭证，原审批与历史仍独立保留。'}

    def purchase_change_integrity_at(self,date_from,date_to,filters=None):
        """Audit approved purchase-order changes against immutable order snapshots and quotations."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}]
            groups.extend(line.get('references') or {} for line in data.get('lines',[]))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value) for group in groups)
        result=[];problem_count=0
        for row in self.rows('order_change'):
            data=row['data'];when=data.get('effective_on','')
            if data.get('status') not in {'approved','cancelled'} or not date_from<=when<=date_to or not scoped(data):continue
            issues=[];order=None
            try:order=self.get(data.get('order_id'),'order')
            except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('订单变更原订单不存在或不可读')
            snapshot=data.get('order_snapshot') or {}
            if not snapshot or snapshot.get('id')!=data.get('order_id') or snapshot.get('kind')!='erp_business_order':
                issues.append('订单变更缺少完整的原订单快照')
            if type(data.get('source_version')) is not int:issues.append('订单变更缺少申请时原订单版本')
            elif snapshot.get('version')!=data.get('source_version'):issues.append('订单变更原订单快照版本与申请版本不一致')
            if data.get('status')=='approved':
                if not data.get('approval'):issues.append('订单变更缺少独立审批记录')
                approval=(data.get('approval') or {}).get('username');creator=(data.get('created_by') or {}).get('username');submitter=(data.get('submitted_by') or {}).get('username')
                if approval and approval in {creator,submitter}:issues.append('订单变更审批人与经办人相同')
                if type(data.get('result_order_version')) is not int:issues.append('订单变更缺少生效后订单版本')
                if data.get('new_quotation_id'):
                    try:
                        quote=self.get(data['new_quotation_id'],'quotation');qd=quote['data']
                        if qd.get('status')!='approved':issues.append('订单变更新报价不是已审批状态')
                        if data.get('new_quotation_version')!=quote['version']:issues.append('订单变更新报价版本不一致')
                        if data.get('new_quotation_basis') and sha256(encoded(qd).encode()).hexdigest()!=data['new_quotation_basis']:
                            issues.append('订单变更新报价依据校验不一致')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('订单变更新报价不存在或不可读')
                if order is not None:
                    if order['data'].get('last_change_id')==row['id']:
                        try:
                            if data.get('result_terms_basis') and self.purchase_terms_basis(order)!=data['result_terms_basis']:
                                issues.append('当前订单条款与变更生效依据不一致')
                        except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('当前订单条款无法重建')
                    elif not any(x['data'].get('prior_change_id')==row['id'] and x['data'].get('status')=='approved' for x in self.rows('order_change')):
                        issues.append('已批准订单变更未接入当前订单或后续变更链')
            elif not data.get('void_request_id'):
                issues.append('已冲销订单变更缺少冲销申请')
            if issues:problem_count+=1
            order_date=''
            if order:
                order_date=order['data'].get('posting_date') or order['data'].get('order_date','')
            result.append({'id':row['id'],'code':data.get('code',''),'status':data.get('status',''),'effective_on':when,
                'order_id':data.get('order_id'),'order_code':data.get('order_code',''),'source_version':data.get('source_version'),
                'result_order_version':data.get('result_order_version'),'new_quotation_id':data.get('new_quotation_id'),
                'cross_period':bool(order_date and when and ((date_from<=order_date<=date_to)!=(date_from<=when<=date_to))),
                'problems':sorted(set(issues)),'basis':'按采购订单变更原快照、申请/生效版本、审批人、新报价和后续变更链核对；不改写订单、变更原件或历史报告。'})
        return {'items':result,'problem_count':problem_count,'cross_period_count':sum(bool(x.get('cross_period')) for x in result),'date_from':date_from,'date_to':date_to,
            'basis':'采购订单变更只读审计覆盖原订单快照、审批版本、已生效条款、新报价和连续变更关系；异常只进入采购链和期末来源，不自动重放或撤回变更。'}

    def purchase_settlement_integrity_at(self,date_from,date_to,filters=None):
        """Audit non-cash settlement adjustments applied to posted AP invoices."""
        self.require('ADMIN','OPERATOR','REVIEWER')
        date_from,date_to=day(date_from),day(date_to)
        if date_from>date_to:
            raise Conflict('开始日期不能晚于结束日期，请重新选择。')
        bills={row['id']:row for row in self.rows('bill',status='posted') if row['data'].get('posting_date','')<=date_to}
        accounts={row['data'].get('code'):row['data'].get('purpose') for row in self.rows('account')}
        rows=[row for row in self.rows('settlement_adjustment') if row['data'].get('target_kind')=='bill'
              and row['data'].get('posting_date','')<=date_to and row['data'].get('status') in {'posted','cancelled','approved'}]
        def scoped(data):
            if not filters:return True
            groups=[data.get('references') or {}];groups.extend(line.get('references') or {} for line in data.get('lines',[]))
            return any(all((group.get(key) or {}).get('id')==value for key,value in filters.items() if value) for group in groups)
        result=[];problem_count=0;totals={'reduce_due':'0.00','waive_refund':'0.00'}
        by_target=defaultdict(list)
        for row in rows:by_target[row['data'].get('target_id')].append(row)
        for row in rows:
            data=row['data'];when=data.get('posting_date','')
            if not date_from<=when<=date_to or not scoped(data):continue
            issues=[];bill=bills.get(data.get('target_id'))
            if bill is None:issues.append('结算差额原应付发票不存在或不在截止范围')
            elif data.get('target_code') and data.get('target_code')!=bill['data'].get('code'):
                issues.append('结算差额保存的原应付编号与当前原单不一致')
            if bill is not None:
                target_version=data.get('target_version')
                if type(target_version) is not int or not self.bill_version_matches(bill,target_version):
                    issues.append('结算差额保存的应付发票版本与当前原单不一致')
                facts={k:deepcopy(bill['data'].get(k)) for k in ('code','posting_date','references','lines','totals','total','customer','native_basis','direction')}
                if data.get('target_basis')!=sha256(encoded(facts).encode()).hexdigest():
                    issues.append('结算差额保存的应付发票来源指纹与当前原单不一致')
                if any((data.get('references',{}).get(key) or {}).get('id')!=(bill['data'].get('references',{}).get(key) or {}).get('id') for key in DIMENSIONS):
                    issues.append('结算差额归属与应付发票来源归属不一致')
            if data.get('status')=='approved':issues.append('结算差额仍停留在已批准未记账状态')
            if data.get('confirmed_non_cash') is not True:issues.append('结算差额未确认非现金依据')
            if data.get('direction') not in {'reduce_due','waive_refund'}:issues.append('结算差额方向不受支持')
            if not data.get('reference'):issues.append('结算差额缺少协议或核对编号')
            if not data.get('difference_account') or accounts.get(data.get('difference_account')) not in {'settlement_gain','settlement_loss'}:
                issues.append('结算差额科目不存在或用途不正确')
            journal_id=data.get('journal_id');journal_source_version=None
            if data.get('status')=='posted':
                if not journal_id:issues.append('已记账结算差额缺少总账凭证')
                else:
                    try:
                        journal=self.get(journal_id,'journal');jd=journal['data'];journal_source_version=jd.get('source_version')
                        if jd.get('status')!='posted' or jd.get('source_id')!=row['id'] or jd.get('source_kind')!=row['kind']:
                            issues.append('结算差额与总账凭证来源不一致')
                        if jd.get('source_code')!=data.get('code'):
                            issues.append('结算差额总账凭证来源编号与原单不一致')
                        if jd.get('source_version') is not None and (
                                type(jd['source_version']) is not int or jd['source_version']<1
                                or jd['source_version']>row['version']):
                            issues.append('结算差额总账凭证来源版本缺失或高于当前差额单')
                        if jd.get('posting_date')!=data.get('posting_date'):
                            issues.append('结算差额总账凭证日期与原单不一致')
                        expected=decimal(data.get('total','0'));control_debit=(data.get('domain')=='payable')==(data.get('direction')=='reduce_due')
                        entries=jd.get('entries',[])
                        if sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)!=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO):
                            issues.append('结算差额总账凭证借贷合计不平')
                        payable_debit=sum((decimal(entry.get('debit','0')) for entry in entries if accounts.get(entry.get('account'))=='payable'),ZERO)
                        payable_credit=sum((decimal(entry.get('credit','0')) for entry in entries if accounts.get(entry.get('account'))=='payable'),ZERO)
                        difference_purpose=accounts.get(data.get('difference_account'))
                        difference_debit=sum((decimal(entry.get('debit','0')) for entry in entries if entry.get('account')==data.get('difference_account')),ZERO)
                        difference_credit=sum((decimal(entry.get('credit','0')) for entry in entries if entry.get('account')==data.get('difference_account')),ZERO)
                        if (payable_debit!=expected if control_debit else payable_credit!=expected) or (payable_credit!=ZERO if control_debit else payable_debit!=ZERO):
                            issues.append('结算差额应付控制科目借贷方向或金额不一致')
                        if difference_purpose not in {'settlement_gain','settlement_loss'} or (difference_credit!=expected if control_debit else difference_debit!=expected) or (difference_debit!=ZERO if control_debit else difference_credit!=ZERO):
                            issues.append('结算差额差额科目借贷方向或金额不一致')
                    except (Conflict,Missing,TypeError,KeyError,ValueError):issues.append('结算差额总账凭证不存在或不可读')
            if bill is not None:
                lines={line['id']:line for line in bill['data'].get('lines',[])};seen=set();amount=ZERO
                for part in data.get('lines',[]):
                    source_id=part.get('source_line_id');value=decimal(part.get('amount','0'));amount+=value
                    if source_id in seen:issues.append('结算差额重复引用同一应付明细');continue
                    seen.add(source_id);line=lines.get(source_id)
                    if line is None:issues.append('结算差额引用的应付明细不存在');continue
                    if value<=ZERO:issues.append('结算差额明细金额必须为正数')
                    if not all((part.get('references',{}).get(key) or {}).get('id')==(line.get('references',{}).get(key) or {}).get('id') for key in DIMENSIONS):
                        issues.append('结算差额明细归属与应付明细不一致')
                    credit=bill['data'].get('credited_lines',{}).get(source_id,{})
                    due=decimal(line.get('net','0'))+decimal(line.get('tax','0'))-decimal(credit.get('net','0'))-decimal(credit.get('tax','0'))-decimal(bill['data'].get('paid_lines',{}).get(source_id,'0'))
                    if data.get('direction')=='reduce_due' and value>max(due,ZERO):issues.append('结算减免超过应付明细未结余额')
                if amount!=decimal(data.get('total','0')):issues.append('结算差额总额与明细合计不一致')
                active=defaultdict(lambda:ZERO)
                for old in by_target.get(bill['id'],[]):
                    if old['data'].get('status') not in {'posted','cancelled'} or not self.active_at(old,date_to):continue
                    sign=1 if old['data'].get('direction')=='reduce_due' else -1
                    for part in old['data'].get('lines',[]):active[part.get('source_line_id')]+=sign*decimal(part.get('amount','0'))
                saved=bill['data'].get('settlement_lines',{})
                for line_id,value in active.items():
                    if decimal(saved.get(line_id,'0'),signed=True)!=value:issues.append('应付发票保存的结算余额与有效差额历史不一致')
            if data.get('direction') in totals:totals[data['direction']]=money(decimal(totals[data['direction']])+decimal(data.get('total','0')))
            if issues:problem_count+=1
            result.append({'id':row['id'],'code':data.get('code',''),'target_id':data.get('target_id'),'target_code':data.get('target_code',''),
                'status':data.get('status',''),'posting_date':when,'direction':data.get('direction',''),'amount':money(decimal(data.get('total','0'))),
                'reference':data.get('reference',''),'journal_id':journal_id,
                'journal_source_version':journal_source_version,
                'problems':sorted(set(issues)),
                'basis':'按非现金结算差额、应付发票明细、退货/付款余额、保存的结算行和总账来源重建；不修改原发票金额、税额、资金或历史报告。'})
        return {'items':result,'problem_count':problem_count,'date_from':date_from,'date_to':date_to,'totals':totals,
            'basis':'只读核对应付发票的结算抹零、协议减免和其他非现金差额；明细、方向、累计余额和总账凭证必须保持一致，异常只进入采购链与期末来源。'}

    def receipt_basis(self,receipt_id,posting_date):
        self.require("ADMIN","OPERATOR","REVIEWER")
        receipt=self.get(receipt_id,"receipt")
        posting_date=day(posting_date)
        if receipt["data"]["status"]!="posted":
            raise Conflict("请先选择有效的收货入库记录。")
        returns=[r for r in self.rows("return") if r["data"]["status"] in {"pending","posted"}]
        bills=[r for r in self.rows("bill") if r["data"]["status"]=="posted"]
        billable=[];options=[]
        for line in receipt["data"]["lines"]:
            returned=[x for r in returns for x in r["data"]["lines"]
                      if x["receipt_id"]==receipt["id"] and x["receipt_line_id"]==line["id"]]
            used=sum((decimal(x["quantity"],scale=UNIT) for x in returned if not x.get("bill_id")),ZERO)
            occupied=self.bill_occupancy(receipt["id"],line["id"])
            unbilled=max(decimal(line["quantity"],scale=UNIT)-used-occupied["gross_quantity"],ZERO)
            if unbilled>0:
                billable.append({**deepcopy(line),"available_quantity":quantity(unbilled),
                                  "receipt_id":receipt["id"],"receipt_line_id":line["id"]})
            lot=receipt["id"]+":"+line["id"]
            physical=decimal(self.stock_balance(line["item_id"],line["warehouse_id"],lot,as_of=posting_date)["quantity"],scale=UNIT)
            pending,_=self.reserved_stock(line["item_id"],line["warehouse_id"],lot)
            physical=max(physical-pending,ZERO)
            if unbilled>0 and physical>0:
                options.append({"receipt_id":receipt["id"],"receipt_line_id":line["id"],"bill_id":None,
                    "bill_code":"未开票部分","item_name":line["item_name"],"unit":line["unit"],
                    "available_quantity":quantity(min(unbilled,physical))})
            for bill in bills:
                for candidate in bill["data"]["lines"]:
                    if candidate["receipt_id"]!=receipt["id"] or candidate["receipt_line_id"]!=line["id"]:
                        continue
                    credited=bill["data"].get("credited_lines",{}).get(candidate["id"],{})
                    reserved=sum((decimal(x["quantity"],scale=UNIT) for r in returns if r["data"]["status"]=="pending"
                        for x in r["data"]["lines"] if x.get("bill_id")==bill["id"]
                        and x.get("bill_line_id")==candidate["id"]),ZERO)
                    remaining=decimal(candidate["quantity"],scale=UNIT)-decimal(credited.get("quantity","0"),scale=UNIT)-reserved
                    if remaining>0 and physical>0:
                        options.append({"receipt_id":receipt["id"],"receipt_line_id":line["id"],"bill_id":bill["id"],
                            "bill_code":bill["data"]["code"],"item_name":line["item_name"],"unit":line["unit"],
                            "available_quantity":quantity(min(remaining,physical))})
        return {"receipt":receipt,"billable_lines":billable,"return_options":options}


    def selectors(self):
        masters={k:[] for k in DIMENSIONS}
        historical={k:[] for k in DIMENSIONS}
        for raw in self.db.execute("SELECT * FROM records WHERE kind='erp_object'"):
            row=self.store.row(raw);d=row["data"]
            if d.get("object_type") in historical:
                item={"id":row["id"],"code":d["code"],"name":d["name"],
                    "version":row["version"],"status":"deleted" if d.get("deleted") else d.get("status","inactive")}
                if d.get('object_type')=='supplier':item['supplier_profile']=self.supplier_profile(d.get('supplier_profile') or {})
                historical[d["object_type"]].append(item)
            if d.get("object_type") in masters and d.get("status")=="active" and not d.get("deleted"):
                item={"id":row["id"],"code":d["code"],"name":d["name"],"version":row["version"]}
                if d.get('object_type')=='supplier':item['supplier_profile']=self.supplier_profile(d.get('supplier_profile') or {})
                masters[d["object_type"]].append(item)
        return {"masters":masters,"historical_masters":historical,"items":self.rows("item",status="active"),
                'account_purposes':[{'purpose':purpose,'name':name,'category':category,'default_code':code} for code,name,category,purpose in DEFAULT_ACCOUNTS+OPTIONAL_ACCOUNTS] if self.roles & STAFF else [],
                "customers":[{'id':r['id'],'kind':r['kind'],'version':r['version'],
                    'data':{k:r['data'][k] for k in ('code','name','status')}} for r in self.rows('customer',status='active')],
                "warehouses":self.rows("warehouse",status="active"),
                "accounts":self.rows("account",status="active") if self.roles & STAFF else [],
                "book":self.rows("book"),"roles":sorted(self.roles),
                'actor_username':self.username,
                "periods":self.rows("period") if self.roles & STAFF else []}

    def summary(self,date_from,date_to,filters=None):
        self.require("ADMIN","OPERATOR","REVIEWER")
        date_from,date_to=day(date_from),day(date_to)
        trial=self.trial_balance(date_from,date_to,filters=filters)
        voucher_gl=self.voucher_gl_integrity_at(date_from,date_to,filters)
        inventory_valuation=self.inventory_valuation_integrity_at(date_from,date_to,filters)
        stock_correction_integrity=self.stock_correction_integrity_at(date_from,date_to,filters)
        bills=self.payable_at(date_to,filters)
        bill_evidence=self.bill_evidence_at(date_to,filters)
        stock=self.inventory_at(date_to,filters)
        grni=self.grni_reconciliation_at(date_to,filters)
        input_tax=self.input_tax_reconciliation_at(date_to,filters)
        output_tax=self.output_tax_reconciliation_at(date_to,filters)
        native_inventory=self.native_inventory_at(date_to,filters)
        native_purchases=self.native_purchase_at(date_from,date_to,filters)
        native_inventory_adjustments=self.native_inventory_adjustments_at(date_to)
        assets=self.assets_at(date_to,filters)
        asset_inventories=self.asset_inventories_at(date_to,filters)
        repair_costs=self.asset_repair_costs_at(date_to,filters)
        repair_accruals=self.asset_repair_expenses_at(date_to,filters)
        expenses=self.expenses_at(date_to,filters)
        receivables=self.receivables_at(date_to,filters)
        payroll=self.payroll_at(date_to,filters)
        employee_advances=self.employee_advance_positions(date_to,filters)
        employee_advance_unmapped=self.employee_advance_unmapped(date_to)
        employee_advance_legacy_adoptions=self.legacy_adoptions(date_to)
        employee_advance_chain=self.employee_advance_chain_at(date_from,date_to,filters)
        employee_advance_source_integrity=self.employee_advance_source_integrity_at(date_from,date_to,filters)
        financial_close_integrity=self.financial_close_integrity_at(date_from,date_to,filters)
        payroll_receipt_audit=self.payroll_receipt_audit_at(date_from,date_to,filters)
        supplier_refund_audit=self.supplier_refund_audit_at(date_from,date_to,filters)
        purchase_payment_integrity=self.purchase_payment_integrity_at(date_from,date_to,filters)
        purchase_reversal_integrity=self.purchase_reversal_integrity_at(date_from,date_to,filters)
        purchase_change_integrity=self.purchase_change_integrity_at(date_from,date_to,filters)
        purchase_settlement_integrity=self.purchase_settlement_integrity_at(date_from,date_to,filters)
        purchase_reversal_cross_period=sum(bool(x.get('cross_period')) for x in purchase_reversal_integrity.get('items',[]))
        purchase_change_cross_period=sum(bool(x.get('cross_period')) for x in purchase_change_integrity.get('items',[]))
        services=self.services_at(date_to,filters)
        service_advances=self.service_advances_at(date_to,filters)
        purchase_advances=self.purchase_advances_at(date_to,filters)
        sale_advances=self.sale_advances_at(date_to,filters)
        bank_reconciliation=self.bank_reconciliation_summary(date_from,date_to)
        cash_link_audit=self.cash_link_audit_at(date_from,date_to)
        purchase_chain=self.purchase_chain_at(date_from,date_to,filters)
        purchase_source_integrity=self.purchase_source_integrity_at(date_from,date_to,filters)
        purchase_chain_items=purchase_chain.get('items',[]) if isinstance(purchase_chain.get('items'),list) else []
        purchase_date_order_problem_count=sum(len(item.get('date_order_problems',[])) for item in purchase_chain_items if isinstance(item,dict))
        purchase_supplier_problem_count=sum(len(item.get('supplier_problems',[])) for item in purchase_chain_items if isinstance(item,dict))
        purchase_budget_problem_count=sum(1 for item in purchase_chain_items if isinstance(item,dict) and item.get('budget_decision') in {'blocked','error'})
        sales_chain=self.sales_chain_at(date_from,date_to,filters)
        sales_source_integrity=self.sales_source_integrity_at(date_from,date_to,filters)
        sales_reversal_integrity=self.sales_reversal_integrity_at(date_from,date_to,filters)
        finance_reversal_integrity=self.finance_reversal_integrity_at(date_from,date_to,filters)
        expense_chain=self.expense_chain_at(date_from,date_to,filters)
        expense_source_integrity=self.expense_source_integrity_at(date_from,date_to,filters)
        asset_chain=self.asset_chain_at(date_from,date_to,filters)
        asset_source_integrity=self.asset_source_integrity_at(date_from,date_to,filters)
        payroll_chain=self.payroll_chain_at(date_from,date_to,filters)
        service_chain=self.service_chain_at(date_from,date_to,filters)
        service_source_integrity=self.service_source_integrity_at(date_from,date_to,filters)
        budget_control=self.budget_control_at(date_from,date_to,filters)
        supplier_settlement=self.supplier_settlement_at(date_from,date_to,filters)
        stock_sources,stock_movements=self.stock_trace_at(date_from,date_to,filters)
        outstanding=sum((decimal(x["outstanding"]) for x in bills),ZERO)+sum((decimal(x['outstanding']) for x in services if x['direction']=='payable'),ZERO)
        refunds=sum((decimal(x["refund_due"]) for x in bills),ZERO)+sum((decimal(x['refund_due']) for x in services if x['direction']=='payable'),ZERO)
        stock_value=sum((decimal(x["value"]) for x in stock),ZERO)
        codes=self.settings()["data"]["accounts"] if self.rows("book") else {}
        balance={x["account"]:decimal(x["closing"],signed=True) for x in trial["accounts"]}
        account_purposes={r["data"]["code"]:r["data"]["purpose"] for r in self.rows("account")}
        payable_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=="payable"),ZERO)
        stock_control=sum((v for code,v in balance.items() if account_purposes.get(code)=="inventory"),ZERO)
        grni_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=="grni"),ZERO)
        input_tax_control=sum((v for code,v in balance.items() if account_purposes.get(code)=="input_tax"),ZERO)
        output_tax_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=="output_tax"),ZERO)
        asset_cost=sum((decimal(x["in_service_cost"]) for x in assets),ZERO)
        accumulated=sum((decimal(x["in_service_depreciation"]) for x in assets),ZERO)
        asset_control=sum((v for code,v in balance.items() if account_purposes.get(code)=="fixed_asset"),ZERO)
        depreciation_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=="depreciation"),ZERO)
        expense_due=sum((decimal(x["outstanding"]) for x in expenses),ZERO)
        expense_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=="expense_payable"),ZERO)
        receivable_net=sum((decimal(x['balance'],signed=True) for x in receivables),ZERO)+sum((decimal(x['balance'],signed=True) for x in services if x['direction']=='receivable'),ZERO)
        receivable_control=sum((v for code,v in balance.items() if account_purposes.get(code)=='receivable'),ZERO)
        payroll_due=sum((decimal(x['salary_outstanding']) for x in payroll),ZERO)
        payroll_withheld=sum((decimal(x['withheld_outstanding']) for x in payroll),ZERO)
        payroll_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=='payroll_payable'),ZERO)
        withheld_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=='payroll_deductions'),ZERO)
        employee_advance_due=sum((decimal(x['book_balance']) for x in employee_advances),ZERO)
        employee_advance_control=sum((v for code,v in balance.items() if account_purposes.get(code)=='employee_advance_receivable'),ZERO)
        employee_advance_application_problems=sum(bool(x.get('problems')) for x in employee_advance_source_integrity.get('items',[]) if x.get('kind')=='application')
        payroll_other=sum((decimal(x['other_outstanding']) for x in payroll),ZERO)
        other_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=='payroll_other_deductions'),ZERO)
        advance_due=sum((decimal(x['advance']) for x in service_advances if x['direction']=='payable'),ZERO)
        purchase_advance_due=sum((decimal(x['unused']) for x in purchase_advances),ZERO)
        purchase_advance_refund_total=sum((decimal(x.get('refund_total','0.00')) for x in purchase_advances),ZERO)
        purchase_advance_application_total=sum((decimal(x.get('application_total','0.00')) for x in purchase_advances),ZERO)
        # Posted repair accruals are already represented in the ERP cost roots;
        # expose only the native amount still lacking an effective ERP accrual.
        repair_cost_pending=sum((decimal(x.get('unlinked_cost',x['cost'])) for x in repair_costs),ZERO)
        repair_accrued=sum((decimal(x['amount']) for x in repair_accruals if x['status']=='posted'),ZERO)
        repair_outstanding=sum((decimal(x.get('outstanding','0.00')) for x in repair_accruals if x['status']=='posted'),ZERO)
        customer_advance_due=sum((decimal(x['advance']) for x in service_advances if x['direction']=='receivable'),ZERO)+sum((decimal(x['unused']) for x in sale_advances),ZERO)
        advance_control=sum((v for code,v in balance.items() if account_purposes.get(code)=='advance'),ZERO)
        customer_advance_control=-sum((v for code,v in balance.items() if account_purposes.get(code)=='customer_advance'),ZERO)
        return {"date_from":date_from,"date_to":date_to,"company_name":self.settings()["data"]["company_name"],"trial_balance":trial,"payables":bills,"supplier_settlement":supplier_settlement,"stock":stock,'grni_reconciliation':grni,'input_tax_reconciliation':input_tax,'output_tax_reconciliation':output_tax,'native_inventory':native_inventory,'native_purchases':native_purchases,"assets":assets,'asset_inventories':asset_inventories,'repair_costs':repair_costs,'repair_accruals':repair_accruals,"expenses":expenses,'receivables':receivables,
            'stock_source_ids':stock_sources,'stock_movements':stock_movements,'stock_correction_integrity':stock_correction_integrity,'native_inventory_adjustments':native_inventory_adjustments,
            'budgets':self.budget_overview(date_from,date_to,filters),
            'financial_costs':self.financial_cost_view(date_from,date_to,filters),
            'financial_statements':self.financial_statements(trial,filters),
            'period_sources':self.period_source_position(date_to[:7]),
            'obligation_conclusion_records':[deepcopy(x) for x in self.rows('obligation_conclusion') if date_from<=x['data']['posting_date']<=date_to],
            'native_cash_records':self.native_cash_report_records(date_from,date_to,filters),
            'profit_closings':[{'id':x['id'],'version':x['version'],'accounting_effect':x['data'].get('accounting_effect'),**{k:x['data'][k] for k in ('code','month','posting_date','status','profit','result_account')}} for x in self.rows('profit_close') if date_from[:7]<=x['data']['month']<=date_to[:7]],
            'budget_calculated_at':timestamp(),
            'payroll':payroll,
            'employee_advances':employee_advances,
            'employee_advance_unmapped':employee_advance_unmapped,
            'employee_advance_legacy_adoptions':employee_advance_legacy_adoptions,
            'employee_advance_chain':employee_advance_chain,
             'employee_advance_source_integrity':employee_advance_source_integrity,
            'financial_close_integrity':financial_close_integrity,
            'payroll_receipt_audit':payroll_receipt_audit,
            'supplier_refund_audit':supplier_refund_audit,
            'purchase_payment_integrity':purchase_payment_integrity,
            'purchase_reversal_integrity':purchase_reversal_integrity,
            'purchase_change_integrity':purchase_change_integrity,
            'purchase_settlement_integrity':purchase_settlement_integrity,
            'services':services,
            'service_advances':service_advances,
            'purchase_advances':purchase_advances,'sale_advances':sale_advances,
            'bank_reconciliation':bank_reconciliation,
            'cash_link_audit':cash_link_audit,
            'bill_evidence':bill_evidence,
             'purchase_chain':purchase_chain,
             'purchase_source_integrity':purchase_source_integrity,
             'sales_chain':sales_chain,
             'sales_source_integrity':sales_source_integrity,
             'sales_reversal_integrity':sales_reversal_integrity,
             'finance_reversal_integrity':finance_reversal_integrity,
            'expense_chain':expense_chain,
             'expense_source_integrity':expense_source_integrity,
            'asset_chain':asset_chain,
             'asset_source_integrity':asset_source_integrity,
            'payroll_chain':payroll_chain,
            'service_chain':service_chain,
             'service_source_integrity':service_source_integrity,
            'budget_control':budget_control,
            'voucher_gl_integrity':voucher_gl,
            'inventory_valuation_integrity':inventory_valuation,
            "metrics":{"outstanding":money(outstanding),"refund_due":money(refunds),"stock_value":money(stock_value),
                "payable_control":money(payable_control),"payable_difference":money(payable_control-outstanding+refunds),
                "stock_control":money(stock_control),"stock_difference":money(stock_control-stock_value),
                "asset_cost":money(asset_cost),"asset_depreciation":money(accumulated),"asset_net":money(asset_cost-accumulated),
                "asset_cost_difference":money(asset_control-asset_cost),"asset_depreciation_difference":money(depreciation_control-accumulated),
                 "asset_inventory_batches":len(asset_inventories),
                 "asset_inventory_open":sum(x['status']=='open' for x in asset_inventories),
                 "asset_inventory_unresolved":sum(x['unresolved_count'] for x in asset_inventories),
                 "native_inventory_items":len(native_inventory.get('items',[])),
                 "native_purchase_count":len(native_purchases.get('items',[])),
                 "native_purchase_problems":native_purchases.get('problem_count',0),
                 "native_purchase_unsettled":native_purchases.get('totals',{}).get('unsettled','0.00'),
                 "native_inventory_pending_counts":native_inventory.get('pending_count',0),
                 "native_inventory_low_stock":native_inventory.get('low_stock_count',0),
                 "native_inventory_adjustment_pending":native_inventory.get('adjustment_pending_count',0),
                "stock_valuation_problems":sum(bool(x.get('problems')) for x in stock),
                "inventory_valuation_problems":inventory_valuation['problem_count'],
                "asset_repair_cost_pending":money(repair_cost_pending),"asset_repair_records":len(repair_costs),
                "asset_repair_erp_linked_records":sum(bool(x.get('erp_accrual_ids')) for x in repair_costs),
                "asset_repair_erp_pending_records":sum(bool(decimal(x.get('erp_pending_accrual_amount','0.00'))) for x in repair_costs),
                "asset_repair_erp_posted_amount":money(sum((decimal(x.get('erp_posted_accrual_amount','0.00')) for x in repair_costs),ZERO)),
                "asset_repair_erp_payment_pending":money(sum((decimal(x.get('erp_outstanding','0.00')) for x in repair_costs),ZERO)),
                "asset_repair_accrued":money(repair_accrued),
                "asset_repair_outstanding":money(repair_outstanding),
                "expense_outstanding":money(expense_due),"expense_payable_difference":money(expense_control-expense_due),
                'receivable_outstanding':money(sum((decimal(x['outstanding']) for x in receivables),ZERO)+sum((decimal(x['outstanding']) for x in services if x['direction']=='receivable'),ZERO)),
                'customer_refund_due':money(sum((decimal(x['refund_due']) for x in receivables),ZERO)+sum((decimal(x['refund_due']) for x in services if x['direction']=='receivable'),ZERO)),
                'receivable_difference':money(receivable_control-receivable_net),
                'payroll_outstanding':money(payroll_due),'payroll_withheld_outstanding':money(payroll_withheld),
                'payroll_payable_difference':money(payroll_control-payroll_due),'payroll_deductions_difference':money(withheld_control-payroll_withheld),
                'payroll_other_outstanding':money(payroll_other),'payroll_other_deductions_difference':money(other_control-payroll_other),
                'employee_advance_outstanding':money(employee_advance_due),'employee_advance_difference':money(employee_advance_control-employee_advance_due),
                'employee_advance_source_problems':sum(len(x['source_problems']) for x in employee_advances)+len(employee_advance_unmapped),
                 'employee_advance_chain_problems':employee_advance_chain['problem_count'],'employee_advance_source_integrity_problems':employee_advance_source_integrity['problem_count'],'employee_advance_application_problems':employee_advance_application_problems,
                'financial_close_problems':financial_close_integrity['problem_count'],
                'payroll_receipt_audit_problems':payroll_receipt_audit['problem_count'],
                'payroll_duplicate_reference_count':payroll_chain.get('duplicate_reference_count',0),
                'supplier_refund_audit_problems':supplier_refund_audit['problem_count'],
                'purchase_payment_integrity_problems':purchase_payment_integrity['problem_count'],
                'purchase_reversal_integrity_problems':purchase_reversal_integrity['problem_count'],
                'purchase_change_integrity_problems':purchase_change_integrity['problem_count'],
                'purchase_settlement_integrity_problems':purchase_settlement_integrity['problem_count'],
                'employee_advance_legacy_unmapped':len(employee_advance_unmapped),
                'employee_advance_legacy_adopted':len(employee_advance_legacy_adoptions),
                'service_advance':money(advance_due),'customer_advance':money(customer_advance_due),
                 'purchase_advance':money(purchase_advance_due),'purchase_advance_count':len(purchase_advances),'purchase_advance_refund_total':money(purchase_advance_refund_total),'purchase_advance_application_total':money(purchase_advance_application_total),'advance_outstanding':money(advance_due+purchase_advance_due),
                'service_advance_difference':money(advance_control-advance_due-purchase_advance_due),'customer_advance_difference':money(customer_advance_control-customer_advance_due),
                'bank_reconciliation_pending':bank_reconciliation['metrics']['pending'],
                'bank_reconciliation_unscoped':bank_reconciliation['metrics']['unscoped'],
                'bank_reconciliation_unlinked':bank_reconciliation['metrics']['unlinked'],
                'cash_link_audit_problems':cash_link_audit['problem_count'],
                 'purchase_chain_problems':purchase_chain['problem_count'],'purchase_chain_date_order_problems':purchase_date_order_problem_count,'purchase_chain_supplier_problems':purchase_supplier_problem_count,'purchase_budget_problems':purchase_budget_problem_count,'purchase_source_integrity_problems':purchase_source_integrity['problem_count'],'purchase_source_integrity_cross_period':purchase_source_integrity.get('cross_period_count',0),'purchase_reversal_cross_period':purchase_reversal_cross_period,'purchase_change_cross_period':purchase_change_cross_period,'stock_correction_integrity_problems':stock_correction_integrity['problem_count'],'sales_chain_problems':sales_chain['problem_count'],'sales_source_integrity_problems':sales_source_integrity['problem_count'],'sales_reversal_integrity_problems':sales_reversal_integrity['problem_count'],'finance_reversal_integrity_problems':finance_reversal_integrity['problem_count'],'expense_chain_problems':expense_chain['problem_count'],'expense_source_integrity_problems':expense_source_integrity['problem_count'],'asset_chain_problems':asset_chain['problem_count'],'asset_source_integrity_problems':asset_source_integrity['problem_count'],'payroll_chain_problems':payroll_chain['problem_count'],'service_chain_problems':service_chain['problem_count'],'service_source_integrity_problems':service_source_integrity['problem_count'],'employee_advance_source_integrity_problems':employee_advance_source_integrity['problem_count'],'budget_control_problems':budget_control['problem_count'],'voucher_gl_problems':voucher_gl['problem_count'],'inventory_valuation_problems':inventory_valuation['problem_count'],'supplier_settlement_suppliers':len(supplier_settlement['items']),
                 'grni_control':money(grni_control),'grni_open':grni['totals']['open_grni'],'grni_difference':money(grni_control-decimal(grni['totals']['open_grni'])),'grni_problems':grni['totals']['problem_count'],
                 'input_tax_control':money(input_tax_control),'input_tax_expected':input_tax['totals']['net_input_tax'],'input_tax_difference':money(input_tax_control-decimal(input_tax['totals']['net_input_tax'])),'input_tax_problems':input_tax['totals']['problem_count'],
                 'output_tax_control':money(output_tax_control),'output_tax_expected':output_tax['totals']['net_output_tax'],'output_tax_difference':money(output_tax_control-decimal(output_tax['totals']['net_output_tax'])),'output_tax_problems':output_tax['totals']['problem_count']},
                 "pending":{k:sum(r["data"].get("status")=="pending" for r in self.rows(k))
                 for k in ("obligation_conclusion","native_cash_journal","native_cash_link","requisition","quotation","order","order_change","bill","bill_correction","payment","return","manual_journal","stock_document","stock_correction","void_request","period_request","asset_acquisition","asset_depreciation","asset_operation","asset_disposal","asset_repair_accrual","asset_repair_payment","expense_accrual","expense_settlement","sale_quotation","sale_order","sale_advance","sale_advance_apply","sale_delivery","sale_invoice","sale_return","sale_collection","budget","budget_adjustment","profit_close","period_source_review","payroll_accrual","payroll_settlement","social_rule","social_enrollment","social_contribution","social_settlement","service_accrual","service_credit","obligation_cash","service_advance_apply","purchase_advance","purchase_advance_apply","settlement_adjustment")}}

    def report_sources(self,snapshot):
        records={}
        for kind in LABELS:
            for row in self.rows(kind):
                records[row["id"]]=row
        source_ids={r["data"]["source_id"] for r in snapshot["trial_balance"]["entries"]}
        journal_ids={r["data"]["journal_id"] for r in snapshot["trial_balance"]["entries"]}
        accumulated_ids=set(snapshot['trial_balance'].get('basis_source_ids',[]))|set(snapshot['trial_balance'].get('basis_journal_ids',[]))
        payable_ids={r["id"] for r in snapshot["payables"]}
        asset_ids={r["id"] for r in snapshot.get("assets",[])}
        expense_ids={r["id"] for r in snapshot.get("expenses",[])}
        receivable_ids={r['id'] for r in snapshot.get('receivables',[])}
        payroll_ids={r['id'] for r in snapshot.get('payroll',[])}
        employee_advance_ids={r['id'] for r in snapshot.get('employee_advances',[])}
        repair_accrual_ids={r['id'] for r in snapshot.get('repair_accruals',[])}
        service_ids={r['id'] for r in snapshot.get('services',[])}
        service_ids.update(r['id'] for r in snapshot.get('service_advances',[]))
        purchase_advance_ids={r['id'] for r in snapshot.get('purchase_advances',[])}
        purchase_payment_ids={x['id'] for x in snapshot.get('purchase_payment_integrity',{}).get('items',[])
                              if x.get('kind') in {'payment','purchase_advance','purchase_advance_apply','bill_settlement_state'}}
        purchase_reversal_ids={x['id'] for x in snapshot.get('purchase_reversal_integrity',{}).get('items',[])
                               if x.get('id')}
        purchase_reversal_ids.update(x.get('void_request_id') for x in snapshot.get('purchase_reversal_integrity',{}).get('items',[]) if x.get('void_request_id'))
        purchase_change_ids={x['id'] for x in snapshot.get('purchase_change_integrity',{}).get('items',[]) if x.get('id')}
        purchase_settlement_ids={x['id'] for x in snapshot.get('purchase_settlement_integrity',{}).get('items',[]) if x.get('id')}
        sales_source_ids={x['id'] for x in snapshot.get('sales_source_integrity',{}).get('items',[]) if x.get('id')}
        sales_reversal_ids={x['id'] for x in snapshot.get('sales_reversal_integrity',{}).get('items',[]) if x.get('id')}
        sales_reversal_ids.update(x.get('void_request_id') for x in snapshot.get('sales_reversal_integrity',{}).get('items',[]) if x.get('void_request_id'))
        finance_reversal_ids={x['id'] for x in snapshot.get('finance_reversal_integrity',{}).get('items',[]) if x.get('id')}
        finance_reversal_ids.update(x.get('void_request_id') for x in snapshot.get('finance_reversal_integrity',{}).get('items',[]) if x.get('void_request_id'))
        employee_advance_source_ids={x['id'] for x in snapshot.get('employee_advance_source_integrity',{}).get('items',[]) if x.get('id')}
        expense_source_ids={x['id'] for x in snapshot.get('expense_source_integrity',{}).get('items',[]) if x.get('id')}
        asset_source_ids={x['id'] for x in snapshot.get('asset_source_integrity',{}).get('items',[]) if x.get('id')}
        service_source_ids={x['id'] for x in snapshot.get('service_source_integrity',{}).get('items',[]) if x.get('id')}
        sale_source_ids=set(receivable_ids)
        for object_id in source_ids:
            data=records[object_id]['data']
            sale_source_ids.update(x['delivery_id'] for x in data.get('lines',[]) if x.get('delivery_id'))
            sale_source_ids.update(x['delivery_id'] for x in data.get('allocations',[]) if x.get('delivery_id'))
        invoice_ids={r['id'] for r in self.rows('sale_invoice') if self.active_at(r,snapshot['date_to'])
            and any(x['delivery_id'] in sale_source_ids for x in r['data']['lines'])}
        stock_ids=set(snapshot.get('stock_source_ids',[]))
        stock_ids.update(x.get('source_id') for x in snapshot.get('inventory_valuation_integrity',{}).get('items',[]) if x.get('source_id'))
        no_amount_ids=set()
        filters=snapshot.get('filters',{})
        def in_scope(data):
            groups=[data.get('references',{})]+[x.get('references',{}) for x in data.get('lines',[])]+[x.get('references',{}) for x in data.get('allocations',[])]
            return not filters or any(all((group.get(k) or {}).get('id')==v for k,v in filters.items() if v) for group in groups)
        for row in records.values():
            data=row['data']
            if data.get('accounting_effect')!='no_amount' or data.get('status') not in {'posted','cancelled'} or not in_scope(data):continue
            if snapshot['date_from']<=data['posting_date']<=snapshot['date_to']:no_amount_ids.add(row['id'])
            if data.get('void_request_id'):
                reversal=records.get(data['void_request_id'])
                if reversal and snapshot['date_from']<=reversal['data']['posting_date']<=snapshot['date_to']:
                    no_amount_ids.update((row['id'],reversal['id']))
        budget_ids={p['id'] for p in snapshot.get('budgets',[])}
        budget_sources={object_id for p in snapshot.get('budgets',[]) for x in p['sources'] for object_id in x['evidence_ids']}
        cost_view=snapshot.get('financial_costs',{})
        cost_sources={object_id for x in cost_view.get('sources',[]) for object_id in x['evidence_ids']}
        cost_sources.update(x['id'] for x in cost_view.get('excluded',[]))
        closing_ids={x['id'] for x in snapshot.get('profit_closings',[])}
        period_position=snapshot.get('period_sources',{})
        period_documents={p['id'] for x in period_position.get('items',[]) for p in x['documents']}
        period_reviews={x['id'] for x in self.rows('period_source_review') if x['data']['month']==period_position.get('month')}
        period_reviews.update(x['review_id'] for x in period_position.get('items',[]) if x.get('review_id'))
        period_receipts={x['id'] for x in self.rows('period_source_receipt') if x['data']['month']==period_position.get('month')}
        change_ids={r['id'] for r in self.rows('order_change',status='approved') if snapshot['date_from']<=r['data']['effective_on']<=snapshot['date_to'] and in_scope(r['data'])}
        sales_change_ids={r['id'] for r in self.rows('sale_order_change',status='approved') if snapshot['date_from']<=r['data']['effective_on']<=snapshot['date_to'] and in_scope(r['data'])}
        bill_correction_ids={r['id'] for r in self.rows('bill_correction')
                             if snapshot['date_from']<=r['data'].get('posting_date','9999-12-31')<=snapshot['date_to'] and in_scope(r['data'])}
        stock_correction_ids={r['id'] for r in self.rows('stock_correction')
                              if snapshot['date_from']<=r['data'].get('posting_date','9999-12-31')<=snapshot['date_to'] and in_scope(r['data'])}
        sale_advance_ids={x['id'] for x in snapshot.get('sale_advances',[])}
        balance_targets=payable_ids|service_ids|receivable_ids
        settlement_ids={r['id'] for r in self.rows('settlement_adjustment') if r['data']['target_id'] in balance_targets and self.active_at(r,snapshot['date_to']) and in_scope(r['data'])}
        cash_ids={x['id'] for x in snapshot.get('native_cash_records',[])}
        conclusion_ids={x['id'] for x in snapshot.get('obligation_conclusion_records',[])}
        seeds=employee_advance_ids|employee_advance_source_ids|repair_accrual_ids|conclusion_ids|cash_ids|source_ids|journal_ids|accumulated_ids|payable_ids|asset_ids|expense_ids|receivable_ids|invoice_ids|stock_ids|no_amount_ids|budget_ids|budget_sources|cost_sources|payroll_ids|service_ids|change_ids|sales_change_ids|bill_correction_ids|stock_correction_ids|sale_advance_ids|purchase_advance_ids|purchase_payment_ids|purchase_reversal_ids|purchase_change_ids|purchase_settlement_ids|sales_source_ids|sales_reversal_ids|finance_reversal_ids|expense_source_ids|asset_source_ids|service_source_ids|settlement_ids|closing_ids|period_documents|period_reviews|period_receipts
        queue=list(sorted(seeds));visited=set();edges={}
        parent_fields={"requisition_id":("采购需求","requisition_version"),
            "quotation_id":("供应商报价","quotation_version"),"order_id":("采购订单","order_version"),
            "source_id":("业务来源",None),"target_id":("更正原单","target_version"),
            "journal_id":("记账凭证",None),"void_request_id":("冲销申请",None),
            "reversal_journal_id":("冲销凭证",None),"reverses_id":("原记账凭证",None)}
        parent_fields.update(asset_id=("资产财务卡片","asset_version"),
            asset_card_id=("资产财务卡片","asset_card_version"),
            acquisition_id=("资产入账来源",None),disposal_id=("资产处置核销",None),accrual_id=("费用入账来源",None),refund_of=('原付款收回来源',None),correction_of=('原资金更正来源',None))
        parent_fields.update(budget_id=('原预算','budget_version'),last_adjustment_id=('已批准预算调整',None),cause_id=('预算占用办理来源',None))
        parent_fields.update(cash_id=('原收付款入账',None))
        parent_fields.update(last_change_id=('订单最新生效变更',None),prior_change_id=('前次生效变更',None),
            order_change_id=('收货依据的订单变更',None),new_quotation_id=('本次变更新报价','new_quotation_version'))
        parent_fields.update(advance_id=('原采购预付款','advance_version'),bill_id=('核销原发票','bill_version'))
        parent_fields.update(budget_commitment_id=('原报销预算预留',None))
        parent_fields.update(profit_close_id=('损益结转来源',None),last_closing_request_id=('原月份结账审批',None),last_reopening_request_id=('原月份反结账审批',None),period_id=('原会计月份','period_version'))
        parent_fields.update(target_document_id=('资金对应原单',None),linked_journal_id=('资金对应原凭证',None))
        parent_fields.update(asset_repair_accrual_id=('资产维修费用应付', 'asset_repair_accrual_version'),
                             original_payment_id=('资产维修原付款', None))
        parent_fields.update(correction_request_id=('更正申请', None),
                             replacement_id=('更正替换单', None))
        parent_fields.update(employee_advance_funding_id=('员工借款实际发放原单',None),native_expense_accrual_id=('报销费用入账来源',None),payroll_accrual_id=('工资费用入账来源',None))
        parent_fields.update(period_source_receipt_id=('原期末来源核对记录',None))
        while queue:
            object_id=queue.pop()
            if object_id in visited:
                continue
            row=records.get(object_id)
            if row is None:
                raise Conflict("账务来源记录缺失，请保留现有报告并联系维护人员核对。")
            visited.add(object_id);data=row["data"]
            refs=[]
            if row['kind'] in {PREFIX+'period_source_review',PREFIX+'period_source_receipt'}:
                refs.extend((x,'期末核对的实际入账依据',None) for x in data['document_ids'])
                refs.extend((x,'期末处理原审批',None) for x in data.get('review_ids',[]))
            if row['kind']==PREFIX+'obligation_conclusion':refs.extend((x,'终结核对的原业务来源',None) for x in data['document_ids'])
            if row['kind']==PREFIX+'profit_close':
                refs.extend((x,'结转余额的原业务来源',None) for x in data['source_ids'])
                refs.extend((x,'结转余额的原记账凭证',None) for x in data['source_journal_ids'])
            for key,(label,version_key) in parent_fields.items():
                if data.get(key):
                    if row['kind']==PREFIX+'sale_advance_apply' and key=='advance_id':label='原客户预收'
                    refs.append((data[key],'结算差额原单' if key=='target_id' and row['kind']==PREFIX+'settlement_adjustment' else label,data.get(version_key) if version_key else None))
            if row['kind']==PREFIX+'sale_advance_apply' and data.get('delivery_id'):
                refs.append((data['delivery_id'],'销售交付应收',data.get('delivery_version')))
            if data.get('customer'):refs.append((data['customer']['id'],'客户资料',data['customer'].get('version')))
            for line in data.get("lines",[]):
                for part in line.get('quotation_allocations',[]):refs.append((part['quotation_id'],'行价格和数量的报价来源',part['quotation_version']))
                if line.get('delivery_id'):refs.append((line['delivery_id'],'销售交付',line.get('delivery_version')))
                if line.get('invoice_id'):refs.append((line['invoice_id'],'原销售发票',None))
                if line.get("asset_id"):
                    refs.append((line["asset_id"],"折旧资产",line.get("asset_version")))
                if line.get("receipt_id"):
                    refs.append((line["receipt_id"],"收货明细",line.get("receipt_version")))
                if line.get("bill_id"):
                    refs.append((line["bill_id"],"应付明细",None))
            for line in data.get("allocations",[]):
                if line.get('bill_id'):refs.append((line["bill_id"],"结算发票",line.get("bill_version")))
                if line.get('delivery_id'):refs.append((line['delivery_id'],'收退款对应交付',line.get('delivery_version')))
                if line.get('refund_of'):
                    label='供应商退款对应的原付款单' if row['kind']==PREFIX+'payment' else '退款原收款单'
                    refs.append((line['refund_of'],label,None))
            for line in data.get('applications',[]):
                if line.get('accrual_id'):refs.append((line['accrual_id'],'资金对应履约',None))
                if line.get('application_id'):refs.append((line['application_id'],'退款对应的原预付核销',None))
                if line.get('bill_id'):refs.append((line['bill_id'],'退款对应的原发票',None))
            for target_id,label,saved_version in refs:
                parent=records.get(target_id)
                if parent is None:
                    raise Conflict("原单关联记录缺失，请先核对原业务资料。")
                edge={"from_id":row["id"],"from_code":data["code"],"from_version":row["version"],
                    "relationship":label,"to_id":parent["id"],"to_code":parent["data"]["code"],
                    "to_kind":parent["kind"].removeprefix(PREFIX),"to_version":parent["version"],
                    "saved_source_version":saved_version}
                edges[(row["id"],target_id,label,saved_version)]=edge
                if target_id not in visited:
                    queue.append(target_id)
        included=[];excluded=[]
        for object_id,row in sorted(records.items(),key=lambda item:(item[1]["kind"],item[1]["data"]["code"])):
            data=row["data"];kind=row["kind"].removeprefix(PREFIX)
            common={"id":row["id"],"version":row["version"],"kind":kind,"code":data["code"],
                    "status":data.get("status"),"date":data.get('posting_date') or data.get('effective_on') or data.get('order_date') or data.get('requested_date') or data.get('quoted_date') or data.get('month') or data.get('recorded_at','')}
            if object_id in visited:
                basis=("所选期间原始或冲销分录的业务依据" if object_id in source_ids else
                       '截止日余额对应的非现金差额来源；不重复计为本期现金或发生额' if object_id in settlement_ids else
                       "期末往来余额来源；发生额不重复计入" if object_id in payable_ids else
                       "所选期间的记账凭证" if object_id in journal_ids else
                       '期初余额、截止日累计或年度损益的原单与凭证依据；按原记账日期统计，不另加到本期发生额' if object_id in accumulated_ids else
                       "截止日期资产台账；原值和累计折旧与总账核对" if object_id in asset_ids else
                       "截止日期报销应付款；按已入账资金归属及冲销计算" if object_id in expense_ids else
                       '截止日期客户应收及待退款来源' if object_id in receivable_ids else
                       '截止日期核准薪资净额及待缴款，按各自资金和冲销分别核对' if object_id in payroll_ids else
                       '按独立实际履约及抵减形成应收应付，约定金额不直接计为收入费用' if object_id in service_ids else
                       '所选期间核准的销售订单变更；仅列销售承诺与原单对照，不重复增加凭证或资金金额' if object_id in sales_change_ids else
                       '截止日客户预收余额、核销或原预收退款来源；实际资金与应收转账不重复计入' if object_id in sale_advance_ids else
                       '所选期间核准的采购订单变更；仅列采购承诺与原单对照，不重复增加凭证或资金金额' if object_id in change_ids else
                       '截止日原采购预付款余额；只结算原发票或退回原资金，不重复计为费用' if object_id in purchase_advance_ids else
                       '数量或办理记录及其冲销；本次无金额变动，不另造凭证' if object_id in no_amount_ids else
                       '截止日期库存数量与金额来源，含零成本变动' if object_id in stock_ids else
                       '生成时的整月预算控制；仅作为管理依据，不增加本期分录金额' if object_id in budget_ids else
                       '生成时的预算占用来源；与按统计日期重建的财务金额分列，不重复计入' if object_id in budget_sources else
                       '生成时所选月份的费用占用或排除依据；原单与关联抵减留存，不重复计为财务发生额' if object_id in cost_sources else
                       '所选月份全账套损益结转核对；原营业收支与权益转移分列，不重复计为费用或收入' if object_id in closing_ids else
                       '全公司期末来源核对、实际入账或处理审批依据；管理核对单独列示，不重复计入本期金额' if object_id in period_documents|period_reviews|period_receipts else
                       "原单关联，仅引用资料，不另行计入金额")
                included.append({**common,"basis":basis})
            else:
                why=("草稿、待审批或已退回，尚未形成本期分录" if data.get("status") in {"draft","pending","returned","rejected"}
                     else "不属于所选日期、归属的发生额或期末余额来源链")
                excluded.append({**common,"reason":why})
        return included,excluded,list(edges.values())


    def save_report(self,body,reason):
        self.require("ADMIN","OPERATOR","REVIEWER")
        values=fields(body,("date_from","date_to","filters"),("date_from","date_to"))
        filters={k:identifier(v) for k,v in fields(values.get("filters",{}),DIMENSIONS).items() if v is not None}
        snapshot=self.summary(values["date_from"],values["date_to"],filters)
        snapshot['filters']=filters
        included,excluded,links=self.report_sources(snapshot)
        snapshot["included"],snapshot["excluded"],snapshot["source_links"]=included,excluded,links
        snapshot["expense_source_records"]=[deepcopy(self.get(x["id"])) for x in included
            if x["kind"] in {"expense_accrual","expense_settlement"}]
        selected_budgets={x['id'] for x in snapshot.get('budgets',[])}
        snapshot['budget_usage_records']=[deepcopy(x) for x in self.rows('budget_usage') if x['data']['budget_id'] in selected_budgets]
        snapshot['payroll_source_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='payroll_accrual']
        snapshot['service_source_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='service_accrual']
        snapshot['service_cash_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='obligation_cash']
        snapshot['purchase_change_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='order_change']
        snapshot['bill_correction_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='bill_correction']
        snapshot['stock_correction_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='stock_correction']
        snapshot['sales_order_change_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='sale_order_change']
        snapshot['sale_advance_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind'] in {'sale_advance','sale_advance_apply'}]
        snapshot['purchase_advance_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind'] in {'purchase_advance','purchase_advance_apply'}]
        snapshot['settlement_records']=[{**deepcopy(self.get(x['id'])),'report_active_as_of':self.active_at(self.get(x['id']),snapshot['date_to'])} for x in included if x['kind']=='settlement_adjustment']
        snapshot['profit_close_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='profit_close']
        snapshot['period_source_review_records']=[deepcopy(self.get(x['id'])) for x in included if x['kind']=='period_source_review']
        sheets=self.report_sheets(snapshot)
        markdown=self.report_markdown(snapshot,sheets)
        html=self.report_html(sheets)
        raw={"xlsx":workbook(sheets),"md":markdown.encode("utf-8"),"html":html.encode("utf-8")}
        files={fmt:{"sha256":sha256(data).hexdigest(),"size":len(data),
                    "content_base64":base64.b64encode(data).decode("ascii")} for fmt,data in raw.items()}
        return self.new("report",{"status":"saved","date_from":snapshot["date_from"],"date_to":snapshot["date_to"],
            "filters":filters,"reason":reason,"snapshot":snapshot,"files":files,
            "content_sha256":sha256(encoded(snapshot).encode()).hexdigest()})

    def report_sheets(self,s):
        summary=[["项目","金额或说明"],["公司",s["company_name"]],["期间",s["date_from"]+" 至 "+s["date_to"]],
                 ["币种","人民币"],["应付未付",Decimal(s["metrics"]["outstanding"])],
                 ["待收供应商退款",Decimal(s["metrics"]["refund_due"])],
                 ["库存账面金额",Decimal(s["metrics"]["stock_value"])],
                 ["应付与总账差额",Decimal(s["metrics"]["payable_difference"])],
                 ["库存与总账差额",Decimal(s["metrics"]["stock_difference"])],
                 ["在用资产原值",Decimal(s["metrics"]["asset_cost"])],
                 ["在用资产累计折旧",Decimal(s["metrics"]["asset_depreciation"])],
                 ["在用资产账面净值",Decimal(s["metrics"]["asset_net"])],
                 ["资产原值与总账差额",Decimal(s["metrics"]["asset_cost_difference"])],
                 ["累计折旧与总账差额",Decimal(s["metrics"]["asset_depreciation_difference"])],
                 ["报销应付未付",Decimal(s["metrics"]["expense_outstanding"])],
                 ["报销应付款与总账差额",Decimal(s["metrics"]["expense_payable_difference"])],
                 ['客户应收未收',Decimal(s['metrics']['receivable_outstanding'])],
                 ['待退客户款',Decimal(s['metrics']['customer_refund_due'])],
                 ['应收与总账差额',Decimal(s['metrics']['receivable_difference'])],
                 ["计入依据","按记账日期读取原凭证、库存流水及冲销；付款登记不等于银行实际支付指令"],
                 ["历史保留","报告为独立快照，原业务、修改版本及旧报告保留"]]
        summary.append(["版本与统计时点","来源版本为报告生成时的保存版本；金额按所选统计截止日期的分录和冲销重建"])
        summary.append(['非现金结算差额','正数核销原未结款，负数核销原退款余额；按独立审批及凭证计入，不改原票税额，也不计为银行收付款；本方放弃债权与对方减免款项分别列明'])
        summary.append(['往来终结范围','终结审批为整份原往来及原分期核对，不按组织归属切分协议；取消未履行余量无财务发生额，原单与实际财务金额分别保留'])
        summary.append(['原资金关联时点','分类、原件和已有凭证关联按报告生成时的有效关系列示；关联操作本身不新增银行发生额，财务金额仍按所选日期原分录计算'])
        summary.append(['预算统计时点',s.get('budget_calculated_at','')+'；预算为所选月份的当前整月占用，单独列示，不作为历史截止日财务发生额'])
        summary.extend([[label,Decimal(s['metrics'][key])] for label,key in (
            ('公司往来未核销预付款','service_advance'),('未核销预收款','customer_advance'),
            ('预付与总账差额','service_advance_difference'),('预收与总账差额','customer_advance_difference'))])
        summary.extend([['库存采购未用预付款',Decimal(s['metrics']['purchase_advance'])],['全部未核销预付款',Decimal(s['metrics']['advance_outstanding'])]])
        summary.extend([['收货暂估账面余额',Decimal(s['metrics'].get('grni_control','0.00'))],
            ['收货暂估未结',Decimal(s['metrics'].get('grni_open','0.00'))],
            ['收货暂估与总账差额',Decimal(s['metrics'].get('grni_difference','0.00'))],
            ['收货暂估异常数',s['metrics'].get('grni_problems',0)],
            ['收货暂估依据',s.get('grni_reconciliation',{}).get('basis','')]])
        summary.extend([['进项税账面余额',Decimal(s['metrics'].get('input_tax_control','0.00'))],
            ['发票与退货重建进项税',Decimal(s['metrics'].get('input_tax_expected','0.00'))],
            ['进项税与总账差额',Decimal(s['metrics'].get('input_tax_difference','0.00'))],
            ['进项税核对异常数',s['metrics'].get('input_tax_problems',0)],
            ['进项税异常说明','；'.join(s.get('input_tax_reconciliation',{}).get('problems',[])) or '当前没有未关联退货税额异常'],
            ['进项税依据',s.get('input_tax_reconciliation',{}).get('basis','')]])
        summary.extend([['销项税账面余额',Decimal(s['metrics'].get('output_tax_control','0.00'))],
            ['交付与退回重建销项税',Decimal(s['metrics'].get('output_tax_expected','0.00'))],
            ['销项税与总账差额',Decimal(s['metrics'].get('output_tax_difference','0.00'))],
            ['销项税核对异常数',s['metrics'].get('output_tax_problems',0)],
            ['销项税异常说明','；'.join(s.get('output_tax_reconciliation',{}).get('problems',[])) or '当前没有未关联退回税额异常'],
            ['销项税依据',s.get('output_tax_reconciliation',{}).get('basis','')]])
        summary.extend([['凭证总账完整性异常数',s['metrics'].get('voucher_gl_problems',0)],
            ['凭证总账核对依据',s.get('voucher_gl_integrity',{}).get('basis','')]])
        summary.extend([['库存价值完整性异常数',s['metrics'].get('inventory_valuation_problems',0)],
            ['库存价值完整性依据',s.get('inventory_valuation_integrity',{}).get('basis','')]])
        summary.extend([['库存更正来源完整性异常数',s['metrics'].get('stock_correction_integrity_problems',0)],
            ['库存更正来源完整性依据',s.get('stock_correction_integrity',{}).get('basis','')]])
        summary.extend([['财务结账完整性异常数',s['metrics'].get('financial_close_problems',0)],
            ['财务结账完整性依据',s.get('financial_close_integrity',{}).get('basis','')]])
        summary.extend([['采购连续链路异常数',s['metrics'].get('purchase_chain_problems',0)],
            ['采购日期顺序异常数',s['metrics'].get('purchase_chain_date_order_problems',0)],
            ['采购供应商一致性异常数',s['metrics'].get('purchase_chain_supplier_problems',0)],
            ['采购预算预检阻断数',s['metrics'].get('purchase_budget_problems',0)],
            ['采购连续链路依据',s.get('purchase_chain',{}).get('basis','')]])
        summary.extend([['采购来源完整性异常数',s['metrics'].get('purchase_source_integrity_problems',0)],
            ['采购来源跨期间数',s['metrics'].get('purchase_source_integrity_cross_period',0)],
            ['采购来源完整性依据',s.get('purchase_source_integrity',{}).get('basis','')]])
        summary.extend([['销售连续链路异常数',s['metrics'].get('sales_chain_problems',0)],
            ['销售连续链路依据',s.get('sales_chain',{}).get('basis','')]])
        summary.extend([['销售来源完整性异常数',s['metrics'].get('sales_source_integrity_problems',0)],
            ['销售来源完整性依据',s.get('sales_source_integrity',{}).get('basis','')]])
        summary.extend([['销售冲销完整性异常数',s['metrics'].get('sales_reversal_integrity_problems',0)],
            ['销售冲销完整性依据',s.get('sales_reversal_integrity',{}).get('basis','')]])
        summary.extend([['职能冲销完整性异常数',s['metrics'].get('finance_reversal_integrity_problems',0)],
            ['职能冲销完整性依据',s.get('finance_reversal_integrity',{}).get('basis','')]])
        summary.extend([['报销连续链路异常数',s['metrics'].get('expense_chain_problems',0)],
            ['报销连续链路依据',s.get('expense_chain',{}).get('basis','')]])
        summary.extend([['报销来源完整性异常数',s['metrics'].get('expense_source_integrity_problems',0)],
            ['报销来源完整性依据',s.get('expense_source_integrity',{}).get('basis','')]])
        summary.extend([['固定资产连续链路异常数',s['metrics'].get('asset_chain_problems',0)],
            ['固定资产连续链路依据',s.get('asset_chain',{}).get('basis','')]])
        summary.extend([['资产来源完整性异常数',s['metrics'].get('asset_source_integrity_problems',0)],
            ['资产来源完整性依据',s.get('asset_source_integrity',{}).get('basis','')]])
        summary.extend([['工资连续链路异常数',s['metrics'].get('payroll_chain_problems',0)],
            ['工资连续链路依据',s.get('payroll_chain',{}).get('basis','')],
            ['工资重复资金凭据组数',s['metrics'].get('payroll_duplicate_reference_count',0)]])
        summary.extend([['服务履约连续链路异常数',s['metrics'].get('service_chain_problems',0)],
            ['服务履约连续链路依据',s.get('service_chain',{}).get('basis','')]])
        summary.extend([['服务来源完整性异常数',s['metrics'].get('service_source_integrity_problems',0)],
            ['服务来源完整性依据',s.get('service_source_integrity',{}).get('basis','')]])
        summary.extend([['预算控制异常数',s['metrics'].get('budget_control_problems',0)],
            ['预算控制依据',s.get('budget_control',{}).get('basis','')]])
        summary.extend([['银行对账已匹配',Decimal(s['bank_reconciliation']['metrics']['matched'])],
            ['银行对账待核对',Decimal(s['bank_reconciliation']['metrics']['pending'])],
            ['银行已匹配但未落到 ERP 单据',Decimal(s['bank_reconciliation']['metrics']['unlinked'])],
            ['银行对账未纳入当前工作区',Decimal(s['bank_reconciliation']['metrics']['unscoped'])],
            ['银行对账依据',s['bank_reconciliation']['basis']]])
        native_inventory=s.get('native_inventory',{})
        summary.extend([['原生耗材品目数',len(native_inventory.get('items',[]))],
            ['原生耗材待核准盘点数',native_inventory.get('pending_count',0)],
            ['原生耗材低库存数',native_inventory.get('low_stock_count',0)],
            ['原生耗材待形成 ERP 调整数',native_inventory.get('adjustment_pending_count',0)],
            ['原生绑定 ERP 调整单数',len(s.get('native_inventory_adjustments',[]))],
            ['原生耗材盘点依据',native_inventory.get('basis','')]])
        native_purchases=s.get('native_purchases',{})
        summary.extend([['原生行政采购笔数',len(native_purchases.get('items',[]))],
            ['原生行政采购未结金额',Decimal(native_purchases.get('totals',{}).get('unsettled','0.00'))],
            ['原生行政采购异常数',native_purchases.get('problem_count',0)],
            ['原生行政采购依据',native_purchases.get('basis','')]])
        summary.extend([['薪资净额未付',Decimal(s['metrics']['payroll_outstanding'])],['人员款项待缴',Decimal(s['metrics']['payroll_withheld_outstanding'])],
            ['员工借款来源范围','仅已明确关联原款和凭证的发放计入本明细；可识别本公司归属的活动旧借款另列待核对，不按零余额认定。'],
             ['员工借款发放账面应收',Decimal(s['metrics'].get('employee_advance_outstanding','0.00'))],['员工借款明细与总账差额',Decimal(s['metrics'].get('employee_advance_difference','0.00'))],['员工借款原往来待核对项',s['metrics'].get('employee_advance_source_problems',0)],['员工借款连续链路异常数',s['metrics'].get('employee_advance_chain_problems',0)],['员工借款连续链路依据',s.get('employee_advance_chain',{}).get('basis','')],['员工借款来源完整性异常数',s['metrics'].get('employee_advance_source_integrity_problems',0)],['员工借款来源完整性依据',s.get('employee_advance_source_integrity',{}).get('basis','')],
            ['其他员工扣款待结算',Decimal(s['metrics'].get('payroll_other_outstanding','0.00'))],['其他扣款明细与总账差额',Decimal(s['metrics'].get('payroll_other_deductions_difference','0.00'))],
            ['薪资应付款与总账差额',Decimal(s['metrics']['payroll_payable_difference'])],['人员待缴款与总账差额',Decimal(s['metrics']['payroll_deductions_difference'])],
            ['薪资来源范围','仅列经另一账号核准的汇总，不复制员工明细、个人账户或工资原件；扣款分类与单位承担部分沿用人工核准依据']])
        summary.extend([['工资到账来源异常数',s['metrics'].get('payroll_receipt_audit_problems',0)],
            ['工资到账来源依据',s.get('payroll_receipt_audit',{}).get('basis','')]])
        summary.extend([['供应商退款来源异常数',s['metrics'].get('supplier_refund_audit_problems',0)],
            ['供应商退款来源依据',s.get('supplier_refund_audit',{}).get('basis','')]])
        summary.extend([['采购付款与预付款异常数',s['metrics'].get('purchase_payment_integrity_problems',0)],
            ['采购付款与预付款依据',s.get('purchase_payment_integrity',{}).get('basis','')]])
        summary.extend([['采购预付款明细笔数',len(s.get('purchase_advances',[]))],
            ['采购预付款退款金额',sum((Decimal(x.get('refund_total','0.00')) for x in s.get('purchase_advances',[])),Decimal('0.00'))],
            ['采购预付款核销金额',sum((Decimal(x.get('application_total','0.00')) for x in s.get('purchase_advances',[])),Decimal('0.00'))],
            ['采购预付款来源依据','原预付、核销、退款、银行凭据、ERP原资金关联和总账凭证按保留版本只读读取；不新增资金事实']])
        summary.extend([['采购冲销与反向凭证异常数',s['metrics'].get('purchase_reversal_integrity_problems',0)],
            ['采购冲销跨期间更正数',s['metrics'].get('purchase_reversal_cross_period',0)],
            ['采购冲销与反向凭证依据',s.get('purchase_reversal_integrity',{}).get('basis','')]])
        summary.extend([['采购订单变更异常数',s['metrics'].get('purchase_change_integrity_problems',0)],
            ['采购订单变更跨期间更正数',s['metrics'].get('purchase_change_cross_period',0)],
            ['采购订单变更依据',s.get('purchase_change_integrity',{}).get('basis','')]])
        summary.extend([['采购非现金结算异常数',s['metrics'].get('purchase_settlement_integrity_problems',0)],
            ['采购非现金结算依据',s.get('purchase_settlement_integrity',{}).get('basis','')]])
        summary.extend([['银行资金关联异常数',s['metrics'].get('cash_link_audit_problems',0)],
            ['银行资金关联依据',s.get('cash_link_audit',{}).get('basis','')]])
        trial=[["科目","名称","期初借方净额","本期借方","本期贷方","期末借方净额"]]+[
            [x["account"],x["name"],Decimal(x["opening"]),Decimal(x["debit"]),Decimal(x["credit"]),Decimal(x["closing"])]
            for x in s["trial_balance"]["accounts"]]
        ledger=[["日期","凭证号","来源单号","来源版本","科目","摘要","借方","贷方","组织","供应商","项目","成本中心"]]+[
            [x["data"]["posting_date"],x["data"]["journal_code"],x["data"]["source_code"],
             x["data"].get("source_version") or "历史缺来源版本",x["data"]["account"],x["data"]["summary"],Decimal(x["data"]["debit"]),Decimal(x["data"]["credit"]),
             *[(x["data"]["dimensions"].get(k) or {}).get("name","") for k in DIMENSIONS]]
            for x in s["trial_balance"]["entries"]]
        payable=[["应付单号","结算单号","供应商","供应商采购档案","到期日","总额","实际资金与预付核销净额","退货抵扣","非现金结算差额","未付","待退款","逾期天数","计入依据"]]+[
            [x["code"],x["invoice_number"],x["supplier"],x.get("supplier_profile_label","未补充供应商采购档案"),x["due_date"],Decimal(x["total"]),Decimal(x["paid"]),
             Decimal(x["credit"]),Decimal(x.get("settlement","0")),Decimal(x["outstanding"]),Decimal(x["refund_due"]),x["overdue_days"],x["basis"]]
            for x in s["payables"]]
        supplier_settlement=[['供应商','供应商采购档案','应付单数','应付总额','已付款净额','退货抵减','非现金结算差额','未付','待退款','逾期未付','缺有效发票原件','付款资金凭据','预付资金凭据','退货单','总账凭证','凭证来源版本','计入依据']]+[
            [x['supplier'],x.get('supplier_profile_label','未补充供应商采购档案'),x['bill_count'],Decimal(x['total']),Decimal(x['paid']),Decimal(x['credit']),Decimal(x['settlement']),Decimal(x['outstanding']),Decimal(x['refund_due']),Decimal(x['overdue']),
             x['bill_evidence_missing'],'、'.join(x['payment_references']) or '—','、'.join(x['advance_references']) or '—','、'.join(x['return_codes']) or '—','、'.join(x['journal_ids']) or '—','、'.join(str(v.get('journal_id',''))+'：'+(str(v.get('version')) if v.get('version') is not None else '历史缺来源版本') for v in x.get('journal_source_versions',[])) or '—',x['basis']]
            for x in s.get('supplier_settlement',{}).get('items',[])]
        bill_evidence=[['应付单号','发票号','发票日期','读取版本','状态','有效原件数','证据状态','原件标识','计入依据']]+[
            [x['code'],x['invoice_number'],x['invoice_date'],x['version'],STATES.get(x['status'],x['status']),x['original_count'],
             '已具备' if x['ready'] else '待补原件','、'.join(o.get('id','') for o in x.get('originals',[]) if not o.get('error')),x['basis']]
            for x in s.get('bill_evidence',[])]
        stock=[["品目编号","品目","仓库","批次","数量","单位","金额","来源单","库存异常"]]+[
            [x["item_code"],x["item_name"],x["warehouse_name"],x["lot_id"],Decimal(x["quantity"]),
             x["unit"],Decimal(x["value"]),"、".join(x["source_codes"]),'；'.join(x.get('problems',[])) or '当前无库存异常'] for x in s["stock"]]
        inventory_valuation=s.get('inventory_valuation_integrity',{})
        inventory_valuation_rows=[['日期','操作','品目编号','品目','仓库','库存流水来源类型','库存流水来源版本','品目/仓库来源版本','调入仓库版本','批次','数量变动','金额变动','来源单号','总账凭证','凭证来源版本','异常','计入依据']]+[
            [x.get('posting_date',''),x.get('operation',''),x.get('item_code',''),x.get('item_name',''),x.get('warehouse_name',''),
             x.get('source_kind') or '历史缺来源类型',x.get('source_version') or '—',str(x.get('source_item_version') or '—')+' / '+str(x.get('source_warehouse_version') or '—'),x.get('source_to_warehouse_version') or '—',x.get('lot_id',''),
              Decimal(x.get('quantity','0.0000')),Decimal(x.get('value','0.00')),x.get('source_code',''),x.get('journal_id','') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',
             '；'.join(x.get('problems',[])) or '当前库存流水、来源和存货凭证可核对',x.get('basis','')]
            for x in inventory_valuation.get('items',[])]
        stock_correction_integrity=s.get('stock_correction_integrity',{})
        stock_correction_integrity_rows=[['更正申请','原库存单','状态','日期','原版本','结果版本','替换库存单','反向凭证','异常','核对依据']]+[
            [x.get('code',''),x.get('target_code',''),x.get('status',''),x.get('posting_date',''),x.get('target_version',''),
             x.get('result_target_version',''),x.get('replacement_code','') or '尚未替换',x.get('reversal_journal_id','') or '尚未冲销',
             '；'.join(x.get('problems',[])) or '当前更正来源可核对',x.get('basis','')]
            for x in stock_correction_integrity.get('items',[])]
        grni=s.get('grni_reconciliation',{})
        grni_rows=[['收货单','收货版本','收货明细','品目','收货数量','收货净额','未开票退货','应核销暂估','发票核销暂估','未结暂估','应付发票','退货单','入库凭证','入库凭证来源版本','关联凭证来源版本','问题','计入依据']]+[
            [x['receipt_code'],x['receipt_version'],x['receipt_line_id'],x['item_name'],Decimal(x['quantity']),Decimal(x['received_net']),Decimal(x['unbilled_return']),
             Decimal(x['expected_grni']),Decimal(x['cleared_grni']),Decimal(x['open_grni']),'、'.join(x.get('bill_codes',[])) or '未开票','、'.join(x.get('return_codes',[])) or '无退货',x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','、'.join(x.get('linked_journal_source_versions',[])) or '—','；'.join(x.get('problems',[])) or '当前暂估关系可核对',x['basis']]
            for x in grni.get('items',[])]
        input_tax=s.get('input_tax_reconciliation',{})
        input_tax_rows=[['应付单号','读取版本','发票号','发票税额','退货冲回税额','净进项税','退货单','总账凭证','凭证来源版本','退货凭证来源版本','问题','计入依据']]+[
            [x['bill_code'],x['bill_version'],x['invoice_number'],Decimal(x['invoice_tax']),Decimal(x['return_tax']),Decimal(x['net_input_tax']),
             '、'.join(x.get('return_codes',[])) or '无退货',x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','、'.join(x.get('return_journal_source_versions',[])) or '—','；'.join(x.get('problems',[])) or '当前税额关系可核对',x['basis']]
            for x in input_tax.get('items',[])]
        output_tax=s.get('output_tax_reconciliation',{})
        output_tax_rows=[['交付单号','读取版本','交付税额','退回冲回税额','净销项税','退回单','总账凭证','凭证来源版本','退回凭证来源版本','问题','计入依据']]+[
            [x['delivery_code'],x['delivery_version'],Decimal(x['delivery_tax']),Decimal(x['return_tax']),Decimal(x['net_output_tax']),
             '、'.join(x.get('return_codes',[])) or '无退回',x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','、'.join(x.get('return_journal_source_versions',[])) or '—','；'.join(x.get('problems',[])) or '当前税额关系可核对',x['basis']]
            for x in output_tax.get('items',[])]
        movements=[['日期','品目编号','品目','仓库','数量变动','单位','金额变动','来源类型','来源版本','来源单号','库存记录标识','计入依据']]+[
            [x['posting_date'],x['item_code'],x['item_name'],x['warehouse'],Decimal(x['quantity']),x['unit'],
             Decimal(x['value']),x.get('source_kind') or '历史缺来源类型',x.get('source_version') or '—',x['source_code'],x['id'],'实物数量变动，金额为零时不另造凭证' if Decimal(x['value'])==0 else '原实物及金额变动，冲销保留反向流水'] for x in s.get('stock_movements',[])]
        native_inventory_rows=[['品目编号','品目','规格','单位','位置','截至数量','当前数量','最低库存','补货目标','低库存','补货状态','补货需求','补货截止','关联采购数','盘点状态','盘点日期','盘点预期','盘点实数','盘点差异','ERP调整状态','已关联ERP调整','原生库存记录','原生版本','盘点编号','盘点历史数','库存历史数','原件数','计入依据']]+[
            [x['code'],x['title'],x['specification'],x['unit'],x['location'],Decimal(x['as_of_quantity']),Decimal(x['current_quantity']),Decimal(x['minimum']),Decimal(x['target']),
             '是' if x['low_stock'] else '否',x['replenishment_status'],Decimal(x['replenishment_needed']),x.get('replenishment_due',''),x['replenishment_purchase_count'],x['count_status'],x.get('count_on',''),Decimal(x['count_expected']) if x.get('count_expected') not in (None,'') else '',Decimal(x['counted']) if x.get('counted') not in (None,'') else '',Decimal(x['count_difference']),x['adjustment_status'],x.get('adjustment_document_code','') or '—',x['id'],x.get('stock_version',x.get('version','')),x.get('count_id',''),x['count_history'],x['history_count'],x['original_count'],native_inventory.get('basis','')]
            for x in native_inventory.get('items',[])]
        native_inventory_adjustments=[['ERP调整单','读取版本','状态','库存办理','记账日期','原生库存记录','原生版本','盘点编号','预期数量','实数','差异','总账凭证','计入依据']]+[
            [x['code'],x['version'],STATES.get(x['status'],x['status']),{'gain':'盘盈','loss':'盘亏'}.get(x['operation'],x['operation']),x['posting_date'],x['stock_id'],x['stock_version'],x['count_id'],Decimal(x['expected']) if x.get('expected') not in (None,'') else '',Decimal(x['counted']) if x.get('counted') not in (None,'') else '',Decimal(x['difference']) if x.get('difference') not in (None,'') else '',x.get('journal_id') or '未记账',x['basis']]
            for x in s.get('native_inventory_adjustments',[])]
        native_purchase_rows=[['原生采购单','读取版本','标题','状态','财务状态','订单状态','订单日期','原生金额','核准验收金额','已付','已退','净付','未结','ERP原资金','ERP总账凭证','来源记录','历史数','异常','计入依据']]+[
            [x['code'],x['version'],x['title'],x['status'],x['financial_status'],x['order_status'],x['order_date'],Decimal(x['amount']),Decimal(x['expected']),Decimal(x['paid']),Decimal(x['refunded']),Decimal(x['net_paid']),Decimal(x.get('unsettled','0.00')),'、'.join(x.get('erp_cash_codes',[])) or '未关联','、'.join(x.get('erp_journal_ids',[])) or '未记账','、'.join(x.get('source_ids',[])) or '无来源',x['history_count'],'；'.join(x.get('problems',[])) or '当前可核对',x['basis']]
            for x in native_purchases.get('items',[])]
        bank_batches=[['银行批次','读取版本','账户','文件名','状态','当前结案','流水数','原件数','历史数','问题']]+[
            [x['id'],x['version'],x.get('account',''),x.get('filename',''),STATES.get(x.get('status'),x.get('status','')),
             '是' if x.get('closed_current') else '否',x.get('row_count',0),len(x.get('original_ids',[])),x.get('history_count',0),'；'.join(x.get('problems',[]))]
            for x in s.get('bank_reconciliation',{}).get('batches',[])]
        bank_rows=[['流水记录','银行批次','日期','流水号','对方','金额','已匹配','待核对','状态','范围','历史数','原件关系']]+[
            [x['id'],x['batch_id'],x['facts'].get('occurred_on',''),x['facts'].get('reference',''),x['facts'].get('party',''),
             Decimal(x['amount']),Decimal(x['matched']),Decimal(x['remaining']),x.get('status',''),x.get('scope',''),x.get('history_count',0),
             '、'.join(x.get('original_batch_ids',[]))]
            for x in s.get('bank_reconciliation',{}).get('rows',[])]
        bank_links=[['ERP资金单据','类型','读取版本','状态','原资金记录','记账日期','历史数']]+[
            [x['code'],LABELS.get(x['kind'],x['kind']),x['version'],STATES.get(x.get('status'),x.get('status','')),
             x['native_cash_id'],x.get('posting_date',''),x.get('history_count',0)]
            for x in s.get('bank_reconciliation',{}).get('erp_links',[])]
        def chain_journals(item):
            values=[]
            for group in (item.get('journal_ids') or {}).values():
                values.extend(group if isinstance(group,list) else [group] if group else [])
            values.extend(item.get('advance_journal_ids',[]))
            return '、'.join(value for value in values if value)
        def chain_journal_versions(item):
            values=[]
            for rows in (item.get('journal_source_versions') or {}).values():
                if isinstance(rows,dict):rows=[rows]
                for value in rows if isinstance(rows,list) else []:
                    journal_id=value.get('journal_id','');version=value.get('version')
                    if journal_id:values.append(journal_id+'：'+(str(version) if version is not None else '历史缺来源版本'))
            return '、'.join(values) or '—'
        def chain_versions(item):
            """Compactly render retained source versions without hiding gaps."""
            snapshot=item.get('source_versions') or {}
            def label(value):
                if not isinstance(value,dict):return ''
                code=value.get('code') or value.get('id') or '未命名原单'
                version=value.get('version')
                return code+' v'+str(version) if version is not None else code+' v缺失'
            values=[]
            for key,title in (('requisition','采购需求'),('quotation','供应商报价'),('order','订单'),('receipt','收货'),('changes','订单变更'),('returns','退货'),
                              ('bills','应付'),('payments','付款'),('pending_payments','待付款'),('advances','预付'),('advance_applications','预付核销')):
                raw=snapshot.get(key)
                rows=raw if isinstance(raw,list) else [raw] if raw else []
                values.extend(title+'：'+label(row) for row in rows if label(row))
            return '；'.join(values) or '未保存来源版本快照'
        purchase_chain=[['采购需求','供应商报价','采购订单','订单版本','供应商采购档案','订单变更','预算预检','预算单号','本订单预算承诺','预算可用额度','预算异常','收货单','收货版本','收货数量','退货数量','净收货数量','开票数量','入库流水数','入库流水数量','入库流水ID','入库流水金额','退货库存流水数','退货库存流水数量','退货库存流水ID','退货库存流水金额','退货单','原预付','预付资金凭据','预付退回','预付核销','应付发票','付款登记','付款资金凭据','退款对应原付款','旧退款','三单匹配','链路状态','订单含税金额','预付款净额','收货净额','退货金额','应付金额','发票净额','收货暂估净额','未开票净额','发票价差','贷项抵减','已付款净额','总账凭证','凭证来源版本','来源版本快照','业务日期顺序异常','供应商一致性异常','断链问题','计入依据']]+[
            [x.get('requisition_code','') or '无需求',x.get('quotation_code','') or '无报价',x['order_code'],x['order_version'],x.get('supplier_profile_label','未补充供应商采购档案'),'、'.join(x.get('change_codes',[])) or '无变更',x.get('budget_decision','待核对'),'、'.join(x.get('budget_codes',[])) or '无已批准预算',Decimal(x.get('budget_matched_amount','0.00')),Decimal(x.get('budget_remaining','0.00')),'；'.join(x.get('budget_problems',[])) or '当前预算可核对',x.get('receipt_code','') or '未收货',x.get('receipt_version','') or '',
             Decimal(x.get('receipt_quantity','0.0000')),Decimal(x.get('returned_quantity','0.0000')),Decimal(x.get('net_receipt_quantity','0.0000')),Decimal(x.get('billed_quantity','0.0000')),len(x.get('stock_move_ids',[])),Decimal(x.get('stock_move_quantity','0.0000')),'、'.join(x.get('stock_move_ids',[])) or '无库存流水',Decimal(x.get('stock_move_value','0.00')),len(x.get('return_stock_move_ids',[])),Decimal(x.get('return_stock_move_quantity','0.0000')),'、'.join(x.get('return_stock_move_ids',[])) or '无退货库存流水',Decimal(x.get('return_stock_move_value','0.00')),'、'.join(x.get('return_codes',[])) or '无退货','、'.join(x.get('advance_codes',[])) or '无预付','、'.join(x.get('advance_references',[])) or '—','、'.join(x.get('advance_refund_codes',[])) or '无预付退回','、'.join(x.get('advance_application_codes',[])) or '无预付核销','、'.join(x.get('bill_codes',[])) or '未开票',
             '、'.join(x.get('payment_codes',[])) or '未登记','、'.join(x.get('payment_references',[])) or '—','、'.join(x.get('payment_origins',[])) or '—','、'.join(x.get('legacy_refund_codes',[])) or '无旧退款',x.get('three_way_status','待核对'),x['stage'],Decimal(x['ordered_total']),Decimal(x.get('prepayment_total','0.00')),Decimal(x['received_value']),
             Decimal(x.get('returned_value','0.00')),Decimal(x['billed_total']),Decimal(x.get('billed_net_total','0.00')),Decimal(x.get('clearing_net_total','0.00')),Decimal(x.get('unbilled_net','0.00')),Decimal(x.get('invoice_price_variance','0.00')),Decimal(x.get('credited_total','0.00')),Decimal(x['paid_total']),
              chain_journals(x),chain_journal_versions(x),chain_versions(x),
             '；'.join(x.get('date_order_problems',[])) or '当前日期顺序可核对',
             '；'.join(x.get('supplier_problems',[])) or '当前供应商关系可核对',
             '；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('purchase_chain',{}).get('items',[])]
        purchase_source_integrity=[['类型','编号','状态','发生日期','读取版本','跨期间来源','来源记录','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('version',''),
             '是' if x.get('cross_period') else '否','、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前采购来源可核对',x.get('basis','')]
            for x in s.get('purchase_source_integrity',{}).get('items',[])]
        sales_chain=[['销售订单','客户','订单版本','订单变更','交付单','交付版本','交付数量','退回数量','开票数量','交付金额','退回金额','开票金额','客户收退款净额','应收未收','销售发票','销售退回','客户收退款','资金凭据','原资金关联','链路状态','总账凭证','凭证来源版本','断链问题','计入依据']]+[
            [x['order_code'],x['customer'],x['order_version'],'、'.join(x.get('change_codes',[])) or '无变更',x.get('delivery_code','') or '未交付',x.get('delivery_version','') or '',Decimal(x.get('delivery_quantity','0.0000')),Decimal(x.get('returned_quantity','0.0000')),Decimal(x.get('invoiced_quantity','0.0000')),
             Decimal(x.get('delivered_value','0.00')),Decimal(x.get('returned_value','0.00')),Decimal(x.get('invoiced_total','0.00')),Decimal(x.get('collected_total','0.00')),Decimal(x.get('outstanding','0.00')),
             '、'.join(x.get('invoice_codes',[])) or '未开票','、'.join(x.get('return_codes',[])) or '无退回','、'.join(x.get('collection_codes',[])) or '未收款','、'.join(x.get('collection_references',[])) or '—','、'.join(x.get('native_cash_link_codes',[])) or '未关联',x.get('stage','待核对'),chain_journals({'journal_ids':x.get('journal_ids',{})}),chain_journal_versions(x),
             '；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('sales_chain',{}).get('items',[])]
        sales_source_integrity=[['类型','编号','状态','发生日期','读取版本','总账凭证来源版本','来源记录','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('version',''),
             x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',
             '、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前销售来源可核对',x.get('basis','')]
            for x in s.get('sales_source_integrity',{}).get('items',[])]
        sales_reversal_integrity=[['类型','原单号','状态','原日期','冲销日期','原凭证','原凭证来源版本','反向凭证','反向凭证来源版本','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('void_posting_date',''),
             x.get('journal_id','') or '无',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',x.get('reversal_journal_id','') or '无',x.get('reversal_journal_source_version') if x.get('reversal_journal_source_version') is not None else '历史缺来源版本','；'.join(x.get('problems',[])) or '当前销售冲销关系可核对',x.get('basis','')]
            for x in s.get('sales_reversal_integrity',{}).get('items',[])]
        finance_reversal_integrity=[['职能类型','原单号','状态','原日期','冲销日期','原凭证','原凭证来源版本','反向凭证','反向凭证来源版本','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('void_posting_date',''),
             x.get('journal_id','') or '无',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',x.get('reversal_journal_id','') or '无',x.get('reversal_journal_source_version') if x.get('reversal_journal_source_version') is not None else '历史缺来源版本','；'.join(x.get('problems',[])) or '当前职能冲销关系可核对',x.get('basis','')]
            for x in s.get('finance_reversal_integrity',{}).get('items',[])]
        expense_chain=[['费用入账','原报销申请','报销人','申请名称','核准金额','付款合计','退款合计','已付款净额','应付未付','资金入账','资金凭据','原件数','链路状态','总账凭证','凭证来源版本','断链问题','计入依据']]+[
            [x['code'],x.get('native_claim_code',''),x.get('claimant',''),x.get('title',''),Decimal(x.get('total','0.00')),Decimal(x.get('payment_total','0.00')),Decimal(x.get('refund_total','0.00')),Decimal(x.get('paid','0.00')),Decimal(x.get('outstanding','0.00')),
             '、'.join(x.get('settlement_codes',[])) or '未付款','、'.join(x.get('payment_references',[])) or '—',x.get('native_original_count',0),x.get('stage','待核对'),chain_journals({'journal_ids':x.get('journal_ids',{})}),chain_journal_versions(x),'；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('expense_chain',{}).get('items',[])]
        expense_source_integrity=[['费用入账','状态','发生日期','原报销','预算预留','核准金额','已付款','退款','总账凭证来源版本','资金单','来源记录','异常','计入依据']]+[
            [x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('native_claim_code','') or x.get('native_claim_id',''),
             x.get('budget_commitment_id','') or '无',Decimal(x.get('total','0.00')),Decimal(x.get('paid','0.00')),Decimal(x.get('refund','0.00')),
             x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',
             '、'.join(x.get('settlement_codes',[])) or '无资金','、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前报销来源可核对',x.get('basis','')]
            for x in s.get('expense_source_integrity',{}).get('items',[])]
        asset_chain=[['资产编号','资产名称','资本化单','折旧单','处置单','资产原值','累计折旧','账面净值','残值','处置收入','状态','总账凭证','凭证来源版本','断链问题','计入依据']]+[
            [x['code'],x['title'],x['acquisition_code'],'、'.join(x.get('depreciation_codes',[])) or '未计提',x.get('disposal_code') or '未处置',Decimal(x.get('cost','0.00')),Decimal(x.get('depreciation','0.00')),Decimal(x.get('carrying_value','0.00')),Decimal(x.get('residual_value','0.00')),Decimal(x.get('disposal_proceeds','0.00')),x.get('stage','待核对'),chain_journals({'journal_ids':x.get('journal_ids',{})}),chain_journal_versions(x),'；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('asset_chain',{}).get('items',[])]
        asset_source_integrity=[['资产编号','状态','入账日期','资产入账','总账凭证来源版本','折旧单','处置单','维修应付','维修资金','来源记录','异常','计入依据']]+[
            [x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('acquisition_code',''),
             x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',
             '、'.join(x.get('depreciation_codes',[])) or '无折旧','、'.join(x.get('disposal_codes',[])) or '无处置',
             '、'.join(x.get('repair_codes',[])) or '无维修应付','、'.join(x.get('repair_payment_codes',[])) or '无维修资金',
             '、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前资产来源可核对',x.get('basis','')]
            for x in s.get('asset_source_integrity',{}).get('items',[])]
        payroll_chain=[['工资入账','核准汇总','工资月份','工资净额应付','待缴应付','其他扣款应付','工资已付','待缴已付','其他扣款已付','状态','资金登记','重复资金凭据','总账凭证','凭证来源版本','断链问题','计入依据']]+[
            [x['code'],x.get('release_code',''),x.get('payroll_period',''),Decimal(x.get('net_due','0.00')),Decimal(x.get('withheld_due','0.00')),Decimal(x.get('other_due','0.00')),Decimal(x.get('salary_paid','0.00')),Decimal(x.get('withheld_paid','0.00')),Decimal(x.get('other_paid','0.00')),x.get('stage','待核对'),'、'.join(x.get('settlement_codes',[])) or '未付款','、'.join(x.get('duplicate_payment_references',[])) or '—',chain_journals({'journal_ids':x.get('journal_ids',{})}),chain_journal_versions(x),'；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('payroll_chain',{}).get('items',[])]
        service_chain=[['履约单','原往来','对方','方向','履约名称','履约金额','抵减','已结算资金','非现金差额','未结','状态','抵减单','资金单','预付核销','总账凭证','凭证来源版本','断链问题','计入依据']]+[
            [x['code'],x.get('native_obligation_code',''),x.get('party',''),'应付' if x.get('direction')=='payable' else '应收',x.get('title',''),Decimal(x.get('total','0.00')),Decimal(x.get('credit','0.00')),Decimal(x.get('paid','0.00')),Decimal(x.get('settlement','0.00')),Decimal(x.get('outstanding','0.00')),x.get('stage','待核对'),'、'.join(x.get('credit_codes',[])) or '无抵减','、'.join(x.get('cash_codes',[])) or '无资金','、'.join(x.get('advance_codes',[])) or '无预付核销',chain_journals({'journal_ids':x.get('journal_ids',{})}),chain_journal_versions(x),'；'.join(x.get('problems',[])) or '当前链路关系可核对',x['basis']]
            for x in s.get('service_chain',{}).get('items',[])]
        service_source_integrity=[['履约单','状态','日期','原往来','版本','总账凭证来源版本','抵减单','资金单','预付核销','非现金结算','来源记录','异常','计入依据']]+[
            [x.get('code',''),STATES.get(x.get('status',''),x.get('status','')),x.get('posting_date',''),x.get('native_obligation_code',''),x.get('native_obligation_version',''),
             x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',
             '、'.join(x.get('credit_codes',[])) or '无抵减','、'.join(x.get('cash_codes',[])) or '无资金','、'.join(x.get('advance_codes',[])) or '无预付核销','、'.join(x.get('settlement_codes',[])) or '无非现金',
             '、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前服务来源可核对',x.get('basis','')]
            for x in s.get('service_source_integrity',{}).get('items',[])]
        voucher_gl=[['凭证编号','记账日期','状态','来源类型','来源单号','来源版本','借方合计','贷方合计','凭证分录数','总账明细数','异常','核对依据']]+[
            [x['journal_code'],x['posting_date'],STATES.get(x.get('status'),x.get('status','')),LABELS.get(x.get('source_kind','').removeprefix('erp_business_'),x.get('source_kind','')),x.get('source_code',''),x.get('source_version') or '历史缺来源版本',Decimal(x['debit']),Decimal(x['credit']),x['entry_count'],x['gl_entry_count'],'；'.join(x.get('problems',[])) or '当前凭证、来源原单和总账明细可核对',x['basis']]
            for x in s.get('voucher_gl_integrity',{}).get('items',[])]
        included=[["单据类型","原单编号","读取版本","发生日期","计入依据"]]+[
            [LABELS.get(x["kind"],"业务单据"),x["code"],x["version"],x["date"],x["basis"]] for x in s["included"]]
        excluded=[["单据类型","原单编号","读取版本","当前办理状态","排除原因"]]+[
            [LABELS.get(x["kind"],"业务单据"),x["code"],x["version"],STATES.get(x["status"],"待核对"),x["reason"]]
            for x in s["excluded"]]
        links=[["本单编号","本单读取版本","关联关系","来源类型","来源单号","来源读取版本","本单保存的来源版本"]]+[
            [x["from_code"],x["from_version"],x["relationship"],LABELS.get(x["to_kind"],"业务单据"),
             x["to_code"],x["to_version"],x["saved_source_version"] if x["saved_source_version"] is not None else "未单独记录"]
            for x in s.get("source_links",[])]
        assets=[["资产编号","资产名称","原值","累计折旧","账面净值","状态","组织","供应商","项目","成本中心"]]+[
            [x["code"],x["title"],Decimal(x["cost"]),Decimal(x["depreciation"]),Decimal(x["carrying_value"]),
             STATES.get(x["status"],"待核对"),*[(((x.get("references") or {}).get(k) or {}).get("name","")) for k in DIMENSIONS]] for x in s.get("assets",[])]
        repair_costs=[["维修记录","资产编号","资产名称","维修服务方","送修日期","完成日期","维修费用","ERP应付金额","ERP待审批金额","ERP已付款净额","ERP待付款","未关联费用","ERP应付单","ERP付款/退款单","结果","来源资产版本","证据原件","状态","异常","计入依据"]]+[
            [x.get("id",""),x["asset_code"],x["title"],x.get("vendor","") or "未登记",x.get("repair_started") or "待补齐",x.get("repair_closed") or "待补齐",
             Decimal(x["cost"]),Decimal(x.get("erp_posted_accrual_amount","0.00")),Decimal(x.get("erp_pending_accrual_amount","0.00")),Decimal(x.get("erp_paid","0.00")),Decimal(x.get("erp_outstanding","0.00")),Decimal(x.get("unlinked_cost","0.00")),
             '、'.join(x.get("erp_accrual_codes",[])) or "无",'、'.join(x.get("erp_payment_codes",[])) or "无",x.get("outcome","") or "待核对",x.get("native_asset_version",""),'、'.join(x.get("evidence_ids",[])),x.get("status","待核对"),'；'.join(x.get("problems",[])) or "当前维修来源与ERP关联可核对",x["basis"]]
            for x in s.get("repair_costs",[])]
        repair_accruals=[["应付单号","资产编号","资产名称","维修记录","维修服务方","记账日期","金额","已付款","已退款","应付未付","状态","总账凭证","组织","供应商","项目","成本中心"]]+[
            [x["code"],x["asset_code"],x["asset_title"],x["repair_id"],x["vendor"],x["posting_date"],Decimal(x["amount"]),
             Decimal(x.get("paid","0.00")),Decimal(x.get("refunded","0.00")),Decimal(x.get("outstanding","0.00")),
             STATES.get(x["status"],x["status"]),x.get("journal_id",""),
             *[(((x.get("references") or {}).get(k) or {}).get("name","")) for k in DIMENSIONS]]
            for x in s.get("repair_accruals",[])]
        asset_inventories=[["盘点批次ID","盘点版本","盘点批次","开始日期","截止日期","状态","资产数","已盘点","差异数","未解决差异","计入依据"]]+[
            [x["id"],x["version"],x["title"],x["started_on"],x.get("finished_on") or x["due"],
             "进行中" if x["status"]=="open" else "已结束" if x["status"]=="closed" else "已取消",
             x["asset_count"],x["counted_count"],x["mismatch_count"],x["unresolved_count"],x["basis"]]
            for x in s.get("asset_inventories",[])]
        asset_inventory_items=[["盘点批次ID","盘点批次","盘点版本","资产编号","资产名称","核对状态","是否有差异","差异是否已处理","组织","供应商","项目","成本中心"]]+[
            [batch["id"],batch["title"],batch["version"],item["asset_code"],item["title"],item["count_status"],
             "是" if item["mismatch"] else "否","是" if item["resolved"] else "否",
             *[(item["references"].get(k) or {}).get("name","") for k in DIMENSIONS]]
            for batch in s.get("asset_inventories",[]) for item in batch.get("items",[])]
        expenses=[["费用入账单","原报销编号","申请名称","报销人","核准已入账费用","已入账付款净额","应付未付","组织","供应商","项目","成本中心","计入依据"]]+[
            [x["code"],x["native_claim_code"],x["title"],x["claimant"],Decimal(x["total"]),Decimal(x["paid"]),Decimal(x["outstanding"]),
             *[(((x.get("references") or {}).get(k) or {}).get("name","")) for k in DIMENSIONS],"原报销核准金额；只累计有效资金凭证，冲销按其记账日期扣回"] for x in s.get("expenses",[])]
        native_links=[["入账单号","原报销编号","原报销标识","读取原单版本","核准依据摘要","资金凭据编号","资金记录标识","读取资金版本","资金归属标识"]]
        for item in s.get("expense_source_records",[]):
            d=item["data"]
            native_links.append([d["code"],d["native_claim_code"],d["native_claim_id"],d.get("native_claim_version","见费用入账单"),
                d["native_basis"],d.get("native_cash_reference",""),d.get("native_cash_id",""),
                d.get("native_cash_version",""),d.get("native_allocation_id","")])
        employee_advance_chain_rows=[['发放凭证','申请编号','实际付款日期','记账日期','实际发放','账面应收','员工应收ID','总账凭证','凭证来源版本','阶段','异常','计入依据']]+[
            [x.get('code',''),x.get('request_code',''),x.get('actual_on',''),x.get('posting_date',''),Decimal(x.get('funded','0.00')),Decimal(x.get('book_balance','0.00')),x.get('obligation_id',''),x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本',x.get('stage','待核对'),'；'.join(x.get('problems',[])) or '当前来源可核对',x.get('basis','')]
            for x in s.get('employee_advance_chain',{}).get('items',[])]
        employee_advance_chain_rows.extend([['原员工借款待明确采用',x.get('code',''),x.get('booked_on',''),'','','','','未形成','历史缺来源版本','原历史来源待核对','；'.join(x.get('problems',[])),s.get('employee_advance_chain',{}).get('basis','')]
            for x in s.get('employee_advance_chain',{}).get('unmapped',[])])
        employee_advance_source_rows=[['类型','绑定或原单号','状态','日期','原生借款ID','员工ID','总账凭证','凭证来源版本','来源记录','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),x.get('status',''),x.get('posting_date',''),x.get('loan_id',''),x.get('employee_id',''),x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','、'.join(x.get('source_ids',[])) or '无','；'.join(x.get('problems',[])) or '当前员工借款来源可核对',x.get('basis','')]
            for x in s.get('employee_advance_source_integrity',{}).get('items',[])]
        payroll_receipt_rows=[['工资入账单','核准汇总ID','工资月份','来源可读','已核准到账','已关联','未关联','零净额','已关联净额','未关联原因分布','异常','计入依据']]+[
            [x.get('code',''),x.get('release_id',''),x.get('payroll_period',''),'是' if x.get('available') else '否',x.get('receipt_count',0),x.get('linked_count',0),x.get('unlinked_count',0),x.get('zero_net_count',0),Decimal(x.get('linked_net_paid','0.00')),'；'.join(str(k)+'：'+str(v)+' 条' for k,v in (x.get('unlinked_reasons') or {}).items()) or '—','；'.join(x.get('problems',[])) or '当前到账来源可核对',x.get('basis','')]
            for x in s.get('payroll_receipt_audit',{}).get('items',[])]
        supplier_refund_rows=[['退款单','退款日期','退款金额','供应商','银行凭据','银行科目','原付款','原付款版本','总账凭证','凭证来源版本','异常','计入依据']]+[
            [x.get('code',''),x.get('posting_date',''),Decimal(x.get('amount','0.00')),(x.get('supplier_reference') or {}).get('name','') or x.get('supplier_id',''),x.get('bank_reference','') or '—',x.get('bank_account','') or '—','、'.join(x.get('original_payment_codes',[])) or '未关联','、'.join(str(v) for v in x.get('original_payment_versions',[]) if v is not None) or '—',x.get('journal_id') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','；'.join(x.get('problems',[])) or '当前退款来源可核对',x.get('basis','')]
            for x in s.get('supplier_refund_audit',{}).get('items',[])]
        purchase_payment_rows=[['类型','办理单号','日期','状态','方向','金额','供应商','供应商ID','银行凭据','银行科目','退款对应原付款','付款更正原单','付款更正原版本','原预付款版本','应付发票版本','原资金关联','总账凭证','凭证来源版本','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),x.get('posting_date',''),STATES.get(x.get('status',''),x.get('status','待核对')),x.get('direction',''),Decimal(x.get('amount','0.00')),
             (x.get('supplier_reference') or {}).get('name','') or x.get('supplier_id',''),x.get('supplier_id',''),x.get('bank_reference','') or '—',x.get('bank_account','') or '—','、'.join(x.get('refund_of_codes',[])) or '—',x.get('correction_of_code') or '—',x.get('correction_of_version') if x.get('correction_of_version') is not None else '—',x.get('advance_version','') or '—','、'.join(str(v) for v in x.get('bill_versions',[]) or ([x.get('bill_version')] if x.get('bill_version') is not None else [])) or '—',
             '、'.join(x.get('native_cash_link_codes',[])) or '未关联',x.get('journal_id','') or '未记账',x.get('journal_source_version') if x.get('journal_source_version') is not None else '历史缺来源版本','；'.join(x.get('problems',[])) or '当前采购资金关系可核对',x.get('basis','')]
            for x in s.get('purchase_payment_integrity',{}).get('items',[])]
        purchase_advance_rows=[['原资金单','读取版本','原订单','供应商','预付日期','原预付金额','累计核销','未用预付款','退款金额','退款单','核销单','银行凭据','ERP原资金','总账凭证','凭证来源版本','计入依据']]+[
            [x.get('code',''),x.get('version',''),x.get('order_code',''),x.get('supplier',''),x.get('posting_date',''),Decimal(x.get('total','0.00')),Decimal(x.get('applied','0.00')),Decimal(x.get('unused','0.00')),Decimal(x.get('refund_total','0.00')),
             '、'.join(x.get('refund_codes',[])) or '无退款','、'.join(x.get('application_codes',[])) or '无核销',x.get('bank_reference','') or '—','、'.join(x.get('native_cash_link_codes',[])) or '未关联','、'.join(x.get('journal_ids',[])) or '未记账','、'.join(str(v.get('journal_id',''))+'：'+(str(v.get('version')) if v.get('version') is not None else '历史缺来源版本') for v in x.get('journal_source_versions',[])) or '—',
             '原预付、核销、退款、原资金和总账凭证均按保留来源读取，不新增资金事实']
            for x in s.get('purchase_advances',[])]
        purchase_reversal_rows=[['类型','原单号','状态','原日期','冲销日期','跨期间更正','原凭证','原凭证来源版本','反向凭证','反向凭证来源版本','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),x.get('status',''),x.get('posting_date',''),x.get('void_posting_date',''),
             '是' if x.get('cross_period') else '否',x.get('journal_id','') or '无',x.get('journal_source_version') or '历史缺来源版本',x.get('reversal_journal_id','') or '无',x.get('reversal_journal_source_version') or '历史缺来源版本','；'.join(x.get('problems',[])) or '当前冲销关系可核对',x.get('basis','')]
            for x in s.get('purchase_reversal_integrity',{}).get('items',[])]
        purchase_change_rows=[['变更单','原订单','状态','生效日期','跨期间更正','申请原版本','生效后版本','新报价','异常','计入依据']]+[
            [x.get('code',''),x.get('order_code') or x.get('order_id',''),x.get('status',''),x.get('effective_on',''),
             '是' if x.get('cross_period') else '否',x.get('source_version',''),x.get('result_order_version',''),x.get('new_quotation_id','') or '无','；'.join(x.get('problems',[])) or '当前变更关系可核对',x.get('basis','')]
            for x in s.get('purchase_change_integrity',{}).get('items',[])]
        purchase_settlement_rows=[['差额单','原应付单','状态','日期','方向','金额','核对编号','总账凭证','凭证来源版本','异常','计入依据']]+[
            [x.get('code',''),x.get('target_code',''),x.get('status',''),x.get('posting_date',''),x.get('direction',''),Decimal(x.get('amount','0.00')),
             x.get('reference',''),x.get('journal_id','') or '未记账',x.get('journal_source_version') or '历史缺来源版本','；'.join(x.get('problems',[])) or '当前结算关系可核对',x.get('basis','')]
            for x in s.get('purchase_settlement_integrity',{}).get('items',[])]
        bill_correction_rows=[['更正申请','原应付发票','原版本','状态','更正发票号','更正记账日期','替换发票','原反向凭证','异常','计入依据']]+[
            [row['data'].get('code',''),row['data'].get('target_code',''),row['data'].get('target_version',''),
             STATES.get(row['data'].get('status',''),row['data'].get('status','待核对')),row['data'].get('invoice_number',''),
             row['data'].get('posting_date',''),row['data'].get('replacement_code','') or '尚未替换',
             row['data'].get('reversal_journal_id','') or '尚未冲销','保留原发票和更正审批记录，替换结果按原凭证链核对','原应付发票更正记录独立保存，不重复计算付款或退货']
            for row in s.get('bill_correction_records',[])]
        stock_correction_rows=[['更正申请','原库存单','原版本','状态','更正类型','更正记账日期','替换库存单','原反向凭证','异常','计入依据']]+[
            [row['data'].get('code',''),row['data'].get('target_code',''),row['data'].get('target_version',''),
             STATES.get(row['data'].get('status',''),row['data'].get('status','待核对')),
             {'issue':'领用出库','loss':'盘亏','transfer':'仓库调拨','gain':'盘盈','opening':'期初库存'}.get(row['data'].get('operation',''),row['data'].get('operation','')),
             row['data'].get('posting_date',''),row['data'].get('replacement_code','') or '尚未替换',
             row['data'].get('reversal_journal_id','') or '尚未冲销','保留原库存单、库存流水和更正审批记录，替换结果按库存和总账链路核对','原库存单更正记录独立保存，不重复计算原库存流水']
            for row in s.get('stock_correction_records',[])]
        cash_link_rows=[['来源类型','编号','金额','异常','计入依据']]+[
            [x.get('kind',''),x.get('code',''),Decimal(x.get('amount','0.00')),'；'.join(x.get('problems',[])) or '当前资金关联可核对',x.get('basis','')]
            for x in s.get('cash_link_audit',{}).get('items',[])]
        close_integrity=s.get('financial_close_integrity',{})
        financial_close_rows=[['月份','试算平衡','报表差额','期末来源可结账','期末待处理数','已记账损益结转数','结转单号','结转凭证来源版本','异常','计入依据'],
            [close_integrity.get('month',''), '是' if close_integrity.get('trial_balanced') else '否', Decimal(close_integrity.get('statement_difference','0.00')), '是' if close_integrity.get('period_ready') else '否', close_integrity.get('period_pending_count',0), close_integrity.get('profit_close_count',0), '、'.join(close_integrity.get('profit_close_codes',[])) or '未形成', close_integrity.get('profit_close_journal_source_version') if close_integrity.get('profit_close_journal_source_version') is not None else '历史缺来源版本', '；'.join(close_integrity.get('problems',[])) or '当前结账链路可核对', close_integrity.get('basis','')]]
        sales_change_sheets=self.sale_order_change_report_sheets(s);sale_advance_sheets=self.sale_advance_report_sheets(s)
        return [("中文汇总",summary),("科目余额",trial),("总账明细",ledger),('凭证总账完整性',voucher_gl),('库存价值完整性',inventory_valuation_rows),('库存更正来源完整性',stock_correction_integrity_rows),("应付账龄",payable),('供应商结算汇总',supplier_settlement),('采购连续链路',purchase_chain),('采购来源完整性',purchase_source_integrity),('销售连续链路',sales_chain),('销售来源完整性',sales_source_integrity),('销售冲销完整性',sales_reversal_integrity),('职能冲销完整性',finance_reversal_integrity),('报销连续链路',expense_chain),('报销来源完整性',expense_source_integrity),('固定资产连续链路',asset_chain),('资产来源完整性',asset_source_integrity),('工资连续链路',payroll_chain),('服务履约连续链路',service_chain),('服务来源完整性',service_source_integrity),('收货暂估核对',grni_rows),('进项税核对',input_tax_rows),('销项税核对',output_tax_rows),('应付发票原件',bill_evidence),
                ('客户应收',[["交付单号","客户","到期日","交付金额","退回抵减","已收净额","非现金结算差额","应收未收","待退款","逾期天数"]]+[
                    [x['code'],x['customer'],x['due_date'],Decimal(x['total']),Decimal(x['credit']),Decimal(x['collected']),
                     Decimal(x.get('settlement','0')),Decimal(x['outstanding']),Decimal(x['refund_due']),x['overdue_days']] for x in s.get('receivables',[])]),
                 ("库存批次",stock),('库存流水',movements),('原生耗材库存与盘点',native_inventory_rows),('原生库存调整',native_inventory_adjustments),('原生采购桥接',native_purchase_rows),('银行对账批次',bank_batches),('银行对账流水',bank_rows),('银行对账ERP关联',bank_links),("固定资产",assets),("资产盘点",asset_inventories),("资产盘点明细",asset_inventory_items),("报销应付款",expenses),("报销原单关联",native_links),
                 ("原单关联",links),("资产维修费用来源",repair_costs),("资产维修费用应付",repair_accruals),("计入依据",included),("排除原因",excluded),
                ('薪资应付款',[["入账单号","核准汇总","工资月份","收入总额","减少费用扣款","单位承担部分","费用入账合计","应付净额","待缴总额","工资已付净额","已缴净额","工资未付","人员款项待缴","其他扣款待结算总额","其他扣款已付净额","其他扣款未结算","工资到账来源状态","工资到账核对数","已关联到账数","待关联到账数","已关联到账净额","计入依据"]]+[
                    [x['code'],x['release_code'],x['payroll_period'],*[Decimal(x[k]) for k in ('gross','expense_reduction','employer_contribution','expense_total','net','withheld_due','salary_paid','withheld_paid','salary_outstanding','withheld_outstanding')],*[Decimal(x.get(k,'0.00')) for k in ('other_deductions','other_paid','other_outstanding')], '可读取' if x.get('receipt_source_available') else '暂不可读',x.get('receipt_count',0),x.get('receipt_linked_count',0),x.get('receipt_unlinked_count',0),Decimal(x.get('receipt_linked_net_paid','0.00')),x.get('basis','')] for x in s.get('payroll',[])]),
                ('员工借款发放应收',[["发放凭证原单","申请编号","原申请ID","申请家族","采用核准版本","实际付款日期","记账日期","实际发放","账面应收","原员工往来ID","待核对事项","计入依据"]]+[
                    [x['code'],x['request_code'],x['request_id'],x['request_root'],x['approved_version'],x['actual_on'],x['posting_date'],Decimal(x['funded']),Decimal(x['book_balance']),x['obligation_id'],'；'.join(x['source_problems']),x['basis']] for x in s.get('employee_advances',[])]),
                  ('员工借款连续链路',employee_advance_chain_rows),('员工借款来源完整性',employee_advance_source_rows),('工资到账来源核对',payroll_receipt_rows),('供应商退款来源核对',supplier_refund_rows),('采购付款与预付款核对',purchase_payment_rows),('采购预付款连续明细',purchase_advance_rows),('采购冲销与反向凭证核对',purchase_reversal_rows),('采购订单变更核对',purchase_change_rows),('应付发票更正核对',bill_correction_rows),('库存单更正核对',stock_correction_rows),('销售订单变更核对',sales_change_sheets[0][1]),('销售订单变更前后对照',sales_change_sheets[1][1]),('客户预收余额',sale_advance_sheets[0][1]),('客户预收核销退款关联',sale_advance_sheets[1][1]),('采购非现金结算核对',purchase_settlement_rows),('银行资金关联核对',cash_link_rows),('财务结账完整性',financial_close_rows),
                ('原员工借款来源待关联',[["原记录ID","原编号","原发生日期","待核对事项"]]+[[x['id'],x['code'],x['booked_on'],x['issue']] for x in s.get('employee_advance_unmapped',[])]),
                ('已采用旧员工借款',[["采用记录","原员工往来ID","员工ID","原金额","当前余额","依据校验","状态"]]+[[x['adoption_id'],x['loan_id'],x['employee_id'],Decimal(x['amount']),Decimal(x['remaining']),x['basis_sha256'],x['status']] for x in s.get('employee_advance_legacy_adoptions',[])]),
                ('薪资核准来源',[["入账单号","核准汇总ID","核准汇总单号","来源版本","汇总内容校验","工资月份","来源审批人","来源审批账号"]]+[
                    [r['data']['code'],r['data']['release_id'],r['data']['release_code'],r['data']['release_version'],r['data']['release_summary_sha256'],r['data']['payroll_period'],
                     r['data']['release_approval']['display_name'],r['data']['release_approval']['username']] for r in s.get('payroll_source_records',[])]),
                ('服务履约往来',[["履约单号","原往来编号","对方","方向","实际履约日期","约定到期日","本次核准","已抵减","会计资金与预付核销净额","非现金结算差额","未结净额","计入依据"]]+[
                    [x['code'],x['native_obligation_code'],x['party'],'应付' if x['direction']=='payable' else '应收',x['performance_on'],x['due_date'],
                     *[Decimal(x.get(k,'0')) for k in ('total','credit','paid','settlement','balance')],x['basis']] for x in s.get('services',[])]),
                ('服务履约原单',[["履约单号","原往来ID","原往来编号","选择来源版本","审批观察版本","原约定内容校验","原审批账号","合同或本地依据"]]+[
                    [r['data']['code'],r['data']['native_obligation_id'],r['data']['native_obligation_code'],r['data']['native_obligation_version'],r['data'].get('approval_source_version',''),
                     r['data']['native_basis'],r['data']['native_approval']['actor'],r['data']['source_summary']['label']] for r in s.get('service_source_records',[])])]+self.budget_report_sheets(s)+self.financial_cost_report_sheets(s)+self.financial_statement_sheets(s)+self.profit_close_report_sheets(s)+self.period_source_report_sheets(s)+self.native_cash_report_sheets(s)+self.conclusion_report_sheets(s)+self.service_cash_report_sheets(s)+self.order_change_report_sheets(s)+self.purchase_advance_report_sheets(s)+self.settlement_report_sheets(s)

    @staticmethod
    def report_markdown(snapshot,sheets):
        def cell(x):
            value=str(x).replace("\n"," ").replace("\r"," ")
            for character in "\\|[]<>":
                value=value.replace(character,"\\"+character)
            return value
        result=["# 企业业务与总账报告","",
            "期间："+snapshot["date_from"]+" 至 "+snapshot["date_to"],""]
        for title,rows in sheets:
            result.extend(["## "+title,"","| "+" | ".join(cell(x) for x in rows[0])+" |",
                           "| "+" | ".join("---" for _ in rows[0])+" |"])
            result.extend("| "+" | ".join(cell(x) for x in row)+" |" for row in rows[1:])
            result.append("")
        return "\n".join(result)

    @staticmethod
    def report_html(sheets):
        sections=[]
        for name,rows in sheets:
            body="".join("<tr>"+"".join("<th>"+escape(str(v))+"</th>" for v in rows[0])+"</tr>")
            body+="".join("<tr>"+"".join("<td>"+escape(str(v))+"</td>" for v in row)+"</tr>" for row in rows[1:])
            sections.append("<h2>"+escape(name)+"</h2><table>"+body+"</table>")
        return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                'content="default-src \'none\'; style-src \'unsafe-inline\'"><title>采购与财务中文报告</title>'
                '<style>body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#202020}table{border-collapse:collapse;width:100%;margin-bottom:24px}'
                'th,td{text-align:left;border-bottom:1px solid #ddd;padding:8px;vertical-align:top}h1{font-size:24px}h2{font-size:18px}</style>'
                '<h1>采购、库存、应付、付款与总账报告</h1>'+"".join(sections)+'</html>')

