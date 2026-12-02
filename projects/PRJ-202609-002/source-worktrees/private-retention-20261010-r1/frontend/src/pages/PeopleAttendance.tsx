import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, attendanceOriginalUrl, attendanceReports, attendanceReportUrl, attendanceSources, attendanceWrite, getAttendance, listAttendance, rosterEmployees,
  uploadAttendanceOriginal,
  type AttendanceDetail, type AttendanceMetrics, type AttendanceSource, type PeopleProfile, type RosterEmployee,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 打卡与日考勤 (replaces web/office_attendance.js). */
const STATES: Record<string, string> = { draft: '待核对', pending: '待独立审批', returned: '已退回', approved: '已核准' };
const CHIP: Record<string, string> = { draft: 'draft', pending: 'pending', returned: 'blocked', approved: 'posted' };
const TYPES: Record<string, string> = { CLOCK_IN: '上班', CLOCK_OUT: '下班', BREAK_START: '开始休息', BREAK_END: '结束休息' };
const ACTIONS: Record<string, string> = {
  clock: '本人当前打卡', manual: '凭依据补录', edit: '核对本日事实', submit: '提交独立审批', withdraw: '撤回修改', approve: '核准本日结果', return: '退回核对',
  reopen: '创建更正', upload: '补充依据',
};
export const DAY_STATES: Record<string, string> = {
  present: '已配对出勤', late: '迟到', early_leave: '早退', late_and_early: '迟到与早退', short_hours: '时长短缺', not_started: '缺少打卡', unassigned: '未分配排班',
  open: '尚有未结束时段', incomplete: '打卡异常', holiday: '节假日', day_off: '休息日', holiday_worked: '节假日有出勤', day_off_worked: '休息日有出勤',
  on_leave: '全天请假', confirmed_absence: '已凭证确认缺勤', unverifiable: '无法确认', not_applicable: '不适用',
};
const PROBLEMS: Record<string, string> = {
  simultaneous_events: '同一时刻存在多条事件', duplicate_clock_in: '上班打卡重复', invalid_break_start: '休息开始顺序异常', orphan_break_end: '休息结束缺少开始',
  invalid_break_duration: '休息时段异常', unclosed_break: '休息尚未结束', orphan_clock_out: '下班缺少上班', invalid_session_duration: '工作时段异常',
  unknown_punch_type: '打卡类型待核对', missing_clock_out: '缺少下班', open_session: '本段尚未下班', missing_clock_in: '缺少上班',
  break_exceeds_sessions: '扣除休息超出工作时段', leave_work_overlap: '请假与出勤重叠', unassigned_shift: '缺少适用排班', missing_punches: '缺少原始打卡',
  unclassified_raw_punches: '本日原始打卡尚未逐条归类', timezone_mismatch: '工作日与排班时区不一致',
};
const CONFIRM = '已对照原始记录核对，本次办理保留旧版本';
const issues = (m?: AttendanceMetrics | null) => (m?.issues ?? []).map((p) => PROBLEMS[p] ?? p).join('；');

/** ISO instant -> wall-clock text for a day's time zone (the classic page's `local`). */
export function localTime(value: string | null | undefined, tz: string): string {
  if (!value) return '';
  return new Intl.DateTimeFormat('sv-SE', { timeZone: tz === 'UTC' ? 'UTC' : 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(new Date(value)).replace(' ', 'T');
}
/** Wall-clock input -> offset-aware instant (the classic page's `aware`). */
export const aware = (value: string, tz: string) => (value ? value + (tz === 'UTC' ? 'Z' : '+08:00') : null);

type LeaveRow = { key: number; time_request_id: string; days: string; starts_at: string; ends_at: string };

function EditFacts({ detail, onCancel, onDone }: { detail: AttendanceDetail; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, p = r.data.proposal, tz = r.data.timezone;
  const [sources, setSources] = useState<{ items: AttendanceSource[]; blocked?: { time_request_id: string; reason: string }[] } | null>(null);
  const [rows, setRows] = useState(detail.punches.map((x) => ({ id: x.id, captured: x.capture_day_id === r.id, selected: p.selected_ids.includes(x.id),
    reason: p.exclusions.find((z) => z.punch_id === x.id)?.reason ?? '', label: `${localTime(x.occurred_at, tz)} · ${TYPES[x.type] ?? x.type}` })));
  const [v, setV] = useState({ break_mode: p.break_mode, disposition: p.disposition, absence_original_id: p.absence_original_id ?? '', shortfall_reason: p.shortfall_reason });
  const seq = useRef(0);
  const [leave, setLeave] = useState<LeaveRow[]>(p.leave_links.map((x) => ({ key: seq.current++, time_request_id: x.time_request_id, days: x.days,
    starts_at: localTime(x.starts_at, tz), ends_at: localTime(x.ends_at, tz) })));
  const [extra, setExtra] = useState<string[]>(p.extra_time_ids);
  useEffect(() => { attendanceSources(r.id).then(setSources).catch(() => setSources({ items: [] })); }, [r.id]);
  const originals = detail.originals.filter((o): o is { id: string; filename: string } => !('error' in o));
  const submit = async (reason: string) => {
    const selected_ids: string[] = [], exclusions: { punch_id: string; reason: string }[] = [];
    for (const x of rows) {
      const why = x.reason.trim();
      if (x.selected) { if (why) throw new ApiError('选用的打卡请清空排除原因。', 0); selected_ids.push(x.id); }
      else if (why) exclusions.push({ punch_id: x.id, reason: why });
      else if (x.captured) throw new ApiError('本日每条未选用打卡都须填写排除原因。', 0);
    }
    await attendanceWrite(`/${r.id}/actions/edit`, r.version, reason, {
      selected_ids, exclusions, break_mode: v.break_mode, disposition: v.disposition, absence_original_id: v.absence_original_id || null, shortfall_reason: v.shortfall_reason,
      leave_links: leave.map((x) => ({ time_request_id: x.time_request_id, days: x.days, starts_at: aware(x.starts_at, tz), ends_at: aware(x.ends_at, tz) })),
      extra_time_ids: extra,
    });
  };
  const leaveSources = (sources?.items ?? []).filter((x) => x.category === 'leave');
  const setLeaveRow = (key: number, patch: Partial<LeaveRow>) => setLeave(leave.map((x) => (x.key === key ? { ...x, ...patch } : x)));
  return (
    <WriteForm label="核对原始事实与关联" confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      <table className="business-table business-form-wide"><thead><tr><th>选用</th><th>原始记录</th><th>未选用原因</th></tr></thead><tbody>
        {rows.map((x) => <tr key={x.id}>
          <td><input type="checkbox" aria-label={'选用 ' + x.label} checked={x.selected} onChange={(e) => setRows(rows.map((y) => (y.id === x.id ? { ...y, selected: e.target.checked } : y)))} /></td>
          <td>{x.label}{x.captured ? '' : '（相邻工作日）'}</td>
          <td><input aria-label={'排除原因 ' + x.label} maxLength={300} value={x.reason} onChange={(e) => setRows(rows.map((y) => (y.id === x.id ? { ...y, reason: e.target.value } : y)))} /></td>
        </tr>)}
      </tbody></table>
      <label>休息扣除依据<select value={v.break_mode} onChange={(e) => setV({ ...v, break_mode: e.target.value })}>
        <option value="recorded_only">仅扣除明确记录的休息</option><option value="recorded_or_shift">单段且无休息记录时，按班次扣除休息</option></select></label>
      <label>本日结论<select value={v.disposition} onChange={(e) => setV({ ...v, disposition: e.target.value })}>
        <option value="normal">正常核对原始事实</option><option value="confirmed_absence">凭原件确认缺勤</option>
        <option value="unverifiable">无法确认，不作为工资时长</option><option value="not_applicable">不适用，不作为工资时长</option></select></label>
      <label>确认缺勤的依据原件<select value={v.absence_original_id} onChange={(e) => setV({ ...v, absence_original_id: e.target.value })}>
        <option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
      <label>短缺或异常结论依据<input maxLength={500} value={v.shortfall_reason} onChange={(e) => setV({ ...v, shortfall_reason: e.target.value })} /></label>
      {leave.map((x) => (
        <fieldset key={x.key} className="business-form-wide"><legend>本日实际请假份额</legend>
          <label>已登记实际请假<select required value={x.time_request_id} onChange={(e) => setLeaveRow(x.key, { time_request_id: e.target.value })}>
            <option value="">请选择</option>{leaveSources.map((s) => <option key={s.time_request_id} value={s.time_request_id}>{s.code} · 实际 {s.actual_quantity} 天</option>)}</select></label>
          <label>本日份额（天）<input type="number" min="0.01" max="1" step="0.01" required value={x.days} onChange={(e) => setLeaveRow(x.key, { days: e.target.value })} /></label>
          <label>实际开始（不足一天必填）<input type="datetime-local" step="1" value={x.starts_at} onChange={(e) => setLeaveRow(x.key, { starts_at: e.target.value })} /></label>
          <label>实际结束（不足一天必填）<input type="datetime-local" step="1" value={x.ends_at} onChange={(e) => setLeaveRow(x.key, { ends_at: e.target.value })} /></label>
          <button type="button" className="quiet" onClick={() => setLeave(leave.filter((y) => y.key !== x.key))}>移除此关联</button>
        </fieldset>
      ))}
      <div className="business-form-wide"><button type="button" onClick={() => setLeave([...leave, { key: seq.current++, time_request_id: '', days: '0.5', starts_at: '', ends_at: '' }])}>关联实际请假</button></div>
      <fieldset className="business-form-wide"><legend>实际加班与考勤更正参考（不直接计算加班费）</legend>
        {sources === null && <span className="muted">正在读取…</span>}
        {(sources?.items ?? []).filter((x) => x.category !== 'leave').map((x) => <label key={x.time_request_id} className="check-row">
          <input type="checkbox" checked={extra.includes(x.time_request_id)} onChange={(e) => setExtra(e.target.checked ? [...extra, x.time_request_id] : extra.filter((y) => y !== x.time_request_id))} />
          {x.code} · {x.category === 'overtime' ? `实际加班 ${x.actual_quantity} 小时` : '考勤更正'}</label>)}
      </fieldset>
      {(sources?.blocked ?? []).length > 0 && <div className="business-form-wide"><p>以下实际事项待重新核对，暂不可选择：</p>
        <ul>{sources!.blocked!.map((x) => <li key={x.time_request_id}>{x.time_request_id} · {x.reason}</li>)}</ul></div>}
    </WriteForm>
  );
}

function ActionForm({ detail, action, onCancel, onDone }: { detail: AttendanceDetail; action: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, tz = r.data.timezone;
  const [v, setV] = useState({ type: 'CLOCK_IN', occurred_at: '', original_id: '', source_ref: '' });
  const [file, setFile] = useState<File | null>(null);
  if (action === 'edit') return <EditFacts detail={detail} onCancel={onCancel} onDone={onDone} />;
  const originals = detail.originals.filter((o): o is { id: string; filename: string } => !('error' in o));
  const submit = async (reason: string) => {
    if (action === 'upload') {
      if (!file || file.size > 8 * 1024 * 1024) throw new ApiError('请选择不超过八兆的本日依据文件。', 0);
      await uploadAttendanceOriginal(r.id, file, r.version, reason);
      return;
    }
    const fields: Record<string, unknown> = action === 'clock' ? { type: v.type }
      : action === 'manual' ? { type: v.type, occurred_at: aware(v.occurred_at, tz), original_id: v.original_id, source_ref: v.source_ref } : {};
    await attendanceWrite(`/${r.id}/actions/${action}`, r.version, reason, fields);
  };
  const typeSelect = <label>打卡类型<select value={v.type} onChange={(e) => setV({ ...v, type: e.target.value })}>
    {Object.entries(TYPES).map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select></label>;
  return (
    <WriteForm label={ACTIONS[action] ?? '办理'} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {action === 'clock' && <>{typeSelect}<p className="muted business-form-wide">以本次提交到达服务器的时间登记，归入当前工作日。</p></>}
      {action === 'manual' && <>
        {typeSelect}
        <label>原始时刻<input type="datetime-local" step="1" required value={v.occurred_at} onChange={(e) => setV({ ...v, occurred_at: e.target.value })} /></label>
        <label>原件依据<select required value={v.original_id} onChange={(e) => setV({ ...v, original_id: e.target.value })}>
          <option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
        <label>原件定位或补录依据<input required maxLength={200} value={v.source_ref} onChange={(e) => setV({ ...v, source_ref: e.target.value })} /></label>
      </>}
      {action === 'upload' && <>
        <label>考勤依据<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <p className="muted business-form-wide">支持 PDF、图片、文字和 Word，单文件不超过八兆。上传的依据供本员工与当前人事岗位核对。</p>
      </>}
      {!['clock', 'manual', 'upload'].includes(action) && <p className="muted business-form-wide">{detail.employee.data.name} · {r.data.work_date}。本次办理保留原核准结果和全部历史。</p>}
    </WriteForm>
  );
}

function Detail({ id, onOpen, openTime, openRoster, onChanged }: {
  id: string; onOpen: (id: string) => void; openTime?: (id: string) => void; openRoster?: (kind: string, id: string) => void; onChanged: () => Promise<void>;
}) {
  const [detail, setDetail] = useState<AttendanceDetail | null>(null);
  const [action, setAction] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => { try { setDetail(await getAttendance(id)); setError(''); } catch (err) { setError(message(err)); } }, [id]);
  useEffect(() => { void load(); }, [load]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取日考勤…</p>;
  const r = detail.record, d = r.data, a = detail.assessment, m = a.metrics, tz = d.timezone, basis = a.basis;
  const done = async () => { setAction(''); setNotice('本次考勤办理已保存，原始事实和旧版本继续保留。'); await load(); await onChanged(); };
  const roster = basis?.roster, shift = roster?.shift?.data.fields;
  return (
    <section className="panel" aria-label={'日考勤 ' + d.work_date}>
      <header className="movement-detail-head"><h3>日考勤 · {detail.employee.data.name} · {d.work_date}</h3>
        <span className="biz-state" data-state={CHIP[d.status]}>{STATES[d.status]}</span></header>
      <p className="muted">时区 {tz}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!action && <div className="actions">
        {detail.actions.map((x) => <button key={x} type="button" className={x === 'approve' || x === 'submit' || x === 'clock' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setAction(x); }}>{ACTIONS[x] ?? '办理'}</button>)}
      </div>}
      {action && <ActionForm key={action} detail={detail} action={action} onCancel={() => setAction('')} onDone={done} />}
      <h4>本次核对</h4>
      {m ? <table className="business-table"><tbody>
        {Object.entries({ 出勤事实: DAY_STATES[m.status] ?? m.status, 工作分钟: m.worked_minutes, 迟到分钟: m.late_minutes, 早退分钟: m.early_leave_minutes, 短缺秒: m.short_seconds,
          候选加班秒: m.candidate_overtime_seconds, 显式休息秒: m.explicit_break_seconds, 按班次扣除休息秒: m.configured_break_seconds, 分段间隔秒: m.inter_session_gap_seconds,
          需核对: issues(m) || '当前无未处理项' }).map(([k, v]) => <tr key={k}><td>{k}</td><td>{v ?? '—'}</td></tr>)}
      </tbody></table> : <p>{a.source_error || '原始依据待核对'}</p>}
      <p className="muted">{a.needs_recheck ? '本次结果尚未生效或需重新核对；旧核准结果继续保留。' : '当前已核准且依据一致。'}</p>
      {d.approved && <><h4>保留的核准结果</h4><p>版本 {d.approved.version} · {d.approved.at} · 工作 {d.approved.metrics.worked_minutes ?? '不适用'} 分钟</p></>}
      {roster && <>
        <h4>当日排班与关联人事事项</h4>
        <p>{roster.source === 'outside_employment' ? '不在已登记任职期间' : roster.source === 'none' ? '未分配适用排班' : roster.holiday ? '节假日安排' : roster.is_day_off ? '休息日' : shift?.name ?? '待核对'}
          {shift ? ` · ${shift.starts_at} 至 ${shift.ends_at}${shift.crosses_midnight ? '（次日）' : ''} · 标准 ${shift.standard_minutes} 分钟` : ''}</p>
        <table className="business-table"><thead><tr><th>依据</th><th>采用版本或实际份额</th><th>原记录</th></tr></thead><tbody>
          {roster.plans.map((x) => <tr key={x.id}><td>{x.code}</td><td>{x.version}</td>
            <td>{openRoster && <button type="button" className="link" onClick={() => openRoster(roster.source === 'override' ? 'override' : 'assignment', x.id)}>查看原计划</button>}</td></tr>)}
          {[...basis!.leave_links, ...basis!.extra_time].map((x) => <tr key={x.time_request_id + x.code}><td>{x.code}</td>
            <td>{'days' in x && x.days ? `${x.days} 天 / 实际 ${x.actual_quantity} 天` : x.category === 'overtime' ? `${x.actual_quantity} 小时` : '考勤更正'}</td>
            <td>{openTime && <button type="button" className="link" onClick={() => openTime(x.time_request_id)}>查看原人事事项</button>}</td></tr>)}
        </tbody></table>
      </>}
      <h4>本日与相邻跨夜原始记录</h4>
      <table className="business-table"><thead><tr><th>本地时间</th><th>类型</th><th>来源与依据</th><th>本次归类</th></tr></thead><tbody>
        {detail.punches.length === 0 && <tr><td colSpan={4}>没有原始打卡。</td></tr>}
        {detail.punches.map((p) => <tr key={p.id}>
          <td>{localTime(p.occurred_at, tz)}</td><td>{TYPES[p.type] ?? p.type}</td>
          <td>{p.source === 'account_clock' ? '本人账号当前打卡' : '凭原件补录'}
            {p.original_id && <> · <a href={attendanceOriginalUrl(p.capture_day_id, p.original_id)}>原件</a></>}
            {p.capture_day_id !== r.id && <> · <button type="button" className="link" onClick={() => onOpen(p.capture_day_id)}>原工作日</button></>}</td>
          <td>{d.proposal.selected_ids.includes(p.id) ? '选用' : d.proposal.exclusions.some((x) => x.punch_id === p.id) ? '排除' : p.capture_day_id === r.id ? '待归类' : '附近记录，未选用'}</td>
        </tr>)}
      </tbody></table>
      <h4>本日依据原件</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传依据。</li>}
        {detail.originals.map((o, i) => <li key={i}>{'error' in o ? o.error : <a href={attendanceOriginalUrl(r.id, o.id)}>{o.filename}</a>}</li>)}
      </ul>
      <h4>处理轨迹与原版本</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th><th>原版本</th></tr></thead><tbody>
        {d.history.map((h, i) => <tr key={i}><td>{h.at}</td><td>{ACTIONS[h.action] ?? '补充考勤依据'}</td><td>{h.actor?.display_name ?? '人事办理'}</td>
          <td>{detail.staff ? h.reason : ''}</td><td>{h.previous_version ?? ''}</td></tr>)}
      </tbody></table>
    </section>
  );
}

function NewDay({ profile, defaultDay, onCancel, onCreated }: { profile: PeopleProfile; defaultDay: string; onCancel: () => void; onCreated: (id: string) => Promise<void> }) {
  const [search, setSearch] = useState('');
  const [employees, setEmployees] = useState<RosterEmployee[]>(profile.employee ? [{ id: profile.employee.id, version: 0, data: profile.employee.data }] : []);
  const [v, setV] = useState({ employee_id: profile.employee?.id ?? '', work_date: defaultDay, timezone: 'UTC+08:00' });
  const created = useRef('');
  return (
    <WriteForm label="登记考勤日" confirm={CONFIRM} onCancel={onCancel} onDone={() => onCreated(created.current)}
      submit={async (reason) => { created.current = (await attendanceWrite('', 0, reason, v)).id; }}>
      <label>员工工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" onClick={() => rosterEmployees(search).then((r) => { setEmployees(r.items); setV({ ...v, employee_id: '' }); }).catch(() => setEmployees([]))}>查询可办理员工</button></span></label>
      <label>员工<select required value={v.employee_id} onChange={(e) => setV({ ...v, employee_id: e.target.value })}><option value="">请选择</option>
        {employees.map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
      <label>工作日<input type="date" required value={v.work_date} onChange={(e) => setV({ ...v, work_date: e.target.value })} /></label>
      <label>工作日时区<select value={v.timezone} onChange={(e) => setV({ ...v, timezone: e.target.value })}>
        <option value="UTC+08:00">中国标准时间 UTC+08:00</option><option value="UTC">UTC</option></select></label>
    </WriteForm>
  );
}

function Reports() {
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof attendanceReports>> | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { attendanceReports(cursor).then(setData).catch((err) => setError(message(err))); }, [cursor]);
  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!data) return <p>正在读取历史报告…</p>;
  return (
    <div className="ledger">
      <table className="business-table"><thead><tr><th>保存时间</th><th>日期范围</th><th>查看范围</th><th>下载</th></tr></thead><tbody>
        {data.items.length === 0 && <tr><td colSpan={4}>尚未保存报告。</td></tr>}
        {data.items.map((x) => <tr key={x.id}><td>{x.at}</td><td>{x.filter.starts_on} 至 {x.filter.ends_on}</td><td>{x.audience === 'hr' ? '人事办理' : '本人记录'}</td>
          <td><a href={attendanceReportUrl(x.id, 'xlsx')}>Excel</a> · <a href={attendanceReportUrl(x.id, 'html')}>中文报告</a></td></tr>)}
      </tbody></table>
      <div className="actions">
        {data.next && <button type="button" onClick={() => setCursor(data.next!)}>下一页历史报告</button>}
        {cursor && <button type="button" onClick={() => setCursor('')}>返回最新报告</button>}
      </div>
    </div>
  );
}

export function PeopleAttendance({ profile, openId, openTime, openRoster }: {
  profile: PeopleProfile; openId?: string; openTime?: (id: string) => void; openRoster?: (kind: string, id: string) => void;
}) {
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
  const [view, setView] = useState<'days' | 'reports'>('days');
  const [filters, setFilters] = useState({ from: today.slice(0, 7) + '-01', to: today, q: '', status: '' });
  const [draft, setDraft] = useState(filters);
  const [items, setItems] = useState<Awaited<ReturnType<typeof listAttendance>>['items'] | null>(null);
  const [selected, setSelected] = useState(openId ?? '');
  const [mode, setMode] = useState<'' | 'new' | 'report'>('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { setItems((await listAttendance(filters.from, filters.to, filters.q, filters.status)).items); setError(''); } catch (err) { setError(message(err)); }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  return (
    <div className="movement-page people-attendance">
      <nav className="business-tabs" aria-label="日考勤">
        <button type="button" aria-pressed={view === 'days'} onClick={() => setView('days')}>日考勤核对</button>
        <button type="button" aria-pressed={view === 'reports'} onClick={() => setView('reports')}>历史报告</button>
      </nav>
      {view === 'reports' ? <Reports /> : <>
        <form className="business-search conduct-search" aria-label="查询日考勤" onSubmit={(e) => { e.preventDefault(); setFilters({ ...draft, q: draft.q.trim() }); }}>
          <input aria-label="开始工作日" type="date" required value={draft.from} onChange={(e) => setDraft({ ...draft, from: e.target.value })} />
          <input aria-label="结束工作日" type="date" required value={draft.to} onChange={(e) => setDraft({ ...draft, to: e.target.value })} />
          <input aria-label="员工工号或姓名" placeholder="员工工号或姓名" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
          <select aria-label="核对状态" value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
            <option value="">全部状态</option>{Object.entries(STATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
          <button type="submit">查询</button>
          {!mode && <button type="button" className="primary" onClick={() => setMode('new')}>登记考勤日</button>}
          {!mode && <button type="button" onClick={() => setMode('report')}>保存Excel与中文报告</button>}
        </form>
        <p className="muted">未登记的日期不会推定为出勤或旷工；时长不直接换算工资。跨夜打卡按工作日归属核对。</p>
        {mode === 'new' && <NewDay profile={profile} defaultDay={filters.to} onCancel={() => setMode('')}
          onCreated={async (id) => { setMode(''); await load(); if (id) setSelected(id); }} />}
        {mode === 'report' && <WriteForm label="保存日考勤核对报告" confirm={CONFIRM} onCancel={() => setMode('')}
          onDone={async () => { setMode(''); setNotice('报告已保存，可在“历史报告”中下载。'); }}
          submit={(reason) => attendanceWrite('/reports', 0, reason, { starts_on: filters.from, ends_on: filters.to, q: filters.q, status: filters.status }).then(() => undefined)}>
          <p className="muted business-form-wide">{filters.from} 至 {filters.to}，保存当前筛选的独立快照；历史报告继续保留。</p>
        </WriteForm>}
        {notice && <p className="access-notice" role="status">{notice}</p>}
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        {!items && !error && <p>正在读取日考勤…</p>}
        {items && <div className="business-table-wrap"><table className="business-table">
          <thead><tr><th>员工</th><th>工作日</th><th>核对状态</th><th>出勤事实</th><th>工作分钟</th><th>需处理</th></tr></thead>
          <tbody>
            {items.length === 0 && <tr><td colSpan={6}>没有已登记的考勤日。</td></tr>}
            {items.map((x) => <tr key={x.id} aria-selected={x.id === selected}>
              <td>{x.employee.data.code} · {x.employee.data.name}</td>
              <td><button type="button" className="link" onClick={() => setSelected(x.id === selected ? '' : x.id)}>{x.work_date}</button></td>
              <td><span className="biz-state" data-state={CHIP[x.status]}>{STATES[x.status]}</span></td>
              <td>{DAY_STATES[x.metrics?.status ?? ''] ?? '依据待核对'}</td>
              <td className="business-number">{x.metrics?.worked_minutes ?? '—'}</td>
              <td>{x.source_error || issues(x.metrics) || (x.needs_recheck ? '尚未核准或更正待重核' : '当前依据与核准一致')}</td>
            </tr>)}
          </tbody>
        </table></div>}
        {selected && <Detail key={selected} id={selected} onOpen={setSelected} openTime={openTime} openRoster={openRoster} onChanged={load} />}
      </>}
    </div>
  );
}
