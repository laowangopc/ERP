"""One-process, synthetic-only integration host; production isolation is not implied."""
from datetime import date
from contextlib import asynccontextmanager
import asyncio
from pathlib import Path
import sqlite3
import sys
import ipaddress
import re
from typing import Literal
from uuid import UUID
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
DOMAIN_OVERRIDES = BASE / 'domain-overrides'
# The signed-off finance runtime is immutable. Optional OCR dependencies are
# shipped in a separate, manifest-checked overlay and searched only after the
# frozen runtime's own site-packages. No installer-time network or pip call.
# In a packaged LAN build the overlay lives beside ``projects/``; source-level
# regression runs use the pinned D: vendor directory.  Keep both locations
# explicit so tests exercise the same offline dependency rather than silently
# falling back to a missing or network-downloadable OCR package.
_ocr_candidates = [
    BASE.parents[2] / 'ocr/python',
    Path('D:/CodexRuntime/function-agents-integration/ocr-vendor-20260928-02'),
]
OCR_VENDOR = next((path for path in _ocr_candidates if path.is_dir()), _ocr_candidates[0])
if OCR_VENDOR.is_dir():
    sys.path.append(str(OCR_VENDOR))
# The canonical checkout lives below ``PRJ-202609-002/source-worktrees``;
# the shared projects directory is three filesystem parents above this app
# file (``BASE.parents[2]``). Keep this path explicit so a source checkout cannot silently
# bind to a non-existent in-project sibling and fail before importing the
# override layer.
PROJECTS_ROOT = BASE.parents[2]
for directory in (BASE, PROJECTS_ROOT / "PRJ-202609-003/integration", PROJECTS_ROOT / "PRJ-202609-004/integration"):
    if not directory.is_dir():
        raise RuntimeError("domain source directory missing")
    sys.path.insert(0, str(directory))
FINANCE_OPERATIONS = PROJECTS_ROOT / 'PRJ-202608-006/source/finance-receipts/operations'
if not FINANCE_OPERATIONS.is_dir():
    raise RuntimeError('finance operations source directory missing')
sys.path.insert(0,str(FINANCE_OPERATIONS))
FINANCE_READ_SOURCE = FINANCE_OPERATIONS.parent / 'app/src'
if not (FINANCE_READ_SOURCE / 'finance_receipts/archive/handover.py').is_file():
    raise RuntimeError('native handover read source missing')
sys.path.insert(0, str(FINANCE_READ_SOURCE))
# The ERP source tree carries explicit domain overrides for the business
# bridges.  They must win over the frozen/native finance and older domain
# integration copies, otherwise imports silently bypass the current source
# implementation (for example expense_sources and receipt review models).
if not DOMAIN_OVERRIDES.is_dir():
    raise RuntimeError('domain override directory missing')
sys.path.insert(0, str(DOMAIN_OVERRIDES))

from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
import httpx
from core.auth import Auth
from core.platform_identity import PlatformAuth, PlatformIdentityConfig, provider_pin
from core.contracts import Input, ToolCall
from core.store import Conflict, Missing, safe_root, postgres_enabled
from legal_domain.service import LegalDomain, extract as extract_legal_labels
from people_domain.service import PeopleDomain
from people_domain.workflow_actions import PeopleWorkflowActions
from agents.hub import AgentHub
from agents.harness_case_tools import HarnessCaseTools
from agents.harness_sessions import HarnessSessions
from agents.harness_cloud import HarnessCloudBroker
from agents.harness_process import HarnessProcessFactory
from agents.harness_step_proposals import HarnessStepProposals
from agents.receipt_inbox import ReceiptInboxGateway
from agent.orchestrator import AgentOrchestrator, ApprovalRequired, ProposalNotFound, ExecutionUnavailable, ExecutionUncertain, WORKFLOW_STEP_INTENTS
from production.policy import ProductionReadiness
from production.monitoring import RuntimeMonitoring
from production.monitoring_state import MonitoringAlertState, MonitoringStateError
from production.release import ReleaseInfo
from production.model_gateway import ModelGateway, ProviderConfigError
from core.document_intake import LegalDocumentIntake
from core.legal_fact_candidates import LegalFactCandidates
from core.legal_semantic_review import LegalSemanticReview
from core.legal_risk_review import LegalRiskReview
from core.legal_revision_diff import LegalRevisionDiff
from core.legal_library import LegalLibrary
from core.legal_resolution import LegalResolution
from core.mode import data_root
from core.workflow_api import WorkflowAPI
from core.workflow_models import TEMPLATE_ERRORS, CaseCreate
from core.agent_workflow_subjects import selection as agent_workflow_subject, subjects as agent_workflow_subjects
from core.reminders import ReminderRunner, business_today
from core.purchase_followup import PurchaseFollowup
from core.erp_foundation import ErpFoundation
from core.erp_attribution import ErpAttribution
from core.erp_attribution_reports import ErpAttributionReports
from core.erp_contract_api import ErpContractAPI
from core.erp_business_links import ErpBusinessLinks
from core.erp_office import ErpOffice
from core.erp_office_reports import OfficeReports
from core.erp_office_finance import OfficeFinance
from core.erp_office_inventory import OfficeInventory
from core.erp_business.api import OfficeBusiness
from core.erp_office_payroll import OfficePayroll
from core.erp_office_people import OfficePeople
from core.erp_office_hr_access import OfficeHrAccess
from core.hr_archive import OfficeHrArchive
from core.hr_movements import OfficeHrMovements
from core.hr_ledgers import OfficeHrLedgers
from core.hr_travel import OfficeHrTravel
from core.hr_conduct import OfficeHrConduct
from core.hr_certificates import OfficeHrCertificates
from core.hr_policies import OfficeHrPolicies
from core.hr_templates import OfficeHrTemplates
from core.erp_office_employee_advances import OfficeEmployeeAdvances
from core.erp_office_employment import OfficeEmployment
from core.erp_office_leave import OfficeLeave
from core.erp_office_recruitment import OfficeRecruitment
from core.erp_office_private import OfficePrivate
from core.erp_office_roster import OfficeRoster
from core.erp_office_attendance import OfficeAttendance
from core.erp_office_performance import OfficePerformance
from core.erp_office_compensation import OfficeCompensation
from core.erp_office_obligations import OfficeObligations
from core.erp_office_sheets import OfficeSheets
from core.erp_office_sources import OfficeSources
from core.erp_office_contracts import OfficeContracts
from core.erp_office_attribution import OfficeAttribution
from core.erp_office_work_items import OfficeWorkItems
from core.erp_office_workflows import OfficeWorkflows
from core.erp_office_conversations import OfficeConversations
from core.erp_office_workflow_reports import OfficeWorkflowReports
from core.erp_office_agents import OfficeAgents
from core.bank_reconciliation_archive import BankReconciliationArchive
from core.asset_inventory_archive import AssetInventoryArchive
from core.finance_forecast import FinanceForecast
from core.recruitment_worklist import RecruitmentWorklist
from core.recruitment_private import CandidatePrivateMaterials
from finance_operations.service import FinanceOperations


class Credentials(Input):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class PasswordChange(Input):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class ProposalInput(Input):
    domain: str = Field(min_length=1, max_length=30)
    intent: str = Field(min_length=3, max_length=100)
    payload: dict = Field(default_factory=dict)
    request_key: str | None = Field(default=None, min_length=8, max_length=128)


class ApprovalInput(Input):
    # Optional compatibility field; it cannot override authenticated identity.
    approver: str | None = Field(default=None, min_length=2, max_length=80)


class MonitoringAcknowledgement(Input):
    """Acknowledge one exact alert shown by the current monitoring snapshot."""

    alert_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: Literal[True]


class MonitoringNotificationRead(Input):
    """Mark one local monitoring notification as read."""

    confirmed: Literal[True]


class BodyLimit:
    def __init__(self, app, maximum=512 * 1024):
        self.app, self.maximum = app, maximum

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        chunks, size = [], 0
        maximum = self.maximum
        if scope.get('method') == 'POST' and scope.get('path') in {'/api/legal/documents/preview', '/api/legal/documents/intake'}:
            maximum = 6 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/workflows/(finance|legal|people|admin)/cases/[^/]+/attachments/[a-z][a-z0-9_]{0,39}', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/people/(employment|policies|time-requests|payroll|settlements|private-materials)/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/legal/records/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/admin/(assets|purchases|stock|seals|documents|service-requests|meetings|renewals)/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/finance-operations/(entries|obligations|reimbursements)/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/erp/office/(reimbursement|purchase)/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/erp/office/finance/entries/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and re.fullmatch(r'/api/erp/office/inventory/items/[^/]+/originals', scope.get('path', '')):
            maximum = 8 * 1024 * 1024
        if scope.get('method') == 'POST' and scope.get('path') == '/api/erp/office/receipts':
            maximum = 4_000_000
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            size += len(message.get("body", b""))
            if size > maximum:
                response = JSONResponse({"detail": "内容过长，请拆分资料后重试。"}, status_code=413)
                return await response(scope, receive, send)
            chunks.append(message)
            if not message.get("more_body", False):
                break
        index = 0

        async def buffered():
            nonlocal index
            if index < len(chunks):
                value = chunks[index]
                index += 1
                return value
            return await receive()
        await self.app(scope, buffered, send)


def public_finance_origin(value):
    parsed = urlsplit(value)
    try:
        address = ipaddress.IPv4Address(parsed.hostname)
        private = any(address in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
        if not private or parsed.scheme != "https" or not parsed.port or not 1024 <= parsed.port <= 65535 or value != f"https://{address}:{parsed.port}":
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError("public finance URL must be an exact private IPv4 HTTPS origin") from None
    return value


def create_app(root, *, password, today=business_today, finance_url=None, finance_instance=None, finance_public_url=None, mode="synthetic-only", reminder_interval=30,
               knowledge_url=None, knowledge_root=None, knowledge_transport=None,
               local_model_origin=None, local_model_id=None, local_model_transport=None,
               harness_config=None, harness_factory=None, receipt_inbox=None, model_gateway=None,
               identity_config=None, identity_transport=None):
    # Platform identity (OIDC + identity core role lookup) is the multi-user login
    # for production; roles are re-read from the identity core on every request.
    if harness_config is not None and harness_factory is not None:
        raise ValueError('use one explicit Harness configuration or test factory')
    if harness_config is not None:harness_factory=HarnessProcessFactory(harness_config)
    root = data_root(root, mode)
    # The persistent ledger lives in the existing, backup-covered agent
    # directory. First boot must prepare it before building the gateway, but
    # only after the data mode/identity was validated (never adopt unmarked data).
    safe_root(root / 'agent')
    model_gateway_error = False
    if model_gateway is None:
        try:
            model_gateway = ModelGateway.from_env()
        except ProviderConfigError:
            model_gateway_error = True
    elif not isinstance(model_gateway, ModelGateway):
        raise ValueError('model_gateway must be a verified ModelGateway')
    if finance_url:
        parsed = urlsplit(finance_url)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or parsed.path or parsed.username:
            raise ValueError("finance must be an explicit loopback origin")
        if not finance_instance:
            raise ValueError("finance instance identity required")
    if finance_public_url:
        public_finance_origin(finance_public_url)
        if not finance_url:
            raise ValueError("public finance URL requires a verified local backend")
    if identity_config is not None:
        if not isinstance(identity_config, PlatformIdentityConfig):
            raise ValueError("verified platform identity configuration required")
        from core.platform_sso import identity_oauth_class
        identity_oauth_class()
    provider_pin(root / "identity", identity_config)
    auth = (PlatformAuth(root / "identity", password, mode=mode, config=identity_config, transport=identity_transport)
            if identity_config is not None else Auth(root / "identity", password, mode=mode))
    erp = ErpFoundation(root / "erp", auth, mode=mode)
    people = PeopleDomain(root / "people", root / "admin", auth, today, mode=mode)
    # ERP links/grants and native business writers share one domain lock before
    # opening writer transactions; avoid ERP -> native / native -> ERP cycles.
    erp.lock = people.lock
    legal = LegalDomain(root / "legal", auth, today, mode=mode, lock=people.lock)
    people.seals.legal = legal
    from core.purchase_sources import PurchaseSources
    people.purchases.sources = PurchaseSources(legal.store, root / 'finance')
    cashbook = FinanceOperations(root / 'finance' / 'operations',auth,people,today,mode=mode)
    people.purchases.finance = cashbook
    from core.subscription_billing import SubscriptionBilling
    people.renewals.billing = SubscriptionBilling(people.renewals, cashbook, auth)
    people.router.include_router(people.renewals.billing.router)
    from core.offboarding_expenses import OffboardingExpenses
    people.offboarding_expenses = OffboardingExpenses(people, cashbook, auth)
    from core.offboarding_settlement import OffboardingSettlement
    people.offboarding_settlement = OffboardingSettlement(people, cashbook, auth)
    from legal_domain.financial_links import FinancialLinks
    legal.milestones.financial = FinancialLinks(legal.milestones, cashbook, auth)
    from legal_domain.execution import ContractExecution
    legal.execution = ContractExecution(legal, auth)
    legal.execution.seals = people.seals
    legal.milestones.execution = legal.execution
    legal.milestones.seals = people.seals
    from core.legal_document_versions import LegalDocumentVersions
    legal.document_versions = LegalDocumentVersions(legal, auth)
    from legal_domain.renewal_links import RenewalLinks
    legal.milestones.renewal = RenewalLinks(legal, auth)
    from core.labor_contracts import LaborContracts
    labor_contracts = LaborContracts(people, legal, auth)
    people.labor_contracts = labor_contracts
    @asynccontextmanager
    async def lifespan(app):
        stopped = asyncio.Event()
        runner = app.state.reminders
        job = asyncio.create_task(runner.run(stopped))
        async def watch_sessions():
            while not stopped.is_set():
                await asyncio.to_thread(app.state.harness_sessions.reap)
                try:await asyncio.wait_for(stopped.wait(),timeout=1)
                except asyncio.TimeoutError:pass
        session_job=asyncio.create_task(watch_sessions())
        try:
            yield
        finally:
            stopped.set()
            await job
            await session_job
            await asyncio.to_thread(app.state.harness_sessions.close_all)

    app = FastAPI(title="职能工作台", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(BodyLimit)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    if postgres_enabled():
        # Reads run on lock-free snapshots; writes keep serialized transactions.
        from core.pgstore import ReadOnlyGetMiddleware
        app.add_middleware(ReadOnlyGetMiddleware)
    if identity_config is not None:
        from core.platform_sso import install_platform_sso
        install_platform_sso(app, auth)
    app.include_router(erp.router)
    app.state.erp = erp
    erp_attribution = ErpAttribution(erp, auth, finance=cashbook, people=people)
    app.include_router(erp_attribution.router)
    app.state.erp_attribution = erp_attribution
    erp_business_links = ErpBusinessLinks(erp, erp_attribution, auth)
    erp.business_links = erp_business_links
    app.include_router(erp_business_links.router)
    app.state.erp_business_links = erp_business_links
    erp_office = ErpOffice(erp, auth, finance=cashbook, people=people)
    office_finance = OfficeFinance(erp_office)
    # Literal finance collection routes precede /{kind}/{record_id} validation.
    app.include_router(office_finance.router)
    app.state.erp_office_finance = office_finance
    office_inventory = OfficeInventory(erp_office)
    erp_office.inventory = office_inventory
    app.include_router(office_inventory.router)
    app.state.erp_office_inventory = office_inventory
    office_business = OfficeBusiness(erp_office)
    app.include_router(office_business.router)
    app.state.erp_business = office_business
    erp_office.business_core = office_business
    erp_attribution.budget_guard = office_business.expense_budget.attribution_guard
    office_people=OfficePeople(erp_office)
    app.include_router(office_people.router)
    app.state.office_people=office_people
    office_hr_access=OfficeHrAccess(office_people)
    app.include_router(office_hr_access.router)
    app.state.office_hr_access=office_hr_access
    office_hr_archive=OfficeHrArchive(office_hr_access,root/"identity"/"archive.key",today=today)
    app.include_router(office_hr_archive.router)
    app.state.office_hr_archive=office_hr_archive
    office_hr_movements=OfficeHrMovements(office_hr_archive)
    app.include_router(office_hr_movements.router)
    app.state.office_hr_movements=office_hr_movements
    office_hr_ledgers=OfficeHrLedgers(office_hr_archive)
    app.include_router(office_hr_ledgers.router)
    office_hr_travel=OfficeHrTravel(office_hr_archive)
    app.include_router(office_hr_travel.router)
    app.state.office_hr_travel=office_hr_travel
    office_hr_conduct=OfficeHrConduct(office_hr_archive)
    app.include_router(office_hr_conduct.router)
    office_hr_certificates=OfficeHrCertificates(office_hr_archive)
    app.include_router(office_hr_certificates.router)
    app.state.office_hr_certificates=office_hr_certificates
    office_hr_policies=OfficeHrPolicies(office_hr_archive)
    app.include_router(office_hr_policies.router)
    office_hr_templates=OfficeHrTemplates(office_hr_archive,office_hr_conduct)
    app.include_router(office_hr_templates.router)
    office_employee_advances=OfficeEmployeeAdvances(erp_office)
    app.include_router(office_employee_advances.router)
    app.state.office_employee_advances=office_employee_advances
    office_employment=OfficeEmployment(office_people)
    app.include_router(office_employment.router)
    app.state.office_employment=office_employment
    office_leave=OfficeLeave(office_people)
    app.include_router(office_leave.router)
    app.state.office_leave=office_leave
    office_roster=OfficeRoster(office_people)
    app.include_router(office_roster.router)
    app.state.office_roster=office_roster
    office_attendance=OfficeAttendance(office_people,office_roster)
    app.include_router(office_attendance.router)
    app.state.office_attendance=office_attendance
    office_performance=OfficePerformance(office_people)
    app.include_router(office_performance.router)
    app.state.office_performance=office_performance
    office_compensation=OfficeCompensation(office_people)
    app.include_router(office_compensation.router)
    app.state.office_compensation=office_compensation
    office_recruitment=OfficeRecruitment(office_people)
    app.include_router(office_recruitment.router)
    app.state.office_recruitment=office_recruitment
    candidate_private = CandidatePrivateMaterials(people, auth)
    office_private=OfficePrivate(office_people,candidate_private)
    app.include_router(office_private.router)
    app.state.office_private=office_private
    office_payroll = OfficePayroll(erp_office)
    app.include_router(office_payroll.router)
    app.state.office_payroll = office_payroll
    app.state.office_salary_slips = office_payroll.slips
    app.state.office_payroll_receipts = office_payroll.receipts
    office_obligations=OfficeObligations(erp_office)
    app.include_router(office_obligations.router)
    app.state.office_obligations=office_obligations
    # Receipt OCR, Alembic and SQLAlchemy are intentionally loaded only when
    # the application is constructed.  Keeping this optional subsystem out of
    # module import lets health checks, source inspection and non-receipt Agent
    # routes start without paying the full OCR/migration import cost.
    from core.erp_office_receipts import OfficeReceipts
    office_receipts = OfficeReceipts(erp_office, root / 'finance', people.purchases.sources)
    erp_office.receipts = office_receipts
    app.include_router(office_receipts.router)
    app.state.erp_office_receipts = office_receipts
    office_sheets = OfficeSheets(erp_office)
    app.include_router(office_sheets.router)
    app.state.erp_office_sheets = office_sheets
    office_contracts = OfficeContracts(erp_office)
    erp_office.contracts = office_contracts
    app.include_router(office_contracts.router)
    app.state.erp_office_contracts = office_contracts
    office_sources = OfficeSources(erp_office)
    app.include_router(office_sources.router)
    app.state.erp_office_sources = office_sources
    erp_attribution_reports = ErpAttributionReports(erp, erp_attribution, auth)
    office_attribution = OfficeAttribution(erp_office, erp_attribution, erp_attribution_reports)
    app.include_router(office_attribution.router)
    app.state.erp_office_attribution = office_attribution
    office_work_items = OfficeWorkItems(erp_office, erp_attribution, erp_business_links)
    app.include_router(office_work_items.router)
    app.state.erp_office_work_items = office_work_items
    office_agents = OfficeAgents(office_work_items)
    app.include_router(office_agents.router)
    app.state.erp_office_agents = office_agents
    office_workflows = OfficeWorkflows(erp_office, office_work_items)
    app.include_router(office_workflows.router)
    app.state.erp_office_workflows = office_workflows
    office_conversations = OfficeConversations(office_workflows, root)
    app.include_router(office_conversations.router)
    app.state.erp_office_conversations = office_conversations
    office_workflow_reports = OfficeWorkflowReports(office_workflows)
    app.include_router(office_workflow_reports.router)
    app.state.erp_office_workflow_reports = office_workflow_reports
    app.include_router(erp_office.router)
    app.state.erp_office = erp_office
    office_reports = OfficeReports(erp_office)
    app.include_router(office_reports.router)
    app.state.erp_office_reports = office_reports
    app.include_router(erp_attribution_reports.router)
    app.state.erp_attribution_reports = erp_attribution_reports
    erp_contracts = ErpContractAPI(auth)
    app.include_router(erp_contracts.router)
    app.state.erp_contracts = erp_contracts

    # Register before the legacy /api/{domain}/tools/run route so both native
    # procurement assistants use the same guarded, current read-only facts.
    @app.post("/api/admin/tools/run")
    def admin_read_tool(body: ToolCall, request: Request):
        with auth.lock:
            auth.tool(request, "admin")
            if body.arguments or body.name not in {"admin.review_checks", "admin.attention", "admin.recurring_summary", "admin.purchase_summary"}:
                raise HTTPException(403, "此助手只支持查看待核对事项或主动提醒。")
            if body.name == 'admin.purchase_summary':
                if request.query_params:
                    raise HTTPException(403,'采购摘要不接受额外选择参数，请在工作台提问中指定月份。')
                result=hub.read_tools.purchase_summary()
            elif body.name == 'admin.recurring_summary':
                if request.query_params:
                    raise HTTPException(403, '周期摘要不接受额外选择参数。')
                result = hub.read_tools.recurring_summary('admin')
            else:
                result = (hub.read_tools.attention("admin") if body.name == "admin.attention"
                          else hub.read_tools.checks("admin"))
            auth.tool(request, "admin")
            return result

    @app.get("/api/admin/checks")
    def admin_current_checks(request: Request):
        with auth.lock:
            auth.read(request)
            result = hub.read_tools.checks('admin')
            auth.read(request)
            return result['items']

    @app.post("/api/finance/tools/run")
    def finance_read_tool(body: ToolCall, request: Request):
        auth.tool(request, "finance")
        if body.arguments or body.name not in {"finance.review_checks", "finance.attention", "finance.spending_analysis", "finance.spending_metrics", "finance.receipt.search", "finance.receipt.adjustments", "finance.recurring_summary", "finance.account_summary", "finance.funds_forecast", "finance.reimbursement_summary"}:
            raise HTTPException(403, "此助手只支持查看待核对事项、主动提醒、当月费用分析、近期经营指标、票据收件箱或红字/作废关系摘要。")
        if body.name == 'finance.reimbursement_summary':
            if request.query_params:
                raise HTTPException(403, '报销摘要不接受额外选择参数；请在工作台提问中指定月份。')
            with auth.lock:
                auth.tool(request, 'finance')
                result = hub.read_tools.reimbursement_summary()
                auth.tool(request, 'finance')
                return result
        if body.name == 'finance.funds_forecast':
            if request.query_params:
                raise HTTPException(403,'资金计划摘要不接受额外选择参数；请在工作台提问中指定月份。')
            with auth.lock:
                auth.tool(request,'finance')
                result=hub.read_tools.funds_forecast()
                auth.tool(request,'finance')
                return result
        if body.name == 'finance.account_summary':
            if request.query_params:
                raise HTTPException(403, '账户与对账摘要不接受额外选择参数。')
            return hub.read_tools.finance_account_summary()
        if body.name == 'finance.recurring_summary':
            if request.query_params:
                raise HTTPException(403, '周期摘要不接受额外选择参数。')
            return hub.read_tools.recurring_summary('finance')
        if body.name == "finance.attention":
            return hub.read_tools.attention("finance")
        if body.name == "finance.spending_analysis":
            return hub.read_tools.spending_analysis()
        if body.name == "finance.spending_metrics":
            return hub.read_tools.spending_metrics()
        if body.name == "finance.receipt.search":
            return hub.read_tools.receipt_search()
        if body.name == "finance.receipt.adjustments":
            return hub.read_tools.receipt_adjustments()
        return hub.read_tools.checks("finance")

    @app.post("/api/people/tools/run")
    def people_read_tool(body: ToolCall, request: Request):
        auth.tool(request, "people")
        if body.arguments or body.name not in {"people.review_checks", "people.attention", "people.time_summary", "people.recurring_summary", "people.recruitment_summary", "people.payroll_summary"}:
            raise HTTPException(403, "此助手只支持查看人事待核对事项、主动提醒或只读年度事项摘要。")
        if body.name == 'people.payroll_summary':
            if request.query_params:
                raise HTTPException(403, '工资资料摘要不接受额外选择参数。')
            with auth.lock:
                auth.tool(request, 'people')
                result = hub.read_tools.payroll_summary()
                auth.tool(request, 'people')
                return result
        if body.name == 'people.recruitment_summary':
            if request.query_params:
                raise HTTPException(403, '招聘摘要不接受额外选择参数。')
            with auth.lock:
                auth.tool(request, 'people')
                result=hub.read_tools.recruitment_summary()
                auth.tool(request, 'people')
                return result
        if body.name == 'people.recurring_summary':
            if request.query_params:
                raise HTTPException(403, '周期摘要不接受额外选择参数。')
            return hub.read_tools.recurring_summary('people')
        if body.name == "people.attention":
            return hub.read_tools.attention("people")
        if body.name == "people.time_summary":
            return hub.read_tools.time_summary()
        return hub.read_tools.checks("people")

    # Extend only the new summary name; every legacy legal tool keeps its
    # existing native implementation, authorization and exact response.
    legacy_legal_tool = next(route.endpoint for route in legal.tools.routes
                             if route.path == '/api/legal/tools/run' and 'POST' in route.methods)

    @app.post('/api/legal/tools/run')
    def legal_recurring_tool(body: ToolCall, request: Request):
        if body.name != 'legal.recurring_summary':
            return legacy_legal_tool(body, request)
        auth.tool(request, 'legal')
        if body.arguments or request.query_params:
            raise HTTPException(403, '周期摘要不接受额外选择参数。')
        return hub.read_tools.recurring_summary('legal')

    app.include_router(legal.router)
    app.include_router(legal.milestones.router)
    app.include_router(legal.milestones.financial.router)
    app.include_router(legal.execution.router)
    app.include_router(legal.document_versions.router)
    app.include_router(legal.milestones.renewal.router)
    app.include_router(legal.tools)
    app.include_router(LegalDocumentIntake(legal, auth, extract_legal_labels, mode=mode).router)
    app.include_router(LegalRiskReview(legal, auth, mode=mode).router)
    app.include_router(LegalRevisionDiff(legal, auth, mode=mode).router)
    app.include_router(LegalLibrary(legal, auth, mode=mode).router)
    legal_resolutions = LegalResolution(legal, auth)
    app.include_router(legal_resolutions.router)
    app.include_router(labor_contracts.router)
    app.include_router(people.router)
    app.include_router(AssetInventoryArchive(people, auth, mode=mode).router)
    app.include_router(RecruitmentWorklist(people, auth).router)
    app.include_router(candidate_private.router)
    app.state.candidate_private_materials = candidate_private
    app.include_router(people.offboarding_expenses.router)
    app.include_router(people.offboarding_settlement.router)
    app.include_router(people.offboarding_settlement.check_router)
    app.include_router(people.tools)
    app.include_router(cashbook.router)
    app.include_router(BankReconciliationArchive(cashbook, auth).router)
    app.state.cashbook = cashbook
    finance_forecast = FinanceForecast(cashbook, auth)
    app.include_router(finance_forecast.router)
    app.state.finance_forecast = finance_forecast
    # Test hooks hold service instances, not a merged database or a shared data index.
    app.state.domains = {"legal": legal, "people_admin": people}
    app.state.auth = auth
    from finance_operations.workflow_actions import FinanceWorkflowActions
    from legal_domain.workflow_actions import LegalWorkflowActions
    from core.admin_workflow_actions import AdminWorkflowActions
    from core.payroll_workflow import PeoplePayrollActions
    workflows = WorkflowAPI(root, auth, today, mode=mode, business=PeoplePayrollActions(people),
                            admin_business=AdminWorkflowActions(people),
                            finance_business=FinanceWorkflowActions(cashbook), legal_business=LegalWorkflowActions(legal))
    app.include_router(workflows.router)
    app.state.workflows = workflows.domains
    app.state.workflow_schedules = workflows.schedules
    harness_case_tools = HarnessCaseTools(auth, workflows.domains, mode=mode)
    app.include_router(harness_case_tools.router)
    app.state.harness_case_tools = harness_case_tools
    harness_sessions=HarnessSessions(root,auth,harness_case_tools,mode=mode,factory=harness_factory,model_gateway=model_gateway)
    app.include_router(harness_sessions.router)
    app.state.harness_sessions=harness_sessions
    harness_cloud=HarnessCloudBroker(harness_sessions)
    app.include_router(harness_cloud.router)
    reminders = ReminderRunner(workflows.domains, reminder_interval, native={'people': people.employment, 'admin': people.assets, 'legal': legal.milestones}, additional=[people.recruitment,people.time_requests,people.leave_balances,people.payroll,people.stock,people.seals,people.meetings,people.renewals,people.documents,people.service_requests,PurchaseFollowup(people),labor_contracts,legal_resolutions,cashbook.obligations,cashbook.reimbursements,cashbook.handovers,*workflows.schedules.values()])
    app.state.reminders = reminders
    reminders.hooks.append(('hr_movements', office_hr_movements.advance))
    reminders.hooks.append(('hr_certificates', office_hr_certificates.advance))
    app.include_router(reminders.router(auth))
    if receipt_inbox is None and finance_url:
        receipt_inbox = ReceiptInboxGateway(finance_url, root / "identity" / "finance-account.json")
    hub = AgentHub(root, auth, legal, people, workflows.domains, cashbook=cashbook, mode=mode,
                   knowledge_url=knowledge_url, knowledge_root=knowledge_root,
                   knowledge_transport=knowledge_transport,
                   local_model_origin=local_model_origin, local_model_id=local_model_id,
                   local_model_transport=local_model_transport, reminders=reminders,
                   model_gateway=model_gateway,
                   receipt_inbox=receipt_inbox, funds_forecast=finance_forecast)
    erp.bind_integrations(workflows=workflows.domains, reminders=reminders)
    office_workflows.bind(workflows.domains, reminders)
    app.include_router(hub.router)
    app.state.agent_hub = hub
    app.include_router(LegalFactCandidates(legal, auth, lambda: hub.local_model).router)
    semantic_reviews = LegalSemanticReview(legal, auth, lambda: hub.local_model)
    app.include_router(semantic_reviews.router)
    app.state.legal_semantic_review = semantic_reviews
    orchestrator = AgentOrchestrator(root / "agent" / "audit.jsonl")
    app.state.agent_orchestrator = orchestrator
    step_proposals = HarnessStepProposals(harness_sessions, orchestrator, auth)
    app.include_router(step_proposals.router)
    app.state.harness_step_proposals = step_proposals

    def require_standard_proposal(proposal_id):
        if orchestrator.get_proposal(proposal_id)['intent'] in WORKFLOW_STEP_INTENTS:
            raise HTTPException(409, '请在对话的步骤建议中填写本人核对依据并继续办理。')

    def execute_agent_workflow(proposal: dict, approved_by: str) -> dict:
        engine = workflows.domains[proposal["domain"]]
        template = engine.template(proposal["payload"]["template_id"])
        definition = template["data"]["definition"]
        bound = any(step.get("action", "record") != "record" for step in definition["steps"])
        subject_id = proposal["payload"].get("subject_id")
        if bound and not subject_id:
            raise ValueError("此流程需要关联办理对象，请先选择。")
        subject_id = agent_workflow_subject(engine, definition, subject_id)
        body = CaseCreate(
            key="agent-sop-" + proposal["id"], template_id=template["id"],
            title=definition["name"] + " · " + proposal["id"][:8],
            subject_id=subject_id, materials={}, synthetic=mode == "synthetic-only",
        )
        row = engine.create_case(body, approved_by)
        saved = engine.case(row["id"])
        if saved["data"]["template_id"] != template["id"]:
            raise ValueError("办理记录未通过核对，请刷新后重试。")
        return {"case_id": saved["id"], "template_id": template["id"]}
    readiness = ProductionReadiness.from_env(root)
    app.state.production_readiness = readiness
    # Invalid enabled controls leave the cloud path unavailable, never an
    # unaccounted fallback. The same gateway serves advice and monitoring.
    monitoring = RuntimeMonitoring(root, mode, reminders=reminders, readiness=readiness,
                                   model_gateway=model_gateway, model_gateway_error=model_gateway_error)
    app.state.monitoring = monitoring
    app.state.model_gateway = model_gateway
    monitoring_state = MonitoringAlertState(root)
    app.state.monitoring_state = monitoring_state
    release = ReleaseInfo(BASE)
    app.state.release = release

    @app.post("/api/agent-runs/proposals", dependencies=[Depends(auth.write)])
    def propose_agent(body: ProposalInput, identity=Depends(auth.write)):
        if body.intent in WORKFLOW_STEP_INTENTS:
            raise HTTPException(409, '请从当前对话的明确步骤建议开始办理。')
        if body.intent == body.domain + ".workflow.start":
            engine = workflows.domains.get(body.domain)
            if engine is None:
                raise ValueError("没有找到该职能，请重新选择。")
            template_id = body.payload.get("template_id")
            if isinstance(template_id, str):
                template = engine.template(template_id)
                if template["data"]["status"] != "active":
                    raise ValueError("流程模板未启用，请重新选择。")
        return orchestrator.propose(body.domain, body.intent, body.payload, request_key=body.request_key, actor=identity["username"])

    @app.get("/api/agent-runs/proposals", dependencies=[Depends(auth.read)])
    def open_agent_proposals():
        items = orchestrator.open_proposals()
        for item in items:
            if item["intent"] != item["domain"] + ".workflow.start":
                continue
            engine = workflows.domains[item["domain"]]
            try:
                template = engine.template(item["payload"]["template_id"])
                item["template_name"] = template["data"]["definition"]["name"]
                item["template_active"] = template["data"]["status"] == "active"
                subject_id = item["payload"].get("subject_id")
                if subject_id:
                    try:
                        subject_id = agent_workflow_subject(engine, template['data']['definition'], subject_id)
                        item["subject_label"] = next((subject["label"] for subject in agent_workflow_subjects(engine)
                                                      if subject["id"] == subject_id), "办理对象已变化")
                    except (Missing, Conflict, ValueError):
                        item["subject_label"] = "办理对象已变化，请重新核对"
            except Missing:
                item["template_name"] = "模板已变化"
                item["template_active"] = False
        return items

    @app.post("/api/agent-runs/proposals/{proposal_id}/approve", dependencies=[Depends(auth.write)])
    def approve_agent(proposal_id: str, body: ApprovalInput, identity=Depends(auth.write)):
        require_standard_proposal(proposal_id)
        if body.approver is not None and body.approver != identity["username"]:
            raise HTTPException(403, "请使用当前登录账户确认，不支持代他人批准。")
        return orchestrator.approve(proposal_id, approver=identity["username"])

    @app.get("/api/agent-runs/workflow-handoff", dependencies=[Depends(auth.read)])
    def read_workflow_handoff(request: Request, proposal_id: UUID | None = None, request_key: UUID | None = None):
        """Recover exact opaque references after a lost reply; never approve or execute."""
        if (proposal_id is None) == (request_key is None):
            raise HTTPException(422, '请只选择一条需要核对的建议或原请求。')
        with auth.lock:
            auth.read(request)
            row = (orchestrator.get_proposal(str(proposal_id)) if proposal_id is not None
                   else orchestrator.find_request(str(request_key)))
            if row is None:
                return {'found': False, 'read_only': True, 'proposal': None, 'receipt': None, 'case': None}
            if row['intent'] != row['domain'] + '.workflow.start':
                raise HTTPException(409, '请到这条建议所属的办理页面核对，不支持在这里接续。')
            engine = workflows.domains[row['domain']]
            receipt = orchestrator.saved_result(row['id'])
            if (row['status'] == 'executed') != (receipt is not None):
                raise HTTPException(409, '建单回执尚未通过核对，请保留原建议并检查记录，不要重新建单。')
            case_summary = None
            if receipt is not None:
                business = receipt.get('business_result')
                if (receipt.get('proposal_id') != row['id'] or receipt.get('domain') != row['domain']
                        or receipt.get('intent') != row['intent'] or receipt.get('status') != 'executed'
                        or not isinstance(business, dict) or not isinstance(business.get('case_id'), str)
                        or business.get('template_id') != row['payload']['template_id']):
                    raise HTTPException(409, '建单回执与原建议不一致，请保留原建议并核对记录。')
                try:
                    if str(UUID(business['case_id'])) != business['case_id']:
                        raise ValueError()
                    case = engine.case(business['case_id'])
                except (Missing, ValueError, TypeError):
                    raise HTTPException(409, '回执对应的事项尚未通过核对，请保留原建议并检查记录。') from None
                if case['id'] != business['case_id'] or case['data']['template_id'] != row['payload']['template_id']:
                    raise HTTPException(409, '回执对应的流程不一致，请保留原建议并检查记录。')
                case_summary = {'id': case['id'], 'title': case['data']['title'], 'status': case['data']['status'],
                                'version': case['version'], 'template_id': case['data']['template_id']}
            try:
                selected_template = engine.template(row['payload']['template_id'])
                template_meta = {'template_name': selected_template['data']['definition']['name'],
                                 'template_active': selected_template['data']['status'] == 'active',
                                 'template_revision': selected_template['data']['revision']}
            except Missing:
                template_meta = {'template_name': '流程模板待核对', 'template_active': False, 'template_revision': None}
            public = {key: row[key] for key in ('id', 'domain', 'intent', 'payload', 'version', 'status', 'approved_by')}
            auth.read(request)
            return {'found': True, 'read_only': True, 'proposal': {**public, **template_meta},
                    'receipt': receipt, 'case': case_summary}

    @app.post("/api/agent-runs/proposals/{proposal_id}/cancel", dependencies=[Depends(auth.write)])
    def cancel_agent(proposal_id: str, identity=Depends(auth.write)):
        require_standard_proposal(proposal_id)
        return orchestrator.cancel(proposal_id, actor=identity["username"])

    @app.post("/api/agent-runs/proposals/{proposal_id}/execute", dependencies=[Depends(auth.write)])
    def execute_agent(proposal_id: str, identity=Depends(auth.write)):
        require_standard_proposal(proposal_id)
        return orchestrator.execute(proposal_id, executor=identity["username"], business_executor=execute_agent_workflow)

    @app.get("/api/agent-runs/audit", dependencies=[Depends(auth.read)])
    def agent_audit():
        return {"events": orchestrator.audit(), "verified": True}

    @app.get("/api/production/readiness", dependencies=[Depends(auth.read)])
    def production_readiness():
        """Return local production gates without exposing secrets or source data."""
        if mode == "production":
            allowed = (list(model_gateway.config.cloud_domains)
                       if model_gateway is not None and model_gateway.config.provider == "siliconflow" else [])
            return {"mode": mode, "runtime_implemented": True, "ready": False,
                    "acceptance": "pending-center-host-validation",
                    "local_domains": [domain for domain in ("legal", "people", "admin") if domain not in allowed],
                    "allowed_cloud_domains": allowed,
                    "finance_process_configured": bool(finance_url), "cloud_request_tested": False,
                    "source": "local-read-only"}
        return readiness.snapshot()

    @app.get("/api/system/monitoring", dependencies=[Depends(auth.read)])
    def system_monitoring():
        """Return actionable local runtime health without exposing private paths."""
        try:
            return monitoring_state.observe(monitoring.snapshot())
        except MonitoringStateError:
            raise HTTPException(503, "运行监控确认记录暂时无法读取，请保留现有资料并联系维护者。") from None

    @app.post("/api/system/monitoring/alerts/{alert_id}/acknowledge", dependencies=[Depends(auth.write)])
    def acknowledge_monitoring_alert(alert_id: str, body: MonitoringAcknowledgement,
                                     identity=Depends(auth.write)):
        """Record that the owner has seen one exact active runtime alert."""
        try:
            return monitoring_state.acknowledge(monitoring.snapshot(), alert_id, body.alert_key,
                                                identity["username"])
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except MonitoringStateError:
            raise HTTPException(503, "运行监控确认记录暂时无法保存，请保留现有资料并联系维护者。") from None

    @app.get("/api/system/notifications", dependencies=[Depends(auth.read)])
    def system_notifications(unread_only: bool = False):
        """Return the local, bounded monitoring notification inbox."""
        try:
            return monitoring_state.notifications(unread_only=unread_only)
        except MonitoringStateError:
            raise HTTPException(503, "运行监控通知暂时无法读取，请保留现有资料并联系维护者。") from None

    @app.post("/api/system/notifications/{notification_id}/read", dependencies=[Depends(auth.write)])
    def read_system_notification(notification_id: str, body: MonitoringNotificationRead,
                                 identity=Depends(auth.write)):
        """Mark one notification read without changing its underlying alert."""
        try:
            return monitoring_state.read_notification(notification_id, identity["username"])
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except MonitoringStateError:
            raise HTTPException(503, "运行监控通知暂时无法保存，请保留现有资料并联系维护者。") from None

    @app.get("/api/system/release", dependencies=[Depends(auth.read)])
    def system_release():
        """Return the authenticated, read-only release identity and recent history."""
        return release.snapshot()

    @app.get("/api/system/release/history", dependencies=[Depends(auth.read)])
    def system_release_history():
        """Return validated, redacted upgrade/rollback records only."""
        return release.history()

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        # Keep only the known, stricter policy for native attachment downloads.
        # An arbitrary response policy must never weaken the workbench policy.
        download_policy = "sandbox; default-src 'none'"
        retained_download_policy = (response.headers.get("Content-Security-Policy") == download_policy
            and response.headers.get("Content-Disposition", "").split(";", 1)[0].strip().lower() == "attachment")
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Content-Security-Policy": download_policy if retained_download_policy else
                "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"})
        return response

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(Missing)
    async def missing(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ApprovalRequired)
    async def approval_required(request, exc):
        return JSONResponse({"detail": "这项操作需要你先明确批准。"}, status_code=409)

    @app.exception_handler(ProposalNotFound)
    async def proposal_missing(request, exc):
        return JSONResponse({"detail": "这条助手建议已不存在，请重新获取。"}, status_code=404)

    @app.exception_handler(ExecutionUnavailable)
    async def execution_unavailable(request, exc):
        return JSONResponse({"detail": "自动办理尚未接通，已保留你的批准，请到对应职能页面继续办理。"}, status_code=409)

    @app.exception_handler(ExecutionUncertain)
    async def execution_uncertain(request, exc):
        return JSONResponse({"detail": "办理记录可能已建立，但确认未完成。请不要新建相同建议；重启工作台后继续原建议，并核对流程记录。"}, status_code=503)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        message = str(exc)
        if not any("\u4e00" <= char <= "\u9fff" for char in message) or len(message) > 250:
            message = "内容未能保存，请检查必填信息后重试。"
        return JSONResponse({"detail": message}, status_code=422)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        if request.url.path.startswith('/api/workflows/'):
            messages = {error.get('msg', '') for error in exc.errors()}
            message = next((text for text in sorted(TEMPLATE_ERRORS) if 'Value error, ' + text in messages),
                           '请核对材料、步骤名称、日期和金额后重试。')
            return JSONResponse({'detail': message}, status_code=422)
        return JSONResponse({"detail": "请核对必填项、日期和金额后重试。"}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        # No exception, input or path is reflected to the browser.
        if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
            # Lock wait exceeded: nothing was committed, the request may simply be retried.
            return JSONResponse({"detail": "系统正忙，本次操作未保存，请稍后重试。"}, status_code=503,
                                headers={"Retry-After": "2"})
        return JSONResponse({"detail": "操作未完成，请刷新重试；已有记录不会因此删除。"}, status_code=500)

    @app.get("/health")
    def health():
        # Keep unauthenticated liveness diagnostics consistent with the
        # authenticated release identity without exposing manifest details.
        release_snapshot = release.snapshot()
        return {"application": "function-agents-integration", "version": release_snapshot["version"],
                "release_status": release_snapshot["status"], "mode": mode}

    @app.get("/api/runtime")
    def runtime():
        domains = list(model_gateway.config.cloud_domains) if model_gateway else []
        return {"mode": mode, "real_data": mode == "production", "cloud_domains": domains,
                "synthetic_identity_fixture": bool(getattr(app.state, 'office_demo', False)),
                "legal_people_admin_processing": ('explicit-domain-and-request-consent'
                    if any(domain in domains for domain in ('legal','people','admin')) else 'local-only'),
                "model_enabled": bool(model_gateway and model_gateway.config.provider != 'disabled'),
                "automatic_business_actions": False, "identity_mode": auth.identity_mode,
                "sso_login_url": "/api/identity/start" if auth.identity_mode == "platform" else None}

    @app.post("/api/account/password")
    def change_password(body: PasswordChange, request: Request):
        with auth.lock:
            auth.write(request)
            auth.change_password(body.old_password, body.new_password, request.client.host if request.client else "local")
        harness_sessions.close_all()
        response = JSONResponse({"message": "密码已修改，请用新密码重新登录。"})
        response.delete_cookie(auth.cookie_name)
        return response

    @app.post("/api/login")
    def login(body: Credentials, request: Request):
        auth.origin(request)
        cookie, csrf = auth.login(body.username, body.password, request.client.host if request.client else "local")
        response = JSONResponse({"csrf": csrf})
        response.set_cookie(auth.cookie_name, cookie, httponly=True, samesite="strict", max_age=28800)
        return response

    @app.get("/api/session")
    def session(request: Request):
        identity = auth.read(request)
        result = {"csrf": identity["csrf"], "username": identity["username"]}
        if auth.identity_mode == "platform":
            result.update(identity_mode="platform", display_name=identity["display_name"], roles=identity["roles"])
        return result

    @app.post("/api/logout")
    def logout(request: Request):
        with auth.lock:
            entry = auth.logout_identity(request)
            sid = request.state.sid
            auth.sessions.pop(sid, None)
        # Harness uses manager -> authority lock order; close outside auth.lock.
        harness_sessions.close_sid(sid)
        body = {"message": "已退出登录。"}
        provider_logout = getattr(app.state, "identity_logout_url", None)
        if provider_logout is not None:
            next_url = provider_logout(entry.get("_id_token", ""))
            if next_url:
                body["next"] = next_url
        response = JSONResponse(body)
        response.delete_cookie(auth.cookie_name)
        return response

    @app.post("/api/tools/token/{domain}")
    def token(domain: str, request: Request):
        return {"token": auth.issue_tool(request, domain)}

    @app.get("/api/finance", dependencies=[Depends(auth.read)])
    def finance():
        if not finance_url:
            return {"running": False, "url": None, "message": "票据工作台尚未启动，请使用联合启动脚本。"}
        try:
            with httpx.Client(timeout=2, trust_env=False, follow_redirects=False) as client:
                response = client.get(finance_url + "/runtime/health")
                running = response.status_code == 200 and response.json().get("instance_id") == finance_instance
        except (httpx.HTTPError, ValueError):
            running = False
        return {"running": running, "url": (finance_public_url or finance_url) if running else None,
                "message": "票据工作台已启动，需独立登录。" if running else "票据工作台未就绪，请检查联合启动窗口。"}

    app.mount("/static", StaticFiles(directory=BASE / "web"), name="static")

    @app.get("/")
    def index():
        return FileResponse(BASE / "web/index.html")
    return app
