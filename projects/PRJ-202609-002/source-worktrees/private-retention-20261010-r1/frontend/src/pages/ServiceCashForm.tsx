import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';

/**
 * 业务办理 · 公司资金归属入账 / 预付预收核销 (replaces web/office_service_cash_forms.js).
 * Same steps, fields, wording and command as the classic dialog:
 * - obligation_cash: choose the company obligation, read its cash allocations, read the original
 *   cash line, then split it over posted service accruals; the rest stays as an advance.
 * - service_advance_apply: read an advance's open balance and clear part of it against an accrual.
 */
interface Master { id: string; code: string; name: string }
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商（应付必选）'], ['project', '项目'], ['cost_center', '成本中心']];
interface Page<T> { items: T[]; next?: string | null }
interface Settlement { id: string; status: string; direction: string; reference: string; term_key: string; amount: string }
/** GET /service-sources/{id}. */
interface Obligation { id: string; code: string; party: string; title: string; direction: string; settlements?: Settlement[] }
/** GET /service-cash-sources/{allocation}. */
interface AllocationSource {
  allocation: { id: string; version: number; data: { term_key: string; direction: string; amount: string } };
  obligation: { id: string; code: string; party: string; direction: string };
  cash: { facts: { reference: string; parent_id: string } };
}
/** GET /record/{cash} for an advance. */
interface CashSource { record: BusinessRecord; cash_position?: { advance: string } | null }
interface Account { data: { code: string; name: string; purpose?: string } }
interface Customer { id: string; data: { code: string; name: string } }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Part = { id: string; accrual_id: string; amount: string };
type Option = { id: string; label: string };

export type ServiceCashKind = 'obligation_cash' | 'service_advance_apply';

const DIRS: Record<string, string> = { payment: '付款', receipt: '收款', refund_in: '付款收回', refund_out: '退回收款' };
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const cents = (value: string) => (/^\d+(?:\.\d{1,2})?$/.test(value) ? BigInt(value.split('.')[0]) * 100n + BigInt((value.split('.')[1] || '').padEnd(2, '0')) : null);
const yuan = (n: bigint) => (n < 0n ? '-' : '') + (n < 0n ? -n : n) / 100n + '.' + String((n < 0n ? -n : n) % 100n).padStart(2, '0');
const listOptions = (rows: BusinessRecord[]): Option[] => rows.map((r) => ({ id: r.id, label: r.data.code + ' · ' + r.data.party_name + ' · ' + r.data.title }));
const obligationOptions = (rows: Obligation[]): Option[] => rows.map((x) => ({ id: x.id, label: x.code + ' · ' + x.party + ' · ' + x.title }));
const isRefund = (r: BusinessRecord) => String(r.data.direction).startsWith('refund_');
function merge<T extends { id: string }>(list: T[], found: T[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}

export interface ServiceCashFormProps {
  base?: string;
  kind: ServiceCashKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** obligation_cash: the obligation and, optionally, the allocation to start from. */
  sourceId?: string | null;
  allocationId?: string | null;
  /** service_advance_apply: the advance (and accrual) to start from. */
  cashId?: string | null;
  accrualId?: string | null;
  masters: Record<RefKey, Master[]>;
  accounts: Account[];
  customers: Customer[];
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function ServiceCashForm({ base = BUSINESS_CORE, kind, row = null, sourceId = null, allocationId = null, cashId = null, accrualId = null,
  masters, accounts, customers, kindLabel, onSaved }: ServiceCashFormProps) {
  const company = kind === 'obligation_cash';
  const d: Data = row?.data || {};
  const [loaded, setLoaded] = useState(false);
  const [obligations, setObligations] = useState<Obligation[]>([]);
  const [allAccruals, setAllAccruals] = useState<BusinessRecord[]>([]);
  const [cashSources, setCashSources] = useState<BusinessRecord[]>([]);
  const [obligation, setObligation] = useState<Obligation | null>(null);
  const [allocation, setAllocation] = useState<AllocationSource | null>(null);
  const [advance, setAdvance] = useState<CashSource | null>(null);
  const [parts, setParts] = useState<Part[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => ({
    obligation_id: d.native_obligation_id || sourceId || '', source_id: '', cash_id: d.cash_id || (company ? '' : cashId || ''), accrual_id: d.accrual_id || accrualId || '',
    amount: d.total || '', bank_account: d.bank_account || '', customer_id: d.customer?.id || '', party_relation: d.party_relation || '', posting_date: d.posting_date || today(),
    ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, d.references?.[k]?.id || ''])),
  }));
  const [notes, setNotes] = useState({ source: '', find: '' });
  const [search, setSearch] = useState({ q: '', kind: 'obligation' });
  const [reason, setReason] = useState('');
  const [key] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  // Only the latest read may change the form.
  const ticket = useRef(0);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setPart = (id: string, patch: Partial<Part>) => setParts((all) => all.map((p) => (p.id === id ? { ...p, ...patch } : p)));

  const loadObligation = async (id: string) => {
    if (!id) throw Error('请选择原公司往来。');
    const t = ++ticket.current;
    const result = await request<Obligation>(base + '/service-sources/' + encodeURIComponent(id));
    if (t !== ticket.current) return;
    setObligation(result);
    set('source_id', d.native_allocation_id || allocationId || '');
    setAllocation(null); setParts([]);
    setNotes((n) => ({ ...n, source: '请选择本往来的实际资金归属，再读取原流水。' }));
  };
  const loadAllocation = async (id: string) => {
    if (!id) throw Error('请选择实际资金归属。');
    const t = ++ticket.current;
    const source = await request<AllocationSource>(base + '/service-cash-sources/' + encodeURIComponent(id));
    if (t !== ticket.current) return;
    const a = source.allocation.data;
    setAllocation(source);
    setParts(((d.applications || []) as Data[]).map((x) => ({ id: x.id || newId(), accrual_id: x.accrual_id || '', amount: x.amount || '' })));
    set('cash_id', d.cash_id || '');
    setNotes((n) => ({ ...n, source: source.obligation.code + ' · ' + source.obligation.party + ' · 分期 ' + a.term_key + ' · ' + DIRS[a.direction] + ' ' + money(a.amount) + ' 元 · 原流水 ' + source.cash.facts.reference }));
  };
  const loadCash = async (id: string) => {
    if (!id) throw Error('请选择原预付或预收资金入账单。');
    const t = ++ticket.current;
    const source = await request<CashSource>(base + '/record/' + encodeURIComponent(id));
    if (t !== ticket.current) return;
    if (!source.cash_position) throw Error('请选择已入账的普通收付款，退款和已冲销记录不能作为原预付款。');
    setCashSources((list) => (list.some((x) => x.id === id) ? list : [...list, source.record]));
    setAdvance(source);
    set('accrual_id', d.accrual_id || accrualId || '');
    setNotes((n) => ({ ...n, source: source.record.data.code + ' · 原分期 ' + source.record.data.term_key + ' · 当前尚未核销预付或预收 ' + money(source.cash_position!.advance) + ' 元。' }));
  };

  useEffect(() => {
    let live = true;
    (async () => {
      const [sources, accruals, cash] = await Promise.all([
        request<Page<Obligation>>(base + '/service-sources?limit=100'),
        request<Page<BusinessRecord>>(base + '/documents/service_accrual?status=posted&limit=100'),
        request<Page<BusinessRecord>>(base + '/documents/obligation_cash?status=posted&limit=100'),
      ]);
      if (!live) return;
      const list = sources.items;
      const startObligation = company ? d.native_obligation_id || sourceId : null;
      if (startObligation && !list.some((x) => x.id === startObligation)) {
        list.push(await request<Obligation>(base + '/service-sources/' + encodeURIComponent(startObligation)));
        if (!live) return;
      }
      setObligations(list); setAllAccruals(accruals.items); setCashSources(cash.items.filter((r) => !isRefund(r)));
      setLoaded(true);
      try {
        if (startObligation) {
          await loadObligation(startObligation);
          const startAllocation = d.native_allocation_id || allocationId;
          if (live && startAllocation) await loadAllocation(startAllocation);
        } else if (!company && (d.cash_id || cashId)) await loadCash(d.cash_id || cashId);
      } catch (err) { if (live) setError(formMessage(err, '原资金暂时无法读取，请稍后重试。')); }
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可选记录暂时无法读取，请刷新重试。')); });
    return () => { live = false; ticket.current++; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选记录…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };

  // Which posted accruals may be cleared: same obligation and, when known, same term.
  const nativeId = company ? allocation?.obligation.id : advance?.record.data.native_obligation_id;
  const term = company ? allocation?.allocation.data.term_key : advance?.record.data.term_key;
  const accruals = (company ? allocation : advance)
    ? allAccruals.filter((r) => (!nativeId || r.data.native_obligation_id === nativeId) && (!term || ((r.data.lines || []) as Data[]).some((x) => x.term_key === term)))
    : [];
  const refund = !!allocation && allocation.allocation.data.direction.startsWith('refund_');
  const cashOptions = company && allocation
    ? cashSources.filter((r) => r.data.native_cash_id === allocation.cash.facts.parent_id && r.data.native_obligation_id === allocation.obligation.id && r.data.term_key === allocation.allocation.data.term_key)
    : cashSources;
  const customerHidden = !!allocation && (allocation.obligation.direction === 'payable' || refund);

  let remainder = '';
  if (company && allocation) {
    const values = parts.map((p) => cents(p.amount));
    const total = cents(allocation.allocation.data.amount) ?? 0n;
    const sum = values.reduce<bigint>((acc, x) => acc + (x ?? 0n), 0n);
    remainder = values.some((x) => x === null) ? '请核对各项金额，最多填写两位小数。'
      : '本次原资金 ' + yuan(total) + ' 元 · 履约核销 ' + yuan(sum) + ' 元 · ' + (refund ? '退回原未用预付或预收 ' : '保留为预付或预收 ') + yuan(total - sum) + ' 元。';
  }

  const find = () => run(async () => {
    const q = search.q.trim();
    if (!q) throw Error('请填写编号或名称。');
    const path = search.kind === 'obligation' ? '/service-sources?' : '/documents/' + (search.kind === 'accrual' ? 'service_accrual' : 'obligation_cash') + '?status=posted&';
    if (search.kind === 'obligation') {
      const result = await request<Page<Obligation>>(base + path + new URLSearchParams({ q, limit: '100' }));
      setObligations((list) => merge(list, result.items));
      setNotes((n) => ({ ...n, find: '找到 ' + result.items.length + ' 项。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') }));
    } else {
      const result = await request<Page<BusinessRecord>>(base + path + new URLSearchParams({ q, limit: '100' }));
      if (search.kind === 'accrual') setAllAccruals((list) => merge(list, result.items));
      else setCashSources((list) => merge(list, result.items.filter((r) => !isRefund(r))));
      setNotes((n) => ({ ...n, find: '找到 ' + result.items.length + ' 项。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') }));
    }
  }, '暂时无法查找，请稍后重试。');

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      let fields: Data;
      if (company) {
        if (!allocation) throw Error('请先读取原资金和核对余额。');
        if (allocation.allocation.id !== v.source_id || allocation.obligation.id !== v.obligation_id) throw Error('原往来或资金选择已改变，请重新读取。');
        fields = {
          source_id: allocation.allocation.id, source_version: allocation.allocation.version, posting_date: v.posting_date, bank_account: v.bank_account,
          cash_id: v.cash_id || null, party_relation: v.party_relation, customer_id: v.customer_id || null,
          references: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null])),
          applications: parts.map((p) => ({ id: p.id, accrual_id: p.accrual_id, amount: p.amount })),
        };
      } else {
        if (!advance) throw Error('请先读取原资金和核对余额。');
        if (advance.record.id !== v.cash_id) throw Error('原预付款选择已改变，请重新读取余额。');
        fields = { cash_id: advance.record.id, accrual_id: v.accrual_id, amount: v.amount, posting_date: v.posting_date };
      }
      const path = row ? `/record/${kind}/${encodeURIComponent(row.id)}/actions/edit` : `/create/${kind}`;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], opts: { required?: boolean; hidden?: boolean } = {}) => (
    <label key={name} hidden={opts.hidden}>{label}<select name={name} required={opts.required ?? true} disabled={opts.hidden} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, opts: { required?: boolean; hidden?: boolean } = {}) => (
    <label key={name} hidden={opts.hidden}>{label}<input name={name} type={type} required={opts.required ?? true} disabled={opts.hidden} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );

  return (
    <form id="company-cash-form" aria-label={(row ? '修改' : '新建') + kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {company ? <>
          {select('原公司往来', 'obligation_id', obligationOptions(obligations))}
          <button type="button" onClick={() => run(() => loadObligation(v.obligation_id), '往来暂时无法读取，请稍后重试。')}>读取本往来资金归属</button>
          {select('实际资金归属', 'source_id', (obligation?.settlements || []).filter((x) => x.status === 'active')
            .map((x) => ({ id: x.id, label: DIRS[x.direction] + ' · ' + x.reference + ' · 分期 ' + x.term_key + ' · ' + money(x.amount) + ' 元' })))}
          <button type="button" onClick={() => run(() => loadAllocation(v.source_id), '原流水暂时无法读取，请稍后重试。')}>读取原流水</button>
          {select('退款对应的原资金入账单', 'cash_id', listOptions(cashOptions), { required: false, hidden: !!allocation && !refund })}
          {select('银行存款科目', 'bank_account', accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })))}
          {REFS.map(([k, label]) => select(label, 'ref_' + k, masters[k].map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), { required: false, hidden: refund }))}
          {select('客户（应收必选）', 'customer_id', customers.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.name })), { required: false, hidden: customerHidden })}
          {text('主体关系说明', 'party_relation', 'text', { maxLength: '1000' }, { required: false, hidden: refund })}
          <div id="company-cash-parts">
            {allocation && parts.map((p, i) => (
              <fieldset key={p.id} data-company-cash-part={p.id} aria-label={'本次核销履约 ' + (i + 1)}>
                <legend>本次核销履约</legend>
                <div className="business-form-grid">
                  <label>本分期的已入账履约单<select name="accrual_id" required value={p.accrual_id} onChange={(e) => setPart(p.id, { accrual_id: e.target.value })}>
                    <option value="">请选择</option>
                    {listOptions(accruals).map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
                  </select></label>
                  <label>本次核销或退回履约款（元）<input name="amount" type="number" required min="0.01" step="0.01" value={p.amount} onChange={(e) => setPart(p.id, { amount: e.target.value })} /></label>
                </div>
                <button type="button" onClick={() => setParts((all) => all.filter((x) => x.id !== p.id))}>移除此分配</button>
              </fieldset>
            ))}
          </div>
          <button type="button" onClick={() => run(() => {
            if (!allocation) throw Error('请先读取原流水。');
            setParts((all) => [...all, { id: newId(), accrual_id: '', amount: '' }]);
          })}>增加本次履约核销</button>
          <p id="company-cash-remainder" aria-live="polite">{remainder}</p>
        </> : <>
          {select('原预付或预收资金入账单', 'cash_id', listOptions(cashSources))}
          <button type="button" onClick={() => run(() => loadCash(v.cash_id), '原预付款暂时无法读取，请稍后重试。')}>读取原预付款余额</button>
          {select('本分期已入账履约单', 'accrual_id', listOptions(accruals))}
          {text('本次核销金额（元）', 'amount', 'number', { min: '0.01', step: '0.01' })}
        </>}
        <p id="company-cash-source-note">{notes.source}</p>
        {text('记账日期', 'posting_date', 'date')}
        <label>按原单编号或名称查找<input name="query" maxLength={160} value={search.q} onChange={(e) => setSearch({ ...search, q: e.target.value })} /></label>
        <label>查找范围<select name="query_kind" required value={search.kind} onChange={(e) => setSearch({ ...search, kind: e.target.value })}>
          <option value="obligation">公司往来</option><option value="accrual">履约入账单</option><option value="cash">资金入账单</option>
        </select></label>
        <button type="button" onClick={find}>查找并加入可选记录</button>
        <p id="company-cash-find-note" aria-live="polite">{notes.find}</p>
        <label>办理说明<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>资金以原收付款和归属为准，不另行执行银行支付。保存草稿并补充核对依据后，提交另一账号审批。</p>
        <button type="submit" disabled={busy}>保存本次草稿</button>
      </div>
    </form>
  );
}
