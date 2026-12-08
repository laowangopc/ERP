import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, advanceAccess, advanceEmployees, advanceFunding, advanceFundingOptions, advanceOriginalUrl, advanceProfile, advanceReportUrl, advanceReports,
  advanceReturnOptions, advanceWrite, getAdvance, listAdvances, uploadAdvanceOriginal,
  type AdvanceEmployee, type AdvanceFields, type AdvanceProfile, type AdvanceRecord, type PeopleProfile,
} from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/** 人员与薪资 · 员工借款与备用金申请 (replaces web/office_employee_advances.js). */
export const STATES: Record<string, string> = {
  draft: '待完善', returned: '退回核对', pending: '待审批', approved: '已批准', cancelled: '已取消', revocation_pending: '撤销待审批', revoked: '已撤销',
};
const CHIP: Record<string, string> = { draft: 'draft', returned: 'blocked', pending: 'pending', approved: 'posted', cancelled: 'cancelled', revocation_pending: 'pending', revoked: 'cancelled' };
export const ACTIONS: Record<string, string> = {
  edit: '修改申请', upload: '补充原件', submit: '提交审批', withdraw: '撤回审批', approve: '批准申请', return: '退回核对', cancel: '取消申请', revise: '创建更正版本',
  request_revoke: '申请撤销', approve_revoke: '批准撤销', reject_revoke: '保留原批准',
};
const CATEGORIES: Record<string, string> = { employee_loan: '员工借款', expense_advance: '业务备用金' };
const CONFIRM = '已核对员工、金额、用途和日期，保留原申请及历史报告';
const SAVED = '本次申请办理已保存，原记录和历史报告继续保留。';
const MAX_FILE = 8 * 1024 * 1024;
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
/** Who the page was rendered for (the classic probe's signature). */
export const advanceAudience = (p: AdvanceProfile) => JSON.stringify([p.operator, p.reviewer, p.employee?.id ?? null]);

/** What the classic business page opens for funding, returns, clearance and payroll offsets. */
export interface AdvanceBusiness {
  openFunding?: (request: Awaited<ReturnType<typeof advanceFundingOptions>>) => void;
  openReturn?: (options: Record<string, unknown>) => void;
  openSource?: (kind: 'employee_advance_expense_clearance' | 'employee_advance_payroll_offset', fundingId: string) => void;
  openDocument?: (id: string) => void;
}

function AdvanceForm({ label, submit, children, onCancel, onDone }: { label: string; submit: (reason: string) => Promise<void>; children?: React.ReactNode; onCancel: () => void; onDone: () => Promise<void> }) {
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <form className="archive-contact-form" aria-label={label} onSubmit={async (e) => {
      e.preventDefault(); setBusy(true); setError('');
      try { await submit(reason.trim()); await onDone(); } catch (err) { setError(message(err, '暂时未能完成本次办理，请刷新核对申请结果后重试。')); } finally { setBusy(false); }
    }}>
      <h4>{label}</h4>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {children}
        <label className="business-form-wide">办理说明<textarea required minLength={4} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <label className="check-row business-form-wide"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{CONFIRM}</label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || !confirmed || reason.trim().length < 4}>保存本次办理</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

/** Create, edit or revise one request. */
function RecordForm({ profile, row, revise, onCancel, onDone }: {
  profile: AdvanceProfile; row?: AdvanceRecord | null; revise?: boolean; onCancel: () => void; onDone: (id: string) => Promise<void>;
}) {
  const f: Partial<AdvanceFields> = row?.data.fields ?? {};
  const employee = row?.data.employee ?? profile.employee;
  const [v, setV] = useState({
    code: revise ? '' : f.code ?? (profile.data_mode === 'production' ? '' : 'TEST-') + 'EA-' + crypto.randomUUID().slice(0, 8), name: f.name ?? '',
    employee_id: f.employee_id ?? employee?.id ?? '', category: f.category ?? 'expense_advance', amount: f.amount ?? '', requested_on: f.requested_on ?? today(),
    expected_payment_on: f.expected_payment_on ?? today(), return_by: f.return_by ?? '', purpose: f.purpose ?? '',
  });
  const [employees, setEmployees] = useState<AdvanceEmployee[]>(employee ? [employee] : []);
  const [search, setSearch] = useState('');
  const [helperError, setHelperError] = useState('');
  const created = useRef('');
  const pick = !row && profile.operator;
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const submit = async (reason: string) => {
    const fields = { ...v, currency: 'CNY' };
    created.current = (await advanceWrite(row ? `/${row.id}/actions/${revise ? 'revise' : 'edit'}` : '', row?.version ?? 0, reason, fields)).id;
  };
  return (
    <AdvanceForm label={revise ? '创建更正申请' : row ? '修改申请' : '员工借款与备用金申请'} submit={submit} onCancel={onCancel} onDone={() => onDone(created.current)}>
      {helperError && <div className="react-error business-form-wide" role="alert"><p>{helperError}</p></div>}
      <label>申请编号<input required maxLength={40} readOnly={Boolean(row) && !revise} value={v.code} onChange={text('code')} /></label>
      <label>申请名称<input required maxLength={120} value={v.name} onChange={text('name')} /></label>
      {pick && <label>工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" onClick={() => {
          const query = search; setHelperError('');
          advanceEmployees(query).then((r) => { setEmployees(r.items); setV((x) => ({ ...x, employee_id: '' })); }).catch((err) => setHelperError(message(err, '读取未完成，请稍后重试。')));
        }}>查询员工</button></span></label>}
      <label>申请员工<select required disabled={!pick} value={v.employee_id} onChange={text('employee_id')}><option value="">请选择</option>
        {employees.map((x) => <option key={x.id} value={x.id}>{x.code} · {x.name}</option>)}</select></label>
      <label>类别<select required value={v.category} onChange={text('category')}>{Object.entries(CATEGORIES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      <label>申请金额（元）<input type="number" required min="0.01" max="999999999999.99" step="0.01" value={v.amount} onChange={text('amount')} /></label>
      <label>申请日期<input type="date" required value={v.requested_on} onChange={text('requested_on')} /></label>
      <label>预计付款日期<input type="date" required value={v.expected_payment_on} onChange={text('expected_payment_on')} /></label>
      <label>预计归还日期<input type="date" required value={v.return_by} onChange={text('return_by')} /></label>
      <label className="business-form-wide">用途与归还安排<textarea required minLength={4} maxLength={2000} value={v.purpose} onChange={text('purpose')} /></label>
    </AdvanceForm>
  );
}

function Funding({ data, operator, business, onError }: { data: AdvanceRecord; operator: boolean; business: AdvanceBusiness; onError: (text: string) => void }) {
  const x = data.funding;
  if (!x) return null;
  const run = (fn: () => Promise<void>) => () => { fn().catch((err) => onError(message(err, '暂时未能完成本次办理，请刷新核对申请结果后重试。'))); };
  return <>
    <h4>已关联实际发放</h4>
    <p>待审批占用 {money(x.reserved)} 元 · 已关联发放未冲销 {money(x.funded)} 元 · 当前已关联员工应收 {x.current_linked_outstanding === null ? '待核对' : money(x.current_linked_outstanding) + ' 元'}</p>
    <p className="muted">{x.scope}</p>
    {x.problems.map((p) => <p key={p} className="access-notice" role="status">{p}</p>)}
    <table className="business-table"><thead><tr><th>发放原单</th><th>实际日期</th><th>记账日期</th><th>金额（元）</th><th>当前余额（元）</th><th>计入状态</th><th>原凭证</th></tr></thead><tbody>
      {x.items.length === 0 && <tr><td colSpan={7}>尚未关联实际发放。</td></tr>}
      {x.items.map((r) => {
        const open = r.active && r.remaining && r.remaining !== '0.00' && operator;
        return <tr key={r.id}><td>{r.code}</td><td>{r.actual_on}</td><td>{r.posting_date}</td><td className="business-number">{money(r.amount)}</td>
          <td className="business-number">{r.active ? (r.remaining === null ? '待核对' : money(r.remaining)) : '不计入'}</td><td>{r.active ? '计入本申请' : '已冲销，保留历史'}</td>
          <td>{r.document_id ? <span className="actions">
            {business.openDocument && <button type="button" className="link" onClick={() => business.openDocument!(r.document_id!)}>查看原单</button>}
            {open && business.openReturn && <button type="button" className="link" onClick={run(async () => business.openReturn!(await advanceReturnOptions(r.document_id!)))}>办理归还</button>}
            {open && business.openSource && <button type="button" className="link" onClick={() => business.openSource!('employee_advance_expense_clearance', r.document_id!)}>报销核销</button>}
            {open && business.openSource && <button type="button" className="link" onClick={() => business.openSource!('employee_advance_payroll_offset', r.document_id!)}>工资抵扣</button>}
          </span> : '本人申请范围'}</td></tr>;
      })}</tbody></table>
  </>;
}

type FormState = null | { action: string };

function Detail({ id, profile, business, onOpen, onChanged, onLost }: {
  id: string; profile: AdvanceProfile; business: AdvanceBusiness; onOpen: (id: string) => void; onChanged: () => Promise<void>; onLost: (text: string) => void;
}) {
  const [data, setData] = useState<AdvanceRecord | null>(null);
  const [form, setForm] = useState<FormState>(null);
  const [reports, setReports] = useState<Awaited<ReturnType<typeof advanceReports>> | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { const d = await getAdvance(id); setData(d); setError(''); advanceReports(id).then(setReports).catch(() => setReports({ items: [] })); }
    catch (err) { setError(message(err)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  // The classic probe: a lost action, mode or version change closes an open form; with none open, the record (or its funding) is re-read.
  const shown = useRef<{ data: AdvanceRecord | null; form: FormState }>({ data: null, form: null });
  shown.current = { data, form };
  useEffect(() => {
    const timer = window.setInterval(() => {
      const { data: was, form: open } = shown.current;
      if (!was) return;
      advanceAccess(id).then(async (now) => {
        const requested = open && open.action !== 'report' ? open.action : '';
        if (now.mode === was.mode && !open && (now.version !== was.version || was.actions.some((x) => !now.actions.includes(x)))) { await load(); return; }
        if (now.mode !== was.mode || now.version !== was.version || (requested && !now.actions.includes(requested))) { onLost('申请或办理权限已有变化，请重新打开当前可见申请。'); return; }
        if (!open) { const funding = await advanceFunding(id); if (shown.current.data === was && !shown.current.form && funding.sha256 !== was.funding?.sha256) await load(); }
      }).catch((err) => { if (err instanceof ApiError && [401, 403, 404, 409].includes(err.status)) onLost('当前账号不能继续查看原申请，请重新打开本人可见资料。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [id, load, onLost]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取申请…</p>;
  const d = data.data, f = d.fields;
  const done = async (next?: string) => {
    setForm(null); setNotice(SAVED); await onChanged();
    if (next && next !== id) onOpen(next); else await load();
  };
  const action = form?.action ?? '';
  const canFund = profile.operator && d.status === 'approved' && !data.superseded && Boolean(business.openFunding);
  return (
    <section className="panel" aria-label={'借款申请 ' + f.name}>
      <header className="movement-detail-head"><h3>借款申请 · {f.name}</h3><span className="biz-state" data-state={CHIP[d.status] ?? 'draft'}>{data.status_label ?? STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{d.employee.code} · {d.employee.name}{data.superseded ? ' · 原版本保留历史' : ''}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!form && <div className="actions">
        {data.actions.map((a) => <button key={a} type="button" className={a === 'approve' || a === 'submit' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setForm({ action: a }); }}>{ACTIONS[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => { setNotice(''); setForm({ action: 'report' }); }}>保存Excel与中文报告</button>
        {canFund && <button type="button" className="quiet" onClick={() => { setError(''); advanceFundingOptions(id).then((r) => business.openFunding!(r)).catch((err) => setError(message(err))); }}>关联实际付款并入账</button>}
        {d.replaces_id && <button type="button" className="quiet" onClick={() => onOpen(d.replaces_id!)}>查看更正前申请</button>}
      </div>}
      {(action === 'edit' || action === 'revise') && <RecordForm profile={profile} row={data} revise={action === 'revise'} onCancel={() => setForm(null)} onDone={(next) => done(next)} />}
      {action === 'upload' && <AdvanceForm label="补充本申请原件" onCancel={() => setForm(null)} onDone={() => done()} submit={async (reason) => {
        if (!file || file.size > MAX_FILE) throw new ApiError('请选择不超过八兆的本申请核对原件。', 0);
        await uploadAdvanceOriginal(id, file, data.version, reason, data.mode === 'finance' && visible);
      }}>
        <label>核对原件<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        {data.mode === 'finance' && <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向申请员工提供这份原件</label>}
      </AdvanceForm>}
      {action && !['edit', 'revise', 'upload'].includes(action) && <AdvanceForm label={action === 'report' ? '保存本次申请报告' : ACTIONS[action] ?? '办理'} onCancel={() => setForm(null)} onDone={() => done()}
        submit={(reason) => advanceWrite(action === 'report' ? `/${id}/reports` : `/${id}/actions/${action}`, data.version, reason, {}).then(() => undefined)}>
        <p className="muted business-form-wide">{action === 'report' ? '按当前可见范围保存新报告，原申请及旧报告继续保留。' : `${f.name} · ${ACTIONS[action]}`}</p>
      </AdvanceForm>}
      <p className="muted">{data.financial_stage}</p>
      <table className="business-table"><thead><tr><th>项目</th><th>申请内容</th></tr></thead><tbody>
        {([['编号', f.code], ['类别', CATEGORIES[f.category] ?? f.category], ['申请金额（元）', money(f.amount)], ['申请日期', f.requested_on], ['预计付款日期', f.expected_payment_on],
          ['预计归还日期', f.return_by], ['用途', f.purpose]] as [string, string][]).map(([k, x]) => <tr key={k}><td>{k}</td><td>{x}</td></tr>)}</tbody></table>
      <Funding data={data} operator={profile.operator} business={business} onError={setError} />
      <h4>本次可见原件</h4>
      <ul className="movement-changes">
        {data.originals.length === 0 && <li className="muted">尚未上传原件。</li>}
        {data.originals.map((o, i) => <li key={i}>{'error' in o ? o.error : <a href={advanceOriginalUrl(id, o.id)}>{o.filename}</a>}</li>)}
      </ul>
      <h4>修改、审批与撤销记录</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>原版本</th><th>原金额（元）</th><th>原用途</th></tr></thead><tbody>
        {d.history.length === 0 && <tr><td colSpan={5}>暂无办理记录。</td></tr>}
        {d.history.map((x, i) => { const p = x.previous?.fields ?? x.previous_fields; return <tr key={i}><td>{x.at}</td><td>{ACTIONS[x.action] ?? '申请办理'}</td>
          <td className="business-number">{x.previous_version}</td><td className="business-number">{p ? money(p.amount) : '—'}</td><td>{p?.purpose ?? '—'}</td></tr>; })}</tbody></table>
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取历史报告…</p> : <>
        <table className="business-table"><thead><tr><th>保存日期</th><th>原申请版本</th><th>可见范围</th><th>下载</th></tr></thead><tbody>
          {reports.items.length === 0 && <tr><td colSpan={4}>尚未保存报告。</td></tr>}
          {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td className="business-number">{x.source_version}</td><td>{x.audience === 'self' ? '本人申请' : '员工资金办理'}</td>
            <td><a href={advanceReportUrl(id, x.id, 'xlsx')}>Excel</a> · <a href={advanceReportUrl(id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>
        {reports.next && <button type="button" onClick={() => advanceReports(id, reports.next!).then((more) => setReports({ items: [...reports.items, ...more.items], next: more.next }))}>更早的报告</button>}
      </>}
    </section>
  );
}

export function PeopleAdvances({ openId, profile: _parent, ...business }: { profile?: PeopleProfile; openId?: string } & AdvanceBusiness) {
  const [profile, setProfile] = useState<AdvanceProfile | null>(null);
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draft, setDraft] = useState(filters);
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof listAdvances>> | null>(null);
  const [selected, setSelected] = useState(openId ?? '');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => { advanceProfile().then(setProfile).catch((err) => setError(message(err))); }, []);
  const load = useCallback(async () => {
    if (!profile) return;
    try { setData(await listAdvances({ q: filters.q, status: filters.status, ...(cursor ? { before: cursor } : {}) })); setError(''); }
    catch (err) { setError(message(err)); }
  }, [profile, filters, cursor]);
  useEffect(() => { void load(); }, [load]);
  const pinned = useRef(profile);
  pinned.current = profile;
  const lost = useCallback((text: string) => { setSelected(''); setCreating(false); setNotice(text); }, []);
  useEffect(() => {
    const timer = window.setInterval(() => {
      const was = pinned.current;
      if (!was) return;
      advanceProfile().then((now) => { if (advanceAudience(was) !== advanceAudience(now)) { setProfile(now); lost('员工关联或员工资金岗位已有变化，请重新打开申请页。'); } })
        .catch((err) => { if (err instanceof ApiError && [401, 403, 404, 409].includes(err.status)) lost('当前账号不能继续查看原申请，请重新打开本人可见资料。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [lost]);
  if (!profile) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取借款申请…</p>;
  const open = (id: string) => { setCreating(false); setSelected(id); };
  return (
    <div className="movement-page people-advances">
      <form className="business-search conduct-search" aria-label="查询借款申请" onSubmit={(e) => { e.preventDefault(); setCursor(''); setFilters({ q: draft.q.trim(), status: draft.status }); }}>
        <input aria-label="申请编号或名称" placeholder="申请编号或名称" type="search" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        <select aria-label="申请状态" value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}><option value="">全部状态</option>
          {Object.entries(STATES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
        <button type="submit">查询申请</button>
        {(profile.operator || profile.employee) && !creating && <button type="button" className="primary" onClick={() => { setSelected(''); setNotice(''); setCreating(true); }}>申请借款或备用金</button>}
      </form>
      <p className="muted">先核对申请用途与安排，再审批。批准的申请金额与实际发放分别记录。</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {creating && <RecordForm profile={profile} onCancel={() => setCreating(false)} onDone={async (id) => { setCreating(false); setNotice(SAVED); await load(); if (id) open(id); }} />}
      {!data && !error && <p>正在读取…</p>}
      {data && (data.items.length ? <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>编号</th><th>员工</th><th>类别</th><th>申请金额（元）</th><th>预计付款</th><th>预计归还</th><th>状态</th></tr></thead>
        <tbody>{data.items.map((r) => <tr key={r.id} aria-selected={selected === r.id}>
          <td><button type="button" className="link" onClick={() => open(r.id)}>{r.fields.code}</button></td>
          <td>{r.employee.code} · {r.employee.name}</td><td>{CATEGORIES[r.fields.category] ?? r.fields.category}</td><td className="business-number">{money(r.fields.amount)}</td>
          <td>{r.fields.expected_payment_on}</td><td>{r.fields.return_by}</td>
          <td><span className="biz-state" data-state={CHIP[r.status] ?? 'draft'}>{r.status_label ?? STATES[r.status] ?? r.status}{r.superseded ? '（已有后续核准更正）' : ''}</span></td>
        </tr>)}</tbody>
      </table></div> : <p className="muted">当前条件下暂无可查看的申请。请调整条件，或由管理员核对员工关联及员工资金岗位。</p>)}
      {data && (data.source_issues ?? []).length > 0 && <><h4>历史来源待核对</h4>
        <table className="business-table"><thead><tr><th>编号</th><th>员工</th><th>状态</th><th>问题</th></tr></thead><tbody>
          {data.source_issues!.map((x, i) => <tr key={i}><td>{x.code}</td><td>{x.employee || '待核对'}</td><td>{x.status || '待核对'}</td><td>{x.problem}</td></tr>)}</tbody></table></>}
      {data?.next && <button type="button" onClick={() => setCursor(data.next!)}>下一页</button>}
      {selected && <Detail key={selected} id={selected} profile={profile} business={business} onOpen={open} onChanged={load} onLost={lost} />}
    </div>
  );
}
