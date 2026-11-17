"""Additional expense-budget origins tied to immutable business/GL facts.

This is first-party integration. A source return reduces only its own cost lot;
unlinked expense credits and independent gains never enlarge another allowance.
"""
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal

from core.store import Conflict
from .repository import PREFIX,DIMENSIONS
from .upstream_rules import ZERO,UNIT,decimal,money

COST_ROOTS={'native_cash_journal','manual_journal','stock_document','asset_depreciation','asset_disposal','asset_repair_accrual','bill','sale_delivery'}
COST_CHILDREN={'return','sale_return','native_cash_journal','native_cash_link'}
EXPECTED_PURPOSES={'bill':{'purchase_variance'},'return':{'purchase_variance'},
    'sale_delivery':{'cost_of_sales'},'sale_return':{'cost_of_sales'},'stock_document':{'expense','stock_adjustment'},
    'asset_depreciation':{'expense'},'asset_disposal':{'asset_disposal'},
    'expense_accrual':{'expense'},'payroll_accrual':{'payroll_expense','payroll_social_expense'},
    'service_accrual':{'expense'},'service_credit':{'expense'},'asset_repair_accrual':{'expense'},'settlement_adjustment':{'settlement_loss'}}


def scope(refs):return tuple((refs.get(k) or {}).get('id') for k in DIMENSIONS)


class FinancialCosts:
    def financial_cost_parts(self,row,accounts):
        kind=row['kind'].removeprefix(PREFIX);d=row['data'];parts=[]
        def add(line_id,value,refs,purpose,description,root_id=None):
            parts.append({'line_id':line_id,'value':value,'references':deepcopy(refs),'purpose':purpose,
                'description':description,'root_id':root_id or row['id']})
        if kind=='manual_journal':
            for line in d['entries']:
                account=accounts.get(line['account'])
                if account is None:raise Conflict('原手工凭证科目缺失，请保留凭证并核对。')
                if account['category']=='expense':add(line['id'],decimal(line['debit'])-decimal(line['credit']),line['dimensions'],line['account'],line['summary'])
        elif kind in {'native_cash_journal','native_cash_link'}:
            slots={x['id']:x for x in d['cash_slots']}
            if d.get('refund_of'):
                for item in d['refund_slices']:
                    slot=slots[item['line_id']];account=accounts.get(item['account'])
                    if account is None:raise Conflict('原资金分类科目缺失，请保留原记录并核对。')
                    if account['category']=='expense':add(item['cost_root_line_id'],decimal(item['amount'])*(1 if slot['counter_debit'] else -1),
                        item['references'],item['account'],slot['summary'],item['cost_root_id'])
            elif kind=='native_cash_journal':
                for slot in d['cash_slots']:
                    account=accounts.get(slot['account'])
                    if account is None:raise Conflict('原资金分类科目缺失，请先核对。')
                    if account['category']=='expense':add(slot['id'],decimal(slot['amount'])*(1 if slot['counter_debit'] else -1),slot['references'],slot['account'],slot['summary'])
        elif kind=='stock_document':
            for line in d['lines']:
                if d['operation'] in {'issue','loss'}:
                    add(line['id'],decimal(line['inventory_net']),d['references'],'expense' if d['operation']=='issue' else 'stock_adjustment',line['item_name'])
                elif d['operation']=='gain':
                    add(line['id'],-decimal(money(decimal(line['quantity'],scale=UNIT)*decimal(line['unit_cost'],scale=UNIT))),d['references'],'stock_adjustment',line['item_name'])
        elif kind=='asset_depreciation':
            for line in d['lines']:add(line['id'],decimal(line['amount']),line['references'],'expense',line['asset_code']+' · '+line['title'])
        elif kind=='asset_disposal':add('asset-disposal',decimal(d['carrying_value'])-decimal(d['proceeds']),d['references'],'asset_disposal',d['asset_code']+' · '+d['title'])
        elif kind=='asset_repair_accrual':
            for line in d['lines']:
                add(line['id'],decimal(line['net']),line['references'],'expense',line['description'])
        elif kind=='bill':
            for line in d['lines']:add(line['id'],decimal(line['net'])-decimal(line['clearing']),line['references'],'purchase_variance',line['item_name'])
        elif kind=='return':
            for line in d['lines']:
                if line.get('bill_id'):add(line['bill_line_id'],-decimal(line['net'])+decimal(line['inventory_net']),line['references'],'purchase_variance',line['item_name'],line['bill_id'])
        elif kind=='sale_delivery':
            for line in d['lines']:
                if line['line_type']=='goods':add(line['id'],decimal(line['inventory_net']),d['references'],'cost_of_sales',line['item_name'])
        elif kind=='sale_return':
            for line in d['lines']:
                if line['line_type']=='goods':add(line['delivery_line_id'],-decimal(line['inventory_net']),line['references'],'cost_of_sales',line['item_name'],line['delivery_id'])
        return parts

    def financial_cost_check_journal(self,row,parts,accounts):
        if row['data']['status']!='posted':return
        if row['kind']==PREFIX+'native_cash_link':
            self.cash_target_slots(self.get(row['data']['target_document_id']),row['data']['bank_account'])
            return
        expected=defaultdict(lambda:ZERO);actual=defaultdict(lambda:ZERO)
        kind=row['kind'].removeprefix(PREFIX)
        for part in parts:expected[(part['purpose'],scope(part['references']))]+=part['value']
        journal_id=row['data'].get('journal_id')
        if journal_id:
            journal=self.get(journal_id,'journal')['data']
            if journal['source_id']!=row['id'] or journal['posting_date']!=row['data']['posting_date'] or journal['status']!='posted':
                raise Conflict('原费用单与会计凭证关联已变化，请保留记录并核对。')
            for entry in journal['entries']:
                account=accounts.get(entry['account'])
                if account is None:raise Conflict('原费用凭证科目缺失，请先核对。')
                if account['category']=='expense':
                    purpose=entry['account'] if kind in {'manual_journal','native_cash_journal'} else account['purpose']
                    actual[(purpose,scope(entry.get('dimensions',{})))]+=decimal(entry['debit'])-decimal(entry['credit'])
        if {k:v for k,v in actual.items() if v}!={k:v for k,v in expected.items() if v}:
            raise Conflict('原费用单与凭证的金额或归属不一致，请保留原单并核对。')

    def financial_cost_sources(self):
        accounts={x['data']['code']:x['data'] for x in self.rows('account')};roots={};excluded=[];positive_ids=set();codes={}
        assigned={x['data']['target_document_id'] for x in self.rows('native_cash_link',status='posted') if x['data'].get('refund_of') and x['data']['target_kind']=='manual_journal'}
        for kind in sorted(COST_ROOTS):
            for row in self.rows(kind):
                d=row['data']
                if d['status'] not in {'pending','posted'} or kind=='native_cash_journal' and d.get('refund_of'):continue
                codes[row['id']]=d['code']
                parts=self.financial_cost_parts(row,accounts);self.financial_cost_check_journal(row,parts,accounts)
                if kind=='manual_journal' and row['id'] in assigned:continue  # expense is reassigned only after the explicit refund link posts
                for part in parts:
                    key=(row['id'],part['line_id'],part['purpose'],scope(part['references']))
                    roots[key]={'row':row,'part':part,'posted_credit':ZERO,'pending_increase':ZERO,'evidence_ids':{row['id']},'positive_children':set()}
        for kind in sorted(COST_CHILDREN):
            for row in self.rows(kind):
                d=row['data']
                if d['status'] not in {'pending','posted'}:continue
                if kind in {'native_cash_journal','native_cash_link'} and not d.get('refund_of'):continue
                if kind=='native_cash_link' and (d['status']!='posted' or d['target_kind']!='manual_journal'):continue
                codes[row['id']]=d['code']
                parts=self.financial_cost_parts(row,accounts);self.financial_cost_check_journal(row,parts,accounts)
                for part in parts:
                    key=(part['root_id'],part['line_id'],part['purpose'],scope(part['references']))
                    target=roots.get(key)
                    if target is None:
                        if part['value']:raise Conflict('费用抵减缺少有效原发票或交付成本，请核对原单。')
                        continue
                    target['evidence_ids'].add(row['id'])
                    if part['value']>0:target['positive_children'].add(row['id'])
                    if d['status']=='posted':target['posted_credit']+=part['value']
                    elif part['value']>0:target['pending_increase']+=part['value']
                    else:excluded.append({'id':row['id'],'code':d['code'],'kind':kind,'date':d['posting_date'],'line_id':part['line_id'],'description':part['description'],'references':part['references'],'amount':money(part['value']),
                        'reason':'待审批原单抵减，仅保留关联，尚不释放原费用预算'})
        # Native asset repair remains an upstream fact.  Only the portion that
        # is not covered by an effective ERP repair accrual is excluded here;
        # the posted accrual itself is already represented by COST_ROOTS and
        # must not be counted a second time.
        if getattr(self,'asset_service',None) is not None:
            for repair in self.asset_repair_costs_at('9999-12-31'):
                amount=decimal(repair.get('unlinked_cost',repair.get('cost','0')))
                if amount<=ZERO:continue
                accrual_codes='、'.join(repair.get('erp_accrual_codes',[])) or '无有效ERP应付'
                excluded.append({'id':repair['asset_id'],'code':repair['asset_code'],'kind':'asset_repair',
                    'date':repair['repair_closed'],'line_id':repair['id'],'description':repair['title']+' · '+(repair.get('vendor') or '未登记维修服务方'),
                    'references':deepcopy(repair.get('references',{})),'amount':money(amount),
                    'reason':f'原生资产维修费用尚有 {money(amount)} 未关联有效 ERP 维修应付；当前不重复计入费用预算，已有应付：{accrual_codes}。请沿维修来源补齐或更正 ERP 费用凭证。'})
        result=[]
        for item in roots.values():
            row=item['row'];d=row['data'];part=item['part'];kind=row['kind'].removeprefix(PREFIX)
            base=part['value'];net=base+item['posted_credit']
            recognized=max(net,ZERO) if d['status']=='posted' else ZERO
            reserved=max(base,ZERO) if d['status']=='pending' else max(net+item['pending_increase'],ZERO)-recognized
            amount=recognized+reserved
            if not amount:
                excluded.append({'id':row['id'],'code':d['code'],'kind':kind,'date':d['posting_date'],'line_id':part['line_id'],'description':part['description'],'references':part['references'],'amount':money(net),
                    'reason':'无正向费用占用；收益、独立费用贷方或零成本不扩张其他预算'})
                continue
            if base>0:positive_ids.add(row['id'])
            positive_ids.update(item['positive_children'])
            result.append({'source_id':row['id'],'source_version':row['version'],'source_code':d['code'],'source_kind':kind,
                'source_date':d['posting_date'],'line_id':part['line_id'],'references':deepcopy(part['references']),
                'reserved':money(reserved),'recognized':money(recognized),'amount':money(amount),
                'basis':'原费用借方逐笔占用；无原单关联贷方不释放额度' if kind=='manual_journal' else '原成本加已核准关联抵减；待审批减少不释放，待审批增加先预留',
                'evidence_ids':sorted(item['evidence_ids']),'cost_purpose':part['purpose'],'description':part['description'],
                'evidence_codes':[codes[x] for x in sorted(item['evidence_ids'])],
                'cost_label':(accounts[part['purpose']]['code']+' · '+accounts[part['purpose']]['name']) if kind in {'manual_journal','native_cash_journal'} else
                    {'expense':'日常费用','stock_adjustment':'存货盘盈盘亏','asset_disposal':'资产处置损益','purchase_variance':'采购价差','cost_of_sales':'销售成本'}[part['purpose']],
                'original_cost':money(base),'posted_credit':money(item['posted_credit'])})
        return {'sources':result,'excluded':excluded,'positive_source_ids':sorted(positive_ids)}

    def financial_cost_coverage(self,source_id=None):
        """Reject new expense-producing emitters until an origin rule exists."""
        accounts={x['data']['code']:x['data'] for x in self.rows('account')}
        for row in self.rows('journal'):
            d=row['data'];kind=d['source_kind'].removeprefix(PREFIX)
            if source_id is not None and d['source_id']!=source_id:continue
            for entry in d['entries']:
                account=accounts.get(entry['account'])
                if account is None:raise Conflict('会计凭证有缺失科目，请保留原凭证并核对。')
                if account['category']!='expense':continue
                if kind=='profit_close':continue  # transfer, never a new cost or budget release
                if d.get('reverses_id'):
                    original=self.get(d['reverses_id'],'journal')
                    if kind!='void_request' or original['data'].get('reversed_by')!=row['id']:raise Conflict('费用冲销来源不完整，请核对原凭证。')
                    continue
                if kind in {'manual_journal','native_cash_journal'}:continue
                if account['purpose'] not in EXPECTED_PURPOSES.get(kind,set()):
                    raise Conflict('费用凭证尚无对应预算来源规则，请保留原单并完成来源接入后再办理。')

    def financial_cost_view(self,date_from,date_to,filters=None):
        data=self.financial_cost_sources()
        data.pop('positive_source_ids',None)
        for key in ('sources','excluded'):
            data[key]=[x for x in data[key] if date_from[:7]<=x.get('source_date',x.get('date'))[:7]<=date_to[:7] and
                (not filters or all((x['references'].get(k) or {}).get('id')==v for k,v in filters.items() if v))]
        return data

    def financial_cost_report_sheets(self,snapshot):
        data=snapshot.get('financial_costs',{});rows=[['原单号','原单类型','原明细','日期','费用用途','原成本或价差','已核准原单调整','待审批占用','当前已核算','当前占用','关联原单','计入依据']]
        excluded=[['原单号','原单类型','原明细','日期','原金额','排除原因']]
        from .reporting import LABELS
        for x in data.get('sources',[]):
            rows.append([x['source_code'],LABELS.get(x['source_kind'],'费用来源'),x['description'],x['source_date'],x['cost_label'],
                *[Decimal(x[k]) for k in ('original_cost','posted_credit','reserved','recognized','amount')],'、'.join(x['evidence_codes']),x['basis']])
        for x in data.get('excluded',[]):excluded.append([x['code'],LABELS.get(x['kind'],'费用来源'),x['description'],x['date'],Decimal(x['amount']),x['reason']])
        return [('其他费用预算来源',rows),('其他费用排除依据',excluded)]
