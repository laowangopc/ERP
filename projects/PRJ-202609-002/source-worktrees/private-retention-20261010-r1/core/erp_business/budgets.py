"""First-party monthly commitment controls over the integrated source ledger.

Native FinancePlanning remains a separate cash plan. This module does not
manufacture a cash entry or a journal. Approved procurement commitments count
once through invoicing; expense controls apply at accounting submission.
All checks and immutable usage receipts share the business command transaction.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from decimal import Decimal
import json

from core.store import Conflict, encoded
from .repository import fields, text, day, unique_lines, identifier, DIMENSIONS, timestamp, PREFIX
from .upstream_rules import ZERO, UNIT, decimal, money
from .valuation import apportion
from .expense_budget import sources as expense_commitment_sources,native_candidates

BUDGET_DOCUMENTS={'budget','budget_adjustment'}
PURPOSES={'purchase':'采购承诺','expense':'费用入账'}
EXPENSE_OPERATIONS={'submit':'报销提交','approve':'报销核准','return':'报销退回','cancel':'报销取消','reopen':'报销重新核对',
    'edit':'报销修改','review-budget':'预算核对','settle':'报销资金归属','release':'解除报销资金归属','close':'报销办结','review-duplicates':'报销查重核对'}
BUDGET_BASIS=('采购按订单月份统计含税承诺；已开票部分采用已入账和待审批发票及退货抵减，'
    '未开票部分保留订单估算，关闭订单只保留已收货未开票部分。'
    '报销在申请月份预留，进入费用待审批或入账后以入账月份来源替换；退回仍有实际资金时保留占用。'
    '薪资与服务费用按入账月份统计。付款不重复占用，服务税额不计为费用额度。'
    '手工费用借方、存货领用损耗、折旧处置、采购价差和销售成本按原成本来源计入；只用已核准原单抵减释放对应额度，独立收益不扩大其他预算。'
    '尚未接入的历史报销须在原申请核对预算；当前来源清单不冒充未核对存量，新提交或审批前需先补齐。'
    '此处为生成时的额度占用，不重建历史时点，也不替代月度资金计划。')


class Budgets:
    def _require_budget_shape(self,row,kind=None):
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required=('code','status','title','month','purpose','total','lines','basis','created_by')
        if actual=='budget_adjustment':required+=('budget_id','budget_version','prior_total','prior_lines')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(data.get(key) is None for key in required):
            raise Conflict('历史预算记录缺少月份、用途、额度、归属或版本关系快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or data['purpose'] not in PURPOSES or not isinstance(data['lines'],list) or not isinstance(data['basis'],str):
            raise Conflict('历史预算状态或明细结构无法确认，请保留原记录并核对。')
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('references'),dict) or line.get('amount') is None:
                raise Conflict('历史预算分配缺少金额或归属快照，请保留原记录并核对。')
        if actual=='budget_adjustment' and type(data['budget_version']) is not int:
            raise Conflict('历史预算调整原预算版本无法确认，请保留原记录并核对。')
        if data['status']=='approved' and not isinstance(data.get('approval'),dict):
            raise Conflict('已批准预算缺少审批封存，请保留原记录并核对。')
        return data

    def budget_references(self,raw,prior_lines=()):
        raw=fields(raw,DIMENSIONS);result={}
        for kind in DIMENSIONS:
            value=raw.get(kind)
            if not value:result[kind]=None;continue
            value=identifier(value)
            retained={x['references'][kind]['id'] for x in prior_lines if x['references'].get(kind)}
            result[kind]=(self.historical_reference(kind,value) if value in retained else self.references({kind:value})[kind])
        project,cost=result['project'],result['cost_center']
        if project and cost and project.get('parent_id') and project['parent_id']!=cost['id']:
            raise Conflict('预算项目与成本中心归属不一致，请重新核对。')
        return result

    def budget_values(self,body,*,prior_lines=()):
        v=fields(body,('title','month','purpose','total','lines'),('title','month','purpose','total','lines'))
        month=text(v['month'],'预算月份',maximum=7)
        if len(month)!=7 or day(month+'-01')[:7]!=month:
            raise Conflict('请选择完整的预算月份。')
        if not isinstance(v['purpose'],str) or v['purpose'] not in PURPOSES:raise Conflict('请选择采购承诺或费用入账预算。')
        self.period(month+'-01');total=decimal(v['total']);lines=[]
        if total<ZERO:
            raise Conflict('预算总额不能为负数，请核对预算金额。')
        for line in unique_lines(v['lines'],minimum=0,maximum=60):
            item=fields(line,('id','title','amount','references'),('id','title','amount','references'))
            if item['id']=='unallocated':raise Conflict('分配明细编号已保留给未分配额度，请重新添加明细。')
            amount=decimal(item['amount'])
            if amount<ZERO:
                raise Conflict('预算分配金额不能为负数，请核对额度。')
            refs=self.budget_references(item['references'],prior_lines)
            if not any(refs.values()):raise Conflict('分配明细至少选择一项归属；未指定归属的额度由未分配余额管理。')
            for prior in lines:
                # A scope is a conjunction. If no dimension disagrees the two
                # patterns can match one document, so reject ambiguous overlap.
                if not any(refs[k] and prior['references'][k] and refs[k]['id']!=prior['references'][k]['id'] for k in DIMENSIONS):
                    raise Conflict('预算归属范围有重叠，请合并范围或选定互不重叠的归属。')
            lines.append({'id':item['id'],'title':text(item['title'],'分配名称',maximum=120),
                'amount':money(amount),'references':refs})
        if sum((decimal(x['amount']) for x in lines),ZERO)>total:
            raise Conflict('归属分配合计超过预算总额，请重新核对。')
        return {'title':text(v['title'],'预算名称',maximum=120),'month':month,'purpose':v['purpose'],
            'total':money(total),'lines':lines,'currency':'CNY','basis':BUDGET_BASIS}

    def unique_budget(self,data,exclude=None):
        if any(r['id']!=exclude and r['data']['month']==data['month'] and r['data']['purpose']==data['purpose']
               and r['data']['status'] in {'pending','approved'} for r in self.rows('budget')):
            raise Conflict('本月同类预算已有已批准或待审批记录，请查看原预算并发起调整。')

    def create_budget(self,body,reason):
        self.require('ADMIN','OPERATOR');self.settings();v=self.budget_values(body);self.unique_budget(v)
        return self.new('budget',{**v,'status':'draft','reason':reason})

    def adjustment_values(self,body):
        v=fields(body,('budget_id','budget_version','total','lines'),('budget_id','budget_version','total','lines'))
        target=self.current(v['budget_id'],'budget',v['budget_version']);d=target['data']
        if d['status']!='approved':raise Conflict('请从已批准的预算发起调整。')
        values=self.budget_values({**{k:d[k] for k in ('title','month','purpose')},'total':v['total'],'lines':v['lines']},prior_lines=d['lines'])
        return {**values,'budget_id':target['id'],'budget_version':target['version'],'budget_code':d['code'],
            'prior_total':d['total'],'prior_lines':deepcopy(d['lines']),
            'business_participants':sorted({d['created_by']['username'],d.get('submitted_by',{}).get('username')}-{None})}

    def create_budget_adjustment(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('budget_adjustment',{**self.adjustment_values(body),'status':'draft','reason':reason})

    def edit_budget_document(self,row,body,reason):
        self.require('ADMIN','OPERATOR');self._require_budget_shape(row);self.editable(row)
        values=self.budget_values(body) if row['kind'].endswith('_budget') else self.adjustment_values(body)
        if row['kind'].endswith('_budget'):self.unique_budget(values,row['id'])
        return self.save(row,{**row['data'],**values,'status':'draft'},'edit',reason)

    def validate_budget_document(self,row):
        d=self._require_budget_shape(row)
        prior_lines=()
        if row['kind'].endswith('_budget'):
            self.period(d['month']+'-01');self.unique_budget(d,row['id'])
        else:
            target=self.current(d['budget_id'],'budget',d['budget_version'])
            prior_lines=target['data']['lines']
            if target['data']['status']!='approved':raise Conflict('原预算状态已改变，请核对后重新调整。')
            self.period(d['month']+'-01')
            if any(x['id']!=row['id'] and x['data']['budget_id']==d['budget_id'] and x['data']['status']=='pending'
                   for x in self.rows('budget_adjustment')):
                raise Conflict('本预算已有待审批调整，请先处理原申请。')
        for line in d['lines']:
            actual=self.budget_references({k:x['id'] if x else None for k,x in line['references'].items()},prior_lines)
            if actual!=line['references']:raise Conflict('预算关联资料已有更新，请重新保存草稿后提交。')

    def approve_budget_document(self,row,reason):
        self._require_budget_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交预算审批。')
        self.validate_budget_document(row);d=row['data']
        if row['kind'].endswith('_budget_adjustment'):
            target=self.current(d['budget_id'],'budget',d['budget_version'])
            self.save(target,{**target['data'],'total':d['total'],'lines':deepcopy(d['lines']),
                'last_adjustment_id':row['id'],'adjustment_approval':self.identity()},'budget_adjust',reason)
        return self.save(row,{**d,'status':'approved','approval':self.identity(),'approval_reason':reason},'approve',reason)

    def budget_sources(self,purpose,month,*,order_override=None,include_changes=True,bill_statuses=None):
        """Current gross commitments, using original IDs rather than copied cash."""
        result=[]
        if purpose=='expense':
            linked={(x['data']['native_claim_id'],x['data']['native_basis']) for x in self.rows('expense_accrual') if x['data']['status'] in {'pending','posted'}}
            for row in self.rows('expense_commitment'):result+=expense_commitment_sources(row,(row['data']['native_claim_id'],row['data'].get('native_expense_basis')) in linked,month)
            for kind in ('expense_accrual','payroll_accrual','service_accrual','settlement_adjustment'):
                for row in self.rows(kind):
                    d=row['data']
                    if d['posting_date'][:7]!=month or d['status'] not in {'pending','posted'}:continue
                    if kind=='service_accrual':
                        if d['direction']!='payable':continue
                        credited=sum((self.service_credited(row['id'],x['id'])['net'] for x in d['lines']),ZERO)
                        lines=[{'id':'service-total','amount':money(decimal(d['net'])-credited),'references':d['references']}]
                    elif kind=='settlement_adjustment':
                        if d['difference_purpose']!='settlement_loss':continue
                        lines=d['lines']
                    else:lines=d['lines'] if kind=='expense_accrual' else [{'id':'payroll-total','amount':d['total'],'references':d['references']}]
                    for line in lines:
                        result.append({'source_id':row['id'],'source_version':row['version'],'source_code':d['code'],
                            'source_kind':kind,'line_id':line['id'],'source_date':d['posting_date'],
                            'references':deepcopy(line['references']),'reserved':line['amount'] if d['status']=='pending' else '0.00',
                            'recognized':line['amount'] if d['status']=='posted' else '0.00','amount':line['amount'],
                            'basis':('核准报销' if kind=='expense_accrual' else '非现金结算损失' if kind=='settlement_adjustment' else '实际服务未税费用扣除已核准抵减' if kind=='service_accrual' else '核准薪资含单位承担及费用扣减')+('待审批费用入账' if d['status']=='pending' else '已入账费用；付款不重复计入'),
                            'evidence_ids':[row['id']]})
            result.extend(x for x in self.financial_cost_sources()['sources'] if x['source_date'][:7]==month)
            return result
        orders={r['id']:r for r in self.rows('order') if r['data']['order_date'][:7]==month
            and r['data']['status'] in {'pending','approved','closed'}}
        if order_override:
            # A preview may contain a draft order which is not persisted yet.
            # Keep the synthetic row in the same source calculation without
            # creating a business record or changing any historical source.
            for key,value in order_override.items():
                data=value.get('data',{})
                if key in orders or data.get('status') in {'draft','pending','approved','closed'}:
                    if data.get('order_date','')[:7]==month:
                        orders[key]=value
        receipts={r['id']:r for r in self.rows('receipt',status='posted') if r['data']['order_id'] in orders}
        received=defaultdict(lambda:ZERO);invoiced=defaultdict(lambda:ZERO);actual=defaultdict(lambda:ZERO);pending_amount=defaultdict(lambda:ZERO)
        statuses={'pending','posted'} if bill_statuses is None else bill_statuses
        evidence=defaultdict(set);bills={r['id']:r for r in self.rows('bill') if r['data']['status'] in statuses}
        for receipt in receipts.values():
            for line in receipt['data']['lines']:
                k=(receipt['data']['order_id'],line['order_line_id']);received[k]+=decimal(line['quantity'],scale=UNIT);evidence[k].add(receipt['id'])
        for bill in bills.values():
            for line in bill['data']['lines']:
                receipt=receipts.get(line['receipt_id'])
                if receipt is None:continue
                source=next((x for x in receipt['data']['lines'] if x['id']==line['receipt_line_id']),None)
                if source is None:raise Conflict('预算来源的收货明细缺失，请保留资料并核对。')
                k=(receipt['data']['order_id'],source['order_line_id']);invoiced[k]+=decimal(line['quantity'],scale=UNIT)
                value=decimal(line['net'])+decimal(line['tax'])
                if bill['data']['status']=='pending':pending_amount[k]+=value
                else:actual[k]+=value
                evidence[k].add(bill['id'])
        for returned in self.rows('return',status='posted'):
            for line in returned['data']['lines']:
                k=(line['order_id'],line['order_line_id'])
                if k[0] not in orders:continue
                received[k]-=decimal(line['quantity'],scale=UNIT);evidence[k].add(returned['id'])
                if line.get('bill_id'):
                    invoiced[k]-=decimal(line['quantity'],scale=UNIT);actual[k]-=decimal(line['net'])+decimal(line['tax'])
        for row in orders.values():
            d=row['data']
            for line in d['lines']:
                k=(row['id'],line['id']);planned=decimal(line['quantity'],scale=UNIT)
                base=received[k] if d['status']=='closed' or d.get('reopening') else planned
                if min(received[k],invoiced[k],actual[k],base)<0 or invoiced[k]>base or base>planned:
                    raise Conflict('采购预算来源的数量或抵减不一致，请先核对原单。')
                remaining=base-invoiced[k]
                estimated=apportion(decimal(line['net'])+decimal(line['tax']),remaining,planned) if remaining else ZERO
                recognized=actual[k];reserved=estimated+pending_amount[k];amount=recognized+reserved
                result.append({'source_id':row['id'],'source_version':row['version'],'source_code':d['code'],
                    'source_kind':'order','line_id':line['id'],'source_date':d['order_date'],'references':deepcopy(d['references']),
                    'reserved':money(reserved),'recognized':money(recognized),'amount':money(amount),
                    'basis':'已入账发票＋待审批发票＋未开票含税估算；关闭订单仅保留已收货余量；退货抵减一次',
                    'evidence_ids':sorted({row['id']}|evidence[k])})
        if include_changes:
            for change in self.rows('order_change',status='pending'):
                d=change['data'];order=orders.get(d['order_id'])
                if not order:continue
                proposal={**order,'data':{**order['data'],**{k:deepcopy(d[k]) for k in ('title','expected_date','references','note','lines','totals')}}}
                desired=self.budget_sources(purpose,month,order_override={order['id']:proposal},include_changes=False,bill_statuses=bill_statuses)
                old_groups=defaultdict(lambda:ZERO);new_groups=defaultdict(lambda:ZERO);group_refs={}
                for sources,groups in ((result,old_groups),(desired,new_groups)):
                    for source in sources:
                        if source['source_id']!=order['id']:continue
                        group=tuple((source['references'].get(k) or {}).get('id') for k in DIMENSIONS)
                        groups[group]+=decimal(source['amount']);group_refs[group]=source['references']
                for index,(group,value) in enumerate(sorted(new_groups.items(),key=lambda x:str(x[0]))):
                    additional=max(value-old_groups[group],ZERO)
                    if additional:
                        result.append({'source_id':change['id'],'source_version':change['version'],'source_code':d['code'],'source_kind':'order_change',
                            'line_id':'pending-change-'+str(index),'source_date':d['order_date'],'references':deepcopy(group_refs[group]),
                            'reserved':money(additional),'recognized':'0.00','amount':money(additional),
                            'basis':'待审批变更按原订单月份预留新增或新归属额度；原承诺获准变更后才释放，不重复计为费用或资金',
                            'evidence_ids':[change['id'],order['id']]})
        return result

    def purchase_budget_preview(self,row):
        """Read the purchase-order budget decision before approval.

        The preview is deliberately derived from the same retained order,
        receipt, bill and budget source calculation used by the transaction
        gate.  It never reserves money, writes a budget-usage row or rewrites
        an old order.  Draft orders are evaluated as pending commitments so a
        buyer can see the approval consequence before submitting the order.
        """
        data=row['data'];order_date=data.get('order_date','');month=order_date[:7]
        if not month:
            raise Conflict('采购订单缺少业务日期，不能进行预算预检。')
        status=data.get('status')
        if status in {'cancelled','returned'}:
            return {'order_id':row['id'],'order_code':data.get('code',''),'order_version':row.get('version'),
                'month':month,'decision':'not_applicable','problem_count':0,'problems':['订单已取消或退回，不再占用采购预算。'],
                'plans':[],'sources':[],'basis':'已取消或退回的采购订单不进入预算承诺。'}
        preview={**row,'data':{**data,'status':'pending'}}
        sources=self.budget_sources('purchase',month,order_override={row['id']:preview})
        order_sources=[deepcopy(x) for x in sources if x['source_id']==row['id']]
        plans=[];problems=[]
        for budget in self.rows('budget',status='approved'):
            bd=budget['data']
            if bd.get('purpose')!='purchase' or bd.get('month')!=month:
                continue
            position=self.budget_position(budget,sources=sources)
            matched=[deepcopy(x) for x in position['sources'] if x['source_id']==row['id']]
            matched_amount=money(sum((decimal(x['amount']) for x in matched),ZERO))
            plans.append({'id':budget['id'],'version':budget['version'],'code':bd['code'],
                'title':bd['title'],'month':month,'limit':position['limit'],'used':position['used'],
                'reserved':position['reserved'],'recognized':position['recognized'],
                'remaining':position['remaining'],'matched_amount':matched_amount,
                'violations':deepcopy(position['violations']),'lines':deepcopy(position['lines']),
                'sources':matched})
            problems.extend(position['violations'])
        if not plans:
            decision='no_budget'
            problems=['本月尚无已批准的采购预算；当前预检不形成额度结论，是否必须先编制预算由公司制度决定。']
        elif problems:
            decision='blocked'
        else:
            decision='pass'
        return {'order_id':row['id'],'order_code':data.get('code',''),'order_version':row.get('version'),
            'month':month,'decision':decision,'problem_count':len(problems),'problems':sorted(set(problems)),
            'plans':plans,'sources':order_sources,
            'basis':'按订单归属、订单月份和已批准采购预算重建承诺；预检只读，不写预算预留或占用记录。'
                   '提交/审批时仍会用同一来源在事务内再次核对。'}

    def budget_position(self,row,sources=None,filters=None):
        d=row['data']
        if row.get('kind') in {PREFIX+'budget',PREFIX+'budget_adjustment'}:self._require_budget_shape(row)
        sources=deepcopy(self.budget_sources(d['purpose'],d['month']) if sources is None else sources)
        lines=[{'id':x['id'],'title':x['title'],'limit':x['amount'],'references':deepcopy(x.get('references') or {}),
            'reserved':ZERO,'recognized':ZERO,'used':ZERO} for x in d['lines']]
        assigned=sum((decimal(x['limit']) for x in lines),ZERO)
        pool={'id':'unallocated','title':'未分配额度','limit':money(decimal(d['total'])-assigned),'references':{},
            'reserved':ZERO,'recognized':ZERO,'used':ZERO};lines.append(pool)
        selected=ZERO
        for source in sources:
            matches=[x for x in lines[:-1] if all(not x['references'].get(k) or
                ((source.get('references') or {}).get(k) or {}).get('id')==x['references'][k]['id'] for k in DIMENSIONS)]
            if len(matches)>1:raise Conflict('预算归属范围有重叠，请先核对预算分配。')
            target=matches[0] if matches else pool
            source['allocation_id']=target['id'];source['allocation_title']=target['title']
            target['reserved']+=decimal(source['reserved']);target['recognized']+=decimal(source['recognized']);target['used']+=decimal(source['amount'])
            source['selected']=not filters or all((source['references'].get(k) or {}).get('id')==v for k,v in filters.items() if v)
            if source['selected']:selected+=decimal(source['amount'])
        used=sum((x['used'] for x in lines),ZERO);reserved=sum((x['reserved'] for x in lines),ZERO);recognized=sum((x['recognized'] for x in lines),ZERO)
        violations=[]
        for x in lines:
            remaining=decimal(x['limit'])-x['used']
            if remaining<0:violations.append(x['title']+'超出 '+money(-remaining)+' 元')
            x.update(remaining=money(remaining),**{k:money(x[k]) for k in ('used','reserved','recognized')})
        remaining=decimal(d['total'])-used
        if remaining<0:violations.insert(0,'预算总额超出 '+money(-remaining)+' 元')
        return {'id':row['id'],'version':row['version'],'code':d['code'],'title':d['title'],'month':d['month'],
            'purpose':d['purpose'],'purpose_label':PURPOSES[d['purpose']],'status':d['status'],
            'limit':d['total'],'used':money(used),'reserved':money(reserved),'recognized':money(recognized),
            'remaining':money(remaining),'selected_used':money(selected),'lines':lines,'sources':sources,
            'violations':violations,'basis':BUDGET_BASIS,'control_scope':'整月全部业务；归属筛选仅筛选来源明细，不缩小控制总额'}

    def budget_overview(self,date_from,date_to,filters=None):
        self.require('ADMIN','OPERATOR','REVIEWER')
        return [self.budget_position(row,filters=filters) for row in self.rows('budget',status='approved')
            if date_from[:7]<=row['data']['month']<=date_to[:7]]

    def budget_checkpoint(self,result,operation,reason):
        """One final-state gate; errors roll back stock, native sidecars and GL."""
        if operation=='report':return
        self.financial_cost_coverage(result['id'])
        kind=result['kind'].removeprefix('erp_business_');data=result['data']
        if kind=='order' and data.get('status') in {'pending','approved','closed'}:
            preview=self.purchase_budget_preview(result)
            if preview['decision']=='blocked':
                raise Conflict('采购订单预算不足：'+'；'.join(preview['problems'])+'。请核对归属或提交预算调整。')
        expense_source=(kind in {'expense_accrual','payroll_accrual'} or kind=='service_accrual' and data['direction']=='payable' or kind=='settlement_adjustment' and data['difference_purpose']=='settlement_loss')
        if kind in {'native_cash_journal','native_cash_link','manual_journal','stock_document','asset_depreciation','asset_disposal','bill','return','sale_delivery','sale_return'}:
            expense_source=result['id'] in self.financial_cost_sources()['positive_source_ids']
        if expense_source and data.get('status') in {'pending','posted'} and self.finance_service is not None:
            if self.finance_service.store.mode!=self.store.mode:raise Conflict('报销预算来源工作区不符，请先核对部署。')
            _,required,native_bases=native_candidates(self.finance_service.store,self.tenant)
            covered={x['data']['native_claim_id'] for x in self.rows('expense_commitment') if x['data']['status']=='reserved' and x['data'].get('native_budget_basis')==required.get(x['data']['native_claim_id'])}
            covered.update(x['data']['native_claim_id'] for x in self.rows('expense_accrual') if x['data']['status'] in {'pending','posted'} and x['data']['native_basis']==native_bases.get(x['data']['native_claim_id']))
            if set(required)-covered:raise Conflict('存量报销预算尚未核对完整，请先在原报销申请完成“核对预算”，再提交或入账新的费用来源。')
        for row in self.rows('budget',status='approved'):
            position=self.budget_position(row)
            if position['violations']:
                raise Conflict(row['data']['month']+' '+PURPOSES[row['data']['purpose']]+'预算不足：'+'；'.join(position['violations'])+'。请核对归属或提交预算调整。')
            content={'budget_version':row['version'],**{k:position[k] for k in ('limit','used','reserved','recognized','remaining','lines','sources')}}
            digest=sha256(encoded(content).encode()).hexdigest()
            prior=self.db.execute("SELECT id,data FROM records WHERE kind='erp_business_budget_usage' AND json_extract(data,'$.tenant_id')=? AND json_extract(data,'$.budget_id')=? ORDER BY rowid DESC LIMIT 1",
                (self.tenant,row['id'])).fetchone()
            previous=json.loads(prior['data']) if prior else None
            if previous and previous['fingerprint']==digest:continue
            self.new('budget_usage',{'budget_id':row['id'],'budget_code':row['data']['code'],'status':'saved',
                'cause_id':result['id'],'cause_code':result['data']['code'],'operation':operation,'reason':reason,
                'recorded_at':timestamp(),'prior_usage_id':prior['id'] if prior else None,
                'prior_fingerprint':previous['fingerprint'] if previous else None,'fingerprint':digest,'snapshot':content,
                'basis':BUDGET_BASIS})

    def budget_report_sheets(self,snapshot):
        plans=[['预算单号','月份','预算类型','控制总额','承诺或待入账','已入账金额','当前占用','可用额度','筛选范围占用','计入依据']]
        scopes=[['预算单号','分配名称','组织','供应商','项目','成本中心','分配额度','当前占用','可用额度']]
        sources=[['预算单号','原单号','原单ID','原单版本','原单日期','明细编号','计入分配','承诺或待入账','已入账金额','当前占用','是否符合归属筛选','计入依据','排除原因']]
        history=[['预算单号','占用记录','保存时间','办理原单','办理原单ID','办理事项','预算版本','额度','占用','可用额度','说明','内容校验']]
        for plan in snapshot.get('budgets',[]):
            plans.append([plan['code'],plan['month'],plan['purpose_label'],*[Decimal(plan[k]) for k in ('limit','reserved','recognized','used','remaining','selected_used')],plan['basis']])
            for line in plan['lines']:
                scopes.append([plan['code'],line['title'],*[(((line.get('references') or {}).get(k) or {}).get('name','')) for k in DIMENSIONS],
                    *[Decimal(line[k]) for k in ('limit','used','remaining')]])
            for source in plan['sources']:
                sources.append([plan['code'],source['source_code'],source['source_id'],source['source_version'],source['source_date'],source['line_id'],source['allocation_title'],
                    *[Decimal(source[k]) for k in ('reserved','recognized','amount')],'是' if source['selected'] else '否',source['basis'],
                    '' if source['selected'] else '不符合所选归属；仍保留在整月额度控制中，不计入筛选范围占用'])
        selected={p['id'] for p in snapshot.get('budgets',[])}
        for row in snapshot.get('budget_usage_records',[]):
            d=row['data'];p=d['snapshot']
            if d['budget_id'] in selected:
                operation=EXPENSE_OPERATIONS.get(d['operation'].removeprefix('expense_'),'业务办理') if d['operation'].startswith('expense_') else d['operation']
                history.append([d['budget_code'],d['code'],d['recorded_at'],d['cause_code'],d['cause_id'],operation,p['budget_version'],
                    *[Decimal(p[k]) for k in ('limit','used','remaining')],d['reason'],d['fingerprint']])
        return [('月度预算',plans),('预算分配',scopes),('预算来源',sources),('预算占用历史',history)]
