import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import {
  ApiError, createTime, getTime, listPeoplePolicies, listTime, listTimeEmployees, listTimeReports, saveTimeReport, timeAction, timeOriginalUrl,
  timeReportUrl, uploadTimeOriginal,
  type PeoplePolicy, type PeopleProfile, type TimeDetail, type TimeEmployee, type TimeRecord,
} from '../lib/api';

/** 人员与薪资 · 请假、加班与考勤更正 (replaces the classic time tab of office_people.js). */
export const message = (error: unknown, fallback = '暂时无法读取人事事项，请刷新后重试。') => (error instanceof ApiError ? error.message : fallback);
export const TYPES: Record<string, string> = { leave: '请假', overtime: '加班', attendance_correction: '考勤更正' };
export const STATES: Record<string, string> = { requested: '待审批', approved: '已批准', rejected: '未批准', recorded: '已登记实际结果', cancelled: '已取消' };
export const ACTIONS: Record<string, string> = {
  decision: '审批', actual: '登记实际结果', 'actual-correction': '核对并更正实际结果', cancel: '取消事项', reopen: '审批恢复办理',
  revise: '修改后重新提交', policies: '关联制度', materials: '核对制度材料', review: '重新核对制度', upload: '补充原件',
};
const HISTORY: Record<string, string> = {
  requested: '提出申请', approved: '审批通过', rejected: '未批准', recorded: '实际结果登记', 'actual.corrected': '实际结果更正', cancelled: '取消',
  reopened: '审批恢复', revised: '修改后重新提交', 'original.uploaded': '上传本事项原件', 'policies.updated': '制度关联', 'material.compared': '材料核对',
  'policy.reviewed': '重新核对制度',
};
const STATE_CHIP: Record<string, string> = { requested: 'pending', approved: 'posted', rejected: 'blocked', recorded: 'posted', cancelled: 'cancelled' };
const today = () => new Date().toISOString().slice(0, 10);
const unitLabel = (unit: string) => (unit === 'days' ? '天' : unit === 'hours' ? '小时' : '');
const unitFor = (category: string) => (category === 'leave' ? 'days' : category === 'overtime' ? 'hours' : 'none');

/** One form shell for every write: fields + 办理说明 + submit, busy state and server message. */
export function WriteForm({ label, submit, children, onCancel, onDone, confirm }: {
  label: string; submit: (reason: string) => Promise<void>; children?: ReactNode; onCancel: () => void; onDone: () => Promise<void>;
  /** A required acknowledgement checkbox, when the classic form had one. */
  confirm?: string;
}) {
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(!confirm);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <form className="archive-contact-form" aria-label={label} onSubmit={async (e: FormEvent) => {
      e.preventDefault(); setBusy(true); setError('');
      try { await submit(reason.trim()); await onDone(); } catch (err) { setError(message(err, '办理未完成，请核对后重试。')); } finally { setBusy(false); }
    }}>
      <h4>{label}</h4>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {children}
        <label className="business-form-wide">办理说明<textarea required minLength={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        {confirm && <label className="check-row business-form-wide"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{confirm}</label>}
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || reason.trim().length < 2 || !confirmed}>确认{label}</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function TimeFields({ value, onChange }: { value: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  const set = (k: string) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  return (
    <>
      <label>事项类别<select value={value.category} onChange={set('category')}>{Object.entries(TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      <label>开始日期<input type="date" required value={value.starts_on} onChange={set('starts_on')} /></label>
      <label>结束日期<input type="date" required value={value.ends_on} onChange={set('ends_on')} /></label>
      <label>申请数量<input type="number" min="0" step="0.01" required value={value.quantity} onChange={set('quantity')} /></label>
      <label>申请或事实依据编号<input required maxLength={200} value={value.request_reference} onChange={set('request_reference')} /></label>
      <p className="muted business-form-wide">请假按天、加班按小时填写；单日考勤更正填写数量 0，开始和结束日期相同。</p>
    </>
  );
}

function NewTime({ profile, onCancel, onCreated }: { profile: PeopleProfile; onCancel: () => void; onCreated: (id: string) => Promise<void> }) {
  const [employees, setEmployees] = useState<TimeEmployee[] | null>(null);
  const [error, setError] = useState('');
  const [value, setValue] = useState<Record<string, string>>({
    code: (profile.mode === 'production' ? 'HR-' : 'TEST-HR-') + crypto.randomUUID().replaceAll('-', '').slice(0, 12),
    employee_id: profile.employee?.id ?? '', category: 'leave', starts_on: today(), ends_on: today(), quantity: '1.00', request_reference: '',
  });
  useEffect(() => {
    listTimeEmployees().then((r) => setEmployees(r.items.filter((x) => x.data.status === 'active'))).catch((err) => setError(message(err)));
  }, []);
  const created = useRef('');
  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!employees) return <p>正在读取员工…</p>;
  if (!employees.length) return <p className="react-error">当前没有可提交事项的在职员工档案，请先核对账号关联与在职状态。</p>;
  return (
    <WriteForm label="提交人事事项" onCancel={onCancel} onDone={() => onCreated(created.current)} submit={async (reason) => {
      const { code, employee_id, ...rest } = value;
      created.current = (await createTime({ ...rest, unit: unitFor(rest.category), code, employee_id }, reason)).id;
    }}>
      <label>事项编号<input required maxLength={39} value={value.code} onChange={(e) => setValue({ ...value, code: e.target.value })} /></label>
      <label>员工<select required value={value.employee_id} onChange={(e) => setValue({ ...value, employee_id: e.target.value })}>
        <option value="">请选择</option>{employees.map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
      <TimeFields value={value} onChange={setValue} />
    </WriteForm>
  );
}

function ActionForm({ detail, action, onCancel, onDone }: { detail: TimeDetail; action: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, d = r.data;
  const [v, setV] = useState<Record<string, string>>({
    outcome: '', reference: '', occurred_on: today(), actual_quantity: String(d.actual_quantity ?? d.quantity), policy_choice: '', stage: 'decision',
    requirement: '', original_id: '', category: d.category, starts_on: d.starts_on, ends_on: d.ends_on, quantity: d.quantity, request_reference: d.request_reference ?? '',
  });
  const [policies, setPolicies] = useState<PeoplePolicy[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => { if (action === 'policies') listPeoplePolicies().then((x) => setPolicies(x.items)).catch(() => setPolicies([])); }, [action]);
  const set = (k: string) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const requirements = detail.policy?.requirements ?? [];
  const originals = detail.originals.filter((o): o is { id: string; filename: string; reason: string } => !('error' in o));

  const submit = async (reason: string) => {
    if (action === 'upload') {
      if (!file) throw new ApiError('请选择原件。', 0);
      await uploadTimeOriginal(r.id, file, r.version, reason, detail.staff && visible);
      return;
    }
    let fields: Record<string, unknown> = {};
    if (action === 'revise') fields = { category: v.category, starts_on: v.starts_on, ends_on: v.ends_on, quantity: v.quantity, unit: unitFor(v.category), request_reference: v.request_reference };
    if (action === 'decision') fields = { outcome: v.outcome, reference: v.reference };
    if (action === 'actual' || action === 'actual-correction') {
      fields = { occurred_on: v.occurred_on, actual_quantity: v.actual_quantity, reference: v.reference };
      if (action === 'actual-correction') fields.previous_actual_quantity = d.actual_quantity ?? d.quantity;
    }
    if (action === 'policies') {
      const [id, n] = v.policy_choice.split(':');
      const p = policies?.find((x) => x.id === id);
      if (!p) throw new ApiError('请选择当前有效制度条款。', 0);
      const link = { policy_id: p.id, policy_version: p.version, clause: Number(n), stage: v.stage };
      const kept = (d.policy_links ?? []).map(({ policy_id, policy_version, clause, stage }) => ({ policy_id, policy_version, clause, stage }))
        .filter((x) => !(x.policy_id === link.policy_id && x.clause === link.clause && x.stage === link.stage));
      fields = { links: [...kept, link] };
    }
    if (action === 'materials') {
      const item = requirements[Number(v.requirement)];
      if (!item || v.requirement === '') throw new ApiError('请选择本次核对材料。', 0);
      fields = { policy_id: item.policy_id, clause: item.clause, stage: item.stage, material: item.material, original_id: v.original_id };
    }
    if (['decision', 'actual', 'actual-correction', 'review'].includes(action) && detail.policy) fields.policy_fingerprint = detail.policy.fingerprint;
    await timeAction(r.id, action, r.version, reason, fields);
  };

  return (
    <WriteForm label={ACTIONS[action] ?? '办理'} submit={submit} onCancel={onCancel} onDone={onDone}>
      {action === 'revise' && <><p className="muted business-form-wide">保留原申请和审批，修改后重新交由其他审批人审核。</p><TimeFields value={v} onChange={setV} /></>}
      {action === 'decision' && <>
        <label>审批决定<select required value={v.outcome} onChange={set('outcome')}><option value="">请选择</option><option value="approved">通过</option><option value="rejected">不批准</option></select></label>
        <label>审批依据或决定编号<input required maxLength={200} value={v.reference} onChange={set('reference')} /></label>
      </>}
      {(action === 'actual' || action === 'actual-correction') && <>
        <label>实际结果日期<input type="date" required value={v.occurred_on} onChange={set('occurred_on')} /></label>
        <label>实际数量<input type="number" min="0" step="0.01" required value={v.actual_quantity} onChange={set('actual_quantity')} /></label>
        <label>实际结果或更正依据编号<input required maxLength={200} value={v.reference} onChange={set('reference')} /></label>
        {action === 'actual-correction' && <p className="muted business-form-wide">原实际数量 {d.actual_quantity ?? d.quantity}；更正保留原登记和历史。</p>}
      </>}
      {action === 'policies' && <>
        <label>有效制度条款<select required value={v.policy_choice} onChange={set('policy_choice')}>
          <option value="">{policies === null ? '正在读取…' : '请选择'}</option>
          {(policies ?? []).flatMap((p) => p.clauses.map((c) => <option key={p.id + c.number} value={p.id + ':' + c.number}>{p.title} · {c.heading}</option>))}
        </select></label>
        <label>办理阶段<select value={v.stage} onChange={set('stage')}><option value="decision">审批依据</option><option value="actual">实际结果依据</option></select></label>
        <p className="muted business-form-wide">本次选择加入已有制度关联；已有关联保留。</p>
      </>}
      {action === 'materials' && <>
        <label>所需制度材料<select required value={v.requirement} onChange={set('requirement')}>
          <option value="">请选择</option>
          {requirements.map((x, i) => <option key={i} value={String(i)}>{(x.stage === 'decision' ? '审批' : '实际结果') + ' · ' + x.material}</option>)}
        </select></label>
        <label>本事项原件<select required value={v.original_id} onChange={set('original_id')}>
          <option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
        <p className="muted business-form-wide">请先核对原件确实满足所选材料要求。</p>
      </>}
      {action === 'review' && <p className="muted business-form-wide">请核对当前制度、所需材料与实际办理记录，再保存本次独立核对结果。</p>}
      {action === 'cancel' && <p className="muted business-form-wide">本次取消保留原申请、原审批和全部历史。已批准事项由其他审批人核对。</p>}
      {action === 'reopen' && <p className="muted business-form-wide">核对原取消原因和当前依据后恢复办理；保留原取消与审批记录。</p>}
      {action === 'upload' && <>
        <label>本事项文件<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.docx,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        {detail.staff ? <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向员工本人提供此原件</label>
          : <p className="muted business-form-wide">本人上传的原件可由本人及已授权的人事岗位查看。</p>}
      </>}
      {action === 'report' && <p className="muted business-form-wide">按当前有权查看的内容保存新报告，原报告继续保留；本人报告与人事办理报告分别控制访问。</p>}
    </WriteForm>
  );
}

function Detail({ id, onChanged }: { id: string; onChanged: () => Promise<void> }) {
  const [detail, setDetail] = useState<TimeDetail | null>(null);
  const [reports, setReports] = useState<{ id: string; at: string; audience: string }[] | null>(null);
  const [action, setAction] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try {
      setDetail(await getTime(id)); setError('');
      listTimeReports(id).then((r) => setReports(r.items)).catch(() => setReports([]));
    } catch (err) { setError(message(err)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取人事事项…</p>;
  const r = detail.record, d = r.data;
  const done = async () => { const label = action === 'report' ? '报告已保存。' : (ACTIONS[action] ?? '办理') + '已保存。'; setAction(''); setNotice(label); await load(); await onChanged(); };
  return (
    <section className="panel" aria-label={'人事事项 ' + d.code}>
      <header className="movement-detail-head">
        <h3>{detail.employee.data.name} · {d.code} · {TYPES[d.category]}</h3>
        <span className="biz-state" data-state={STATE_CHIP[d.status] ?? 'draft'}>{STATES[d.status] ?? d.status}</span>
      </header>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <dl className="detail-list">
        <dt>日期</dt><dd>{d.starts_on} 至 {d.ends_on}</dd>
        <dt>数量</dt><dd>申请 {d.quantity} {unitLabel(d.unit)} · 实际 {d.actual_quantity ?? '尚未登记'}</dd>
        <dt>依据编号</dt><dd>{d.request_reference || '—'}</dd>
        <dt>说明</dt><dd>{d.note || '原登记说明请联系人事经办核对。'}</dd>
      </dl>
      {!action && <div className="actions">
        {detail.actions.map((x) => <button key={x} type="button" className={x === 'decision' || x === 'actual' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setAction(x); }}>{ACTIONS[x] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => { setNotice(''); setAction('report'); }}>保存Excel与中文报告</button>
      </div>}
      {action === 'report'
        ? <WriteForm label="保存人事事项报告" onCancel={() => setAction('')} onDone={done} submit={(reason) => saveTimeReport(r.id, r.version, reason).then(() => undefined)} />
        : action && <ActionForm key={action} detail={detail} action={action} onCancel={() => setAction('')} onDone={done} />}
      {detail.policy && (
        <>
          <h4>制度与材料核对</h4>
          <table className="business-table"><thead><tr><th>办理阶段</th><th>制度</th><th>条款</th><th>需处理事项</th></tr></thead><tbody>
            {detail.policy.sources.map((x, i) => <tr key={i}><td>{x.stage === 'decision' ? '审批' : '实际结果'}</td><td>{x.citation.title}</td><td>{x.citation.heading}</td><td>{x.problems.join('；') || '当前依据可核对'}</td></tr>)}
          </tbody></table>
          <table className="business-table"><thead><tr><th>办理阶段</th><th>材料</th><th>状态</th></tr></thead><tbody>
            {detail.policy.requirements.map((x, i) => <tr key={i}><td>{x.stage === 'decision' ? '审批' : '实际结果'}</td><td>{x.material}</td><td>{x.status === 'provided' ? '已提供' : '待补充或重核'}</td></tr>)}
          </tbody></table>
          {detail.policy.needs_recheck && <p className="note-block">制度或材料已有变化，请重新核对后再继续办理。</p>}
        </>
      )}
      <h4>本事项原件</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传原件。</li>}
        {detail.originals.map((o, i) => 'error' in o ? <li key={i}>{o.error}</li> : (
          <li key={o.id}><a href={timeOriginalUrl(r.id, o.id)}>{o.filename}</a><span> · {o.reason}{detail.staff ? ' · ' + (o.office_employee_visible ? '本人可见' : '仅人事办理可见') : ''}</span></li>
        ))}
      </ul>
      <h4>修改、审批与实际处理记录</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>事项</th><th>办理人</th><th>说明</th></tr></thead><tbody>
        {(d.history ?? []).map((h, i) => <tr key={i}><td>{h.on}</td><td>{HISTORY[h.action] ?? '人事办理'}</td><td>{h.actor_identity?.display_name || h.actor || '原记录未分列'}</td><td>{h.note}</td></tr>)}
      </tbody></table>
      <h4>历史报告</h4>
      {reports === null ? <p className="muted">正在读取历史报告…</p> : reports.length === 0 ? <p className="muted">尚未保存报告。</p> : (
        <table className="business-table"><thead><tr><th>保存时间</th><th>范围</th><th>下载</th></tr></thead><tbody>
          {reports.map((x) => <tr key={x.id}><td>{x.at}</td><td>{x.audience === 'self' ? '本人可见' : '人事办理'}</td>
            <td><a href={timeReportUrl(r.id, x.id, 'xlsx')}>Excel</a> · <a href={timeReportUrl(r.id, x.id, 'html')}>中文报告</a></td></tr>)}
        </tbody></table>
      )}
    </section>
  );
}

export function PeopleTime({ profile, openId }: { profile: PeopleProfile; openId?: string }) {
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draftQuery, setDraftQuery] = useState('');
  const [items, setItems] = useState<{ record: TimeRecord; employee: TimeEmployee }[] | null>(null);
  const [selected, setSelected] = useState(openId ?? '');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try { setItems((await listTime(filters.q, filters.status)).items); setError(''); } catch (err) { setError(message(err)); }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  const canCreate = profile.operator || profile.admin || (profile.employee && profile.roles.includes('BUSINESS_USER'));
  return (
    <div className="movement-page people-time">
      <form className="business-search conduct-search" aria-label="查询人事事项" onSubmit={(e) => { e.preventDefault(); setFilters({ ...filters, q: draftQuery.trim() }); }}>
        <input aria-label="事项编号" placeholder="事项编号" maxLength={160} value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
        <select aria-label="状态" value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
          <option value="">全部状态</option>{Object.entries(STATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <button type="submit">查询</button>
        {canCreate && !creating && <button type="button" className="primary" onClick={() => setCreating(true)}>提交人事事项</button>}
      </form>
      {creating && <NewTime profile={profile} onCancel={() => setCreating(false)} onCreated={async (id) => { setCreating(false); await load(); if (id) setSelected(id); }} />}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!items && !error && <p>正在读取人事事项…</p>}
      {items && (
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>员工</th><th>事项编号</th><th>类别</th><th>日期</th><th>申请数量</th><th>实际数量</th><th>状态</th></tr></thead>
            <tbody>
              {items.length === 0 && <tr><td colSpan={7}>没有人事事项。</td></tr>}
              {items.map(({ record: r, employee: e }) => (
                <tr key={r.id} aria-selected={r.id === selected}>
                  <td>{e.data.name}</td>
                  <td><button type="button" className="link" onClick={() => setSelected(r.id === selected ? '' : r.id)}>{r.data.code}</button></td>
                  <td>{TYPES[r.data.category]}</td><td>{r.data.starts_on} 至 {r.data.ends_on}</td>
                  <td className="business-number">{r.data.quantity}</td><td className="business-number">{r.data.actual_quantity ?? '待登记'}</td>
                  <td><span className="biz-state" data-state={STATE_CHIP[r.data.status] ?? 'draft'}>{STATES[r.data.status] ?? r.data.status}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {selected && <Detail key={selected} id={selected} onChanged={load} />}
    </div>
  );
}
