"""Sales commitments and valued goods/service delivery in the existing book.

Quantity/price routines port ruoyi-vue-pro (MIT), Copyright (c) 2021
ruoyi-vue-pro, commit 4e0818dcd0db060a14427b96b939404a7f259451.
The source bridge, valuation, approvals and accounting are first-party code.
"""
from copy import deepcopy
from collections import defaultdict
from hashlib import sha256
from core.store import Conflict,Missing,encoded
from core.record_evidence import RecordEvidence
from .repository import fields,text,day,unique_lines,DIMENSIONS,PREFIX
from .upstream_rules import ZERO,UNIT,decimal,money,quantity,sale_totals,check_sale_quantities

SALES_DOCUMENTS={'sale_quotation','sale_order','sale_order_change','sale_delivery','sale_invoice','sale_return','sale_collection'}


class Sales:
    def _require_sale_collection_journal_shape(self,row,data=None):
        """Keep a posted customer collection/refund bound to its own voucher.

        A historical row may still be displayed by the read-only audit even
        when its voucher was imported incorrectly.  New validation paths must
        never use that row as a trustworthy cash fact, however, so the exact
        bank account, receivable direction, source identity, date and source
        version are checked before a collection is revalidated or amended.
        """
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户收退款引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账客户收退款的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if source_version is not None and (type(source_version) is not int or source_version<1
                                           or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账客户收退款的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账客户收退款的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            amount=decimal(data.get('total','0'),positive=True)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户收退款的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账客户收退款的总账凭证借贷不平，请保留原记录并核对。')
        bank_account=data.get('bank_account')
        if accounts.get(bank_account)!='bank':
            raise Conflict('已记账客户收退款指定的银行科目用途不一致，请保留原记录并核对。')
        bank_accounts={entry.get('account') for entry in entries
                       if accounts.get(entry.get('account'))=='bank'
                       and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
        if bank_accounts!={bank_account}:
            raise Conflict('已记账客户收退款的实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        received=data.get('direction')=='receipt'
        expected=(('receivable',ZERO,amount),('bank',amount,ZERO)) if received else (('receivable',amount,ZERO),('bank',ZERO,amount))
        for purpose,debit_expected,credit_expected in expected:
            debit_actual=sum((decimal(entry.get('debit','0')) for entry in entries
                              if accounts.get(entry.get('account'))==purpose),ZERO)
            credit_actual=sum((decimal(entry.get('credit','0')) for entry in entries
                               if accounts.get(entry.get('account'))==purpose),ZERO)
            if debit_actual!=debit_expected or credit_actual!=credit_expected:
                raise Conflict('已记账客户收退款的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_sale_advance_journal_shape(self,row,data=None):
        """Keep a posted customer prepayment/refund bound to its own voucher."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收或退款引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账客户预收或退款的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if source_version is not None and (type(source_version) is not int or source_version<1
                                           or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账客户预收或退款的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账客户预收或退款的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            amount=decimal(data.get('total','0'),positive=True)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收或退款的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账客户预收或退款的总账凭证借贷不平，请保留原记录并核对。')
        bank_account=data.get('bank_account')
        if accounts.get(bank_account)!='bank':
            raise Conflict('已记账客户预收或退款指定的银行科目用途不一致，请保留原记录并核对。')
        try:
            bank_accounts={entry.get('account') for entry in entries
                           if accounts.get(entry.get('account'))=='bank'
                           and (decimal(entry.get('debit','0')) or decimal(entry.get('credit','0')))}
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收或退款的总账金额不可读，请保留原记录并核对。') from None
        if bank_accounts!={bank_account}:
            raise Conflict('已记账客户预收或退款的实际银行科目与原单指定科目不一致，请保留原记录并核对。')
        received=data.get('direction')=='receive'
        expected=(('customer_advance',ZERO,amount),('bank',amount,ZERO)) if received else (('customer_advance',amount,ZERO),('bank',ZERO,amount))
        try:
            for purpose,debit_expected,credit_expected in expected:
                debit_actual=sum((decimal(entry.get('debit','0')) for entry in entries
                                  if accounts.get(entry.get('account'))==purpose),ZERO)
                credit_actual=sum((decimal(entry.get('credit','0')) for entry in entries
                                   if accounts.get(entry.get('account'))==purpose),ZERO)
                if debit_actual!=debit_expected or credit_actual!=credit_expected:
                    raise Conflict('已记账客户预收或退款的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict) and str(exc).startswith('已记账客户预收或退款的') and '科目方向' in str(exc):
                raise
            raise Conflict('已记账客户预收或退款的总账金额不可读，请保留原记录并核对。') from None
        return data

    def _require_sale_advance_apply_journal_shape(self,row,data=None):
        """Keep a posted customer prepayment application bound to its voucher.

        A retained application remains readable for history/audit, but a new
        validation or reversal must not use a voucher with a different source,
        version, or control-account direction as if it were a valid settlement.
        """
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收核销引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账客户预收核销的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账客户预收核销的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list):
            raise Conflict('已记账客户预收核销的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
        try:
            amount=decimal(data.get('total','0'),positive=True)
            debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收核销的总账金额不可读，请保留原记录并核对。') from None
        if debit!=credit:
            raise Conflict('已记账客户预收核销的总账凭证借贷不平，请保留原记录并核对。')
        active=[]
        try:
            for entry in entries:
                entry_debit=decimal(entry.get('debit','0'))
                entry_credit=decimal(entry.get('credit','0'))
                if entry_debit or entry_credit:
                    active.append((entry,accounts.get(entry.get('account')),
                                   entry_debit,entry_credit))
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账客户预收核销的总账金额不可读，请保留原记录并核对。') from None
        expected_codes={purpose:self.settings()['data']['accounts'].get(purpose)
                        for purpose in ('customer_advance','receivable')}
        if len(active)!=2 or {purpose for _,purpose,_,_ in active}!={'customer_advance','receivable'}:
            raise Conflict('已记账客户预收核销的总账科目结构与业务登记不一致，请保留原记录并核对。')
        actual={}
        for entry,purpose,entry_debit,entry_credit in active:
            if entry.get('account')!=expected_codes.get(purpose) or purpose in actual:
                raise Conflict('已记账客户预收核销的总账科目结构与业务登记不一致，请保留原记录并核对。')
            actual[purpose]=(entry_debit,entry_credit)
        if actual.get('customer_advance')!=(amount,ZERO) or actual.get('receivable')!=(ZERO,amount):
            raise Conflict('已记账客户预收核销的客户预收或应收科目方向、金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_sales_document_shape(self,row,kind=None):
        """Reject incomplete retained sales facts before deriving a new fact.

        Old rows stay readable through the history/audit paths, but a malformed
        source must never be treated as a valid order, delivery, receivable or
        customer-funding basis.  The required fields mirror the first-party
        writers below and deliberately avoid requiring originals because the
        existing evidence adapter owns that optional attachment policy.
        """
        data=row.get('data') if isinstance(row,dict) else None
        actual=kind or (row.get('kind','').removeprefix(PREFIX) if isinstance(row,dict) else '')
        required={
            'sale_quotation':('code','status','title','customer','quoted_on','valid_until','references','lines','totals','currency','created_by'),
            'sale_order':('code','status','title','customer','order_date','expected_date','references','lines','totals','currency','created_by'),
            'sale_order_change':('code','status','order_id','source_version','source_basis','order_snapshot','effective_on','title','customer','references','lines','totals','created_by'),
            'sale_delivery':('code','status','order_id','order_version','customer','posting_date','due_date','delivery_reference','references','lines','totals','created_by'),
            'sale_invoice':('code','status','invoice_number','invoice_key','invoice_date','posting_date','customer','references','lines','totals','created_by'),
            'sale_return':('code','status','posting_date','return_reference','confirmed_return','customer','references','lines','totals','created_by'),
            'sale_collection':('code','status','direction','bank_account','posting_date','customer','allocations','total','references','created_by'),
            'sale_advance':('code','status','direction','customer','posting_date','bank_account','total','references','created_by'),
            'sale_advance_apply':('code','status','advance_id','advance_version','delivery_id','delivery_version','posting_date','customer','total','references','created_by'),
        }.get(actual,())
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+actual or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史销售来源缺少客户、金额、明细、版本或归属快照，请保留原记录并核对。')
        statuses={'draft','returned','pending','approved','posted','closed','awarded','cancelled'}
        if data.get('status') not in statuses:
            raise Conflict('历史销售来源状态无法确认，请保留原记录并核对。')
        if actual in {'sale_quotation','sale_order','sale_order_change','sale_delivery','sale_invoice','sale_return','sale_advance','sale_advance_apply'}:
            if not isinstance(data.get('customer'),dict) or not data['customer'].get('id') or not data['customer'].get('version'):
                raise Conflict('历史销售来源缺少客户身份或版本快照，请保留原记录并核对。')
            if not isinstance(data.get('references'),dict) or not isinstance(data.get('created_by'),dict):
                raise Conflict('历史销售来源归属或经办身份快照无法确认，请保留原记录并核对。')
        if actual in {'sale_quotation','sale_order','sale_order_change','sale_delivery','sale_invoice','sale_return'} and not isinstance(data.get('lines'),list):
            raise Conflict('历史销售来源明细结构无法确认，请保留原记录并核对。')
        if actual=='sale_collection' and (data.get('direction') not in {'receipt','refund'} or not isinstance(data.get('allocations'),list)):
            raise Conflict('历史客户收退款方向或分配明细无法确认，请保留原记录并核对。')
        if actual=='sale_advance' and data.get('direction') not in {'receive','refund'}:
            raise Conflict('历史客户预收方向无法确认，请保留原记录并核对。')
        if actual=='sale_order_change':
            if type(data.get('source_version')) is not int or not isinstance(data.get('order_snapshot'),dict):
                raise Conflict('历史销售订单变更缺少原订单版本或快照，请保留原记录并核对。')
        if actual=='sale_delivery' and type(data.get('order_version')) is not int:
            raise Conflict('历史销售交付缺少原订单版本，请保留原记录并核对。')
        if actual=='sale_advance_apply' and any(type(data.get(key)) is not int for key in ('advance_version','delivery_version')):
            raise Conflict('历史客户预收核销缺少来源版本，请保留原记录并核对。')
        if data.get('status') in {'approved','posted','closed'} and not isinstance(data.get('approval'),dict):
            raise Conflict('已审批销售来源缺少审批封存，请保留原记录并核对。')
        if data.get('status')=='posted' and actual in {'sale_delivery','sale_return','sale_collection','sale_advance','sale_advance_apply'} and not data.get('journal_id'):
            raise Conflict('已记账销售来源缺少总账凭证，请保留原记录并核对。')
        return data

    def customer(self,object_id,*,active=True):
        row=self.get(object_id,'customer');self._require_catalog_shape(row,'customer');d=row['data']
        if active and d['status']!='active':raise Conflict('客户资料已停用，请重新选择或核对原业务。')
        return {'id':row['id'],'version':row['version'],'code':d['code'],'name':d['name']}

    def sale_references(self,references,customer):
        return {**self.references(fields(references or {},DIMENSIONS)),'customer':deepcopy(customer)}

    def sale_quotation_values(self,body):
        """Normalize a customer quotation without creating revenue or stock facts."""
        v=fields(body,('customer_id','title','quoted_on','valid_until','references','lines','note'),
            ('customer_id','title','quoted_on','valid_until','lines'))
        quoted,valid=day(v['quoted_on']),day(v['valid_until'])
        self.chronology(valid,quoted)
        # Reuse the order line validator so goods/service pricing, tax rate,
        # master-data versions and attribution references have one canonical
        # path.  The resulting values are stored under quotation dates and do
        # not imply an approved order, delivery, receivable or journal.
        normalized=self.sale_order_values({'customer_id':v['customer_id'],'title':v['title'],
            'order_date':quoted,'expected_date':valid,'references':v.get('references',{}),
            'lines':v['lines'],'note':v.get('note','')})
        return {'title':normalized['title'],'customer':normalized['customer'],'quoted_on':quoted,
            'valid_until':valid,'references':normalized['references'],'lines':normalized['lines'],
            'totals':normalized['totals'],'note':normalized['note'],'currency':'CNY'}

    def sale_quotation_input(self,d):
        lines=[]
        for x in d['lines']:
            values={k:x[k] for k in ('id','line_type','quantity','unit_price','tax_rate')}
            if x['line_type']=='goods':values.update(item_id=x['item_id'],warehouse_id=x['warehouse_id'])
            else:values.update(description=x['item_name'],unit=x['unit'])
            lines.append(values)
        return {'customer_id':d['customer']['id'],'title':d['title'],'quoted_on':d['quoted_on'],
            'valid_until':d['valid_until'],'note':d.get('note',''),
            'references':{k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},'lines':lines}

    def validate_sale_quotation(self,row):
        self._require_sales_document_shape(row,'sale_quotation')
        actual=self.sale_quotation_values(self.sale_quotation_input(row['data']))
        if any(actual[k]!=row['data'][k] for k in actual):
            raise Conflict('客户、品目或报价资料已有更新，请重新保存报价后审批。')

    def create_sale_quotation(self,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER')
        return self.new('sale_quotation',{**self.sale_quotation_values(body),'status':'draft','reason':reason})

    def edit_sale_quotation(self,row,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER');self._require_sales_document_shape(row,'sale_quotation');self.editable(row)
        if row['data'].get('awarded_order_id') or any(x['data'].get('quotation_id')==row['id'] and x['data'].get('status')!='cancelled' for x in self.rows('sale_order')):
            raise Conflict('报价已经生成销售订单，请保留原报价并另建补充报价。')
        return self.save(row,{**row['data'],**self.sale_quotation_values(body),'status':'draft'},'edit',reason)

    def approve_sale_quotation(self,row,reason):
        self._require_sales_document_shape(row,'sale_quotation')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交销售报价审批。')
        self.validate_sale_quotation(row)
        return self.save(row,{**row['data'],'status':'approved','reopening':False,'approval':self.identity(),'approval_reason':reason},'approve',reason)

    def award_sale_quotation(self,row,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER')
        self._require_sales_document_shape(row,'sale_quotation')
        if row['data']['status']!='approved':raise Conflict('只有已批准的销售报价可以生成订单。')
        if row['data'].get('awarded_order_id') or any(x['data'].get('quotation_id')==row['id'] and x['data'].get('status')!='cancelled' for x in self.rows('sale_order')):
            raise Conflict('该销售报价已经生成订单，请打开原订单。')
        values=fields(body,('order_date','expected_date'),('order_date','expected_date'))
        order_date,expected=day(values['order_date']),day(values['expected_date'])
        self.chronology(expected,order_date);self.chronology(order_date,row['data']['quoted_on'])
        q=row['data'];lines=[]
        if self.finance_service and q['valid_until']<self.finance_service.today().isoformat():
            raise Conflict('销售报价已超过有效期，请保留原报价并重新编制有效报价。')
        self.chronology(q['valid_until'],order_date)
        for line in q['lines']:
            item={k:line[k] for k in ('id','line_type','quantity','unit_price','tax_rate')}
            if line['line_type']=='goods':item.update(item_id=line['item_id'],warehouse_id=line['warehouse_id'])
            else:item.update(description=line['item_name'],unit=line['unit'])
            lines.append(item)
        order_values=self.sale_order_values({'customer_id':q['customer']['id'],'title':q['title'],
            'order_date':order_date,'expected_date':expected,
            'references':{k:(q['references'].get(k) or {}).get('id') for k in DIMENSIONS},
            'lines':lines,'note':q.get('note','')})
        order=self.new('sale_order',{**order_values,'quotation_id':row['id'],'quotation_version':row['version'],
            'quotation_code':q['code'],'status':'draft','reason':reason})
        self.save(row,{**q,'status':'awarded','awarded_order_id':order['id'],'awarded_order_version':order['version'],
            'award_reason':reason},'award',reason)
        return order

    def sale_order_values(self,body):
        v=fields(body,('customer_id','title','order_date','expected_date','references','lines','note'),
            ('customer_id','title','order_date','expected_date','lines'))
        customer=self.customer(v['customer_id']);ordered,expected=day(v['order_date']),day(v['expected_date'])
        self.chronology(expected,ordered);refs=self.sale_references(v.get('references',{}),customer);lines=[]
        for line in unique_lines(v['lines']):
            line=fields(line,('id','line_type','item_id','warehouse_id','description','unit','quantity','unit_price','tax_rate'),
                ('id','line_type','quantity','unit_price'))
            if not isinstance(line['line_type'],str) or line['line_type'] not in {'goods','service'}:raise Conflict('请选择商品交付或服务验收。')
            qty=decimal(line['quantity'],scale=UNIT,positive=True);price=decimal(line['unit_price'],scale=UNIT,positive=True)
            rate=decimal(line.get('tax_rate','0'),scale=UNIT)
            if rate<ZERO or rate>100:raise Conflict('税额比例不能为负数或超过百分之百。')
            item={'id':line['id'],'line_type':line['line_type'],'quantity':quantity(qty),
                'unit_price':quantity(price),'tax_rate':quantity(rate),'net':money(qty*price)}
            decimal(item['net']);item['tax']=money(decimal(item['net'])*rate/100)
            if line['line_type']=='goods':
                product=self.active_catalog(line.get('item_id'),'item');warehouse=self.active_catalog(line.get('warehouse_id'),'warehouse')
                item.update(item_id=product['id'],item_name=product['data']['name'],unit=product['data']['unit'],
                    warehouse_id=warehouse['id'],warehouse_name=warehouse['data']['name'])
            else:
                item.update(item_name=text(line.get('description'),'服务内容',maximum=200),
                    unit=text(line.get('unit','项'),'服务单位',maximum=20),item_id=None,warehouse_id=None)
            lines.append(item)
        return {'title':text(v['title'],'订单名称',maximum=120),'customer':customer,'order_date':ordered,
            'expected_date':expected,'references':refs,'lines':lines,'totals':sale_totals(lines),
            'note':text(v.get('note',''),'销售约定',maximum=1000,required=False),'currency':'CNY'}

    def create_sale_order(self,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER')
        return self.new('sale_order',{**self.sale_order_values(body),'status':'draft','reason':reason})

    def sale_order_input(self,d):
        lines=[]
        for x in d['lines']:
            values={k:x[k] for k in ('id','line_type','quantity','unit_price','tax_rate')}
            if x['line_type']=='goods':values.update(item_id=x['item_id'],warehouse_id=x['warehouse_id'])
            else:values.update(description=x['item_name'],unit=x['unit'])
            lines.append(values)
        return {'customer_id':d['customer']['id'],'title':d['title'],'order_date':d['order_date'],
            'expected_date':d['expected_date'],'note':d['note'],
            'references':{k:(d['references'].get(k) or {}).get('id') for k in DIMENSIONS},'lines':lines}

    def validate_sale_order(self,row):
        self._require_sales_document_shape(row,'sale_order')
        actual=self.sale_order_values(self.sale_order_input(row['data']))
        if any(actual[k]!=row['data'][k] for k in actual):raise Conflict('客户或销售资料已有更新，请重新保存订单后审批。')

    def edit_sale_order(self,row,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER');self._require_sales_document_shape(row,'sale_order');self.editable(row)
        values=self.sale_order_values(body)
        if any(x['data']['order_id']==row['id'] and x['data']['status'] in {'pending','posted'} for x in self.rows('sale_delivery')):
            before=self.sale_order_input(row['data']);after=self.sale_order_input({**row['data'],**values})
            if any(before[k]!=after[k] for k in ('customer_id','order_date','lines')):
                raise Conflict('订单已有交付，请保留原客户和已批准明细；新增或改价请另建补充订单。')
        return self.save(row,{**row['data'],**values,'status':'draft'},'edit',reason)

    def approve_sale_order(self,row,reason):
        self._require_sales_document_shape(row,'sale_order')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交销售订单审批。')
        self.validate_sale_order(row)
        return self.save(row,{**row['data'],'status':'approved','reopening':False,'approval':self.identity(),'approval_reason':reason},'approve',reason)

    def sale_change_activity(self,order_id):
        """Return posted delivery quantities and whether downstream facts exist."""
        delivered=defaultdict(lambda:ZERO);pending=False;downstream=False
        delivery_ids=set()
        for row in self.rows('sale_delivery'):
            d=row['data']
            if d.get('order_id')!=order_id:continue
            delivery_ids.add(row['id'])
            if d.get('status')=='pending':pending=True
            if d.get('status')=='posted':
                for line in d.get('lines',[]):delivered[line['order_line_id']]+=decimal(line['quantity'],scale=UNIT)
        for kind in ('sale_invoice','sale_return','sale_collection'):
            for row in self.rows(kind):
                d=row['data']
                if any(x.get('delivery_id') in delivery_ids for x in d.get('lines',[])+d.get('allocations',[])) and d.get('status') in {'pending','approved','posted'}:
                    downstream=True
        return delivered,pending,downstream

    @staticmethod
    def sale_order_terms_basis(order):
        d=order['data']
        return sha256(encoded({k:d.get(k) for k in ('title','order_date','expected_date','customer','references','lines','totals','note','last_change_id')}).encode()).hexdigest()

    def sale_order_change_values(self,body,*,exclude=None):
        v=fields(body,('order_id','source_version','effective_on','title','expected_date','note','lines'),
            ('order_id','source_version','effective_on','title','expected_date','lines'))
        order=self.readable(self.get(v['order_id'],'sale_order'));self._require_sales_document_shape(order,'sale_order');d=order['data']
        if d['status']!='approved':raise Conflict('请从已审批且仍在执行的销售订单申请变更；已关闭订单请先申请重开。')
        if type(v['source_version']) is not int or v['source_version']!=order['version']:
            raise Conflict('销售订单已更新，请重新读取原订单再保存变更。')
        if any(r['id']!=exclude and r['data'].get('order_id')==order['id'] for r in self.rows('sale_order_change',status='pending')):
            raise Conflict('本销售订单已有待审批变更，请先处理原申请。')
        if any(r['data'].get('target_id')==order['id'] for r in self.rows('void_request',status='pending')):
            raise Conflict('本销售订单已有待审批冲销，请先处理原申请，再申请订单变更。')
        effective=self.validate_posting_day(v['effective_on']);self.chronology(effective,d['order_date'])
        if d.get('last_change_id'):self.chronology(effective,self.get(d['last_change_id'],'sale_order_change')['data']['effective_on'])
        expected=day(v['expected_date']);self.chronology(expected,d['order_date']);self.chronology(expected,effective)
        delivered,pending,downstream=self.sale_change_activity(order['id'])
        if pending:raise Conflict('销售订单还有待审批交付，请先处理交付后再申请订单变更。')
        originals={x['id']:x for x in d.get('lines',[])};raw_lines=unique_lines(v['lines'])
        if {x['id'] for x in raw_lines}!=set(originals):raise Conflict('销售订单变更必须保留原明细集合，新增业务请另建销售订单。')
        lines=[]
        for raw in raw_lines:
            item=fields(raw,('id','quantity','unit_price','tax_rate'),('id','quantity','unit_price'))
            original=originals.get(item['id']);qty=decimal(item['quantity'],scale=UNIT,positive=True);price=decimal(item['unit_price'],scale=UNIT,positive=True)
            rate=decimal(item.get('tax_rate',original.get('tax_rate','0')),scale=UNIT)
            if rate<ZERO or rate>100:raise Conflict('销售订单变更税率不能为负数或超过百分之百。')
            if qty<delivered[original['id']]:raise Conflict('销售订单变更数量不能低于已交付事实；退回历史不改写原已交付。')
            if downstream and any(item_value!=original_value for item_value,original_value in ((quantity(price),original['unit_price']),(quantity(rate),original.get('tax_rate','0')))):
                raise Conflict('销售订单已有开票、退回或收退款事实，不能回写原价格或税率；请另建补充订单。')
            net=decimal(money(qty*price));line=deepcopy(original);line.update(quantity=quantity(qty),unit_price=quantity(price),tax_rate=quantity(rate),net=money(net),tax=money(net*rate/100));lines.append(line)
        commercial={'title':text(v['title'],'变更后销售名称',maximum=120),'order_date':d['order_date'],'expected_date':expected,
            'customer':deepcopy(d['customer']),'references':deepcopy(d['references']),'lines':lines,'totals':sale_totals(lines),
            'note':text(v.get('note',''),'变更后销售约定',maximum=1000,required=False),'currency':'CNY'}
        if all(commercial[k]==d.get(k) for k in ('title','order_date','expected_date','customer','references','lines','totals','note')):
            raise Conflict('本次内容与原销售订单相同，请填写需要变更的部分。')
        participants=set(d.get('business_participants',[]))|set(d.get('fact_editors',[]))|{d['business_owner'],d['created_by']['username']}
        return {**commercial,'order_id':order['id'],'order_code':d['code'],'source_version':order['version'],
            'source_basis':self.sale_order_terms_basis(order),'order_snapshot':deepcopy(order),'effective_on':effective,
            'prior_change_id':d.get('last_change_id'),'business_owner':d['business_owner'],'business_participants':sorted(participants)}

    def create_sale_order_change(self,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER')
        return self.new('sale_order_change',{**self.sale_order_change_values(body),'status':'draft','reason':reason})

    def edit_sale_order_change(self,row,body,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER');self._require_sales_document_shape(row,'sale_order_change');self.editable(row)
        return self.save(row,{**row['data'],**self.sale_order_change_values(body,exclude=row['id']),'status':'draft'},'edit',reason)

    def validate_sale_order_change(self,row):
        self._require_sales_document_shape(row,'sale_order_change');d=row['data'];order=self.get(d['order_id'],'sale_order');self._require_sales_document_shape(order,'sale_order')
        raw={'order_id':d['order_id'],'source_version':order['version'],'effective_on':d['effective_on'],'title':d['title'],
            'expected_date':d['expected_date'],'note':d.get('note',''),'lines':[{k:x[k] for k in ('id','quantity','unit_price','tax_rate')} for x in d['lines']]}
        actual=self.sale_order_change_values(raw,exclude=row['id'])
        if any(actual[k]!=d.get(k) for k in actual if k not in {'source_version','order_snapshot'}):
            raise Conflict('销售订单、交付或资金事实已有变化，请重新读取原单并保存变更草稿。')
        self.sale_evidence(row);return order

    def approve_sale_order_change(self,row,reason):
        self._require_sales_document_shape(row,'sale_order_change')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交本次销售订单变更审批。')
        order=self.validate_sale_order_change(row);d=row['data']
        updates={k:deepcopy(d[k]) for k in ('title','expected_date','customer','references','lines','totals','note')}
        changed=self.save(order,{**order['data'],**updates,'last_change_id':row['id'],'last_change_on':d['effective_on'],
            'change_approval':self.identity(),'approval':self.identity(),
            'fact_editors':sorted(set(order['data'].get('fact_editors',[]))|set(d.get('fact_editors',[]))|{d['created_by']['username'],d['submitted_by']['username']})},'approved_sale_order_change',reason)
        return self.save(row,{**d,'status':'approved','approval':self.identity(),'approval_reason':reason,
            'approval_source_version':order['version'],'applied_source_snapshot':deepcopy(order),'result_order_version':changed['version'],
            'result_terms_basis':self.sale_order_terms_basis(changed)},'approve',reason)

    def sale_fulfilled(self,order_id,*,exclude=None,pending=True):
        result=defaultdict(lambda:{'quantity':ZERO,'net':ZERO,'tax':ZERO})
        states={'posted','pending'} if pending else {'posted'}
        deliveries=[r for r in self.rows('sale_delivery') if r['data']['order_id']==order_id and r['id']!=exclude and r['data']['status'] in states]
        for row in deliveries:
            for x in row['data']['lines']:
                for k in ('quantity','net','tax'):result[x['order_line_id']][k]+=decimal(x[k],scale=UNIT if k=='quantity' else decimal('0.01'))
        for row in self.rows('sale_return',status='posted'):
            for x in row['data']['lines']:
                if x['order_id']==order_id:
                    for k in ('quantity','net','tax'):result[x['order_line_id']][k]-=decimal(x[k],scale=UNIT if k=='quantity' else decimal('0.01'))
        return result

    def sale_delivery_values(self,body,*,exclude=None):
        v=fields(body,('order_id','order_change_id','posting_date','due_date','delivery_reference','lines'),
            ('order_id','posting_date','due_date','delivery_reference','lines'))
        order=self.get(v['order_id'],'sale_order');self._require_sales_document_shape(order,'sale_order');d=order['data']
        if d['status']!='approved':raise Conflict('请从已批准且尚未结束的销售订单登记交付。')
        self.customer(d['customer']['id']);when,due=day(v['posting_date']),day(v['due_date'])
        self.period(when);self.chronology(when,d['order_date']);self.chronology(due,when)
        for old in self.rows('sale_delivery',status='cancelled'):
            if old['data']['order_id']==order['id'] and old['data'].get('void_request_id'):
                self.chronology(when,self.get(old['data']['void_request_id'],'void_request')['data']['posting_date'])
        if self.finance_service and when>self.finance_service.today().isoformat():raise Conflict('请按实际签收或验收日期登记，日期不能晚于今天。')
        reference=text(v['delivery_reference'],'签收或验收凭据编号',maximum=120)
        from .payables import invoice_key
        for row in self.rows('sale_delivery'):
            if row['id']!=exclude and row['data']['status']!='cancelled' and row['data']['customer']['id']==d['customer']['id'] and invoice_key(row['data']['delivery_reference'])==invoice_key(reference):
                raise Conflict('该客户的同号交付凭据已登记，请核对原记录。')
        occupied=self.sale_fulfilled(order['id'],exclude=exclude);ordered={x['id']:x for x in d['lines']};lines=[];stock={}
        for raw in unique_lines(v['lines']):
            raw=fields(raw,('id','order_line_id','quantity','lot_id'),('id','order_line_id','quantity'))
            source=ordered.get(text(raw['order_line_id'],'订单明细',maximum=80))
            if source is None:raise Conflict('交付明细不属于所选销售订单。')
            qty=decimal(raw['quantity'],scale=UNIT,positive=True);used=occupied[source['id']]
            remaining=decimal(source['quantity'],scale=UNIT)-used['quantity']
            if qty>remaining:raise Conflict('本次交付超过订单未交数量，请核对退回和其他待审批交付。')
            net=decimal(source['net'])-used['net'] if qty==remaining else decimal(money(decimal(source['net'])*qty/decimal(source['quantity'],scale=UNIT)))
            tax=decimal(source['tax'])-used['tax'] if qty==remaining else decimal(money(decimal(source['tax'])*qty/decimal(source['quantity'],scale=UNIT)))
            if net<0 or tax<0:raise Conflict('本次交付金额与原单余量不符，请核对已交付及退回记录。')
            line={**deepcopy(source),'id':raw['id'],'order_line_id':source['id'],'quantity':quantity(qty),'net':money(net),'tax':money(tax),'inventory_net':'0.00'}
            if source['line_type']=='goods':
                self.active_catalog(source['item_id'],'item');self.active_catalog(source['warehouse_id'],'warehouse')
                line['lot_id']=text(raw.get('lot_id'),'库存批次',maximum=160)
                line['inventory_net']=money(self.allocate_stock_value(source['item_id'],source['warehouse_id'],line['lot_id'],quantity(qty),when,stock,exclude=exclude))
            else:line['lot_id']=None
            for k,amount in (('quantity',qty),('net',net),('tax',tax)):used[k]+=amount
            lines.append(line)
        check_sale_quantities({k:x['quantity'] for k,x in ordered.items()},{k:quantity(x['quantity']) for k,x in occupied.items()})
        return {'order_id':order['id'],'order_version':order['version'],'order_code':d['code'],'order_change_id':v.get('order_change_id',d.get('last_change_id')),'title':d['title'],
            'customer':deepcopy(d['customer']),'posting_date':when,'due_date':due,'delivery_reference':reference,
            'lines':lines,'totals':sale_totals(lines),'references':deepcopy(d['references']),
            'business_owner':d['business_owner'],'business_participants':[d['business_owner']]}

    def create_sale_delivery(self,body,reason):
        self.require('ADMIN','OPERATOR')
        return self.new('sale_delivery',{**self.sale_delivery_values(body),'status':'draft','reason':reason})

    def sale_delivery_input(self,d):
        return {k:d[k] for k in ('order_id','posting_date','due_date','delivery_reference')}|{'order_change_id':d.get('order_change_id')}|{
            'lines':[{k:x[k] for k in ('id','order_line_id','quantity','lot_id')} for x in d['lines']]}

    def validate_sale_delivery(self,row):
        self._require_sales_document_shape(row,'sale_delivery')
        actual=self.sale_delivery_values(self.sale_delivery_input(row['data']),exclude=row['id'])
        if any(actual[k]!=row['data'][k] for k in actual):raise Conflict('订单、库存或交付计价已有更新，请重新保存交付草稿。')
        self.sale_evidence(row)

    def sale_evidence(self,row):
        self._require_sales_document_shape(row)
        return RecordEvidence(self.store,row['kind'],None).check(row['id'],row['data'].get('originals',[]),self.db)

    def approve_sale_delivery(self,row,reason):
        self._require_sales_document_shape(row,'sale_delivery')
        self.approve_actor(row)
        if row['data']['status']!='pending':raise Conflict('请先提交销售交付审批。')
        self.validate_sale_delivery(row);d=row['data'];source={**row,'data':{**d,'approval':self.identity(),'approval_reason':reason}};entries=[]
        for line in d['lines']:
            if line['line_type']=='goods':
                cost=line['inventory_net']
                self.stock_move(source,line['item_id'],line['warehouse_id'],line['lot_id'],quantity(-decimal(line['quantity'],scale=UNIT)),money(-decimal(cost)),d['posting_date'],'sale_delivery',reason)
                entries.extend([self.entry('cost_of_sales',cost,summary='商品销售成本',dimensions=d['references']),
                    self.entry('inventory',cost,debit=False,summary='销售商品出库',dimensions=d['references'])])
            entries.extend([self.entry('revenue',line['net'],debit=False,summary='销售交付确认收入',dimensions=d['references']),
                self.entry('output_tax',line['tax'],debit=False,summary='销售税额待核对',dimensions=d['references']),
                self.entry('receivable',money(decimal(line['net'])+decimal(line['tax'])),summary='确认客户应收款',dimensions=d['references'])])
        journal=self.post_business_journal(source,d['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def close_sale_order(self,row,reason):
        self.require('ADMIN','OPERATOR')
        self._require_sales_document_shape(row,'sale_order')
        if row['data']['status']!='approved':raise Conflict('仅已批准订单可以结束未交余量。')
        if any(x['data']['order_id']==row['id'] for x in self.rows('sale_delivery',status='pending')):raise Conflict('请先处理待审批交付，再结束订单。')
        return self.save(row,{**row['data'],'status':'closed'},'close',reason)

    def reopen_sale_order(self,row,reason):
        self.require('ADMIN','OPERATOR','BUSINESS_USER')
        self._require_sales_document_shape(row,'sale_order')
        if row['data']['status']!='closed':raise Conflict('该订单尚未结束余量。')
        return self.save(row,{**row['data'],'status':'pending','reopening':True,
            'prior_approval':deepcopy(row['data'].get('approval')),'approval':None,'submitted_by':self.identity()},'reopen',reason)

    def sale_order_change_report_sheets(self,snapshot):
        from decimal import Decimal
        rows=[['变更申请','原销售订单','状态','生效日期','申请原版本','审批时原版本','生效后版本','审批账号','变更说明']]
        detail=[['变更申请','原销售订单','原明细ID','类型','原数量','变更后数量','原未税单价','新未税单价','原未税金额','新未税金额','依据']]
        for row in snapshot.get('sales_order_change_records',[]):
            d=row['data'];original={x['id']:x for x in (d.get('order_snapshot') or {}).get('data',{}).get('lines',[])}
            rows.append([d['code'],d.get('order_code',''),'已生效' if d.get('status')=='approved' else '未生效',d.get('effective_on',''),d.get('source_version',''),d.get('approval_source_version',''),d.get('result_order_version',''),(d.get('approval') or {}).get('username',''),d.get('reason','')])
            new={x['id']:x for x in d.get('lines',[])}
            for key in sorted(set(original)|set(new)):
                before=original.get(key);after=new.get(key)
                detail.append([d['code'],d.get('order_code',''),key,(after or before or {}).get('line_type',''),before.get('quantity','') if before else '',after.get('quantity','') if after else '',Decimal(before['unit_price']) if before else '',Decimal(after['unit_price']) if after else '',Decimal(before['net']) if before else '',Decimal(after['net']) if after else '','已交付事实按原记录保留；订单变更只影响未履约当前约定'])
        return [('销售订单变更记录',rows),('销售订单变更前后对照',detail)]
