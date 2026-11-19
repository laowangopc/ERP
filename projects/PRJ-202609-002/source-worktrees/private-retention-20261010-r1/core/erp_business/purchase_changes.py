"""Separately approved changes to the unfulfilled purchase commitment.

The source order keeps its identity, originals and immutable revisions.
Received item/warehouse/price facts are never rewritten by an amendment;
future repricing uses a new line, with the old line kept for source history.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from core.store import Conflict,encoded
from .repository import fields,text,day,unique_lines,DIMENSIONS,PREFIX
from .upstream_rules import ZERO,UNIT,decimal,money,quantity,purchase_totals,check_received_quantity


class PurchaseChanges:
    def _require_order_change_shape(self,row):
        """Reject edits that would infer a purchase commitment from old data."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'order_change':
            raise Conflict('历史采购订单变更记录类型或内容无法确认，请保留原记录并核对。')
        required=('code','status','order_id','order_code','source_version','source_basis','order_snapshot','effective_on',
                  'title','expected_date','references','note','lines','totals','business_owner','business_participants',
                  'prior_change_id','new_quotation_id','new_quotation_version','new_quotation_basis')
        missing=[key for key in required if key not in data]
        if missing:
            raise Conflict('历史采购订单变更记录缺少'+ '、'.join(missing) +'，不能重新提交、审批或生效。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'}:
            raise Conflict('历史采购订单变更状态无法确认，不能继续办理。')
        if type(data['source_version']) is not int or data['source_version']<1 or not isinstance(data['references'],dict) or not isinstance(data['business_participants'],list):
            raise Conflict('历史采购订单变更原订单版本或归属快照无法确认，不能继续办理。')
        snapshot=data['order_snapshot']
        if not isinstance(snapshot,dict) or snapshot.get('id')!=data['order_id'] or snapshot.get('version')!=data['source_version'] or not isinstance(snapshot.get('data'),dict) or not isinstance(snapshot['data'].get('lines'),list):
            raise Conflict('历史采购订单变更缺少一致的原订单快照，不能继续办理。')
        if not isinstance(data['totals'],dict) or not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史采购订单变更缺少明细或金额快照，不能继续办理。')
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen:
                raise Conflict('历史采购订单变更明细缺失或重复，不能继续办理。')
            if any(line.get(key) is None for key in ('item_id','warehouse_id','quantity','unit_price','tax_rate','net','tax')):
                raise Conflict('历史采购订单变更明细金额或库存来源不完整，不能继续办理。')
            try:
                decimal(line['quantity'],scale=UNIT);decimal(line['unit_price'],scale=UNIT);decimal(line['tax_rate'],scale=UNIT);decimal(line['net']);decimal(line['tax'])
            except (Conflict,TypeError,ValueError):
                raise Conflict('历史采购订单变更明细数量、价格、税率或金额无法确认，不能继续办理。') from None
            seen.add(line['id'])
        if data['status']=='approved' and (not isinstance(data.get('approval'),dict) or not data['approval'].get('username') or type(data.get('approval_source_version')) is not int
                                           or not isinstance(data.get('applied_source_snapshot'),dict) or type(data.get('result_order_version')) is not int or not data.get('result_terms_basis')):
            raise Conflict('历史采购订单变更缺少独立审批、生效快照或生效版本，不能再次更正或冲销。')
        return data

    @staticmethod
    def purchase_quote_parts(order,line):
        if 'quotation_allocations' in line:return deepcopy(line['quotation_allocations'])
        return ([{'quotation_id':order['data']['quotation_id'],'quotation_version':order['data']['quotation_version'],
            'line_id':line['id'],'quantity':line['quantity']}] if order['data'].get('quotation_id') else [])

    def purchase_quote_occupancy(self,quote_id,*,override=None,exclude_change=None):
        result=defaultdict(lambda:ZERO);pending_by_order=defaultdict(list)
        for pending in self.rows('order_change',status='pending'):
            self._require_order_change_shape(pending)
            if pending['id']!=exclude_change:pending_by_order[pending['data']['order_id']].append(pending)
        for order in self.rows('order'):
            if order['data']['status']=='cancelled':continue
            chosen=(override or {}).get(order['id'],order['data']['lines']);used=defaultdict(lambda:ZERO)
            for line in chosen:
                for part in self.purchase_quote_parts(order,line):
                    if part['quotation_id']==quote_id:used[part['line_id']]+=decimal(part['quantity'],scale=UNIT)
            for pending in pending_by_order[order['id']]:
                desired=defaultdict(lambda:ZERO)
                for line in pending['data']['lines']:
                    for part in self.purchase_quote_parts(order,line):
                        if part['quotation_id']==quote_id:desired[part['line_id']]+=decimal(part['quantity'],scale=UNIT)
                for key,value in desired.items():used[key]=max(used[key],value)
            for key,value in used.items():
                if value:result[key]+=value
        return result

    def assert_no_pending_order_change(self,order_id):
        for row in self.rows('order_change',status='pending'):
            if row['data'].get('order_id')!=order_id:continue
            self._require_order_change_shape(row)
            raise Conflict('本订单仍有待审批变更，请先处理变更，再关闭、退回或冲销原订单。')

    def purchase_demand_occupancy(self,request_id,*,override=None,exclude_change=None):
        result=defaultdict(lambda:ZERO);pending_by_order=defaultdict(list)
        for pending in self.rows('order_change',status='pending'):
            self._require_order_change_shape(pending)
            if pending['id']!=exclude_change:pending_by_order[pending['data']['order_id']].append(pending)
        for order in self.rows('order'):
            if order['data'].get('requisition_id')!=request_id or order['data']['status']=='cancelled':continue
            chosen=(override or {}).get(order['id'],order['data']['lines']);amounts=defaultdict(lambda:ZERO)
            for line in chosen:amounts[line['requisition_line_id']]+=decimal(line['quantity'],scale=UNIT)
            for pending in pending_by_order[order['id']]:
                desired=defaultdict(lambda:ZERO)
                for line in pending['data']['lines']:desired[line['requisition_line_id']]+=decimal(line['quantity'],scale=UNIT)
                for key,value in desired.items():amounts[key]=max(amounts[key],value)
            for key,value in amounts.items():result[key]+=value
        return result

    @staticmethod
    def purchase_terms_basis(order):
        d=order['data']
        return sha256(encoded({k:d.get(k) for k in ('title','order_date','expected_date','references','lines','totals','note','last_change_id')}).encode()).hexdigest()

    def purchase_change_activity(self,order_id):
        used=defaultdict(lambda:{'quantity':ZERO,'net':ZERO,'ever':False})
        for receipt in self.rows('receipt'):
            if receipt['data']['order_id']!=order_id:continue
            for line in receipt['data']['lines']:
                old=used[line['order_line_id']];old['ever']=True
                if receipt['data']['status']=='posted':
                    # Gross accepted quantity, before returns: an old return
                    # may itself later be corrected, so its slots stay owned.
                    old['quantity']+=decimal(line['quantity'],scale=UNIT);old['net']+=decimal(line['net'])
        financial=any(r['data'].get('order_id')==order_id and (r['data']['status'] in {'pending','approved','posted'} or r['data'].get('journal_id'))
            for kind in ('purchase_advance','purchase_advance_apply') for r in self.rows(kind))
        return used,bool(used) or financial

    def purchase_change_values(self,body,*,exclude=None):
        v=fields(body,('order_id','source_version','effective_on','title','expected_date','references','note','lines','quotation_id','quotation_version'),
            ('order_id','source_version','effective_on','title','expected_date','references','lines'))
        order=self.readable(self.get(v['order_id'],'order'));d=order['data']
        if d['status']!='approved':raise Conflict('请从已审批且仍在执行的采购订单申请变更；已关闭订单请先申请重开。')
        self.assert_no_pending_purchase_funds(order['id'])
        if type(v['source_version']) is not int or v['source_version']!=order['version']:raise Conflict('订单已更新，请重新读取原订单再保存变更。')
        for pending in self.rows('order_change',status='pending'):
            if pending['id']==exclude or pending['data'].get('order_id')!=order['id']:continue
            self._require_order_change_shape(pending)
            raise Conflict('本订单已有待审批变更，请先处理原申请。')
        if any(r['data']['target_id']==order['id'] for r in self.rows('void_request',status='pending')):
            raise Conflict('本订单已有待审批冲销，请先处理原申请，再申请订单变更。')
        effective=self.validate_posting_day(v['effective_on']);self.chronology(effective,d['order_date'])
        if d.get('last_change_id'):self.chronology(effective,self.get(d['last_change_id'],'order_change')['data']['effective_on'])
        expected=day(v['expected_date']);base={'title':v['title'],'order_date':d['order_date'],'expected_date':expected,
            'references':v['references'],'note':v.get('note','')}
        # Reuse the existing order amount/input rules. Protected received
        # lines below retain historical catalog and monetary snapshots.
        refs=self.references(v['references'],supplier_required=True)
        used,activity=self.purchase_change_activity(order['id']);old_refs={k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS}
        for receipt in self.rows('receipt',status='posted'):
            if receipt['data']['order_id']==order['id']:self.chronology(effective,receipt['data']['posting_date'])
        new_refs={k:(refs.get(k) or {}).get('id') for k in DIMENSIONS}
        if activity and old_refs!=new_refs:raise Conflict('订单已有收货或资金记录，请保留原归属与供应商；新的归属或供应商另建关联订单。')
        if d.get('requisition_id') and any(old_refs[k]!=new_refs[k] for k in DIMENSIONS if k!='supplier'):
            raise Conflict('需求生成的订单须保留需求归属；改变需求归属请另行提交采购需求。')
        originals={x['id']:x for x in d['lines']};lines=[];quoted_needed=False;raw_lines=unique_lines(v['lines'])
        seen={x['id'] for x in raw_lines}
        if any(x['ever'] and k not in seen for k,x in used.items()):raise Conflict('已有收货历史的原行须继续保留，不能移除；请仅调整尚未履约部分。')
        for raw in raw_lines:
            item=fields(raw,('id','item_id','warehouse_id','quantity','unit_price','tax_rate','quotation_line_id'),
                ('id','item_id','warehouse_id','quantity','unit_price'))
            original=originals.get(item['id']);history=used.get(item['id']);qty=decimal(item['quantity'],scale=UNIT)
            unit_price=decimal(item['unit_price'],scale=UNIT)
            tax_rate=decimal(item.get('tax_rate','0'),scale=UNIT)
            if unit_price<ZERO:
                raise Conflict('未税单价不能为负数，请核对订单变更金额。')
            if tax_rate<ZERO or tax_rate>100:
                raise Conflict('税额比例不能为负数或超过百分之百。')
            protected=bool(original and history and history['ever'])
            if not protected and not qty:raise Conflict('新的采购明细数量须大于零；无需采购的未履约原行可直接移除。')
            if protected:
                if item['item_id']!=original['item_id'] or item['warehouse_id']!=original['warehouse_id'] or quantity(decimal(item['unit_price'],scale=UNIT))!=original['unit_price'] or quantity(decimal(item.get('tax_rate','0'),scale=UNIT))!=original['tax_rate']:
                    raise Conflict('已有收货历史的原行不能改品目、仓库、价格或税率；请保留已收部分，剩余改价另加明细。')
                if qty<history['quantity']:raise Conflict('变更数量不能少于原行仍有效的累计实收数量；退货历史继续保留。')
                line=deepcopy(original)
                if qty!=decimal(original['quantity'],scale=UNIT):
                    net=max(decimal(money(qty*decimal(line['unit_price'],scale=UNIT))),history['net'])
                    line.update(quantity=quantity(qty),net=money(net),tax=money(net*decimal(line['tax_rate'],scale=UNIT)/100))
            else:
                normal={k:item[k] for k in ('id','item_id','warehouse_id','quantity','unit_price')};normal['tax_rate']=item.get('tax_rate','0')
                line=self.order_values({**base,'lines':[normal]})['lines'][0]
                if original and original.get('requisition_line_id'):line['requisition_line_id']=original['requisition_line_id']
            if original and (qty>decimal(original['quantity'],scale=UNIT) or any(line[k]!=original[k] for k in ('item_id','warehouse_id','unit_price','tax_rate'))):quoted_needed=True
            if not original:quoted_needed=True
            if item.get('quotation_line_id'):line['change_quotation_line_id']=text(item['quotation_line_id'],'新报价明细',maximum=80)
            lines.append(line)
        quotation=None
        if v.get('quotation_id'):
            quotation=self.get(v['quotation_id'],'quotation');q=quotation['data']
            if type(v.get('quotation_version')) is not int or v['quotation_version']!=quotation['version']:
                raise Conflict('所选新报价已更新，请重新读取并核对后保存变更。')
            if q['status']!='approved' or q['references']['supplier']['id']!=refs['supplier']['id'] or q['requisition_id']!=d.get('requisition_id'):
                raise Conflict('请选择同一需求、当前供应商已审批的新报价。')
            self.validate_quotation(quotation);self.chronology(effective,q['quoted_date'])
            if effective>q['valid_until']:raise Conflict('新报价已超过有效日期，请取得有效报价后再变更。')
        elif v.get('quotation_version') is not None:raise Conflict('未选择新报价时无需填写报价版本，请重新核对来源。')
        if d.get('requisition_id'):
            if (quoted_needed or old_refs['supplier']!=new_refs['supplier']) and not quotation:raise Conflict('增加数量、改价、新增品目或更换供应商须选择同一需求的新有效报价。')
            quoted={x['id']:x for x in quotation['data']['lines']} if quotation else {}
            for line in lines:
                old=originals.get(line['id']);changed=not old or decimal(line['quantity'],scale=UNIT)>decimal(old['quantity'],scale=UNIT) or any(line[k]!=old[k] for k in ('item_id','warehouse_id','unit_price','tax_rate')) or old_refs['supplier']!=new_refs['supplier']
                qty=decimal(line['quantity'],scale=UNIT)
                retain=bool(old and old_refs['supplier']==new_refs['supplier'] and all(line[k]==old[k] for k in ('item_id','warehouse_id','unit_price','tax_rate')))
                parts=[];remaining=min(qty,decimal(old['quantity'],scale=UNIT)) if retain else ZERO
                if retain:
                    for part in self.purchase_quote_parts(order,old):
                        take=min(remaining,decimal(part['quantity'],scale=UNIT))
                        if take:parts.append({**part,'quantity':quantity(take)});remaining-=take
                    if remaining:raise Conflict('原订单的报价数量来源不完整，请保留历史并核对。')
                if not changed:
                    line['quotation_allocations']=parts;continue
                quote=quoted.get(line.get('change_quotation_line_id'))
                if not quote or any(line[k]!=quote[k] for k in ('item_id','warehouse_id','unit_price','tax_rate')):
                    raise Conflict('新增或调整的明细须与所选新报价一致，请核对报价行、品目、仓库、价格和税率。')
                if old and used.get(old['id'],{}).get('ever') and quote['requisition_line_id']!=old.get('requisition_line_id'):
                    raise Conflict('已有履约的需求明细不得改挂其他采购需求。')
                line['requisition_line_id']=quote['requisition_line_id']
                quoted_quantity=qty-(decimal(old['quantity'],scale=UNIT) if retain else ZERO)
                if quoted_quantity:parts.append({'quotation_id':quotation['id'],'quotation_version':quotation['version'],'line_id':quote['id'],'quantity':quantity(quoted_quantity)})
                line['quotation_allocations']=parts
            if quotation:
                occupied_quote=self.purchase_quote_occupancy(quotation['id'],override={order['id']:lines},exclude_change=exclude)
                check_received_quantity({x['id']:x['quantity'] for x in quotation['data']['lines']},occupied_quote)
            request=self.get(d['requisition_id'],'requisition')
            if request['data']['status']!='approved':raise Conflict('原需求已改变，请重新核对后申请订单变更。')
            occupied=self.purchase_demand_occupancy(request['id'],override={order['id']:lines},exclude_change=exclude)
            check_received_quantity({x['id']:x['quantity'] for x in request['data']['lines']},occupied)
        # Validate the shared header without reloading protected catalog facts.
        self.chronology(expected,d['order_date'])
        if expected!=d['expected_date'] and expected<effective:raise Conflict('新的计划到货日不能早于本次变更日期；原交期不调整时可以保留。')
        commercial={'title':text(v['title'],'变更后采购名称',maximum=120),'order_date':d['order_date'],'expected_date':expected,
            'references':deepcopy(d['references']) if activity else refs,'note':text(v.get('note',''),'变更后说明',maximum=1000,required=False),
            'lines':lines,'totals':purchase_totals(lines),'currency':'CNY'}
        compare=('id','item_id','warehouse_id','quantity','unit_price','tax_rate','net','tax')
        same_lines=[[x.get(k) for k in compare] for x in commercial['lines']]==[[x.get(k) for k in compare] for x in d['lines']]
        if same_lines and old_refs==new_refs and all(commercial[k]==d.get(k) for k in ('title','order_date','expected_date','note')):
            raise Conflict('本次内容与原订单相同，请填写需要变更的部分。')
        participants=set(d.get('business_participants',[]))|set(d.get('fact_editors',[]))|{d['business_owner'],d['created_by']['username']}
        return {**commercial,'order_id':order['id'],'order_code':d['code'],'source_version':order['version'],
            'source_basis':self.purchase_terms_basis(order),'order_snapshot':deepcopy(order),'effective_on':effective,
            'prior_change_id':d.get('last_change_id'),
            'new_quotation_id':quotation['id'] if quotation else None,'new_quotation_version':quotation['version'] if quotation else None,
            'new_quotation_basis':sha256(encoded(quotation['data']).encode()).hexdigest() if quotation else None,
            'business_owner':d['business_owner'],'business_participants':sorted(participants)}

    def create_order_change(self,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER');return self.new('order_change',{**self.purchase_change_values(body),'status':'draft','reason':reason})

    def edit_order_change(self,row,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER');self._require_order_change_shape(row);self.editable(row)
        return self.save(row,{**row['data'],**self.purchase_change_values(body,exclude=row['id']),'status':'draft','reason':reason},'edit',reason)

    def validate_order_change(self,row):
        self._require_order_change_shape(row)
        d=row['data'];order=self.get(d['order_id'],'order')
        raw={k:deepcopy(d[k]) for k in ('order_id','effective_on','title','expected_date','note')}
        raw.update(source_version=order['version'],references={k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},quotation_id=d['new_quotation_id'],quotation_version=d['new_quotation_version'],
            lines=[{**{k:x[k] for k in ('id','item_id','warehouse_id','quantity','unit_price','tax_rate')},
                **({'quotation_line_id':x['change_quotation_line_id']} if x.get('change_quotation_line_id') else {})} for x in d['lines']])
        actual=self.purchase_change_values(raw,exclude=row['id'])
        if any(actual[k]!=d[k] for k in actual if k not in {'source_version','order_snapshot'}):raise Conflict('原订单、收货或报价已有变化，请重新读取原单并保存变更草稿。')
        self.sale_evidence(row)
        return order

    def approve_order_change(self,row,reason):
        self._require_order_change_shape(row)
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交本次订单变更审批。')
        order=self.validate_order_change(row);d=row['data']
        updates={k:deepcopy(d[k]) for k in ('title','expected_date','references','note','lines','totals')}
        changed=self.save(order,{**order['data'],**updates,'last_change_id':row['id'],'last_change_on':d['effective_on'],
            'change_approval':self.identity(),'approval':self.identity(),
            'fact_editors':sorted(set(order['data'].get('fact_editors',[]))|set(d.get('fact_editors',[]))|{d['created_by']['username'],d['submitted_by']['username']})},'approved_order_change',reason)
        return self.save(row,{**d,'status':'approved','approval':self.identity(),'approval_reason':reason,
            'approval_source_version':order['version'],'applied_source_snapshot':deepcopy(order),'result_order_version':changed['version'],
            'result_terms_basis':self.purchase_terms_basis(changed)},'approve',reason)

    def order_change_report_sheets(self,snapshot):
        from decimal import Decimal
        from .reporting import STATES
        rows=[['变更申请','原订单','状态','变更日期','申请时原版本','审批时原版本','生效后版本','新报价ID','审批账号','变更说明']]
        detail=[['变更申请','原订单','原明细ID','品目','原数量','变更后数量','原未税单价','新未税单价','原未税金额','新未税金额','依据']]
        pricing=[['变更申请','原订单','采购明细ID','品目','报价ID','报价读取版本','报价明细ID','本行占用报价数量','依据']]
        for row in snapshot.get('purchase_change_records',[]):
            try:self._require_order_change_shape(row)
            except Conflict as error:
                d=row.get('data') or {};rows.append([d.get('code','历史变更'),'原订单待核对',STATES.get(d.get('status',''),'待核对'),d.get('effective_on',''),d.get('source_version',''),d.get('approval_source_version',''),'','','','结构异常：'+str(error)]);continue
            d=row['data'];original={x['id']:x for x in d['order_snapshot']['data']['lines']}
            rows.append([d['code'],d['order_code'],'已生效' if d['status']=='approved' else '未生效',d['effective_on'],d['source_version'],d.get('approval_source_version',''),d.get('result_order_version',''),d['new_quotation_id'] or '',(d.get('approval') or {}).get('username',''),d['reason']])
            new={x['id']:x for x in d['lines']}
            for line in d['lines']:
                for part in line.get('quotation_allocations',[]):
                    pricing.append([d['code'],d['order_code'],line['id'],line['item_name'],part['quotation_id'],part['quotation_version'],part['line_id'],part['quantity'],
                        '同一报价跨订单和待审批变更合计控制；原行保留既有报价，新增数量单列新报价'])
            for key in sorted(set(original)|set(new)):
                before=original.get(key);after=new.get(key)
                detail.append([d['code'],d['order_code'],key,(after or before)['item_name'],before['quantity'] if before else '',after['quantity'] if after else '',
                    Decimal(before['unit_price']) if before else '',Decimal(after['unit_price']) if after else '',Decimal(before['net']) if before else '',Decimal(after['net']) if after else '',
                    '历史实收保持原行；新价格另行列出；实际金额仍按原收货与发票入账'])
        return [('订单变更记录',rows),('订单变更前后对照',detail),('订单报价数量来源',pricing)]
