import { createBridge } from './bridge';
import { WorkflowWorkspace } from './pages/WorkflowWorkspace';
import { WorkflowTemplateAction, WorkflowTemplateEditor, WorkflowTemplateView } from './pages/WorkflowTemplate';
import { WorkflowNewCase } from './pages/WorkflowNewCase';
import { WorkflowCase } from './pages/WorkflowCase';
import { WorkflowCaseForm } from './pages/WorkflowCaseForm';
import { WorkflowEntry } from './pages/WorkflowEntry';
import { WorkflowHandover } from './pages/WorkflowHandover';
import { WorkflowHistory } from './pages/WorkflowHistory';
import { LegalCommand, LegalDocumentForm, LegalPreview, LegalRecord, LegalSource } from './pages/Legal';
import { LegalLibrary, LegalLibraryDecision, LegalLibraryDetail, LegalLibraryEditor } from './pages/LegalLibrary';
import { LegalResolutionDetail, LegalResolutionForm, LegalResolutions } from './pages/LegalResolution';
import { LaborContractEnd, LaborContractLink, LaborContracts } from './pages/LaborContracts';
import { SealCommand, SealCreate, SealDetail, Seals } from './pages/Seals';
import { RenewalCommand, RenewalCreate, RenewalDetail, Renewals } from './pages/Renewals';
import { MeetingDetail, MeetingForm, MeetingPeople, Meetings } from './pages/Meetings';
import { FinanceAccountDetail, FinanceAccountForm, FinanceAccounts } from './pages/FinanceAccounts';
import { CashAction, Cashbook, CashCorrect, CashDetail, CashNew, CashPurchase, CashUpload } from './pages/Cashbook';
import { BankAction, BankBatch, BankImports, BankMapping, BankPreview, BankRow, BankUpload } from './pages/Bank';
import { Reimbursement, ReimbursementAction, ReimbursementEdit, ReimbursementReceipt, Reimbursements, ReimbursementUpload } from './pages/Reimbursements';
import { ObligationAction, ObligationDetail, ObligationEdit, Obligations, ObligationUpload } from './pages/Obligations';
import { BillingForm, BillingPreview, BillingUnlink } from './pages/SubscriptionBilling';
import { DocumentCommand, DocumentCreate, DocumentDetail, Documents } from './pages/DocumentArchive';
import { OfficeFlowCase, OfficeFlowConversation, OfficeFlowForm, OfficeFlowReports, OfficeFlowSource, OfficeWorkflows } from './pages/OfficeWorkflows';
import { ReminderDetail, ReminderForm, Reminders } from './pages/Reminders';
import { PolicyFields, WorkflowPolicyLinks } from './pages/WorkflowPolicyLinks';
import { RecurringForm, RecurringPeriod, RecurringSchedule, WorkflowRecurring } from './pages/WorkflowRecurring';
import { AccessRoles } from './pages/AccessRoles';
import { BudgetForm } from './pages/BudgetForm';
import { EmployeeAdvanceSourceForm } from './pages/EmployeeAdvanceSourceForm';
import { SocialPayrollForm } from './pages/SocialPayrollForm';
import { PayrollAccountingForm } from './pages/PayrollAccountingForm';
import { ServiceForm } from './pages/ServiceForm';
import { PurchaseChangeForm } from './pages/PurchaseChangeForm';
import { ServiceCashForm } from './pages/ServiceCashForm';
import { PurchaseAdvanceForm } from './pages/PurchaseAdvanceForm';
import { SettlementAdjustmentForm } from './pages/SettlementAdjustmentForm';
import { ObligationConclusionForm } from './pages/ObligationConclusionForm';
import { CashAccountingForm } from './pages/CashAccountingForm';
import { SalesForm } from './pages/SalesForm';
import { PurchaseForm } from './pages/PurchaseForm';
import { PayableForm } from './pages/PayableForm';
import { StockForm } from './pages/StockForm';
import { AssetForm } from './pages/AssetForm';
import { FinanceForm } from './pages/FinanceForm';
import { SetupForm } from './pages/SetupForm';
import { PeriodSourceForm, PeriodSourceView } from './pages/PeriodSources';
import { BusinessDetail } from './pages/BusinessDetail';
import { Dictionary } from './pages/Dictionary';
import { EmployeeArchive } from './pages/EmployeeArchive';
import { Movements } from './pages/Movements';
import { Travel } from './pages/Travel';
import { Assignments, Rewards, Violations } from './pages/Conduct';
import { Certificates } from './pages/Certificates';
import { Policies } from './pages/Policies';
import { Templates } from './pages/Templates';
import { TravelReference } from './pages/TravelReference';
import { PeopleWorkspace } from './pages/PeopleWorkspace';
import { BusinessWorkspace } from './pages/BusinessWorkspace';
import { Inventory } from './pages/Inventory';
import { Workbench } from './pages/Workbench';
import './styles.css';

// Pages listed here are rendered by React; every other page stays on the
// classic modules until it is migrated.
window.ErpReact = createBridge({
  'office-work': Workbench,
  'office-inventory': Inventory,
  // 业务办理: the page body (profile, groups, tabs and every tab), hosted by web/office_business.js into #content.
  'office-business': BusinessWorkspace,
  // Rendered inside the classic #detail dialog when a business record is opened.
  'office-business-detail': BusinessDetail,
  // 流程办理: domain switch, tabs, case and template lists and the review, hosted by web/workflows.js into #content.
  'workflows': WorkflowWorkspace,
  // 流程模板 detail, editor and publish/review/retire form, mounted by web/workflows.js into the #detail dialog.
  'workflow-template': WorkflowTemplateView,
  'workflow-template-editor': WorkflowTemplateEditor,
  'workflow-template-action': WorkflowTemplateAction,
  // 新建办理, mounted by web/workflows.js into the #detail dialog (submitted by its #wf-create listener).
  'workflow-new-case': WorkflowNewCase,
  // 办理详情 (steps, materials, incidents, closeout check, feedback), mounted by web/workflows.js into the #detail dialog.
  'workflow-case': WorkflowCase,
  // The forms opened from 办理详情 (step, deadline, upload, materials, binding, incidents, feedback).
  'workflow-case-form': WorkflowCaseForm,
  'workflow-history': WorkflowHistory,
  'workflow-entry': WorkflowEntry,
  'workflow-handover': WorkflowHandover,
  'workflow-recurring': WorkflowRecurring,
  'workflow-recurring-schedule': RecurringSchedule,
  'workflow-recurring-period': RecurringPeriod,
  'workflow-recurring-form': RecurringForm,
  'workflow-policy-links': WorkflowPolicyLinks,
  'workflow-policy-fields': PolicyFields,
  'reminders': Reminders,
  'reminder-detail': ReminderDetail,
  'reminder-form': ReminderForm,
  'office-workflows': OfficeWorkflows,
  'office-flow-source': OfficeFlowSource,
  'office-flow-case': OfficeFlowCase,
  'office-flow-reports': OfficeFlowReports,
  'office-flow-conversation': OfficeFlowConversation,
  'office-flow-form': OfficeFlowForm,
  // 合同履约 (web/legal.js): 履约清单与各办理表单, inside the classic #detail dialog.
  'legal-record': LegalRecord,
  'legal-source': LegalSource,
  'legal-document-form': LegalDocumentForm,
  'legal-command': LegalCommand,
  'legal-preview': LegalPreview,
  // 合同模板与标准条款库 (web/legal_library.js).
  'legal-library': LegalLibrary,
  'legal-library-detail': LegalLibraryDetail,
  'legal-library-editor': LegalLibraryEditor,
  'legal-library-decision': LegalLibraryDecision,
  // 解除 / 争议 / 例外记录 (web/legal_resolution.js).
  'legal-resolutions': LegalResolutions,
  'legal-resolution-detail': LegalResolutionDetail,
  'legal-resolution-form': LegalResolutionForm,
  // 劳动合同 (web/labor_contracts.js).
  'labor-contracts': LaborContracts,
  'labor-contract-link': LaborContractLink,
  'labor-contract-end': LaborContractEnd,
  // 用印与文件档案 (web/seals.js).
  'seals': Seals,
  'seal-create': SealCreate,
  'seal-detail': SealDetail,
  'seal-command': SealCommand,
  // 文件档案与借阅 (web/documents.js).
  'documents': Documents,
  'document-create': DocumentCreate,
  'document-detail': DocumentDetail,
  'document-command': DocumentCommand,
  // 财务账户、收付款、应收应付 (web/finance_accounts.js, web/cashbook.js, web/obligations.js).
  'finance-accounts': FinanceAccounts,
  'finance-account-detail': FinanceAccountDetail,
  'finance-account-form': FinanceAccountForm,
  'cashbook': Cashbook,
  'cash-detail': CashDetail,
  'cash-purchase': CashPurchase,
  'cash-new': CashNew,
  'cash-correct': CashCorrect,
  'cash-upload': CashUpload,
  'cash-action': CashAction,
  'bank': BankImports,
  'bank-batch': BankBatch,
  'bank-row': BankRow,
  'bank-upload': BankUpload,
  'bank-mapping': BankMapping,
  'bank-preview': BankPreview,
  'bank-action': BankAction,
  'reimbursements': Reimbursements,
  'reimbursement-detail': Reimbursement,
  'reimbursement-edit': ReimbursementEdit,
  'reimbursement-action': ReimbursementAction,
  'reimbursement-upload': ReimbursementUpload,
  'reimbursement-receipt': ReimbursementReceipt,
  'obligations': Obligations,
  'obligation-detail': ObligationDetail,
  'obligation-edit': ObligationEdit,
  'obligation-action': ObligationAction,
  'obligation-upload': ObligationUpload,
  // 会议决议 (web/meetings.js).
  'meetings': Meetings,
  'meeting-detail': MeetingDetail,
  'meeting-people': MeetingPeople,
  'meeting-form': MeetingForm,
  // 续期与办公订阅 (web/renewals.js), 订阅账单 (web/subscription_billing.js).
  'renewals': Renewals,
  'renewal-create': RenewalCreate,
  'renewal-detail': RenewalDetail,
  'renewal-command': RenewalCommand,
  'subscription-billing-form': BillingForm,
  'subscription-billing-preview': BillingPreview,
  'subscription-billing-unlink': BillingUnlink,
  // 预算表单, opened by office_business_forms.js inside the classic #detail dialog.
  'office-business-budget-form': BudgetForm,
  // 员工借款来源办理 (报销核销、工资抵扣、采用旧借款), opened through OfficeBusinessUI.openAdvanceSource.
  'office-business-advance-source-form': EmployeeAdvanceSourceForm,
  // 社保公积金规则、参保基数、缴费批次与缴费结果, opened by office_business_forms.js.
  'office-business-social-form': SocialPayrollForm,
  'office-business-payroll-accounting-form': PayrollAccountingForm,
  'office-business-service-form': ServiceForm,
  'office-business-purchase-change-form': PurchaseChangeForm,
  'office-business-service-cash-form': ServiceCashForm,
  'office-business-purchase-advance-form': PurchaseAdvanceForm,
  'office-business-settlement-form': SettlementAdjustmentForm,
  'office-business-conclusion-form': ObligationConclusionForm,
  'office-business-cash-form': CashAccountingForm,
  'office-business-sales-form': SalesForm,
  'office-business-purchase-form': PurchaseForm,
  'office-business-payable-form': PayableForm,
  'office-business-stock-form': StockForm,
  'office-business-asset-form': AssetForm,
  'office-business-finance-form': FinanceForm,
  'office-business-setup-form': SetupForm,
  'office-business-period-source-form': PeriodSourceForm,
  'office-business-period-source-view': PeriodSourceView,
  // Pure React pages hosted by app.js (REACT_PAGES): roles & grants, dictionary.
  'office-access': AccessRoles,
  'office-dictionary': Dictionary,
  'office-hr-archive': EmployeeArchive,
  'office-hr-movements': Movements,
  'office-hr-travel': Travel,
  'office-hr-assignments': Assignments,
  'office-hr-rewards': Rewards,
  'office-hr-violations': Violations,
  'office-hr-certificates': Certificates,
  'office-hr-policies': Policies,
  'office-hr-templates': Templates,
  // Mounted inside classic dialogs: reimbursement detail (web/office.js) and payroll employee check (web/payroll.js).
  'office-travel-reference': TravelReference,
  // 人员与薪资: the whole page (groups, tabs, deep links), hosted by web/office_people.js into #content.
  'office-people': PeopleWorkspace,
});
document.dispatchEvent(new CustomEvent('erp-react:ready'));
