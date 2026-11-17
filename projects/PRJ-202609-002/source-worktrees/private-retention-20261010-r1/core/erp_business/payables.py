"""Three-way invoice matching, payable balances, controlled payment and refund registration."""
from copy import deepcopy
from decimal import Decimal
import unicodedata
from uuid import uuid4

from core.store import Conflict,Missing
from core.record_evidence import RecordEvidence
from .repository import fields, text, day, unique_lines, identifier, PREFIX
from .upstream_rules import ZERO, UNIT, decimal, money, quantity, purchase_totals, check_payment


def invoice_key(number):
    value="".join(c for c in unicodedata.normalize("NFKC",number).upper() if c.isalnum())
    if not value:
        raise Conflict("发票或结算单号请至少填写有效文字或数字。")
    return value


class Payables:
    def _require_bill_journal_shape(self,row,data=None):
        """Require a posted AP invoice voucher to match GRNI, tax and AP exactly."""
        data=data or (row.get('data') if isinstance(row,dict) else None)
        if not isinstance(data,dict) or data.get('status')!='posted':
            return data
        try:
            journal=self.get(data.get('journal_id'),'journal');jd=journal.get('data') or {}
        except (Conflict,Missing,TypeError,KeyError,ValueError):
            raise Conflict('已记账应付发票引用的总账凭证不存在或不可读，请保留原记录并核对。') from None
        if (jd.get('status')!='posted' or jd.get('source_id')!=row.get('id')
                or jd.get('source_kind')!=row.get('kind')
                or jd.get('source_code')!=data.get('code')
                or jd.get('posting_date')!=data.get('posting_date')):
            raise Conflict('已记账应付发票的总账凭证来源或日期与原单不一致，请保留原记录并核对。')
        source_version=jd.get('source_version')
        if (type(source_version) is not int or source_version<1
                or type(row.get('version')) is int and source_version>row['version']):
            raise Conflict('已记账应付发票的总账凭证来源版本无效，请保留原记录并核对。')
        entries=jd.get('entries')
        if not isinstance(entries,list) or not entries:
            raise Conflict('已记账应付发票的总账凭证明细不可读，请保留原记录并核对。')
        account_rows={x['data'].get('code'):x['data'] for x in self.rows('account')
                      if isinstance(x,dict) and isinstance(x.get('data'),dict)}
        expected_codes=self.settings()['data'].get('accounts') or {}
        expected={'grni':[ZERO,ZERO],'input_tax':[ZERO,ZERO],
                  'payable':[ZERO,ZERO],'purchase_variance':[ZERO,ZERO]}
        try:
            for line in data.get('lines') or []:
                clearing=decimal(line.get('clearing','0'),signed=True)
                tax=decimal(line.get('tax','0'),signed=True)
                net=decimal(line.get('net','0'),signed=True)
                variance=net-clearing
                expected['grni'][0]+=clearing
                expected['input_tax'][0]+=tax
                expected['payable'][1]+=net+tax
                if variance>ZERO:expected['purchase_variance'][0]+=variance
                elif variance<ZERO:expected['purchase_variance'][1]+=-variance
        except (Conflict,TypeError,KeyError,ValueError):
            raise Conflict('已记账应付发票的总账金额或来源明细不可读，请保留原记录并核对。') from None
        expected={purpose:tuple(values) for purpose,values in expected.items()
                  if values[0]!=ZERO or values[1]!=ZERO}
        for purpose in expected:
            code=expected_codes.get(purpose);account=account_rows.get(code)
            if not code or not isinstance(account,dict) or account.get('status')!='active' or account.get('purpose')!=purpose:
                raise Conflict('账套缺少应付发票所需的精确暂估、进项税、应付或采购价差科目，请保留原记录并核对。')
        actual={purpose:[ZERO,ZERO] for purpose in expected}
        try:
            debit_total=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
            credit_total=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
            for entry in entries:
                debit=decimal(entry.get('debit','0'));credit=decimal(entry.get('credit','0'))
                if not debit and not credit:continue
                account=account_rows.get(entry.get('account'));purpose=account.get('purpose') if isinstance(account,dict) else None
                if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                    raise Conflict('已记账应付发票的总账科目结构与原单不一致，请保留原记录并核对。')
                actual[purpose][0]+=debit;actual[purpose][1]+=credit
        except (Conflict,TypeError,KeyError,ValueError) as exc:
            if isinstance(exc,Conflict):raise
            raise Conflict('已记账应付发票的总账金额或科目结构不可读，请保留原记录并核对。') from None
        if debit_total!=credit_total:
            raise Conflict('已记账应付发票的总账凭证借贷不平，请保留原记录并核对。')
        for purpose,(debit_expected,credit_expected) in expected.items():
            if tuple(actual[purpose])!=(debit_expected,credit_expected):
                raise Conflict('已记账应付发票的'+purpose+'科目方向或金额与原单不一致，请保留原记录并核对。')
        return data

    def _require_payment_shape(self,row):
        """Keep payment and refund writes source-bound to complete allocations."""
        data=row.get('data') if isinstance(row,dict) else None
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'payment':
            raise Conflict('历史付款或退款记录类型或内容无法确认，请保留原记录并核对。')
        required=('code','status','direction','posting_date','bank_account','allocations','total','currency','business_participants')
        missing=[key for key in required if key not in data]
        if missing:
            raise Conflict('历史付款或退款记录缺少'+ '、'.join(missing) +'，不能重新提交、审批或登记。')
        if data['status'] not in {'draft','returned','pending','approved','posted','cancelled'} or data['direction'] not in {'pay','refund'}:
            raise Conflict('历史付款或退款状态或方向无法确认，不能继续办理。')
        if not isinstance(data['allocations'],list) or not data['allocations'] or not isinstance(data['business_participants'],list):
            raise Conflict('历史付款或退款缺少发票分配或参与人快照，不能继续办理。')
        seen=set();total=ZERO
        for allocation in data['allocations']:
            if (not isinstance(allocation,dict) or not isinstance(allocation.get('id'),str) or allocation['id'] in seen
                    or not isinstance(allocation.get('bill_id'),str) or type(allocation.get('bill_version')) is not int
                    or not isinstance(allocation.get('slices'),list) or not allocation['slices']):
                raise Conflict('历史付款或退款发票分配或来源版本不完整，不能继续办理。')
            try:
                bill=self.get(allocation['bill_id'],'bill')
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                raise Conflict('历史付款或退款引用的应付发票不存在或不可读，不能继续办理。') from None
            bill_data=bill.get('data') or {}
            if bill_data.get('status')!='posted' or allocation['bill_version']>bill.get('version',0):
                raise Conflict('历史付款或退款引用的应付发票状态或来源版本无法确认，不能继续办理。')
            if allocation.get('bill_code') and allocation['bill_code']!=bill_data.get('code'):
                raise Conflict('历史付款或退款保存的应付发票编号与当前原单不一致，不能继续办理。')
            bill_supplier=((bill_data.get('references') or {}).get('supplier') or {}).get('id')
            if bill_supplier and data.get('supplier_id') and bill_supplier!=data['supplier_id']:
                raise Conflict('历史付款或退款供应商与应付发票供应商不一致，不能继续办理。')
            bill_lines={line.get('id'):line for line in bill_data.get('lines') or [] if isinstance(line,dict) and line.get('id')}
            seen.add(allocation['id']);allocation_total=decimal(allocation.get('amount'),positive=True);total+=allocation_total;slices_total=ZERO;line_seen=set()
            for line in allocation['slices']:
                if (not isinstance(line,dict) or not isinstance(line.get('bill_line_id'),str) or line['bill_line_id'] in line_seen
                        or not isinstance(line.get('references'),dict)):
                    raise Conflict('历史付款或退款缺少应付明细切片或归属快照，不能继续办理。')
                bill_line=bill_lines.get(line['bill_line_id'])
                if bill_line is None:
                    raise Conflict('历史付款或退款明细切片无法回到应付发票行，不能继续办理。')
                if line.get('references')!=bill_line.get('references'):
                    raise Conflict('历史付款或退款明细切片归属与应付发票行不一致，不能继续办理。')
                if decimal(line.get('amount'),positive=True)>decimal(bill_line.get('net','0'))+decimal(bill_line.get('tax','0')):
                    raise Conflict('历史付款或退款明细切片超过应付发票行金额，不能继续办理。')
                line_seen.add(line['bill_line_id']);slices_total+=decimal(line.get('amount'),positive=True)
            if slices_total!=allocation_total:
                raise Conflict('历史付款或退款分配合计与应付明细切片不一致，不能继续办理。')
            if data['direction']=='refund' and not allocation.get('refund_of'):
                raise Conflict('历史供应商退款缺少原付款关联，不能继续办理。')
            if data['direction']=='pay' and allocation.get('refund_of'):
                raise Conflict('历史采购付款不应携带退款原付款关联，不能继续办理。')
            if allocation.get('refund_of'):
                try:
                    original=self.get(allocation['refund_of'],'payment')
                except (Conflict,Missing,TypeError,KeyError,ValueError):
                    raise Conflict('历史供应商退款引用的原付款不存在或不可读，不能继续办理。') from None
                original_data=original.get('data') or {}
                if (original_data.get('status')!='posted' or original_data.get('direction')!='pay'
                        or original_data.get('supplier_id')!=data.get('supplier_id')
                        or allocation.get('refund_of_version')!=original.get('version')):
                    raise Conflict('历史供应商退款原付款状态、供应商或来源版本无法确认，不能继续办理。')
                if allocation.get('refund_of_code') and allocation['refund_of_code']!=original_data.get('code'):
                    raise Conflict('历史供应商退款保存的原付款编号与当前原单不一致，不能继续办理。')
        if total!=decimal(data['total'],positive=True):
            raise Conflict('历史付款或退款总额与发票分配不一致，不能继续办理。')
        if data['status'] in {'approved','posted'} and (not isinstance(data.get('approval'),dict) or not data['approval'].get('username')):
            raise Conflict('历史付款或退款缺少独立审批，不能继续登记。')
        if data['status']=='posted' and (not data.get('bank_reference') or not data.get('journal_id')):
            raise Conflict('历史付款或退款缺少银行凭据或原凭证，不能冲销。')
        if data['status']=='posted':
            try:
                journal=self.get(data['journal_id'],'journal');journal_data=journal.get('data') or {}
            except (Conflict,Missing,TypeError,KeyError,ValueError):
                raise Conflict('历史付款或退款引用的总账凭证不存在或不可读，不能冲销。') from None
            if (journal_data.get('status')!='posted' or journal_data.get('source_id')!=row['id']
                    or journal_data.get('source_kind')!=row['kind'] or journal_data.get('source_code')!=data['code']
                    or journal_data.get('posting_date')!=data['posting_date']):
                raise Conflict('历史付款或退款总账凭证来源或日期与原单不一致，不能冲销。')
            source_version=journal_data.get('source_version')
            if (type(source_version) is not int or source_version<1
                    or type(row.get('version')) is int and source_version>row['version']):
                raise Conflict('历史付款或退款总账凭证来源版本无效，不能冲销。')
            entries=journal_data.get('entries')
            if not isinstance(entries,list) or not entries:
                raise Conflict('历史付款或退款总账凭证明细不可读，不能冲销。')
            accounts={x['data'].get('code'):x['data'] for x in self.rows('account')
                      if isinstance(x,dict) and isinstance(x.get('data'),dict)}
            expected_codes=self.settings()['data'].get('accounts') or {}
            expected={'payable':(decimal(data['total']),ZERO) if data['direction']=='pay'
                      else (ZERO,decimal(data['total'])),
                      'bank':(ZERO,decimal(data['total'])) if data['direction']=='pay'
                      else (decimal(data['total']),ZERO)}
            if any(not expected_codes.get(purpose) for purpose in expected):
                raise Conflict('账套缺少采购付款或退款所需的应付、银行控制科目，不能冲销。')
            for purpose,code in expected_codes.items():
                if purpose not in expected:
                    continue
                account=accounts.get(code)
                if not isinstance(account,dict) or account.get('status')!='active' or account.get('purpose')!=purpose:
                    raise Conflict('账套采购付款或退款控制科目与当前科目表不一致，不能冲销。')
            try:
                total_debit=sum((decimal(entry.get('debit','0')) for entry in entries),ZERO)
                total_credit=sum((decimal(entry.get('credit','0')) for entry in entries),ZERO)
                actual={purpose:[ZERO,ZERO] for purpose in expected};bank_accounts=set()
                for entry in entries:
                    entry_debit=decimal(entry.get('debit','0'));entry_credit=decimal(entry.get('credit','0'))
                    if not entry_debit and not entry_credit:
                        continue
                    account=accounts.get(entry.get('account'))
                    purpose=account.get('purpose') if isinstance(account,dict) else None
                    if purpose not in expected or entry.get('account')!=expected_codes.get(purpose):
                        raise Conflict('历史采购付款或退款总账科目结构与原单不一致，不能冲销。')
                    actual[purpose][0]+=entry_debit;actual[purpose][1]+=entry_credit
                    if purpose=='bank':
                        bank_accounts.add(entry.get('account'))
            except (Conflict,TypeError,KeyError,ValueError) as exc:
                if isinstance(exc,Conflict):
                    raise
                raise Conflict('历史采购付款或退款总账金额或科目结构不可读，不能冲销。') from None
            if total_debit!=total_credit:
                raise Conflict('历史采购付款或退款总账凭证借贷不平，不能冲销。')
            if bank_accounts!={data['bank_account']}:
                raise Conflict('历史采购付款或退款实际银行科目与原单指定科目不一致，不能冲销。')
            for purpose,(debit_expected,credit_expected) in expected.items():
                if tuple(actual[purpose])!=(debit_expected,credit_expected):
                    label='采购付款' if data['direction']=='pay' else '供应商退款'
                    raise Conflict(f'历史{label}{purpose}科目借贷方向或金额与原单不一致，不能冲销。')
        return data

    def _bill_supplier_reference(self,bill,*,required=True):
        """Read a retained supplier snapshot without guessing legacy facts."""
        data=bill.get("data") or {}
        reference=(data.get("references") or {}).get("supplier")
        if not isinstance(reference,dict) or not reference.get("id"):
            if required:
                raise Conflict("历史应付发票缺少供应商归属快照，不能进入新的付款或退款办理，请先核对原记录。")
            return None
        return reference

    def _require_bill_settlement_shape(self,bill):
        """New settlement actions must never infer missing historical arrays."""
        data=bill.get("data") or {}
        if not isinstance(data.get("lines"),list) or not data.get("lines"):
            raise Conflict("历史应付发票缺少明细快照，不能进入新的付款或退款办理，请先核对原记录。")
        totals=data.get("totals")
        if not isinstance(totals,dict) or any(totals.get(key) is None for key in ("net","tax","total")) or data.get("paid_total") is None or data.get("credit_total") is None:
            raise Conflict("历史应付发票缺少结算余额快照，不能进入新的付款或退款办理，请先核对原记录。")
        if not isinstance(data.get("paid_lines"),dict) or not isinstance(data.get("credited_lines"),dict):
            raise Conflict("历史应付发票缺少明细结算快照，不能进入新的付款或退款办理，请先核对原记录。")
        seen=set();line_net=ZERO;line_tax=ZERO
        for line in data["lines"]:
            if (not isinstance(line,dict) or not isinstance(line.get("id"),str) or line["id"] in seen
                    or any(line.get(key) is None for key in ("receipt_id","receipt_line_id","quantity","unit_price","tax_rate","net","tax","clearing"))
                    or not isinstance(line.get("references"),dict)):
                raise Conflict("历史应付发票明细缺少收货来源、金额或归属快照，不能进入新的付款或退款办理，请先核对原记录。")
            try:
                decimal(line["quantity"],scale=UNIT,positive=True);decimal(line["unit_price"],scale=UNIT,positive=True)
                decimal(line["tax_rate"],scale=UNIT);net=decimal(line["net"],positive=True);tax=decimal(line["tax"],signed=True);decimal(line["clearing"])
                if tax<ZERO:raise Conflict()
            except (Conflict,TypeError,ValueError):
                raise Conflict("历史应付发票明细数量、价格、税额或暂估金额无法确认，不能继续办理。") from None
            seen.add(line["id"]);line_net+=net;line_tax+=tax
        if (money(line_net)!=money(decimal(totals['net']))
                or money(line_tax)!=money(decimal(totals['tax']))
                or money(line_net+line_tax)!=money(decimal(totals['total']))):
            raise Conflict("历史应付发票明细与税额总额不一致，不能继续办理。")
        for line_id,value in data['paid_lines'].items():
            if line_id not in seen or decimal(value,signed=True)<ZERO:
                raise Conflict("历史应付发票付款明细超出原发票范围，不能继续办理。")
        for line_id,value in data['credited_lines'].items():
            if line_id not in seen or not isinstance(value,dict):
                raise Conflict("历史应付发票退货抵减明细超出原发票范围，不能继续办理。")
            try:
                if any(decimal(value.get(key,'0'),signed=True)<ZERO for key in ('quantity','net','tax')):
                    raise Conflict()
            except (Conflict,TypeError,ValueError):
                raise Conflict("历史应付发票退货抵减金额无法确认，不能继续办理。") from None
        if data.get('status')=='posted':
            self._require_bill_journal_shape(bill)
        return data

    def _require_bill_correction_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','target_id','target_version','target_code','target_journal_id','correction_of','references','invoice_number','invoice_date','due_date','posting_date','lines','totals','created_by')
        if not isinstance(data,dict) or row.get('kind')!=PREFIX+'bill_correction' or any(key not in data or data.get(key) is None for key in required):
            raise Conflict('历史应付更正申请缺少原发票、版本、日期、明细或凭证快照，请保留原记录并核对。')
        if data['status'] not in {'draft','returned','pending','approved','cancelled'} or type(data['target_version']) is not int or data['target_version']<1 or data['correction_of']!=data['target_id'] or not isinstance(data['references'],dict) or not isinstance(data['lines'],list) or not data['lines'] or not isinstance(data['totals'],dict) or not isinstance(data['created_by'],dict):
            raise Conflict('历史应付更正申请状态、原单版本或明细结构无法确认，请保留原记录并核对。')
        return data

    def bill_version_matches(self,bill,version):
        """Treat evidence-only bill revisions as non-financial source changes."""
        if version==bill['version']:
            return True
        prior=next((x for x in self.rows('revision') if x['data'].get('subject_id')==bill['id'] and
                    x['data'].get('subject_kind')==bill['kind'] and x['data'].get('subject_version')==version),None)
        if prior is None:
            return False
        def financial(data):
            value=deepcopy(data)
            for key in ('originals','updated_at','updated_by','last_action','last_reason','fact_editors'):
                value.pop(key,None)
            return value
        return financial(prior['data'].get('snapshot',{}))==financial(bill['data'])

    def bill_evidence_position(self, bill_id):
        """Read the retained invoice originals without changing AP facts."""
        self.require("ADMIN", "OPERATOR", "REVIEWER")
        bill = self.get(bill_id, "bill")
        evidence = RecordEvidence(self.store, PREFIX + "bill", None).metadata(bill, self.db)
        valid = [x for x in evidence if not x.get("error")]
        return {
            "bill": {"id": bill["id"], "version": bill["version"],
                     "code": bill["data"]["code"], "status": bill["data"]["status"],
                     "invoice_number": bill["data"]["invoice_number"],
                     "invoice_date": bill["data"]["invoice_date"]},
            "ready": bool(valid),
            "original_count": len(valid),
            "originals": deepcopy(evidence),
            "basis": "应付发票原件由当前应付记录的原件入口保存；缺失或完整性异常只列待补证据，不改变原应付金额、审批或总账。",
        }

    def bill_occupancy(self,receipt_id,line_id,*,exclude=None):
        qty=clearing=gross_qty=ZERO
        for row in self.rows("bill"):
            data=row.get("data") or {}
            if row["id"]==exclude or data.get("status") not in {"pending","posted"}:
                continue
            for line in data.get("lines") or []:
                if line.get("receipt_id")==receipt_id and line.get("receipt_line_id")==line_id:
                    line_id_saved=line.get("id")
                    if not line_id_saved or line.get("quantity") is None or line.get("clearing") is None:
                        continue
                    credit=data.get("credited_lines",{}).get(line_id_saved,{})
                    gross_qty+=decimal(line["quantity"],scale=UNIT)
                    qty+=decimal(line["quantity"],scale=UNIT)-decimal(credit.get("quantity","0"),scale=UNIT)
                    clearing+=decimal(line["clearing"])
        return {"quantity":qty,"gross_quantity":gross_qty,"clearing":clearing}

    def bill_values(self,body,*,exclude=None):
        values=fields(body,("supplier_id","invoice_number","invoice_date","due_date","posting_date","lines"),
                      ("supplier_id","invoice_number","invoice_date","due_date","posting_date","lines"))
        # The invoice must match retained posted receipt lines below. Stopping
        # a supplier forbids new orders, not settling its existing liabilities.
        refs={k:None for k in ('organization','supplier','project','cost_center')}
        refs['supplier']=self.historical_reference('supplier',values['supplier_id'])
        invoice_date,due_date,posting_date=day(values["invoice_date"]),day(values["due_date"]),day(values["posting_date"])
        self.chronology(due_date,invoice_date);self.chronology(posting_date,invoice_date);self.period(posting_date)
        number=text(values["invoice_number"],"发票或结算单号",maximum=100)
        number_key=invoice_key(number)
        self.service_invoice_unique(number,'payable',refs['supplier']['id'],exclude=exclude,posting_date=posting_date,caller='bill')
        for row in self.rows("bill"):
            row_data=row.get("data") or {}
            row_supplier=self._bill_supplier_reference(row,required=False)
            if (row["id"]!=exclude and row_data.get("status")!="cancelled"
                    and row_supplier is not None and row_supplier["id"]==refs["supplier"]["id"]
                    and row_data.get("invoice_key")==number_key):
                raise Conflict("该供应商的同号发票或结算单已经登记，请打开原记录。")
        lines=[];seen=set();participants=set()
        returns=[r for r in self.rows("return") if (r.get("data") or {}).get("status") in {"pending","posted"}]
        for item in unique_lines(values["lines"]):
            item=fields(item,("id","receipt_id","receipt_line_id","quantity","unit_price","tax_rate"),
                        ("id","receipt_id","receipt_line_id","quantity","unit_price"))
            receipt,source=self.receipt_line(item["receipt_id"],item["receipt_line_id"])
            if receipt["data"].get("business_owner"):
                participants.add(receipt["data"]["business_owner"])
            participants.update(receipt['data'].get('business_participants',[]))
            key=(receipt["id"],source["id"])
            if key in seen:
                raise Conflict("同一收货明细请合并开票数量。")
            seen.add(key)
            receipt_supplier=self._bill_supplier_reference({"data":receipt["data"]})
            if receipt_supplier["id"]!=refs["supplier"]["id"]:
                raise Conflict("发票供应商与收货供应商不一致。")
            self.chronology(posting_date,receipt["data"]["posting_date"])
            occupied=self.bill_occupancy(*key,exclude=exclude)
            returned=[x for r in returns for x in (r["data"].get("lines") or [])
                      if x.get("receipt_id")==key[0] and x.get("receipt_line_id")==key[1]]
            returned_qty=sum((decimal(x["quantity"],scale=UNIT) for x in returned if not x.get("bill_id")),ZERO)
            remaining_qty=decimal(source["quantity"],scale=UNIT)-occupied["gross_quantity"]-returned_qty
            qty=decimal(item["quantity"],scale=UNIT,positive=True)
            if qty>remaining_qty:
                raise Conflict("开票数量超过未开票收货量，请核对已开票、退货及待审批记录。")
            unbilled_returns=sum((decimal(x["inventory_net"]) for x in returned if not x.get("bill_id")),ZERO)
            remaining_clearing=decimal(source["net"])-occupied["clearing"]-unbilled_returns
            clearing=remaining_clearing if qty==remaining_qty else decimal(money(
                decimal(source["net"])*qty/decimal(source["quantity"],scale=UNIT)))
            if clearing<0 or clearing>remaining_clearing:
                raise Conflict("收货暂估金额不足，请核对原单和已开票记录。")
            rate=decimal(item["unit_price"],scale=UNIT,positive=True)
            tax_rate=decimal(item.get("tax_rate","0"),scale=UNIT)
            if tax_rate<ZERO or tax_rate>100:
                raise Conflict("税额比例不能为负数或超过百分之百。")
            net=decimal(money(qty*rate))
            lines.append({"id":item["id"],"receipt_id":receipt["id"],"receipt_line_id":source["id"],
                "receipt_code":receipt["data"]["code"],"receipt_version":receipt["version"],
                "item_id":source["item_id"],"item_name":source["item_name"],"quantity":quantity(qty),
                "unit_price":quantity(rate),"tax_rate":quantity(tax_rate),
                "net":money(net),"tax":money(net*tax_rate/100),"clearing":money(clearing),
                "references":deepcopy(receipt["data"].get("references") or {})})
        return {"references":refs,"business_participants":sorted(participants),"invoice_number":number,"invoice_key":number_key,"invoice_date":invoice_date,
                "due_date":due_date,"posting_date":posting_date,"lines":lines,"totals":purchase_totals(lines),
                "currency":"CNY"}

    def create_bill(self,body,reason):
        self.require("ADMIN","OPERATOR")
        return self.new("bill",{**self.bill_values(body),"status":"draft","reason":reason,
                               "paid_total":"0.00","paid_lines":{},"credit_total":"0.00","credited_lines":{}})

    def bill_correction_values(self, body, *, exclude=None):
        """Validate a retained correction of a posted payable invoice.

        A correction is a separate approval object. The original bill stays
        immutable to callers and can only be replaced when no settlement,
        return, advance application, or pending payment has consumed it.
        """
        # Stored correction rows use target_id/target_version so the generic
        # relation fields can be audited. Accept those aliases when a draft
        # is revalidated during submit or approval.
        if "bill_id" not in body and "target_id" in body:
            body={**body,"bill_id":body.get("target_id"),"bill_version":body.get("target_version")}
        values = fields(body, ("bill_id", "bill_version", "supplier_id", "invoice_number",
                               "invoice_date", "due_date", "posting_date", "lines"),
                        ("bill_id", "bill_version", "supplier_id", "invoice_number",
                         "invoice_date", "due_date", "posting_date", "lines"))
        target = self.get(values["bill_id"], "bill")
        if target["data"].get("status") != "posted":
            raise Conflict("只有已记账的应付发票可以申请更正。")
        self._require_bill_settlement_shape(target)
        self._bill_supplier_reference(target)
        if type(values["bill_version"]) is not int or values["bill_version"] != target["version"]:
            raise Conflict("原应付发票已有更新，请刷新后重新申请更正。")
        self.purchase_no_pending_void(target["id"])
        if any(x["id"] != exclude and x["data"].get("status") in {"draft", "pending"}
               and x["data"].get("target_id") == target["id"]
               for x in self.rows("bill_correction")):
            raise Conflict("该应付发票已有待处理的更正申请。")
        data = target["data"]
        if any(decimal(data.get(key, "0")) for key in ("paid_total", "credit_total", "settlement_total")):
            raise Conflict("应付发票已有付款、退货抵减或非现金结算，需先处理后再申请更正。")
        if any(x["data"].get("status") in {"pending", "approved"}
               and any(p.get("bill_id") == target["id"] for p in x["data"].get("allocations") or [])
               for x in self.rows("payment")):
            raise Conflict("应付发票仍有待处理付款或退款申请，请先退回或完成原申请。")
        if any(x["data"].get("status") in {"pending", "posted"}
               and any(p.get("bill_id") == target["id"] for p in x["data"].get("lines") or [])
               for x in self.rows("return")):
            raise Conflict("应付发票仍有关联退货，请先处理原退货记录。")
        if any(x["data"].get("status") in {"pending", "posted"}
               and x["data"].get("bill_id") == target["id"]
               for x in self.rows("purchase_advance_apply")):
            raise Conflict("应付发票仍有关联的采购预付款核销，请先处理原核销。")
        if any(x["data"].get("status") in {"pending", "posted"}
               and x["data"].get("target_kind") == "bill"
               and x["data"].get("target_id") == target["id"]
               for x in self.rows("settlement_adjustment")):
            raise Conflict("应付发票仍有关联的非现金结算差额，请先处理原差额。")
        raw = {key: values[key] for key in
               ("supplier_id", "invoice_number", "invoice_date", "due_date", "posting_date", "lines")}
        corrected = self.bill_values(raw, exclude=target["id"])
        financial_keys = ("references", "invoice_number", "invoice_key", "invoice_date", "due_date",
                          "posting_date", "lines", "totals")
        if all(corrected.get(key) == data.get(key) for key in financial_keys):
            raise Conflict("更正内容与原应付发票一致，请先核对需要修改的字段。")
        return {"target_id": target["id"], "target_version": target["version"],
                "target_code": data["code"], "target_journal_id": data.get("journal_id"),
                **corrected}

    def create_bill_correction(self, body, reason):
        self.require("ADMIN", "OPERATOR")
        values = self.bill_correction_values(body)
        return self.new("bill_correction", {**values, "status": "draft", "reason": reason,
                                             "correction_of": values["target_id"]})

    def edit_bill_correction(self, row, body, reason):
        self.require("ADMIN", "OPERATOR")
        self._require_bill_correction_shape(row)
        self.editable(row)
        values = self.bill_correction_values(body, exclude=row["id"])
        return self.save(row, {**row["data"], **values, "correction_of": values["target_id"],
                               "status": "draft"}, "edit", reason)

    def edit_bill(self,row,body,reason):
        self.require("ADMIN","OPERATOR");self._require_bill_settlement_shape(row);self.editable(row)
        return self.save(row,{**row["data"],**self.bill_values(body,exclude=row["id"]),"status":"draft"},
                         "edit",reason)

    def validate_bill(self,row):
        d=row["data"]
        if not isinstance(d.get("lines"),list) or not d.get("lines"):
            raise Conflict("历史应付发票缺少明细快照，不能提交或记账，请先核对原记录。")
        supplier_reference=self._bill_supplier_reference(row)
        raw={k:d[k] for k in ("invoice_number","invoice_date","due_date","posting_date")}
        raw["supplier_id"]=supplier_reference["id"]
        raw["lines"]=[{k:x[k] for k in ("id","receipt_id","receipt_line_id","quantity","unit_price","tax_rate")}
                      for x in d["lines"]]
        actual=self.bill_values(raw,exclude=row["id"])
        if any(actual[k]!=d.get(k) for k in actual):
            raise Conflict("来源收货或公共资料已有变化，请重新保存应付草稿再提交。")
        return actual

    def approve_bill(self,row,reason):
        self.approve_actor(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交应付发票审批。")
        self.validate_bill(row)
        source={**row,"data":{**row["data"],"approval":self.identity()}}
        entries = self.bill_journal_entries(source)
        journal=self.post_business_journal(source,row['data']['posting_date'],entries,reason)
        return self.save(row,{**source['data'],'status':'posted',**self.journal_fields(journal)},'post',reason)

    def bill_journal_entries(self, source):
        entries = []
        for line in source["data"]["lines"]:
            refs = line["references"]
            entries.extend([self.entry("grni", line["clearing"], summary="发票核销收货暂估", dimensions=refs),
                            self.entry("input_tax", line["tax"], summary="发票待核对税额", dimensions=refs),
                            self.entry("payable", money(decimal(line["net"]) + decimal(line["tax"])), debit=False,
                                       summary="采购发票确认应付", dimensions=refs)])
            variance = decimal(line["net"]) - decimal(line["clearing"])
            if variance:
                entries.append(self.entry("purchase_variance", money(abs(variance)), debit=variance > 0,
                                          summary="发票与收货价差", dimensions=refs))
        return entries

    def approve_bill_correction(self, row, reason):
        self.approve_actor(row)
        self._require_bill_correction_shape(row)
        if row["data"].get("status") != "pending":
            raise Conflict("请先提交应付更正申请审批。")
        d = row["data"]
        target = self.current(d["target_id"], "bill", d["target_version"])
        values = self.bill_correction_values({key: d[key] for key in
            ("target_id", "target_version", "supplier_id", "invoice_number", "invoice_date",
             "due_date", "posting_date", "lines")}, exclude=row["id"])
        for key in ("references", "invoice_number", "invoice_key", "invoice_date", "due_date",
                    "posting_date", "lines", "totals"):
            if values.get(key) != d.get(key):
                raise Conflict("更正依据或原应付发票已有变化，请重新保存更正申请。")
        if not target["data"].get("journal_id"):
            raise Conflict("原应付发票缺少总账凭证，不能直接更正；请先保留记录并核对总账来源。")
        source = {**row, "data": {**d, "approval": self.identity()}}
        reversal = self.reverse_journal(target["data"].get("journal_id"), source,
                                        d["posting_date"], reason)
        cancelled = self.save(target, {**target["data"], "status": "cancelled",
                                        "correction_request_id": row["id"],
                                        "reversal_journal_id": reversal["id"]},
                               "bill_correction", reason)
        replacement = self.new("bill", {**values, "status": "draft", "reason": reason,
                                         "correction_of": target["id"],
                                         "correction_request_id": row["id"],
                                         "paid_total": "0.00", "paid_lines": {},
                                         "credit_total": "0.00", "credited_lines": {},
                                         "business_owner": target["data"].get("business_owner", self.username)})
        replacement_source = {**replacement, "data": {**replacement["data"],
                                                        "approval": self.identity()}}
        journal = self.post_business_journal(replacement_source, values["posting_date"],
                                             self.bill_journal_entries(replacement_source), reason)
        replacement = self.save(replacement, {**replacement_source["data"], "status": "posted",
                                              **self.journal_fields(journal)},
                                 "post_correction", reason)
        return self.save(row, {**source["data"], "status": "approved",
                               "replacement_id": replacement["id"],
                               "replacement_code": replacement["data"]["code"],
                               "reversal_journal_id": reversal["id"],
                               "result_target_version": cancelled["version"]}, "approve", reason)

    def bill_position(self,row):
        d=self._require_bill_settlement_shape(row)
        total,paid,credit=decimal(d["totals"]["total"]),decimal(d["paid_total"]),decimal(d["credit_total"])
        settlement=decimal(d.get('settlement_total','0'),signed=True);balance=total-paid-credit-settlement
        check_payment(money(total),money(paid))  # Credit/refund balances are kept separately.
        return {"total":money(total),"paid":money(paid),"credit":money(credit),'settlement':money(settlement),"balance":money(balance),
                "outstanding":money(max(balance,ZERO)),"refund_due":money(max(-balance,ZERO))}

    def supplier_refund_room(self,original,bill_id,*,exclude=None,refunds=None):
        """Bound each refund slice to cash from the selected original payment."""
        room={}
        for allocation in original['data'].get('allocations') or []:
            if allocation['bill_id']==bill_id:
                for part in allocation.get('slices') or []:
                    line_id=part['bill_line_id']
                    room[line_id]=room.get(line_id,ZERO)+decimal(part['amount'])
        if not room:
            return room
        for refund in (self.rows('payment') if refunds is None else refunds):
            data=refund['data']
            if data['status'] not in {'pending','approved','posted'}:
                continue
            if refund['id']==exclude or data['direction']!='refund':
                continue
            for allocation in data.get('allocations') or []:
                # Older refunds have no saved parent. Their amount may already
                # have consumed this payment, so keep it reserved without guessing.
                if allocation['bill_id']!=bill_id or allocation.get('refund_of') not in (None,original['id']):
                    continue
                for part in allocation.get('slices') or []:
                    line_id=part['bill_line_id']
                    if line_id in room:
                        room[line_id]-=decimal(part['amount'])
        return room

    def supplier_refund_sources(self,bill_id,q=''):
        self.require('ADMIN','OPERATOR','REVIEWER')
        bill=self.get(bill_id,'bill')
        if bill['data']['status']!='posted':
            return {'items':[]}
        payments=self.rows('payment')
        refunds=[row for row in payments if row['data'].get('direction')=='refund' and
                 any(part.get('bill_id')==bill_id for part in row['data'].get('allocations') or [])]
        result=[]
        for original in reversed(payments):
            d=original['data']
            if d['status']!='posted' or d['direction']!='pay' or not d.get('journal_id') or q.strip().casefold() not in d['code'].casefold():
                continue
            if d.get('supplier_id')!=((bill['data'].get('references') or {}).get('supplier') or {}).get('id'):
                continue
            room=sum((max(value,ZERO) for value in self.supplier_refund_room(original,bill_id,refunds=refunds).values()),ZERO)
            if room:
                result.append({'id':original['id'],'code':d['code'],'posting_date':d['posting_date'],'unrefunded':money(room)})
                if len(result)==100:
                    break
        return {'items':result}

    def _payment_correction_target(self,correction_of,direction,posting_date,*,exclude=None):
        """Require a posted payment correction to follow an approved void chain."""
        if correction_of is None:
            return None
        target=self.get(identifier(correction_of),'payment')
        self._require_payment_shape(target)
        data=target['data']
        if target['id']==exclude:
            raise Conflict('付款更正不能引用当前记录，请重新选择已冲销的原付款单。')
        if data.get('status')!='cancelled' or not data.get('void_request_id') or not data.get('reversal_journal_id') or not data.get('journal_id'):
            raise Conflict('付款更正只能关联已有批准冲销和反向凭证的原付款单。')
        try:
            void_request=self.get(data['void_request_id'],'void_request')
        except (Conflict,Missing,TypeError,ValueError):
            raise Conflict('付款更正原单缺少可读取的冲销申请，请先核对原记录。') from None
        if void_request['data'].get('status')!='approved' or void_request['data'].get('target_id')!=target['id']:
            raise Conflict('付款更正原单的冲销申请未按原付款单批准，请先核对原记录。')
        if data.get('direction')!=direction:
            raise Conflict('付款更正必须保持与原付款单相同的办理方向。')
        self.chronology(posting_date,data.get('posting_date'))
        if any(row['id']!=exclude and row['data'].get('correction_of')==target['id']
               and row['data'].get('status') in {'draft','pending','approved','posted'}
               for row in self.rows('payment')):
            raise Conflict('该原付款单已有待处理或已登记的更正结果，请先打开原记录。')
        return target

    def payment_slices(self,bill,amount,direction,*,exclude=None,order_id=None,refund_room=None):
        remaining=decimal(amount);slices=[]
        data=bill["data"];paid=data.get("paid_lines",{});credits=data.get("credited_lines",{})
        reserved=self.purchase_bill_reservations(bill['id'],direction,exclude=exclude)
        for line in data.get("lines") or []:
            if order_id and self.purchase_bill_order(line)!=order_id:continue
            credit=credits.get(line["id"],{})
            due=decimal(line["net"])+decimal(line["tax"])-decimal(credit.get("net","0"))-decimal(credit.get("tax","0"))-decimal(paid.get(line["id"],"0"))-decimal(data.get('settlement_lines',{}).get(line['id'],'0'),signed=True)
            eligible=max((due if direction=="pay" else -due)-reserved[line['id']],ZERO)
            if refund_room is not None:
                eligible=min(eligible,max(refund_room.get(line['id'],ZERO),ZERO))
            part=min(remaining,eligible)
            if part>0:
                slices.append({"bill_line_id":line["id"],"amount":money(part),"references":deepcopy(line.get("references") or {})})
                remaining-=part
        if remaining:
            raise Conflict("明细可结算余额不足，请重新核对应付和退货记录。")
        return slices

    def payment_values(self,body,*,exclude=None):
        values=fields(body,("direction","posting_date","bank_account","allocations","correction_of","correction_of_version"),
                      ("posting_date","bank_account","allocations"))
        direction=values.get("direction","pay")
        if not isinstance(direction,str) or direction not in {"pay","refund"}:
            raise Conflict("请选择付款登记或供应商退款登记。")
        posting_date=day(values["posting_date"]);self.period(posting_date)
        bank=self.account(values["bank_account"],purpose="bank")
        correction=self._payment_correction_target(values.get('correction_of'),direction,posting_date,exclude=exclude)
        if correction is not None and values.get('correction_of_version') is not None and (
                type(values['correction_of_version']) is not int or values['correction_of_version']!=correction['version']):
            raise Conflict('原付款记录已有更新，请重新选择已冲销的原付款单。')
        allocations=[];seen=set();supplier_id=None;supplier_reference=None;participants=set()
        for item in unique_lines(values["allocations"]):
            item=fields(item,("id","bill_id","bill_version","amount","refund_of","refund_of_version"),("id","bill_id","amount"))
            bill=self.get(item["bill_id"],"bill");d=bill["data"]
            self.purchase_no_pending_void(bill['id'])
            participants.update(d.get("business_participants",[]))
            if d["status"]!="posted":
                raise Conflict("请选择已经记账的应付发票。")
            self._require_bill_settlement_shape(bill)
            if "bill_version" in item and not self.bill_version_matches(bill,item["bill_version"]):
                raise Conflict("应付记录已更新，请重新选择并提交审批。")
            if bill["id"] in seen:
                raise Conflict("一份付款单中的同一发票请合并金额。")
            seen.add(bill["id"])
            bill_supplier_reference=self._bill_supplier_reference(bill)
            supplier=bill_supplier_reference["id"]
            if supplier_id and supplier_id!=supplier:
                raise Conflict("一份付款或退款登记只能对应同一供应商。")
            supplier_id=supplier
            if supplier_reference is None:
                supplier_reference=deepcopy(bill_supplier_reference)
            self.chronology(posting_date,d["posting_date"])
            refund_of=None
            refund_room=None
            if direction=="refund":
                self.chronology(posting_date,d.get("last_credit_date",d["posting_date"]))
                if not item.get('refund_of'):
                    raise Conflict('请选择这笔供应商退款对应的原付款单。采购预付款退回请从原预付款办理。')
                original=self.get(identifier(item['refund_of']),'payment')
                self.purchase_no_pending_void(original['id'])
                source=original['data']
                if source['status']!='posted' or source['direction']!='pay' or not source.get('journal_id') or source['supplier_id']!=supplier:
                    raise Conflict('请选择同一供应商已经登记的原付款单。')
                if item.get('refund_of_version') is not None and (type(item['refund_of_version']) is not int or item['refund_of_version']!=original['version']):
                    raise Conflict('原付款记录已更新，请重新选择并提交退款审批。')
                self.chronology(posting_date,source['posting_date'])
                refund_of=original['id']
                refund_room=self.supplier_refund_room(original,bill['id'],exclude=exclude)
            elif item.get('refund_of') is not None:
                raise Conflict('采购付款无需选择退款对应的原付款单。')
            amount=decimal(item["amount"],positive=True)
            available=decimal(self.bill_position(bill)["outstanding" if direction=="pay" else "refund_due"])
            occupied=sum(self.purchase_bill_reservations(bill['id'],direction,exclude=exclude).values(),ZERO)
            if amount+occupied>available:
                raise Conflict("申请金额超过可结算余额，请核对已登记和待审批付款。")
            allocations.append({"id":item["id"],"bill_id":bill["id"],"bill_code":d["code"],
                "bill_version":bill["version"],"amount":money(amount),
                "slices":self.payment_slices(bill,money(amount),direction,exclude=exclude,refund_room=refund_room)})
            if refund_of:
                allocations[-1].update(refund_of=refund_of,refund_of_code=source['code'],refund_of_version=original['version'])
                participants.update(source.get('business_participants',[]))
                participants.add(source['created_by']['username'])
                participants.update(x['username'] for x in (source.get('registered_by'),source.get('approval')) if x)
        total=decimal(money(sum((decimal(x["amount"]) for x in allocations),ZERO)),positive=True)
        result={"direction":direction,"posting_date":posting_date,"business_participants":sorted(participants),"bank_account":bank["data"]["code"],
                "supplier_id":supplier_id,"supplier_reference":supplier_reference,"allocations":allocations,"correction_of":correction['id'] if correction is not None else None,
                "total":money(total),"currency":"CNY"}
        if correction is not None:
            result['correction_of_code']=correction['data'].get('code')
            result['correction_of_version']=correction['version']
        effects=self.purchase_paid_effects({'kind':'erp_business_payment','data':result})
        self.settlement_guard_event({'kind':PREFIX+'payment','data':result})
        for part in allocations:self.purchase_bill_timeline(self.get(part['bill_id'],'bill'),extra=(posting_date,effects))
        if direction=='pay':
            extras={}
            for part in allocations:
                bill=self.get(part['bill_id'],'bill');lines={x['id']:x for x in bill['data'].get('lines') or []}
                for line in part.get('slices') or []:
                    order_id=self.purchase_bill_order(lines[line['bill_line_id']]);extras[order_id]=extras.get(order_id,ZERO)+decimal(line['amount'])
            for order_id,amount in extras.items():
                if amount+self.purchase_order_cash_used(order_id,exclude=exclude)>self.purchase_order_cash_cap(order_id):
                    raise Conflict('本订单已安排资金或留有预付款，请先核销原预付、调整待付款申请或核对实际发票，避免重复付款。')
        return result

    def create_payment(self,body,reason):
        self.require("ADMIN","OPERATOR")
        return self.new("payment",{**self.payment_values(body),"status":"draft","reason":reason})

    def edit_payment(self,row,body,reason):
        self.require("ADMIN","OPERATOR");self._require_payment_shape(row);self.editable(row)
        return self.save(row,{**row["data"],**self.payment_values(body,exclude=row["id"]),"status":"draft"},
                         "edit",reason)

    def validate_payment(self,row,*,reserve=False):
        self._require_payment_shape(row)
        d=row["data"]
        if not isinstance(d.get("allocations"),list) or not d.get("allocations"):
            raise Conflict("历史付款或退款缺少应付分配明细，不能重新提交或登记，请先核对原记录。")
        if any(d.get(key) is None for key in ("direction","posting_date","bank_account")):
            raise Conflict("历史付款或退款缺少办理日期、银行科目或方向，不能重新提交或登记，请先核对原记录。")
        raw={k:d[k] for k in ("direction","posting_date","bank_account")}
        if d.get("correction_of") is not None:
            raw["correction_of"]=d["correction_of"]
        if "correction_of_version" in d:
            raw["correction_of_version"]=d["correction_of_version"]
        raw["allocations"]=[{k:x[k] for k in ("id","bill_id","bill_version","amount","refund_of","refund_of_version") if k in x} for x in d["allocations"]]
        actual=self.payment_values(raw,exclude=row["id"])
        if any(actual[k]!=d.get(k) for k in actual if k!='supplier_reference' or d.get('supplier_reference') is not None):
            raise Conflict("应付或退货依据已有变化，请重新保存并提交审批。")
        return actual

    def approve_payment(self,row,reason):
        self._require_payment_shape(row)
        self.approve_actor(row)
        if row["data"]["status"]!="pending":
            raise Conflict("请先提交付款或退款审批。")
        self.validate_payment(row)
        return self.save(row,{**row["data"],"status":"approved","approval":self.identity(),
                             "approval_reason":reason},"approve",reason)

    def register_payment(self,row,body,reason):
        self.require("ADMIN","OPERATOR")
        self._require_payment_shape(row)
        if row["data"]["status"]!="approved":
            raise Conflict("只有审批通过的付款或退款才能登记。")
        if (row["data"].get("approval") or {}).get("username")==self.username:
            raise Conflict("请由其他财务登记人员办理本次付款或退款。")
        values=fields(body,("bank_reference",),("bank_reference",))
        reference=text(values["bank_reference"],"银行流水或实际支付凭据编号",maximum=120)
        reference_key=invoice_key(reference)
        self.check_cash_reference(reference,row['data']['bank_account'],row['data']['posting_date'],'payment',exclude=row['id'])
        self.validate_payment(row)
        self.cash_registration_correction('payment',reference,row['data']['bank_account'],row['data']['posting_date'],row['data'].get('correction_of'),exclude=row['id'])
        d=row["data"];entries=[]
        for allocation in d["allocations"]:
            bill=self.get(allocation["bill_id"],"bill");bd=deepcopy(bill["data"])
            sign=1 if d["direction"]=="pay" else -1
            for part in allocation["slices"]:
                old=decimal(bd["paid_lines"].get(part["bill_line_id"],"0"))
                updated=old+sign*decimal(part["amount"])
                if updated<0:
                    raise Conflict("退款超过原付款明细，请核对资金记录。")
                bd["paid_lines"][part["bill_line_id"]]=money(updated)
                refs=part["references"]
                entries.append(self.entry("payable",part["amount"],debit=sign==1,
                    summary="采购付款" if sign==1 else "供应商退款冲销应付借方余额",dimensions=refs))
                bank_entry={"id":str(uuid4()),"account":d["bank_account"],
                    "summary":"采购付款登记" if sign==1 else "供应商退款登记",
                    "debit":"0.00" if sign==1 else part["amount"],
                    "credit":part["amount"] if sign==1 else "0.00","dimensions":refs}
                entries.append(bank_entry)
            bd["paid_total"]=money(decimal(bd["paid_total"])+sign*decimal(allocation["amount"]))
            self.bill_position({"data":bd})
            self.save(bill,bd,"payment_register" if sign==1 else "refund_register",reason)
        source={**row,"data":{**d,"bank_reference":reference,"bank_reference_key":reference_key}}
        journal=self.post_journal(source,d["posting_date"],entries,reason)
        return self.save(row,{**source["data"],"status":"posted","journal_id":journal["id"],
                             "registered_by":self.identity()},"register",reason)

