import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, getLeave, leaveAction, leaveOriginalUrl, leaveReportUrl, listLeave, listLeaveReports, listTimeEmployees, saveLeaveReport, uploadLeaveOriginal,
  type LeaveAccount, type LeaveBalance, type LeaveDetail, type LeaveSource, type PeopleProfile, type TimeEmployee,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 假额与请假归属 (replaces web/office_leave.js). */
const STATES: Record<string, string> = { draft: '待核准额度', approved: '办理中', closed: '已关账' };
const CHIP: Record<string, string> = { draft: 'draft', approved: 'pending', closed: 'posted' };
export const LEAVE_ACTIONS: Record<string, string> = {
  create: '登记假额账户', edit: '更正待核准额度', upload: '上传额度依据', approve: '核准额度', adjust: '调整额度', 'credit-review': '重新核对额度依据',
  allocate: '核对请假归属', exclude: '登记未计入依据', 'release-allocation': '解除归属', 'release-exclusion': '解除排除', reconcile: '确认余额核对',
  close: '确认关账', reopen: '重开更正', report: '保存Excel与中文报告',
};
const EVENTS: Record<string, string> = {
  draft: '登记待核准额度', edited: '更正待核准额度', approved: '核准额度', adjusted: '调整额度', 'credit.evidence-reviewed': '重新核对额度依据',
  'allocation.reviewed': '核对请假归属', 'source.excluded': '登记未计入依据', 'allocation.released': '解除归属', 'exclusion.released': '解除排除',
  reconciled: '确认余额核对', closed: '确认关账', reopened: '重开更正', 'original.uploaded': '上传额度依据',
};
const DISPOSITION: Record<string, string> = { assigned: '已归属', excluded: '未计入', unclassified: '待明确归属' };
const CONFIRM = '我已核对本次员工、天数、来源和依据';
const ACCOUNT_ACTIONS = ['edit', 'upload', 'approve', 'adjust', 'reconcile', 'close', 'reopen'];
const available = (status: string, open: boolean, b: LeaveBalance) => (status === 'closed' ? '已关账' : open ? b.available_days : '待核对');
const minDate = (a: string, b: string) => (a < b ? a : b);
const maxDate = (a: string, b: string) => (a > b ? a : b);

function AccountFields({ value, onChange }: { value: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  const set = (k: string) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  return (
    <>
      <label>公司核准假类<input required maxLength={60} value={value.label} onChange={set('label')} /></label>
      <label>额度开始日期<input type="date" required value={value.starts_on} onChange={set('starts_on')} /></label>
      <label>额度结束日期<input type="date" required value={value.ends_on} onChange={set('ends_on')} /></label>
      <label>待核准天数<input type="number" min="0" step="0.01" required value={value.opening_days} onChange={set('opening_days')} /></label>
      <label>额度制度或批准依据编号<input required maxLength={200} value={value.reference} onChange={set('reference')} /></label>
      <p className="muted business-form-wide">同一员工、同一假类及重叠期间使用原账户。核准前的天数不作为可用额度。</p>
    </>
  );
}

function NewAccount({ profile, onCancel, onCreated }: { profile: PeopleProfile; onCancel: () => void; onCreated: (id: string) => Promise<void> }) {
  const y = String(new Date().getFullYear());
  const [employees, setEmployees] = useState<TimeEmployee[] | null>(null);
  const [value, setValue] = useState<Record<string, string>>({
    employee_id: profile.employee?.id ?? '', code: (profile.mode === 'production' ? 'LB-' : 'TEST-LB-') + crypto.randomUUID().replaceAll('-', '').slice(0, 12),
    label: '', starts_on: y + '-01-01', ends_on: y + '-12-31', opening_days: '', reference: '',
  });
  const created = useRef('');
  useEffect(() => { listTimeEmployees().then((r) => setEmployees(r.items)).catch(() => setEmployees([])); }, []);
  return (
    <WriteForm label={LEAVE_ACTIONS.create} confirm={CONFIRM} onCancel={onCancel} onDone={() => onCreated(created.current)}
      submit={async (reason) => { created.current = (await leaveAction(null, 'create', 0, reason, value)).id; }}>
      <label>员工<select required value={value.employee_id} onChange={(e) => setValue({ ...value, employee_id: e.target.value })}>
        <option value="">{employees === null ? '正在读取…' : '请选择'}</option>
        {(employees ?? []).map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
      <label>账户编号<input required maxLength={39} value={value.code} onChange={(e) => setValue({ ...value, code: e.target.value })} /></label>
      <AccountFields value={value} onChange={setValue} />
    </WriteForm>
  );
}

/** Actions that cite the account's own originals: approve, adjust, allocate, exclude, releases, credit review, reconcile, close, reopen. */
function EvidenceAction({ detail, action, source, creditId, onCancel, onDone }: {
  detail: LeaveDetail; action: string; source?: LeaveSource; creditId?: string; onCancel: () => void; onDone: () => Promise<void>;
}) {
  const d = detail.record.data;
  const s = source?.source?.data;
  const starts = s ? maxDate(d.starts_on, s.starts_on) : '';
  const ends = s ? minDate(d.ends_on, s.ends_on) : '';
  const [v, setV] = useState({
    reference: '', days: action === 'allocate' && source ? (d.allocations?.[source.request_id]?.days ?? (starts === s?.starts_on && ends === s?.ends_on ? source.quantity : '')) : '',
    starts_on: starts, ends_on: ends,
  });
  const [picked, setPicked] = useState<string[]>([]);
  const originals = detail.originals.filter((o): o is { id: string; filename: string; reason: string } => !('error' in o));
  const submit = async (reason: string) => {
    if (!picked.length) throw new ApiError('请由人事经办先上传本账户实际依据，再选择本次核对的原件。', 0);
    const fields: Record<string, unknown> = { evidence_ids: picked, reference: v.reference };
    if (action === 'adjust' || action === 'allocate') fields.days = v.days;
    if (source && (action === 'allocate' || action === 'exclude')) Object.assign(fields, { request_id: source.request_id, request_version: source.source_version });
    if (action === 'allocate') Object.assign(fields, { starts_on: v.starts_on, ends_on: v.ends_on });
    if (source && action.startsWith('release-')) fields.request_id = source.request_id;
    if (action === 'credit-review') fields.credit_id = creditId;
    if (action === 'reconcile' || action === 'close') fields.fingerprint = detail.fingerprint;
    await leaveAction(detail.record.id, action, detail.record.version, reason, fields);
  };
  return (
    <WriteForm label={LEAVE_ACTIONS[action]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {action === 'adjust' && <>
        <label>调整天数<input type="number" step="0.01" required value={v.days} onChange={(e) => setV({ ...v, days: e.target.value })} /></label>
        <p className="muted business-form-wide">增加填正数、减少填负数；已用及占用仍按原依据保留。</p>
      </>}
      {action === 'allocate' && s && source && <>
        <p className="business-form-wide">{s.code} · 请假 {source.quantity} 天</p>
        <label>归属开始日期<input type="date" required value={v.starts_on} onChange={(e) => setV({ ...v, starts_on: e.target.value })} /></label>
        <label>归属结束日期<input type="date" required value={v.ends_on} onChange={(e) => setV({ ...v, ends_on: e.target.value })} /></label>
        <label>本账户归属天数<input type="number" min="0.01" step="0.01" required value={v.days} onChange={(e) => setV({ ...v, days: e.target.value })} /></label>
        <p className="muted business-form-wide">跨期间请明确本账户实际天数；各账户合计不能超过原请假，不按自然日自动拆分。</p>
      </>}
      {action === 'exclude' && s && <p className="muted business-form-wide">说明 {s.code} 未计入本账户的原因，并选择实际依据。原申请和其他账户归属继续保留。</p>}
      {action.startsWith('release-') && <p className="muted business-form-wide">解除本账户的该项登记，保留原归属或排除依据及处理记录。</p>}
      {action === 'reconcile' && <p className="muted business-form-wide">请逐项核对本账户当前额度、请假归属及排除原因后保存。</p>}
      {action === 'close' && <p className="muted business-form-wide">请在额度期间结束且占用已处理后，依据当前余额核对结果确认关账。关账后保留余量记录，后续更正需重开。</p>}
      {action === 'reopen' && <p className="muted business-form-wide">保留原关账记录和报告，填写原因后重新办理，并重新核对后续更正。</p>}
      <fieldset className="business-form-wide">
        <legend>本账户的实际依据原件</legend>
        {originals.length === 0 && <span className="muted">尚未上传依据原件。</span>}
        {originals.map((o) => <label key={o.id} className="check-row">
          <input type="checkbox" checked={picked.includes(o.id)} onChange={(e) => setPicked(e.target.checked ? [...picked, o.id] : picked.filter((x) => x !== o.id))} />{o.filename}</label>)}
      </fieldset>
      <label>批准或核对依据编号<input required maxLength={200} value={v.reference} onChange={(e) => setV({ ...v, reference: e.target.value })} /></label>
    </WriteForm>
  );
}

function AccountAction({ detail, action, onCancel, onDone }: { detail: LeaveDetail; action: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, d = r.data;
  const [value, setValue] = useState<Record<string, string>>({ label: d.label, starts_on: d.starts_on, ends_on: d.ends_on, opening_days: String(d.opening_days ?? ''), reference: d.reference ?? '' });
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  if (action === 'edit') return (
    <WriteForm label={LEAVE_ACTIONS.edit} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={(reason) => leaveAction(r.id, 'edit', r.version, reason, value).then(() => undefined)}>
      <AccountFields value={value} onChange={setValue} />
    </WriteForm>
  );
  if (action === 'upload') return (
    <WriteForm label={LEAVE_ACTIONS.upload} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      if (!file) throw new ApiError('请选择本账户的依据文件。', 0);
      await uploadLeaveOriginal(r.id, file, r.version, reason, detail.staff && visible);
    }}>
      <label>本账户依据<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.docx,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
      {detail.staff ? <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向员工本人提供此依据</label>
        : <p className="muted business-form-wide">本人上传的依据可由本人及已授权的人事经办核对。</p>}
    </WriteForm>
  );
  if (action === 'report') return (
    <WriteForm label={LEAVE_ACTIONS.report} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={(reason) => saveLeaveReport(r.id, r.version, reason).then(() => undefined)}>
      <p className="muted business-form-wide">保存本次额度、原请假、归属核对及处理轨迹的新报告，保留旧报告。</p>
    </WriteForm>
  );
  return <EvidenceAction detail={detail} action={action} onCancel={onCancel} onDone={onDone} />;
}

function Detail({ id, onOpen, onOpenTime, onChanged }: { id: string; onOpen: (id: string) => void; onOpenTime?: (id: string) => void; onChanged: () => Promise<void> }) {
  const [detail, setDetail] = useState<LeaveDetail | null>(null);
  const [reports, setReports] = useState<{ id: string; at: string; audience: string }[] | null>(null);
  const [form, setForm] = useState<{ action: string; source?: LeaveSource; creditId?: string } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try {
      setDetail(await getLeave(id)); setError('');
      listLeaveReports(id).then((r) => setReports(r.items)).catch(() => setReports([]));
    } catch (err) { setError(message(err, '暂时无法读取假额账户，请刷新后重试。')); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取假额账户…</p>;
  const r = detail.record, d = r.data, b = detail.balance;
  const can = (a: string) => detail.actions.includes(a);
  const done = async () => {
    setNotice('额度办理已保存，原账户、修改及审批记录继续保留。'); setForm(null); await load(); await onChanged();
  };
  const start = (action: string, source?: LeaveSource, creditId?: string) => { setNotice(''); setForm({ action, source, creditId }); };
  return (
    <section className="panel" aria-label={'假额账户 ' + d.code}>
      <header className="movement-detail-head">
        <h3>{detail.employee.data.name} · {d.code} · {d.label}</h3>
        <span className="biz-state" data-state={CHIP[d.status]}>{STATES[d.status]}</span>
      </header>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <p className="muted">{d.starts_on} 至 {d.ends_on}</p>
      <div className="business-metrics">
        <div><span>核准天数</span><strong>{b.approved_days}</strong></div>
        <div><span>实际已用</span><strong>{b.used_days}</strong></div>
        <div><span>批准占用</span><strong>{b.reserved_days}</strong></div>
        <div><span>{d.status === 'closed' ? '关账未用余量' : '当前可用'}</span>
          <strong>{d.status === 'closed' ? (b.verified ? b.ledger_remaining_days : '待重核') : detail.allocation_open ? b.available_days : '待核对，不确认可用'}</strong></div>
      </div>
      {detail.issues.length > 0 && <ul className="note-block">{detail.issues.map((x, i) => <li key={i}>{x}</li>)}</ul>}
      {!form && <div className="actions">
        {detail.actions.filter((a) => ACCOUNT_ACTIONS.includes(a)).map((a) => <button key={a} type="button" className="secondary" onClick={() => start(a)}>{LEAVE_ACTIONS[a]}</button>)}
        <button type="button" className="quiet" onClick={() => start('report')}>{LEAVE_ACTIONS.report}</button>
      </div>}
      {form && (form.source || form.creditId
        ? <EvidenceAction key={form.action + (form.source?.request_id ?? form.creditId)} detail={detail} action={form.action} source={form.source} creditId={form.creditId}
            onCancel={() => setForm(null)} onDone={done} />
        : <AccountAction key={form.action} detail={detail} action={form.action} onCancel={() => setForm(null)} onDone={done} />)}
      <h4>原请假与跨账户核对</h4>
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr><th>原请假</th><th>期间及数量</th><th>本账户处理</th><th>各账户已登记归属</th><th>需核对事项</th><th>办理</th></tr></thead>
          <tbody>
            {detail.sources.length === 0 && <tr><td colSpan={6}>期间内没有本人的请假事项。</td></tr>}
            {detail.sources.map((x) => {
              const s = x.source?.data, a = d.allocations?.[x.request_id], e = d.exclusions?.[x.request_id];
              return (
                <tr key={x.request_id}>
                  <td>{s ? (onOpenTime ? <button type="button" className="link" onClick={() => onOpenTime(x.request_id)}>{s.code}</button> : s.code) : '来源待核对'}</td>
                  <td>{s ? `${s.starts_on} 至 ${s.ends_on} · ${x.quantity} 天` : '请核对原申请'}</td>
                  <td>{[DISPOSITION[x.disposition] ?? '待核对', x.account_days ? x.account_days + ' 天' : '', x.basis_note ?? ''].filter(Boolean).join(' · ')}</td>
                  <td>{x.peers.map((p) => <button key={p.account_id} type="button" className="link" onClick={() => onOpen(p.account_id)}>{p.code}：{p.days} 天（{p.stage === 'used' ? '已用' : '占用'}）</button>)}</td>
                  <td>{x.problems.join('；') || '已核对'}</td>
                  <td className="table-actions">
                    {!form && can('allocate') && s && ['approved', 'recorded'].includes(s.status) && <button type="button" className="quiet" onClick={() => start('allocate', x)}>核对归属</button>}
                    {!form && can('exclude') && s && <button type="button" className="quiet" onClick={() => start('exclude', x)}>未计入本账户</button>}
                    {!form && can('release-allocation') && a?.state === 'active' && <button type="button" className="quiet" onClick={() => start('release-allocation', x)}>解除归属</button>}
                    {!form && can('release-exclusion') && e?.state === 'active' && <button type="button" className="quiet" onClick={() => start('release-exclusion', x)}>解除排除</button>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {detail.staff && <>
        <h4>额度批准与调整</h4>
        <table className="business-table"><thead><tr><th>日期</th><th>事项</th><th>天数</th><th>批准依据</th><th>办理</th></tr></thead><tbody>
          {d.credits.map((x) => <tr key={x.id}><td>{x.on}</td><td>{x.kind === 'opening' ? '初始核准' : '额度调整'}</td><td className="business-number">{x.days}</td><td>{x.reference}</td>
            <td>{!form && can('credit-review') && <button type="button" className="quiet" onClick={() => start('credit-review', undefined, x.id)}>重新核对依据</button>}</td></tr>)}
        </tbody></table>
      </>}
      <h4>本账户依据原件</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传依据。</li>}
        {detail.originals.map((o, i) => 'error' in o ? <li key={i}>{o.error}</li> : (
          <li key={o.id}><a href={leaveOriginalUrl(r.id, o.id)}>{o.filename}</a><span> · {o.reason}{detail.staff ? ' · ' + (o.office_employee_visible ? '本人可见' : '仅人事办理可见') : ''}</span></li>
        ))}
      </ul>
      <h4>修改与审批轨迹</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th></tr></thead><tbody>
        {d.history.map((h, i) => <tr key={i}><td>{h.on}</td><td>{EVENTS[h.action] ?? '额度办理'}</td><td>{h.actor_identity?.display_name || h.actor || '原记录未分列'}</td><td>{h.note || '本人进度未列内部意见'}</td></tr>)}
      </tbody></table>
      <h4>历史报告</h4>
      {reports === null ? <p className="muted">正在读取历史报告…</p> : reports.length === 0 ? <p className="muted">尚未保存报告。</p> : (
        <table className="business-table"><thead><tr><th>保存日期</th><th>范围</th><th>下载</th></tr></thead><tbody>
          {reports.map((x) => <tr key={x.id}><td>{x.at}</td><td>{x.audience === 'self' ? '本人进度' : '人事办理'}</td>
            <td><a href={leaveReportUrl(r.id, x.id, 'xlsx')}>Excel</a> · <a href={leaveReportUrl(r.id, x.id, 'html')}>中文报告</a></td></tr>)}
        </tbody></table>
      )}
    </section>
  );
}

export function PeopleLeave({ profile, openId, openTime }: { profile: PeopleProfile; openId?: string; openTime?: (id: string) => void }) {
  const [filters, setFilters] = useState({ q: '', year: String(new Date().getFullYear()) });
  const [draft, setDraft] = useState(filters);
  const [items, setItems] = useState<{ record: LeaveAccount; employee: TimeEmployee; balance: LeaveBalance; allocation_open: boolean }[] | null>(null);
  const [selected, setSelected] = useState(openId ?? '');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try { setItems((await listLeave(filters.q, filters.year)).items); setError(''); } catch (err) { setError(message(err, '暂时无法读取假额账户，请刷新后重试。')); }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  return (
    <div className="movement-page people-leave">
      <p className="muted">按公司已核准假额登记；申请、批准占用和实际使用分别核对。</p>
      <form className="business-search conduct-search" aria-label="查询假额账户" onSubmit={(e) => { e.preventDefault(); setFilters({ q: draft.q.trim(), year: draft.year }); }}>
        <input aria-label="账户编号或假类" placeholder="账户编号或假类" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        <input aria-label="额度期间涉及年份" type="number" min="1900" max="2200" step="1" value={draft.year} onChange={(e) => setDraft({ ...draft, year: e.target.value })} />
        <button type="submit">查询</button>
        {profile.operator && !creating && <button type="button" className="primary" onClick={() => setCreating(true)}>{LEAVE_ACTIONS.create}</button>}
      </form>
      {creating && <NewAccount profile={profile} onCancel={() => setCreating(false)} onCreated={async (id) => { setCreating(false); await load(); if (id) setSelected(id); }} />}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!items && !error && <p>正在读取假额账户…</p>}
      {items && (
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>员工</th><th>账户与假类</th><th>期间</th><th>状态</th><th>核准天数</th><th>已用</th><th>占用</th><th>可用</th></tr></thead>
            <tbody>
              {items.length === 0 && <tr><td colSpan={8}>没有假额账户。</td></tr>}
              {items.map(({ record: r, employee: e, balance: b, allocation_open: open }) => (
                <tr key={r.id} aria-selected={r.id === selected}>
                  <td>{e.data.name}</td>
                  <td><button type="button" className="link" onClick={() => setSelected(r.id === selected ? '' : r.id)}>{r.data.code} · {r.data.label}</button></td>
                  <td>{r.data.starts_on} 至 {r.data.ends_on}</td>
                  <td><span className="biz-state" data-state={CHIP[r.data.status]}>{STATES[r.data.status]}</span></td>
                  <td className="business-number">{b.approved_days}</td><td className="business-number">{b.used_days}</td>
                  <td className="business-number">{b.reserved_days}</td><td className="business-number">{available(r.data.status, open, b)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {selected && <Detail key={selected} id={selected} onOpen={setSelected} onOpenTime={openTime} onChanged={load} />}
    </div>
  );
}
