import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, getReceipt, listReceipts, receiptAccess, receiptCoverage, receiptEmployees, receiptOpenings, receiptOriginalUrl, receiptPayments, receiptProfile,
  receiptReports, receiptReportUrl, receiptSnapshot, receiptWrite, uploadReceiptOriginal,
  type PeopleProfile, type ReceiptAmounts, type ReceiptCoverageItem, type ReceiptFields, type ReceiptKind, type ReceiptOpeningOption, type ReceiptProfile,
  type ReceiptRecord, type ReceiptSnapshot, type TimeEmployee,
} from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/** 人员与薪资 · 工资回单（年度期初、个人实际发生、区间核对、前期累计查询）(replaces web/office_payroll_receipts.js). */
type View = ReceiptKind | 'snapshot';
const NAMES: Record<View, string> = { opening: '年度期初', income: '个人实际发生与已预扣', coverage: '发生区间核对', snapshot: '前期累计查询' };
const SETTLEMENT: Record<string, string> = { bank: '银行到账', zero_net: '零净额核对' };
const STATES: Record<string, string> = { draft: '待核对', pending: '待核准', approved: '已核准', returned: '已退回', void_pending: '作废待核准', voided: '已作废', cancelled: '已取消' };
const CHIP: Record<string, string> = { draft: 'draft', pending: 'pending', approved: 'posted', returned: 'blocked', void_pending: 'pending', voided: 'cancelled', cancelled: 'cancelled' };
const ACTIONS: Record<string, string> = {
  edit: '修改', submit: '提交核准', withdraw: '撤回', approve: '核准', return: '退回核对', cancel: '取消草稿', revise: '创建更正版本', request_void: '申请作废',
  approve_void: '核准作废', reject_void: '保留原记录', upload: '补充原始依据',
};
const AMOUNT_LABELS: [keyof ReceiptAmounts, string][] = [['income', '收入'], ['exempt', '免税收入'], ['withheld', '已预扣税额']];
const CONFIRM = '已对照个人实际发生、原单与核对依据，保留原记录和历史报告';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const blankAmounts = (): ReceiptAmounts => ({ income: '', exempt: '', withheld: '' });
/** Who the page was rendered for (the classic probe's key). */
export const receiptAudience = (p: ReceiptProfile) => [p.operator, p.reviewer, p.employee?.id, p.binding_version].join('|');

function ReceiptForm({ label, submit, children, onCancel, onDone }: { label: string; submit: (reason: string) => Promise<void>; children?: React.ReactNode; onCancel: () => void; onDone: () => Promise<void> }) {
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <form className="archive-contact-form" aria-label={label} onSubmit={async (e) => {
      e.preventDefault(); setBusy(true); setError('');
      try { await submit(reason.trim()); await onDone(); } catch (err) { setError(message(err, '办理未完成，请核对后重试。')); } finally { setBusy(false); }
    }}>
      <h4>{label}</h4>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {children}
        <label className="business-form-wide">办理说明<textarea required minLength={4} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <label className="check-row business-form-wide"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{CONFIRM}</label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || !confirmed || reason.trim().length < 4}>确认{label}</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Amounts({ prefix, value, onChange }: { prefix: string; value: ReceiptAmounts; onChange: (v: ReceiptAmounts) => void }) {
  return <>{AMOUNT_LABELS.map(([k, l]) => <label key={prefix + k}>{l}（元）<input type="number" required min="0" max="999999999999.99" step="0.01"
    value={value[k]} onChange={(e) => onChange({ ...value, [k]: e.target.value })} /></label>)}</>;
}

/** Opening, income (from a payroll batch) or coverage record; create, edit or revise. */
function RecordForm({ kind, mode, row, revise, seed, onCancel, onDone }: {
  kind: ReceiptKind; mode?: string; row?: ReceiptRecord | null; revise?: boolean;
  seed?: { batchId?: string; employee?: TimeEmployee; openingId?: string; managedFrom?: string; taxYear?: number };
  onCancel: () => void; onDone: (id: string) => Promise<void>;
}) {
  const f = (row?.data.fields ?? (seed?.taxYear ? { tax_year: seed.taxYear } : {})) as Partial<ReceiptFields>;
  const employee = row?.employee ?? seed?.employee;
  const [v, setV] = useState({
    code: revise ? '' : f.code ?? (mode === 'production' ? '' : 'TEST-') + 'YTD-' + crypto.randomUUID().slice(0, 8), name: f.name ?? '',
    employee_id: f.employee_id ?? employee?.id ?? '', tax_year: String(f.tax_year ?? today().slice(0, 4)), managed_from: f.managed_from ?? today().slice(0, 4) + '-01-01',
    basis_reference: f.basis_reference ?? '', settlement_mode: f.settlement_mode ?? 'bank', paid_on: f.paid_on ?? '', sequence: String(f.sequence ?? 1),
    deductions: String(f.deductions ?? ''), net_paid: String(f.net_paid ?? ''), withholding_reference: f.withholding_reference ?? '', payment_id: f.payment_id ?? '',
    bank_line_reference: f.bank_line_reference ?? '', bank_original_id: f.bank_original_id ?? '', zero_accrual_id: f.zero_accrual_id ?? '',
    settlement_reference: f.settlement_reference ?? '', settlement_original_id: f.settlement_original_id ?? '', withholding_original_id: f.withholding_original_id ?? '',
    starts_on: f.starts_on ?? seed?.managedFrom ?? today().slice(0, 4) + '-01-01', ends_on: f.ends_on ?? today(), zero_reason: f.zero_reason ?? '',
    opening_id: f.opening_id ?? seed?.openingId ?? '',
  });
  const [amounts, setAmounts] = useState<ReceiptAmounts>(f.opening ?? f.amounts ?? blankAmounts());
  const [employees, setEmployees] = useState<TimeEmployee[]>(employee ? [employee] : []);
  const [search, setSearch] = useState('');
  const [openings, setOpenings] = useState<ReceiptOpeningOption[]>([]);
  const [payments, setPayments] = useState<Awaited<ReturnType<typeof receiptPayments>> | null>(null);
  const [coverage, setCoverage] = useState<{ signature: string; items: ReceiptCoverageItem[] } | null>(null);
  const [bankNet, setBankNet] = useState(v.net_paid);
  const [helperError, setHelperError] = useState('');
  const created = useRef('');
  const batchId = f.batch_id ?? seed?.batchId;
  const zero = v.settlement_mode === 'zero_net';
  const originals = (row?.originals ?? []).filter((o): o is { id: string; filename: string } => !('error' in o));
  const signature = [v.employee_id, v.tax_year, v.starts_on, v.ends_on].join('|');
  const helper = (fn: () => Promise<void>) => () => { setHelperError(''); fn().catch((err) => setHelperError(message(err, '读取未完成，请稍后重试。'))); };
  const loadOpenings = useCallback(async () => {
    const r = await receiptOpenings(v.employee_id, v.tax_year);
    setOpenings(r.items);
  }, [v.employee_id, v.tax_year]);
  useEffect(() => {
    if (kind === 'income') {
      if (!batchId) { setHelperError('请从原已归档工资批次选择对应员工登记实际发生。'); return; }
      receiptPayments(batchId).then(setPayments).catch((err) => setHelperError(message(err)));
    }
    if (kind !== 'opening' && v.opening_id && v.employee_id) loadOpenings().catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // What the chosen opening and coverage list depend on: changing it drops them (the classic change handler).
  const change = (k: keyof typeof v, value: string) => {
    const next = { ...v, [k]: value };
    if (k === 'paid_on' && kind === 'income' && !row && value) next.tax_year = value.slice(0, 4);
    if (['employee_id', 'tax_year', 'paid_on'].includes(k) || (k === 'paid_on' && next.tax_year !== v.tax_year)) { setOpenings([]); next.opening_id = ''; }
    if (k === 'settlement_mode') {
      if (value === 'zero_net' && v.settlement_mode !== 'zero_net') { setBankNet(v.net_paid); next.net_paid = '0.00'; }
      else if (value !== 'zero_net' && v.settlement_mode === 'zero_net') next.net_paid = bankNet;
    }
    if (k === 'payment_id') { setOpenings([]); next.opening_id = ''; }
    setV(next);
  };
  const submit = async (reason: string) => {
    const fields: Record<string, unknown> = { code: v.code, name: v.name, employee_id: v.employee_id, tax_year: Number(v.tax_year), currency: 'CNY' };
    if (kind === 'opening') Object.assign(fields, { managed_from: v.managed_from, opening: amounts, basis_reference: v.basis_reference });
    else {
      if (!openings.some((x) => x.id === v.opening_id && x.fields.employee_id === v.employee_id && x.fields.tax_year === Number(v.tax_year)))
        throw new ApiError('请重新读取并选择当前员工年度期初。', 0);
      fields.opening_id = v.opening_id;
      if (kind === 'income') {
        const payment = payments?.items.find((x) => x.id === v.payment_id), accrual = payments?.zero_accruals?.find((x) => x.id === v.zero_accrual_id);
        if (!zero && !payment) throw new ApiError('请选择原批次已登记的工资实际付款。', 0);
        if (zero && !accrual) throw new ApiError('请选择原批次已入账的工资费用。', 0);
        Object.assign(fields, {
          batch_id: batchId, batch_version: payments?.batch_version ?? f.batch_version, settlement_mode: zero ? 'zero_net' : 'bank',
          payment_id: zero ? null : payment!.id, payment_version: zero ? null : payment!.version, zero_accrual_id: zero ? accrual!.id : null, zero_accrual_version: zero ? accrual!.version : null,
          settlement_reference: zero ? v.settlement_reference : null, settlement_original_id: zero ? v.settlement_original_id || null : null,
          paid_on: v.paid_on, sequence: Number(v.sequence), amounts, deductions: v.deductions, net_paid: v.net_paid, withholding_reference: v.withholding_reference,
          bank_line_reference: zero ? null : v.bank_line_reference, bank_original_id: zero ? null : v.bank_original_id || null, withholding_original_id: v.withholding_original_id || null,
        });
      } else {
        if (!coverage || coverage.signature !== signature) throw new ApiError('请按当前员工、年度和日期重新读取完整发生清单。', 0);
        Object.assign(fields, { starts_on: v.starts_on, ends_on: v.ends_on, receipts: coverage.items.map((x) => ({ id: x.id, approved_version: x.approved_version, sha256: x.sha256 })),
          basis_reference: v.basis_reference, zero_reason: v.zero_reason || null });
      }
    }
    const path = row ? `/${kind}/${row.id}/actions/${revise ? 'revise' : 'edit'}` : `/${kind}`;
    created.current = (await receiptWrite(path, row?.version ?? 0, reason, fields)).id;
  };
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => change(k, e.target.value);
  return (
    <ReceiptForm label={(revise ? '创建更正' : '填写') + NAMES[kind]} submit={submit} onCancel={onCancel} onDone={() => onDone(created.current)}>
      {helperError && <div className="react-error business-form-wide" role="alert"><p>{helperError}</p></div>}
      <label>记录编号<input required maxLength={40} readOnly={Boolean(f.code) && !revise} value={v.code} onChange={text('code')} /></label>
      <label>记录名称<input required maxLength={100} value={v.name} onChange={text('name')} /></label>
      {!row && <label>工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" onClick={helper(async () => setEmployees((await receiptEmployees(search)).items))}>查询员工</button></span></label>}
      <label>员工<select required disabled={Boolean(row)} value={v.employee_id} onChange={text('employee_id')}><option value="">请选择</option>
        {employees.map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
      <label>年度<input type="number" required min="2000" max="2099" readOnly={Boolean(f.tax_year)} value={v.tax_year} onChange={text('tax_year')} /></label>
      {kind === 'opening' && <>
        <label>从哪天接续个人发生<input type="date" required value={v.managed_from} onChange={text('managed_from')} /></label>
        <Amounts prefix="opening_" value={amounts} onChange={setAmounts} />
        <label className="business-form-wide">本单位本年前期金额及原件定位<textarea required minLength={4} maxLength={1000} value={v.basis_reference} onChange={text('basis_reference')} /></label>
      </>}
      {kind === 'income' && <>
        <p className="muted business-form-wide">银行到账选择原实际付款；原工资净额为零时，选择零净额核对并提供完整扣款结算依据。工资条发布不能代替实际发生。</p>
        <label>本次发生方式<select value={v.settlement_mode} onChange={text('settlement_mode')}>{Object.entries(SETTLEMENT).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>个人实际日期（按本次原件填写）<input type="date" required value={v.paid_on} onChange={text('paid_on')} /></label>
        <label>同日发生顺序<input type="number" required min="1" max="999" value={v.sequence} onChange={text('sequence')} /></label>
        <Amounts prefix="amounts_" value={amounts} onChange={setAmounts} />
        <label>本次员工扣款（元）<input type="number" required min="0" step="0.01" value={v.deductions} onChange={text('deductions')} /></label>
        <label>本次个人到账净额（元）<input type="number" required min={zero ? '0' : '0.01'} step="0.01" readOnly={zero} value={v.net_paid} onChange={text('net_paid')} /></label>
        <label className="business-form-wide">本次已预扣核对依据定位<textarea required minLength={4} maxLength={1000} value={v.withholding_reference} onChange={text('withholding_reference')} /></label>
        {!zero ? <>
          <label>已登记实际结果的工资付款<select required value={v.payment_id} onChange={text('payment_id')}><option value="">请选择</option>
            {(payments?.items ?? []).map((x) => <option key={x.id} value={x.id}>{x.code} · 账务日期 {x.posting_date} · 整笔付款 {money(x.total)} 元</option>)}</select></label>
          <label className="business-form-wide">个人银行回单行号或凭据定位<textarea required minLength={4} maxLength={1000} value={v.bank_line_reference} onChange={text('bank_line_reference')} /></label>
          <label>本记录个人银行原件<select value={v.bank_original_id} onChange={text('bank_original_id')}><option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
        </> : <>
          <label>原已入账工资费用<select required value={v.zero_accrual_id} onChange={text('zero_accrual_id')}><option value="">请选择</option>
            {(payments?.zero_accruals ?? []).map((x) => <option key={x.id} value={x.id}>{x.code} · 账务日期 {x.posting_date}</option>)}</select></label>
          <label className="business-form-wide">收入与完整扣款结清的原件定位<textarea required minLength={4} maxLength={1000} value={v.settlement_reference} onChange={text('settlement_reference')} /></label>
          <label>本记录零净额结算原件<select value={v.settlement_original_id} onChange={text('settlement_original_id')}><option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
          <p className="muted business-form-wide">只用于原员工工资净额为零的完整结算，不登记银行到账。另有待付净额或实物抵付时，须办理相应原业务。</p>
        </>}
        <label>本记录已预扣核对原件<select value={v.withholding_original_id} onChange={text('withholding_original_id')}><option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
        <p className="muted business-form-wide">可先保存草稿并上传原件，再选择原件提交核准；零净额和零税额也须明确核对。</p>
      </>}
      {kind === 'coverage' && <>
        <label>区间开始日期<input type="date" required value={v.starts_on} onChange={text('starts_on')} /></label>
        <label>区间结束日期<input type="date" required value={v.ends_on} onChange={text('ends_on')} /></label>
        <div className="business-form-wide"><button type="button" onClick={helper(async () => {
          const at = signature;
          const r = await receiptCoverage({ employee_id: v.employee_id, tax_year: v.tax_year, starts_on: v.starts_on, ends_on: v.ends_on });
          setCoverage({ signature: at, items: r.items });
        })}>读取完整个人发生清单</button></div>
        {coverage && coverage.signature === signature && (coverage.items.length ? <table className="business-table business-form-wide">
          <thead><tr><th>编号</th><th>实际日期</th><th>顺序</th><th>收入（元）</th><th>免税（元）</th><th>已预扣（元）</th></tr></thead><tbody>
            {coverage.items.map((x) => <tr key={x.id}><td>{x.code}</td><td>{x.paid_on}</td><td className="business-number">{x.sequence}</td><td className="business-number">{money(x.amounts.income)}</td>
              <td className="business-number">{money(x.amounts.exempt)}</td><td className="business-number">{money(x.amounts.withheld)}</td></tr>)}</tbody></table>
          : <p className="muted business-form-wide">该区间暂无已核准发生。请对照完整记录填写无发生原因并上传依据，不能按空清单直接确认无发生。</p>)}
        <label className="business-form-wide">区间核对原件及定位<textarea required minLength={4} maxLength={1000} value={v.basis_reference} onChange={text('basis_reference')} /></label>
        <label className="business-form-wide">无发生原因（清单为空时填写）<textarea maxLength={1000} value={v.zero_reason} onChange={text('zero_reason')} /></label>
      </>}
      {kind !== 'opening' && <>
        <div className="business-form-wide"><button type="button" disabled={!v.employee_id} onClick={helper(loadOpenings)}>读取本员工本年度期初</button></div>
        <label>本单位核准年度期初<select required value={v.opening_id} onChange={text('opening_id')}><option value="">请选择</option>
          {openings.map((x) => <option key={x.id} value={x.id}>{x.fields.code} · 从 {x.fields.managed_from} 接续</option>)}</select></label>
      </>}
    </ReceiptForm>
  );
}

function pairs(kind: ReceiptKind, f: ReceiptFields): [string, string | number][] {
  const amounts = (a: ReceiptAmounts | undefined, names: Record<string, string>) => Object.entries(a ?? {}).map(([k, x]) => [names[k], money(x) + ' 元'] as [string, string]);
  if (kind === 'opening') return [['接续日期', f.managed_from ?? ''], ...amounts(f.opening, { income: '期初收入', exempt: '期初免税收入', withheld: '期初已预扣税额' })];
  if (kind === 'income') return [['本次发生方式', SETTLEMENT[f.settlement_mode ?? 'bank']], ['实际日期', f.paid_on ?? ''], ['同日顺序', f.sequence ?? ''],
    ...amounts(f.amounts, { income: '实际收入', exempt: '实际免税收入', withheld: '实际已预扣税额' }), ['员工扣款', money(f.deductions) + ' 元'], ['个人到账净额', money(f.net_paid) + ' 元']];
  return [['核对开始', f.starts_on ?? ''], ['核对结束', f.ends_on ?? ''], ['无发生原因', f.zero_reason || '有已核准发生，按清单核对']];
}
const HISTORY_FIELDS: Record<string, string> = { managed_from: '接续日期', paid_on: '实际日期', sequence: '同日顺序', deductions: '员工扣款', net_paid: '个人到账净额', starts_on: '核对开始',
  ends_on: '核对结束', basis_reference: '核对依据', bank_line_reference: '个人回单定位', withholding_reference: '已预扣依据' };

function Detail({ kind, id, profile, mode, onOpen, onChanged, onLost }: {
  kind: ReceiptKind; id: string; profile: ReceiptProfile; mode?: string; onOpen: (kind: ReceiptKind, id: string) => void; onChanged: () => Promise<void>; onLost: (text: string) => void;
}) {
  const [data, setData] = useState<ReceiptRecord | null>(null);
  const [form, setForm] = useState<null | { action: string } | { coverage: true }>(null);
  const [history, setHistory] = useState<number | null>(null);
  const [reports, setReports] = useState<Awaited<ReturnType<typeof receiptReports>> | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { const d = await getReceipt(kind, id); setData(d); setError(''); receiptReports(kind, id).then(setReports).catch(() => setReports({ items: [] })); }
    catch (err) { setError(message(err)); }
  }, [kind, id]);
  useEffect(() => { void load(); }, [load]);
  const shown = useRef<ReceiptRecord | null>(null);
  shown.current = data;
  useEffect(() => {
    const timer = window.setInterval(() => {
      const was = shown.current;
      if (!was) return;
      receiptAccess(kind, id).then((now) => {
        if (now.mode !== was.mode || now.version !== was.version || was.actions.some((x) => !now.actions.includes(x))) onLost('薪资岗位或本人关联已有变化，请重新打开当前可见累计记录。');
      }).catch((err) => { if (err instanceof ApiError && [401, 403, 404].includes(err.status)) onLost('当前账号已不能查看原累计资料，请重新打开本人可见记录。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [kind, id, onLost]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取累计记录…</p>;
  const d = data.data, f = d.fields;
  const done = async (next?: string, nextKind: ReceiptKind = kind) => {
    setForm(null); setNotice('累计来源办理已保存，原记录和历史报告继续保留。'); await onChanged();
    if (next && (next !== id || nextKind !== kind)) onOpen(nextKind, next); else await load();
  };
  const action = form && 'action' in form ? form.action : '';
  const old = history !== null ? d.history[history] : null;
  return (
    <section className="panel" aria-label={NAMES[kind] + ' ' + f.name}>
      <header className="movement-detail-head"><h3>{NAMES[kind]} · {f.name}</h3><span className="biz-state" data-state={CHIP[d.status] ?? 'draft'}>{STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{data.employee.data.code} · {data.employee.data.name} · {f.tax_year}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!form && <div className="actions">
        {data.actions.map((a) => <button key={a} type="button" className={a === 'approve' || a === 'submit' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setForm({ action: a }); }}>{ACTIONS[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => setForm({ action: 'report' })}>保存Excel与中文报告</button>
        {kind === 'opening' && profile.operator && Boolean(d.approved) && <button type="button" className="quiet" onClick={() => setForm({ coverage: true })}>核对接续发生区间</button>}
        {d.replaces_id && <button type="button" className="quiet" onClick={() => onOpen(kind, d.replaces_id!)}>查看原版本</button>}
      </div>}
      {(action === 'edit' || action === 'revise') && <RecordForm kind={kind} mode={mode} row={data} revise={action === 'revise'} onCancel={() => setForm(null)} onDone={(next) => done(next)} />}
      {form && 'coverage' in form && <RecordForm kind="coverage" mode={mode} seed={{ employee: data.employee, openingId: data.id, managedFrom: f.managed_from, taxYear: f.tax_year }}
        onCancel={() => setForm(null)} onDone={(next) => done(next, 'coverage')} />}
      {action === 'upload' && <ReceiptForm label="补充累计记录原始依据" onCancel={() => setForm(null)} onDone={() => done()} submit={async (reason) => {
        if (!file) throw new ApiError('请选择本记录原件。', 0);
        await uploadReceiptOriginal(kind, id, file, data.version, reason, visible);
      }}>
        <label>本记录原件<input type="file" required accept=".pdf,.jpg,.jpeg,.png,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向本人提供这份原件</label>
      </ReceiptForm>}
      {action && !['edit', 'revise', 'upload'].includes(action) && <ReceiptForm label={action === 'report' ? '保存累计来源报告' : ACTIONS[action] ?? '办理'} onCancel={() => setForm(null)} onDone={() => done()}
        submit={(reason) => receiptWrite(action === 'report' ? `/${kind}/${id}/reports` : `/${kind}/${id}/actions/${action}`, data.version, reason, {}).then(() => undefined)}>
        <p className="muted business-form-wide">{action === 'report' ? '按当前可见内容保存新 Excel 与中文报告，旧报告继续保留。' : `办理“${ACTIONS[action]}”，原金额、核对记录及报告继续保留。`}</p>
      </ReceiptForm>}
      <p className="muted">{data.mode === 'self' ? '查看本人原核准记录，实际适用口径请联系薪资经办核对。'
        : data.check.message || data.check.error || (data.check.needs_recheck ? '当前记录尚未核准或原依据待重核。' : '当前原单与核准记录一致。')}</p>
      <table className="business-table"><thead><tr><th>项目</th><th>核对内容</th></tr></thead><tbody>
        {pairs(kind, f).map(([a, b]) => <tr key={a}><td>{a}</td><td>{b}</td></tr>)}</tbody></table>
      {data.mode === 'payroll' && kind === 'income' && d.source?.basis.payment && <p>原实际付款：{d.source.basis.payment.payment_code} · 原工资批次：{d.source.basis.batch.code}</p>}
      {data.mode === 'payroll' && kind === 'income' && d.source?.basis.zero_net && <p>零净额核对关联原工资费用：{d.source.basis.zero_net.accrual_code} · 不登记本次银行到账。</p>}
      {(data.successors ?? []).length > 0 && <><h4>后续更正记录</h4><div className="actions">
        {data.successors!.map((x) => <button key={x.id} type="button" className="quiet" onClick={() => onOpen(kind, x.id)}>{x.code} · {STATES[x.status] ?? x.status}</button>)}</div></>}
      <h4>本记录原始依据</h4>
      <ul className="movement-changes">
        {data.originals.length === 0 && <li className="muted">尚未上传原件。</li>}
        {data.originals.map((o, i) => <li key={i}>{'error' in o ? o.error : <a href={receiptOriginalUrl(kind, id, o.id)}>{o.filename}</a>}</li>)}
      </ul>
      {data.mode === 'payroll' && <>
        <h4>修改、核准与作废记录</h4>
        <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>原因</th><th>原内容</th></tr></thead><tbody>
          {d.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{ACTIONS[x.action] ?? '补充原件'}</td><td>{x.actor.display_name}</td><td>{x.reason}</td>
            <td><button type="button" className="link" onClick={() => setHistory(history === i ? null : i)}>查看第 {x.previous_version} 版</button></td></tr>)}</tbody></table>
        {old && <section className="note-block" aria-label={'修改前累计记录 第 ' + old.previous_version + ' 版'}>
          <h4>修改前累计记录 · 第 {old.previous_version} 版</h4>
          <p>{old.previous.fields.code} · {old.previous.fields.name} · {STATES[old.previous.status] ?? old.previous.status}</p>
          <table className="business-table"><tbody>
            {Object.entries(old.previous.fields).filter(([k]) => k in HISTORY_FIELDS).map(([k, x]) => <tr key={k}><td>{HISTORY_FIELDS[k]}</td><td>{String(x ?? '')}</td></tr>)}
            {Object.entries(old.previous.fields.opening ?? old.previous.fields.amounts ?? {}).map(([k, x]) => <tr key={'a' + k}><td>{{ income: '收入', exempt: '免税收入', withheld: '已预扣税额' }[k]}</td><td className="business-number">{money(x)}</td></tr>)}
          </tbody></table>
        </section>}
      </>}
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取历史报告…</p> : <>
        <table className="business-table"><thead><tr><th>保存时间</th><th>原版本</th><th>范围</th><th>下载</th></tr></thead><tbody>
          {reports.items.length === 0 && <tr><td colSpan={4}>尚未保存报告。</td></tr>}
          {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td className="business-number">{x.source_version}</td><td>{x.report_type === 'cumulative' ? '前期累计' : '原记录核对'}</td>
            <td><a href={receiptReportUrl(kind, id, x.id, 'xlsx')}>Excel</a> · <a href={receiptReportUrl(kind, id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>
        {reports.next && <button type="button" onClick={() => receiptReports(kind, id, reports.next).then((more) => setReports({ items: [...reports.items, ...more.items], next: more.next }))}>更早的报告</button>}
      </>}
    </section>
  );
}

/** 前期累计查询：the prior totals before one expected income, with what was included and excluded. */
function Snapshot({ year, onOpen, onSaved }: { year: string; onOpen: (kind: ReceiptKind, id: string) => void; onSaved: (openingId: string) => void }) {
  const [search, setSearch] = useState('');
  const [employees, setEmployees] = useState<TimeEmployee[]>([]);
  const [openings, setOpenings] = useState<ReceiptOpeningOption[]>([]);
  const [v, setV] = useState({ employee_id: '', tax_year: year, opening_id: '', income_on: today(), sequence: '1' });
  const [result, setResult] = useState<null | { data: ReceiptSnapshot; opening: ReceiptOpeningOption; income_on: string; sequence: number }>(null);
  const [reporting, setReporting] = useState(false);
  const [error, setError] = useState('');
  const request = useRef(0);
  const change = (k: keyof typeof v, value: string) => {
    const next = { ...v, [k]: value };
    if (k === 'employee_id' || k === 'tax_year') { setOpenings([]); next.opening_id = ''; }
    request.current++; setResult(null); setV(next);
  };
  const run = async () => {
    setError('');
    const opening = openings.find((x) => x.id === v.opening_id);
    if (!opening || opening.fields.employee_id !== v.employee_id || opening.fields.tax_year !== Number(v.tax_year)) { setError('请先读取并选择当前员工年度期初。'); return; }
    const number = ++request.current, sequence = Number(v.sequence);
    try {
      const data = await receiptSnapshot(opening.id, v.income_on, sequence);
      if (number === request.current) setResult({ data, opening, income_on: v.income_on, sequence });
    } catch (err) { setError(message(err)); }
  };
  return (
    <div className="ledger">
      <form className="archive-contact-form" aria-label="前期累计查询" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <div className="business-form-grid">
          <label>工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search} onChange={(e) => setSearch(e.target.value)} />
            <button type="button" onClick={() => receiptEmployees(search).then((r) => setEmployees(r.items)).catch((err) => setError(message(err)))}>查询员工</button></span></label>
          <label>员工<select required value={v.employee_id} onChange={(e) => change('employee_id', e.target.value)}><option value="">请选择</option>
            {employees.map((x) => <option key={x.id} value={x.id}>{x.data.code} · {x.data.name}</option>)}</select></label>
          <label>年度<input type="number" required min="2000" max="2099" value={v.tax_year} onChange={(e) => change('tax_year', e.target.value)} /></label>
          <div><button type="button" disabled={!v.employee_id} onClick={() => receiptOpenings(v.employee_id, v.tax_year).then((r) => setOpenings(r.items)).catch((err) => setError(message(err)))}>读取本年度期初</button></div>
          <label>核准年度期初<select required value={v.opening_id} onChange={(e) => change('opening_id', e.target.value)}><option value="">请选择</option>
            {openings.map((x) => <option key={x.id} value={x.id}>{x.fields.code} · 从 {x.fields.managed_from} 接续</option>)}</select></label>
          <label>本次预计实际发生日期<input type="date" required value={v.income_on} onChange={(e) => change('income_on', e.target.value)} /></label>
          <label>本次同日发生顺序<input type="number" required min="1" max="999" value={v.sequence} onChange={(e) => change('sequence', e.target.value)} /></label>
        </div>
        <div className="actions"><button type="submit" className="primary">核对本次之前累计来源</button></div>
      </form>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {result && <>
        <table className="business-table"><thead><tr><th>来源</th><th>收入（元）</th><th>免税收入（元）</th><th>已预扣税额（元）</th></tr></thead><tbody>
          {([['opening', '本单位期初'], ['managed', '接续后已核准发生'], ['this_employer', '本单位前期累计']] as const).map(([k, l]) => <tr key={k}><td>{l}</td>
            <td className="business-number">{money(result.data.totals[k].income)}</td><td className="business-number">{money(result.data.totals[k].exempt)}</td><td className="business-number">{money(result.data.totals[k].withheld)}</td></tr>)}</tbody></table>
        <p className="muted">{result.income_on} 第 {result.sequence} 笔之前的本单位前期来源；扣除资格与具体税额仍须按原依据另行核对。</p>
        <h4>计入的个人发生</h4>
        <table className="business-table"><thead><tr><th>发生编号</th><th>发生方式</th><th>实际日期</th><th>顺序</th><th>收入（元）</th><th>免税（元）</th><th>已预扣（元）</th><th>原记录</th></tr></thead><tbody>
          {result.data.included.map((x) => <tr key={x.id}><td>{x.code}</td><td>{SETTLEMENT[x.settlement_mode ?? 'bank']}</td><td>{x.paid_on}</td><td className="business-number">{x.sequence}</td>
            <td className="business-number">{money(x.amounts.income)}</td><td className="business-number">{money(x.amounts.exempt)}</td><td className="business-number">{money(x.amounts.withheld)}</td>
            <td><button type="button" className="link" onClick={() => onOpen('income', x.id)}>查看原发生</button></td></tr>)}</tbody></table>
        <h4>未计入及原版本</h4>
        <table className="business-table"><thead><tr><th>发生编号</th><th>排除原因</th><th>原记录</th></tr></thead><tbody>
          {result.data.excluded.map((x) => <tr key={x.id}><td>{x.code}</td><td>{x.reason}</td><td><button type="button" className="link" onClick={() => onOpen('income', x.id)}>查看原记录</button></td></tr>)}</tbody></table>
        <h4>完整区间核对</h4>
        <table className="business-table"><thead><tr><th>区间编号</th><th>核对日期</th><th>原记录</th></tr></thead><tbody>
          {result.data.coverage.map((x) => <tr key={x.id}><td>{x.code}</td><td>{x.starts_on} 至 {x.ends_on}</td><td><button type="button" className="link" onClick={() => onOpen('coverage', x.id)}>查看原区间</button></td></tr>)}</tbody></table>
        {!reporting ? <button type="button" onClick={() => setReporting(true)}>保存累计Excel与中文报告</button> : (
          <ReceiptForm label="保存前期累计来源报告" onCancel={() => setReporting(false)} onDone={async () => { setReporting(false); onSaved(result.opening.id); }}
            submit={(reason) => receiptWrite(`/opening/${result.opening.id}/reports`, result.opening.version, reason,
              { income_on: result.income_on, sequence: result.sequence, snapshot_sha256: result.data.view_sha256 }).then(() => undefined)}>
            <p className="muted business-form-wide">保存当前累计金额、计入发生、排除原因及区间核对依据，历史报告继续保留。</p>
          </ReceiptForm>
        )}
      </>}
    </div>
  );
}

export function PeopleReceipts({ profile: parent, open, openPayroll }: {
  profile?: PeopleProfile; open?: { kind?: ReceiptKind; id?: string; batchId?: string; employee?: TimeEmployee }; openPayroll?: (batchId?: string) => void;
}) {
  const [profile, setProfile] = useState<ReceiptProfile | null>(null);
  const [view, setView] = useState<View>(open?.kind ?? (open?.batchId ? 'income' : 'opening'));
  const [filters, setFilters] = useState({ year: today().slice(0, 4), q: '' });
  const [draft, setDraft] = useState(filters);
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof listReceipts>> | null>(null);
  const [selected, setSelected] = useState<{ kind: ReceiptKind; id: string } | null>(open?.id && open.kind ? { kind: open.kind, id: open.id } : null);
  const [creating, setCreating] = useState<null | { kind: ReceiptKind; batchId?: string; employee?: TimeEmployee }>(open?.batchId ? { kind: 'income', batchId: open.batchId, employee: open.employee } : null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => { receiptProfile().then(setProfile).catch((err) => setError(message(err))); }, []);
  const staff = Boolean(profile?.operator || profile?.reviewer);
  const shown: View = !staff && view === 'snapshot' ? 'opening' : view;
  const load = useCallback(async () => {
    if (!profile || shown === 'snapshot') return;
    try { setData(await listReceipts(shown, { q: filters.q, ...(filters.year ? { tax_year: filters.year } : {}), ...(cursor ? { before: cursor } : {}) })); setError(''); }
    catch (err) { setError(message(err)); }
  }, [profile, shown, filters, cursor]);
  useEffect(() => { void load(); }, [load]);
  const pinned = useRef(profile);
  pinned.current = profile;
  const lost = useCallback((text: string) => { setSelected(null); setCreating(null); setNotice(text); }, []);
  useEffect(() => {
    const timer = window.setInterval(() => {
      const was = pinned.current;
      if (!was) return;
      receiptProfile().then((now) => { if (receiptAudience(was) !== receiptAudience(now)) { setProfile(now); lost('薪资岗位或本人关联已有变化，请重新打开当前可见累计记录。'); } })
        .catch((err) => { if (err instanceof ApiError && [401, 403, 404].includes(err.status)) lost('当前账号已不能查看原累计资料，请重新打开本人可见记录。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [lost]);
  if (!profile) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取累计来源…</p>;
  const views: View[] = staff ? ['opening', 'income', 'coverage', 'snapshot'] : ['opening', 'income', 'coverage'];
  const go = (next: View) => { setView(next); setCursor(''); setSelected(null); setCreating(null); setNotice(''); };
  const openRecord = (kind: ReceiptKind, id: string) => { setView(kind); setCreating(null); setSelected({ kind, id }); };
  return (
    <div className="movement-page people-receipts">
      <nav className="business-tabs" aria-label="工资累计来源">
        {views.map((x) => <button key={x} type="button" aria-pressed={shown === x} onClick={() => go(x)}>{NAMES[x]}</button>)}
      </nav>
      <p className="muted">个人实际发生关联原归档工资及核对依据；银行到账核对原付款，零净额核对原入账与完整扣款。工资条发布不能代替实际发生。</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {shown === 'snapshot' ? <Snapshot year={filters.year} onOpen={openRecord} onSaved={(id) => { setNotice('累计来源报告已保存，原记录和历史报告继续保留。'); openRecord('opening', id); }} /> : <>
        <form className="business-search conduct-search" aria-label="查询累计记录" onSubmit={(e) => { e.preventDefault(); setCursor(''); setFilters({ year: draft.year, q: draft.q.trim() }); }}>
          <input aria-label="年度" type="number" min="2000" max="2099" value={draft.year} onChange={(e) => setDraft({ ...draft, year: e.target.value })} />
          <input aria-label="编号或名称" placeholder="编号或名称" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
          <button type="submit">查询</button>
          {profile.operator && !creating && shown === 'opening' && <button type="button" className="primary" onClick={() => { setSelected(null); setCreating({ kind: 'opening' }); }}>登记年度期初</button>}
          {profile.operator && shown === 'income' && openPayroll && <button type="button" className="primary" onClick={() => openPayroll()}>从原工资批次登记个人发生</button>}
          {profile.operator && shown === 'coverage' && <span className="muted">请先打开对应年度期初，再选择“核对接续发生区间”。</span>}
        </form>
        {creating && (profile.operator ? <RecordForm kind={creating.kind} mode={parent?.mode} seed={{ batchId: creating.batchId, employee: creating.employee }}
          onCancel={() => setCreating(null)} onDone={async (id) => { const k = creating.kind; setCreating(null); await load(); if (id) openRecord(k, id); }} />
          : <div className="react-error" role="alert"><p>请由薪资经办登记或更正累计记录。</p></div>)}
        {!data && !error && <p>正在读取…</p>}
        {data && (data.items.length ? <div className="business-table-wrap"><table className="business-table">
          <thead><tr><th>编号</th><th>员工</th><th>年度</th><th>日期或区间</th><th>记录名称</th><th>状态</th></tr></thead>
          <tbody>{data.items.map((r) => { const f = r.data.fields; return <tr key={r.id} aria-selected={selected?.id === r.id}>
            <td><button type="button" className="link" onClick={() => setSelected({ kind: shown as ReceiptKind, id: r.id })}>{f.code}</button></td>
            <td>{r.employee.data.code} · {r.employee.data.name}</td><td className="business-number">{f.tax_year}</td>
            <td>{f.paid_on || (f.managed_from ? '从 ' + f.managed_from : `${f.starts_on} 至 ${f.ends_on}`)}</td><td>{f.name}</td>
            <td><span className="biz-state" data-state={CHIP[r.data.status] ?? 'draft'}>{STATES[r.data.status] ?? r.data.status}{r.superseded ? '（已有后续核准更正）' : ''}</span></td>
          </tr>; })}</tbody>
        </table></div> : <p className="muted">当前条件下暂无可查看的累计记录，请调整年度或联系薪资经办核对。</p>)}
        {data && (data.source_issues ?? []).length > 0 && <><h4>历史来源待核对</h4>
          <table className="business-table"><thead><tr><th>编号</th><th>名称</th><th>状态</th><th>问题</th></tr></thead><tbody>
            {data.source_issues!.map((x, i) => <tr key={i}><td>{x.code}</td><td>{x.name || '待核对'}</td><td>{x.status || '待核对'}</td><td>{x.problem}</td></tr>)}</tbody></table></>}
        {data?.next && <button type="button" onClick={() => setCursor(data.next!)}>下一页</button>}
      </>}
      {selected && <Detail key={selected.kind + selected.id} kind={selected.kind} id={selected.id} profile={profile} mode={parent?.mode} onOpen={openRecord} onChanged={load} onLost={lost} />}
    </div>
  );
}
