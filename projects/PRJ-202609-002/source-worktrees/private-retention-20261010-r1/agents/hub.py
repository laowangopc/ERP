"""A provider-neutral assistant boundary with optional same-host advice.

Case guidance remains deterministic and read-only. The separately configured
local model only suggests a published SOP template; it does not receive case
records, produce business facts, or bypass the human approval path.
"""
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from core.contracts import Input
from core.store import Missing, store_exists
from core.finance_forecast_question import forecast_window
from core.reimbursement_summary import reimbursement_period
from core.purchase_summary import purchase_period
from agents.conversations import AgentConversations
from agents.knowledge import KnowledgeGateway
from agents.local_workflow_model import AdvisorUnavailable, LocalWorkflowModel
from agents.cloud_workflow_model import CloudWorkflowModel
from agents.workflow_intent import suggest as suggest_workflow_intent
from agents.semantic_intent import allowed_intents, route_deterministic
from agents.read_tools import ReadTools
from agents.workflow_guide import choose_focus


class AgentQuestion(Input):
    question: str = Field(min_length=2, max_length=2000)
    synthetic: Literal[True]
    record_id: str | None = Field(default=None, max_length=80)
    case_id: UUID | None = None
    focus: Literal['next', 'missing', 'blockers', 'progress', 'history'] | None = None
    allow_cloud: bool = Field(default=False, strict=True)


CATALOG = {
    "finance": {"name": "财务智能体", "purpose": "票据收件、核对、归档与月度交付", "writes": False},
    "legal": {"name": "法务智能体", "purpose": "合同事实核对、履约跟进与到期提醒", "writes": False},
    "people": {"name": "人力智能体", "purpose": "入离职清单、试用期与交接提醒", "writes": False},
    "admin": {"name": "行政智能体", "purpose": "申请、批准、办理、资产领用与归还", "writes": False},
}


class RealQuestion(AgentQuestion):
    synthetic: Literal[False]


class KnowledgeQuestion(Input):
    query: str = Field(min_length=2, max_length=300)
    allow_cloud: bool = Field(default=False, strict=True)


class WorkflowSuggestion(Input):
    question: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]
    allow_cloud: bool = Field(default=False, strict=True)


class RealWorkflowSuggestion(WorkflowSuggestion):
    synthetic: Literal[False]


class IntentQuestion(Input):
    question: str = Field(min_length=2, max_length=500)
    synthetic: Literal[True]
    case_id: UUID | None = None
    allow_cloud: bool = Field(default=False, strict=True)


class RealIntentQuestion(IntentQuestion):
    synthetic: Literal[False]


class ConversationStart(Input):
    case_id: UUID
    key: str = Field(min_length=8, max_length=128)
    synthetic: Literal[True]


class RealConversationStart(ConversationStart):
    synthetic: Literal[False]


class ConversationTurn(Input):
    version: int = Field(ge=1)
    key: str = Field(min_length=8, max_length=128)
    question: str = Field(min_length=2, max_length=2000)
    focus: Literal['next', 'missing', 'blockers', 'progress', 'history'] | None = None
    synthetic: Literal[True]


class RealConversationTurn(ConversationTurn):
    synthetic: Literal[False]


class AgentHub:
    def __init__(self, root, auth, legal, people, workflows, *, cashbook, mode="synthetic-only",
                 knowledge_url=None, knowledge_root=None, knowledge_transport=None,
                 local_model_origin=None, local_model_id=None, local_model_transport=None,
                 reminders=None, receipt_inbox=None, funds_forecast=None, model_gateway=None):
        self.root = root
        self.legal = legal
        self.people = people
        self.workflows = workflows
        self.read_tools = ReadTools(legal, people, cashbook, workflows, reminders, receipt_inbox, funds_forecast)
        self._conversations = {}
        self._conversation_lock = Lock()
        if bool(knowledge_url) != bool(knowledge_root):
            raise ValueError("knowledge source and service must be configured together")
        self.knowledge = (KnowledgeGateway(knowledge_url, knowledge_root, transport=knowledge_transport)
                          if knowledge_url else None)
        if bool(local_model_origin) != bool(local_model_id):
            raise ValueError("本机模型地址和模型编号需要一起配置。")
        self.local_model = (LocalWorkflowModel(local_model_origin, local_model_id,
                                              transport=local_model_transport)
                            if local_model_origin else None)
        if model_gateway and model_gateway.config.provider != 'disabled':
            if self.local_model is not None:
                raise ValueError('请选择本机或硅基流动模型通路，不能同时配置。')
            if model_gateway.usage_status()['controls_ready']:
                self.local_model = CloudWorkflowModel(model_gateway)
        self.router = APIRouter(prefix="/api/agents")
        QuestionBody = RealQuestion if mode == "production" else AgentQuestion
        SuggestionBody = RealWorkflowSuggestion if mode == "production" else WorkflowSuggestion
        IntentBody = RealIntentQuestion if mode == "production" else IntentQuestion
        StartBody = RealConversationStart if mode == "production" else ConversationStart
        TurnBody = RealConversationTurn if mode == "production" else ConversationTurn

        def conversations(domain: str) -> AgentConversations:
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            with self._conversation_lock:
                if domain not in self._conversations:
                    self._conversations[domain] = AgentConversations(
                        root, domain, self.workflows[domain], mode=mode)
                return self._conversations[domain]

        def existing_conversations(domain: str) -> AgentConversations:
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            database = Path(root) / domain / "agent-conversations" / (
                "records.sqlite3" if mode == "production" else "test.sqlite3")
            if domain not in self._conversations and not store_exists(database):
                raise Missing("没有找到这条对话，请重新选择。")
            return conversations(domain)

        def guarded_history(request, domain, operation):
            if domain not in CATALOG:
                raise HTTPException(404, '助手不存在。')
            identity = auth.read(request)
            sid, actor = request.state.sid, identity['username']
            def check():
                current = auth.write(request) if request.method == 'POST' else auth.read(request)
                if request.state.sid != sid or current['username'] != actor:
                    raise HTTPException(401, '登录状态已改变，请重新登录后再核对。')
            while True:
                check()
                with self.workflows[domain]._lock():
                    if auth.lock.acquire(blocking=False):
                        try:
                            check(); result = operation(); check(); return result
                        finally:
                            auth.lock.release()
                with auth.lock:
                    check()

        @self.router.get("", dependencies=[Depends(auth.read)])
        def catalog():
            return {"mode": "real-local" if mode == "production" else "synthetic-local", "agents": [{"id": key, **value} for key, value in CATALOG.items()]}

        @self.router.get("/knowledge/status", dependencies=[Depends(auth.read)])
        def knowledge_status():
            receipt_configured = self.read_tools.receipt_inbox is not None
            return {"configured": self.knowledge is not None,
                    "receipt_metadata_configured": receipt_configured,
                    "message": (
                        "可检索已核对原文件的公司知识页，并可按需查看票据元数据摘要。"
                        if self.knowledge and receipt_configured else
                        "可查看当前票据收件箱的元数据摘要；公司知识页尚未配置。"
                        if receipt_configured else
                        "可检索已核对原文件的公司知识页。"
                        if self.knowledge else
                        "公司知识检索尚未在这台主机配置。")}

        @self.router.get("/workflow-suggestion/status", dependencies=[Depends(auth.read)])
        def workflow_suggestion_status():
            return {"configured": self.local_model is not None,
                    "provider": 'siliconflow' if self._cloud_model() else 'local' if self.local_model else 'disabled',
                    "requires_request_consent": self._cloud_model(),
                    "allowed_cloud_domains": (list(self.local_model.gateway.config.cloud_domains) if self._cloud_model() else []),
                    "message": ("已配置硅基流动；勾选本次云端处理后才会发送，调用受统一台账和预算约束。" if self._cloud_model() else
                                "已配置中心主机本机模型；若服务暂不可用，请手动选择模板。"
                                if self.local_model else "本机流程匹配模型尚未配置，请手动选择模板。")}

        @self.router.get("/workflow-intent/status", dependencies=[Depends(auth.read)])
        def workflow_intent_status():
            return {"configured": True, "mode": "deterministic-local",
                    "message": "已启用本机规则匹配；结果仅供你核对，不会自动建立办理记录。"}

        @self.router.get("/intent/status", dependencies=[Depends(auth.read)])
        def intent_status():
            return {"configured": True, "model_fallback": self.local_model is not None,
                    "mode": ('deterministic-with-optional-siliconflow-model' if self._cloud_model() else 'deterministic-with-optional-local-model'),
                    "message": ("已启用四职能意图白名单；未明确或模型不可靠时要求补充说明。"
                                "模型只可选择白名单意图，不接收业务记录。")}

        @self.router.post("/{domain}/workflow-suggestion", dependencies=[Depends(auth.write)])
        def workflow_suggestion(domain: str, body: SuggestionBody):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            if not self.local_model:
                raise HTTPException(503, "本机流程匹配模型尚未配置，请手动选择模板。")
            if len(body.question.strip()) < 2:
                raise HTTPException(422, "请描述要办理的事项。")
            try:
                return self.local_model.suggest(domain, body.question.strip(), self.workflows[domain].templates(), allow_cloud=body.allow_cloud)
            except AdvisorUnavailable:
                raise HTTPException(503, "模型暂时无法给出可靠建议，请核对本次云端授权和运行状态，或手动选择模板。") from None

        @self.router.post("/{domain}/workflow-intent", dependencies=[Depends(auth.write)])
        def workflow_intent(domain: str, body: SuggestionBody):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            question = body.question.strip()
            if len(question) < 2:
                raise HTTPException(422, "请描述要办理的事项。")
            return suggest_workflow_intent(domain, question, self.workflows[domain].templates())

        @self.router.post("/{domain}/intent", dependencies=[Depends(auth.write)])
        def intent(domain: str, body: IntentBody):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            question = body.question.strip()
            if len(question) < 2:
                raise HTTPException(422, "请描述要查询或办理的事项。")
            deterministic = route_deterministic(domain, question, has_case=body.case_id is not None)
            if deterministic.get('request_kind') in {'workflow', 'clarification'}:
                # A model may help ambiguous wording, not turn an explicit
                # filing request into an unrelated ledger read.
                return {**deterministic, 'model_used': False}
            if deterministic.get('intent') == 'finance.funds_forecast':
                try:
                    window=forecast_window(question,self.read_tools.cashbook.today())
                except ValueError as error:
                    return {**deterministic,'confidence':'low','needs_clarification':True,'message':str(error),
                            'forecast_window':None,'model_used':False}
                return {**deterministic,'forecast_window':window,'model_used':False}
            # High-confidence local routes do not need a model round-trip.
            if deterministic["confidence"] == "high" or len(deterministic.get('candidate_intents', [])) > 1:
                return deterministic
            model_used = False
            if self._can_use_model(domain, body.allow_cloud):
                model_used = True
                try:
                    decision = self.local_model.classify_intent(
                        domain, question,
                        allowed_intents=allowed_intents(domain, has_case=body.case_id is not None),
                        has_case=body.case_id is not None, allow_cloud=body.allow_cloud)
                except AdvisorUnavailable:
                    decision = None
                if decision:
                    return {
                        **deterministic,
                        "mode": self._model_mode('local-model-intent-router'),
                        "intent": decision["intent"],
                        "confidence": decision["confidence"],
                        "needs_clarification": decision["needs_clarification"],
                        "model": self.local_model.model_id,
                        "message": "模型从白名单中给出意图建议，请继续核对具体事项和办理模板。",
                        "data_boundary": self._model_boundary("只向中心主机本机模型发送问题文本和意图白名单；没有发送业务记录、原件、凭据或写入参数。"),
                    }
            return {**deterministic, "model_used": model_used}

        @self.router.post("/knowledge/search", dependencies=[Depends(auth.write)])
        def knowledge_search(body: KnowledgeQuestion):
            query = body.query.strip()
            if len(query) < 2:
                raise HTTPException(422, "请至少输入两个字的制度或业务关键词。")
            receipt_requested = any(word in query for word in ("票据", "发票", "收件箱", "待核", "票据归档"))
            receipt_result = (self.read_tools.receipt_knowledge_search(query)
                              if receipt_requested and self.read_tools.receipt_inbox is not None else None)
            if not self.knowledge and receipt_result is None:
                raise HTTPException(503, "公司知识检索尚未配置，请联系管理员；不要按旧结果办理。")
            if self.knowledge:
                result = self.knowledge.search(query)
            else:
                result = {
                    "mode": "receipt-metadata-local-retrieval",
                    "results": [],
                    "skipped": 0,
                    "answer": "",
                    "data_boundary": "当前只返回票据元数据摘要；公司知识页尚未配置。",
                }
            if receipt_result is not None:
                result = dict(result)
                result["receipt_results"] = receipt_result.get("results", [])
                result["receipt_summary"] = receipt_result.get("receipt_summary", {})
                result["receipt_answer"] = receipt_result.get("answer", "")
                result["receipt_available"] = bool(receipt_result.get("available"))
                result["receipt_skipped"] = receipt_result.get("skipped", 0)
                result["data_boundary"] = (
                    result.get("data_boundary", "") + " " + receipt_result.get("data_boundary", "")
                ).strip()
            model_requested = False
            model_answer = None
            if self._can_use_model('admin', body.allow_cloud) and result["results"]:
                model_requested = True
                try:
                    model_answer = self.local_model.answer_knowledge(query, result["results"], allow_cloud=body.allow_cloud)
                except AdvisorUnavailable:
                    pass
            if model_answer:
                result = dict(result)
                result["mode"] = ('source-verified-siliconflow-model-answer' if self._cloud_model() else 'source-verified-local-model-answer')
                result["answer"] = model_answer["answer"]
                result["warnings"] = model_answer["warnings"]
                result["answer_citations"] = [
                    result["results"][index]["citation"]
                    for index in model_answer["citation_indexes"]
                ]
                result["model_summary"] = {
                    "confidence": model_answer["confidence"],
                    "citation_indexes": model_answer["citation_indexes"],
                }
            if model_requested:
                result["data_boundary"] = self._model_boundary(
                    "已核对原文件后，向中心主机上的模型服务发起受限摘录回答请求；"
                    "未发送原件、源文件哈希、凭据或写入参数。回答仍需结合原文和资料状态人工确认。"
                )
            if self.knowledge and not self.knowledge.still_current(result["results"]):
                raise HTTPException(409, "回答准备期间知识资料已变化或不可核验，请重新检索；不要按旧结果办理。")
            return result

        @self.router.get("/{domain}/workflow-cases", dependencies=[Depends(auth.read)])
        def workflow_cases(domain: str):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            return [{'id': row['id'], 'title': row['data']['title'],
                     'status': row['data']['status'], 'version': row['version']}
                    for row in self.workflows[domain].cases()]

        @self.router.get("/{domain}/conversations", dependencies=[Depends(auth.read)])
        def conversation_list(domain: str, case_id: UUID):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            self.workflows[domain].case(str(case_id))
            try:
                service = existing_conversations(domain)
            except Missing:
                return []
            return service.list(str(case_id))

        @self.router.post("/{domain}/conversations", dependencies=[Depends(auth.write)])
        def conversation_start(domain: str, body: StartBody):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            self.workflows[domain].case(str(body.case_id))
            return conversations(domain).start(str(body.case_id), body.key)

        @self.router.get("/{domain}/conversations/{conversation_id}", dependencies=[Depends(auth.read)])
        def conversation_get(domain: str, conversation_id: UUID, request: Request):
            return guarded_history(request, domain,
                lambda: existing_conversations(domain).get(str(conversation_id)))

        @self.router.post("/{domain}/conversations/{conversation_id}/turn-result", dependencies=[Depends(auth.write)])
        def conversation_turn_result(domain: str, conversation_id: UUID, body: TurnBody, request: Request):
            return guarded_history(request, domain, lambda: existing_conversations(domain).turn_result(
                str(conversation_id), body.version, body.key, body.question, body.focus,
                guard=lambda: auth.write(request)))

        @self.router.post("/{domain}/conversations/{conversation_id}/turns", dependencies=[Depends(auth.write)])
        def conversation_turn(domain: str, conversation_id: UUID, body: TurnBody, request: Request):
            return guarded_history(request, domain, lambda: existing_conversations(domain).answer(
                str(conversation_id), body.version, body.key, body.question, body.focus,
                guard=lambda: auth.write(request)))

        @self.router.post("/{domain}/ask", dependencies=[Depends(auth.write)])
        def ask(domain: str, body: QuestionBody, request: Request):
            if domain not in CATALOG:
                raise HTTPException(404, "助手不存在。")
            if body.case_id and body.record_id:
                raise HTTPException(422, "请只选择一条办理记录。")
            if choose_focus(body.question, body.focus) == 'history':
                if not body.case_id:
                    return {'run_id': str(uuid4()), 'agent': domain, 'question': body.question,
                            'mode': 'clarification-local', 'focus': 'history', 'model': None, 'model_used': False,
                            'answer': '请先选择一条具体办理记录，再核对它保存的历史依据。',
                            'evidence': [], 'next_steps': ['选择需要核对的办理记录'],
                            'mutated': False, 'requires_human_confirmation': True,
                            'data_boundary': '没有读取未选中的记录，也没有调用模型或修改资料。'}
                def history_reply():
                    tool = self.read_tools.workflow_status(domain, str(body.case_id), body.question, 'history')
                    return {'run_id': str(uuid4()), 'agent': domain, 'question': body.question,
                            'mode': 'workflow-history-local', 'model': None, 'model_used': False,
                            **tool['guidance'], 'tool_call': {'name': tool['tool'], 'mutated': False}}
                return guarded_history(request, domain, history_reply)
            if body.case_id:
                # Reject a missing or other-domain case before asking a model to
                # classify the question. The actual tool rereads it afterwards.
                self.workflows[domain].case(str(body.case_id))
            # Preview and no-record execution share one deterministic decision.
            # Known independent topics must be chosen by the owner, not a model.
            routed = (route_deterministic(domain, body.question)
                      if not body.case_id and not body.record_id else {})
            if routed.get('request_kind') == 'workflow':
                advice = suggest_workflow_intent(domain, body.question, self.workflows[domain].templates())
                if len(routed.get('request_clauses', [])) > 1:
                    advice = {**advice, 'match': None, 'needs_clarification': True,
                              'message': '你提到了多项办理事项，请先选择一个适用流程。'}
                return {'run_id': str(uuid4()), 'agent': domain, 'question': body.question,
                        'mode': 'workflow-request-local', 'intent': domain + '.workflow.start',
                        'request_kind': 'workflow', 'intent_label': '发起办理',
                        'answer': advice['message'], 'workflow_suggestion': advice,
                        'needs_clarification': True, 'evidence': [], 'tool_call': None,
                        'model': None, 'model_used': False, 'model_summary': None, 'warnings': [],
                        'next_steps': ['选择并核对适用流程、办理对象和所需材料',
                                       '由你生成待确认建议，再明确确认是否建立办理记录'],
                        'mutated': False, 'proposed': False, 'requires_human_confirmation': True,
                        'data_boundary': '只核对本职能已启用流程的说明和材料要求；没有查询业务台账、调用模型或建立办理记录。'}
            if routed.get('request_kind') == 'clarification' or len(routed.get('candidate_intents', [])) > 1:
                options = routed.get('clarification_options', [])
                return {'run_id': str(uuid4()), 'agent': domain, 'question': body.question,
                        'mode': 'clarification-local', 'intent': None, 'model': None, 'model_used': False,
                        'request_kind': routed.get('request_kind', 'query'),
                        'answer': routed['message'], 'needs_clarification': True,
                        'candidate_intents': routed.get('candidate_intents', []),
                        'clarification_options': options,
                        'evidence': [], 'tool_call': None, 'mutated': False,
                        'requires_human_confirmation': True, 'model_summary': None, 'warnings': [],
                        'next_steps': ([option['question'] for option in options]
                                       if routed.get('request_kind') == 'clarification' else
                                       ['查询' + option['question'] for option in options]) or
                                      ['请补充要查询还是要办理，以及具体事项类别'],
                        'data_boundary': routed['data_boundary']}
            summary_intent = routed.get('intent')
            if summary_intent == 'admin.purchase_summary':
                with auth.lock:
                    auth.write(request)
                    if body.record_id:
                        raise HTTPException(422,'采购进度汇总不接受单笔记录选择，请清空选择后查询汇总，或打开采购原记录。')
                    if request.query_params:
                        raise HTTPException(403,'采购摘要不接受额外选择参数，请在问题中写明月份。')
                    result=self._purchase_reply(body.question)
                    auth.write(request)
                    return result
            if summary_intent == 'finance.reimbursement_summary':
                with auth.lock:
                    auth.write(request)
                    result = self._reimbursement_reply(body.question)
                    auth.write(request)
                    return result
            if summary_intent == domain + '.recurring_summary':
                return self._recurring_reply(domain, body.question)
            if summary_intent == 'finance.account_summary':
                return self._finance_accounts_reply(body.question)
            if summary_intent == 'finance.funds_forecast':
                with auth.lock:
                    auth.write(request)
                    result=self._funds_forecast_reply(body.question)
                    auth.write(request)
                    return result
            if summary_intent == 'people.recruitment_summary':
                with auth.lock:
                    auth.write(request)
                    result=self._recruitment_reply(body.question)
                    auth.write(request)
                    return result
            if summary_intent == 'people.payroll_summary':
                with auth.lock:
                    auth.write(request)
                    result = self._payroll_reply(body.question)
                    auth.write(request)
                    return result
            model_consulted = False
            plan = None
            attention_requested = any(word in body.question for word in ("主动提醒", "提醒原因", "提醒", "催办"))
            materials_requested = (domain == 'people' and not body.case_id and not attention_requested and
                                   any(word in body.question for word in ('员工材料', '材料清单', '缺件', '补收', '补件')))
            adjustment_requested = summary_intent == 'finance.receipt.adjustments'
            receipt_requested = summary_intent == 'finance.receipt.search'
            metrics_requested = summary_intent == 'finance.spending_metrics'
            analysis_requested = summary_intent == 'finance.spending_analysis'
            time_summary_requested = not materials_requested and summary_intent == 'people.time_summary'
            legal_summary_requested = summary_intent == 'legal.obligation_summary'
            if (self._can_use_model(domain, body.allow_cloud) and not body.focus and not body.record_id and
                    not attention_requested and not receipt_requested and not analysis_requested and not metrics_requested and not time_summary_requested
                    and not legal_summary_requested and not adjustment_requested and not materials_requested
                    and len(body.question) <= 500):
                model_consulted = True
                try:
                    plan = self.local_model.plan_read_tool(
                        domain, body.question, has_case=body.case_id is not None, allow_cloud=body.allow_cloud)
                except AdvisorUnavailable:
                    pass

            def boundary(summary_requested=False):
                if model_consulted and summary_requested:
                    text = ("已向中心主机上的模型服务发起本职能受限的只读摘要请求；"
                            "未发送原件、凭据、内部标识或写入参数。请勿在问题中填写密码或粘贴完整原件。")
                elif model_consulted:
                    text = ("提问已发送至中心主机上的模型服务；台账摘要和原件没有发送。"
                            "请勿在问题中填写密码或粘贴完整原件。")
                else:
                    text = "已按当前记录核对；没有发送到云端，也没有修改资料。"
                if domain == "finance" and not body.case_id:
                    text += " 这里只读取往来、报销、月度交接、采购财务待办、当月费用分析、近期经营指标、受限票据收件箱和红字/作废关系摘要；票据原件仍需在独立票据工作台核对。"
                return self._model_boundary(text) if model_consulted else text

            if body.case_id:
                focus = body.focus or (plan["focus"] if plan and plan["tool"] == domain + ".workflow_status" else None)
                tool = self.read_tools.workflow_status(domain, str(body.case_id), body.question, focus)
                selected = bool(plan and plan["tool"] == tool["tool"])
                model_answer = None
                summary_requested = False
                # A user-selected focus is already a safe tool choice, so it
                # may receive the same bounded answer synthesis without a
                # separate model classification round.  The case itself is
                # still reread deterministically before this call.
                answer_candidate = selected or body.focus is not None
                if answer_candidate and self._can_use_model(domain, body.allow_cloud) and len(body.question) <= 500:
                    model_consulted = True
                    context, evidence_count = self._bounded_model_context(tool)
                    summary_requested = True
                    try:
                        model_answer = self.local_model.answer_read_tool(
                            domain, body.question, context=context, evidence_count=evidence_count, allow_cloud=body.allow_cloud)
                    except AdvisorUnavailable:
                        pass
                guidance = dict(tool["guidance"])
                if model_answer:
                    guidance["answer"] = model_answer["answer"]
                    guidance["next_steps"] = model_answer["next_steps"]
                    guidance["warnings"] = model_answer["warnings"]
                return {"run_id": str(uuid4()), "agent": domain,
                        "mode": (self._model_mode('local-model-read-answer') if model_answer else
                                 self._model_mode('local-model-read-tool') if selected else 'workflow-guided-local'),
                        "model": self.local_model.model_id if self.local_model and (selected or model_answer) else None,
                        "question": body.question, **guidance,
                        "tool_call": {"name": tool["tool"], "mutated": False},
                        "model_summary": ({"confidence": model_answer["confidence"],
                                           "evidence_indexes": model_answer["evidence_indexes"]}
                                          if model_answer else None),
                        "data_boundary": boundary(summary_requested)}
            # Explicit reminder and spending-analysis questions are safe,
            # deterministic tool choices; neither depends on model availability.
            if not body.record_id and plan and plan['tool'] == domain+'.recurring_summary':
                return self._recurring_reply(domain, body.question, model_selected=True)
            if domain == 'finance' and not body.record_id and plan and plan['tool'] == 'finance.account_summary':
                return self._finance_accounts_reply(body.question, model_selected=True)
            if domain == 'finance' and not body.record_id and plan and plan['tool'] == 'finance.funds_forecast':
                with auth.lock:
                    auth.write(request)
                    result=self._funds_forecast_reply(body.question,model_selected=True)
                    auth.write(request)
                    return result
            if domain == 'people' and not body.record_id and plan and plan['tool'] == 'people.recruitment_summary':
                with auth.lock:
                    auth.write(request)
                    result=self._recruitment_reply(body.question, model_selected=True)
                    auth.write(request)
                    return result
            if domain == 'people' and not body.record_id and plan and plan['tool'] == 'people.payroll_summary':
                with auth.lock:
                    auth.write(request)
                    result = self._payroll_reply(body.question, model_selected=True)
                    auth.write(request)
                    return result
            if domain == 'admin' and not body.record_id and plan and plan['tool'] == 'admin.purchase_summary':
                with auth.lock:
                    auth.write(request)
                    result=self._purchase_reply(body.question,model_selected=True)
                    auth.write(request)
                    return result
            attention_selected = attention_requested or bool(plan and plan["tool"] == domain + ".attention")
            adjustment_selected = (domain == "finance" and not body.record_id and not body.case_id and
                                   (adjustment_requested or bool(plan and plan["tool"] == "finance.receipt.adjustments")))
            receipt_selected = (domain == "finance" and not adjustment_selected and not body.record_id and not body.case_id and
                                (receipt_requested or bool(plan and plan["tool"] == "finance.receipt.search")))
            metrics_selected = (domain == "finance" and not adjustment_selected and not receipt_selected and
                                 not body.record_id and not body.case_id and
                                 (metrics_requested or bool(plan and plan["tool"] == "finance.spending_metrics")))
            analysis_selected = (domain == "finance" and not adjustment_selected and not receipt_selected and
                                 not metrics_selected and
                                 not body.record_id and not body.case_id and
                                 (analysis_requested or bool(plan and plan["tool"] == "finance.spending_analysis")))
            time_summary_selected = (domain == "people" and not body.record_id and not body.case_id and
                                     (time_summary_requested or bool(plan and plan["tool"] == "people.time_summary")))
            legal_summary_selected = (domain == "legal" and not body.record_id and not body.case_id and
                                      (legal_summary_requested or bool(plan and plan["tool"] == "legal.obligation_summary")))
            if adjustment_selected:
                tool = self.read_tools.receipt_adjustments()
                checks = [*tool.get("items", [])[:50]]
            elif receipt_selected:
                tool = self.read_tools.receipt_search()
                checks = [*tool.get("items", [])[:50]]
            elif metrics_selected:
                tool = self.read_tools.spending_metrics()
                checks = [*tool.get("rows", [])[:6]]
            elif analysis_selected:
                tool = self.read_tools.spending_analysis()
                checks = [*tool.get("breakdown", [])[:5]]
                if not checks:
                    checks = [*tool.get("issues", [])[:5]]
            elif time_summary_selected:
                tool = self.read_tools.time_summary()
                checks = [*tool.get("items", [])[:50]]
            elif legal_summary_selected:
                tool = self.read_tools.legal_obligation_summary()
                checks = [*tool.get("items", [])[:50]]
            else:
                if domain == 'admin':
                    with auth.lock:
                        auth.write(request)
                        tool = self.read_tools.attention(domain) if attention_selected else self.read_tools.checks(domain)
                        auth.write(request)
                else:
                    tool = self.read_tools.attention(domain) if attention_selected else self.read_tools.checks(domain)
                checks = tool["items"]
            # A high-confidence local model choice is itself an explicit
            # selection of this read-only tool.  Do not discard its
            # deterministic items merely because the user's wording did not
            # contain one of the short local keyword hints below.
            model_tool_selected = bool(plan and plan["tool"] == tool["tool"])
            if materials_requested:
                checks = [item for item in checks if item.get('source') == 'employee_materials']
            if body.record_id and not analysis_selected:
                checks = [item for item in checks if item.get("id") == body.record_id]
                if materials_requested:
                    # Verify the native employee even when its current stage has no missing item.
                    self.people.employment.employee(body.record_id)
                elif not checks:
                    raise HTTPException(404, "没有找到这条记录的待办，请打开事项查看详情。")
            if domain == 'admin' and tool.get('available') is False:
                answer = tool['message']
                next_steps = ['打开耗材库存，检查原记录与依据', '恢复读取后重新查询，暂不认定事项已办完']
            elif materials_requested:
                answer = ('当前办理阶段还需要核对：'+'；'.join(item['message'] for item in checks[:5]) if checks else
                          '当前办理阶段未发现材料缺件；其他阶段请打开员工材料清单逐项核对。')
                next_steps = ['打开员工材料与档案', '按清单核对缺件、适用条件、负责人和约定日期', '由你确认补件或已批准的不补收依据']
            elif adjustment_selected:
                summary = tool.get("summary") or {}
                if tool.get("available"):
                    total = summary.get("total_count", 0)
                    stale = summary.get("stale_count", 0)
                    answer = (f"当前登记了 {total} 条红字/作废发票关系，其中 {stale} 条关联依据已变化；"
                              "请在独立票据工作台逐张对照原票、调整票和相关凭据。")
                    next_steps = ["打开独立票据工作台", "逐张核对原票与红字/作废票", "确认关联依据是否仍与当前版本一致"]
                    warnings = [tool.get("data_boundary", "关系摘要不代表税务或会计结论。")]
                else:
                    answer = tool.get("message", "红字/作废关系暂不可读取，请打开独立票据工作台核对。")
                    next_steps = ["打开独立票据工作台", "确认关系摘要服务状态", "不要按摘要缺失推断没有红字或作废票"]
                    warnings = [tool.get("data_boundary", "关系摘要不可用不代表没有红字或作废票。")]
            elif receipt_selected:
                summary = tool.get("summary") or {}
                if tool.get("available"):
                    pending = summary.get("pending_count", 0)
                    returned = summary.get("returned_count", 0)
                    answer = (f"票据收件箱当前有 {pending} 张待人工核对票据，已返回 {returned} 条受限摘要；"
                              "请在独立票据工作台逐张对照原件。")
                    next_steps = ["打开独立票据工作台", "逐张核对原件、金额、日期和分类", "确认后再办理归档"]
                    warnings = [tool.get("data_boundary", "票据摘要不是已确认记账或税务结论。")]
                else:
                    answer = tool.get("message", "票据收件箱暂不可读取，请打开独立票据工作台核对。")
                    next_steps = ["打开独立票据工作台", "确认收件箱和服务状态", "不要按缺少摘要推断没有票据"]
                    warnings = [tool.get("data_boundary", "收件箱未返回不代表没有票据。")]
            elif metrics_selected:
                answer, next_steps, warnings = self._spending_metrics_summary(tool)
            elif analysis_selected:
                answer, next_steps, warnings = self._spending_summary(tool)
            elif time_summary_selected:
                answer, next_steps, warnings = self._time_summary(tool)
            elif legal_summary_selected:
                answer, next_steps, warnings = self._legal_summary(tool)
            elif (not body.record_id and not attention_selected and not model_tool_selected
                    and not adjustment_selected
                    and not legal_summary_selected
                    and not any(word in body.question for word in ('待办', '跟进', '处理什么', '最需要'))):
                answer = "请先选择一条具体的流程办理记录，我才能按这件事核对材料、受阻原因和下一步。"
                next_steps = ["选择一条办理记录", "选择要核对的问题"]
                checks = []
            elif checks and attention_selected:
                answer = "以下是已经触发的主动跟进提醒，请打开原办理记录人工核对：" + "；".join(
                    (item.get("case_title", "") + "：" + item.get("title", "")).strip("：")
                    for item in checks[:5])
                next_steps = ["打开对应办理记录", "核对触发原因、事实、日期和金额", "由你确认后再执行办理动作"]
            elif checks:
                answer = "先处理以下待跟进事项，再进行人工确认：" + "；".join(item["message"] for item in checks[:5])
                next_steps = ["打开对应事项查看原始资料", "核对事实、日期和金额", "由你确认后再执行办理动作"]
            else:
                answer = ("当前没有已经触发的主动提醒；已有记录可在对应职能页面查看。"
                          if attention_selected else
                          "当前已接入的财务往来、报销和月度交接，以及采购财务没有待跟进事项；票据请在独立票据工作台核对。"
                          if domain == "finance" else "当前没有发现需要跟进的事项；已有记录可在对应职能页面查看。")
                next_steps = (["查看提醒所属的办理记录", "如需处理新事项，先完成事实核对", "由你确认后再执行办理动作"]
                              if attention_selected else
                              ["查看或新增事项", "完成字段核对", "由你确认后再执行办理动作"])
            selected = (adjustment_selected or receipt_selected or metrics_selected or analysis_selected or time_summary_selected or legal_summary_selected or
                        attention_selected or model_tool_selected)
            model_answer = None
            summary_requested = False
            # A specifically selected ledger item is already bound by the
            # server-side record_id filter; it can use answer synthesis
            # directly, without letting the model choose another record.
            answer_candidate = (not adjustment_selected and not receipt_selected and not metrics_selected and not analysis_selected and not time_summary_selected
                                and not legal_summary_selected
                                and (selected or body.record_id is not None))
            if answer_candidate and tool.get('available', True) and self._can_use_model(domain, body.allow_cloud) and len(body.question) <= 500 and not materials_requested:
                model_consulted = True
                model_tool = dict(tool)
                model_tool["items"] = checks
                context, evidence_count = self._bounded_model_context(model_tool)
                summary_requested = True
                try:
                    model_answer = self.local_model.answer_read_tool(
                        domain, body.question, context=context, evidence_count=evidence_count, allow_cloud=body.allow_cloud)
                except AdvisorUnavailable:
                    pass
            if model_answer:
                answer = model_answer["answer"]
                next_steps = model_answer["next_steps"]
                warnings = model_answer["warnings"]
            elif not adjustment_selected and not analysis_selected and not metrics_selected and not receipt_selected and not time_summary_selected and not legal_summary_selected:
                warnings = []
            elif analysis_selected or metrics_selected:
                warnings = warnings if "warnings" in locals() else []
            if domain == 'admin':
                auth.write(request)
            return {"run_id": str(uuid4()), "agent": domain,
                "mode": self._model_mode('local-model-read-answer') if model_answer else self._model_mode('local-model-read-tool') if selected and self.local_model and (not self._cloud_model() or model_consulted) else 'deterministic-local',
                    "model": self.local_model.model_id if self.local_model and (selected or model_answer) and (not self._cloud_model() or model_consulted) else None,
                    "question": body.question, "answer": answer,
                    "evidence": checks[:5], "next_steps": next_steps,
                    "analysis": tool if analysis_selected else None,
                    "metrics": tool if metrics_selected else None,
                    "receipt_inbox": tool if receipt_selected else None,
                    "receipt_adjustments": tool if adjustment_selected else None,
                    "legal_summary": tool if legal_summary_selected else None,
                    "tool_call": {"name": tool["tool"], "mutated": False, "coverage": tool["coverage"]},
                    "requires_human_confirmation": True, "mutated": False,
                    "warnings": warnings,
                    "model_summary": ({"confidence": model_answer["confidence"],
                                       "evidence_indexes": model_answer["evidence_indexes"]}
                                      if model_answer else None),
                    "data_boundary": boundary(summary_requested)}

    def _reimbursement_reply(self, question):
        try:
            today = self.read_tools.cashbook.today()
        except (AttributeError, TypeError, ValueError):
            raise HTTPException(503, '报销摘要暂不可读取，请打开报销申请核对后重试。') from None
        if type(today) is not date:
            raise HTTPException(503, '报销日期暂不能核对，请检查中心主机日期后重试。')
        try:
            period = reimbursement_period(question, today)
        except ValueError as error:
            return {'run_id': str(uuid4()), 'agent': 'finance', 'question': question,
                'mode': 'clarification-local', 'answer': str(error), 'model': None, 'model_used': False,
                'needs_clarification': True, 'evidence': [], 'tool_call': None, 'mutated': False,
                'requires_human_confirmation': True, 'next_steps': ['写明一个报销提交月份，或单独查询全部记录'],
                'data_boundary': '尚未读取报销台账，没有调用模型或修改资料。'}
        tool = self.read_tools.reimbursement_summary(period)
        if not tool['available']:
            answer = tool['message']
        else:
            s = tool['summary']
            scope = period+' 的报销提交记录' if period else '全部已登记报销'
            answer = (f"按{scope}核对，已核对的已批准报销中有 {s['pending_claims']} 单尚未付清，"
                      f"待付合计 {s['pending_amount']} 元（含 {s['partially_paid_claims']} 单部分付款）。"
                      f"另有 {s['not_approved_claims']} 单待批准，未计入待付金额。")
            if s['needs_review_claims'] or s['overpaid_claims']:
                answer += (f"{s['needs_review_claims']} 单依据需要重新核对，"
                           f"{s['overpaid_claims']} 单付款净额超过批准金额；均未计入待付金额。")
            if not s['coverage_complete']:
                answer += (f"还有 {s['unreadable_claims']} 单暂不可读取、{s['omitted_claims']} 单本次未核对；"
                           '不能据此判断全部报销都已付款。')
            if s['omitted_items']:
                answer += f"还有 {s['omitted_items']} 项未逐项展示，请打开报销申请核对。"
            if s['registered_claims'] == 0:
                answer += '尚未登记不代表没有实际报销事项。'
        return {'run_id': str(uuid4()), 'agent': 'finance', 'question': question,
            'mode': 'deterministic-local', 'model': None, 'model_used': False,
            'answer': answer, 'evidence': tool['items'], 'reimbursement_summary': tool,
            'next_steps': ['打开报销申请，按提交月份核对原记录',
                '先核对批准、付款及退款依据；资料变化时重新核对', '由你确认后再办理，查询不会付款或批准'],
            'tool_call': {'name': tool['tool'], 'mutated': False, 'coverage': tool['coverage']},
            'requires_human_confirmation': True, 'mutated': False, 'model_summary': None,
            'warnings': [tool['data_boundary']],
            'data_boundary': '按当前有效报销依据核对，没有调用模型、发送到云端或修改资料。'}

    def _payroll_reply(self, question, *, model_selected=False):
        tool = self.read_tools.payroll_summary()
        if not tool['available']:
            answer = tool['message']
        else:
            s = tool['summary']
            stages = s['stages']
            answer = (f"已登记 {s['registered_batches']} 批工资资料；已核对记录中，"
                      f"{stages['draft']} 批待准备资料、{stages['prepared']} 批待核对独立结算表、"
                      f"{stages['reconciled']} 批待归档。")
            if s['registered_batches'] == 0:
                answer += '尚未登记不代表没有工资事项。'
            if s['needs_recheck_batches']:
                answer += f"另有 {s['needs_recheck_batches']} 批原资料需要重新核对。"
            if s['difference_batches']:
                answer += f"{s['difference_batches']} 批的结算表尚未补齐或存在差异，请打开核对。"
            if not s['coverage_complete']:
                answer += (f"还有 {s['omitted_batches']} 批未核对、{s['unreadable_batches']} 批暂不可读取；"
                           '不能据此判断全部完成。')
        return {'run_id': str(uuid4()), 'agent': 'people', 'question': question,
            'mode': self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
            'model': self.local_model.model_id if model_selected and self.local_model else None,
            'answer': answer, 'evidence': tool['items'][:5], 'payroll_summary': tool,
            'next_steps': ['打开工资资料，选择需要继续办理的批次',
                           '先核对员工名单、人事参考事项与输入依据；来源变化时重新核对',
                           '对照独立结算表处理缺件和差异，由你确认核对结果后归档'],
            'tool_call': {'name': tool['tool'], 'mutated': False, 'coverage': tool['coverage']},
            'requires_human_confirmation': True, 'mutated': False, 'model_summary': None,
            'warnings': [tool['data_boundary']],
            'data_boundary': (self._model_boundary('仅问题和工具白名单发送至中心主机本机模型；工资摘要、金额、员工资料和原件没有发送，也没有修改资料。')
                if model_selected else '已按当前工资资料核对，没有发送到云端，也没有修改资料。')}

    def _purchase_reply(self,question,*,model_selected=False):
        try:period=purchase_period(question,self.people.today())
        except ValueError as error:
            return {'run_id':str(uuid4()),'agent':'admin','question':question,
                'mode':self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
                'model':self.local_model.model_id if model_selected and self.local_model else None,'model_used':model_selected,
                'answer':str(error),'needs_clarification':True,'evidence':[],'purchase_summary':None,
                'tool_call':{'name':'admin.purchase_summary','mutated':False},
                'next_steps':['写明一个首次采购需求登记月份，或查询全部采购进度'],
                'requires_human_confirmation':True,'mutated':False,'model_summary':None,'warnings':[],
                'data_boundary':(self._model_boundary('仅问题和工具白名单发送至中心主机本机模型；月份范围尚未明确，没有查询采购资料或修改资料。')
                    if model_selected else '月份范围尚未明确，没有查询采购或修改资料。')}
        tool=self.read_tools.purchase_summary(period)
        if not tool['available']:
            answer=tool['message']
        else:
            s=tool['summary']
            answer=(f"采购当前待继续 {s['pending_purchases']} 笔，已核对办结 {s['completed_purchases']} 笔，"
                f"已登记取消 {s['cancelled_purchases']} 笔。")
            if s['registered_purchases']==0:answer+='尚未登记不代表公司没有采购事项。'
            if s['needs_review_purchases']:answer+=f"另有 {s['needs_review_purchases']} 笔需要重核，请打开原记录检查依据。"
            if s['legacy_purchases']:answer+=f"另有 {s['legacy_purchases']} 笔旧记录待补采购明细，尚不能判定办结。"
            if s['omitted_purchases']:answer+=f"还有 {s['omitted_purchases']} 笔本次未核对，不能据此判断全部完成。"
            if period:answer=period+' 首次需求登记范围：'+answer
        return {'run_id':str(uuid4()),'agent':'admin','question':question,
            'mode':self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
            'model':self.local_model.model_id if model_selected and self.local_model else None,
            'model_used':model_selected,'answer':answer,'evidence':tool['items'],'purchase_summary':tool,
            'next_steps':['打开采购原记录，按当前阶段继续办理','依据有变化或旧记录缺明细时，先补齐资料再重新核对'],
            'tool_call':{'name':tool['tool'],'mutated':False,'coverage':tool['coverage']},
            'requires_human_confirmation':True,'mutated':False,'model_summary':None,
            'warnings':[tool['data_boundary']],
            'data_boundary':(self._model_boundary('仅问题和工具白名单发送至中心主机本机模型；采购摘要、原件和业务参数没有发送，也没有修改资料。')
                if model_selected else '已按当前采购记录核对，没有发送到云端，也没有修改资料。')}

    def _recruitment_reply(self, question, *, model_selected=False):
        tool=self.read_tools.recruitment_summary()
        if not tool['available']:
            answer=tool['message']
        else:
            s=tool['summary']; d=s['due']
            answer=(f"当前已登记 {s['registered_candidates']} 位候选人，其中已核对的记录有 "
                    f"{s['pending_candidates']} 位待继续办理；{d['overdue']} 位逾期、{d['today']} 位今天跟进、"
                    f"{d['upcoming']} 位安排在后续日期。")
            if s['registered_candidates']==0:
                answer+='尚未登记不代表公司没有招聘事项。'
            if not s['coverage_complete']:
                answer+=(f"还有 {s['omitted_candidates']} 条未核对、{s['unreadable_candidates']} 条暂不可读取；"
                         "不能据此判断全部完成。")
        return {'run_id':str(uuid4()), 'agent':'people', 'question':question,
            'mode':self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
            'model':self.local_model.model_id if model_selected and self.local_model else None,
            'answer':answer, 'evidence':tool['items'][:5], 'recruitment_summary':tool,
            'next_steps':['打开招聘工作台，按阶段和跟进日期核对记录',
                          '逐项核对面试、录用结果及当前办理依据',
                          '由你确认后再登记结果或建立入职清单'],
            'tool_call':{'name':tool['tool'], 'mutated':False, 'coverage':tool['coverage']},
            'requires_human_confirmation':True, 'mutated':False, 'model_summary':None,
            'warnings':[tool['data_boundary']],
            'data_boundary':(self._model_boundary('仅问题和工具白名单发送至中心主机本机模型；招聘摘要和私密材料没有发送，也没有修改资料。')
                if model_selected else '已按当前招聘记录核对，没有发送到云端，也没有修改资料。')}

    def _funds_forecast_reply(self, question, *, model_selected=False):
        window=forecast_window(question,self.read_tools.cashbook.today())
        tool=self.read_tools.funds_forecast(window['start_period'],window['months'])
        if not tool['available']:
            answer=tool['message']
        elif tool['first_gap']:
            gap=tool['first_gap']
            answer=f"{window['start_period']} 至 {window['end_period']} 的计划中，首个可核对资金缺口出现在 {gap['period']}，缺口 {gap['amount']} 元。"
            if not tool['complete']:answer+='另有月份依据未补齐，不能据此判断资金足够。'
        elif not tool['complete']:
            answer=f"{window['start_period']} 至 {window['end_period']} 的资金依据尚未补齐，不能判断资金是否足够；首个无法推算余额的月份是 {tool['first_unknown']}。"
        else:
            answer=f"按当前已批准计划，{window['start_period']} 至 {window['end_period']} 暂未推算出资金缺口；预计收款仍需跟进，不能当作银行余额或到账承诺。"
        return {'run_id':str(uuid4()),'agent':'finance','question':question,
            'mode':self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
            'model':self.local_model.model_id if model_selected and self.local_model else None,
            'answer':answer,'evidence':[{'label':window['scope_note']}],'funds_forecast':tool,
            'next_steps':['打开资金计划，核对月初余额、原件和已批准月份',
                          '逐项跟进预计收款，并检查计划是否覆盖当前待付款',
                          '由你修正计划或月初依据，再重新核对资金缺口'],
            'tool_call':{'name':tool['tool'],'mutated':False,'coverage':tool['coverage']},
            'requires_human_confirmation':True,'mutated':False,'model_summary':None,
            'warnings':[tool['data_boundary']],
            'data_boundary':(self._model_boundary('仅你的问题和工具白名单交给中心主机本机模型；资金数字、原件与核对结果没有交给模型，也没有修改资料。')
                if model_selected else '已按当前资金记录核对，没有发送到云端或修改资料。')}

    def _finance_accounts_reply(self, question, *, model_selected=False):
        tool = self.read_tools.finance_account_summary()
        if not tool['available']:
            answer = tool['message']
        else:
            s = tool['summary']
            answer = (f"当前已登记 {s['registered_accounts']} 个财务账户，使用中 {s['active_accounts']} 个、"
                      f"暂停 {s['paused_accounts']} 个；已导入 {s['statement_batches']} 批银行流水，"
                      f"本次核对 {s['checked_batches']} 批，其中当前依据仍有效的结案 {s['closed_current_batches']} 批、"
                      f"需继续核对 {s['needs_review_batches']} 批。")
            if s['registered_accounts'] == 0:
                answer += '尚未登记账户不代表公司没有银行账户。'
            if not s['coverage_complete']:
                answer += (f"还有 {s['omitted_batches']} 批未核对、{s['unreadable_batches']} 批暂不可读取，"
                           f"{s['unknown_account_status']} 个账户状态需复核；不能据此判断全部完成。")
        return {'run_id': str(uuid4()), 'agent': 'finance', 'question': question,
                'mode': self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
                'model': self.local_model.model_id if model_selected and self.local_model else None,
                'answer': answer, 'evidence': tool['items'][:5], 'account_summary': tool,
                'next_steps': ['打开财务账户页，核对登记资料和使用状态',
                               '打开银行流水页，逐批处理待核对及不可读取的资料',
                               '对照原件核对收付款，由你确认后再办理匹配或结案'],
                'tool_call': {'name': tool['tool'], 'mutated': False, 'coverage': tool['coverage']},
                'requires_human_confirmation': True, 'mutated': False, 'model_summary': None,
                'warnings': [tool['data_boundary']],
                'data_boundary': (self._model_boundary('仅问题和工具白名单发送至中心主机本机模型；账户和流水摘要没有发送，也没有修改资料。')
                                  if model_selected else '已按当前财务台账核对，没有发送到云端，也没有修改资料。')}

    def _recurring_reply(self, domain, question, *, model_selected=False):
        tool = self.read_tools.recurring_summary(domain)
        if not tool['available']:
            answer = tool['message']
        else:
            summary = tool['summary']
            periods, rules, backlog = summary['periods'], summary['rules'], summary['backlog']
            if rules['total'] == 0:
                answer = '当前没有登记周期规则；不表示该职能没有其他事项。请打开周期办理页核对是否需要建立规则。'
            else:
                answer = (f"当前有 {periods['waiting']} 期待本人核对，其中 {periods['waiting_actionable']} 期可开始办理；"
                          f"{periods['started']} 期已进入办理，{periods['skipped']} 期已略过。"
                          f"还有 {backlog['ungenerated_due']} 期等待系统生成，"
                          f"{rules['blocked_active']} 条启用规则的流程版本需重新核对。")
        return {'run_id': str(uuid4()), 'agent': domain, 'question': question,
                'mode': self._model_mode('local-model-read-tool') if model_selected else 'deterministic-local',
                'model': self.local_model.model_id if model_selected and self.local_model else None,
                'answer': answer, 'evidence': tool['items'][:5], 'recurring_summary': tool,
                'next_steps': ['打开本职能周期办理页', '核对当前规则、负责人和本期对象材料',
                               '由你确认后开始办理，或写明本期略过理由'],
                'tool_call': {'name': tool['tool'], 'mutated': False, 'coverage': tool['coverage']},
                'requires_human_confirmation': True, 'mutated': False, 'model_summary': None,
                'warnings': [tool['data_boundary']],
                'data_boundary': (self._model_boundary('仅问题和工具白名单发送至中心主机本机模型，周期摘要没有发送，也没有修改资料。')
                                  if model_selected else '已按当前周期记录核对，没有发送到云端，也没有修改资料。')}

    def _cloud_model(self):
        return bool(getattr(self.local_model, 'cloud', False))

    def _can_use_model(self, domain, consent):
        return bool(self.local_model and (not self._cloud_model() or
            consent is True and domain in self.local_model.gateway.config.cloud_domains))

    def _model_mode(self, mode):
        return mode.replace('local-model', 'siliconflow-model') if self._cloud_model() else mode

    def _model_boundary(self, text):
        if not self._cloud_model():
            return text
        for phrase in ('中心主机上的模型服务', '中心主机本机模型', '中心主机上的模型'):
            text = text.replace(phrase, '硅基流动模型服务')
        return '已按本次授权尝试硅基流动模型通路，调用受统一台账与预算约束。' + text

    def _checks(self, domain):
        return self.read_tools.checks(domain)["items"]

    @staticmethod
    def _spending_metrics_summary(tool: dict) -> tuple[str, list[str], list[str]]:
        """Create an owner-facing answer for the bounded trend projection."""
        if not tool.get("available", True):
            return (tool.get("message", "多月经营费用指标暂不可用，请打开财务工作台复核。"),
                    ["打开财务工作台", "逐月核对有效原件和费用归属", "由你确认后再处理异常"],
                    [tool.get("data_boundary", "指标不可用不代表没有费用或异常。")])
        rows = tool.get("rows") or []
        totals = tool.get("totals") or {}
        open_issues = sum(int(row.get("open_issue_count") or 0) for row in rows if isinstance(row, dict))
        unclassified = totals.get("unclassified_net_outflow") or "0.00"
        period = f"{tool.get('start_period', '')} 至 {tool.get('end_period', '')}".strip(" 至")
        answer = (f"{period}已汇总 {len(rows)} 个月的已确认现金记录；"
                  f"净支出 {totals.get('net_outflow', '待核对')}，经营归属净支出 "
                  f"{totals.get('operating_net_outflow', '待核对')}，未分类/待核对 "
                  f"{unclassified}。")
        if open_issues:
            answer += f"仍有 {open_issues} 项异常或差异需要逐月核对。"
        else:
            answer += "当前指标投影未发现打开的差异处理记录。"
        return (answer,
                ["打开财务工作台查看各月类别排行和预算偏差", "核对未分类金额及异常对应的原件", "由你确认后再登记整改或办理动作"],
                [tool.get("data_boundary", "这是现金管理趋势，不是会计利润或税务结论。")])

    @staticmethod
    def _spending_summary(tool: dict) -> tuple[str, list[str], list[str]]:
        """Create a deterministic owner-facing answer for spending analysis."""
        if not tool.get("available", True):
            return (tool.get("message", "月度费用分析暂不可用，请打开财务工作台复核。"),
                    ["打开财务工作台", "核对当月收付款和月度计划", "由你确认后再处理差异"],
                    ["当前没有足够的分析证据，不代表费用已经全部核对完成。"])
        period = tool.get("period", "本月")
        actual = tool.get("actual") or {}
        net_cashflow = actual.get("net_cashflow") or "待核对"
        plan = tool.get("plan")
        issues = tool.get("issues") or []
        warnings = tool.get("budget_warnings") or []
        if not tool.get("evidence_counts", {}).get("entries") and not plan:
            answer = f"{period}还没有可核对的月度费用数据；请先在财务工作台确认收付款并建立本月计划。"
            next_steps = ["打开财务工作台", "确认本月收付款和有效原件", "如需预算分析，先填写并确认月度计划"]
            result_warnings = ["没有数据不等于费用为零，也不代表财务已办结。"]
        elif issues or warnings:
            answer = (f"{period}已汇总当月已确认收付款，净现金流为 {net_cashflow}；"
                      f"发现 {len(issues)} 项计划或归属差异、{len(warnings)} 项预算占用预警，需逐项人工核对。")
            next_steps = ["打开财务工作台查看对应归属和预算", "核对收付款原件、金额和费用分类", "由你确认后再处理差异或办理动作"]
            result_warnings = ["这是管理现金视图，不是银行余额、会计利润或税务结论。"]
        else:
            answer = (f"{period}已汇总当月已确认收付款，净现金流为 {net_cashflow}；"
                      "当前汇总未发现已登记的计划差异，但这不代表会计或税务事项已全部核对完成。")
            next_steps = ["打开财务工作台抽查收付款和归属", "确认月度计划覆盖范围", "由你确认后再处理后续动作"]
            result_warnings = ["没有登记差异不等于没有风险，仍需以原始收付款和人工核对为准。"]
        return answer, next_steps, result_warnings

    @staticmethod
    def _time_summary(tool: dict) -> tuple[str, list[str], list[str]]:
        """Create a deterministic owner-facing answer for the people ledger."""
        if not tool.get("available", True):
            return (tool.get("coverage", "人事年度事项摘要暂不可用，请打开人力工作台复核。"),
                    ["打开人力工作台", "逐项核对员工事项和原始依据", "由本人确认假额、排班和后续办理"],
                    [tool.get("data_boundary", "摘要不可用不代表没有人事事项。")])
        totals = tool.get("totals") or {}
        count = tool.get("employee_count", 0)
        overlaps = totals.get("potential_overlap_count", 0)
        corrections = totals.get("attendance_correction_count", 0)
        answer = (f"已汇总 {count} 名员工在 {tool.get('year', '本年度')} 的人事事项登记："
                  f"请假已登记 {totals.get('leave_recorded_days', '0.00')} 天，"
                  f"加班已登记 {totals.get('overtime_recorded_hours', '0.00')} 小时，"
                  f"考勤更正 {corrections} 条，发现 {overlaps} 处日期可能重叠；均需人工核对。")
        next_steps = ["打开对应员工的年度摘要和重叠事项", "对照申请、审核结果与实际发生依据", "由本人确认法定假额、排班和工资影响后再办理"]
        warnings = [tool.get("data_boundary", "这是人事事实登记摘要，不是法定假额或工资结算。")]
        if tool.get("truncated"):
            warnings.append("员工数量超过摘要上限，当前只返回前 200 名；请分批打开员工页面核对。")
        return answer, next_steps, warnings

    @staticmethod
    def _legal_summary(tool: dict) -> tuple[str, list[str], list[str]]:
        """Create a deterministic owner-facing answer for contract duties."""
        if not tool.get("available", True):
            return (tool.get("coverage", "合同履约汇总暂不可用，请打开合同法务工作台复核。"),
                    ["打开合同法务工作台", "逐份打开合同原文和履约清单", "由本人确认事实和后续办理"],
                    [tool.get("data_boundary", "汇总不可用不代表没有合同义务。")])
        due = tool.get("due_buckets") or {}
        answer = (f"已汇总 {tool.get('contract_count', 0)} 份合同、{tool.get('obligation_count', 0)} 项履约事项："
                  f"逾期 {due.get('overdue', 0)} 项，7 日内到期 {due.get('due_within_7_days', 0)} 项，"
                  f"30 日内到期 {due.get('due_within_30_days', 0)} 项，登记问题 {tool.get('problem_count', 0)} 项；"
                  "这些只是本地登记事实，仍需逐项人工核对。")
        next_steps = ["打开逾期或临近到期的合同", "对照合同原文、签署依据和履约原件", "由本人确认是否继续办理、调整提醒或交专业人员复核"]
        warnings = [tool.get("data_boundary", "汇总不代表合同有效、义务已履行或应当付款。")]
        if tool.get("truncated"):
            warnings.append("合同数量超过汇总上限，当前只读取前 200 份；请分批打开合同页面核对。")
        return answer, next_steps, warnings

    @staticmethod
    def _bounded_model_context(tool: dict) -> tuple[dict, int]:
        """Build a small, identifier-free summary for the optional local model.

        The deterministic read tool remains the source of truth.  This helper
        intentionally omits case/record IDs, source paths, raw OCR/text,
        citations with internal identifiers, and all write arguments.  The
        model may rephrase this summary, but cannot select a new record.
        """
        if "guidance" in tool:
            guidance = tool["guidance"]
            evidence = []
            for item in guidance.get("evidence", [])[:5]:
                row = {"kind": str(item.get("kind", ""))[:80],
                       "label": str(item.get("label", ""))[:180]}
                if isinstance(item.get("version"), int):
                    row["version"] = item["version"]
                evidence.append(row)
            context = {
                "tool": tool.get("tool"),
                "focus": guidance.get("focus"),
                "baseline_answer": str(guidance.get("answer", ""))[:1200],
                "baseline_next_steps": [str(step)[:160] for step in guidance.get("next_steps", [])[:5]],
                "evidence": evidence,
            }
            return context, len(evidence)
        items = []
        evidence = []
        for item in tool.get("items", [])[:5]:
            if "reminder_id" in item:
                # Reminder titles are business-record data.  Keep the model
                # on a generic, bounded category while the server retains
                # the full deterministic item for the owner.
                label = "提醒事项"
                items.append({"kind": "reminder",
                              "due": str(item.get("due", ""))[:40],
                              "message": label,
                              "trigger_reason": str(item.get("trigger_reason", ""))[:80],
                              "next_action": str(item.get("next_action", ""))[:160]})
            else:
                kind = str(item.get("kind", "待办"))[:40]
                # Even a workflow step name can identify a particular
                # business record or reveal internal state; the server keeps
                # it in the owner-facing evidence only.
                label = kind + "待办"
                items.append({"kind": kind,
                              "due": str(item.get("due", ""))[:40],
                              "message": label})
            evidence.append({"kind": items[-1]["kind"], "label": items[-1]["message"]})
        return {"tool": tool.get("tool"),
                "coverage": str(tool.get("coverage", ""))[:240],
                "items": items,
                "evidence": evidence}, len(evidence)


__all__ = ["AgentHub", "AgentQuestion", "CATALOG"]
