"""Source-bound invoice evidence and approved goods/service credit returns.

First-party bridge. Invoice registration records an issued document; it never
issues a tax invoice or posts the same revenue twice.
"""
from copy import deepcopy
from core.store import Conflict
from .repository import fields,text,day,unique_lines,identifier
from .upstream_rules import ZERO,UNIT,decimal,money,quantity,sale_totals
from .payables import invoice_key


class SaleDocuments:
    def sale_delivery_basis(self,delivery_id):
        self.require('ADMIN','OPERATOR','REVIEWER')
        delivery=self.get(delivery_id,'sale_delivery');self.readable(delivery);self._require_sales_document_shape(delivery,'sale_delivery')
        if delivery['data']['status']!='posted':raise Conflict('请从已确认交付选择开票或退回来源。')
        billable=[];options=[]
        for source in delivery['data']['lines']:
            pair=(delivery['id'],source['id']);invoiced=self.sale_invoiced(*pair);returned=self.sale_returned(*pair,invoice_id=None)
            remaining=decimal(source['quantity'],scale=UNIT)-invoiced['quantity']-returned['quantity']
            common={'delivery_id':delivery['id'],'delivery_line_id':source['id'],'delivery_code':delivery['data']['code'],
                'item_name':source['item_name'],'unit':source['unit'],'line_type':source['line_type'],'warehouse_id':source['warehouse_id']}
            if remaining>0:
                billable.append({**common,'available_quantity':quantity(remaining)})
                options.append({**common,'available_quantity':quantity(remaining),'invoice_id':None,'invoice_line_id':None,'invoice_code':None})
            for invoice in self.rows('sale_invoice',status='posted'):
                self._require_sales_document_shape(invoice,'sale_invoice')
                for line in invoice['data']['lines']:
                    if (line['delivery_id'],line['delivery_line_id'])!=pair:continue
                    credit=self.sale_returned(*pair,invoice_id=invoice['id'],invoice_line_id=line['id'])
                    available=decimal(line['quantity'],scale=UNIT)-credit['quantity']
                    if available>0:options.append({**common,'available_quantity':quantity(available),
                        'invoice_id':invoice['id'],'invoice_line_id':line['id'],'invoice_code':invoice['data']['code']})
        return {'delivery':delivery,'billable_lines':billable,'return_options':options,'receivable':self.sale_position(delivery)}

    def delivery_line(self,delivery_id,line_id):
        line_id=text(line_id,'交付明细',maximum=80)
        row=self.get(delivery_id,'sale_delivery');self._require_sales_document_shape(row,'sale_delivery')
        if row['data']['status']!='posted':raise Conflict('来源交付尚未确认或已经冲销，请重新核对。')
        line=next((x for x in row['data']['lines'] if x['id']==line_id),None)
        if line is None:raise Conflict('明细不属于所选销售交付。')
        return row,line

    def sale_invoiced(self,delivery_id,line_id,*,exclude=None):
        rows=[x for x in self.rows('sale_invoice') if x['id']!=exclude and x['data']['status'] in {'pending','posted'}]
        for row in rows:self._require_sales_document_shape(row,'sale_invoice')
        lines=[x for row in rows for x in row['data']['lines'] if (x['delivery_id'],x['delivery_line_id'])==(delivery_id,line_id)]
        return {k:sum((decimal(x[k],scale=UNIT if k=='quantity' else decimal('0.01')) for x in lines),ZERO) for k in ('quantity','net','tax')}

    def sale_returned(self,delivery_id,line_id,*,exclude=None,invoice_id='all',invoice_line_id=None):
        lines=[]
        for row in self.rows('sale_return'):
            if row['id']==exclude or row['data']['status'] not in {'pending','posted'}:continue
            self._require_sales_document_shape(row,'sale_return')
            for x in row['data']['lines']:
                if (x['delivery_id'],x['delivery_line_id'])!=(delivery_id,line_id):continue
                if invoice_id!='all' and (x.get('invoice_id'),x.get('invoice_line_id'))!=(invoice_id,invoice_line_id):continue
                lines.append(x)
        return {k:sum((decimal(x[k],scale=UNIT if k=='quantity' else decimal('0.01')) for x in lines),ZERO) for k in ('quantity','net','tax','inventory_net')}

    def sale_invoice_values(self,body,*,exclude=None):
        v=fields(body,('invoice_number','invoice_date','posting_date','lines'),('invoice_number','invoice_date','posting_date','lines'))
        number=text(v['invoice_number'],'销售发票或结算单号',maximum=100);key=invoice_key(number)
        when,issued=day(v['posting_date']),day(v['invoice_date']);self.period(when);self.chronology(when,issued)
        if self.finance_service and when>self.finance_service.today().isoformat():raise Conflict('请按实际开具结果登记，记账日期不能晚于今天。')
        for row in self.rows('sale_invoice'):
            self._require_sales_document_shape(row,'sale_invoice')
            if row['id']!=exclude and row['data']['invoice_key']==key:
                raise Conflict('该销售发票编号已登记；原发票和更正历史须保留，请核对原记录。')
        lines=[];customer=None;refs=None;participants=set();seen=set()
        for raw in unique_lines(v['lines']):
            raw=fields(raw,('id','delivery_id','delivery_line_id','quantity'),('id','delivery_id','delivery_line_id','quantity'))
            delivery,source=self.delivery_line(raw['delivery_id'],raw['delivery_line_id']);self._require_sales_document_shape(delivery,'sale_delivery');d=delivery['data']
            if customer and d['customer']['id']!=customer['id']:raise Conflict('一份销售发票只能关联同一客户的交付。')
            customer=d['customer'];refs=d['references'];participants.add(d['business_owner'])
            pair=(delivery['id'],source['id'])
            for old in self.rows('sale_invoice',status='cancelled'):
                self._require_sales_document_shape(old,'sale_invoice')
                if old['data'].get('void_request_id') and any((x['delivery_id'],x['delivery_line_id'])==pair for x in old['data']['lines']):
                    self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
            if pair in seen:raise Conflict('同一交付明细请合并开票数量。')
            seen.add(pair);self.chronology(when,d['posting_date'])
            billed=self.sale_invoiced(*pair,exclude=exclude);returned=self.sale_returned(*pair,invoice_id=None)
            remaining=decimal(source['quantity'],scale=UNIT)-billed['quantity']-returned['quantity']
            qty=decimal(raw['quantity'],scale=UNIT,positive=True)
            if qty>remaining:raise Conflict('开票数量超过尚未开票且未退回的交付，请核对原单。')
            amounts={}
            for k in ('net','tax'):
                available=decimal(source[k])-billed[k]-returned[k]
                amounts[k]=available if qty==remaining else decimal(money(decimal(source[k])*qty/decimal(source['quantity'],scale=UNIT)))
                if amounts[k]<0 or amounts[k]>available:raise Conflict('开票金额与交付余量不符，请核对其他发票和退回记录。')
            decimal(money(amounts['net']))
            lines.append({'id':raw['id'],'delivery_id':delivery['id'],'delivery_version':delivery['version'],
                'delivery_code':d['code'],'delivery_line_id':source['id'],'item_name':source['item_name'],
                'unit':source['unit'],'quantity':quantity(qty),'net':money(amounts['net']),'tax':money(amounts['tax']),
                'references':deepcopy(d['references'])})
        recognition=min(self.get(x['delivery_id'],'sale_delivery')['data']['posting_date'] for x in lines)
        self.service_invoice_unique(number,'receivable',customer['id'],exclude=exclude,posting_date=recognition,caller='sale_invoice')
        return {'invoice_number':number,'invoice_key':key,'invoice_date':issued,'posting_date':when,
            'customer':deepcopy(customer),'references':deepcopy(refs),'lines':lines,'totals':sale_totals(lines),
            'business_participants':sorted(participants)}

    def create_sale_invoice(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('sale_invoice',{**self.sale_invoice_values(body),'status':'draft','reason':reason})

    def sale_invoice_input(self,d):
        return {k:d[k] for k in ('invoice_number','invoice_date','posting_date')}|{
            'lines':[{k:x[k] for k in ('id','delivery_id','delivery_line_id','quantity')} for x in d['lines']]}

    def validate_sale_invoice(self,row):
        self._require_sales_document_shape(row,'sale_invoice')
        actual=self.sale_invoice_values(self.sale_invoice_input(row['data']),exclude=row['id'])
        if any(actual[k]!=row['data'][k] for k in actual):raise Conflict('开票来源或交付金额已改变，请重新保存草稿。')
        self.sale_evidence(row)

    def approve_sale_invoice(self,row,reason):
        self._require_sales_document_shape(row,'sale_invoice')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交销售发票登记审批。')
        self.validate_sale_invoice(row)
        return self.save(row,{**row['data'],'status':'posted','approval':self.identity(),'approval_reason':reason},'register_invoice',reason)

    def sale_return_values(self,body,*,exclude=None):
        v=fields(body,('posting_date','return_reference','credit_reference','confirmed_return','lines'),('posting_date','return_reference','confirmed_return','lines'))
        if v['confirmed_return'] is not True:raise Conflict('请确认退回实物已验收入库，或服务终止已经双方核对。')
        when=day(v['posting_date']);self.period(when);reference=text(v['return_reference'],'退回或服务终止凭据编号',maximum=120)
        if self.finance_service and when>self.finance_service.today().isoformat():raise Conflict('请按实际验收退回或服务终止日期登记，日期不能晚于今天。')
        credit=text(v.get('credit_reference',''),'红字或抵减凭据编号',maximum=120,required=False)
        for row in self.rows('sale_return'):
            self._require_sales_document_shape(row,'sale_return')
            if row['id']!=exclude and row['data']['status']!='cancelled' and invoice_key(row['data']['return_reference'])==invoice_key(reference):
                raise Conflict('该退回凭据已登记，请核对原记录。')
        lines=[];customer=None;refs=None;participants=set();provisional={};all_used={}
        for raw in unique_lines(v['lines']):
            raw=fields(raw,('id','delivery_id','delivery_line_id','quantity','invoice_id','invoice_line_id','to_warehouse_id'),('id','delivery_id','delivery_line_id','quantity'))
            delivery,source=self.delivery_line(raw['delivery_id'],raw['delivery_line_id']);self._require_sales_document_shape(delivery,'sale_delivery');d=delivery['data']
            if customer and d['customer']['id']!=customer['id']:raise Conflict('一次退回只能关联同一客户的交付。')
            customer=d['customer'];refs=d['references'];participants.add(d['business_owner']);self.chronology(when,d['posting_date'])
            pair=(delivery['id'],source['id']);invoice_id=raw.get('invoice_id');invoice_line_id=raw.get('invoice_line_id')
            if invoice_id is not None:invoice_id=identifier(invoice_id)
            if invoice_line_id is not None:invoice_line_id=text(invoice_line_id,'发票明细',maximum=80)
            for old in self.rows('sale_return',status='cancelled'):
                self._require_sales_document_shape(old,'sale_return')
                if old['data'].get('void_request_id') and any((x['delivery_id'],x['delivery_line_id'])==pair for x in old['data']['lines']):
                    self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
            qty=decimal(raw['quantity'],scale=UNIT,positive=True);group=(*pair,invoice_id,invoice_line_id)
            used=self.sale_returned(*pair,exclude=exclude,invoice_id=invoice_id,invoice_line_id=invoice_line_id)
            current=provisional.setdefault(group,{'quantity':ZERO,'net':ZERO,'tax':ZERO})
            if invoice_id:
                invoice=self.get(invoice_id,'sale_invoice');self._require_sales_document_shape(invoice,'sale_invoice')
                original=next((x for x in invoice['data']['lines'] if x['id']==invoice_line_id and (x['delivery_id'],x['delivery_line_id'])==pair),None)
                if invoice['data']['status']!='posted' or original is None:raise Conflict('退回引用的发票明细不属于该交付，请重新选择。')
                if not credit:raise Conflict('已开票交付退回须登记红字或抵减凭据编号，并上传相应依据。')
                self.chronology(when,invoice['data']['posting_date'])
                available={k:decimal(original[k],scale=UNIT if k=='quantity' else decimal('0.01'))-used[k]-current[k] for k in current}
            else:
                if invoice_line_id:raise Conflict('请同时选择原发票和发票明细。')
                billed=self.sale_invoiced(*pair)
                available={k:decimal(source[k],scale=UNIT if k=='quantity' else decimal('0.01'))-billed[k]-used[k]-current[k] for k in current}
            if qty>available['quantity']:raise Conflict('退回数量超过对应发票或未开票部分的余量。')
            amounts={k:(available[k] if qty==available['quantity'] else decimal(money(available[k]*qty/available['quantity']))) for k in ('net','tax')}
            decimal(money(amounts['net']))
            returned=self.sale_returned(*pair,exclude=exclude);so_far=all_used.setdefault(pair,{'quantity':ZERO,'inventory_net':ZERO})
            remaining=decimal(source['quantity'],scale=UNIT)-returned['quantity']-so_far['quantity']
            remaining_cost=decimal(source['inventory_net'])-returned['inventory_net']-so_far['inventory_net']
            if qty>remaining or remaining_cost<0:raise Conflict('整单退回数量或库存金额已超出原交付，请核对全部明细。')
            cost=remaining_cost if qty==remaining else decimal(money(remaining_cost*qty/remaining))
            line={'id':raw['id'],'delivery_id':delivery['id'],'delivery_line_id':source['id'],'delivery_version':delivery['version'],
                'delivery_code':d['code'],'order_id':d['order_id'],'order_line_id':source['order_line_id'],
                'invoice_id':invoice_id,'invoice_line_id':invoice_line_id,'invoice_code':invoice['data']['code'] if invoice_id else None,
                'line_type':source['line_type'],'item_id':source['item_id'],'item_name':source['item_name'],'unit':source['unit'],
                'lot_id':source['lot_id'],'quantity':quantity(qty),'net':money(amounts['net']),'tax':money(amounts['tax']),
                'inventory_net':money(cost),'references':deepcopy(d['references'])}
            if source['line_type']=='goods':
                warehouse=self.active_catalog(raw.get('to_warehouse_id') or source['warehouse_id'],'warehouse');line['warehouse_id']=warehouse['id']
            else:line['warehouse_id']=None
            for k in ('net','tax'):current[k]+=amounts[k]
            current['quantity']+=qty;so_far['quantity']+=qty;so_far['inventory_net']+=cost;lines.append(line)
        return {'posting_date':when,'return_reference':reference,'credit_reference':credit,'confirmed_return':True,
            'customer':deepcopy(customer),'references':deepcopy(refs),'lines':lines,'totals':sale_totals(lines),
            'business_participants':sorted(participants)}

    def create_sale_return(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('sale_return',{**self.sale_return_values(body),'status':'draft','reason':reason})

    def sale_return_input(self,d):
        return {k:d[k] for k in ('posting_date','return_reference','credit_reference','confirmed_return')}|{
            'lines':[{**{k:x[k] for k in ('id','delivery_id','delivery_line_id','quantity','invoice_id','invoice_line_id')},
                'to_warehouse_id':x['warehouse_id']} for x in d['lines']]}

    def validate_sale_return(self,row):
        self._require_sales_document_shape(row,'sale_return')
        actual=self.sale_return_values(self.sale_return_input(row['data']),exclude=row['id'])
        if any(actual[k]!=row['data'][k] for k in actual):raise Conflict('退回来源或可用数量已改变，请重新保存草稿。')
        self.sale_evidence(row)

    def approve_sale_return(self,row,reason):
        self._require_sales_document_shape(row,'sale_return')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交销售退回审批。')
        self.validate_sale_return(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}};entries=[]
        for delivery_id in {x['delivery_id'] for x in d['lines'] if decimal(x['net'])+decimal(x['tax'])}:
            self.settlement_guard_credit('sale_delivery',delivery_id)
        for line in d['lines']:
            if line['line_type']=='goods':
                self.stock_move(source,line['item_id'],line['warehouse_id'],line['lot_id'],line['quantity'],line['inventory_net'],d['posting_date'],'sale_return',reason,references=line['references'])
                entries.extend([self.entry('inventory',line['inventory_net'],summary='销售退回入库',dimensions=line['references']),
                    self.entry('cost_of_sales',line['inventory_net'],debit=False,summary='转回销售成本',dimensions=line['references'])])
            entries.extend([self.entry('revenue',line['net'],summary='销售退回或服务终止',dimensions=line['references']),
                self.entry('output_tax',line['tax'],summary='退回销售税额待核对',dimensions=line['references']),
                self.entry('receivable',money(decimal(line['net'])+decimal(line['tax'])),debit=False,summary='抵减客户应收款',dimensions=line['references'])])
        journal=self.post_business_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)
