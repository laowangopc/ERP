import { useEffect, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, request, type BusinessRecord } from '../lib/api';
import { message } from './PeopleTime';

/**
 * 业务办理 · 员工借款来源办理 (replaces web/office_employee_advance_forms.js): 报销核销员工借款、
 * 工资抵扣员工借款 and 采用旧员工借款. Reads the server's safe source options, lets the operator pick
 * one, and saves a draft with the same fields, wording and command as the classic dialog.
 */
export type AdvanceSourceKind = 'employee_advance_expense_clearance' | 'employee_advance_payroll_offset' | 'employee_advance_legacy_adoption';
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Item = Record<string, any>;

export const ADVANCE_SOURCE_KINDS: Record<AdvanceSourceKind, { title: string; options: string; source: string }> = {
  employee_advance_expense_clearance: { title: '报销核销员工借款', options: 'employee-advance-clearance-options', source: '报销来源' },
  employee_advance_payroll_offset: { title: '工资抵扣员工借款', options: 'employee-advance-payroll-offset-options', source: '工资来源' },
  employee_advance_legacy_adoption: { title: '采用旧员工借款', options: 'employee-advance-legacy-options', source: '旧员工借款' },
};

const idOf = (x: Item) => String(x.id || x.source_id);
const amountOf = (x: Item) => String(x.amount || x.approved_amount || '');
/** Business date in China time, like the classic form. */
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

function optionLabel(kind: AdvanceSourceKind, x: Item) {
  if (kind === 'employee_advance_expense_clearance') return `${x.code} · ${x.title} · ${x.claimant} · 已核准 ${x.approved_amount} 元 · 来源 v${x.source_version}`;
  if (kind === 'employee_advance_payroll_offset') return `${x.code} · ${x.payroll_period} · 员工 ${x.employee_id} · 可抵扣 ${x.amount} 元 · 来源 v${x.source_version}`;
  return `${x.loan_code} · ${x.employee_code} · ${x.employee_name} · 原借款 ${x.amount} 元 · 余 ${x.remaining} 元 · 来源 v${x.loan_version}`;
}

function Basis({ kind, x }: { kind: AdvanceSourceKind; x: Item }) {
  if (kind === 'employee_advance_expense_clearance') return <p className="muted">原报销 {x.code}，原件 {String(x.original_count)} 份；员工、归属和借款余额由服务端重新核对。</p>;
  if (kind === 'employee_advance_payroll_offset') return <p className="muted">工资月份 {x.payroll_period}，员工维度扣款 {x.employee_allocation?.amount || x.amount} 元；员工分配和工资来源版本会封存。</p>;
  return <p className="muted">原生往来 {x.loan_code}，原员工 {x.employee_name}；采用只建立历史归属，不新增债权。</p>;
}

function fieldsFor(kind: AdvanceSourceKind, item: Item, postingDate: string, amount: string) {
  if (kind === 'employee_advance_legacy_adoption') {
    return { source_id: item.source_id, source_version: item.loan_version, employee_id: item.employee_id, basis_sha256: item.basis_sha256 };
  }
  return {
    source_id: item.source_id, source_version: item.source_version, posting_date: postingDate,
    employee_advance_funding_id: item.employee_advance_funding_id, employee_advance_loan_basis: item.employee_advance_loan_basis,
    amount, references: item.references || {},
  };
}

export function EmployeeAdvanceSourceForm({ base = BUSINESS_CORE, kind, sourceId, onSaved }: {
  base?: string;
  kind: AdvanceSourceKind;
  /** The funding id (clearance, offset) or the legacy loan id (adoption). */
  sourceId: string;
  onSaved: (record: BusinessRecord) => void;
}) {
  const spec = ADVANCE_SOURCE_KINDS[kind];
  const legacy = kind === 'employee_advance_legacy_adoption';
  const [items, setItems] = useState<Item[] | null>(null);
  const [loadError, setLoadError] = useState('');
  const [selected, setSelected] = useState('');
  const [postingDate, setPostingDate] = useState(today);
  const [amount, setAmount] = useState('');
  const [reason, setReason] = useState('');
  const [checked, setChecked] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const abort = new AbortController();
    const query = legacy ? '' : '?' + new URLSearchParams({ limit: '100' });
    request<Item>(`${base}/${spec.options}/${encodeURIComponent(sourceId)}${query}`, { signal: abort.signal }).then((result) => {
      const rows: Item[] = legacy ? [{ ...result, id: result.loan_id, source_id: result.loan_id }] : result.items || [];
      if (!rows.length) {
        setLoadError(legacy ? '当前旧借款没有可采用的安全依据。' : '当前没有满足员工、原件、版本和余额约束的可选来源。');
        return;
      }
      setItems(rows); setSelected(idOf(rows[0])); setAmount(amountOf(rows[0]));
    }).catch((err) => { if ((err as Error).name !== 'AbortError') setLoadError(message(err, '可选来源暂时无法读取，请刷新重试。')); });
    return () => abort.abort();
  }, [base, spec.options, sourceId, legacy]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!items) return <p className="muted">正在读取可选来源…</p>;
  const item = items.find((x) => idOf(x) === selected);

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      if (!item) throw new Error('请重新选择当前仍可用的来源。');
      const saved = await request<BusinessRecord>(`${base}/create/${kind}`, { body: { key, version: 0, reason, fields: fieldsFor(kind, item, postingDate, amount) } });
      onSaved(saved);
    } catch (err) {
      setError(message(err, '员工借款办理未保存。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="employee-advance-source-form" aria-label={spec.title} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>{spec.source}<select name="source_id" required value={selected} disabled={busy} onChange={(e) => {
          setSelected(e.target.value);
          const next = items.find((x) => idOf(x) === e.target.value);
          if (next) setAmount(amountOf(next));
        }}>
          <option value="">请选择</option>
          {items.map((x) => <option key={idOf(x)} value={idOf(x)}>{optionLabel(kind, x)}</option>)}
        </select></label>
        {!legacy && <label>办理日期<input name="posting_date" type="date" required value={postingDate} disabled={busy} onChange={(e) => setPostingDate(e.target.value)} /></label>}
        {!legacy && <label>本次金额（元）<input name="amount" type="number" min="0.01" step="0.01" required value={amount} disabled={busy} onChange={(e) => setAmount(e.target.value)} /></label>}
        <div id="employee-advance-source-preview">{item && <Basis kind={kind} x={item} />}</div>
        <label>办理说明<textarea name="reason" required minLength={4} maxLength={1000} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} /></label>
        <label className="check-row"><input type="checkbox" required checked={checked} disabled={busy} onChange={(e) => setChecked(e.target.checked)} />已核对员工、原件、金额、来源版本和历史保留规则</label>
        <button type="submit" disabled={busy}>保存办理草稿</button>
      </div>
    </form>
  );
}
