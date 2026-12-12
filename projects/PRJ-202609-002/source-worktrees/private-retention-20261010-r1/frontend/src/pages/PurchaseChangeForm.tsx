import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';

/**
 * 业务办理 · 采购订单变更 (replaces web/office_purchase_change_forms.js).
 * Same steps, fields, wording and command as the classic dialog: read the approved order and its
 * change constraints, optionally read an approved new quotation, then edit the changed lines.
 */
interface Master { id: string; code: string; name: string; status?: string }
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
interface Catalog { id: string; data: { code: string; name: string } }
interface Page<T> { items: T[]; next?: string | null }
/** GET /record/{order}: the order plus what the change may still alter. */
interface OrderSource {
  record: BusinessRecord;
  change_constraints: { has_activity: boolean; lines: Record<string, { protected?: boolean; minimum?: string }> };
}
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Line = { id: string; item_id: string; warehouse_id: string; quantity: string; unit_price: string; tax_rate: string; quotation_line_id: string };
type Option = { id: string; label: string };

const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const toLine = (x: Data = {}): Line => ({
  id: x.id || newId(), item_id: x.item_id || '', warehouse_id: x.warehouse_id || '', quantity: String(x.quantity ?? '1'),
  unit_price: String(x.unit_price ?? ''), tax_rate: String(x.tax_rate ?? '0'), quotation_line_id: x.change_quotation_line_id || x.quotation_line_id || '',
});
const catalog = (rows: Catalog[]): Option[] => rows.map((r) => ({ id: r.id, label: r.data.code + ' · ' + r.data.name }));
/** Keeps a value the original order used even if it is no longer in the active catalog. */
const withOld = (rows: Option[], id: string | undefined, label: string) => (id && !rows.some((x) => x.id === id) ? [...rows, { id, label: label + '（原订单）' }] : rows);
function merge(list: BusinessRecord[], found: BusinessRecord[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}
const NO_QUOTE_NOTE = '仅减少原数量或调整交期可保留原报价。需求生成的订单增加数量、改价或更换供应商时，请先取得新的有效报价。';
const KEEP_NOTE = '原订单与修改记录继续保留；实际收货、发票和已登记付款不会因变更而改写。';

export interface PurchaseChangeFormProps {
  base?: string;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The approved order to start from (from the order's detail). */
  orderId?: string | null;
  items: Catalog[];
  warehouses: Catalog[];
  historicalMasters: Record<RefKey, Master[]>;
  onSaved: (record: BusinessRecord) => void;
}

export function PurchaseChangeForm({ base = BUSINESS_CORE, row = null, orderId = null, items, warehouses, historicalMasters, onSaved }: PurchaseChangeFormProps) {
  const d: Data = row?.data || {};
  const startId: string = d.order_id || orderId || '';
  const [orders, setOrders] = useState<BusinessRecord[] | null>(null);
  const [quotes, setQuotes] = useState<BusinessRecord[]>([]);
  const [orderSel, setOrderSel] = useState(startId);
  const [source, setSource] = useState<OrderSource | null>(null);
  const [quoteSel, setQuoteSel] = useState('');
  const [quote, setQuote] = useState<BusinessRecord | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => ({
    effective_on: d.effective_on || today(), title: d.title || '', expected_date: d.expected_date || today(), note: d.note || '',
    ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, d.references?.[k]?.id || ''])),
  }));
  const [notes, setNotes] = useState({ source: '', quote: '', found: '' });
  const [search, setSearch] = useState({ q: '', kind: 'order' });
  const [reason, setReason] = useState('');
  const [key] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  // Only the latest order / quotation read may change the form.
  const tickets = useRef({ order: 0, quote: 0 });
  const linesRef = useRef(lines);
  linesRef.current = lines;
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLine = (id: string, patch: Partial<Line>) => setLines((all) => all.map((l) => (l.id === id ? { ...l, ...patch } : l)));

  const readQuote = async (id: string, src: OrderSource, retain: boolean) => {
    const rows = retain ? linesRef.current : null;
    const ticket = ++tickets.current.quote;
    const orderTicket = tickets.current.order;
    const found = id ? (await request<{ record: BusinessRecord }>(base + '/record/' + encodeURIComponent(id))).record : null;
    if (ticket !== tickets.current.quote || orderTicket !== tickets.current.order) return;
    if (found) {
      if (found.kind !== 'erp_business_quotation' || found.data.status !== 'approved') throw Error('请选择已审批的新报价。');
      setQuotes((list) => (list.some((x) => x.id === found.id) ? list : [...list, found]));
    }
    setQuote(found);
    setQuoteSel(id);
    setLines(rows || ((row?.data.lines || src.record.data.lines || []) as Data[]).map(toLine));
    setNotes((n) => ({ ...n, quote: found
      ? (found.data as Data).references.supplier.name + ' · 有效期 ' + found.data.quoted_date + ' 至 ' + found.data.valid_until + '。变更新增或改价明细须对应报价，累计数量仍受原需求控制。'
      : NO_QUOTE_NOTE }));
  };

  const readOrder = async (id: string) => {
    if (!id) throw Error('请选择申请变更的原订单。');
    const ticket = ++tickets.current.order;
    tickets.current.quote++;
    const result = await request<OrderSource>(base + '/record/' + encodeURIComponent(id));
    if (ticket !== tickets.current.order) return;
    const r = result.record;
    if (r.kind !== 'erp_business_order' || r.data.status !== 'approved') throw Error('请选择已审批且仍在执行的采购订单。');
    setSource(result);
    setQuote(null);
    const src: Data = row?.data || r.data;
    setV((all) => ({ ...all, title: src.title, expected_date: src.expected_date, note: src.note || '',
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, src.references?.[k]?.id || ''])) }));
    const draftQuote = String(row?.data.new_quotation_id || '');
    setQuoteSel(draftQuote);
    setNotes((n) => ({ ...n, source: r.data.code + ' · 原订单含税合计 ' + money((r.data as Data).totals.total) + ' 元。'
      + (result.change_constraints.has_activity ? '已有收货或资金记录，原供应商和归属保持原样。' : '本次可核对供应商和归属，审批通过后生效。') }));
    setOrders((list) => (list && !list.some((x) => x.id === id) ? [...list, r] : list));
    if (draftQuote) await readQuote(draftQuote, result, false);
    else { setLines(((src.lines || []) as Data[]).map(toLine)); setNotes((n) => ({ ...n, quote: KEEP_NOTE })); }
  };

  useEffect(() => {
    let live = true;
    Promise.all([
      request<Page<BusinessRecord>>(base + '/documents/order?status=approved&limit=100'),
      request<Page<BusinessRecord>>(base + '/documents/quotation?status=approved&limit=100'),
    ]).then(async ([o, q]) => {
      if (!live) return;
      setOrders(o.items); setQuotes(q.items);
      if (startId) await readOrder(startId).catch((err) => setError(formMessage(err, '原订单暂时无法读取，请稍后重试。')));
    }).catch((err) => { if (live) setLoadError(formMessage(err, '可选订单暂时无法读取，请刷新重试。')); });
    return () => { live = false; tickets.current.order++; tickets.current.quote++; };
    // The opened draft and seed do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!orders) return <p className="muted">正在读取可选订单…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const requisition = source?.record.data.requisition_id;
  const quoteOptions = quotes.filter((r) => r.data.requisition_id === requisition)
    .map((r) => ({ id: r.id, label: r.data.code + ' · ' + (r.data as Data).references?.supplier?.name + ' · ' + r.data.reference }));
  const quoteLines = new Map(((quote?.data.lines || []) as Data[]).map((x) => [x.id as string, x.item_name + ' · ' + x.quantity + ' ' + x.unit + ' · 单价 ' + x.unit_price + ' 元']));
  const refLocked = (k: RefKey) => !!source && (source.change_constraints.has_activity || Boolean(requisition && k !== 'supplier'));

  const find = () => run(async () => {
    const q = search.q.trim();
    if (!q) throw Error('请填写完整编号或名称。');
    const result = await request<Page<BusinessRecord>>(base + '/documents/' + search.kind + '?' + new URLSearchParams({ status: 'approved', q, limit: '100' }));
    if (search.kind === 'order') setOrders((list) => merge(list || [], result.items)); else setQuotes((list) => merge(list, result.items));
    setNotes((n) => ({ ...n, found: '找到 ' + result.items.length + ' 项。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') }));
  }, '暂时无法查找，请稍后重试。');

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      if (!source || source.record.id !== orderSel) throw Error('请先读取当前所选订单并核对变更。');
      if (quoteSel && quote?.id !== quoteSel) throw Error('请先读取当前选择的新报价。');
      const fields = {
        order_id: source.record.id, source_version: source.record.version, effective_on: v.effective_on, title: v.title, expected_date: v.expected_date, note: v.note,
        quotation_id: quoteSel || null, quotation_version: quoteSel ? quote!.version : null,
        references: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null])),
        lines: lines.map((l) => ({ id: l.id, item_id: l.item_id, warehouse_id: l.warehouse_id, quantity: l.quantity, unit_price: l.unit_price, tax_rate: l.tax_rate,
          ...(quote && quoteLines.has(l.quotation_line_id) ? { quotation_line_id: l.quotation_line_id } : {}) })),
      };
      const path = row ? '/record/order_change/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/order_change';
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '订单变更未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], value: string, onChange: (value: string) => void, opts: { required?: boolean; disabled?: boolean } = {}) => (
    <label key={name}>{label}<select name={name} required={opts.required ?? true} disabled={opts.disabled} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}) => (
    <label key={name}>{label}<input name={name} type={type} required {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );

  return (
    <form id="purchase-change-form" aria-label={(row ? '修改' : '新建') + '采购订单变更'} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {select('申请变更的原订单', 'order_id', orders.map((r) => ({ id: r.id, label: r.data.code + ' · ' + r.data.title })), orderSel, setOrderSel)}
        <button type="button" onClick={() => run(() => readOrder(orderSel), '原订单暂时无法读取，请稍后重试。')}>读取当前订单并核对</button>
        <p id="purchase-change-source-note">{notes.source}</p>
        {text('变更日期', 'effective_on', 'date')}
        {text('变更后采购名称', 'title', 'text', { maxLength: '120' })}
        {text('变更后计划到货日', 'expected_date', 'date')}
        {REFS.map(([k, label]) => select(label, 'ref_' + k,
          historicalMasters[k].map((x) => ({ id: x.id, label: x.code + ' · ' + x.name + (x.status !== 'active' ? '（历史资料）' : '') })),
          v['ref_' + k] ?? '', (value) => set('ref_' + k, value), { required: k === 'supplier', disabled: refLocked(k) }))}
        <label>变更后采购说明<textarea name="note" maxLength={1000} value={v.note} onChange={(e) => set('note', e.target.value)} /></label>
        {select('本次变更新报价（按需要选择）', 'quotation_id', quoteOptions, quoteSel, setQuoteSel, { required: false })}
        <button type="button" onClick={() => run(() => {
          if (!source) throw Error('请先读取当前订单。');
          return readQuote(quoteSel, source, true);
        }, '新报价暂时无法读取，请稍后重试。')}>读取新报价</button>
        <button type="button" onClick={() => run(() => {
          if (!quote || quote.id !== quoteSel) throw Error('请先读取当前选择的新报价。');
          setLines((all) => [...all, ...((quote.data.lines || []) as Data[]).map((x) => toLine({ ...x, id: newId(), quotation_line_id: x.id }))]);
        })}>加入新报价明细</button>
        <p id="purchase-change-quote-note">{notes.quote}</p>
        <div id="purchase-change-lines">
          {source && lines.map((l, i) => {
            const old = ((source.record.data.lines || []) as Data[]).find((x) => x.id === l.id);
            const rule = source.change_constraints.lines[l.id];
            const locked = Boolean(rule?.protected);
            const itemOptions = withOld(catalog(items), old?.item_id, old?.item_code + ' · ' + old?.item_name);
            const warehouseOptions = withOld(catalog(warehouses), old?.warehouse_id, String(old?.warehouse_name));
            return (
              <fieldset key={l.id} data-purchase-change-line={l.id} aria-label={'变更明细 ' + (i + 1)}>
                <legend>{old ? '原订单明细' : '新增采购明细'}</legend>
                <p>{old ? '原数量 ' + old.quantity + ' ' + old.unit + ' · 原未税单价 ' + old.unit_price + ' 元 · 原未税金额 ' + money(old.net) + ' 元' : '新增明细，审批通过后才增加采购承诺。'}</p>
                {locked && <p>原行已有收货历史，品目、仓库、价格和税率保持原样；总数量至少保留 {rule!.minimum}。剩余改价请另加明细。</p>}
                <div className="business-form-grid">
                  {select('采购品目', 'item_id', itemOptions, l.item_id, (value) => setLine(l.id, { item_id: value }), { disabled: locked })}
                  {select('收货仓库', 'warehouse_id', warehouseOptions, l.warehouse_id, (value) => setLine(l.id, { warehouse_id: value }), { disabled: locked })}
                  <label>变更后总数量<input name="quantity" type="number" required min={rule?.minimum || '0.000001'} step="0.000001" value={l.quantity} onChange={(e) => setLine(l.id, { quantity: e.target.value })} /></label>
                  <label>变更后未税单价（元）<input name="unit_price" type="number" required min="0.000001" step="0.000001" disabled={locked} value={l.unit_price} onChange={(e) => setLine(l.id, { unit_price: e.target.value })} /></label>
                  <label>税额比例（%）<input name="tax_rate" type="number" required min="0" max="100" step="0.000001" disabled={locked} value={l.tax_rate} onChange={(e) => setLine(l.id, { tax_rate: e.target.value })} /></label>
                  {quote && select('对应新报价明细', 'quotation_line_id', [...quoteLines].map(([id, label]) => ({ id, label })),
                    quoteLines.has(l.quotation_line_id) ? l.quotation_line_id : '', (value) => setLine(l.id, { quotation_line_id: value }), { required: false })}
                </div>
                {!locked && <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== l.id))}>移除此未履约明细</button>}
              </fieldset>
            );
          })}
        </div>
        <button type="button" onClick={() => run(() => {
          if (!source) throw Error('请先读取当前订单。');
          setLines((all) => [...all, toLine()]);
        })}>增加剩余量或新品目明细</button>
        <label>按订单或报价编号查找<input name="query" maxLength={160} value={search.q} onChange={(e) => setSearch({ ...search, q: e.target.value })} /></label>
        <label>查找范围<select name="query_kind" required value={search.kind} onChange={(e) => setSearch({ ...search, kind: e.target.value })}>
          <option value="order">原订单</option><option value="quotation">新报价</option>
        </select></label>
        <button type="button" onClick={find}>查找并加入可选记录</button>
        <p id="purchase-change-find-result" aria-live="polite">{notes.found}</p>
        <label>本次变更原因<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>保存草稿后补充变更确认或新报价原件，交由另一账号审批。审批前原订单继续按原约定执行。</p>
        <button type="submit" disabled={busy}>保存订单变更草稿</button>
      </div>
    </form>
  );
}
