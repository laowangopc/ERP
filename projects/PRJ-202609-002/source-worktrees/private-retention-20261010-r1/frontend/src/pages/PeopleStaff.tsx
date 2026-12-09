import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, listAssignments, listPrincipals, listStaffEmployees, peopleWrite,
  type HistoryEvent, type PeopleProfile, type Principal, type StaffAssignment, type StaffEmployee,
} from '../lib/api';
import { EmploymentDetail } from './PeopleEmployment';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 员工与账号关联 and 职能岗位与操作记录 (replace renderEmployees/renderAccounts in web/office_people.js). */
export const EMPLOYEE_STATES: Record<string, string> = { active: '在职', onboarding: '入职办理', offboarding: '离职办理', departed: '已离职' };
export const DOMAINS: Record<string, string> = {
  people: '人事', people_private: '人事私密资料', performance: '绩效', payroll: '薪资', employee_finance: '员工资金', legal: '法务', admin: '行政',
};
const LEVELS: Record<string, string> = { operator: '经办', reviewer: '审批' };
const SAVED = '本次办理已保存，原记录与历史继续保留。';
const CONFIRM = '我已核对本次人员、账号或业务事实';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const actorLabel = (x: Principal) => x.display_name + ' · ' + x.actor.slice(-8);

function History({ title, events, onClose }: { title: string; events: HistoryEvent[]; onClose: () => void }) {
  return (
    <section className="panel" aria-label={title}>
      <header className="movement-detail-head"><h3>{title}</h3><button type="button" className="quiet" onClick={onClose}>关闭</button></header>
      <table className="business-table"><thead><tr><th>记录时间</th><th>办理人</th><th>处理说明</th></tr></thead><tbody>
        {events.length === 0 && <tr><td colSpan={3}>暂无记录。</td></tr>}
        {events.map((x, i) => <tr key={i}><td>{x.at}</td><td>{x.actor?.display_name || '原记录'}</td><td>{x.reason}</td></tr>)}</tbody></table>
    </section>
  );
}

/** Principals who have signed in once; the bind and assignment forms pick from them. */
function usePrincipals() {
  const [items, setItems] = useState<Principal[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { listPrincipals().then((x) => setItems(x.items)).catch((err) => setError(message(err))); }, []);
  return { items, error };
}

function NewEmployee({ mode, onCancel, onDone }: { mode: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const [v, setV] = useState({
    code: (mode === 'production' ? 'EMP-' : 'TEST-EMP-') + crypto.randomUUID().replaceAll('-', '').slice(0, 8), name: '', role: '', start: today(), probation_end: today(),
  });
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  return (
    <WriteForm confirm={CONFIRM} label="登记员工档案" onCancel={onCancel} onDone={onDone} submit={(reason) => peopleWrite('/employees', 0, reason, v).then(() => undefined)}>
      <label>工号<input required maxLength={39} value={v.code} onChange={text('code')} /></label>
      <label>姓名<input required maxLength={80} value={v.name} onChange={text('name')} /></label>
      <label>岗位<input required maxLength={60} value={v.role} onChange={text('role')} /></label>
      <label>入职日期<input type="date" required value={v.start} onChange={text('start')} /></label>
      <label>试用期结束日期<input type="date" required value={v.probation_end} onChange={text('probation_end')} /></label>
      {mode !== 'production' && <p className="muted business-form-wide">当前为演示工作区，姓名请以“测试”开头。</p>}
    </WriteForm>
  );
}

function BindForm({ employee, onCancel, onDone }: { employee: StaffEmployee; onCancel: () => void; onDone: () => Promise<void> }) {
  const principals = usePrincipals();
  const [actor, setActor] = useState(employee.binding?.data.actor ?? '');
  const [active, setActive] = useState('yes');
  return (
    <WriteForm confirm={CONFIRM} label="核对员工与统一账号" onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      if (principals.items && !principals.items.length) throw new ApiError('尚无已登记账号，请让本人登录并打开“员工与人事”。', 0);
      await peopleWrite(`/employees/${employee.id}/account`, employee.binding?.version ?? 0, reason, { actor, active: active === 'yes', employee_version: employee.version });
    }}>
      <p className="business-form-wide">{employee.data.code} · {employee.data.name}。请对照实际任职信息和统一账号核对人员身份。</p>
      {principals.error && <div className="react-error business-form-wide" role="alert"><p>{principals.error}</p></div>}
      {principals.items && !principals.items.length && <p className="access-notice business-form-wide" role="status">尚无已登记账号，请让本人登录并打开“员工与人事”。</p>}
      <label>统一账号<select required value={actor} onChange={(e) => setActor(e.target.value)}><option value="">请选择</option>
        {(principals.items ?? []).map((x) => <option key={x.actor} value={x.actor}>{actorLabel(x)}</option>)}</select></label>
      <label>本次处理<select required value={active} onChange={(e) => setActive(e.target.value)}><option value="yes">关联此账号</option><option value="no">解除当前关联</option></select></label>
    </WriteForm>
  );
}

type EmployeeForm = null | { kind: 'new' } | { kind: 'adopt' | 'bind' | 'history'; employee: StaffEmployee };

export function PeopleEmployees({ profile, openId, openRecruitment }: { profile: PeopleProfile; openId?: string; openRecruitment?: (id: string) => void }) {
  const [selected, setSelected] = useState(openId ?? '');
  const [draft, setDraft] = useState('');
  const [q, setQ] = useState('');
  const [legacy, setLegacy] = useState(false);
  const [data, setData] = useState<{ legacy: boolean; items: StaffEmployee[] } | null>(null);
  const [form, setForm] = useState<EmployeeForm>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const request = useRef(0);
  const load = useCallback(async () => {
    const n = ++request.current, mode = legacy && profile.admin;
    try { const r = await listStaffEmployees(q, mode); if (n === request.current) { setData({ legacy: mode, items: r.items }); setError(''); } }
    catch (err) { if (n === request.current) setError(message(err)); }
  }, [q, legacy, profile.admin]);
  useEffect(() => { void load(); }, [load]);
  const done = async () => { setForm(null); setNotice(SAVED); await load(); };
  const self = (r: StaffEmployee) => profile.employee?.id === r.id;
  const rowsLegacy = Boolean(data?.legacy);
  return (
    <div className="movement-page people-employees">
      <form className="business-search conduct-search" aria-label="查询员工" onSubmit={(e) => { e.preventDefault(); setQ(draft.trim()); }}>
        <input aria-label="工号或姓名" placeholder="工号或姓名" type="search" maxLength={160} value={draft} onChange={(e) => setDraft(e.target.value)} />
        <button type="submit">查询</button>
        {(profile.operator || profile.admin) && !form && <button type="button" className="primary" onClick={() => { setNotice(''); setForm({ kind: 'new' }); }}>登记员工档案</button>}
        {profile.admin && <button type="button" className="quiet" onClick={() => { setLegacy(!legacy); setData(null); setForm(null); setSelected(''); setDraft(''); setQ(''); }}>{legacy ? '返回已分配名册' : '分配旧员工档案'}</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {form?.kind === 'new' && <NewEmployee mode={profile.mode} onCancel={() => setForm(null)} onDone={done} />}
      {form?.kind === 'adopt' && <WriteForm confirm={CONFIRM} label="分配旧员工档案" onCancel={() => setForm(null)}
        onDone={async () => { setLegacy(false); setData(null); await done(); }}
        submit={(reason) => peopleWrite(`/employees/${form.employee.id}/adopt`, form.employee.version, reason, {}).then(() => undefined)}>
        <p className="business-form-wide">{form.employee.data.code} · {form.employee.data.name}。请确认原档案属于当前公司。分配保留原资料与版本，不修改原任职事实。</p>
      </WriteForm>}
      {form?.kind === 'bind' && <BindForm key={form.employee.id} employee={form.employee} onCancel={() => setForm(null)} onDone={done} />}
      {form?.kind === 'history' && form.employee.binding && <History title="员工账号关联记录" events={form.employee.binding.data.history} onClose={() => setForm(null)} />}
      {!data && !error && <p>正在读取员工名册…</p>}
      {data && (data.items.length ? <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>工号</th><th>姓名</th><th>岗位</th><th>状态</th><th>当前账号</th><th>办理</th></tr></thead>
        <tbody>{data.items.map((r) => <tr key={r.id} aria-selected={selected === r.id}>
          <td>{r.data.code}</td><td>{r.data.name}</td><td>{r.data.role}</td><td>{EMPLOYEE_STATES[r.data.status] ?? r.data.status}</td>
          <td>{profile.admin ? (r.binding?.data.active ? r.binding.data.display_name : '尚未关联') : self(r) ? '本人账号' : '由管理员维护'}</td>
          <td><span className="actions">
            {!rowsLegacy && <button type="button" className="link" onClick={() => { setForm(null); setSelected(r.id); }}>查看与办理</button>}
            {profile.admin && rowsLegacy && <button type="button" className="link" onClick={() => { setNotice(''); setForm({ kind: 'adopt', employee: r }); }}>核对并分配</button>}
            {profile.admin && !rowsLegacy && <button type="button" className="link" onClick={() => { setNotice(''); setForm({ kind: 'bind', employee: r }); }}>关联或解除账号</button>}
            {profile.admin && !rowsLegacy && r.binding && <button type="button" className="link" onClick={() => setForm({ kind: 'history', employee: r })}>查看关联历史</button>}
          </span></td>
        </tr>)}</tbody>
      </table></div> : <p className="muted">{rowsLegacy ? '暂无待分配的旧员工档案。' : '当前条件下暂无可查看的员工档案。'}</p>)}
      {selected && !legacy && <EmploymentDetail key={selected} id={selected} onChanged={load} openRecruitment={openRecruitment} />}
    </div>
  );
}

function AssignmentForm({ assignments, onCancel, onDone }: { assignments: StaffAssignment[]; onCancel: () => void; onDone: () => Promise<void> }) {
  const principals = usePrincipals();
  const [v, setV] = useState({ actor: '', domain: 'people', level: 'operator', active: 'yes' });
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  return (
    <WriteForm confirm={CONFIRM} label="分配或调整职能岗位" onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      // An existing actor + domain + level row is adjusted in place (its version), otherwise a new one is created.
      const prior = assignments.find((x) => x.data.actor === v.actor && x.data.domain === v.domain && x.data.level === v.level);
      await peopleWrite('/assignments', prior?.version ?? 0, reason, { actor: v.actor, domain: v.domain, level: v.level, active: v.active === 'yes' });
    }}>
      {principals.error && <div className="react-error business-form-wide" role="alert"><p>{principals.error}</p></div>}
      <label>统一账号<select required value={v.actor} onChange={set('actor')}><option value="">请选择</option>
        {(principals.items ?? []).map((x) => <option key={x.actor} value={x.actor}>{actorLabel(x)}</option>)}</select></label>
      <label>业务职能<select required value={v.domain} onChange={set('domain')}>{Object.entries(DOMAINS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      <label>职能岗位<select required value={v.level} onChange={set('level')}>{Object.entries(LEVELS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      <label>状态<select required value={v.active} onChange={set('active')}><option value="yes">启用</option><option value="no">停用</option></select></label>
      <p className="muted business-form-wide">职能岗位沿用统一平台的经办或审批角色，不新增统一账号权限。</p>
    </WriteForm>
  );
}

export function PeopleAccounts() {
  const [items, setItems] = useState<StaffAssignment[] | null>(null);
  const [form, setForm] = useState<null | 'new' | StaffAssignment>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { setItems((await listAssignments()).items); setError(''); } catch (err) { setError(message(err)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  return (
    <div className="movement-page people-accounts">
      <p className="muted">职能岗位配合统一账号的经办、审批角色使用。账号停用、角色或岗位调整后，下次办理会重新核对权限。已登记账号为登录本工作台后核对过的身份，账号和密码由统一平台管理。</p>
      {!form && <div className="actions"><button type="button" className="primary" onClick={() => { setNotice(''); setForm('new'); }}>分配或调整职能岗位</button></div>}
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {form === 'new' && <AssignmentForm assignments={items ?? []} onCancel={() => setForm(null)} onDone={async () => { setForm(null); setNotice(SAVED); await load(); }} />}
      {form && form !== 'new' && <History title="职能岗位变更记录" events={form.data.history} onClose={() => setForm(null)} />}
      {!items && !error && <p>正在读取职能岗位…</p>}
      {items && (items.length ? <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>账号</th><th>职能</th><th>岗位</th><th>状态</th><th>办理</th></tr></thead>
        <tbody>{items.map((r) => <tr key={r.id}><td>{r.data.display_name}</td><td>{DOMAINS[r.data.domain] ?? r.data.domain}</td><td>{LEVELS[r.data.level] ?? r.data.level}</td>
          <td>{r.data.active ? '启用' : '已停用'}</td><td><button type="button" className="link" onClick={() => setForm(r)}>查看权限变更</button></td></tr>)}</tbody>
      </table></div> : <p className="muted">尚未分配职能岗位。</p>)}
    </div>
  );
}
