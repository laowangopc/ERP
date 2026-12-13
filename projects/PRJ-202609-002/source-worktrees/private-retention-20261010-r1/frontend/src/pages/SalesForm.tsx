import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';

/**
 * 业务办理 · 销售与收款 (replaces web/office_sales_forms.js): 销售报价、销售订单、订单变更、报价中标转订单、
 * 交付与应收、销售发票登记、销售退回、客户收款与退款、客户预收与退款、客户预收核销.
 * Same fields, defaults, wording and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Page<T> { items: T[]; next?: string | null }
interface Named { id: string; data: { code: string; name: string } }
interface Master { id: string; code: string; name: string }
interface Account { data: { code: string; name: string; purpose?: string } }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
/** One 业务明细: its source facts (from the order, delivery basis or draft) and the values being edited. */
interface Line { id: string; src: Data; v: Record<string, string>; position?: string; delivery?: Data }

export type SalesKind = 'sale_quotation' | 'sale_order' | 'sale_order_change' | 'sale_quotation_award' | 'sale_delivery' | 'sale_invoice' | 'sale_return'
  | 'sale_collection' | 'sale_advance' | 'sale_advance_apply';

const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商（可选）'], ['project', '项目'], ['cost_center', '成本中心']];
const PRICED = ['sale_order', 'sale_quotation', 'sale_order_change'];
const BY_QUANTITY = ['sale_delivery', 'sale_invoice', 'sale_return'];
const SEARCHABLE = ['sale_invoice', 'sale_return', 'sale_collection'];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
export const positive = (s: unknown) => /^\d+(?:\.\d{1,6})?$/.test(String(s)) && /[1-9]/.test(String(s));
const catalog = (rows: Named[]): Option[] => rows.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.name }));
const sourceOptions = (rows: BusinessRecord[]): Option[] => rows.map((x) => {
  const d = x.data as Data;
  return { id: x.id, label: d.code + ' · ' + (d.customer?.name || '') + (d.title ? ' · ' + d.title : '') + (d.bank_reference ? ' · ' + d.bank_reference : '') };
});
function merge(list: BusinessRecord[], found: BusinessRecord[]) {
  const map = new Map(list.map((x) => [x.id, x]));
  found.forEach((x) => map.set(x.id, x));
  return [...map.values()];
}

/** The editable values of a line, with the classic defaults per kind. */
function lineValues(kind: SalesKind, line: Data): Record<string, string> {
  const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
  if (PRICED.includes(kind)) {
    return { line_type: s(line.line_type) || 'goods', item_id: s(line.item_id), warehouse_id: s(line.warehouse_id), description: s(line.description || line.item_name),
      unit: s(line.unit) || '项', quantity: s(line.quantity) || '1', unit_price: s(line.unit_price), tax_rate: s(line.tax_rate) || '0' };
  }
  if (kind === 'sale_delivery') return { quantity: s(line.quantity) || '0', lot_id: s(line.lot_id) };
  if (kind === 'sale_invoice' || kind === 'sale_return') return { quantity: s(line.quantity) || '0', to_warehouse_id: s(line.to_warehouse_id || line.warehouse_id) };
  return { delivery_id: s(line.delivery_id), amount: s(line.amount) || '0.00', refund_of: s(line.refund_of) };
}

export interface SalesFormProps {
  base?: string;
  kind: SalesKind;
  /** The draft being edited, or the quotation being awarded. */
  row?: BusinessRecord | null;
  /** The approved sales order a delivery or change starts from. */
  order?: BusinessRecord | null;
  /** The delivery or customer advance the form was started from. */
  delivery?: BusinessRecord | null;
  advance?: BusinessRecord | null;
  direction?: string | null;
  customers: Named[];
  items: Named[];
  warehouses: Named[];
  masters: Record<RefKey, Master[]>;
  accounts: Account[];
  /** The book's default bank account code. */
  defaultBank?: string;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function SalesForm({ base = BUSINESS_CORE, kind, row = null, order: seedOrder = null, delivery: seedDelivery = null, advance: seedAdvance = null,
  direction: seedDirection = null, customers, items, warehouses, masters, accounts, defaultBank = '', kindLabel, onSaved }: SalesFormProps) {
  const d: Data = row?.data || {};
  const advanceData: Data = (seedAdvance?.data as Data) || {};
  // 订单变更 starts from the order (or the draft's saved snapshot); the rest of the order facts come from it.
  const changeOrder: Data | null = kind === 'sale_order_change' ? (seedOrder as Data | null) || d.order_snapshot || null : null;
  const changeData: Data = changeOrder ? changeOrder.data || changeOrder : {};
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [order, setOrder] = useState<BusinessRecord | null>(null);
  const [lots, setLots] = useState<Data[]>([]);
  const [deliveries, setDeliveries] = useState<BusinessRecord[]>([]);
  const [advances, setAdvances] = useState<BusinessRecord[]>([]);
  const [collections, setCollections] = useState<BusinessRecord[]>([]);
  const [lines, setLines] = useState<Line[]>([]);
  const [direction, setDirection] = useState<string>(d.direction || seedDirection || (kind === 'sale_advance' ? 'receive' : 'receipt'));
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => {
    const refs: Data = d.references || (kind === 'sale_advance' ? advanceData.references : null) || {};
    const s = (x: unknown) => (x === null || x === undefined ? '' : String(x));
    return {
      title: s(d.title || (kind === 'sale_order_change' ? changeData.title : '')),
      customer_id: s((d.customer || (kind === 'sale_advance' ? advanceData.customer : null))?.id),
      order_date: s(d.order_date) || today(), expected_date: s(d.expected_date || (kind === 'sale_order_change' ? changeData.expected_date : kind === 'sale_quotation_award' ? d.valid_until : '')) || today(),
      quoted_on: s(d.quoted_on) || today(), valid_until: s(d.valid_until) || today(), effective_on: s(d.effective_on) || today(),
      note: s(d.note || (kind === 'sale_order_change' ? changeData.note : '')),
      posting_date: s(d.posting_date) || today(), due_date: s(d.due_date) || today(), delivery_reference: s(d.delivery_reference),
      invoice_number: s(d.invoice_number), invoice_date: s(d.invoice_date) || today(), return_reference: s(d.return_reference), credit_reference: s(d.credit_reference),
      bank_account: s(d.bank_account) || defaultBank, total: s(d.total) || '0.00',
      advance_id: s(d.advance_id || seedAdvance?.id), advance_version: s(d.advance_version || seedAdvance?.version),
      delivery_id: s(d.delivery_id || seedDelivery?.id), delivery_version: s(d.delivery_version || seedDelivery?.version),
      correction_code: '', order_line: '', delivery_source: '', source_query: '', reason: '',
      ...(kind === 'sale_quotation_award' ? { order_date: today() } : {}),
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, s(refs[k]?.id)])),
    };
  });
  const [confirmed, setConfirmed] = useState(Boolean(d.confirmed_return));
  const [sourceNote, setSourceNote] = useState('');
  const [key] = useState(newId);
  // Only the latest basis read for a line may change it.
  const tickets = useRef<Record<string, number>>({});
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLine = (id: string, patch: Partial<Line>) => setLines((all) => all.map((x) => (x.id === id ? { ...x, ...patch } : x)));
  const setLineValue = (id: string, name: string, value: string) => setLines((all) => all.map((x) => (x.id === id ? { ...x, v: { ...x.v, [name]: value } } : x)));
  const makeLine = (src: Data): Line => ({ id: src.id || newId(), src, v: lineValues(kind, src) });

  const basis = (id: string) => request<Data>(base + '/sale-delivery-basis/' + encodeURIComponent(id));
  const load = async (k: string, q = '') => (await request<Page<BusinessRecord>>(base + '/documents/' + k + '?' + new URLSearchParams({ status: 'posted', q, limit: '100' }))).items;

  /** 客户收款: read the delivery's receivable for one line; fill the amount when the delivery was just chosen. */
  const position = async (lineId: string, deliveryId: string, fill: boolean, dir: string) => {
    if (!deliveryId) return;
    const t = (tickets.current[lineId] = (tickets.current[lineId] || 0) + 1);
    const result = await basis(deliveryId);
    if (tickets.current[lineId] !== t) return;
    const p = result.receivable;
    setLines((all) => all.map((x) => (x.id !== lineId || x.v.delivery_id !== deliveryId ? x : {
      ...x, delivery: result.delivery, position: '应收未收 ' + p.outstanding + ' 元 · 待退款 ' + p.refund_due + ' 元',
      v: fill ? { ...x.v, amount: String(p[dir === 'receipt' ? 'outstanding' : 'refund_due']) } : x.v,
    })));
  };

  const addDelivery = async (id: string) => {
    if (!id) throw Error('请选择已确认的交付来源。');
    const result = await basis(id);
    const rows: Data[] = kind === 'sale_invoice' ? result.billable_lines : result.return_options;
    if (!rows.length) throw Error('该交付当前没有可办数量，请核对已有发票、退回和待审批记录。');
    setLines((all) => [...all, ...rows.map((x) => makeLine({ ...x, id: newId(), quantity: '0' }))]);
  };

  useEffect(() => {
    let live = true;
    (async () => {
      let found: BusinessRecord[] = [], ads: BusinessRecord[] = [], cols: BusinessRecord[] = [];
      if (kind === 'sale_advance_apply') { ads = await load('sale_advance'); found = await load('sale_delivery'); }
      if (['sale_invoice', 'sale_return', 'sale_collection'].includes(kind)) found = await load('sale_delivery');
      if (kind === 'sale_collection') cols = await load('sale_collection');
      if (kind === 'sale_delivery') {
        const orderId: string = d.order_id || seedOrder?.id;
        if (!orderId) throw Error('请从已批准的销售订单登记交付。');
        const result = await request<{ record: BusinessRecord }>(base + '/record/' + encodeURIComponent(orderId));
        const date = today();
        const summary = await request<Data>(base + '/summary?' + new URLSearchParams({ date_from: date.slice(0, 4) + '-01-01', date_to: date }));
        if (!live) return;
        setOrder(result.record);
        setLots(((summary?.stock || []) as Data[]).filter((x) => positive(x.quantity)));
      }
      if (kind === 'sale_order_change' && !changeOrder) throw Error('请从已批准的销售订单申请变更。');
      if (!live) return;
      if (seedDelivery && !found.some((x) => x.id === seedDelivery.id)) found.unshift(seedDelivery);
      if (seedAdvance && !ads.some((x) => x.id === seedAdvance.id)) ads.unshift(seedAdvance);
      setDeliveries(found); setAdvances(ads); setCollections(cols);
      const initial: Data[] = PRICED.includes(kind) ? (d.lines || (kind === 'sale_order_change' ? changeData.lines : null) || [{}])
        : BY_QUANTITY.includes(kind) ? (d.lines || [])
          : kind === 'sale_collection' ? (d.allocations || [seedDelivery ? { delivery_id: seedDelivery.id } : {}]) : [];
      const start = initial.map(makeLine);
      setLines(start);
      setLoaded(true);
      if (seedDelivery && (kind === 'sale_invoice' || kind === 'sale_return')) await addDelivery(seedDelivery.id);
      if (kind === 'sale_collection') for (const line of start) await position(line.id, line.v.delivery_id, false, direction);
    })().catch((err) => {
      if (!live) return;
      setLoadError(formMessage(err, '可选来源暂时无法读取，请刷新重试。'));
    });
    return () => { live = false; tickets.current = {}; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError && !loaded) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选来源…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError(''); setLoadError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const receiptOptions = (deliveryId: string): Option[] => collections
    .filter((x) => (x.data as Data).direction === 'receipt' && ((x.data as Data).allocations || []).some((a: Data) => a.delivery_id === deliveryId))
    .map((x) => ({ id: x.id, label: (x.data as Data).code + ' · ' + (x.data as Data).bank_reference }));

  const findSource = () => run(async () => {
    const q = v.source_query;
    const rows = await load('sale_delivery', q);
    setDeliveries((list) => merge(list, rows));
    if (kind === 'sale_collection') {
      const receipts = await load('sale_collection', q);
      setCollections((list) => merge(list, receipts));
      for (const line of lines) await position(line.id, line.v.delivery_id, false, direction);
    }
    setSourceNote('找到 ' + rows.length + ' 份交付来源。');
  }, '暂时无法查找，请稍后重试。');

  const changeDirection = (value: string) => {
    setDirection(value);
    if (kind === 'sale_collection') { tickets.current = {}; setLines([makeLine({})]); }
  };

  const fields = (): Data => {
    const refs = () => Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null]));
    const out = lines.map((line) => {
      const { id, src: s, v: x } = line;
      if (PRICED.includes(kind)) {
        return { id, line_type: x.line_type, quantity: x.quantity, unit_price: x.unit_price, tax_rate: x.tax_rate,
          ...(x.line_type === 'goods' ? { item_id: x.item_id, warehouse_id: x.warehouse_id } : { description: x.description, unit: x.unit }) };
      }
      if (kind === 'sale_delivery') return { id, order_line_id: s.order_line_id, quantity: x.quantity, lot_id: s.line_type === 'goods' ? x.lot_id : null };
      if (kind === 'sale_invoice') return { id, delivery_id: s.delivery_id, delivery_line_id: s.delivery_line_id, quantity: x.quantity };
      if (kind === 'sale_return') {
        return { id, delivery_id: s.delivery_id, delivery_line_id: s.delivery_line_id, quantity: x.quantity, invoice_id: s.invoice_id || null,
          invoice_line_id: s.invoice_line_id || null, to_warehouse_id: s.line_type === 'goods' ? x.to_warehouse_id : null };
      }
      const source = line.delivery || deliveries.find((r) => r.id === x.delivery_id);
      if (!source) throw Error('请选择交付应收。');
      return { id, delivery_id: source.id, delivery_version: source.version, amount: x.amount, refund_of: direction === 'refund' ? x.refund_of : null };
    }).filter((x) => !BY_QUANTITY.includes(kind) || positive((x as Data).quantity));
    switch (kind) {
      case 'sale_order': return { title: v.title, customer_id: v.customer_id, order_date: v.order_date, expected_date: v.expected_date, note: v.note, references: refs(), lines: out };
      case 'sale_order_change': return { order_id: changeOrder?.id || d.order_id || '', source_version: Number(changeOrder?.version || changeData.version || d.source_version || ''),
        effective_on: v.effective_on, title: v.title, expected_date: v.expected_date, note: v.note, lines: out };
      case 'sale_advance': return { direction, customer_id: v.customer_id || null, posting_date: v.posting_date, bank_account: v.bank_account, total: v.total,
        advance_id: v.advance_id || null, advance_version: v.advance_version ? Number(v.advance_version) : null, correction_of: d.correction_of || null, references: refs() };
      case 'sale_advance_apply': return { advance_id: v.advance_id, advance_version: Number(v.advance_version), delivery_id: v.delivery_id, delivery_version: Number(v.delivery_version),
        posting_date: v.posting_date, total: v.total };
      case 'sale_quotation': return { title: v.title, customer_id: v.customer_id, quoted_on: v.quoted_on, valid_until: v.valid_until, note: v.note, references: refs(), lines: out };
      case 'sale_quotation_award': return { order_date: v.order_date, expected_date: v.expected_date };
      case 'sale_delivery': return { order_id: order!.id, posting_date: v.posting_date, due_date: v.due_date, delivery_reference: v.delivery_reference, lines: out };
      case 'sale_invoice': return { invoice_number: v.invoice_number, invoice_date: v.invoice_date, posting_date: v.posting_date, lines: out };
      case 'sale_return': return { posting_date: v.posting_date, return_reference: v.return_reference, credit_reference: v.credit_reference, confirmed_return: confirmed, lines: out };
      default: return { posting_date: v.posting_date, bank_account: v.bank_account, direction, allocations: out };
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const data = fields();
      if (kind === 'sale_collection' || kind === 'sale_advance') {
        const code = v.correction_code.trim();
        data.correction_of = d.correction_of || null;
        if (code) {
          const result = await request<Page<BusinessRecord>>(base + '/documents/' + kind + '?' + new URLSearchParams({ q: code, status: 'cancelled', limit: '100' }));
          const matches = result.items.filter((x) => x.data.code === code);
          if (matches.length !== 1) throw Error('未找到已冲销的原登记，请核对编号。');
          data.correction_of = matches[0].id;
        }
      }
      const path = kind === 'sale_quotation_award' ? '/record/sale_quotation/' + encodeURIComponent(row!.id) + '/actions/award'
        : row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: data } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], opts: { required?: boolean; value?: string; onChange?: (value: string) => void } = {}) => (
    <label key={name}>{label}<select name={name} required={opts.required ?? true} value={opts.value ?? v[name] ?? ''}
      onChange={(e) => (opts.onChange ?? ((x: string) => set(name, x)))(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const refFields = () => REFS.map(([k, label]) => select(label, 'ref_' + k, (masters[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), { required: false }));
  const banks = accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name }));

  // Per-line fields, by kind.
  const lineSelect = (line: Line, label: string, name: string, list: Option[], onChange?: (value: string) => void) => (
    <label key={name}>{label}<select name={name} required value={line.v[name] ?? ''} onChange={(e) => (onChange ?? ((x: string) => setLineValue(line.id, name, x)))(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const lineInput = (line: Line, label: string, name: string, attrs: Record<string, string>) => (
    <label key={name}>{label}<input name={name} required {...attrs} value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)} /></label>
  );
  const quantity = (line: Line) => lineInput(line, '本次数量', 'quantity', { type: 'number', min: '0', step: '0.000001' });
  const lineBody = (line: Line): ReactNode => {
    const s = line.src;
    if (PRICED.includes(kind)) {
      const goods = line.v.line_type === 'goods';
      return <>
        {lineSelect(line, '销售类型', 'line_type', [{ id: 'goods', label: '商品' }, { id: 'service', label: '服务' }],
          (type) => setLine(line.id, { v: { ...line.v, line_type: type, item_id: '', warehouse_id: '', description: '', unit: '项' } }))}
        {goods ? <>{lineSelect(line, '销售品目', 'item_id', catalog(items))}{lineSelect(line, '出库仓库', 'warehouse_id', catalog(warehouses))}</>
          : <>{lineInput(line, '服务内容', 'description', { type: 'text', maxLength: '200' })}{lineInput(line, '计量单位', 'unit', { type: 'text', maxLength: '20' })}</>}
        {quantity(line)}
        {lineInput(line, '未税单价（元）', 'unit_price', { type: 'number', min: '0', step: '0.000001' })}
        {lineInput(line, '税额比例（%）', 'tax_rate', { type: 'number', min: '0', max: '100', step: '0.000001' })}
      </>;
    }
    if (kind === 'sale_delivery') {
      return <>
        <p>{s.item_name} · {s.line_type === 'service' ? '服务验收' : '商品签收'}</p>
        {quantity(line)}
        {s.line_type === 'goods' && lineSelect(line, '出库库存批次', 'lot_id', lots.filter((x) => x.item_id === s.item_id && x.warehouse_id === s.warehouse_id)
          .map((x) => ({ id: x.lot_id, label: x.source_codes.join('、') + ' · ' + x.quantity + ' ' + x.unit })))}
      </>;
    }
    if (kind === 'sale_invoice' || kind === 'sale_return') {
      return <>
        <p>{s.item_name} · {s.delivery_code || '原交付'} · {s.invoice_code || '未开票部分'} · 可办数量 {s.available_quantity || s.quantity || '0'}</p>
        {quantity(line)}
        {kind === 'sale_return' && s.line_type === 'goods' && lineSelect(line, '退回验收入库仓库', 'to_warehouse_id', catalog(warehouses))}
      </>;
    }
    return <>
      {lineSelect(line, '对应交付应收', 'delivery_id', sourceOptions(deliveries), (id) => {
        setLine(line.id, { v: { ...line.v, delivery_id: id }, delivery: undefined, position: '' });
        run(() => position(line.id, id, true, direction), '交付应收暂时无法读取，请稍后重试。');
      })}
      {lineInput(line, '本次分配金额（元）', 'amount', { type: 'number', min: '0.01', step: '0.01' })}
      {direction === 'refund' && lineSelect(line, '退款对应原收款', 'refund_of', receiptOptions(line.v.delivery_id))}
      <p className="sales-line-position muted">{line.position}</p>
    </>;
  };

  let head: ReactNode = null;
  if (kind === 'sale_advance') {
    head = <>
      {select('办理方向', 'direction', [{ id: 'receive', label: '登记客户预收' }, { id: 'refund', label: '退款原客户预收' }], { value: direction, onChange: changeDirection })}
      {select('客户', 'customer_id', catalog(customers), { required: false })}
      {text('实际资金记账日期', 'posting_date', 'date')}
      {select('实际资金银行科目', 'bank_account', banks)}
      {text('本次金额（元）', 'total', 'number', { min: '0.01', step: '0.01' })}
      {text('原客户预收ID（退款必填）', 'advance_id', 'text', {}, false)}
      {text('原客户预收版本（退款必填）', 'advance_version', 'number', { min: '1', step: '1' }, false)}
      {text('更正的原客户预收登记编号（可选）', 'correction_code', 'text', { maxLength: '50' }, false)}
      {refFields()}
    </>;
  } else if (kind === 'sale_advance_apply') {
    head = <>
      {select('原客户预收', 'advance_id', sourceOptions(advances))}
      {select('交付应收', 'delivery_id', sourceOptions(deliveries))}
      {text('原客户预收版本', 'advance_version', 'number', { min: '1', step: '1' })}
      {text('交付来源版本', 'delivery_version', 'number', { min: '1', step: '1' })}
      {text('核销记账日期', 'posting_date', 'date')}
      {text('核销金额（元）', 'total', 'number', { min: '0.01', step: '0.01' })}
    </>;
  } else if (kind === 'sale_order_change') {
    head = <>
      <p>来源销售订单：{changeData.code + ' · ' + changeData.title}</p>
      {text('生效日期', 'effective_on', 'date')}
      {text('变更后销售名称', 'title', 'text', { maxLength: '120' })}
      {text('变更后计划交付日期', 'expected_date', 'date')}
      {text('变更后销售约定（可选）', 'note', 'text', { maxLength: '1000' }, false)}
      <p>已交付数量和原订单明细集合由服务端锁定；原订单、审批和后续交付历史继续保留。</p>
    </>;
  } else if (kind === 'sale_order' || kind === 'sale_quotation') {
    const isOrder = kind === 'sale_order';
    head = <>
      {text(isOrder ? '销售订单名称' : '销售报价名称', 'title', 'text', { maxLength: '120' })}
      {select('客户', 'customer_id', catalog(customers))}
      {isOrder ? <>{text('下单日期', 'order_date', 'date')}{text('计划交付日期', 'expected_date', 'date')}</>
        : <>{text('报价日期', 'quoted_on', 'date')}{text('有效截止日期', 'valid_until', 'date')}</>}
      <fieldset><legend>业务归属</legend>{refFields()}</fieldset>
      {text(isOrder ? '销售约定（可选）' : '报价说明（可选）', 'note', 'text', { maxLength: '1000' }, false)}
    </>;
  } else if (kind === 'sale_quotation_award') {
    head = <>
      <p>来源销售报价：{d.code + ' · ' + d.title}</p>
      {text('订单日期', 'order_date', 'date')}
      {text('计划交付日期', 'expected_date', 'date')}
      <p>生成后只建立销售订单草稿，仍须按原订单流程提交审批；原报价和历史版本继续保留。</p>
    </>;
  } else if (kind === 'sale_delivery' && order) {
    const od = order.data as Data;
    head = <>
      <p>来源订单 {od.code + ' · ' + od.title}</p>
      {text('实际交付记账日期', 'posting_date', 'date')}
      {text('约定付款到期日', 'due_date', 'date')}
      {text('签收或验收凭据编号', 'delivery_reference', 'text', { maxLength: '120' })}
      {select('增加订单明细', 'order_line', (od.lines as Data[]).map((x) => ({ id: x.id, label: x.item_name + ' · 订单数量 ' + x.quantity + ' ' + x.unit })), { required: false })}
      <button type="button" onClick={() => run(() => {
        const source = (od.lines as Data[]).find((x) => x.id === v.order_line);
        if (!source) throw Error('请选择订单明细。');
        setLines((all) => [...all, makeLine({ ...source, id: newId(), order_line_id: source.id, quantity: '0' })]);
      })}>加入本次交付</button>
    </>;
  } else if (kind === 'sale_invoice' || kind === 'sale_return') {
    head = <>
      {text('记账日期', 'posting_date', 'date')}
      {kind === 'sale_invoice' ? <>
        {text('已开具发票或结算单号', 'invoice_number', 'text', { maxLength: '100' })}
        {text('开具日期', 'invoice_date', 'date')}
        <p>登记已开具单据并核对交付，不再次确认收入，不向税务系统开票。</p>
      </> : <>
        {text('退货或服务终止凭据编号', 'return_reference', 'text', { maxLength: '120' })}
        {text('红字或抵减凭据编号（已开票时必填）', 'credit_reference', 'text', { maxLength: '120' }, false)}
        <label className="check-row"><input type="checkbox" name="confirmed_return" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />实物已验收入库，或服务终止已由双方核对</label>
      </>}
      {select('增加交付来源', 'delivery_source', sourceOptions(deliveries), { required: false })}
      <button type="button" onClick={() => run(() => addDelivery(v.delivery_source), '交付来源暂时无法读取，请稍后重试。')}>读取可办明细</button>
    </>;
  } else if (kind === 'sale_collection') {
    head = <>
      {select('资金方向', 'direction', [{ id: 'receipt', label: '客户收款' }, { id: 'refund', label: '客户退款' }], { value: direction, onChange: changeDirection })}
      {text('实际资金记账日期', 'posting_date', 'date')}
      {select('实际资金银行科目', 'bank_account', banks)}
      {text('更正的原收退款单编号（可选）', 'correction_code', 'text', { maxLength: '50' }, false)}
    </>;
  }

  return (
    <form id="sales-document" aria-label={kindLabel} onSubmit={submit}>
      {(error || loadError) && <div className="react-error" role="alert"><p>{error || loadError}</p></div>}
      <div className="business-form-grid">
        {head}
        {SEARCHABLE.includes(kind) && <>
          {text('按客户或编号查找来源', 'source_query', 'text', { maxLength: '160' }, false)}
          <button type="button" onClick={findSource}>查找并加入可选来源</button>
          <p id="sales-source-result" className="muted">{sourceNote}</p>
        </>}
        <div id="sales-lines">
          {lines.map((line, i) => (
            <fieldset key={line.id} className="business-line" data-sales-line={line.id} aria-label={'业务明细 ' + (i + 1)}>
              <legend>业务明细</legend>
              <div className="business-form-grid">{lineBody(line)}</div>
              <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== line.id))}>移除此明细</button>
            </fieldset>
          ))}
        </div>
        {['sale_order', 'sale_quotation', 'sale_collection'].includes(kind) && <button type="button" onClick={() => setLines((all) => [...all, makeLine({})])}>增加明细</button>}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <p>保存草稿后补充本次原件，再提交审批。交付、开票、退回和资金登记须保留相应签收、验收、票据或银行依据。</p>
        <button type="submit" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
