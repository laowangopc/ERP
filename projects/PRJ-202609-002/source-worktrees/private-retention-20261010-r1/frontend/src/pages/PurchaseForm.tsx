import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';

/**
 * 业务办理 · 采购链 (replaces the requisition / quotation / award / order / receipt branches of
 * web/office_business_forms.js): 采购需求、供应商报价、报价中标生成订单、采购订单、收货登记.
 * Same fields, defaults, wording and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Page<T> { items: T[]; next?: string | null }
interface Named { id: string; data: { code: string; name: string } }
interface Master { id: string; code: string; name: string }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
/** One 业务明细: its source facts and the values being edited. */
interface Line { id: string; src: Data; v: Record<string, string> }

export type PurchaseKind = 'requisition' | 'order' | 'quotation' | 'award' | 'receipt';

const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
/** Decimal with up to six places as an integer of millionths (classic `dec`). */
export function dec(value: unknown): bigint | null {
  const text = s(value);
  if (!/^-?\d+(?:\.\d{1,6})?$/.test(text)) return null;
  const neg = text.startsWith('-');
  const [a, b = ''] = text.replace(/^-/, '').split('.');
  const n = BigInt(a) * 1000000n + BigInt(b.padEnd(6, '0'));
  return neg ? -n : n;
}
const positive = (value: unknown) => { const n = dec(value); return n !== null && n > 0n; };
/** Millionths back to a six-place decimal (classic `decimalQuantity`). */
const quantityText = (n: bigint) => (n < 0n ? '-' : '') + (n < 0n ? -n : n) / 1000000n + '.' + String((n < 0n ? -n : n) % 1000000n).padStart(6, '0');
const catalog = (rows: Named[]): Option[] => rows.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.name }));
const sourceOptions = (rows: BusinessRecord[]): Option[] => rows.map((r) => {
  const d = r.data as Data;
  return { id: r.id, label: d.code + ' · ' + (d.title || d.invoice_number || d.delivery_reference || '') };
});
/** Requisition lines become quotation lines priced afresh. */
const fromRequisition = (lines: Data[]) => lines.map((x) => ({ ...x, id: newId(), requisition_line_id: x.id, unit_price: '' }));

function lineValues(kind: PurchaseKind, line: Data): Record<string, string> {
  if (kind === 'requisition' || kind === 'order') {
    return { item_id: s(line.item_id), warehouse_id: s(line.warehouse_id), quantity: s(line.quantity) || '1',
      unit_price: s(line.unit_price) || (kind === 'requisition' ? '0' : ''), tax_rate: s(line.tax_rate) || '0' };
  }
  if (kind === 'quotation') return { quantity: s(line.quantity) || '0', unit_price: s(line.unit_price), tax_rate: s(line.tax_rate) || '0' };
  if (kind === 'award') return { quantity: s(line.quantity) || '0' };
  return { quantity: s(line.remaining) || '0' };
}

export interface PurchaseFormProps {
  base?: string;
  kind: PurchaseKind;
  /** The draft being edited, or the quotation being awarded. */
  row?: BusinessRecord | null;
  /** The approved order a receipt starts from. */
  order?: BusinessRecord | null;
  /** The approved requisition a quotation starts from. */
  requisition?: BusinessRecord | null;
  items: Named[];
  warehouses: Named[];
  masters: Record<RefKey, Master[]>;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function PurchaseForm({ base = BUSINESS_CORE, kind, row = null, order: seedOrder = null, requisition: seedRequisition = null,
  items, warehouses, masters, kindLabel, onSaved }: PurchaseFormProps) {
  const d: Data = row?.data || {};
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [order, setOrder] = useState<BusinessRecord | null>(null);
  const [requisitions, setRequisitions] = useState<BusinessRecord[]>([]);
  const [requisitionId, setRequisitionId] = useState<string>(d.requisition_id || seedRequisition?.id || '');
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => {
    const refs: Data = d.references || {};
    const orderDate = s((seedOrder?.data as Data | undefined)?.order_date);
    return {
      title: s(d.title), note: s(d.note), order_date: kind === 'award' ? today() : s(d.order_date) || today(),
      expected_date: kind === 'award' ? today() : s(d.expected_date) || today(), requested_date: s(d.requested_date) || today(), needed_date: s(d.needed_date) || today(),
      supplier_id: s(refs.supplier?.id), quoted_date: s(d.quoted_date) || today(), valid_until: s(d.valid_until) || today(), reference: s(d.reference),
      posting_date: orderDate > today() ? orderDate : today(), delivery_reference: '', requisition_source: '', source_query: '', reason: '',
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, s(refs[k]?.id || (typeof refs[k] === 'string' ? refs[k] : ''))])),
    };
  });
  const [sourceNote, setSourceNote] = useState('');
  const [key] = useState(newId);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLineValue = (id: string, name: string, value: string) => setLines((all) => all.map((x) => (x.id === id ? { ...x, v: { ...x.v, [name]: value } } : x)));
  const makeLine = (src: Data): Line => ({ id: src.id || newId(), src, v: lineValues(kind, src) });
  const loadRequisitions = async (q = '') => (await request<Page<BusinessRecord>>(base + '/documents/requisition?'
    + new URLSearchParams({ status: 'approved', limit: '100', q }))).items;

  useEffect(() => {
    let live = true;
    (async () => {
      let initial: Data[] = [];
      if (kind === 'requisition' || kind === 'order') initial = d.lines || [{}];
      if (kind === 'quotation') {
        const found = await loadRequisitions();
        if (!live) return;
        setRequisitions(found);
        initial = !row && seedRequisition ? fromRequisition((seedRequisition.data as Data).lines || []) : d.lines || [];
      }
      if (kind === 'award') initial = d.lines || [];
      if (kind === 'receipt') {
        if (!seedOrder) throw Error('请从已批准的订单登记收货。');
        const detail = await request<{ record: BusinessRecord; received: Record<string, string> }>(base + '/record/' + encodeURIComponent(seedOrder.id));
        if (!live) return;
        setOrder(detail.record);
        initial = ((seedOrder.data as Data).lines as Data[]).map((x) => ({ ...x, id: newId(), order_line_id: x.id,
          remaining: quantityText((dec(x.quantity) || 0n) - (dec(detail.received?.[x.id] || '0') || 0n)) })).filter((x) => positive(x.remaining));
      }
      setLines(initial.map(makeLine));
      setLoaded(true);
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可选来源暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选来源…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const addRequisition = () => run(async () => {
    const id = v.requisition_source;
    if (!id) throw Error('请选择采购需求。');
    const result = await request<{ record: BusinessRecord }>(base + '/record/' + encodeURIComponent(id));
    setRequisitionId(id);
    setLines(fromRequisition((result.record.data as Data).lines || []).map(makeLine));
  }, '采购需求暂时无法读取，请稍后重试。');
  const findSource = () => run(async () => {
    const rows = await loadRequisitions(v.source_query);
    setRequisitions((list) => { const map = new Map(list.map((x) => [x.id, x])); rows.forEach((x) => map.set(x.id, x)); return [...map.values()]; });
    setSourceNote('找到 ' + rows.length + ' 份来源；可在来源选择框中选择。');
  }, '暂时无法查找，请稍后重试。');

  const fields = (): Data => {
    const references = () => Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null]));
    const out = lines.map(({ id, src, v: x }) => {
      if (kind === 'requisition' || kind === 'order') return { id, item_id: x.item_id, warehouse_id: x.warehouse_id, quantity: x.quantity, unit_price: x.unit_price, tax_rate: x.tax_rate };
      if (kind === 'quotation') return { id, requisition_line_id: src.requisition_line_id, quantity: x.quantity, unit_price: x.unit_price, tax_rate: x.tax_rate };
      if (kind === 'award') return { id, quantity: x.quantity };
      return { id, order_line_id: src.order_line_id, quantity: x.quantity };
    }).filter((x) => kind !== 'receipt' || positive(x.quantity));
    switch (kind) {
      case 'order': return { title: v.title, order_date: v.order_date, expected_date: v.expected_date, references: references(), note: v.note, lines: out };
      case 'requisition': return { title: v.title, requested_date: v.requested_date, needed_date: v.needed_date, references: references(), note: v.note, lines: out };
      case 'quotation': return { requisition_id: requisitionId || null, supplier_id: v.supplier_id, quoted_date: v.quoted_date, valid_until: v.valid_until, reference: v.reference, lines: out };
      case 'award': return { order_date: v.order_date, expected_date: v.expected_date, lines: out };
      default: return { order_id: order!.id, posting_date: v.posting_date, delivery_reference: v.delivery_reference, lines: out };
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const path = kind === 'award' ? '/record/quotation/' + encodeURIComponent(row!.id) + '/actions/award'
        : row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: fields() } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], required = true) => (
    <label key={name}>{label}<select name={name} required={required} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const note = (label: string) => <label>{label}<textarea name="note" maxLength={1000} value={v.note} onChange={(e) => set('note', e.target.value)} /></label>;
  const refFields = (supplierRequired: boolean) => REFS.map(([k, label]) => select(label, 'ref_' + k,
    (masters[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), k === 'supplier' && supplierRequired));

  const lineSelect = (line: Line, label: string, name: string, list: Option[]) => (
    <label key={name}>{label}<select name={name} required value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const lineNumber = (line: Line, label: string, name: string) => (
    <label key={name}>{label}<input name={name} type="number" required min="0" step="0.000001" value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)} /></label>
  );
  const lineBody = (line: Line): ReactNode => {
    const src = line.src;
    if (kind === 'requisition' || kind === 'order') {
      return <>
        {lineSelect(line, '品目', 'item_id', catalog(items))}
        {lineSelect(line, '收货仓库', 'warehouse_id', catalog(warehouses))}
        {lineNumber(line, '采购数量', 'quantity')}
        {lineNumber(line, kind === 'requisition' ? '预算未税单价（元，可填零）' : '未税单价（元）', 'unit_price')}
        {lineNumber(line, '税额比例（%）', 'tax_rate')}
      </>;
    }
    if (kind === 'quotation') {
      return <>
        <p>{src.item_name}</p>
        {lineNumber(line, '报价数量', 'quantity')}
        {lineNumber(line, '报价未税单价（元）', 'unit_price')}
        {lineNumber(line, '税额比例（%）', 'tax_rate')}
      </>;
    }
    if (kind === 'award') return <><p>{src.item_name} · 报价单价 {src.unit_price} 元</p>{lineNumber(line, '本次下单数量', 'quantity')}</>;
    return <><p>{src.item_name} · 订单计划数量 {src.quantity} {src.unit || ''}</p>{lineNumber(line, '本次实收数量', 'quantity')}</>;
  };

  let head: ReactNode = null;
  if (kind === 'requisition') {
    head = <>
      {text('需求名称', 'title', 'text', { maxLength: '120' })}
      {text('申请日期', 'requested_date', 'date')}
      {text('需要日期', 'needed_date', 'date')}
      <fieldset><legend>需求归属</legend>{refFields(false)}</fieldset>
      {note('需求说明')}
    </>;
  } else if (kind === 'order') {
    head = <>
      {text('采购名称', 'title', 'text', { maxLength: '120' })}
      {text('订单日期', 'order_date', 'date')}
      {text('计划到货日期', 'expected_date', 'date')}
      <fieldset><legend>归属与供应商</legend>{refFields(true)}</fieldset>
      {note('采购说明')}
    </>;
  } else if (kind === 'quotation') {
    const fixed = Boolean(d.requisition_id || seedRequisition);
    head = <>
      {fixed ? <p>来源需求：{d.requisition_code || (seedRequisition?.data as Data | undefined)?.code}</p> : <>
        {select('采购需求', 'requisition_source', sourceOptions(requisitions), false)}
        <button type="button" onClick={addRequisition}>加入需求明细</button>
      </>}
      {select('报价供应商', 'supplier_id', (masters.supplier || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })))}
      {text('报价日期', 'quoted_date', 'date')}
      {text('有效截止日期', 'valid_until', 'date')}
      {text('供应商报价凭据编号', 'reference', 'text', { maxLength: '120' })}
      {!fixed && <>
        {text('查找更多来源单据', 'source_query', 'text', { maxLength: '160' }, false)}
        <button type="button" onClick={findSource}>按编号或名称查找来源</button>
        <p id="purchase-source-result" className="muted">{sourceNote}</p>
      </>}
    </>;
  } else if (kind === 'award') {
    head = <>
      <p>来源报价：{d.code} · 已选供应商 {d.references?.supplier?.name}</p>
      <p>累计下单数量不能超过原需求；保存后仍须提交订单审批。</p>
      {text('订单日期', 'order_date', 'date')}
      {text('计划到货日期', 'expected_date', 'date')}
    </>;
  } else if (order) {
    const od = (seedOrder?.data || order.data) as Data;
    head = <>
      <p>来源订单：{od.code} · {od.title}</p>
      {text('收货记账日期', 'posting_date', 'date')}
      {text('送货单或验收凭据编号', 'delivery_reference', 'text', { maxLength: '120' })}
    </>;
  }

  return (
    <form id="purchase-document" aria-label={kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {head}
        <div id="purchase-lines">
          {lines.map((line, i) => (
            <fieldset key={line.id} className="business-line" data-line-id={line.id} aria-label={'业务明细 ' + (i + 1)}>
              <legend>业务明细</legend>
              <div className="business-form-grid">{lineBody(line)}</div>
              <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== line.id))}>移除此明细</button>
            </fieldset>
          ))}
        </div>
        {(kind === 'requisition' || kind === 'order') && <button type="button" onClick={() => setLines((all) => [...all, makeLine({})])}>增加明细</button>}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
