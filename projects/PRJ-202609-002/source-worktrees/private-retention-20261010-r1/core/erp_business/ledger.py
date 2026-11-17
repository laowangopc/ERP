"""Immutable journal lines, source posting and period reports.

Voucher balance rules port FmsVoucherServiceImpl.validateImportGroup/validateAndBuildEntries,
Copyright (c) 2021 ruoyi-vue-pro, MIT, commit 4e0818dcd0db060a14427b96b939404a7f259451.
The existing Store adapter and source-bound posting/reversal bridge are local code.
"""
from copy import deepcopy
from collections import defaultdict, Counter
from uuid import uuid4

from core.store import Conflict
from .repository import fields, text, day, unique_lines
from .upstream_rules import ZERO, decimal, money, balanced_entries


class Ledger:
    def _require_manual_journal_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','posting_date','entries','total')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_manual_journal' or any(data.get(key) is None for key in required):
            raise Conflict('历史手工凭证缺少日期、分录或金额快照，不能继续办理。')
        if data['status'] not in {'draft','returned','pending','posted','cancelled'} or not isinstance(data['entries'],list) or not data['entries']:
            raise Conflict('历史手工凭证状态或分录无法确认，不能继续办理。')
        try:
            if balanced_entries(data['entries'])!=data['total']:
                raise Conflict('历史手工凭证借贷合计与保存总额不一致，不能继续办理。')
        except Conflict:
            raise
        if data['status']=='posted' and not data.get('journal_id'):
            raise Conflict('已记账手工凭证缺少原总账凭证，不能冲销。')
        return data

    def _require_journal_shape(self,row,*,require_version=False):
        data=row.get('data') if isinstance(row,dict) else None
        required=('code','status','posting_date','entries','total','source_id','source_kind','source_code','reverses_id')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_journal' or any(data.get(key) is None for key in required):
            raise Conflict('历史会计凭证缺少来源、日期、分录或冲销字段，不能继续办理。')
        if data['status'] not in {'posted','reversed'} or not isinstance(data['entries'],list) or not data['entries']:
            raise Conflict('历史会计凭证状态或分录无法确认，不能继续办理。')
        try:
            if day(data['posting_date'])!=data['posting_date']:
                raise Conflict()
        except (Conflict,TypeError,ValueError):
            raise Conflict('历史会计凭证日期无法确认，不能继续办理。') from None
        if require_version and type(data.get('source_version')) is not int:
            raise Conflict('原会计凭证缺少业务来源版本，不能直接冲销，请先核对原记录。')
        if data.get('source_version') is not None and (type(data['source_version']) is not int or data['source_version']<1):
            raise Conflict('历史会计凭证来源版本无法确认，不能继续办理。')
        seen=set()
        for entry in data['entries']:
            if (not isinstance(entry,dict) or not isinstance(entry.get('id'),str) or entry['id'] in seen
                    or not isinstance(entry.get('account'),str) or not isinstance(entry.get('summary'),str)
                    or not isinstance(entry.get('dimensions'),dict)):
                raise Conflict('历史会计凭证分录缺少科目、摘要或归属快照，不能继续办理。')
            try:
                debit=decimal(entry.get('debit'));credit=decimal(entry.get('credit'))
                if debit<ZERO or credit<ZERO or debit and credit:
                    raise Conflict()
            except (Conflict,TypeError,ValueError):raise Conflict('历史会计凭证分录借贷金额无法确认，不能继续办理。') from None
            seen.add(entry['id'])
        try:
            if balanced_entries(data['entries'])!=data['total']:
                raise Conflict('历史会计凭证借贷合计与凭证总额不一致，不能继续办理。')
        except Conflict:
            raise
        return data

    def _require_gl_entry_shape(self,row):
        data=row.get('data') if isinstance(row,dict) else None
        required=('status','posting_date','journal_id','journal_code','source_id','source_kind','source_code','account','debit','credit','summary','dimensions')
        if not isinstance(data,dict) or row.get('kind')!='erp_business_gl_entry' or any(data.get(key) is None for key in required):
            raise Conflict('历史总账明细缺少凭证、来源或金额字段，不能继续生成总账报告。')
        if data['status']!='posted' or not isinstance(data['dimensions'],dict):
            raise Conflict('历史总账明细状态或归属无法确认，不能继续生成总账报告。')
        try:
            debit=decimal(data['debit']);credit=decimal(data['credit'])
            if debit<ZERO or credit<ZERO or debit and credit:
                raise Conflict()
            if day(data['posting_date'])!=data['posting_date']:
                raise Conflict()
        except (Conflict,TypeError,ValueError):raise Conflict('历史总账明细借贷金额无法确认，不能继续生成总账报告。') from None
        return data

    @staticmethod
    def latest_cash_registration(rows):
        parents={r['data'].get('correction_of') for r in rows}
        leaves=[r for r in rows if r['id'] not in parents]
        if len(leaves)!=1:raise Conflict('原资金更正关系无法确认，请保留全部登记并核对原记录。')
        return leaves[0]

    def cash_registration_correction(self,kind,reference,bank_account,posting_date,correction_of,*,exclude=None):
        from .payables import invoice_key
        key=invoice_key(reference)
        rows={r['id']:r for r in self.rows(kind) if r['id']!=exclude and r['data'].get('bank_reference') and invoice_key(r['data']['bank_reference'])==key}
        if correction_of and correction_of not in rows:raise Conflict('请关联同一资金凭据已冲销的原登记，核对完整原单编号。')
        component={r['id'] for r in rows.values() if r['data']['bank_account']==bank_account}
        if correction_of:component.add(correction_of)
        if not component:return
        # Follow both sides of the retained relation. A correction can move a
        # wrongly chosen bank account without creating a second cash fact.
        while True:
            related={r['id'] for r in rows.values() if r['data'].get('correction_of') in component}
            related.update(rows[x]['data'].get('correction_of') for x in component)
            expanded=component|{x for x in related if x in rows}
            if expanded==component:break
            component=expanded
        latest=self.latest_cash_registration([rows[x] for x in component])
        d=latest['data']
        if latest['id']!=correction_of or d['status']!='cancelled' or not d.get('void_request_id'):
            raise Conflict('该资金凭据已有登记，请先冲销并关联最后一次更正记录，再登记本次结果。')
        self.chronology(posting_date,self.get(d['void_request_id'],'void_request')['data']['posting_date'])

    def validate_posting_day(self,value):
        value=day(value)
        if self.finance_service and value>self.finance_service.today().isoformat():
            raise Conflict('实际记账日期不能晚于今天，未来事项可先保留草稿。')
        self.period(value)
        return value

    def post_business_journal(self,source,posting_date,entries,reason):
        # Physical/evidence actions may legitimately have no cent movement.
        # Ordinary manual journals and actual money registrations still call
        # post_journal(), which requires positive balanced entries.
        allowed={'receipt','return','stock_document','bill','sale_delivery','sale_return',
            'asset_acquisition','asset_depreciation','asset_disposal','profit_close'}
        if source['kind'].removeprefix('erp_business_') not in allowed:
            raise Conflict('本业务需要金额凭证，请核对办理入口。')
        self.validate_posting_day(posting_date)
        self.profit_posting_guard(posting_date,source)
        entries=[x for x in entries if x is not None]
        return self.post_journal(source,posting_date,entries,reason) if entries else None

    @staticmethod
    def journal_fields(journal):
        return {'journal_id':journal['id'] if journal else None,
            'accounting_effect':'monetary' if journal else 'no_amount'}

    def check_cash_reference(self,reference,bank_account,posting_date,kind,*,exclude=None,native_cash_id=None):
        from .payables import invoice_key
        key=invoice_key(reference)
        native_kinds={'expense_settlement','obligation_cash','native_cash_journal'}
        for other_kind in ('payment','asset_repair_payment','expense_settlement','asset_disposal','sale_collection','sale_advance','payroll_settlement','obligation_cash','purchase_advance','native_cash_journal'):
            for row in self.rows(other_kind):
                d=row['data']
                saved=d.get('native_cash_reference') if other_kind in native_kinds else d.get('bank_reference')
                if row['id']==exclude or not saved or d.get('bank_account')!=bank_account or invoice_key(saved)!=key:continue
                if d['status']=='cancelled' and d.get('void_request_id'):
                    self.chronology(posting_date,self.get(d['void_request_id'],'void_request')['data']['posting_date'])
                if d['status'] not in {'pending','posted'}:continue
                # A native cash entry can be split across several native
                # expense allocations. Its original availability rules cap
                # the total; it cannot also be a new procurement/disposal fact.
                if kind in native_kinds and other_kind in native_kinds and native_cash_id and d.get('native_cash_id')==native_cash_id:continue
                if kind in native_kinds and native_cash_id and any(x['data']['target_document_id']==row['id'] and x['data']['native_cash_id']==native_cash_id and x['data']['status'] in {'pending','posted'} for x in self.rows('native_cash_link')):continue
                if kind==other_kind=='payment':continue  # existing correction/duplicate guard also retains old references
                raise Conflict('同一银行凭据已用于其他资金入账，请核对原记录，避免重复记账。')

    def check_native_cash_capacity(self,cash_id,total,bank_account,amount,*,exclude=None):
        used=ZERO
        for kind in ('expense_settlement','obligation_cash','native_cash_journal','native_cash_link'):
            for row in self.rows(kind):
                d=row['data']
                if row['id']==exclude or d.get('native_cash_id')!=cash_id or d['status'] not in {'pending','posted'}:continue
                if d['bank_account']!=bank_account:raise Conflict('同一原资金流水已有其他银行科目归属，请核对后统一。')
                used+=decimal(d['total'])
        if used+amount>decimal(total):raise Conflict('本次加上其他已入账或待审批分配超过原流水金额，请核对报销与往来资金归属。')

    def mapping(self, purpose):
        code = self.settings()["data"]["accounts"].get(purpose)
        self.account(code,purpose=purpose)
        return code

    def entry(self,purpose,amount,*,debit=True,summary,dimensions=None):
        value = decimal(amount)
        if value <= 0:
            return None
        return {"id":str(uuid4()),"account":self.mapping(purpose),"summary":summary,
                "debit":money(value) if debit else "0.00",
                "credit":"0.00" if debit else money(value),"dimensions":deepcopy(dimensions or {})}

    def post_journal(self, source, posting_date, entries, reason, *, reverses=None):
        posting_date = self.validate_posting_day(posting_date)
        self.profit_posting_guard(posting_date,source)
        entries = [deepcopy(x) for x in entries if x is not None]
        total = balanced_entries(entries)
        for entry in entries:
            self.account(entry["account"],allow_inactive=reverses is not None or source['kind']=='erp_business_profit_close' or source['kind']=='erp_business_native_cash_journal' and bool(source['data'].get('refund_of')))
        journal = self.new("journal",{
            "status":"posted","posting_date":posting_date,"entries":entries,"total":total,
            "source_id":source["id"],"source_kind":source["kind"],"source_code":source["data"]["code"],
            "source_version":source.get("version"),
            "reason":reason,"reverses_id":reverses,"authorization":deepcopy(source["data"].get("approval")),
            "business_owner":source["data"].get("business_owner",self.username)})
        for line in entries:
            self.new("gl_entry",{
                "status":"posted","posting_date":posting_date,"journal_id":journal["id"],
                "journal_code":journal["data"]["code"],"source_id":source["id"],
                "source_kind":source["kind"],"source_code":source["data"]["code"],
                "source_version":source.get("version"),
                "account":line["account"],"debit":line["debit"],"credit":line["credit"],
                "summary":line["summary"],"dimensions":line.get("dimensions",{}),
                "business_owner":source["data"].get("business_owner",self.username)})
        return journal

    def reverse_journal(self, journal_id, source, posting_date, reason):
        journal = self.get(journal_id,"journal")
        self._require_journal_shape(journal,require_version=True)
        if journal["data"].get("reversed_by") or journal["data"]["status"] != "posted":
            raise Conflict("原凭证已经冲销，不能重复办理。")
        self.chronology(posting_date,journal["data"]["posting_date"])
        entries = [{**line,"id":str(uuid4()),"debit":line["credit"],"credit":line["debit"],
                    "summary":"冲销：" + line["summary"]} for line in journal["data"]["entries"]]
        reversal = self.post_journal(source,posting_date,entries,reason,reverses=journal_id)
        self.save(journal,{**journal["data"],"status":"reversed","reversed_by":reversal["id"]},
                  "reverse_journal",reason)
        return reversal

    def manual_journal_values(self, body):
        values = fields(body,("posting_date","entries"),("posting_date","entries"))
        posting_date = day(values["posting_date"])
        self.period(posting_date)
        lines = unique_lines(values["entries"],minimum=2,maximum=200)
        result = []
        for line in lines:
            line = fields(line,("id","account","summary","debit","credit","references"),
                          ("id","account","summary"))
            account = self.account(line["account"])
            if account["data"]["purpose"] in {"inventory","grni","input_tax","output_tax","payable","receivable","advance","customer_advance","fixed_asset","depreciation","expense_payable","payroll_payable","payroll_deductions","payroll_other_deductions","employee_advance_receivable","profit_result"}:
                raise Conflict("库存、往来及损益结转科目请通过对应业务单据记账。")
            refs = self.references(line.get("references",{}))
            result.append({"id":line["id"],"account":line["account"],
                "summary":text(line["summary"],"分录摘要",maximum=200),
                "debit":money(decimal(line.get("debit","0"))),
                "credit":money(decimal(line.get("credit","0"))),"dimensions":refs})
        total = balanced_entries(result)
        return {"posting_date":posting_date,"entries":result,"total":total}

    def manual_journal(self, body, reason):
        self.require("ADMIN","OPERATOR")
        return self.new("manual_journal",{**self.manual_journal_values(body),"status":"draft","reason":reason})

    def approve_manual(self,row,reason):
        self._require_manual_journal_shape(row)
        self.approve_actor(row)
        if row["data"]["status"] != "pending":
            raise Conflict("请先提交凭证审批。")
        source = {**row,"data":{**row["data"],"approval":self.identity()}}
        journal = self.post_journal(source,row["data"]["posting_date"],row["data"]["entries"],reason)
        return self.save(row,{**source["data"],"status":"posted","journal_id":journal["id"]},
                         "post",reason)

    def checked_gl(self, date_to):
        """Compare the retained voucher and its complete GL multiset before filtering."""
        accounts={x['data']['code']:x['data'] for x in self.rows('account')}
        journals={x['id']:x for x in self.rows('journal')};groups=defaultdict(list)
        lines=[]
        for candidate in self.rows('gl_entry'):
            candidate_data=candidate.get('data') or {}
            if (not isinstance(candidate_data.get('posting_date'),str)
                    or not candidate_data.get('posting_date')
                    or any(key not in candidate_data for key in ('debit','credit','account','journal_id'))):
                self._require_gl_entry_shape(candidate)
            if candidate_data['posting_date']<=date_to:
                lines.append(candidate)
        def signature(entry):
            from core.store import encoded
            return encoded({'account':entry['account'],'debit':money(decimal(entry['debit'])),
                'credit':money(decimal(entry['credit'])),'summary':entry['summary'],'dimensions':entry.get('dimensions',{})})
        for row in lines:
            self._require_gl_entry_shape(row)
            d=row['data'];journal=journals.get(d['journal_id'])
            if not journal or d['account'] not in accounts or d.get('status')!='posted':
                raise Conflict('总账分录缺少原凭证或科目，请保留记录并核对后再生成报表。')
            j=journal['data']
            if (any(d[k]!=j[k] for k in ('posting_date','source_id','source_kind','source_code'))
                    or d.get('source_version')!=j.get('source_version')
                    or d['journal_code']!=j['code']):
                raise Conflict('总账分录与原凭证的日期或业务来源不一致，请保留原记录并核对。')
            groups[journal['id']].append(d)
        for object_id,row in journals.items():
            d=row['data']
            self._require_journal_shape(row)
            if d['posting_date']>date_to:continue
            if d['status'] not in {'posted','reversed'} or balanced_entries(d['entries'])!=d['total']:
                raise Conflict('原会计凭证金额或状态不完整，请保留原记录并核对。')
            if any(x['account'] not in accounts for x in d['entries']):raise Conflict('原凭证科目已缺失，请先核对。')
            if Counter(signature(x) for x in d['entries'])!=Counter(signature(x) for x in groups[object_id]):
                raise Conflict('原凭证与总账明细未完整对应，请保留记录并核对缺失或重复分录。')
            source=self.get(d['source_id'])
            if source['kind']!=d['source_kind'] or source['data']['code']!=d['source_code']:
                raise Conflict('原凭证的业务来源不完整，请保留原单并核对。')
            if d.get('source_version') is not None and (
                    type(d['source_version']) is not int or d['source_version']<1
                    or d['source_version']>source['version']):
                raise Conflict('原凭证保存的业务来源版本无法确认，请保留原记录并核对。')
            if d['status']=='reversed':
                reversal=journals.get(d.get('reversed_by'))
                if not reversal or reversal['data'].get('reverses_id')!=object_id:
                    raise Conflict('原凭证缺少对应冲销凭证，请保留记录并核对。')
            if d.get('reverses_id'):
                original=journals.get(d['reverses_id'])
                if not original or original['data'].get('reversed_by')!=object_id:
                    raise Conflict('冲销凭证与原凭证未完整关联，请保留记录并核对。')
                prior=original['data']
                expected=Counter(signature({**x,'debit':x['credit'],'credit':x['debit'],'summary':'冲销：'+x['summary']}) for x in prior['entries'])
                if d['posting_date']<prior['posting_date'] or d['source_kind']!='erp_business_void_request' or Counter(signature(x) for x in d['entries'])!=expected:
                    raise Conflict('冲销凭证未按原凭证完整反向记账，请保留记录并核对。')
        return lines

    def trial_balance(self, date_from, date_to, *, validate_dates=True, filters=None):
        if validate_dates:
            date_from,date_to=day(date_from),day(date_to)
        if date_to < date_from:
            raise Conflict("结束日期不能早于开始日期。")
        accounts = {row["data"]["code"]:row["data"] for row in self.rows("account")}
        totals = defaultdict(lambda:{"opening":ZERO,"debit":ZERO,"credit":ZERO})
        lines = [];basis_sources=set();basis_journals=set()
        for row in self.checked_gl(date_to):
            data = row["data"]
            if filters and any((data.get("dimensions",{}).get(k) or {}).get("id") != v
                               for k,v in filters.items() if v):
                continue
            posting_date=data["posting_date"]
            if posting_date > date_to:
                continue
            basis_sources.add(data['source_id']);basis_journals.add(data['journal_id'])
            d,c=decimal(data["debit"]),decimal(data["credit"])
            item=totals[data["account"]]
            if posting_date < date_from:
                item["opening"] += d-c
            else:
                item["debit"] += d
                item["credit"] += c
                lines.append(row)
        result=[]
        for code in sorted(accounts):
            a,v=accounts[code],totals[code]
            result.append({"account":code,"name":a["name"],"category":a["category"],
                "opening":money(v["opening"]),"debit":money(v["debit"]),"credit":money(v["credit"]),
                "closing":money(v["opening"]+v["debit"]-v["credit"])})
        debit=sum((decimal(x["debit"]) for x in result),ZERO)
        credit=sum((decimal(x["credit"]) for x in result),ZERO)
        if debit != credit and not filters:
            raise Conflict("账务借贷汇总不平衡，请保留记录并联系财务核对。")
        return {"date_from":date_from,"date_to":date_to,"accounts":result,"entries":lines,
                'basis_source_ids':sorted(basis_sources),'basis_journal_ids':sorted(basis_journals),
                "debit":money(debit),"credit":money(credit),"currency":"CNY","balanced":debit==credit,
                "scope_note":"归属筛选展示所选范围；跨归属凭证在完整账套核对借贷平衡。" if filters else "完整账套范围"}

