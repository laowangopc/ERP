"""Immutable per-application exports, authorized against the current native object."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import Response
from pydantic import Field

from core.contracts import Input
from core.erp_attribution import token
from core.erp_attribution_documents import workbook, html_report, markdown_report
from core.erp_office import Kind
from core.erp_office_policy import actor_snapshot
from core.store import Conflict, Missing, encoded
from core.write_authority import protected_write

REPORT_KIND = 'erp_office_report'
MIMES = {'xlsx':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
         'html':'text/html; charset=utf-8','md':'text/markdown; charset=utf-8','json':'application/json'}
STATUSES = {'draft':'待核对','submitted':'待审批','approved':'已批准','returned':'已退回','closed':'已报销',
            'cancelled':'已取消','requested':'待核对或待审批','ordered':'已下单','receiving':'验收中',
            'received':'已结束验收','archived':'已归档'}
ACTIONS = {'submit':'提交审批','approve':'审批通过','return':'审批退回','edit':'修改申请','cancel':'取消申请',
    'review-budget':'核对报销预算',
    'settle':'登记资金归属','release':'解除资金归属','close':'登记已报销','reopen':'撤销原办理结果',
    'review-duplicates':'核对跨单重复','plan':'核对采购需求','quotes':'登记报价','select':'选择报价',
    'submit-review':'提交采购审批','return-review':'退回采购','withdraw-review':'撤回采购审批',
    'order':'登记下单','receive':'登记验收','post-stock':'登记库存','return_purchase':'登记退货',
    'correct-receipt':'更正验收','waive':'取消采购余量','finish':'结束验收','archive':'采购归档',
    'link':'关联依据','unlink':'解除依据','propose-order-change':'提出订单更正',
    'approve-order-change':'批准订单更正','record-order-change':'登记订单更正','withdraw-order-change':'撤回订单更正'}


class SaveReport(Input):
    key:str=Field(min_length=8,max_length=128)
    source_version:int=Field(ge=1,strict=True)
    source_fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    reason:str=Field(min_length=2,max_length=500)


def disclosed_claims(value):
    """Find actual related-claim disclosure in both new and older snapshots."""
    found=set()
    def visit(item):
        if isinstance(item,list):
            for child in item:visit(child)
        elif isinstance(item,dict):
            identifier=item.get('other_claim_id')
            if isinstance(identifier,str):
                other=item.get('other');has_facts=isinstance(other,dict) and bool(set(other)-{'notice'})
                has_code=isinstance(item.get('other_code'),str) and item['other_code']!='其他申请'
                amount=item.get('other_amount');has_amount=amount is not None and amount!='请由审批人核对'
                if item.get('other_can_open') is True or has_facts or has_code or has_amount or item.get('other_originals'):
                    found.add(identifier)
            for child in item.values():visit(child)
    visit(value)
    if len(found)>5000:raise Conflict('关联申请范围过大，请保留报告并分批核对。')
    return sorted(found)


def receipt_sheets(detail):
    receipts=[['原件','发票号码','开票日期','销售方','价税合计（元）','确认状态','读取版本','原件摘要','计入依据']]
    events=[['发票号码','处理过程','账号','时间','原因或结果','已核对页码']]
    actions={'upload':'上传原件','extract':'本机识别建议','edit':'人工修改','confirm':'人工确认'}
    for item in detail.get('receipt_observations',[]):
        fields=item['fields'];metadata=item['original']
        receipts.append([metadata['source_name'],fields.get('invoice_number') or '待核对',fields.get('issue_date') or '待核对',
            fields.get('issuer_name') or '待核对',Decimal(fields['total_fen'])/100 if fields.get('total_fen') is not None else '待核对',
            '已人工确认' if item['state']=='CONFIRMED' else '待重新核对',str(item['version']),metadata['sha256'],
            '仅为所关联原票观察快照；申请金额及跨单排除以费用明细和核对说明为准，不另加计金额'])
        for event in item.get('history',{}).get('items',[]):
            events.append([fields.get('invoice_number') or metadata['source_name'],actions.get(event['action'],'处理记录'),
                event['actor_identity']['display_name'],event['at'],event.get('error') or event.get('reason',''),
                '、'.join(map(str,event.get('reviewed_pages',[])))])
        if item.get('history',{}).get('next'):
            events.append([fields.get('invoice_number') or metadata['source_name'],'更早记录仍保留','','','报告保存最近 100 条处理记录，更早记录请在原票据页查询',''])
    return [('关联发票确认快照',receipts),('发票识别与核对过程',events)] if detail.get('receipt_observations') else []


def spreadsheet_sheets(detail):
    kind=detail['summary']['kind'];data=detail[kind]['data']
    history=data.get('history',[]) if kind=='reimbursement' else (data.get('procurement') or {}).get('history',[])
    rows=[['Excel 原件','原件摘要','工作表','原表行号','业务明细','追加或替换','原表对应值','核对后内容','人工修改字段','经办人','办理日期','当前明细依据','原因与计入依据']]
    excluded=[['Excel 原件','工作表','未选行或工作表','排除原因']]
    from core.office_spreadsheet import FIELDS
    from core.office_sheet_source import comparable
    key='key' if kind=='reimbursement' else 'line_id'
    current={line[key]:line for line in ((data.get('facts') or {}).get('lines',[]) if kind=='reimbursement' else (data.get('procurement') or {}).get('lines',[]))}
    for event in history:
        source=event.get('sheet_import')
        if not source:continue
        for item in source['rows']:
            accepted=item['accepted'];value=accepted.get('description') or accepted.get('category','')
            original='；'.join(FIELDS[kind].get(cell['field'],cell['field'])+'：'+str(cell['value'] if cell['value'] is not None else '空') for cell in item['source_cells'])
            accepted_text='；'.join(FIELDS[kind].get(key,key)+'：'+str(value if value is not None else '空') for key,value in accepted.items() if key in FIELDS[kind])
            rows.append([source['filename'],source['sha256'],source['sheet'],str(item['row']),value,
                '追加' if source['mode']=='append' else '替换',original,accepted_text,
                '、'.join(FIELDS[kind].get(name,name) for name in item['changed_fields']) or '与建议一致',
                (event.get('actor_identity') or {}).get('display_name') or event.get('actor',''),event['occurred_on'],
                '当前明细与本次核对值一致' if item['line_key'] in current and comparable(current[item['line_key']])==comparable(accepted) else '历史导入值，已由后续修改或替换，不能另计当前金额',
                event['note']+'；本行经人工选择，金额以原单明细和重复核对结果为准，不因导入另加计金额'+('；可能为合计行，需对照核对' if item['possible_total'] else '')])
        if source['unselected_rows']:excluded.append([source['filename'],source['sheet'],'、'.join(map(str,source['unselected_rows'])),'该次导入未选入；仅说明该次范围，当前金额仍以原单和后续核对为准'])
        for name in source['other_sheets']:excluded.append([source['filename'],name,'整张工作表','该次导入未选择此工作表；不代替其他导入或当前原单的计入结果'])
    return [('Excel 行级核对历史',rows),('Excel 未选范围与原因',excluded)] if len(rows)>1 else []


def duplicate_sheets(detail):
    check=detail.get('duplicate_check') or {};data=detail['reimbursement']['data']
    lines={line['key']:line for line in data['facts']['lines']}
    relations=[['本单明细','关联申请','来源核对分类','对应占用（元）','当前具名意见','核对依据与计入限制']]
    history=[['核对人','办理日期','本单明细','关联申请','结论','逐项依据','原记录范围']]
    names={'different_expense':'具名声明为不同真实费用','same_source_split':'同一来源合法拆分'}
    current=check.get('current_review') or {}
    key=lambda item:(item['line_key'],item['other_claim_id'],item['other_line_key'])
    decisions={key(item):item for item in current.get('decisions',[])}
    def amount(candidate):
        value=candidate.get('other_amount','待核对')
        try:return Decimal(value)
        except (ValueError,TypeError,ArithmeticError):return str(value)
    for candidate in check.get('candidates',[]):
        own=lines.get(candidate['line_key'],{});decision=decisions.get(key(candidate))
        relations.append([own.get('description') or candidate['line_key'],candidate.get('other_code') or '其他申请',
            '同一声明费用来源' if candidate['classification']=='same_source_split' else '共享依据形成疑似候选',amount(candidate),
            names.get(decision['conclusion'],'待核对') if decision else '待核对或旧意见已失效',
            (decision['reason']+'；' if decision else '')+'逐项核对不增加来源额度，不代替独立审批；原单与有效资金归属决定计入结果'])
    for event in data.get('history',[]):
        if event['action']!='review-duplicates':continue
        candidates={key(item):item for item in event.get('candidates',[])}
        for decision in event.get('decisions',[]):
            candidate=candidates.get(key(decision),{})
            history.append([(event.get('actor_identity') or {}).get('display_name') or event['actor'],event['occurred_on'],
                (lines.get(decision['line_key']) or {}).get('description') or decision['line_key'],
                candidate.get('other_code') or '其他申请',names.get(decision['conclusion'],'历史核对'),decision['reason'],
                '关联详情已按当前账号范围显示；原核对事实保留，不重复加计金额'])
    return [('跨单重复关系与当前依据',relations),('跨单具名核对历史',history)] if len(relations)>1 or len(history)>1 else []


def contract_grant_sheets(detail):
    rows=[['合同','对方','当次合同金额（元）','当前提供状态','当前资料范围','操作','提供人','时间','原因','历史资料范围']]
    for grant in detail.get('contract_grant_observations',[]):
        for event in grant['history']:
            source=event.get('source') or grant['source']
            rows.append([source['label'],source['party'],Decimal(source['total']),
                '已提供' if grant['status']=='active' else '已撤销','原文与原件' if grant['share_level']=='full_document' else '业务摘要',
                '提供' if event['action']=='publish' else '撤销',event['actor_identity']['display_name'],event['at'],event['reason'],
                '原文与原件' if event['share_level']=='full_document' else '业务摘要'])
    return [('合同提供与撤销记录',rows)] if len(rows)>1 else []


def procurement_sheets(detail):
    p=detail['purchase']['data'].get('procurement') or {}
    names={line['line_id']:line['description'] for line in p.get('lines',[])}
    who=lambda value:(value.get('actor_identity') or {}).get('display_name') or value.get('actor','')
    changes=[['变更编号','状态','采购项','调整后总订购量','后续单价（元）','调整交期','预计净验收金额（元）','提出人','审批人','批准依据','供应商结果','计入说明']]
    states={'proposed':'待审批','approved':'已批准待供应商确认','recorded':'已登记实际结果','withdrawn':'已撤回'}
    for change in p.get('order_changes',[]):
        for line_id,line in change['proposed_terms']['lines'].items():
            changes.append([change['reference'],states.get(change['status'],'待核对'),names.get(line_id,'原采购明细'),
                line['ordered_quantity'],Decimal(line['future_unit_price']),change['proposed_terms']['due'],
                Decimal(change['anticipated_net_value']),who(change['proposal']),who(change.get('approval') or {}),
                (change.get('approval') or {}).get('reference',''),(change.get('result') or {}).get('reference',''),
                '仅影响后续验收，旧批次金额保留' if change['status']=='recorded' else '尚未生效，不计入已发生金额'])
    receipts=[['验收编号','日期','采购项','实收数量','拒收数量','本批实收金额（元）','批次单价（元）','单价依据','经办人','说明']]
    refs={item['id']:item['reference'] for item in p.get('receipts',[])}
    for receipt in p.get('receipts',[]):
        for line in receipt['lines']:
            price=line.get('unit_price',(p.get('order') or {}).get('prices',{}).get(line['line_id']))
            receipts.append([receipt['reference'],receipt['occurred_on'],names.get(line['line_id'],'原采购明细'),
                line['accepted'],line['rejected'],Decimal(line['accepted_value']),Decimal(price) if price is not None else '原单待核对',
                '本批次已批准变更单价' if line.get('order_change_id') else '原订单单价',who(receipt),receipt.get('note','')])
    reversals=[['事项','凭据编号','日期','原验收编号','采购项','数量','经办人','原因','批准依据']]
    for field,label in [('returns','退货'),('receipt_corrections','验收更正')]:
        for record in p.get(field,[]):
            for line in record['lines']:
                reversals.append([label,record['reference'],record['occurred_on'],refs.get(record['receipt_id'],'原验收待核对'),
                    names.get(line['line_id'],'原采购明细'),line['quantity'],who(record),record.get('note',''),record.get('approval_reference','')])
    waivers=[['批准日期','采购项','取消数量','审批人','批准依据','原因']]
    for record in p.get('waivers',[]):
        for line in record['lines']:
            waivers.append([record['occurred_on'],names.get(line['line_id'],'原采购明细'),line['quantity'],
                            who(record),record['approval_reference'],record.get('note','')])
    assets=[['资产编号','名称','生成报告时状态','位置','序列号','当前登记来源验收','当前来源采购项']]
    asset_states={'available':'可用','loaned':'已领用','repair':'维修中','lost':'待核对','receipt_corrected':'原验收已更正',
                  'returned_to_supplier':'已退还供应商','disposed':'已处置'}
    for asset in detail.get('asset_observations',[]):
        assets.append([asset['code'],asset['title'],asset_states.get(asset['status'],'待核对'),asset.get('location',''),
                       asset.get('serial',''),refs.get(asset.get('source_receipt_id'),'原验收待核对'),
                       names.get(asset.get('source_line_id'),'原采购明细')])
    sources=[['来源类别','来源编号','对方','本单分配（元）','来源总额（元）','登记状态','当前计入或排除依据','登记人','登记日期','解除原因','关联时来源授权依据']]
    checks={item['id']:item for item in detail.get('reference_checks',[])}
    for link in p.get('references',[]):
        source=link['source'];check=checks.get(link['id'],{});removal=link.get('removal') or {}
        basis='已解除，仅保留历史，不计入当前分配' if link['status']!='active' else \
            '原占用仍保留，但来源待重新核对，不能直接作为有效结算依据：'+check['reason'] if check.get('reason') else \
            '当前关联占用原来源额度，仍以原单、金额上限和财务核对为准'
        authorization=link.get('source_authorization') or {}
        authority=('合同提供记录 '+authorization['grant_id']+' · 版本 '+str(authorization['grant_version'])+' · 发布 '+authorization['release_id']) if authorization.get('kind')=='contract-grant' else '本人票据来源' if authorization.get('kind')=='owned-receipt' else '历史原关联，未记录本次提供依据'
        sources.append(['发票' if source['kind']=='receipt' else '合同',source['label'],source['party'],Decimal(link['allocated_amount']),
            Decimal(source['total']),'有效关联' if link['status']=='active' else '已解除',basis,who(link),link['occurred_on'],
            removal.get('note','')+('；解除人：'+who(removal) if removal else ''),authority])
    return [('订单变更及计入依据',changes),('逐批验收与原单价',receipts),('退货与验收更正',reversals),
            ('已批准取消余量',waivers),('本申请当前资产',assets),('采购来源关联与排除',sources)]


def expense_budget_sheets(detail):
    if detail['summary']['kind']!='reimbursement':return []
    d=detail['reimbursement']['data'];current=detail.get('budget_commitment') or {}
    labels={'reserved':'已预留','released':'已释放','not_checked':'尚未核对'}
    rows=[['项目','本申请预算依据'],['当前状态',labels.get(current.get('status'),'尚未核对')],
        ['预算月份',current.get('month','尚未核对')],['原申请或核准预留',Decimal(current['amount']) if 'amount' in current else '尚未核对'],
        ['当前申请预留',Decimal(current['reserved']) if 'reserved' in current else '尚未核对'],
        ['费用来源当前预算占用',Decimal(current['accounting_total']) if 'accounting_total' in current else '尚未核对'],
        ['费用来源替换预留','是，金额不重复占用' if current.get('accounting_replaces_reservation') else '否'],
        ['归属','；'.join((x or {}).get('name','') for x in current.get('references',{}).values() if x) or '未分配'],
        ['需要重新核对','是' if current.get('needs_review') else '否'],
        ['口径','申请月份先预留，费用提交入账或入账后以其记账月份来源替换；退回仍有实际资金时保留占用；当前预算不是历史财务发生额']]
    history=[['办理事项','办理日期','预算核对时间','预算月份','原预留金额','原状态','实际资金净额','当时费用替换预留','预算来源单','读取版本','说明']]
    for event in d.get('history',[]):
        b=event.get('budget')
        if not b:continue
        history.append([ACTIONS.get(event['action'],'报销办理'),event['occurred_on'],b['checked_at'],b['month'],Decimal(b['amount']),
            labels.get(b['status'],'待核对'),Decimal(b['cash_floor']),'是' if b['accounting_replaces_reservation'] else '否',
            b['commitment_code'],b['version'],event['note']])
    return [('报销预算依据',rows),('报销预算处理历史',history)]


def sheets_for(detail, meta):
    summary=detail['summary'];kind=summary['kind'];row=detail[kind];data=row['data']
    notes=[['项目','内容'],['报告编号',meta['number']],['业务类型','报销申请' if kind=='reimbursement' else '采购申请'],
        ['原单编号',summary['code']],['原单名称',summary['title']],['状态',STATUSES.get(summary.get('display_status',summary['status']),'待核对')],
        ['申请金额',Decimal(summary['amount'])],['经办人',summary['owner']['display_name']],['生成时间（UTC）',meta['created_at']],
        ['生成人',meta['actor']['display_name']],['生成说明',meta['reason']],
        ['计入依据','本报告仅列本申请的原生金额和当前核对结果，不将采购、报销或付款重复相加。'],
        ['排除说明','其他申请、已取消金额或未核准费用不作为本申请已报销金额；以逐项核准及有效资金归属为准。']]
    if kind=='reimbursement':
        notes.extend([[label,Decimal(detail[key]) if detail.get(key) is not None else '待核对'] for key,label in [('requested','申请合计'),('approved','批准合计'),
            ('paid','已关联付款'),('refunded','已关联退款'),('net','净付款'),('remaining','批准未付金额')]])
        lines=[['费用项目','发生日期','商家','说明','申请金额','票据来源','无票说明']]
        for item in data['facts']['lines']:
            lines.append([item['category'],item['expense_on'],item['merchant'],item['description'],Decimal(item['amount']),
                          item.get('receipt_id') or item.get('source_reference') or '见随单原件',item.get('exception_reason','')])
        history=data.get('history',[])
        approvals=[*data.get('approval_history',[]),*([data['approval']] if data.get('approval') else [])]
    else:
        p=data.get('procurement') or {}
        lines=[['采购项目','规格','数量','单位','预计单价','类别']]
        categories={'asset':'资产','consumable':'耗材','service':'服务'}
        for item in p.get('lines',[]):
            lines.append([item['description'],item['specification'],item['quantity'],item['unit'],
                          Decimal(item['estimated_unit_price']),categories.get(item['category'],'待核对')])
        history=p.get('history',[])
        approvals=[*p.get('approval_history',[]),*([p['approval']] if p.get('approval') else [])]
        notes.extend([['当前审批提交',('有效' if detail.get('submission_current') else '待提交或需重新核对')
                      if summary['status'] in {'requested','approved'} else '下单前审批已保存，后续材料与更正见办理记录'],
                      ['采购财务状态','已核对' if p.get('financial_status')=='settled' else '待财务核对']])
    events=[['办理事项','经办账号','办理日期','记录时间','意见或原因']]
    for event in history:
        action='return_purchase' if kind=='purchase' and event['action']=='return' else event['action']
        events.append([ACTIONS.get(action,'办理记录'),(event.get('actor_identity') or {}).get('display_name') or event.get('actor',''),
                       event.get('occurred_on',''),event.get('at',''),event.get('note','')])
    approved=[['审批人','审批日期','批准金额或明细','意见或批准依据','当前保存的批准记录']]
    for item in approvals:
        labels={line['key']:line['category']+' · '+line['description'] for line in
                (item.get('facts') or data.get('facts') or {}).get('lines',[])}
        amounts='；'.join(labels.get(line['key'],'历史费用明细')+'：'+str(line['amount'])+('（'+line.get('reason','')+'）' if line.get('reason') else '') for line in item.get('amounts',[])) or item.get('amount','')
        approved.append([(item.get('actor_identity') or {}).get('display_name') or item.get('actor',''),
                         item.get('occurred_on',''),amounts,item.get('note') or item.get('reference',''),
                         '是' if item is data.get('approval') or item is (data.get('procurement') or {}).get('approval') else '历史记录'])
    checks=[['核对项目','结果']]
    if detail.get('problems'):
        checks.append(['批准记录的使用','存在待核对问题时，批准记录仅供追溯，不能直接作为付款或结案依据。'])
    for problem in detail.get('problems',[]):checks.append(['待处理',problem])
    for item in detail.get('reference_checks',[]):
        checks.append(['采购关联依据',item.get('reason') or ('需重新核对' if not item.get('current',True) else '见原单关联依据')])
    for candidate in (detail.get('duplicate_check') or {}).get('candidates',[]):
        checks.append(['跨单疑似重复',candidate.get('other_code') or '其他申请，需由审批人核对'])
    if data.get('office_reopened_pending_allocations'):
        checks.append(['更正后资金归属','旧付款归属尚未重新核对，不能重新提交或登记已报销。'])
    originals=[['文件名称','上传时间','上传说明','完整性']]
    for item in detail.get('originals',[]):
        originals.append([item.get('filename','原件'),item.get('at',''),item.get('reason',''),
                          item.get('error') or '已按原记录读取'])
    finance_rows=[['登记事项','经办人','日期','金额或净额（元）','说明与依据']]
    if kind=='reimbursement':
        for record in detail.get('settlements',[]):
            item=record['data']
            finance_rows.append(['付款归属' if item['direction']=='payment' else '退款归属',
                (item.get('actor_identity') or {}).get('display_name') or item.get('actor',''),
                item.get('occurred_on',''),Decimal(item['amount']),item.get('reference','')+' · '+item.get('note','')])
            if item.get('release'):
                changed=item['release']
                finance_rows.append(['解除原资金归属',(changed.get('actor_identity') or {}).get('display_name') or changed.get('actor',''),
                                     changed.get('occurred_on',''),Decimal(item['amount']),changed.get('note','')])
    else:
        p=data.get('procurement') or {}
        for item in [*p.get('reconciliation_history',[]),*([p['reconciliation']] if p.get('reconciliation') else [])]:
            finance_rows.append(['财务核对' if item.get('status')=='confirmed' else '历史财务核对',
                (item.get('actor_identity') or {}).get('display_name') or item.get('actor',''),item.get('occurred_on',''),
                Decimal(item['totals']['net_paid']) if (item.get('totals') or {}).get('net_paid') is not None else '待核对',item.get('note','')+
                ('；发票例外：'+item['invoice_exception'] if item.get('invoice_exception') else '')+
                ('；合同例外：'+item['contract_exception'] if item.get('contract_exception') else '')])
            if item.get('reopen'):
                changed=item['reopen']
                finance_rows.append(['重开财务核对',(changed.get('actor_identity') or {}).get('display_name') or changed.get('actor',''),
                                     changed.get('occurred_on',''),'不改变银行交易',changed.get('note','')])
        for item in (detail.get('finance') or {}).get('allocations',[]):
            finance_rows.append(['有效付款归属' if item['direction']=='payment' else '有效退款归属','见资金登记记录','',Decimal(item['amount']),item['reference']])
    return [('申请概况',notes),('费用或采购明细',lines),('审批记录',approved),('修改与办理记录',events),
            ('财务登记与核对',finance_rows),('核对与排除说明',checks),('原件目录',originals)]+(procurement_sheets(detail) if kind=='purchase' else duplicate_sheets(detail))+receipt_sheets(detail)+spreadsheet_sheets(detail)+contract_grant_sheets(detail)+expense_budget_sheets(detail)


class OfficeReports:
    def __init__(self, office):
        self.office=office;self.store=office.erp.store;auth=office.auth
        self.router=APIRouter(prefix='/api/erp/office',dependencies=[Depends(auth.read)])

        @self.router.post('/{kind}/{record_id}/reports')
        def save(kind:Kind,record_id:UUID,body:SaveReport,request:Request,identity=Depends(auth.write)):
            office.require()
            def operation(guard):
                # Same native lock as business writers. Snapshot is frozen before ERP persistence.
                source=office.native[kind].store.get(str(record_id))
                office.policy.read(source,identity)
                captured_roles=tuple(sorted(identity['roles']))
                def scoped_guard():
                    guard()
                    office.policy.read(source,identity)
                    if tuple(sorted(identity['roles']))!=captured_roles:
                        raise HTTPException(403,'账号权限已有变化，请重新核对后生成报告。')
                with self.store.connect() as db:
                    prior=db.execute('SELECT * FROM commands WHERE key=?',(body.key,)).fetchone()
                    if prior:
                        expected=sha256(encoded(['office.report',kind,str(record_id),body.model_dump(mode='json'),identity['username']]).encode()).hexdigest()
                        if prior['fingerprint']!=expected:raise Conflict('本次报告内容已改变，请重新生成。')
                        scoped_guard()
                        return self.scoped_present(json.loads(prior['result']),identity)
                if source['version']!=body.source_version or token(source)!=body.source_fingerprint:
                    raise Conflict('原单已有变化，请刷新核对后再生成报告。')
                snapshot=office.detail(kind,str(record_id),identity)
                if kind=='purchase':snapshot['asset_observations']=office.inventory.report_assets(str(record_id))
                if kind=='purchase' and getattr(office,'contracts',None):
                    snapshot['contract_grant_observations']=office.contracts.for_case(source,identity)
                    for grant in snapshot['contract_grant_observations']:
                        for event in grant['history']:event.pop('can_view',None)
                if getattr(office,'receipts',None):
                    snapshot['receipt_observations']=office.receipts.report_snapshots(snapshot,identity)
                snapshot.pop('permissions',None)
                meta={'id':str(uuid4()),'title':'报销与采购办理报告','created_at':datetime.now(timezone.utc).isoformat(),
                      'actor':actor_snapshot(identity),'reason':body.reason,'source_kind':kind,'source_id':str(record_id),
                      'source_version':source['version'],'source_fingerprint':token(source)}
                meta['number']='OFFICE-'+meta['created_at'][:10].replace('-','')+'-'+meta['id']
                meta['scope_claim_ids']=disclosed_claims(snapshot)
                sheets=sheets_for(snapshot,meta)
                files={'xlsx':workbook(sheets),'html':html_report(sheets,meta),'md':markdown_report(sheets,meta),
                       'json':(encoded({'meta':meta,'snapshot':snapshot})+'\n').encode('utf-8')}
                if len(encoded(snapshot).encode('utf-8'))>16*1024*1024 or sum(map(len,files.values()))>32*1024*1024:
                    raise Conflict('本单报告超过容量，请联系维护人员分包归档。')
                data={'meta':meta,'snapshot':snapshot,'files':{ext:{'content':base64.b64encode(raw).decode('ascii'),
                    'sha256':sha256(raw).hexdigest(),'size':len(raw),'name':source['data'].get('code',source['data'].get('facts',{}).get('code','申请'))+'-办理报告.'+ext}
                    for ext,raw in files.items()}}
                def persist(db):
                    db.execute('INSERT INTO records VALUES(?,?,?,?,NULL)',(meta['id'],REPORT_KIND,1,encoded(data)))
                    self.store.event(db,meta['id'],'created',1)
                    return self.store.get(meta['id'],db)
                saved=self.store.command(body.key,['office.report',kind,str(record_id),body.model_dump(mode='json'),identity['username']],persist,guard=scoped_guard)
                return self.scoped_present(saved,identity)
            return protected_write(auth,office.lock,request,identity,operation)

        @self.router.get('/{kind}/{record_id}/reports')
        def listing(kind:Kind,record_id:UUID,request:Request,identity=Depends(auth.read)):
            office.require()
            roles=tuple(sorted(identity['roles']))
            with office.lock:
                office.policy.read(office.native[kind].store.get(str(record_id)),identity)
                with self.store.connect() as db:
                    rows=db.execute("SELECT * FROM records WHERE kind=? AND json_extract(data,'$.meta.source_kind')=? AND json_extract(data,'$.meta.source_id')=? ORDER BY rowid DESC LIMIT 100",(REPORT_KIND,kind,str(record_id)))
                    result=[self.scoped_present(self.store.row(row),identity) for row in rows]
            office.read_guard(request,identity,roles)
            return result

        @self.router.get('/reports/{report_id}/{file_format}')
        def download(report_id:UUID,file_format:Literal['xlsx','html','md','json'],request:Request,identity=Depends(auth.read)):
            office.require()
            captured_roles=tuple(sorted(identity['roles']))
            with office.lock:
                row=self.store.get(str(report_id))
                if row['kind']!=REPORT_KIND:raise HTTPException(404,'未找到这份报告，请返回申请查看历史报告。')
                meta=row['data']['meta']
                source=office.native[meta['source_kind']].store.get(meta['source_id'])
                office.policy.read(source,identity)
                self.require_scope(row,identity)
                # A report can contain a reviewer's wider conflict snapshots. Never
                # disclose those immutable bytes to an owner with narrower rights.
                report_roles=set(meta['actor']['roles'])
                if report_roles & {'ADMIN','REVIEWER','OPERATOR'} and not set(identity['roles']) & {'ADMIN','REVIEWER','OPERATOR'}:
                    raise HTTPException(403,'本报告含审批资料，请由审批或财务登记人员下载，或生成本人范围的报告。')
                item=row['data']['files'][file_format]
                try:
                    raw=base64.b64decode(item['content'],validate=True)
                    if len(raw)!=item['size'] or sha256(raw).hexdigest()!=item['sha256']:raise ValueError()
                except (ValueError,TypeError,KeyError):
                    raise HTTPException(503,'历史报告校验未通过，已保留原文件，请联系维护人员。') from None
            auth.read(request);office.policy.principal(identity)
            office.policy.read(source,identity)
            with office.lock:self.require_scope(row,identity)
            if report_roles & {'ADMIN','REVIEWER','OPERATOR'} and not set(identity['roles']) & {'ADMIN','REVIEWER','OPERATOR'}:
                raise HTTPException(403,'账号权限已有变化，请重新生成本人范围的报告。')
            office.read_guard(request,identity,captured_roles)
            return Response(raw,media_type=MIMES[file_format],headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Content-Disposition':"attachment; filename*=UTF-8''"+quote(item['name'],safe=''),'X-Content-SHA256':item['sha256']})

    def require_scope(self,row,identity):
        snapshot=row['data'].get('snapshot')
        if not isinstance(snapshot,dict):raise HTTPException(403,'旧报告资料范围无法确认，请保留原文件并生成当前范围报告。')
        saved=row['data']['meta'].get('scope_claim_ids',[])
        if not isinstance(saved,list) or len(saved)>5000 or any(not isinstance(identifier,str) for identifier in saved):
            raise HTTPException(403,'旧报告资料范围无法确认，请保留原文件并生成当前范围报告。')
        identifiers=set(disclosed_claims(snapshot))|set(saved)
        with self.office.finance.store.connect() as db:
            for identifier in identifiers:
                try:other=self.office.finance.store.get(identifier,db)
                except Missing:raise HTTPException(403,'本报告含当前无法查看的关联申请，请生成当前范围报告。') from None
                if other['kind']!='reimbursement' or not self.office.policy.visible(other,identity):
                    raise HTTPException(403,'本报告含当前无法查看的关联申请，请生成当前范围报告。')

    def scoped_present(self,row,identity):
        result=self.present(row,identity)
        try:self.require_scope(row,identity)
        except HTTPException:result['can_download']=False
        return result

    @staticmethod
    def present(row,identity=None):
        meta=row['data']['meta']
        wide={'ADMIN','REVIEWER','OPERATOR'}
        downloadable=identity is None or not set(meta['actor']['roles']) & wide or bool(set(identity['roles']) & wide)
        return {'id':row['id'],'meta':deepcopy(meta),'can_download':downloadable,'files':{ext:{'name':item['name'],'size':item['size'],'sha256':item['sha256'],
                'url':'/api/erp/office/reports/'+row['id']+'/'+ext} for ext,item in row['data']['files'].items()}}
