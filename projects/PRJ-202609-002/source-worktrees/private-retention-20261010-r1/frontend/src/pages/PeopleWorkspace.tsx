import { useEffect, useState } from 'react';
import { checkPeopleSelf, getPeopleProfile, type PeopleProfile } from '../lib/api';
import { message } from './PeopleTime';
import { PeopleTime } from './PeopleTime';
import { PeopleLeave } from './PeopleLeave';
import { PeopleRoster } from './PeopleRoster';
import { PeopleAttendance } from './PeopleAttendance';
import { PeoplePerformance } from './PeoplePerformance';
import { PeopleCompensation } from './PeopleCompensation';
import { PeopleSalarySlips } from './PeopleSalarySlips';
import { PeopleReceipts } from './PeopleReceipts';
import { PeopleAdvances, type AdvanceBusiness } from './PeopleAdvances';
import { PeopleRecruitment } from './PeopleRecruitment';
import { PeopleAccounts, PeopleEmployees } from './PeopleStaff';
import { PeoplePrivate } from './PeoplePrivate';

/** 人员与薪资 page frame: account check, profile, group/tab navigation and in-page deep links.
 *  Hosted by web/office_people.js, which keeps the current tab for the shell's sidebar and breadcrumb. */
export type PeopleTab =
  | 'time' | 'leave' | 'roster' | 'attendance' | 'performance' | 'compensation' | 'salary_slips' | 'payroll_receipts'
  | 'employee_advances' | 'private' | 'recruitment' | 'employees' | 'accounts';
export const LABELS: Record<PeopleTab, string> = {
  time: '请假、加班与考勤更正', leave: '假额与请假归属', roster: '排班计划', attendance: '打卡与日考勤', performance: '绩效与发展',
  compensation: '薪资方案与测算', salary_slips: '工资条与本人核对', payroll_receipts: '实际发生与累计来源', employee_advances: '借款与备用金申请',
  private: '私密资料', recruitment: '招聘与录用', employees: '员工与账号关联', accounts: '职能岗位与操作记录',
};
export const GROUPS: { id: string; label: string; hint: string; keys: PeopleTab[] }[] = [
  { id: 'employee', label: '员工事项', hint: '员工生命周期、假勤和绩效', keys: ['time', 'leave', 'roster', 'attendance', 'performance'] },
  { id: 'payroll', label: '薪资与福利', hint: '薪资核对、工资条和员工借款', keys: ['compensation', 'salary_slips', 'payroll_receipts', 'employee_advances'] },
  { id: 'people-admin', label: '人事管理', hint: '档案、招聘、账号和私密资料', keys: ['recruitment', 'employees', 'accounts', 'private'] },
];
/** First tab when a group is chosen. */
export const GROUP_START: Record<string, PeopleTab> = { employee: 'time', payroll: 'compensation', 'people-admin': 'employees' };

const isStaff = (p: PeopleProfile) => p.operator || p.reviewer || p.admin;
/** Tabs this account may open, in display order (same rules as the classic page). */
export function allowedTabs(p: PeopleProfile): PeopleTab[] {
  return [
    'time', 'leave', 'roster', 'attendance', 'performance', 'compensation', 'salary_slips', 'payroll_receipts', 'employee_advances', 'private',
    ...(isStaff(p) ? ['recruitment' as const] : []), ...(isStaff(p) || p.employee ? ['employees' as const] : []), ...(p.admin ? ['accounts' as const] : []),
  ];
}
/** Fall back like the classic page: hidden tabs go to 请假、加班, and a tab outside every visible group goes to that group's first tab. */
export function resolveTab(p: PeopleProfile, want: PeopleTab): PeopleTab {
  let tab = want;
  if ((tab === 'accounts' && !p.admin) || (tab === 'recruitment' && !isStaff(p))) tab = 'time';
  if (tab === 'employees' && !isStaff(p) && !p.employee) tab = 'time';
  const tabs = allowedTabs(p);
  if (!tabs.includes(tab)) tab = tabs[0];
  return tab;
}

/** A deep link: which tab to show and the record or options to open there. */
export type PeopleOpen = { tab: PeopleTab; value?: unknown };

/** Links that leave this page; supplied by the host (they call other classic modules). */
export interface PeopleLinks extends AdvanceBusiness {
  openPayroll?: (batchId?: string) => void;
}

export function PeopleWorkspace({ tab: requested = 'time', open, links = {}, onTab, onProfile }: {
  tab?: PeopleTab; open?: PeopleOpen; links?: PeopleLinks;
  /** Tell the host which tab is showing (sidebar and breadcrumb read it). */
  onTab?: (tab: PeopleTab) => void;
  onProfile?: (profile: PeopleProfile) => void;
}) {
  const [profile, setProfile] = useState<PeopleProfile | null>(null);
  const [error, setError] = useState('');
  const [view, setView] = useState<PeopleOpen>(open ?? { tab: requested });

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        await checkPeopleSelf();
        const p = await getPeopleProfile();
        if (!live) return;
        setProfile(p); onProfile?.(p);
      } catch (err) {
        if (live) setError(message(err, '暂时无法读取当前账号可办理的人事资料，请刷新或联系人事经办核对。'));
      }
    })();
    return () => { live = false; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const tab = profile ? resolveTab(profile, view.tab) : view.tab;
  useEffect(() => { if (profile) onTab?.(tab); }, [profile, tab]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!profile) return <p>正在读取本人及人事岗位可办理资料…</p>;

  const go = (next: PeopleTab, value?: unknown) => setView({ tab: next, value });
  const tabs = allowedTabs(profile);
  const groups = GROUPS.map((g) => ({ ...g, keys: g.keys.filter((k) => tabs.includes(k)) })).filter((g) => g.keys.length);
  const active = groups.find((g) => g.keys.includes(tab)) ?? groups[0];
  const value = view.tab === tab ? view.value : undefined;
  const id = typeof value === 'string' ? value : undefined;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const opt = value as any;

  return (
    <div className="people-workspace">
      <nav className="people-domain-tabs" aria-label="人员域">
        {groups.map((g) => (
          <button key={g.id} type="button" data-group={g.id} aria-pressed={g.id === active.id}
            onClick={() => go(GROUP_START[g.id] && g.keys.includes(GROUP_START[g.id]) ? GROUP_START[g.id] : g.keys[0])}>
            <strong>{g.label}</strong><small>{g.hint}</small>
          </button>
        ))}
      </nav>
      <nav className="business-tabs" aria-label={active.label}>
        {active.keys.map((k) => <button key={k} type="button" data-tab={k} aria-pressed={k === tab} onClick={() => go(k)}>{LABELS[k]}</button>)}
      </nav>
      <p>{profile.employee ? '本人档案：' + profile.employee.data.code + ' · ' + profile.employee.data.name : '当前账号尚未关联员工档案，请管理员在员工名册中核对并关联。'}</p>
      {/* `key` remounts a tab when a new deep link targets it, so its initial-open props take effect. */}
      <div id="office-people-body" key={tab + ':' + JSON.stringify(value ?? null)}>
        {tab === 'time' && <PeopleTime profile={profile} openId={id} />}
        {tab === 'leave' && <PeopleLeave profile={profile} openTime={(x) => go('time', x)} />}
        {tab === 'roster' && <PeopleRoster profile={profile} openPlan={opt} />}
        {tab === 'attendance' && <PeopleAttendance profile={profile} openId={id} openTime={(x) => go('time', x)} openRoster={(kind, x) => go('roster', { kind, id: x })} />}
        {tab === 'performance' && <PeoplePerformance profile={profile} openId={id} />}
        {tab === 'compensation' && <PeopleCompensation profile={profile} open={opt} openReceipt={(kind, x) => go('payroll_receipts', { kind, id: x })} />}
        {tab === 'salary_slips' && <PeopleSalarySlips profile={profile} open={opt} openPayroll={links.openPayroll} />}
        {tab === 'payroll_receipts' && <PeopleReceipts profile={profile} open={opt} openPayroll={links.openPayroll} />}
        {tab === 'employee_advances' && (
          <PeopleAdvances profile={profile} openId={id} openFunding={links.openFunding} openReturn={links.openReturn} openSource={links.openSource} openDocument={links.openDocument} />
        )}
        {tab === 'recruitment' && <PeopleRecruitment profile={profile} openId={id} openEmployee={(x) => go('employees', x)} />}
        {tab === 'employees' && <PeopleEmployees profile={profile} openId={id} openRecruitment={(x) => go('recruitment', x)} />}
        {tab === 'accounts' && <PeopleAccounts />}
        {tab === 'private' && <PeoplePrivate open={opt} />}
      </div>
    </div>
  );
}
