"""Valued stock, reversals and supplier returns.

Balance-plus-movement insertion ports ErpStockRecordServiceImpl.createStockRecord,
Copyright (c) 2021 ruoyi-vue-pro, MIT, commit 4e0818dcd0db060a14427b96b939404a7f259451.
Valuation, dated negative-stock checks and GL/credit bridge are local additions.
"""
from copy import deepcopy
from uuid import uuid4
from core.store import Conflict,Missing
from .repository import fields, text, day, unique_lines, identifier
from .upstream_rules import ZERO, UNIT, decimal, money, quantity, stock_after
from .valuation import apportion


class Stock:
    def _require_return_journal_shape(self,row,data=None):
        """Require a posted supplier-return voucher to match each return leg."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账供应商退货引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账供应商退货的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账供应商退货的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list) or not entries:
            raise Conflict('已记账供应商退货的总账凭证明细不可读，请保留原记录并核对。')
        accounts={x['data'].get('code'):x['data'] for x in self.rows('account')
                  if isinstance(x,dict) and isinstance(x.get('data'),dict)}
        expected_codes=self.settings()['data'].get('accounts') or {}
        expected={'inventory':[ZERO,ZERO],'payable':[ZERO,ZERO],'input_tax':[ZERO,ZERO],
                  'grni':[ZERO,ZERO],'purchase_variance':[ZERO,ZERO]}
        for line in data.get('lines') or []:
            inventory=decimal(line.get('inventory_net','0'))
            expected['inventory'][1]+=inventory
            if line.get('bill_id'):
                net=decimal(line.get('net','0'));tax=decimal(line.get('tax','0'));variance=net-inventory
                expected['payable'][0]+=net+tax;expected['input_tax'][1]+=tax
                if variance<ZERO:expected['purchase_variance'][0]+=-variance
                elif variance>ZERO:expected['purchase_variance'][1]+=variance
            else:
                expected['grni'][0]+=inventory
        expected={purpose:tuple(values) for purpose,values in expected.items()
                  if values[0]!=ZERO or values[1]!=ZERO}
        for purpose in expected:
            code=expected_codes.get(purpose);account=accounts.get(code)
            if not code or not isinstance(account,dict) or account.get('status')!='active' or account.get('purpose')!=purpose:
                raise Conflict('账套缺少供应商退货所需的精确存货、应付、税额、暂估或价差科目，请保留原记录并核对。')
        actual={purpose:[ZERO,ZERO] for purpose in expected}
        try:
            debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            for entry in entries:
                debit=decimal(entry.get('debit','0'));credit=decimal(entry.get('credit','0'))
                if not debit and not credit:continue
                account=accounts.get(entry.get('account'));purpose=account.get('purpose') if isinstance(account,dict) else None
                if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账供应商退货的总账科目结构与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=debit;actual[purpose][1]+=credit
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账供应商退货的总账金额或科目结构不可读，请保留原记录并核对。') from None
        if debit_total!=credit_total:
            raise Conflict('已记账供应商退货的总账凭证借贷不平，请保留原记录并核对。')
        for purpose,(debit_expected,credit_expected) in expected.items():
            if tuple(actual[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账供应商退货的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_return_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','posting_date','return_reference','lines','supplier_id','total')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_return' or any(data.get(key) is None for key in required):
            raise Conflict('历史退货单缺少日期、来源、供应商或金额快照，不能继续办理。')
        if data['status'] not in {'draft','returned','pending','posted','cancelled'} or not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史退货单状态或明细无法确认，不能继续办理。')
        if data['status']=='posted' and not data.get('journal_id'):
            raise Conflict('已记账退货单缺少原总账凭证，不能冲销或继续抵减应付。')
        line_total=ZERO
        seen=set()
        for line in data['lines']:
            required_line=('id','receipt_id','receipt_line_id','quantity','item_id','warehouse_id','lot_id','order_id','order_line_id','net','tax','inventory_net','references')
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen or any(line.get(key) is None for key in required_line):
                raise Conflict('历史退货明细缺少收货、批次、数量、金额或归属快照，不能继续办理。')
            try:decimal(line['quantity'],scale=UNIT,positive=True);decimal(line['net']);decimal(line['tax']);decimal(line['inventory_net'])
            except (Conflict,TypeError,ValueError):raise Conflict('历史退货明细数量或金额无法确认，不能继续办理。') from None
            if decimal(line['net'])<ZERO or decimal(line['tax'])<ZERO or decimal(line['inventory_net'])<ZERO:
                raise Conflict('历史退货明细金额不能为负数，不能继续办理。')
            try:
                receipt=self.get(line['receipt_id'],'receipt')
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('历史退货明细引用的收货记录不存在或不可读，不能继续办理。') from None
            self._require_receipt_shape(receipt)
            receipt_data=receipt['data']
            if line.get('receipt_version') is not None and line['receipt_version']>receipt['version']:
                raise Conflict('历史退货保存的收货来源版本高于当前收货，不能继续办理。')
            source_line=next((x for x in receipt_data.get('lines',[]) if x.get('id')==line['receipt_line_id']),None)
            if source_line is None:
                raise Conflict('历史退货明细无法回到原收货明细，不能继续办理。')
            if any(line.get(key)!=source_line.get(key) for key in ('item_id','warehouse_id','order_line_id')):
                raise Conflict('历史退货明细品目、仓库或订单行与原收货不一致，不能继续办理。')
            if decimal(line['quantity'],scale=UNIT)>decimal(source_line.get('quantity','0'),scale=UNIT):
                raise Conflict('历史退货数量超过原收货数量，不能继续办理。')
            if line.get('order_id')!=receipt_data.get('order_id'):
                raise Conflict('历史退货订单来源与原收货不一致，不能继续办理。')
            supplier_ref=(receipt_data.get('references') or {}).get('supplier') or {}
            if data.get('supplier_id')!=supplier_ref.get('id'):
                raise Conflict('历史退货供应商与原收货供应商不一致，不能继续办理。')
            if line.get('bill_id') and not line.get('bill_line_id'):
                raise Conflict('历史退货发票抵减明细缺少原发票行，不能继续办理。')
            if line.get('bill_id'):
                try:
                    bill=self.get(line['bill_id'],'bill')
                except (Conflict,TypeError,KeyError,ValueError):
                    raise Conflict('历史退货明细引用的应付发票不存在或不可读，不能继续办理。') from None
                if bill['data'].get('status')!='posted':
                    raise Conflict('历史退货明细引用的应付发票尚未记账，不能继续办理。')
                if line.get('bill_version') is not None and line['bill_version']>bill['version']:
                    raise Conflict('历史退货保存的应付发票版本高于当前原单，不能继续办理。')
                if not any(x.get('id')==line['bill_line_id'] and x.get('receipt_id')==line['receipt_id']
                           and x.get('receipt_line_id')==line['receipt_line_id'] for x in bill['data'].get('lines',[])):
                    raise Conflict('历史退货抵减明细无法回到原应付发票行，不能继续办理。')
            line_total+=decimal(line['net'])+decimal(line['tax'])
            seen.add(line['id'])
        if money(line_total)!=money(data['total']):
            raise Conflict('历史退货明细合计与退货总额不一致，不能继续办理。')
        if data.get('journal_id'):
            try:
                journal=self.get(data['journal_id'],'journal');journal_data=journal.get('data') or {}
            except (Conflict,TypeError,KeyError,ValueError):
                raise Conflict('历史退货引用的总账凭证不存在或不可读，不能继续办理。') from None
            if (journal_data.get('status')!='posted' or journal_data.get('source_id')!=row['id']
                    or journal_data.get('source_kind')!=row['kind'] or journal_data.get('source_code')!=data['code']
                    or journal_data.get('posting_date')!=data['posting_date']):
                raise Conflict('历史退货总账凭证来源或日期与原单不一致，不能继续办理。')
            accounts={x['data'].get('code'):x['data'].get('purpose') for x in self.rows('account')}
            inventory_credit=sum((decimal(entry.get('credit','0')) for entry in journal_data.get('entries',[])
                                  if accounts.get(entry.get('account'))=='inventory'),ZERO)
            payable_debit=sum((decimal(entry.get('debit','0')) for entry in journal_data.get('entries',[])
                               if accounts.get(entry.get('account'))=='payable'),ZERO)
            payable_credit=sum((decimal(entry.get('credit','0')) for entry in journal_data.get('entries',[])
                                if accounts.get(entry.get('account'))=='payable'),ZERO)
            input_tax_credit=sum((decimal(entry.get('credit','0')) for entry in journal_data.get('entries',[])
                                  if accounts.get(entry.get('account'))=='input_tax'),ZERO)
            grni_debit=sum((decimal(entry.get('debit','0')) for entry in journal_data.get('entries',[])
                            if accounts.get(entry.get('account'))=='grni'),ZERO)
            expected_inventory=sum((decimal(line['inventory_net']) for line in data['lines']),ZERO)
            expected_payable=sum((decimal(line['net'])+decimal(line['tax']) for line in data['lines'] if line.get('bill_id')),ZERO)
            expected_tax=sum((decimal(line['tax']) for line in data['lines'] if line.get('bill_id')),ZERO)
            expected_grni=sum((decimal(line['inventory_net']) for line in data['lines'] if not line.get('bill_id')),ZERO)
            if inventory_credit!=expected_inventory:
                raise Conflict('历史退货凭证存货贷方金额与退货库存金额不一致，不能继续办理。')
            if payable_debit!=expected_payable or payable_credit!=ZERO:
                raise Conflict('历史退货凭证应付科目方向或金额与已开票退货不一致，不能继续办理。')
            if input_tax_credit!=expected_tax:
                raise Conflict('历史退货凭证进项税贷方金额与已开票退货税额不一致，不能继续办理。')
            if grni_debit!=expected_grni:
                raise Conflict('历史退货凭证暂估应付借方金额与未开票退货不一致，不能继续办理。')
            self._require_return_journal_shape(row,data)
        return data

    def _require_stock_move_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('status','item_id','warehouse_id','lot_id','quantity','value','balance_quantity','posting_date','operation','source_id','source_kind','source_code','source_version','references')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_stock_move' or any(data.get(key) is None for key in required):
            raise Conflict('历史库存流水缺少品目、批次、金额、来源或日期快照，不能继续写入，请先核对原记录。')
        if (data['status']!='posted' or type(data.get('source_version')) is not int or data['source_version']<1
                or data.get('operation') not in {'purchase_receipt','supplier_return','sale_delivery','sale_return','issue','loss','transfer','transfer_in','gain','opening','reversal'}
                or not isinstance(data.get('references'),dict)):
            raise Conflict('历史库存流水状态或归属快照无法确认，不能继续写入。')
        try:decimal(data['quantity'],scale=UNIT,signed=True);decimal(data['value'],signed=True);decimal(data['balance_quantity'],scale=UNIT)
        except (Conflict,TypeError,ValueError):raise Conflict('历史库存流水数量、金额或余额无法确认，不能继续写入。') from None
        qty=decimal(data['quantity'],scale=UNIT,signed=True);value=decimal(data['value'],signed=True)
        if qty==ZERO or (value!=ZERO and (qty>ZERO)!=(value>ZERO)):
            raise Conflict('历史库存流水数量与金额方向无法确认，不能继续写入。')
        return data

    def _require_stock_document_shape(self,row,*,posted=False):
        """Keep stock writes bound to a complete retained document snapshot."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!='erp_business_stock_document':
            raise Conflict('历史库存单类型或内容无法确认，请保留原记录并核对。')
        required=('code','status','operation','posting_date','references','lines')
        if any(data.get(key) is None for key in required):
            raise Conflict('历史库存单缺少操作、日期、归属或明细快照，不能继续办理。')
        if data['status'] not in {'draft','returned','pending','posted','cancelled'} or data['operation'] not in {'issue','loss','transfer','gain','opening'}:
            raise Conflict('历史库存单状态或操作类型无法确认，不能继续办理。')
        if not isinstance(data['references'],dict) or not isinstance(data['lines'],list) or not data['lines']:
            raise Conflict('历史库存单缺少归属或明细数组，不能继续办理。')
        if posted and (data['status']!='posted' or not data.get('journal_id')):
            raise Conflict('历史库存单缺少已记账状态或原总账凭证，不能更正或冲销。')
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen or any(line.get(key) is None for key in ('item_id','warehouse_id','item_version','warehouse_version','quantity')):
                raise Conflict('历史库存单明细缺少编号、品目、仓库或数量快照，不能继续办理。')
            try:decimal(line['quantity'],scale=UNIT,positive=True)
            except (Conflict,TypeError,ValueError):raise Conflict('历史库存单明细数量无法确认，不能继续办理。') from None
            if type(line['item_version']) is not int or type(line['warehouse_version']) is not int or line['item_version']<1 or line['warehouse_version']<1:
                raise Conflict('历史库存单明细品目或仓库版本无法确认，不能继续办理。')
            if data['operation'] in {'issue','loss','transfer'} and (not line.get('lot_id') or line.get('inventory_net') is None):
                raise Conflict('历史库存单出库或调拨明细缺少批次或库存金额，不能继续办理。')
            if data['operation'] in {'issue','loss','transfer'}:
                try:
                    if decimal(line['inventory_net'])<ZERO:raise Conflict()
                except (Conflict,TypeError,ValueError):raise Conflict('历史库存单出库或调拨金额无法确认，不能继续办理。') from None
            if data['operation'] in {'gain','opening'} and line.get('unit_cost') is None:
                raise Conflict('历史库存单盘盈或期初明细缺少单位成本，不能继续办理。')
            if data['operation'] in {'gain','opening'}:
                try:
                    if decimal(line['unit_cost'],scale=UNIT)<ZERO:raise Conflict()
                except (Conflict,TypeError,ValueError):raise Conflict('历史库存单盘盈或期初单位成本无法确认，不能继续办理。') from None
            if data['operation']=='transfer' and not line.get('to_warehouse_id'):
                raise Conflict('历史库存单调拨明细缺少调入仓库，不能继续办理。')
            if data['operation']=='transfer' and (type(line.get('to_warehouse_version')) is not int or line['to_warehouse_version']<1):
                raise Conflict('历史库存单调入仓库版本无法确认，不能继续办理。')
            seen.add(line['id'])
        return data

    def _require_stock_correction_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','target_id','target_version','target_code','correction_of','operation','posting_date','references','lines','created_by')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_stock_correction' or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史库存更正申请缺少原库存单、版本、日期、明细或更正关系快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or type(data['target_version']) is not int or data['target_version']<1 or data['correction_of']!=data['target_id'] or data['operation'] not in {'issue','loss','transfer','gain','opening'} or not isinstance(data['references'],dict) or not isinstance(data['lines'],list) or not data['lines'] or not isinstance(data['created_by'],dict):
            raise Conflict('历史库存更正申请状态、原单版本或明细结构无法确认，请保留原记录并核对。')
        seen=set()
        for line in data['lines']:
            if not isinstance(line,dict) or not isinstance(line.get('id'),str) or line['id'] in seen or any(line.get(key) is None for key in ('item_id','warehouse_id','quantity')):
                raise Conflict('历史库存更正明细缺少品目、仓库或数量快照，请保留原记录并核对。')
            try:decimal(line['quantity'],scale=UNIT,positive=True)
            except (Conflict,TypeError,ValueError):raise Conflict('历史库存更正明细数量无法确认，请保留原记录并核对。') from None
            seen.add(line['id'])
        if data['status']=='approved' and (not isinstance(data.get('approval'),dict) or not data.get('replacement_id')):
            raise Conflict('已批准库存更正缺少审批或替换库存单关系，请保留原记录并核对。')
        return data

    def stock_balance(self,item_id,warehouse_id,lot_id=None,*,as_of=None):
        qty=value=ZERO
        rows=[]
        for row in self.rows("stock_move"):
            data=row.get("data") or {}
            if (data.get("item_id")!=item_id or data.get("warehouse_id")!=warehouse_id or
                    lot_id is not None and data.get("lot_id")!=lot_id or
                    as_of is not None and data.get("posting_date","")>as_of or
                    any(data.get(key) is None for key in ("quantity","value","posting_date"))):
                continue
            qty+=decimal(data["quantity"],scale=UNIT,signed=True)
            value+=decimal(data["value"],signed=True)
            rows.append(row)
        return {"quantity":quantity(qty),"value":money(value),"movements":rows}

    def reserved_stock(self,item_id,warehouse_id,lot_id,*,exclude=None):
        qty=value=ZERO
        for kind in ("return","stock_document","asset_acquisition","sale_delivery"):
            for row in self.rows(kind,status="pending"):
                if row["id"]==exclude:
                    continue
                if kind=="stock_document" and row["data"]["operation"] not in {"issue","loss","transfer"}:
                    continue
                for line in (row["data"].get("lines") or [] if kind!="asset_acquisition" else [row["data"]]):
                    if (line.get("item_id"),line.get("warehouse_id"),line.get("lot_id"))==(item_id,warehouse_id,lot_id):
                        qty+=decimal(line.get("quantity","0"),scale=UNIT)
                        value+=decimal(line.get("inventory_net","0"))
        return qty,value

    def allocate_stock_value(self,item_id,warehouse_id,lot_id,qty,posting_date,provisional,*,exclude=None):
        requested=decimal(qty,scale=UNIT,positive=True)
        balance=self.stock_balance(item_id,warehouse_id,lot_id,as_of=posting_date)
        reserved_qty,reserved_value=self.reserved_stock(item_id,warehouse_id,lot_id,exclude=exclude)
        key=(item_id,warehouse_id,lot_id)
        used_qty,used_value=provisional.get(key,(ZERO,ZERO))
        available_qty=decimal(balance["quantity"],scale=UNIT)-reserved_qty-used_qty
        available_value=decimal(balance["value"])-reserved_value-used_value
        if requested>available_qty or available_value<0:
            raise Conflict("本批次已有其他待审批占用或剩余数量不足，请核对后分批办理。")
        value=apportion(available_value,requested,available_qty)
        # Keep the retained lot value conserved at the two-decimal accounting
        # precision.  A non-zero lot cannot silently lose its remaining cents
        # on a partial issue/return and leave a positive quantity with an
        # unrecoverable zero-value tail; the full remaining quantity is still
        # allowed and receives the residual value.
        if requested<available_qty and available_value!=ZERO and value==ZERO:
            raise Conflict("本批次金额低于最小记账精度，不能部分办理后留下金额尾差；请一次性办理剩余数量或补充成本依据。")
        provisional[key]=(used_qty+requested,used_value+value)
        return value


    def stock_move(self,source,item_id,warehouse_id,lot_id,qty,value,posting_date,operation,reason,*,references=None):
        qty=decimal(qty,scale=UNIT,signed=True)
        value=decimal(value,signed=True)
        if qty==0 or value!=0 and (qty>0)!=(value>0):
            raise Conflict("库存数量和金额方向不一致，请核对办理内容。")
        posting_date=day(posting_date)
        before=self.stock_balance(item_id,warehouse_id,as_of=posting_date)
        lot_before=self.stock_balance(item_id,warehouse_id,lot_id,as_of=posting_date)
        if qty<0:
            reserved_qty,reserved_value=self.reserved_stock(item_id,warehouse_id,lot_id,exclude=source["id"])
            if -qty>decimal(lot_before["quantity"],scale=UNIT)-reserved_qty or -value>decimal(lot_before['value'])-reserved_value:
                raise Conflict("批次余量已被其他待审批业务占用，请先处理或撤回对应申请。")
        after=stock_after(before["quantity"],quantity(qty))
        stock_after(lot_before["quantity"],quantity(qty))
        if decimal(lot_before["value"])+value<0:
            raise Conflict("该入库批次的可用金额不足，请核对原单。")
        result=self.new("stock_move",{"status":"posted","item_id":item_id,"warehouse_id":warehouse_id,
            "lot_id":lot_id,"quantity":quantity(qty),"value":money(value),"balance_quantity":after,
            "posting_date":posting_date,"operation":operation,"source_id":source["id"],"source_kind":source["kind"],
            # Keep the source row revision observed when the movement was
            # created.  Posting a business document increments its own row
            # version afterwards, so audits accept this as the creation
            # revision and only reject missing or impossible future values.
            "source_code":source["data"]["code"],"source_version":source.get("version"),"reason":reason,
            "references":deepcopy(references if references is not None else source["data"].get("references",{})),
            "business_owner":source["data"].get("business_owner",self.username)})
        # Check the entire subsequent timeline as well as today's balance.
        relevant=[]
        for candidate in self.rows("stock_move"):
            candidate_data=candidate.get("data") or {}
            if candidate_data.get("item_id")==item_id and candidate_data.get("warehouse_id")==warehouse_id:
                relevant.append(candidate)
        total=ZERO;lots={};values={}
        for row in sorted(relevant,key=lambda r:(r["data"]["posting_date"],r["data"]["created_at"],r["id"])):
            self._require_stock_move_shape(row)
            d=row["data"];lot=d["lot_id"]
            total+=decimal(d["quantity"],scale=UNIT,signed=True)
            lots[lot]=lots.get(lot,ZERO)+decimal(d["quantity"],scale=UNIT,signed=True)
            values[lot]=values.get(lot,ZERO)+decimal(d["value"],signed=True)
            if total<0 or lots[lot]<0 or values[lot]<0:
                raise Conflict("此日期会造成后续批次库存不足，请调整日期或先更正后续记录。")
            if lots[lot]==0 and values[lot]!=0:
                raise Conflict('该批次数量已结清但金额尚未结清，请核对本次计价或后续更正。')
        return result

    def lot_value(self,item_id,warehouse_id,lot_id,qty,posting_date):
        balance=self.stock_balance(item_id,warehouse_id,lot_id,as_of=posting_date)
        available=decimal(balance["quantity"],scale=UNIT)
        requested=decimal(qty,scale=UNIT,positive=True)
        if requested>available:
            raise Conflict("所选批次可用数量不足，请重新核对。")
        return apportion(decimal(balance['value']),requested,available)

    def stock_document_values(self,body,*,exclude=None):
        values=fields(body,("operation","posting_date","references","lines","native_stock_source"),("operation","posting_date","lines"))
        operation=values["operation"]
        if not isinstance(operation,str) or operation not in {"issue","loss","transfer","gain","opening"}:
            raise Conflict("请选择领用、调拨、盘盈或期初库存登记。")
        posting_date=day(values["posting_date"])
        self.period(posting_date)
        raw_refs=values.get("references",{}) or {}
        refs=self.references({key:(value or {}).get("id") if isinstance(value,dict) else value
                              for key,value in raw_refs.items()})
        lines=[];provisional={}
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","item_id","warehouse_id","lot_id","quantity","to_warehouse_id","unit_cost",
                              "item_version","warehouse_version","to_warehouse_version"),
                        ("id","item_id","warehouse_id","quantity"))
            product=self.active_catalog(item["item_id"],"item")
            warehouse=self.active_catalog(item["warehouse_id"],"warehouse")
            qty=quantity(decimal(item["quantity"],scale=UNIT,positive=True))
            line={**item,"item_id":product["id"],"warehouse_id":warehouse["id"],"quantity":qty,
                  "item_name":product["data"]["name"],"item_version":product["version"],
                  "unit":product["data"]["unit"],"warehouse_name":warehouse["data"]["name"],
                  "warehouse_version":warehouse["version"]}
            if operation in {"issue","loss","transfer"}:
                line["lot_id"]=text(item.get("lot_id"),"入库批次",maximum=160)
                line["inventory_net"]=money(self.allocate_stock_value(product["id"],warehouse["id"],line["lot_id"],qty,posting_date,provisional,exclude=exclude))
            else:
                if item.get("unit_cost") in (None, ""):
                    raise Conflict("盘盈或期初库存必须填写单位成本，请核对原始入库依据。")
                unit_cost=decimal(item.get("unit_cost"),scale=UNIT)
                if unit_cost<ZERO:
                    raise Conflict("盘盈或期初库存的单位成本不能为负数，请核对原始入库依据。")
                line["unit_cost"]=quantity(unit_cost)
                decimal(money(decimal(qty,scale=UNIT)*decimal(line["unit_cost"],scale=UNIT)))
            if operation=="transfer":
                target=self.active_catalog(item.get("to_warehouse_id"),"warehouse")
                if target["id"]==warehouse["id"]:
                    raise Conflict("调入和调出仓库不能相同。")
                line.update(to_warehouse_id=target["id"],to_warehouse_name=target["data"]["name"],
                            to_warehouse_version=target["version"])
            lines.append(line)
        native_source=deepcopy(values.get('native_stock_source')) if values.get('native_stock_source') else None
        if native_source:self.validate_native_stock_adjustment(native_source,operation,posting_date,lines)
        return {"operation":operation,"posting_date":posting_date,"references":refs,"lines":lines,'native_stock_source':native_source}

    def native_stock_source_position(self,source):
        if not isinstance(source,dict):raise Conflict('请先选择已核准的原生耗材盘点差异。')
        values=fields(source,('stock_id','stock_version','count_id','expected','counted','difference'),('stock_id','stock_version','count_id','expected','counted','difference'))
        if type(values['stock_version']) is not int:raise Conflict('原生耗材库存版本不正确，请重新读取盘点来源。')
        native=getattr(getattr(self.finance_service,'people',None),'stock',None) if self.finance_service else None
        if native is None or native.store.mode!=self.store.mode:raise Conflict('原生耗材库存来源暂不可用，请先核对工作区。')
        with native.store.connect() as db:
            row=native.store.get(identifier(values['stock_id']),db);data=row['data']
            if data.get('office_tenant_id',self.tenant)!=self.tenant:raise Conflict('原生耗材不属于当前公司，请重新选择来源。')
            if row['version']!=values['stock_version']:raise Conflict('原生耗材记录已更新，请重新读取盘点来源。')
            count=data.get('count') or {}
            if count.get('id')!=values['count_id'] or count.get('status')!='resolved':raise Conflict('请选择已核准且仍为当前版本的原生盘点差异。')
            expected=decimal(count.get('expected','0'),scale=UNIT);counted=decimal(count.get('counted','0'),scale=UNIT);difference=counted-expected
            if quantity(expected)!=values['expected'] or quantity(counted)!=values['counted'] or quantity(difference)!=values['difference']:
                raise Conflict('原生盘点数量已有变化，请重新读取来源。')
            return {'stock_id':row['id'],'stock_version':row['version'],'count_id':count['id'],'count_on':count['occurred_on'],
                    'reference':count.get('reference',''),'expected':quantity(expected),'counted':quantity(counted),'difference':quantity(difference),
                    'stock_code':data.get('code',''),'stock_title':data.get('title',''),'unit':data.get('unit','')}

    def validate_native_stock_adjustment(self,source,operation,posting_date,lines):
        snapshot=self.native_stock_source_position(source)
        self.chronology(posting_date,snapshot['count_on'])
        if operation not in {'gain','loss'} or len(lines)!=1:raise Conflict('原生盘点差异只能生成单行盘盈或盘亏草稿。')
        difference=decimal(snapshot['difference'],scale=UNIT,signed=True);qty=decimal(lines[0]['quantity'],scale=UNIT)
        if difference==ZERO:raise Conflict('当前原生盘点没有数量差异，无需生成库存调整。')
        if qty!=abs(difference) or operation!=('gain' if difference>ZERO else 'loss'):
            raise Conflict('库存调整方向或数量与原生盘点差异不一致，请重新核对。')
        if lines[0].get('unit') and lines[0]['unit']!=snapshot['unit']:
            raise Conflict('ERP品目单位与原生耗材单位不一致，不能自动换算。')

    def create_stock_document(self,body,reason):
        self.require("ADMIN","OPERATOR")
        return self.new("stock_document",{**self.stock_document_values(body),"status":"draft","reason":reason})

    def stock_correction_values(self, body, *, exclude=None):
        """Validate the retained source and basic shape of a stock correction.

        Quantity and lot availability are intentionally re-evaluated only
        after the original movement has been reversed in the approval
        transaction. This avoids validating a replacement against the stock
        movement that it is correcting.
        """
        # Stored correction rows use target_id/target_version for common
        # parent-link auditing. Accept those aliases on submit and approval.
        if "stock_id" not in body and "target_id" in body:
            body={**body,"stock_id":body.get("target_id"),"stock_version":body.get("target_version")}
        values=fields(body,("stock_id","stock_version","operation","posting_date","references","lines","native_stock_source"),
                      ("stock_id","stock_version","operation","posting_date","lines"))
        target=self.get(values["stock_id"],"stock_document")
        if target["data"].get("status")!="posted":
            raise Conflict("只有已记账的库存单可以申请更正。")
        self._require_stock_document_shape(target,posted=True)
        if not target["data"].get("journal_id"):
            raise Conflict("原库存单缺少总账凭证，不能直接更正；请先保留记录并核对库存来源。")
        if type(values["stock_version"]) is not int or values["stock_version"]!=target["version"]:
            raise Conflict("原库存单已有更新，请刷新后重新申请更正。")
        if target["data"].get("native_stock_source") or values.get("native_stock_source"):
            raise Conflict("原生盘点库存调整请从原盘点差异入口重新办理，不能直接改写库存单。")
        if any(x["id"]!=exclude and x["data"].get("status") in {"draft","pending"}
               and x["data"].get("target_id")==target["id"] for x in self.rows("stock_correction")):
            raise Conflict("该库存单已有待处理的更正申请。")
        operation=values["operation"]
        if operation not in {"issue","loss","transfer","gain","opening"}:
            raise Conflict("库存更正类型不正确，请重新选择。")
        posting_date=day(values["posting_date"]);self.period(posting_date)
        # A correction reverses the retained posting and creates a replacement
        # in the same business timeline.  Never allow a correction dated
        # before the source document: doing so would make the reversal appear
        # before the inventory was originally received/issued and could
        # fabricate an earlier balance even though the original history is
        # preserved.
        self.chronology(posting_date,target["data"]["posting_date"])
        raw_refs=values.get("references",{}) or {}
        refs=self.references({key:(value or {}).get("id") if isinstance(value,dict) else value
                              for key,value in raw_refs.items()})
        normalized=[]
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","item_id","warehouse_id","lot_id","quantity","to_warehouse_id","unit_cost"),
                        ("id","item_id","warehouse_id","quantity"))
            product=self.active_catalog(item["item_id"],"item")
            warehouse=self.active_catalog(item["warehouse_id"],"warehouse")
            qty=quantity(decimal(item["quantity"],scale=UNIT,positive=True))
            line={"id":item["id"],"item_id":product["id"],"warehouse_id":warehouse["id"],"quantity":qty,
                  "item_name":product["data"]["name"],"item_version":product["version"],
                  "unit":product["data"]["unit"],"warehouse_name":warehouse["data"]["name"],
                  "warehouse_version":warehouse["version"]}
            if operation in {"issue","loss","transfer"}:
                line["lot_id"]=text(item.get("lot_id"),"库存批次",maximum=160)
            else:
                if item.get("unit_cost") in (None,""):
                    raise Conflict("盘盈或期初库存更正必须填写单位成本。")
                unit_cost=decimal(item["unit_cost"],scale=UNIT)
                if unit_cost<ZERO:raise Conflict("盘盈或期初库存更正的单位成本不能为负数。")
                line["unit_cost"]=quantity(unit_cost)
            if operation=="transfer":
                target_warehouse=self.active_catalog(item.get("to_warehouse_id"),"warehouse")
                if target_warehouse["id"]==warehouse["id"]:raise Conflict("调入和调出仓库不能相同。")
                line.update(to_warehouse_id=target_warehouse["id"],to_warehouse_name=target_warehouse["data"]["name"],
                            to_warehouse_version=target_warehouse["version"])
            normalized.append(line)
        return {"target_id":target["id"],"target_version":target["version"],"target_code":target["data"]["code"],
                "operation":operation,"posting_date":posting_date,"references":refs,"lines":normalized}

    def create_stock_correction(self, body, reason):
        self.require("ADMIN","OPERATOR")
        values=self.stock_correction_values(body)
        return self.new("stock_correction",{**values,"status":"draft","reason":reason,"correction_of":values["target_id"]})

    def edit_stock_correction(self,row,body,reason):
        self.require("ADMIN","OPERATOR");self._require_stock_correction_shape(row);self.editable(row)
        values=self.stock_correction_values(body,exclude=row["id"])
        return self.save(row,{**row["data"],**values,"correction_of":values["target_id"],"status":"draft"},"edit",reason)

    def validate_stock_document(self,row):
        self._require_stock_document_shape(row)
        d=row["data"]
        keys=("id","item_id","warehouse_id","lot_id","quantity","to_warehouse_id","unit_cost",
              "item_version","warehouse_version","to_warehouse_version")
        raw={"operation":d["operation"],"posting_date":d["posting_date"],
             "references":{k:v["id"] if v else None for k,v in d["references"].items()},
             "lines":[{k:x[k] for k in keys if k in x} for x in d["lines"]],
             "native_stock_source":deepcopy(d.get('native_stock_source'))}
        actual=self.stock_document_values(raw,exclude=row["id"])
        if actual["operation"]!=d.get("operation") or actual["posting_date"]!=d.get("posting_date") or actual["references"]!=d.get("references"):
            raise Conflict("库存来源或批次金额已有变化，请重新保存草稿后提交审批。")
        stored_lines={line.get("id"):line for line in d.get("lines",[]) if line.get("id")}
        for actual_line in actual["lines"]:
            stored=stored_lines.get(actual_line.get("id"))
            if stored is None:
                raise Conflict("库存明细已变化，请重新保存草稿后提交审批。")
            for key,value in actual_line.items():
                # Older drafts predate source-version snapshots. They remain
                # editable and readable; a subsequent save upgrades them to
                # the version-bound shape without rewriting history.
                if key in {"item_version","warehouse_version","to_warehouse_version","to_warehouse_name"} and key not in stored:
                    continue
                if stored.get(key)!=value:
                    raise Conflict("库存来源或批次金额已有变化，请重新保存草稿后提交审批。")
        if len(stored_lines)!=len(actual["lines"]):
            raise Conflict("库存来源或批次金额已有变化，请重新保存草稿后提交审批。")
        return actual


    def approve_stock_document(self,row,reason):
        self.approve_actor(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交库存单审批。")
        self.validate_stock_document(row)
        source={**row,"data":{**row["data"],"approval":self.identity()}}
        journal=self.post_stock_document(source,reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def post_stock_document(self, source, reason):
        self._require_stock_document_shape(source)
        d=source["data"];posting_date=d["posting_date"];self.period(posting_date)
        entries=[]
        for line in d["lines"]:
            qty=decimal(line["quantity"],scale=UNIT)
            self.active_catalog(line["item_id"],"item")
            self.active_catalog(line["warehouse_id"],"warehouse")
            if d["operation"] in {"issue","loss","transfer"}:
                value=decimal(line["inventory_net"])
                self.stock_move(source,line["item_id"],line["warehouse_id"],line["lot_id"],
                                quantity(-qty),money(-value),posting_date,d["operation"],reason)
                if d["operation"]=="transfer":
                    self.active_catalog(line["to_warehouse_id"],"warehouse")
                    self.stock_move(source,line["item_id"],line["to_warehouse_id"],line["lot_id"],
                                    quantity(qty),money(value),posting_date,"transfer_in",reason)
                    entries.extend([self.entry("inventory",money(value),summary="库存调入",dimensions=d["references"]),
                        self.entry("inventory",money(value),debit=False,summary="库存调出",dimensions=d["references"])])
                else:
                    entries.extend([self.entry("stock_adjustment" if d["operation"]=="loss" else "expense",money(value),summary="库存领用或盘亏",dimensions=d["references"]),
                        self.entry("inventory",money(value),debit=False,summary="库存领用出库",dimensions=d["references"])])
            else:
                value=decimal(money(qty*decimal(line["unit_cost"],scale=UNIT)))
                self.stock_move(source,line["item_id"],line["warehouse_id"],source["id"]+":"+line["id"],
                    quantity(qty),money(value),posting_date,d["operation"],reason)
                purpose="opening_equity" if d["operation"]=="opening" else "stock_adjustment"
                entries.extend([self.entry("inventory",money(value),summary="库存登记",dimensions=d["references"]),
                    self.entry(purpose,money(value),debit=False,summary="库存登记对应科目",dimensions=d["references"])])
        return self.post_business_journal(source,posting_date,entries,reason)

    def approve_stock_correction(self,row,reason):
        self.approve_actor(row)
        self._require_stock_correction_shape(row)
        if row["data"].get("status")!="pending":
            raise Conflict("请先提交库存更正申请审批。")
        d=row["data"]
        target=self.current(d["target_id"],"stock_document",d["target_version"])
        values=self.stock_correction_values({key:d[key] for key in ("target_id","target_version","operation","posting_date","references","lines")},exclude=row["id"])
        for key in ("operation","posting_date","references","lines"):
            if values.get(key)!=d.get(key):raise Conflict("库存更正依据或原库存单已有变化，请重新保存申请。")
        source={**row,"data":{**d,"approval":self.identity()}}
        reversal=None
        if target["data"].get("journal_id"):
            reversal=self.reverse_journal(target["data"]["journal_id"],source,d["posting_date"],reason)
        self.reverse_stock(target,source,d["posting_date"],reason)
        cancelled=self.save(target,{**target["data"],"status":"cancelled","correction_request_id":row["id"],
                                    "reversal_journal_id":reversal["id"] if reversal else None},"stock_correction",reason)
        replacement_values=self.stock_document_values({"operation":d["operation"],"posting_date":d["posting_date"],
            "references":{key:(value or {}).get("id") if isinstance(value,dict) else None for key,value in d.get("references",{}).items()},
            "lines":d["lines"]})
        replacement=self.new("stock_document",{**replacement_values,"status":"draft","reason":reason,
            "correction_of":target["id"],"correction_request_id":row["id"]})
        replacement_source={**replacement,"data":{**replacement["data"],"approval":self.identity()}}
        journal=self.post_stock_document(replacement_source,reason)
        replacement=self.save(replacement,{**replacement_source["data"],"status":"posted",**self.journal_fields(journal)},"post_correction",reason)
        return self.save(row,{**source["data"],"status":"approved","replacement_id":replacement["id"],
            "replacement_code":replacement["data"]["code"],"reversal_journal_id":reversal["id"] if reversal else None,
            "result_target_version":cancelled["version"]},"approve",reason)

    def return_values(self,body,*,exclude=None):
        values=fields(body,("posting_date","return_reference","lines"),("posting_date","return_reference","lines"))
        posting_date=day(values["posting_date"]);self.period(posting_date)
        reference=text(values["return_reference"],"退货凭据编号",maximum=120)
        lines=[];supplier_id=None;provisional={};doc_quantities={};doc_unbilled={}
        pending=[r for r in self.rows("return") if r["id"]!=exclude and r["data"]["status"] in {"pending","posted"}]
        normalized=[];requested_quantities={}
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","receipt_id","receipt_line_id","quantity","bill_id"),
                        ("id","receipt_id","receipt_line_id","quantity"))
            qty=decimal(item["quantity"],scale=UNIT,positive=True)
            key=(item["receipt_id"],item["receipt_line_id"])
            requested_quantities[key]=requested_quantities.get(key,ZERO)+qty
            normalized.append((item,qty))
        for (receipt_id,receipt_line_id),requested in requested_quantities.items():
            receipt,original=self.receipt_line(receipt_id,receipt_line_id)
            occupied=sum((decimal(x["quantity"],scale=UNIT) for r in pending for x in r["data"]["lines"]
                if x["receipt_id"]==receipt["id"] and x["receipt_line_id"]==original["id"]),ZERO)
            if occupied+requested>decimal(original["quantity"],scale=UNIT):
                raise Conflict("本退货单合计退货数量超过来源收货量，请合并核对各发票行。")
        for item,qty in normalized:
            receipt,original=self.receipt_line(item["receipt_id"],item["receipt_line_id"])
            self.chronology(posting_date,receipt["data"]["posting_date"])
            supplier=receipt["data"]["references"]["supplier"]["id"]
            if supplier_id is not None and supplier_id!=supplier:
                raise Conflict("一份退货单请选择同一供应商的收货记录。")
            supplier_id=supplier
            used=sum((decimal(x["quantity"],scale=UNIT) for r in pending for x in r["data"]["lines"]
                if x["receipt_id"]==receipt["id"] and x["receipt_line_id"]==original["id"]),ZERO)
            receipt_key=(receipt["id"],original["id"])
            used+=doc_quantities.get(receipt_key,ZERO)
            if used+qty>decimal(original["quantity"],scale=UNIT):
                raise Conflict("退货数量超过来源收货量，请核对已退和待审批记录。")
            lot=receipt["id"]+":"+original["id"]
            inventory_net=self.allocate_stock_value(original["item_id"],original["warehouse_id"],lot,qty,posting_date,provisional,exclude=exclude)
            bill_id=item.get("bill_id")
            net=inventory_net;tax=ZERO;bill_line_id=None
            if bill_id:
                bill=self.get(bill_id,"bill")
                if bill["data"]["status"]!="posted":
                    raise Conflict("请选择已经记账的应付发票。")
                self.chronology(posting_date,bill["data"]["posting_date"])
                matched=[x for x in bill["data"]["lines"] if x["receipt_id"]==receipt["id"]
                         and x["receipt_line_id"]==original["id"]]
                if len(matched)!=1:
                    raise Conflict("应付发票与所选收货明细不匹配。")
                invoice_line=matched[0];bill_line_id=invoice_line["id"]
                credited=(bill["data"].get("credited_lines",{}).get(bill_line_id) or {})
                pending_lines=[x for r in pending if r["data"]["status"]=="pending" for x in r["data"]["lines"]
                               if x.get("bill_id")==bill["id"] and x.get("bill_line_id")==bill_line_id]
                available=decimal(invoice_line["quantity"],scale=UNIT)-decimal(credited.get("quantity","0"),scale=UNIT)
                reserved=sum((decimal(x["quantity"],scale=UNIT) for x in pending_lines),ZERO)
                if qty+reserved>available:
                    raise Conflict("本发票的可退数量不足，请核对已开红字和待审批退货。")
                remain_net=decimal(invoice_line["net"])-decimal(credited.get("net","0"))
                remain_tax=decimal(invoice_line["tax"])-decimal(credited.get("tax","0"))
                reserved_net=sum((decimal(x["net"]) for x in pending_lines),ZERO)
                reserved_tax=sum((decimal(x["tax"]) for x in pending_lines),ZERO)
                net=remain_net-reserved_net if qty+reserved==available else decimal(money(
                    decimal(invoice_line["net"])*qty/decimal(invoice_line["quantity"],scale=UNIT)))
                tax=remain_tax-reserved_tax if qty+reserved==available else decimal(money(
                    decimal(invoice_line["tax"])*qty/decimal(invoice_line["quantity"],scale=UNIT)))
                if net>remain_net-reserved_net or tax>remain_tax-reserved_tax:
                    raise Conflict("退货抵扣金额已被其他待审批退货占用，请重新核对。")
            else:
                invoiced=self.bill_occupancy(receipt["id"],original["id"])
                unbilled_used=sum((decimal(x["quantity"],scale=UNIT) for r in pending for x in r["data"]["lines"]
                    if x["receipt_id"]==receipt["id"] and x["receipt_line_id"]==original["id"] and not x.get("bill_id")),ZERO)
                unbilled_used+=doc_unbilled.get(receipt_key,ZERO)
                if qty+unbilled_used+invoiced["gross_quantity"]>decimal(original["quantity"],scale=UNIT):
                    raise Conflict("该部分已经开票或有待审批发票，请选择对应发票办理退货。")
            if net<0 or tax<0:
                raise Conflict('退货抵扣金额不能小于零，请核对原发票与已退记录。')
            doc_quantities[receipt_key]=doc_quantities.get(receipt_key,ZERO)+qty
            if not bill_id:
                doc_unbilled[receipt_key]=doc_unbilled.get(receipt_key,ZERO)+qty
            lines.append({**item,"receipt_id":receipt["id"],"receipt_line_id":original["id"],
                "bill_id":bill_id,"bill_line_id":bill_line_id,"quantity":quantity(qty),
                "receipt_version":receipt["version"],
                "item_id":original["item_id"],"item_name":original["item_name"],"unit":original["unit"],
                "warehouse_id":original["warehouse_id"],"lot_id":lot,
                "order_id":receipt["data"]["order_id"],"order_line_id":original["order_line_id"],
                "net":money(net),"tax":money(tax),"inventory_net":money(inventory_net),
                "references":deepcopy(receipt["data"]["references"])})
            if bill_id:
                lines[-1]["bill_version"]=bill["version"]
        if len({(x["receipt_id"],x["receipt_line_id"],x.get("bill_id")) for x in lines})!=len(lines):
            raise Conflict("同一收货和发票明细请合并退货数量。")
        return {"posting_date":posting_date,"return_reference":reference,"lines":lines,
                "supplier_id":supplier_id,"total":money(sum((decimal(x["net"])+decimal(x["tax"]) for x in lines),ZERO))}

    def create_return(self,body,reason):
        self.require("ADMIN","OPERATOR")
        return self.new("return",{**self.return_values(body),"status":"draft","reason":reason})

    def validate_return(self,row):
        self._require_return_shape(row)
        raw={"posting_date":row["data"]["posting_date"],"return_reference":row["data"]["return_reference"],
             "lines":[{k:x[k] for k in ("id","receipt_id","receipt_line_id","quantity","bill_id")}
                      for x in row["data"]["lines"]]}
        current=self.return_values(raw,exclude=row["id"])
        current_lines=deepcopy(current.get("lines",[]));stored_lines=deepcopy(row["data"].get("lines",[]))
        for current_line in current_lines:
            stored_line=next((x for x in stored_lines if x.get("id")==current_line.get("id")),{})
            for key in ("receipt_version","bill_version"):
                if key not in stored_line:current_line.pop(key,None)
        for stored_line in stored_lines:
            current_line=next((x for x in current_lines if x.get("id")==stored_line.get("id")),{})
            for key in ("receipt_version","bill_version"):
                if key not in stored_line:stored_line.pop(key,None)
        if current_lines!=stored_lines or any(current.get(key)!=row["data"].get(key) for key in current if key!='lines'):
            raise Conflict("退货对应的发票或批次金额已变化，请重新保存后提交。")
        return current

    def approve_return(self,row,reason):
        self.approve_actor(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交退货审批。")
        data=self.validate_return(row)
        for bill_id in {x['bill_id'] for x in data['lines'] if x.get('bill_id')}:
            self.settlement_guard_credit('bill',bill_id,{x['bill_line_id'] for x in data['lines'] if x.get('bill_id')==bill_id})
        source={**row,"data":{**row["data"],**data,"approval":self.identity()}}
        entries=[]
        for line in data["lines"]:
            self.stock_move(source,line["item_id"],line["warehouse_id"],line["lot_id"],
                quantity(-decimal(line["quantity"],scale=UNIT)),money(-decimal(line["inventory_net"])),
                data["posting_date"],"supplier_return",reason,references=line["references"])
            refs=line["references"]
            entries.append(self.entry("inventory",line["inventory_net"],debit=False,
                                      summary="供应商退货出库",dimensions=refs))
            if line["bill_id"]:
                bill=self.get(line["bill_id"],"bill")
                bd=deepcopy(bill["data"]);credits=bd.setdefault("credited_lines",{})
                old=credits.get(line["bill_line_id"],{})
                credits[line["bill_line_id"]]={
                    "quantity":quantity(decimal(old.get("quantity","0"),scale=UNIT)+decimal(line["quantity"],scale=UNIT)),
                    "net":money(decimal(old.get("net","0"))+decimal(line["net"])),
                    "tax":money(decimal(old.get("tax","0"))+decimal(line["tax"]))}
                bd["credit_total"]=money(decimal(bd.get("credit_total","0"))+decimal(line["net"])+decimal(line["tax"]))
                bd["last_credit_date"]=max(bd.get("last_credit_date",data["posting_date"]),data["posting_date"])
                self.save(bill,bd,"supplier_credit",reason)
                entries.extend([self.entry("payable",money(decimal(line["net"])+decimal(line["tax"])),
                    summary="退货冲减应付",dimensions=refs),
                    self.entry("input_tax",line["tax"],debit=False,summary="退货冲回待核对税额",dimensions=refs)])
                variance=decimal(line["net"])-decimal(line["inventory_net"])
                if variance:
                    entries.append(self.entry("purchase_variance",money(abs(variance)),debit=variance<0,
                                              summary="退货对应价差",dimensions=refs))
            else:
                entries.append(self.entry("grni",line["inventory_net"],summary="退货冲减暂估应付",dimensions=refs))
        journal=self.post_business_journal(source,data['posting_date'],entries,reason)
        result=self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)
        for order_id in {x["order_id"] for x in data["lines"]}:
            order=self.get(order_id,"order")
            self.save(order,{**order["data"],"received":{k:quantity(v) for k,v in self.received(order_id).items()}},
                      "supplier_return",reason)
        return result

