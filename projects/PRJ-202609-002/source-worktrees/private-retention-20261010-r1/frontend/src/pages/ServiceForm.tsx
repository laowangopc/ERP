import { useEffect, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, request, type BusinessRecord, formMessage } from '../lib/api';
import { money } from './BusinessDocuments';

/**
 * 业务办理 · 服务履约入账 / 服务履约抵减 (replaces web/office_service_forms.js).
 * Same fields, wording and command as the classic dialog: choose the approved obligation (or the
 * posted accrual), read and check it, then fill this time's lines.
 */
interface Master { id: string; code: string; name: string; status?: string }
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商（应付必选）'], ['project', '项目'], ['cost_center', '成本中心']];
/** An approved obligation offered by /service-sources. */
interface Obligation {
  id: string; version: number; code: string; party: string; title: string; direction: 'payable' | 'receivable'; amount: string;
  can_select?: boolean; terms?: { key: string; title: string; amount: string; due: string }[];
}
interface Customer { id: string; data: { code: string; name: string } }
interface Page<T> { items: T[]; next?: string | null }
type Source = Obligation | BusinessRecord;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Line = { id: string; term_key: string; description: string; net: string; tax: string; accrual_line_id: string; amount: string };

export type ServiceKind = 'service_accrual' | 'service_credit';

const today = () => new Date().toLocaleDateString('sv-SE');
const positive = (s: string) => /^\d+(?:\.\d{1,2})?$/.test(s) && /[1-9]/.test(s);
/** Accrual lines default the tax to 0.00; credit lines leave net and tax empty unless the draft had them. */
const toLine = (accrual: boolean, x: Data = {}): Line => ({
  id: x.id || crypto.randomUUID(), term_key: x.term_key || '', description: x.description || '',
  net: accrual ? x.net || '' : x.net ?? '', tax: accrual ? x.tax || '0.00' : x.tax ?? '',
  accrual_line_id: x.accrual_line_id || '', amount: x.amount || x.gross || '',
});
function merge<T extends { id: string }>(list: T[], found: T[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}

export interface ServiceFormProps {
  base?: string;
  kind: ServiceKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The obligation (accrual) or posted accrual (credit) to start from. */
  sourceId?: string | null;
  masters: Record<RefKey, Master[]>;
  historicalMasters: Record<RefKey, Master[]>;
  customers: Customer[];
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function ServiceForm({ base = BUSINESS_CORE, kind, row = null, sourceId = null, masters, historicalMasters, customers, kindLabel, onSaved }: ServiceFormProps) {
  const accrual = kind === 'service_accrual';
  const d: Data = row?.data || {};
  const startId: string = (accrual ? d.native_obligation_id : d.accrual_id) || sourceId || '';
  const [sources, setSources] = useState<Source[] | null>(null);
  const [selected, setSelected] = useState(startId);
  const [source, setSource] = useState<Source | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => accrual
    ? { title: d.title || '', performance_on: d.performance_on || today(), posting_date: d.posting_date || today(), invoice_number: d.invoice_number || '', invoice_date: d.invoice_date || '',
      customer_id: d.customer?.id || '', party_relation: d.party_relation || '', ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, d.references?.[k]?.id || ''])) }
    : { posting_date: d.posting_date || today(), credit_reference: d.credit_reference || '' });
  const [query, setQuery] = useState('');
  const [found, setFound] = useState('');
  const [reason, setReason] = useState('');
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLine = (id: string, patch: Partial<Line>) => setLines((all) => all.map((l) => (l.id === id ? { ...l, ...patch } : l)));
  const sourcePath = (id: string) => (accrual ? '/service-sources/' : '/record/') + encodeURIComponent(id);
  const fetchSource = async (id: string, signal?: AbortSignal): Promise<Source> => (accrual
    ? request<Obligation>(base + sourcePath(id), { signal })
    : (await request<{ record: BusinessRecord }>(base + sourcePath(id), { signal })).record);

  /** Reads the chosen source again and restarts this time's lines from the draft (or one empty line). */
  const loadSource = async (id: string, signal?: AbortSignal) => {
    if (!id) throw Error('请选择原往来或原履约单。');
    const loaded = await fetchSource(id, signal);
    setSource(loaded);
    setLines(((d.lines as Data[] | undefined) || [{}]).map((x) => toLine(accrual, x)));
  };

  useEffect(() => {
    const abort = new AbortController();
    (async () => {
      const path = accrual ? '/service-sources?limit=100' : '/documents/service_accrual?status=posted&limit=100';
      const list = (await request<Page<Source>>(base + path, { signal: abort.signal })).items;
      if (startId && !list.some((x) => x.id === startId)) list.unshift(await fetchSource(startId, abort.signal));
      setSources(list);
      if (startId) await loadSource(startId, abort.signal);
    })().catch((err) => { if ((err as Error).name !== 'AbortError') setLoadError(formMessage(err, '原单暂时无法读取，请刷新重试。')); });
    return () => abort.abort();
    // The opened draft and seed do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accrual, base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!sources) return <p className="muted">正在读取原单…</p>;

  const run = async (action: () => Promise<void>, fallback: string) => {
    setError('');
    try { await action(); } catch (err) { setError(formMessage(err, fallback)); }
  };
  const find = () => run(async () => {
    const q = query.trim();
    if (!q) throw Error('请先填写原单编号、对方或事项。');
    const path = accrual ? '/service-sources?' + new URLSearchParams({ q, limit: '100' }) : '/documents/service_accrual?' + new URLSearchParams({ q, status: 'posted', limit: '100' });
    const result = await request<Page<Source>>(base + path);
    setSources((list) => merge(list || [], result.items));
    setFound('本次找到 ' + result.items.length + ' 项。' + (result.next ? '还有更多记录，请用完整编号缩小范围。' : ''));
  }, '来源暂时无法查找，请稍后重试。');

  const obligation = accrual ? source as Obligation | null : null;
  const accrualRecord = accrual ? null : source as BusinessRecord | null;
  const payable = obligation?.direction === 'payable';
  const options = sources.filter((x) => !accrual || (x as Obligation).can_select !== false).map((x) => ({
    id: x.id,
    label: accrual ? (x as Obligation).code + ' · ' + (x as Obligation).party + ' · ' + (x as Obligation).title
      : (x as BusinessRecord).data.code + ' · ' + (x as BusinessRecord).data.party_name + ' · ' + (x as BusinessRecord).data.title,
  }));
  const customerOptions = [
    ...customers.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.name })),
    ...(d.customer && !customers.some((x) => x.id === d.customer.id) ? [{ id: d.customer.id, label: d.customer.code + ' · ' + d.customer.name + '（历史资料）' }] : []),
  ];

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      if (!source || source.id !== selected) throw Error('请先读取并核对当前所选原单。');
      let fields: Data;
      if (accrual) {
        fields = {
          source_id: source.id, source_version: source.version, title: v.title, performance_on: v.performance_on, posting_date: v.posting_date,
          invoice_number: v.invoice_number, invoice_date: v.invoice_date || null, customer_id: payable ? null : v.customer_id || null, party_relation: v.party_relation,
          references: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null])),
          lines: lines.map((l) => ({ id: l.id, term_key: l.term_key, description: l.description, net: l.net, tax: l.tax })),
        };
      } else {
        fields = {
          accrual_id: source.id, posting_date: v.posting_date, credit_reference: v.credit_reference,
          lines: lines.map((l) => ({ id: l.id, accrual_line_id: l.accrual_line_id, amount: l.amount, ...((l.net !== '' || l.tax !== '') ? { net: l.net, tax: l.tax } : {}) })).filter((x) => positive(x.amount)),
        };
      }
      const path = row ? `/record/${kind}/${encodeURIComponent(row.id)}/actions/edit` : `/create/${kind}`;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const choose = (label: string, name: string, list: { id: string; label: string }[], required = true, hidden = false) => (
    <label key={name} hidden={hidden}>{label}<select name={name} required={required} disabled={hidden} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const masterLabel = (x: Master) => x.code + ' · ' + x.name + (x.status && x.status !== 'active' ? '（历史资料）' : '');

  return (
    <form id="service-document" aria-label={(row ? '修改' : '新建') + kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>{accrual ? '已审批原往来' : '已入账原履约'}<select name="source_id" required value={selected} onChange={(e) => setSelected(e.target.value)}>
          <option value="">请选择</option>
          {options.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
        </select></label>
        <button type="button" onClick={() => run(() => loadSource(selected), '原单暂时无法读取，请稍后重试。')}>读取并核对原单</button>
        <p id="service-source-note">{obligation
          ? obligation.code + ' · ' + (payable ? '应付' : '应收') + ' · ' + obligation.party + ' · 约定总额 ' + money(obligation.amount) + ' 元。请填写本次已发生且有验收、交付或发票依据的金额。'
          : accrualRecord ? accrualRecord.data.code + ' · 原履约核准 ' + money(accrualRecord.data.total) + ' 元。抵减按原明细比例分摊，保存时核对已办理和待审批余量。' : ''}</p>
        {accrual ? <>
          {text('本次履约名称', 'title', 'text', { maxLength: '120' })}
          {text('实际履约日期', 'performance_on', 'date')}
          {text('记账日期', 'posting_date', 'date')}
          {text('发票或结算单号（尚未取得可留空）', 'invoice_number', 'text', { maxLength: '100' }, false)}
          {text('开具日期（有单号时填写）', 'invoice_date', 'date', {}, false)}
          {choose('客户（应收必选）', 'customer_id', customerOptions, false, payable)}
          {REFS.map(([k, label]) => choose(label, 'ref_' + k, (k === 'supplier' ? historicalMasters[k] : masters[k]).map((x) => ({ id: x.id, label: masterLabel(x) })), false))}
          {text('主体关系说明（主资料与原对方不同时填写）', 'party_relation', 'text', { maxLength: '1000' }, false)}
          <p>合同约定不直接计为收入或费用。请按实际履约填写，税额须有对应票据和人工核对依据。</p>
        </> : <>
          {text('抵减记账日期', 'posting_date', 'date')}
          {text('红字或抵减依据编号', 'credit_reference', 'text', { maxLength: '120' })}
        </>}
        <div id="service-lines">
          {source && lines.map((l, i) => (
            <fieldset key={l.id} data-service-line={l.id} aria-label={'本次办理明细 ' + (i + 1)}>
              <legend>本次办理明细</legend>
              <div className="business-form-grid">
                {obligation ? <>
                  <label>原往来分期<select name="term_key" required value={l.term_key} onChange={(e) => setLine(l.id, { term_key: e.target.value })}>
                    <option value="">请选择</option>
                    {(obligation.terms || []).map((x) => <option key={x.key} value={x.key}>{x.title + ' · 约定 ' + money(x.amount) + ' 元 · 到期 ' + x.due}</option>)}
                  </select></label>
                  <label>本次实际履约内容<input name="description" required maxLength={200} value={l.description} onChange={(e) => setLine(l.id, { description: e.target.value })} /></label>
                  <label>本次未税金额（元）<input name="net" type="number" required min="0" step="0.01" value={l.net} onChange={(e) => setLine(l.id, { net: e.target.value })} /></label>
                  <label>本次核对税额（元）<input name="tax" type="number" required min="0" step="0.01" value={l.tax} onChange={(e) => setLine(l.id, { tax: e.target.value })} /></label>
                </> : <>
                  <label>原履约明细<select name="accrual_line_id" required value={l.accrual_line_id} onChange={(e) => setLine(l.id, { accrual_line_id: e.target.value })}>
                    <option value="">请选择</option>
                    {((accrualRecord!.data.lines || []) as Data[]).map((x) => <option key={x.id} value={x.id}>{x.description + ' · 原核准 ' + money(x.gross) + ' 元'}</option>)}
                  </select></label>
                  <label>本次含税抵减（元）<input name="amount" type="number" required min="0.01" step="0.01" value={l.amount} onChange={(e) => setLine(l.id, { amount: e.target.value })} /></label>
                  <label>抵减未税金额（按实际凭据，可留空）<input name="net" type="number" min="0" step="0.01" value={l.net} onChange={(e) => setLine(l.id, { net: e.target.value })} /></label>
                  <label>抵减税额（与未税金额同时填写）<input name="tax" type="number" min="0" step="0.01" value={l.tax} onChange={(e) => setLine(l.id, { tax: e.target.value })} /></label>
                </>}
              </div>
              <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== l.id))}>移除此明细</button>
            </fieldset>
          ))}
        </div>
        <button type="button" onClick={() => run(async () => {
          if (!source) throw Error('请先读取原单。');
          setLines((all) => [...all, toLine(accrual)]);
        }, '')}>增加本次明细</button>
        <label>按原单编号、对方或事项查找<input name="source_query" maxLength={160} value={query} onChange={(e) => setQuery(e.target.value)} /></label>
        <button type="button" onClick={find}>查找并加入来源</button>
        <p id="service-find-result" className="muted" aria-live="polite">{found}</p>
        <label>办理说明<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>保存草稿后补充本次履约、验收、交付或抵减原件，再提交另一账号审批。</p>
        <button type="submit" disabled={busy}>保存本次草稿</button>
      </div>
    </form>
  );
}
