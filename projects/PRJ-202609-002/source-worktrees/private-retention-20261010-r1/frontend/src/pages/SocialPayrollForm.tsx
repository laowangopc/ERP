import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, request, type BusinessRecord } from '../lib/api';
import { message } from './PeopleTime';

/**
 * 业务办理 · 社保公积金表单 (replaces web/office_social_payroll_forms.js): 社保公积金规则、员工参保基数、
 * 社保公积金缴费批次 and 社保公积金缴费结果. Same fields, wording and create command as the classic dialog.
 * Choosing a source fills its current version (still editable; the server checks it).
 */
export type SocialKind = 'social_rule' | 'social_enrollment' | 'social_contribution' | 'social_settlement';
export const SOCIAL_TITLES: Record<SocialKind, string> = {
  social_rule: '社保公积金规则', social_enrollment: '员工参保基数', social_contribution: '社保公积金缴费批次', social_settlement: '社保公积金缴费结果',
};
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Option = { id: string; label: string; version?: number };
type Item = { key: string; code: string; name: string; category: string; base_min: string; base_max: string; employee_rate: string; employer_rate: string; employee_fixed: string; employer_fixed: string };

const newItem = (): Item => ({ key: crypto.randomUUID(), code: '', name: '', category: 'social', base_min: '0.00', base_max: '0.00', employee_rate: '', employer_rate: '', employee_fixed: '0.00', employer_fixed: '0.00' });
const records = (path: string, signal: AbortSignal) => request<{ items?: BusinessRecord[] }>(path, { signal }).then((r) => r.items || []);

/** Where each kind reads its choices from, and how each choice is labelled. */
async function loadOptions(base: string, kind: SocialKind, signal: AbortSignal): Promise<Record<string, Option[]>> {
  const opt = (rows: BusinessRecord[], label: (d: Data, r: BusinessRecord) => string) => rows.map((r) => ({ id: r.id, label: label(r.data, r), version: r.version }));
  if (kind === 'social_enrollment') {
    const [rules, employees] = await Promise.all([
      records(`${base}/documents/social_rule?status=approved&limit=100`, signal),
      request<{ items?: Data[] }>('/api/erp/office/compensation/employees?limit=100', { signal }).then((r) => r.items || []),
    ]);
    return { employee: employees.map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), rule: opt(rules, (d, r) => d.code + ' · ' + d.name + ' v' + r.version) };
  }
  if (kind === 'social_contribution') {
    const [accruals, enrollments] = await Promise.all([
      records(`${base}/documents/payroll_accrual?status=posted&limit=100`, signal),
      records(`${base}/documents/social_enrollment?status=approved&limit=100`, signal),
    ]);
    return {
      accrual: opt(accruals, (d, r) => d.code + ' · ' + d.payroll_period + ' v' + r.version),
      enrollment: opt(enrollments, (d, r) => d.employee_code + ' · ' + d.location + ' · ' + d.base + ' 元 v' + r.version),
    };
  }
  if (kind === 'social_settlement') {
    const rows = await records(`${base}/documents/social_contribution?status=posted&limit=100`, signal);
    return { contribution: opt(rows, (d, r) => d.code + ' · ' + d.payroll_period + ' · ' + d.total + ' 元 v' + r.version) };
  }
  return {};
}

export function SocialPayrollForm({ base = BUSINESS_CORE, kind, onSaved }: { base?: string; kind: SocialKind; onSaved: (record: BusinessRecord) => void }) {
  const [options, setOptions] = useState<Record<string, Option[]> | null>(kind === 'social_rule' ? {} : null);
  const [loadError, setLoadError] = useState('');
  const [v, setV] = useState<Record<string, string>>(kind === 'social_enrollment' ? { effective_to: '2199-12-31' } : {});
  const [items, setItems] = useState<Item[]>([newItem()]);
  const [reason, setReason] = useState('');
  const [checked, setChecked] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (kind === 'social_rule') return;
    const abort = new AbortController();
    loadOptions(base, kind, abort.signal).then(setOptions).catch((err) => {
      if ((err as Error).name !== 'AbortError') setLoadError(message(err, '可选来源暂时无法读取，请刷新重试。'));
    });
    return () => abort.abort();
  }, [base, kind]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!options) return <p className="muted">正在读取可选来源…</p>;

  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}) => (
    <label key={name}>{label}<input name={name} type={type} required {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  /** A source choice; picking one fills its version field. */
  const choose = (label: string, name: string, list: Option[], versionField?: string) => (
    <label key={name}>{label}<select name={name} required value={v[name] ?? ''} onChange={(e) => {
      const picked = list.find((x) => x.id === e.target.value);
      setV((all) => ({ ...all, [name]: e.target.value, ...(versionField && picked?.version ? { [versionField]: String(picked.version) } : {}) }));
    }}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const version = (label: string, name: string) => text(label, name, 'number', { min: '1', step: '1' });
  const setItem = (k: string, patch: Partial<Item>) => setItems((all) => all.map((x) => (x.key === k ? { ...x, ...patch } : x)));

  let body: ReactNode;
  if (kind === 'social_rule') {
    body = <>
      {text('规则编码', 'code', 'text', { maxLength: '40' })}
      {text('规则名称', 'name', 'text', { maxLength: '100' })}
      {text('生效日期', 'starts_on', 'date')}
      {text('结束日期', 'ends_on', 'date')}
      {text('法律/制度依据', 'legal_basis', 'text', { maxLength: '1000' })}
      <div id="social-items">
        {items.map((it, i) => {
          const num = (label: string, field: keyof Item, attrs: Record<string, string>) => (
            <label>{label}<input name={'item_' + field} type="number" required {...attrs} value={it[field]} onChange={(e) => setItem(it.key, { [field]: e.target.value })} /></label>
          );
          return (
            <fieldset key={it.key} data-social-item aria-label={'缴费项目 ' + (i + 1)}>
              <legend>缴费项目 {i + 1}</legend>
              <label>项目编码<input name="item_code" required value={it.code} onChange={(e) => setItem(it.key, { code: e.target.value })} /></label>
              <label>项目名称<input name="item_name" required value={it.name} onChange={(e) => setItem(it.key, { name: e.target.value })} /></label>
              <label>类别<select name="item_category" required value={it.category} onChange={(e) => setItem(it.key, { category: e.target.value })}>
                <option value="">请选择</option><option value="social">社保</option><option value="provident_fund">公积金</option>
              </select></label>
              {num('基数下限', 'base_min', { min: '0', step: '0.01' })}
              {num('基数上限', 'base_max', { min: '0.01', step: '0.01' })}
              {num('个人比例%', 'employee_rate', { min: '0', max: '100', step: '0.0001' })}
              {num('单位比例%', 'employer_rate', { min: '0', max: '100', step: '0.0001' })}
              {num('个人固定额', 'employee_fixed', { min: '0', step: '0.01' })}
              {num('单位固定额', 'employer_fixed', { min: '0', step: '0.01' })}
            </fieldset>
          );
        })}
      </div>
      <button type="button" onClick={() => setItems((all) => [...all, newItem()])}>增加项目</button>
    </>;
  } else if (kind === 'social_enrollment') {
    body = <>
      {choose('员工', 'employee_id', options.employee)}
      {text('员工工号快照', 'employee_code', 'text', { maxLength: '40' })}
      {choose('社保公积金规则', 'rule_id', options.rule, 'rule_version')}
      {version('规则版本', 'rule_version')}
      {text('生效日期', 'effective_from', 'date')}
      {text('结束日期', 'effective_to', 'date')}
      {text('缴费地', 'location', 'text', { maxLength: '160' })}
      {text('月缴费基数', 'base', 'number', { min: '0.01', step: '0.01' })}
    </>;
  } else if (kind === 'social_contribution') {
    body = <>
      {choose('已记账工资费用', 'payroll_accrual_id', options.accrual, 'payroll_accrual_version')}
      {version('工资来源版本', 'payroll_accrual_version')}
      {choose('员工参保基数', 'enrollment_id', options.enrollment, 'enrollment_version')}
      {version('基数来源版本', 'enrollment_version')}
      {text('办理日期', 'posting_date', 'date')}
    </>;
  } else {
    body = <>
      {choose('社保公积金缴费批次', 'contribution_id', options.contribution, 'contribution_version')}
      {version('批次版本', 'contribution_version')}
      {text('实际缴费日期', 'posting_date', 'date')}
      {text('实际缴费金额', 'amount', 'number', { min: '0.01', step: '0.01' })}
      {text('缴费回单/申报编号', 'reference', 'text', { maxLength: '160' })}
      {text('原件说明', 'evidence_note', 'text', { maxLength: '500' })}
    </>;
  }

  const fields = (): Data => {
    const g = (n: string) => v[n] ?? '';
    if (kind === 'social_rule') {
      return { code: g('code'), name: g('name'), starts_on: g('starts_on'), ends_on: g('ends_on'), legal_basis: g('legal_basis'),
        items: items.map(({ key: _k, ...x }) => x) };
    }
    if (kind === 'social_enrollment') {
      return { employee_id: g('employee_id'), employee_code: g('employee_code'), rule_id: g('rule_id'), rule_version: Number(g('rule_version')),
        effective_from: g('effective_from'), effective_to: g('effective_to'), location: g('location'), base: g('base') };
    }
    if (kind === 'social_contribution') {
      return { payroll_accrual_id: g('payroll_accrual_id'), payroll_accrual_version: Number(g('payroll_accrual_version')),
        enrollment_id: g('enrollment_id'), enrollment_version: Number(g('enrollment_version')), posting_date: g('posting_date') };
    }
    return { contribution_id: g('contribution_id'), contribution_version: Number(g('contribution_version')), posting_date: g('posting_date'),
      amount: g('amount'), reference: g('reference'), evidence_note: g('evidence_note') };
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      onSaved(await request<BusinessRecord>(`${base}/create/${kind}`, { body: { key, version: 0, reason, fields: fields() } }));
    } catch (err) {
      setError(message(err, '社保公积金办理未保存。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="social-payroll-form" aria-label={SOCIAL_TITLES[kind]} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {body}
        <label>办理说明<textarea name="reason" required minLength={4} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <label className="check-row"><input type="checkbox" required checked={checked} onChange={(e) => setChecked(e.target.checked)} />已核对适用地区、有效期、基数、比例、工资来源和历史保留</label>
        <button type="submit" disabled={busy}>保存办理草稿</button>
      </div>
    </form>
  );
}
