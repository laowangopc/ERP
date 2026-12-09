import { createBridge } from './bridge';
import { AccessRoles } from './pages/AccessRoles';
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
import { PeopleTime } from './pages/PeopleTime';
import { PeopleLeave } from './pages/PeopleLeave';
import { PeopleRoster } from './pages/PeopleRoster';
import { PeopleAttendance } from './pages/PeopleAttendance';
import { PeoplePerformance } from './pages/PeoplePerformance';
import { PeopleCompensation } from './pages/PeopleCompensation';
import { PeopleSalarySlips } from './pages/PeopleSalarySlips';
import { PeopleReceipts } from './pages/PeopleReceipts';
import { PeopleAdvances } from './pages/PeopleAdvances';
import { PeopleRecruitment } from './pages/PeopleRecruitment';
import { PeopleAccounts, PeopleEmployees } from './pages/PeopleStaff';
import { PeoplePrivate } from './pages/PeoplePrivate';
import { BusinessDocuments } from './pages/BusinessDocuments';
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
  // Rendered inside the classic #detail dialog when a business record is opened.
  'office-business-detail': BusinessDetail,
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
  // 人员与薪资 · 假勤事项 tab, mounted by web/office_people.js into #office-people-body.
  'office-people-time': PeopleTime,
  'office-people-leave': PeopleLeave,
  'office-people-roster': PeopleRoster,
  'office-people-attendance': PeopleAttendance,
  'office-people-performance': PeoplePerformance,
  'office-people-compensation': PeopleCompensation,
  'office-people-slips': PeopleSalarySlips,
  'office-people-receipts': PeopleReceipts,
  'office-people-advances': PeopleAdvances,
  'office-people-recruitment': PeopleRecruitment,
  'office-people-employees': PeopleEmployees,
  'office-people-accounts': PeopleAccounts,
  'office-people-private': PeoplePrivate,
});
document.dispatchEvent(new CustomEvent('erp-react:ready'));
