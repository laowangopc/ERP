import { useEffect, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/**
 * 业务办理 · 预算表单 (replaces web/office_budget_forms.js): 新建或修改预算草稿 and 申请调整预算.
 * Same fields, wording and command as the classic dialog; one command key per opened form so a
 * repeated submit is recognised by the server.
 */
interface Master { id: string; code: string; name: string; status?: string }
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
type Line = { id: string; title: string; amount: string; references: Record<RefKey, string> };
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;

const newId = () => crypto.randomUUID();
const toLine = (x: Data = {}): Line => ({
  id: x.id || newId(), title: x.title || '', amount: x.amount || '0.00',
  references: Object.fromEntries(REFS.map(([k]) => [k, x.references?.[k]?.id || ''])) as Record<RefKey, string>,
});
const thisMonth = () => new Date().toISOString().slice(0, 7);

export interface BudgetFormProps {
  base?: string;
  kind: 'budget' | 'budget_adjustment';
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** For a new adjustment: the approved budget it adjusts. */
  budgetId?: string | null;
  masters: Record<RefKey, Master[]>;
  historicalMasters: Record<RefKey, Master[]>;
  kindLabel: string;
  /** Called with the saved record; the host closes the dialog, refreshes and opens it. */
  onSaved: (record: BusinessRecord) => void;
}

export function BudgetForm({ base = BUSINESS_CORE, kind, row = null, budgetId = null, masters, historicalMasters, kindLabel, onSaved }: BudgetFormProps) {
  const adjustment = kind === 'budget_adjustment';
  const targetId = row?.data.budget_id as string | undefined || budgetId;
  const [target, setTarget] = useState<BusinessRecord | null>(null);
  const [loadError, setLoadError] = useState('');
  const [form, setForm] = useState<{ title: string; month: string; purpose: string; total: string } | null>(adjustment ? null : {
    title: String(row?.data.title || ''), month: String(row?.data.month || thisMonth()), purpose: String(row?.data.purpose || 'purchase'), total: String(row?.data.total || '0.00'),
  });
  const [lines, setLines] = useState<Line[]>(adjustment ? [] : ((row?.data.lines || []) as Data[]).map(toLine));
  const [reason, setReason] = useState('');
  const [key] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!adjustment) return;
    if (!targetId) { setLoadError('请从已批准的预算发起调整。'); return; }
    const abort = new AbortController();
    request<{ record: BusinessRecord }>(`${base}/record/${encodeURIComponent(targetId)}`, { signal: abort.signal }).then(({ record }) => {
      setTarget(record);
      const d = row?.data || record.data;
      setForm({ title: '', month: '', purpose: '', total: String(d.total || '0.00') });
      setLines(((d.lines || []) as Data[]).map(toLine));
    }).catch((err) => { if ((err as Error).name !== 'AbortError') setLoadError(message(err, '原预算暂时无法读取，请刷新重试。')); });
    return () => abort.abort();
  }, [adjustment, base, targetId, row]);

  /** New budgets use active masters; adjustments also keep inactive ones the original budget already used. */
  const options = (k: RefKey) => (adjustment
    ? historicalMasters[k].filter((x) => x.status === 'active' || ((target?.data.lines || []) as Data[]).some((l) => l.references?.[k]?.id === x.id))
    : masters[k]);
  const setLine = (id: string, patch: Partial<Line>) => setLines((all) => all.map((l) => (l.id === id ? { ...l, ...patch } : l)));

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!form) return <p className="muted">正在读取原预算…</p>;

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const fields: Data = {
        total: form.total,
        lines: lines.map((l) => ({ id: l.id, title: l.title, amount: l.amount, references: Object.fromEntries(REFS.map(([k]) => [k, l.references[k] || null])) })),
      };
      if (adjustment) Object.assign(fields, { budget_id: target!.id, budget_version: target!.version });
      else Object.assign(fields, { title: form.title, month: form.month, purpose: form.purpose });
      const path = row ? `/record/${kind}/${encodeURIComponent(row.id)}/actions/edit` : `/create/${kind}`;
      const saved = await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } });
      onSaved(saved);
    } catch (err) {
      setError(message(err, '预算未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="budget-document" aria-label={(row ? '修改' : '新建') + kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {adjustment
          ? <p>原预算：{String(target!.data.code)} · {String(target!.data.month)} · {String(target!.data.title)} · 当前总额 {money(target!.data.total)} 元</p>
          : (
            <>
              <label>预算名称<input name="title" required maxLength={120} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
              <label>预算月份<input name="month" type="month" required value={form.month} onChange={(e) => setForm({ ...form, month: e.target.value })} /></label>
              <label>预算类型<select name="purpose" required value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value })}>
                <option value="">请选择</option><option value="purchase">采购承诺</option><option value="expense">费用入账</option>
              </select></label>
            </>
          )}
        <label>预算总额（元）<input name="total" type="number" min="0" step="0.01" required value={form.total} onChange={(e) => setForm({ ...form, total: e.target.value })} /></label>
        <p>采购按订单月份控制含税承诺，已开票部分与未开票估算合并计算，收货、发票和付款不会重复占用。费用在提交入账时占用额度。</p>
        <p>分配的归属范围不能重叠。未匹配分配的业务使用未分配额度；未分配额度为零时，须先分配或调整预算。</p>
        <div id="budget-lines">
          {lines.map((l, i) => (
            <fieldset key={l.id} data-budget-line={l.id} aria-label={'归属额度 ' + (i + 1)}>
              <legend>归属额度</legend>
              <div className="business-form-grid">
                <label>分配名称<input name="title" required maxLength={120} value={l.title} onChange={(e) => setLine(l.id, { title: e.target.value })} /></label>
                <label>额度（元）<input name="amount" type="number" min="0" step="0.01" required value={l.amount} onChange={(e) => setLine(l.id, { amount: e.target.value })} /></label>
                {REFS.map(([k, label]) => (
                  <label key={k}>{label}<select name={'ref_' + k} value={l.references[k]} onChange={(e) => setLine(l.id, { references: { ...l.references, [k]: e.target.value } })}>
                    <option value="">不限</option>
                    {options(k).map((x) => <option key={x.id} value={x.id}>{x.code + ' · ' + x.name + (x.status && x.status !== 'active' ? '（历史资料）' : '')}</option>)}
                  </select></label>
                ))}
              </div>
              <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== l.id))}>移除此分配</button>
            </fieldset>
          ))}
        </div>
        <button type="button" onClick={() => setLines((all) => [...all, toLine()])}>增加归属额度</button>
        <label>编制或调整说明<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>保存后提交，由其他审批人批准。原预算、审批和占用记录继续保留。</p>
        <button type="submit" disabled={busy}>保存预算草稿</button>
      </div>
    </form>
  );
}
