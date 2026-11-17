"""First-party management statements from retained, checked ledger entries.

Category-based management views are not a statutory statement template. Bank
movements remain ledger registrations, not bank-origin reconciliation evidence.
"""
from collections import defaultdict
from decimal import Decimal

from core.store import Conflict
from .repository import PREFIX
from .upstream_rules import ZERO,decimal,money

CATEGORIES={'asset':'资产','liability':'负债','equity':'已记账权益','income':'收入','expense':'费用'}


class FinancialReports:
    def financial_statements(self,trial,filters=None):
        start,end=trial['date_from'],trial['date_to'];year_start=end[:4]+'-01-01'
        yearly=trial if start==year_start else self.trial_balance(year_start,end,filters=filters)
        flow_period=defaultdict(lambda:ZERO);flow_year=defaultdict(lambda:ZERO)
        for trial_data,flows in ((trial,flow_period),(yearly,flow_year)):
            for entry in trial_data['entries']:
                d=entry['data']
                if not self.profit_transfer(d):flows[d['account']]+=decimal(d['debit'])-decimal(d['credit'])
        accounts={x['data']['code']:x['data'] for x in self.rows('account')}
        balance_rows=[];profit_rows=[];totals={k:{'opening':ZERO,'closing':ZERO} for k in CATEGORIES}
        period={k:ZERO for k in ('income','expense')};year={k:ZERO for k in period}
        for row in trial['accounts']:
            code=row['account'];category=row['category']
            if category not in CATEGORIES:raise Conflict('科目类别尚未明确，请先由财务核对原科目后生成报表。')
            sign=-1 if category in {'liability','equity','income'} else 1
            opening=sign*decimal(row['opening'],signed=True);closing=sign*decimal(row['closing'],signed=True)
            totals[category]['opening']+=opening;totals[category]['closing']+=closing
            if category in {'asset','liability','equity'}:
                balance_rows.append({'account':code,'name':row['name'],'category':category,'category_label':CATEGORIES[category],
                    'opening':money(opening),'closing':money(closing)})
            else:
                current=sign*flow_period[code];annual=sign*flow_year[code]
                period[category]+=current;year[category]+=annual
                profit_rows.append({'account':code,'name':row['name'],'category':category,'category_label':CATEGORIES[category],
                    'period':money(current),'year_to_date':money(annual)})
        balance={}
        for at in ('opening','closing'):
            result=totals['income'][at]-totals['expense'][at]
            equity=totals['equity'][at]+result
            difference=totals['asset'][at]-totals['liability'][at]-equity
            if not filters and difference:raise Conflict('资产、负债与权益汇总仍有差额，请保留分录并核对科目类别。')
            balance[at]={'assets':money(totals['asset'][at]),'liabilities':money(totals['liability'][at]),
                'booked_equity':money(totals['equity'][at]),'untransferred_result':money(result),'equity':money(equity),
                'difference':money(difference),'balanced':difference==0}
        profits={'rows':profit_rows,'year_start':year_start}
        for key,group in (('period',period),('year_to_date',year)):
            profits[key]={'income':money(group['income']),'expense':money(group['expense']),'profit':money(group['income']-group['expense'])}
        return {'balance_sheet':{'rows':balance_rows,**balance},'profit_loss':profits,
            'bank':self.bank_movements(trial,accounts),'filtered':bool(filters),
            'basis':'按保留的完整原凭证及总账核对后统计，冲销在实际记账日期计入。负债和权益以贷方为正，累计折旧抵减资产；尚未转入权益科目的累计损益单列。',
            'scope_note':'当前为归属筛选范围，跨归属凭证可能产生差额，请回到完整账套核对。' if filters else '完整账套范围，资产减负债减权益应为零。',
            'profit_basis':'收入按贷方净发生额，费用按借方净发生额；利润为收入减费用。损益结转及其冲销单独列示，不抹去原营业收支。年度累计只统计截止日所在年度，不按开票或收付款日期替代入账日期。',
            'bank_basis':'银行账面收付逐笔列示，纯银行科目之间的凭证单列内部划转。此处为本平台登记金额，尚不能代替银行对账单核销。',
            'policy_note':'用于经营与财务核对；公司法定报表项目、税务申报及银行对账需另行配置和确认。'}

    def bank_movements(self,trial,accounts):
        banks={};details=[];groups=defaultdict(lambda:{'inflow':ZERO,'outflow':ZERO,'internal_inflow':ZERO,'internal_outflow':ZERO})
        for row in trial['accounts']:
            if accounts[row['account']]['purpose']!='bank':continue
            if row['category']!='asset':raise Conflict('银行科目类别不正确，请先核对原科目。')
            banks[row['account']]={'account':row['account'],'name':row['name'],'opening':row['opening'],
                'inflow':ZERO,'outflow':ZERO,'internal_inflow':ZERO,'internal_outflow':ZERO,'running':decimal(row['opening'],signed=True),'closing':row['closing']}
        journals={x['id']:x['data'] for x in self.rows('journal')};order={key:i for i,key in enumerate(journals)}
        lines=sorted(enumerate(trial['entries']),key=lambda pair:(pair[1]['data']['posting_date'],order[pair[1]['data']['journal_id']],pair[0]))
        from .reporting import LABELS
        for _,row in lines:
            d=row['data'];bank=banks.get(d['account'])
            if bank is None:continue
            journal=journals[d['journal_id']]
            internal=all(accounts[x['account']]['purpose']=='bank' for x in journal['entries'])
            incoming,outgoing=decimal(d['debit']),decimal(d['credit'])
            bank['inflow']+=incoming;bank['outflow']+=outgoing;bank['running']+=incoming-outgoing
            if internal:bank['internal_inflow']+=incoming;bank['internal_outflow']+=outgoing
            category='银行内部划转' if internal else LABELS.get(d['source_kind'].removeprefix(PREFIX),'其他银行记账')
            if journal.get('reverses_id'):category='冲销 · '+category
            group=groups[category];group['inflow']+=incoming;group['outflow']+=outgoing
            if internal:group['internal_inflow']+=incoming;group['internal_outflow']+=outgoing
            counter=sorted({x['account'] for x in journal['entries'] if x['account']!=d['account']})
            details.append({'id':row['id'],'account':d['account'],'account_name':bank['name'],'posting_date':d['posting_date'],
                'source_id':d['source_id'],'source_kind':d.get('source_kind'),'source_code':d['source_code'],'source_version':d.get('source_version'),
                'journal_id':d['journal_id'],'journal_code':d['journal_code'],
                'category':category,'summary':d['summary'],'internal_transfer':internal,
                'inflow':money(incoming),'outflow':money(outgoing),'balance':money(bank['running']),
                'counter_accounts':[code+' · '+accounts[code]['name'] for code in counter],'references':d.get('dimensions',{})})
        for bank in banks.values():
            if bank.pop('running')!=decimal(bank['closing'],signed=True):raise Conflict('银行逐笔余额与总账不一致，请保留原凭证并核对。')
            for key in ('inflow','outflow','internal_inflow','internal_outflow'):bank[key]=money(bank[key])
        return {'accounts':list(banks.values()),'movements':details,
            'groups':[{'category':key,**{k:money(v) for k,v in values.items()}} for key,values in sorted(groups.items())]}

    def financial_statement_sheets(self,snapshot):
        data=snapshot.get('financial_statements')
        if not data:return []
        b=data['balance_sheet'];p=data['profit_loss'];bank=data['bank']
        balance=[['类别','科目或项目','名称','期初金额','期末金额']]
        for x in b['rows']:balance.append([x['category_label'],x['account'],x['name'],Decimal(x['opening']),Decimal(x['closing'])])
        for key,label in (('assets','资产合计'),('liabilities','负债合计'),('booked_equity','已记账权益合计'),
                ('untransferred_result','尚未转入权益的累计损益'),('equity','权益含累计损益'),('difference','资产减负债减权益差额')):
            balance.append(['汇总',label,'',Decimal(b['opening'][key]),Decimal(b['closing'][key])])
        balance.extend([['说明',key,'',value,''] for key,value in (('计入依据',data['basis']),('范围',data['scope_note']),('报表用途',data['policy_note']))])
        profit=[['类别','科目或项目','名称','本期金额','截止日所在年度累计']]
        for x in p['rows']:profit.append([x['category_label'],x['account'],x['name'],Decimal(x['period']),Decimal(x['year_to_date'])])
        for key,label in (('income','收入合计'),('expense','费用合计'),('profit','利润')):
            profit.append(['汇总',label,'',Decimal(p['period'][key]),Decimal(p['year_to_date'][key])])
        profit.append(['说明','计入依据','',data['profit_basis'],'年度开始：'+p['year_start']])
        overview=[['银行科目','名称','期初余额','本期收入','本期支出','内部转入','内部转出','期末余额']]
        for x in bank['accounts']:overview.append([x['account'],x['name'],*[Decimal(x[k]) for k in ('opening','inflow','outflow','internal_inflow','internal_outflow','closing')]])
        overview.append(['说明',data['bank_basis'],'','','','','',''])
        movements=[['记账日期','银行科目','科目名称','来源类型','来源单号','来源版本','凭证号','类别','摘要','收入','支出','逐笔余额','对方科目','归属','原单ID','凭证ID']]
        for x in bank['movements']:movements.append([x['posting_date'],x['account'],x['account_name'],x.get('source_kind') or '历史缺来源类型',x['source_code'],x.get('source_version') or '历史缺来源版本',x['journal_code'],x['category'],x['summary'],
            *[Decimal(x[k]) for k in ('inflow','outflow','balance')],'、'.join(x['counter_accounts']),'、'.join(v['name'] for v in x['references'].values() if v),x['source_id'],x['journal_id']])
        groups=[['办理类别','本期收入','本期支出','其中内部转入','其中内部转出']]
        for x in bank['groups']:groups.append([x['category'],*[Decimal(x[k]) for k in ('inflow','outflow','internal_inflow','internal_outflow')]])
        return [('管理资产负债',balance),('管理收支利润',profit),('银行账面收付汇总',overview),('银行账面逐笔流水',movements),('银行收付办理分类',groups)]
