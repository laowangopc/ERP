import { createBridge } from './bridge';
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
import { BusinessDocuments } from './pages/BusinessDocuments';
import { BusinessPayroll } from './pages/BusinessPayroll';
import { BusinessObligations } from './pages/BusinessObligations';
import { BusinessInventoryPosition } from './pages/BusinessInventoryPosition';
import { BusinessOverview } from './pages/BusinessOverview';
import { Inventory } from './pages/Inventory';
import { Workbench } from './pages/Workbench';
import './styles.css';

// Pages listed here are rendered by React; every other page stays on the
// classic modules until it is migrated.
window.ErpReact = createBridge({
  'office-work': Workbench,
  'office-inventory': Inventory,
  // Mounted inside #business-body for the generic document tabs of office_business.js.
  'office-business-documents': BusinessDocuments,
  // 工资准备与结算核对 tab, mounted by office_business.js into #business-body.
  'office-business-payroll': BusinessPayroll,
  // 公司往来与履约 tab, mounted by office_business.js into #business-body.
  'office-business-obligations': BusinessObligations,
  // 库存余额 tab, mounted by office_business.js into #business-body.
  'office-business-inventory': BusinessInventoryPosition,
  // 经营核对总览 tab, mounted by office_business.js into #business-body.
  'office-business-overview': BusinessOverview,
  // Rendered inside the classic #detail dialog when a business record is opened.
  'office-business-detail': BusinessDetail,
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
