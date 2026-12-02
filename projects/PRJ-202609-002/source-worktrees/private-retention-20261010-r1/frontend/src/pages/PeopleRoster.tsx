import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, rosterCalendar, rosterDefinition, rosterDefinitions, rosterEmployees, rosterPlan, rosterPlans, rosterReports, rosterReportUrl, rosterWrite,
  type PeopleProfile, type RosterDay, type RosterDefinition, type RosterEmployee, type RosterPlan, type RosterPlanData, type ScheduleFields, type ShiftFields,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 排班 (replaces web/office_roster.js). */
type View = 'calendar' | 'shift' | 'schedule' | 'assignment' | 'override' | 'reports';
const LABELS: Record<View, string> = { calendar: '排班日历', shift: '班次', schedule: '周排班', assignment: '员工周排班', override: '单日调班', reports: '历史报告' };
const ACTIONS: Record<string, string> = {
  edit: '修改', submit: '提交审批', withdraw: '撤回', approve: '核准计划', return: '退回修改', cancel: '取消草稿', revise: '创建更正计划',
  request_cancel: '申请取消已核准计划', approve_cancel: '核准取消', reject_cancel: '保留原计划',
};
const STATES: Record<string, string> = {
  draft: '待完善', pending: '待审批', approved: '已核准', returned: '已退回', cancelled: '已取消', superseded: '已由新计划替代', cancellation_pending: '取消待审批',
};
const CHIP: Record<string, string> = { draft: 'draft', pending: 'pending', approved: 'posted', returned: 'blocked', cancelled: 'cancelled', superseded: 'cancelled', cancellation_pending: 'pending' };
const DAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const CONFIRM = '我已核对人员、日期和本次安排';
const timing = (s?: ShiftFields | null) => (s ? `${s.starts_at} 至 ${s.ends_at}${s.crosses_midnight ? '（次日）' : ''}` : '—');
const weekdays = (days?: number[]) => (days ? days.map((d) => DAYS[d - 1]).join('、') || '整周休息' : '');
const monthRange = () => {
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
  const [y, m] = today.slice(0, 7).split('-').map(Number);
  return { from: today.slice(0, 7) + '-01', to: today.slice(0, 7) + '-' + String(new Date(y, m, 0).getDate()).padStart(2, '0') };
};

/** Plain-language summary of a plan or definition (also used for "before" snapshots in history). */
export function facts(d?: RosterPlanData | null): string {
  if (!d) return '';
  const f = d.fields ?? {};
  const s = d.basis?.schedule?.data.fields ?? d.basis?.shift?.data.fields;
  const week = d.basis?.schedule?.data.fields.working_days ?? f.working_days;
  const shift = d.basis?.shift?.data.fields ?? d.basis?.schedule?.data.shift_snapshot?.data.fields;
  const time = shift ? `${timing(shift)}，标准 ${shift.standard_minutes} 分钟，休息 ${shift.break_minutes} 分钟` : '';
  return Object.entries({
    每周工作日: week ? weekdays(week) : undefined, 计划班次时段: time || undefined, 编号: f.code, 名称: f.name, 开始日期: f.starts_on, 结束日期: f.ends_on,
    工作日: f.work_date, 开始时间: f.starts_at as string | undefined, 结束时间: f.ends_at as string | undefined, 班次或周排班: s?.name,
    状态: d.status ? STATES[d.status] : undefined, 安排依据: f.reference,
  }).filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => `${k}：${v}`).join('；');
}

function DefinitionForm({ kind, profile, row, onCancel, onDone }: {
  kind: 'shift' | 'schedule'; profile: PeopleProfile; row?: RosterDefinition | null; onCancel: () => void; onDone: () => Promise<void>;
}) {
  const f = (row?.data.fields ?? {}) as Partial<ShiftFields & ScheduleFields>;
  const [shifts, setShifts] = useState<RosterDefinition[]>([]);
  const [v, setV] = useState({
    code: f.code ?? (profile.mode === 'production' ? 'RS-' : 'TEST-RS-') + crypto.randomUUID().slice(0, 8), name: f.name ?? '',
    starts_at: f.starts_at ?? '09:00', ends_at: f.ends_at ?? '18:00', crosses_midnight: Boolean(f.crosses_midnight), break_minutes: String(f.break_minutes ?? 60),
    standard_minutes: String(f.standard_minutes ?? 480), grace_in_minutes: String(f.grace_in_minutes ?? 0), grace_out_minutes: String(f.grace_out_minutes ?? 0),
    is_flexible: Boolean(f.is_flexible), timezone: f.timezone ?? 'UTC+08:00', working_days: f.working_days ?? [1, 2, 3, 4, 5], shift_id: f.shift_id ?? '',
  });
  useEffect(() => { if (kind === 'schedule') rosterDefinitions('shift').then((r) => setShifts(r.items.filter((x) => x.data.active))).catch(() => setShifts([])); }, [kind]);
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const submit = async (reason: string) => {
    let fields: Record<string, unknown> = { code: v.code, name: v.name };
    if (kind === 'shift') fields = { ...fields, starts_at: v.starts_at, ends_at: v.ends_at, timezone: v.timezone, crosses_midnight: v.crosses_midnight, is_flexible: v.is_flexible,
      break_minutes: Number(v.break_minutes), standard_minutes: Number(v.standard_minutes), grace_in_minutes: Number(v.grace_in_minutes), grace_out_minutes: Number(v.grace_out_minutes) };
    else {
      const shift = shifts.find((x) => x.id === v.shift_id);
      fields = { ...fields, working_days: v.working_days, shift_id: shift?.id ?? null, shift_version: shift?.version ?? null };
    }
    await rosterWrite(`/definitions/${kind}` + (row ? `/${row.id}/actions/edit` : ''), row?.version ?? 0, reason, fields);
  };
  return (
    <WriteForm label={(row ? '修改' : '新建') + LABELS[kind]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      <label>编号<input required maxLength={40} value={v.code} onChange={text('code')} /></label>
      <label>名称<input required minLength={2} maxLength={100} value={v.name} onChange={text('name')} /></label>
      {kind === 'shift' ? <>
        <label>上班时间<input type="time" required value={v.starts_at} onChange={text('starts_at')} /></label>
        <label>下班时间<input type="time" required value={v.ends_at} onChange={text('ends_at')} /></label>
        <label className="check-row"><input type="checkbox" checked={v.crosses_midnight} onChange={(e) => setV({ ...v, crosses_midnight: e.target.checked })} />下班在次日</label>
        <label>休息分钟<input type="number" min="0" max="720" step="1" required value={v.break_minutes} onChange={text('break_minutes')} /></label>
        <label>标准工作分钟<input type="number" min="1" max="1440" step="1" required value={v.standard_minutes} onChange={text('standard_minutes')} /></label>
        <label>上班宽限分钟<input type="number" min="0" max="180" step="1" required value={v.grace_in_minutes} onChange={text('grace_in_minutes')} /></label>
        <label>下班宽限分钟<input type="number" min="0" max="180" step="1" required value={v.grace_out_minutes} onChange={text('grace_out_minutes')} /></label>
        <label className="check-row"><input type="checkbox" checked={v.is_flexible} onChange={(e) => setV({ ...v, is_flexible: e.target.checked })} />弹性班次</label>
        <label>安排时间<select value={v.timezone} onChange={text('timezone')}><option value="UTC+08:00">中国时间（UTC+8）</option><option value="UTC">UTC 时间</option></select></label>
      </> : <>
        <fieldset className="business-form-wide"><legend>每周工作日</legend>
          {DAYS.map((label, i) => <label key={label} className="check-row"><input type="checkbox" checked={v.working_days.includes(i + 1)}
            onChange={(e) => setV({ ...v, working_days: e.target.checked ? [...v.working_days, i + 1].sort() : v.working_days.filter((d) => d !== i + 1) })} />{label}</label>)}
        </fieldset>
        <label>默认班次<select value={v.shift_id} onChange={text('shift_id')}><option value="">请选择</option>
          {shifts.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.name}</option>)}</select></label>
        <p className="muted business-form-wide">新安排采用保存时选定的班次；已核准计划继续保留原班次依据。</p>
      </>}
    </WriteForm>
  );
}

function PlanForm({ kind, profile, row, action, seed, range, onCancel, onDone }: {
  kind: 'assignment' | 'override'; profile: PeopleProfile; row?: RosterPlan | null; action?: string; seed?: { employee_id?: string; work_date?: string };
  range: { from: string; to: string }; onCancel: () => void; onDone: (id: string) => Promise<void>;
}) {
  const d = (row?.data.fields ?? {}) as Record<string, string | boolean | undefined>;
  const [definitions, setDefinitions] = useState<RosterDefinition[]>([]);
  const [employees, setEmployees] = useState<RosterEmployee[]>([]);
  const [search, setSearch] = useState('');
  const [v, setV] = useState({
    code: action === 'revise' || !row ? (profile.mode === 'production' ? 'RP-' : 'TEST-RP-') + crypto.randomUUID().slice(0, 8) : String(d.code ?? ''),
    employee_id: String(d.employee_id ?? seed?.employee_id ?? profile.employee?.id ?? ''), starts_on: String(d.starts_on ?? range.from), ends_on: String(d.ends_on ?? range.to),
    schedule_id: String(d.schedule_id ?? ''), work_date: String(d.work_date ?? seed?.work_date ?? range.from), day_off: Boolean(d.is_day_off), holiday: Boolean(d.holiday),
    shift_id: String(d.shift_id ?? ''), reference: String(d.reference ?? ''),
  });
  const created = useRef('');
  useEffect(() => {
    rosterDefinitions(kind === 'assignment' ? 'schedule' : 'shift').then((r) => setDefinitions(r.items.filter((x) => x.data.active))).catch(() => setDefinitions([]));
    rosterEmployees('').then((r) => setEmployees(r.items)).catch(() => setEmployees([]));
  }, [kind]);
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const submit = async (reason: string) => {
    const employee = employees.find((x) => x.id === v.employee_id);
    if (!employee) throw new ApiError('请先查询并选择当前员工。', 0);
    const fields: Record<string, unknown> = { code: v.code, employee_id: employee.id, employee_version: employee.version, reference: v.reference };
    if (kind === 'assignment') {
      const s = definitions.find((x) => x.id === v.schedule_id);
      if (!s) throw new ApiError('请选择当前启用的周排班。', 0);
      Object.assign(fields, { starts_on: v.starts_on, ends_on: v.ends_on, schedule_id: s.id, schedule_version: s.version });
    } else {
      const s = definitions.find((x) => x.id === v.shift_id);
      if (!v.day_off && !s) throw new ApiError('工作日请选择当前班次。', 0);
      Object.assign(fields, { work_date: v.work_date, is_day_off: v.day_off, holiday: v.holiday, shift_id: v.day_off ? null : s!.id, shift_version: v.day_off ? null : s!.version });
    }
    created.current = (await rosterWrite(`/plans/${kind}` + (row ? `/${row.id}/actions/${action || 'edit'}` : ''), row?.version ?? 0, reason, fields)).id;
  };
  return (
    <WriteForm label={(action === 'revise' ? '更正' : row ? '修改' : '新建') + LABELS[kind]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={() => onDone(created.current)}>
      <label>计划编号<input required maxLength={40} value={v.code} onChange={text('code')} /></label>
      <label>查询员工<span className="inline-search"><input type="search" maxLength={160} value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" onClick={() => rosterEmployees(search).then((r) => { setEmployees(r.items); setV({ ...v, employee_id: '' }); }).catch(() => setEmployees([]))}>查询员工</button></span></label>
      <label>员工<select required value={v.employee_id} onChange={text('employee_id')}><option value="">请选择</option>
        {employees.map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
      {kind === 'assignment' ? <>
        <label>开始日期<input type="date" required value={v.starts_on} onChange={text('starts_on')} /></label>
        <label>结束日期<input type="date" required value={v.ends_on} onChange={text('ends_on')} /></label>
        <label>周排班<select required value={v.schedule_id} onChange={text('schedule_id')}><option value="">请选择</option>
          {definitions.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.name}</option>)}</select></label>
      </> : <>
        <label>工作日<input type="date" required value={v.work_date} onChange={text('work_date')} /></label>
        <label>本日安排<select value={v.day_off ? 'yes' : 'no'} onChange={(e) => setV({ ...v, day_off: e.target.value === 'yes' })}><option value="no">工作日</option><option value="yes">休息日</option></select></label>
        <label className="check-row"><input type="checkbox" checked={v.holiday} onChange={(e) => setV({ ...v, holiday: e.target.checked })} />公司已明确为节假日安排</label>
        {!v.day_off && <label>班次<select required value={v.shift_id} onChange={text('shift_id')}><option value="">请选择</option>
          {definitions.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.name}</option>)}</select></label>}
      </>}
      <label>安排依据编号<input required minLength={2} maxLength={200} value={v.reference} onChange={text('reference')} /></label>
      {action === 'revise' && <p className="muted business-form-wide">新计划核准后取代原计划的全部日期范围，原计划和历史继续保留。仅调整一天可另建单日调班。</p>}
    </WriteForm>
  );
}

function DefinitionDetail({ kind, id, profile, onChanged }: { kind: 'shift' | 'schedule'; id: string; profile: PeopleProfile; onChanged: () => Promise<void> }) {
  const [data, setData] = useState<{ record: RosterDefinition; operator: boolean } | null>(null);
  const [mode, setMode] = useState<'' | 'edit' | 'state'>('');
  const [error, setError] = useState('');
  const load = useCallback(async () => { try { setData(await rosterDefinition(kind, id)); } catch (err) { setError(message(err)); } }, [kind, id]);
  useEffect(() => { void load(); }, [load]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取…</p>;
  const r = data.record, d = r.data;
  const done = async () => { setMode(''); await load(); await onChanged(); };
  const toggle = d.active ? 'deactivate' : 'activate';
  return (
    <section className="panel" aria-label={LABELS[kind] + ' ' + d.fields.name}>
      <header className="movement-detail-head"><h3>{LABELS[kind]} · {d.fields.name}</h3>
        <span className="biz-state" data-state={d.active ? 'posted' : 'cancelled'}>{d.active ? '启用' : '已停用'}</span></header>
      <p>{facts({ fields: d.fields as unknown as RosterPlanData["fields"] })}</p>
      <p className="muted">{d.reason || '原登记安排'}</p>
      {data.operator && !mode && <div className="actions">
        <button type="button" className="secondary" onClick={() => setMode('edit')}>修改</button>
        <button type="button" className="quiet" onClick={() => setMode('state')}>{d.active ? '停用' : '启用'}</button>
      </div>}
      {mode === 'edit' && <DefinitionForm kind={kind} profile={profile} row={r} onCancel={() => setMode('')} onDone={done} />}
      {mode === 'state' && <WriteForm label={(d.active ? '停用' : '启用') + '本安排'} confirm={CONFIRM} onCancel={() => setMode('')} onDone={done}
        submit={(reason) => rosterWrite(`/definitions/${kind}/${r.id}/actions/${toggle}`, r.version, reason, {}).then(() => undefined)}>
        <p className="muted business-form-wide">保留原配置和历史；已核准的员工计划继续采用原依据。</p>
      </WriteForm>}
      <h4>修改历史</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理人</th><th>说明</th><th>修改前</th></tr></thead><tbody>
        {d.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{x.actor.display_name}</td><td>{x.reason}</td><td>{facts(x.previous)}</td></tr>)}
      </tbody></table>
    </section>
  );
}

function PlanDetail({ kind, id, profile, range, onOpen, onChanged }: {
  kind: 'assignment' | 'override'; id: string; profile: PeopleProfile; range: { from: string; to: string };
  onOpen: (kind: 'assignment' | 'override', id: string) => void; onChanged: () => Promise<void>;
}) {
  const [data, setData] = useState<{ record: RosterPlan; actions: string[]; staff: boolean } | null>(null);
  const [action, setAction] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => { try { setData(await rosterPlan(kind, id)); setError(''); } catch (err) { setError(message(err)); } }, [kind, id]);
  useEffect(() => { void load(); }, [load]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取计划…</p>;
  const r = data.record, d = r.data;
  const done = async (next?: string) => {
    setAction(''); setNotice('本次安排已保存，原记录和历史继续保留。'); await onChanged();
    if (next && next !== id) onOpen(kind, next); else await load();
  };
  return (
    <section className="panel" aria-label={LABELS[kind] + ' ' + d.fields.code}>
      <header className="movement-detail-head"><h3>{LABELS[kind]} · {d.fields.code} · {d.basis?.employee?.data.name}</h3>
        <span className="biz-state" data-state={CHIP[d.status]}>{STATES[d.status]}</span></header>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <p>{facts(d)}</p>
      {!action && <div className="actions">
        {data.actions.map((a) => <button key={a} type="button" className={a === 'approve' || a === 'submit' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setAction(a); }}>{ACTIONS[a] ?? '办理'}</button>)}
        {d.replaces_id && <button type="button" className="quiet" onClick={() => onOpen(kind, d.replaces_id!)}>查看被更正的原计划</button>}
        {d.replaced_by && <button type="button" className="quiet" onClick={() => onOpen(kind, d.replaced_by!)}>查看新计划</button>}
      </div>}
      {(action === 'edit' || action === 'revise')
        ? <PlanForm kind={kind} profile={profile} row={r} action={action} range={range} onCancel={() => setAction('')} onDone={(next) => done(next)} />
        : action && <WriteForm label={ACTIONS[action] ?? '办理'} confirm={CONFIRM} onCancel={() => setAction('')} onDone={() => done()}
          submit={(reason) => rosterWrite(`/plans/${kind}/${r.id}/actions/${action}`, r.version, reason, {}).then(() => undefined)}>
          <p className="muted business-form-wide">{d.fields.code} · {ACTIONS[action]}</p>
        </WriteForm>}
      <h4>办理记录</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th><th>修改前</th></tr></thead><tbody>
        {(d.history ?? []).map((x, i) => <tr key={i}><td>{x.at}</td><td>{ACTIONS[x.action] ?? '安排变更'}</td><td>{x.actor?.display_name ?? '人事办理'}</td>
          <td>{data.staff ? x.reason : ''}</td><td>{x.previous ? facts(x.previous) : ''}</td></tr>)}
      </tbody></table>
    </section>
  );
}

function Calendar({ profile, range, setRange, q, setQ, onOpen, onAdjust }: {
  profile: PeopleProfile; range: { from: string; to: string }; setRange: (r: { from: string; to: string }) => void; q: string; setQ: (q: string) => void;
  onOpen: (kind: 'assignment' | 'override', id: string) => void; onAdjust: (employee: string, day: string) => void;
}) {
  const [draft, setDraft] = useState({ ...range, q });
  const [data, setData] = useState<{ employee: RosterEmployee; days: RosterDay[] }[] | null>(null);
  const [error, setError] = useState('');
  const [reporting, setReporting] = useState(false);
  const [notice, setNotice] = useState('');
  useEffect(() => { setData(null); rosterCalendar(range.from, range.to, q).then((r) => setData(r.employees)).catch((err) => setError(message(err))); }, [range, q]);
  const text = (d: RosterDay) => d.source === 'outside_employment' ? '不在任职期间' : d.source === 'none' ? '未排班' : d.holiday ? '节假日安排' : d.is_day_off ? '休息' : d.shift?.data.fields.name ?? '待核对';
  return (
    <div className="ledger">
      <form className="business-search conduct-search" aria-label="查询排班" onSubmit={(e) => { e.preventDefault(); setRange({ from: draft.from, to: draft.to }); setQ(draft.q.trim()); }}>
        <input aria-label="开始日期" type="date" required value={draft.from} onChange={(e) => setDraft({ ...draft, from: e.target.value })} />
        <input aria-label="结束日期" type="date" required value={draft.to} onChange={(e) => setDraft({ ...draft, to: e.target.value })} />
        <input aria-label="员工工号或姓名" placeholder="员工工号或姓名" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        <button type="submit">查询排班</button>
        {!reporting && <button type="button" onClick={() => setReporting(true)}>保存Excel与中文报告</button>}
      </form>
      {reporting && <WriteForm label="保存排班计划报告" confirm={CONFIRM} onCancel={() => setReporting(false)} onDone={async () => { setReporting(false); setNotice('报告已保存，可在“历史报告”中下载。'); }}
        submit={(reason) => rosterWrite('/reports', 0, reason, { starts_on: range.from, ends_on: range.to, q }).then(() => undefined)}>
        <p className="muted business-form-wide">{range.from} 至 {range.to} · {q || '当前全部可见员工'}</p>
      </WriteForm>}
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!data && !error && <p>正在读取已核准安排…</p>}
      {data && <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>员工</th><th>日期</th><th>安排</th><th>时段</th><th>标准分钟</th><th>原安排</th></tr></thead>
        <tbody>
          {data.length === 0 && <tr><td colSpan={6}>没有可显示的排班。</td></tr>}
          {data.flatMap((x) => x.days.map((d) => (
            <tr key={x.employee.id + d.work_date}>
              <td>{x.employee.data.code} · {x.employee.data.name}</td><td>{d.work_date}</td><td>{text(d)}</td><td>{timing(d.shift?.data.fields)}</td>
              <td className="business-number">{d.shift?.data.fields.standard_minutes ?? '—'}</td>
              <td className="table-actions">
                {d.plans.map((p) => <button key={p.id} type="button" className="link" onClick={() => onOpen(d.source === 'override' ? 'override' : 'assignment', p.id)}>{p.code}</button>)}
                {profile.operator && <button type="button" className="quiet" onClick={() => onAdjust(x.employee.id, d.work_date)}>调整这一天</button>}
              </td>
            </tr>
          )))}
        </tbody>
      </table></div>}
    </div>
  );
}

function Reports() {
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof rosterReports>> | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { rosterReports(cursor).then(setData).catch((err) => setError(message(err))); }, [cursor]);
  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!data) return <p>正在读取历史报告…</p>;
  return (
    <div className="ledger">
      <table className="business-table"><thead><tr><th>保存日期</th><th>计划期间</th><th>查看范围</th><th>下载</th></tr></thead><tbody>
        {data.items.length === 0 && <tr><td colSpan={4}>尚未保存报告。</td></tr>}
        {data.items.map((x) => <tr key={x.id}><td>{x.at}</td><td>{x.starts_on} 至 {x.ends_on}</td><td>{x.audience === 'hr' ? '人事办理' : '本人安排'}</td>
          <td><a href={rosterReportUrl(x.id, 'xlsx')}>Excel</a> · <a href={rosterReportUrl(x.id, 'html')}>中文报告</a></td></tr>)}
      </tbody></table>
      <div className="actions">
        {data.next && <button type="button" onClick={() => setCursor(data.next!)}>下一页历史报告</button>}
        {cursor && <button type="button" onClick={() => setCursor('')}>返回最新报告</button>}
      </div>
    </div>
  );
}

type Selected = { kind: 'shift' | 'schedule' | 'assignment' | 'override'; id: string } | null;

export function PeopleRoster({ profile, openPlan }: { profile: PeopleProfile; openPlan?: { kind: 'assignment' | 'override'; id: string } }) {
  const staff = profile.operator || profile.reviewer;
  const views: View[] = ['calendar', ...(staff ? ['shift', 'schedule'] as View[] : []), 'assignment', 'override', 'reports'];
  const [view, setView] = useState<View>(openPlan ? openPlan.kind : 'calendar');
  const [range, setRange] = useState(monthRange);
  const [q, setQ] = useState('');
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draft, setDraft] = useState(filters);
  const [items, setItems] = useState<(RosterDefinition | RosterPlan)[] | null>(null);
  const [selected, setSelected] = useState<Selected>(openPlan ?? null);
  const [creating, setCreating] = useState<null | { employee_id?: string; work_date?: string }>(null);
  const [error, setError] = useState('');
  const definitions = view === 'shift' || view === 'schedule';
  const load = useCallback(async () => {
    if (view === 'calendar' || view === 'reports') return;
    setItems(null);
    try {
      setItems(definitions ? (await rosterDefinitions(view, filters.q)).items : (await rosterPlans(view, filters.q, filters.status)).items.map((x) => x.record));
      setError('');
    } catch (err) { setError(message(err)); }
  }, [view, filters, definitions]);
  useEffect(() => { void load(); }, [load]);
  const go = (next: View) => { setView(next); setSelected(null); setCreating(null); setFilters({ q: '', status: '' }); setDraft({ q: '', status: '' }); };
  const openPlanView = (kind: 'assignment' | 'override', id: string) => { setView(kind); setCreating(null); setSelected({ kind, id }); };
  const canCreate = profile.operator && view !== 'calendar' && view !== 'reports';
  return (
    <div className="movement-page people-roster">
      <nav className="business-tabs" aria-label="排班业务">
        {views.map((x) => <button key={x} type="button" aria-pressed={view === x} onClick={() => go(x)}>{LABELS[x]}</button>)}
      </nav>
      {view === 'calendar' && !creating && <Calendar profile={profile} range={range} setRange={setRange} q={q} setQ={setQ} onOpen={openPlanView}
        onAdjust={(employee_id, work_date) => { setView('override'); setSelected(null); setCreating({ employee_id, work_date }); }} />}
      {view === 'reports' && <Reports />}
      {view !== 'calendar' && view !== 'reports' && (
        <form className="business-search conduct-search" aria-label={'查询' + LABELS[view]} onSubmit={(e) => { e.preventDefault(); setFilters({ ...draft, q: draft.q.trim() }); }}>
          <input aria-label={definitions ? '编号或名称' : '计划编号'} placeholder={definitions ? '编号或名称' : '计划编号'} maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
          {!definitions && <select aria-label="办理状态" value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
            <option value="">全部状态</option>{Object.entries(STATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>}
          <button type="submit">查询</button>
          {canCreate && !creating && <button type="button" className="primary" onClick={() => { setSelected(null); setCreating({}); }}>新建{LABELS[view]}</button>}
        </form>
      )}
      {creating && (definitions
        ? <DefinitionForm kind={view as 'shift' | 'schedule'} profile={profile} onCancel={() => setCreating(null)} onDone={async () => { setCreating(null); await load(); }} />
        : <PlanForm kind={view === 'calendar' ? 'override' : view as 'assignment' | 'override'} profile={profile} seed={creating} range={range}
            onCancel={() => setCreating(null)} onDone={async (id) => { setCreating(null); await load(); if (id) setSelected({ kind: view as 'assignment' | 'override', id }); }} />)}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {view !== 'calendar' && view !== 'reports' && items && (
        <div className="business-table-wrap"><table className="business-table">
          {definitions ? <>
            <thead><tr><th>编号</th><th>名称</th><th>状态</th><th>安排</th></tr></thead>
            <tbody>
              {items.length === 0 && <tr><td colSpan={4}>没有记录。</td></tr>}
              {(items as RosterDefinition[]).map((r) => {
                const f = r.data.fields as ShiftFields & ScheduleFields;
                return <tr key={r.id} aria-selected={selected?.id === r.id}>
                  <td><button type="button" className="link" onClick={() => setSelected({ kind: view as 'shift' | 'schedule', id: r.id })}>{f.code}</button></td>
                  <td>{f.name}</td><td>{r.data.active ? '启用' : '已停用'}</td><td>{view === 'shift' ? timing(f) : weekdays(f.working_days)}</td>
                </tr>;
              })}
            </tbody>
          </> : <>
            <thead><tr><th>编号</th><th>员工</th><th>安排日期</th><th>状态</th></tr></thead>
            <tbody>
              {items.length === 0 && <tr><td colSpan={4}>没有计划。</td></tr>}
              {(items as RosterPlan[]).map((r) => <tr key={r.id} aria-selected={selected?.id === r.id}>
                <td><button type="button" className="link" onClick={() => setSelected({ kind: view as 'assignment' | 'override', id: r.id })}>{r.data.fields.code}</button></td>
                <td>{r.data.basis?.employee?.data.name}</td>
                <td>{view === 'assignment' ? `${r.data.fields.starts_on} 至 ${r.data.fields.ends_on}` : r.data.fields.work_date}</td>
                <td><span className="biz-state" data-state={CHIP[r.data.status]}>{STATES[r.data.status]}</span></td>
              </tr>)}
            </tbody>
          </>}
        </table></div>
      )}
      {selected && (selected.kind === 'shift' || selected.kind === 'schedule'
        ? <DefinitionDetail key={selected.id} kind={selected.kind} id={selected.id} profile={profile} onChanged={load} />
        : <PlanDetail key={selected.kind + selected.id} kind={selected.kind} id={selected.id} profile={profile} range={range} onOpen={openPlanView} onChanged={load} />)}
    </div>
  );
}
