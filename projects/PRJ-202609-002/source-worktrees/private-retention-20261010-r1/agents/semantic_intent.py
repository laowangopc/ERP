"""Bounded natural-language intent routing for the four workbench agents.

The router is advisory only.  It never reads a business record, never emits
write arguments, and never creates a proposal.  The deterministic path is
always available; an optional same-host model may select only an allowlisted
read intent when the wording is not covered by the local aliases.
"""

from __future__ import annotations

import re


DOMAINS = ("finance", "legal", "people", "admin")

_READ_ALIASES = {
    "attention": ("提醒", "催办", "逾期", "到期", "主动跟进", "跟进队列"),
    "review_checks": ("待办", "下一步", "处理什么", "需要核对", "当前事项", "进度", "阻塞", "缺什么"),
}
_SUMMARY_ALIASES = {
    'admin.purchase_summary': ('采购进度','采购汇总','采购情况','采购卡点','采购阶段','采购结案','采购验收进度'),
    'finance.reimbursement_summary': ('报销进度', '报销汇总', '报销情况', '报销待付款', '未付款报销',
                                      '报销未付款', '报销付款情况', '报销结算'),
    'finance.funds_forecast': ('滚动资金计划','资金预测','资金缺口','未来资金','资金够不够','资金是否足够',
                               '现金流预测','余额预测','钱够不够','资金还能支撑','未来几个月资金'),
    "finance.account_summary": ("账户汇总", "账户登记", "银行账户", "对账进度",
                                "流水核对进度", "流水对账", "账户台账", "暂停账户"),
    "finance.receipt.search": ("票据", "发票", "收件箱", "待核", "待核票据", "票据归档"),
    "finance.receipt.adjustments": ("红冲", "红字", "作废票", "作废发票", "发票更正"),
    "finance.spending_metrics": ("经营指标", "费用趋势", "月度趋势", "支出趋势", "环比", "多月"),
    "finance.spending_analysis": ("预算", "费用分析", "现金流", "支出分析", "花了多少钱", "费用情况"),
    "people.time_summary": ("请假", "加班", "考勤", "假期", "重叠", "日期重叠", "人事汇总", "年度汇总", "假额"),
    "people.recruitment_summary": ("招聘进度", "招聘汇总", "招聘情况", "候选人进度", "候选人待办",
                                  "面试进度", "录用进度", "入职交接进度", "招聘逾期", "招聘跟进"),
    "people.payroll_summary": ("工资资料", "薪酬准备", "工资准备进度", "工资结算核对", "薪酬核对进度", "工资批次进度"),
    "legal.obligation_summary": ("履约汇总", "合同汇总", "义务汇总", "合同义务", "履约情况", "到期分层"),
}
_GENERIC_WORKFLOW_ALIASES = (
    "办理", "申请", "登记", "建立", "发起", "我要", "需要安排",
)
_SUMMARY_TOPICS = {
    'admin.purchase_summary': ('采购进度','采购进度'),
    'finance.reimbursement_summary': ('报销付款', '报销进度'),
    'finance.funds_forecast': ('滚动资金计划','资金预测'),
    'finance.account_summary': ('账户与流水', '账户汇总'),
    'finance.receipt.search': ('票据收件箱', '发票收件箱'),
    'finance.receipt.adjustments': ('红字与作废发票', '红字发票'),
    'finance.spending_metrics': ('经营指标与费用趋势', '经营指标'),
    'finance.spending_analysis': ('预算与费用分析', '费用分析'),
    'people.time_summary': ('请假与考勤', '请假情况'),
    'people.recruitment_summary': ('招聘进度', '招聘进度'),
    'people.payroll_summary': ('工资资料进度', '工资资料进度'),
    'legal.obligation_summary': ('合同履约', '履约汇总'),
}
# Remove only qualified invoice phrases, not another explicit inbox question.
# In "红冲发票和普通发票" the second invoice remains an independent topic.
_QUALIFIED_INVOICE = re.compile(
    r'(?:红冲|红字|作废)的?(?:发票|票据|票)|(?:发票|票据)的?(?:红冲|红字|作废|更正)')
_QUALIFIED_FORECAST=re.compile(r'现金流预测|多月(?:资金预测|资金计划|资金缺口)|滚动资金计划')
_DOMAIN_LABELS = {
    "finance": ("财务", "报销", "收付款", "收款", "付款", "预算", "费用", "票据", "发票"),
    "legal": ("法务", "合同", "履约", "续约", "争议", "用印", "盖章"),
    "people": ("人力", "员工", "入职", "离职", "请假", "加班", "招聘", "工资", "考勤", "转正"),
    "admin": ("行政", "办公", "采购", "报修", "资产", "会议", "证照", "租赁", "订阅", "用印"),
}
_DOMAIN_WORKFLOW_ALIASES = {
    "finance": ("报销", "收付款", "收款", "付款", "预算", "发票更正", "红冲", "作废"),
    "legal": ("合同", "履约", "续约", "争议", "用印", "盖章"),
    "people": ("入职", "离职", "请假", "加班", "招聘", "工资", "考勤", "转正"),
    "admin": ("采购", "报修", "会议", "资产", "证照", "租赁", "订阅", "用印"),
}

# Distinguish an owner's request from a query containing the same business noun.
# This is a local routing hint only: a template, subject and approval are still
# required. In particular, a summary alias must never outrank "申请请假".
_REQUEST_VERB = re.compile(r'申请|发起|新建|创建|新增|登记|办理|提交|准备|安排|作废|红冲|更正|撤销|取消|我要|我想|帮我')
_QUERY_VERB = re.compile(r'查|看|统计|汇总|检索|搜索|了解')
_NEGATED_REQUEST = re.compile(r'不要|不想|不需要|无需|不能|暂不|不再|不打算|不是要|别|勿')
_PAST_REQUEST = re.compile(r'已经?|此前|之前|上次|曾经')
_REQUEST_STATUS = re.compile(r'进度|状态|情况|结果|记录|汇总|统计')
_CHANGE_VERBS = {'作废', '红冲', '更正', '撤销', '取消'}
_REQUEST_EXTRA_TOPICS = {
    'finance': ('账户', '资金计划', '现金流预测'),
    'people': ('薪酬',),
    'legal': (),
    'admin': ('维修', '盘点', '耗材', '借阅', '文件'),
}
# A query prefix or suffix can be shared by coordinated nouns, e.g.
# "查询招聘和请假进度". Match complete nominal clauses, not a person's
# qualified leave record, and never use these hints to perform a write.
_NOMINAL_READ_TOPICS = {
    '招聘': 'people.recruitment_summary', '候选人': 'people.recruitment_summary',
    '面试': 'people.recruitment_summary', '录用': 'people.recruitment_summary',
    '工资': 'people.payroll_summary', '薪酬': 'people.payroll_summary',
}
_NOMINAL_QUERY = re.compile(
    r'(?:(?:请|帮我|我想|需要)*(?:查询|查看|看看|看|查|了解|统计|汇总)(?:一下)?)?'
    r'(招聘|候选人|面试|录用|工资|薪酬)(?:的?(?:进度|情况|状态|结果|记录|汇总|统计|待办))?')


def _nominal_read_hits(text: str, allowed: list[str]) -> list[str]:
    if not (_QUERY_VERB.search(text) or _REQUEST_STATUS.search(text)):
        return []
    hits = []
    for clause in re.split(r'以及|和|与|及|、|[，,；;。.!！？?\n]+', text):
        match = _NOMINAL_QUERY.fullmatch(clause)
        intent = _NOMINAL_READ_TOPICS[match[1]] if match else None
        if intent in allowed and intent not in hits:
            hits.append(intent)
    return hits


def _explicit_request(domain: str, text: str, allowed: list[str]) -> dict | None:
    topics = (*_DOMAIN_WORKFLOW_ALIASES[domain], *_REQUEST_EXTRA_TOPICS[domain])
    actions, reads, negated = [], [], False
    for clause in re.split(r'[，,；;。.!！？?\n]+|然后|再帮我|接着|并且|以及|和|与|及|、', text):
        requested = False
        for verb in _REQUEST_VERB.finditer(clause):
            matches = [(clause.find(topic, verb.end()), topic) for topic in topics
                       if clause.find(topic, verb.end()) >= 0]
            if not matches:
                continue
            index, topic = min(matches)
            prefix = clause[:verb.start()]
            if _NEGATED_REQUEST.search(prefix):
                negated = True
                continue
            if verb.group() in _CHANGE_VERBS and not re.search(r'我要|我想|帮我|请|需要|希望|打算', prefix):
                continue  # "作废发票" alone remains the existing relationship query.
            if (_PAST_REQUEST.search(prefix) or _QUERY_VERB.search(clause[:index])
                    or _REQUEST_STATUS.search(clause[index + len(topic):])):
                continue
            requested = True
        if requested:
            if clause not in actions:
                actions.append(clause)
        elif _QUERY_VERB.search(clause):
            for intent in _summary_hits(domain, clause, allowed):
                if intent not in reads:
                    reads.append(intent)
    if actions and reads:
        return {'request_kind': 'clarification', 'candidate_intents': [*reads, domain + '.workflow.start'],
                'clarification_options': [
                    *[{'intent': intent, 'question': _summary_topic(intent)[1]} for intent in reads],
                    {'intent': domain + '.workflow.start', 'question': actions[0]}],
                'message': '你同时提出了查询和办理，请先选择一项继续。'}
    if actions:
        return {'intent': domain + '.workflow.start', 'request_kind': 'workflow',
                'intent_label': '发起办理', 'confidence': 'medium', 'needs_clarification': True,
                'request_clauses': actions,
                'message': '请先选择适用流程，再核对材料和办理对象；尚未建立办理记录。'}
    if negated and not reads:
        return {'request_kind': 'clarification',
                'message': '当前没有发起办理。请说明要查询已有记录，还是选择流程准备办理。'}
    return None


def _normalise(question: str) -> str:
    return re.sub(r"\s+", "", question.casefold())


def _hit(text: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase.casefold() in text for phrase in phrases)


def recurring_question(question: str) -> bool:
    return _hit(_normalise(question), ('周期办理', '定期办理', '周期积压', '循环待办', '周期规则', '周期任务'))


def finance_account_question(question: str) -> bool:
    return _hit(_normalise(question), _SUMMARY_ALIASES['finance.account_summary'])


def recruitment_question(question: str) -> bool:
    return _hit(_normalise(question), _SUMMARY_ALIASES['people.recruitment_summary'])


def _summary_hits(domain: str, text: str, allowed: list[str]) -> list[str]:
    hits = [intent for intent, phrases in _SUMMARY_ALIASES.items()
            if intent in allowed and _hit(text, phrases)]
    hits.extend(intent for intent in _nominal_read_hits(text, allowed) if intent not in hits)
    if ('finance.reimbursement_summary' in allowed and 'finance.reimbursement_summary' not in hits
            and '报销' in text and re.search(r'哪些|查|看|统计|汇总|未付|没[有付]|尚未|未结清', text)):
        hits.append('finance.reimbursement_summary')
    if ('admin.purchase_summary' in allowed and 'admin.purchase_summary' not in hits
            and '采购' in text and re.search(r'哪些|查|看|统计|汇总|未结清|没[有结]|尚未|卡在|到哪',text)):
        hits.append('admin.purchase_summary')
    if ('finance.receipt.adjustments' in allowed and _QUALIFIED_INVOICE.search(text)
            and 'finance.receipt.adjustments' not in hits):
        hits.append('finance.receipt.adjustments')
    if ('finance.receipt.adjustments' in hits and 'finance.receipt.search' in hits
            and not _hit(_QUALIFIED_INVOICE.sub('', text), _SUMMARY_ALIASES['finance.receipt.search'])):
        hits.remove('finance.receipt.search')
    if 'finance.funds_forecast' in hits:
        other=_QUALIFIED_FORECAST.sub('',text)
        for intent in ('finance.spending_analysis','finance.spending_metrics'):
            if intent in hits and not _hit(other,_SUMMARY_ALIASES[intent]):hits.remove(intent)
    recurring = domain + '.recurring_summary'
    if recurring in allowed and recurring_question(text):
        hits.append(recurring)
    return hits


def _summary_topic(intent: str) -> tuple[str, str]:
    return _SUMMARY_TOPICS.get(intent, ('周期办理', '周期办理'))


def allowed_intents(domain: str, *, has_case: bool = False) -> list[str]:
    if domain not in DOMAINS:
        raise ValueError("助手不存在。")
    result = [domain + ".review_checks", domain + ".attention"]
    if domain == "finance":
        result.extend(("finance.receipt.search", "finance.receipt.adjustments",
                       "finance.spending_analysis", "finance.spending_metrics"))
        if not has_case:
            result.append('finance.reimbursement_summary')
            result.append('finance.account_summary')
            result.append('finance.funds_forecast')
    elif domain == "legal":
        result.append("legal.obligation_summary")
    elif domain == "people":
        result.append("people.time_summary")
        if not has_case:
            result.append('people.recruitment_summary')
            result.append('people.payroll_summary')
    elif domain == 'admin' and not has_case:
        result.append('admin.purchase_summary')
    if has_case:
        result.append(domain + ".workflow_status")
    else:
        result.append(domain + '.recurring_summary')
    result.append(domain + ".workflow.start")
    return result


def route_deterministic(domain: str, question: str, *, has_case: bool = False) -> dict:
    """Classify a question using bounded aliases and no external state."""
    if domain not in DOMAINS:
        raise ValueError("助手不存在。")
    text = _normalise(question)
    allowed = allowed_intents(domain, has_case=has_case)
    base = {
        "mode": "deterministic-intent-router",
        "intent": None,
        "confidence": "low",
        "needs_clarification": True,
        "requires_human_confirmation": True,
        "mutated": False,
        "allowed_intents": allowed,
        "data_boundary": "只分析问题文本和固定意图白名单；没有读取业务记录、原件或凭据，也没有建立办理记录。",
    }
    if not text:
        return {**base, "message": "请描述要查询或办理的事项。"}

    if not has_case:
        request = _explicit_request(domain, text, allowed)
        if request:
            return {**base, **request}

    summary_hits = _summary_hits(domain, text, allowed)
    if not has_case and len(summary_hits) > 1:
        topics = [_summary_topic(intent)[0] for intent in summary_hits]
        return {**base, 'intent_label': '请选择查询事项', 'candidate_intents': summary_hits,
                'clarification_options': [{'intent': intent, 'question': _summary_topic(intent)[1]}
                                          for intent in summary_hits],
                'message': '你同时提到了' + '和'.join(topics) + '，请先选择一项查询。',
                'data_boundary': '尚未查询记录，没有发送到云端或修改资料。'}
    if summary_hits:
        intent = summary_hits[0]
        return {**base, "intent": intent, "intent_label": _summary_topic(intent)[0] + '查询',
                "confidence": "high", "needs_clarification": False,
                "message": "已识别为只读汇总查询，结果仍需结合原记录人工核对。"}

    if _hit(text, _READ_ALIASES["attention"]):
        intent = domain + ".attention"
        return {**base, "intent": intent, "confidence": "high", "needs_clarification": False,
                "message": "已识别为提醒/跟进查询，只返回受限只读摘要。"}

    if has_case and _hit(text, _READ_ALIASES["review_checks"]):
        intent = domain + ".workflow_status"
        return {**base, "intent": intent, "confidence": "high", "needs_clarification": False,
                "message": "已识别为当前办理记录核对，只返回步骤、缺件和阻断提示。"}

    # Generic action words are not sufficient on their own.  A domain label
    # or a domain-specific matter is required before exposing a workflow
    # candidate; otherwise the caller gets a safe clarification response.
    domain_terms = _DOMAIN_LABELS[domain]
    matter_terms = _DOMAIN_WORKFLOW_ALIASES[domain]
    has_generic_action = _hit(text, _GENERIC_WORKFLOW_ALIASES)
    has_domain_label = _hit(text, domain_terms)
    has_specific_matter = _hit(text, matter_terms)
    if has_generic_action and not (has_domain_label or has_specific_matter):
        return {**base,
                "message": "已识别到办理意图，但缺少职能或事项类别；请说明财务、法务、人力还是行政，以及要办理的具体事项。"}

    if has_specific_matter or (has_generic_action and has_domain_label):
        intent = domain + ".workflow.start"
        return {**base, "intent": intent, "confidence": "medium", "needs_clarification": True,
                "message": "看起来像要发起办理，请先匹配并核对具体流程模板。"}

    if _hit(text, _READ_ALIASES["review_checks"]):
        intent = domain + ".review_checks"
        return {**base, "intent": intent, "confidence": "medium", "needs_clarification": False,
                "message": "已识别为本职能待办查询，只返回受限只读摘要。"}

    return {**base, "message": "暂时无法可靠判断意图，请补充要查询还是要发起办理，以及事项类别。"}


__all__ = ["DOMAINS", "allowed_intents", "route_deterministic"]
