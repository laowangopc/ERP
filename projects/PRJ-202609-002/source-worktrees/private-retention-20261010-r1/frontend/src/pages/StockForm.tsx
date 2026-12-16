import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { dec } from './PurchaseForm';

/**
 * 业务办理 · 库存 (replaces the stock_document / stock_correction / native_inventory_adjustment
 * branches of web/office_business_forms.js): 库存单、库存单更正、原生盘点形成 ERP 调整.
 * Same fields, defaults, lot choices and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Named { id: string; data: { code: string; name: string } }
interface Master { id: string; code: string; name: string }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
/** One stock lot from the business summary. */
export interface StockLot {
  lot_id: string; item_id: string; warehouse_id: string; item_name: string; warehouse_name: string;
  source_codes?: string[]; quantity: string; unit?: string;
}
/** A native inventory row whose approved count still needs an ERP adjustment. */
export interface NativeInventory {
  id: string; version: number; code: string; title: string; location?: string; unit?: string;
  count_id: string; count_on?: string; count_expected: string; counted: string; count_difference: string;
  count_status?: string; adjustment_status?: string;
}
/** One 业务明细: the values being edited. */
interface Line { id: string; v: Record<string, string> }

export type StockKind = 'stock_document' | 'stock_correction' | 'native_inventory_adjustment';

const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
const OPERATIONS: Option[] = [{ id: 'issue', label: '领用出库' }, { id: 'loss', label: '盘亏' }, { id: 'transfer', label: '仓库调拨' }, { id: 'gain', label: '盘盈' }, { id: 'opening', label: '期初库存' }];
const OUTGOING = ['issue', 'loss', 'transfer'];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
const positive = (value: unknown) => { const n = dec(value); return n !== null && n > 0n; };
/** Millionths back to a six-place decimal (classic `decimalQuantity`). */
const quantityText = (n: bigint) => (n < 0n ? '-' : '') + (n < 0n ? -n : n) / 1000000n + '.' + String((n < 0n ? -n : n) % 1000000n).padStart(6, '0');
const catalog = (rows: Named[]): Option[] => rows.map((x) => ({ id: x.id, label: x.data.code + ' · ' + x.data.name }));
const refValue = (refs: Data, k: string) => s(refs[k]?.id || (typeof refs[k] === 'string' ? refs[k] : ''));

/** The option value (lot index) of the lot a saved line moved, or '' when it is no longer listed. */
function lotIndex(lots: StockLot[], line: Data) {
  const i = lots.findIndex((l) => l.lot_id === line.lot_id && l.item_id === line.item_id && l.warehouse_id === line.warehouse_id);
  return i < 0 ? '' : String(i);
}
/** The posted stock document a correction targets: the seed, or the source a saved draft retains. */
function correctionTarget(row: BusinessRecord | null, stock: BusinessRecord | null) {
  if (stock) return { id: stock.id, version: stock.version, data: stock.data as Data };
  if (!row) return null;
  const d = row.data as Data;
  return { id: s(d.target_id), version: Number(d.target_version), data: { ...d, code: d.target_code || d.code } };
}

export interface StockFormProps {
  base?: string;
  kind: StockKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The posted stock document a correction starts from. */
  stock?: BusinessRecord | null;
  /** The native count a 盘点调整 starts from. */
  inventory?: NativeInventory | null;
  items: Named[];
  warehouses: Named[];
  masters: Record<RefKey, Master[]>;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function StockForm({ base = BUSINESS_CORE, kind, row = null, stock = null, inventory = null,
  items, warehouses, masters, kindLabel, onSaved }: StockFormProps) {
  const target = kind === 'stock_correction' ? correctionTarget(row, stock) : null;
  const source: Data = (kind === 'stock_correction' ? target?.data : row?.data) || {};
  const difference = dec(inventory?.count_difference || '0');
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [lots, setLots] = useState<StockLot[]>([]);
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => {
    const refs: Data = (kind === 'native_inventory_adjustment' ? {} : source.references) || {};
    const n = inventory;
    const matchingItem = n ? items.find((x) => x.data.code === n.code || x.data.name === n.title) : undefined;
    const matchingWarehouse = n ? warehouses.find((x) => x.data.name === n.location) : undefined;
    return {
      operation: kind === 'native_inventory_adjustment' ? (difference !== null && difference > 0n ? 'gain' : 'loss') : s(source.operation) || 'issue',
      posting_date: kind === 'native_inventory_adjustment' ? (n?.count_on && n.count_on > today() ? n.count_on : today()) : s(source.posting_date) || today(),
      item_id: matchingItem?.id || '', warehouse_id: matchingWarehouse?.id || '', lot_choice: '', lot_id: '', unit_cost: '0.00', reason: '',
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, refValue(refs, k)])),
    };
  });
  const [key] = useState(newId);
  const operation = v.operation;
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setLineValue = (id: string, name: string, value: string) => setLines((all) => all.map((x) => (x.id === id ? { ...x, v: { ...x.v, [name]: value } } : x)));
  const makeLine = (src: Data, found: StockLot[] = lots): Line => ({ id: src.id || newId(), v: {
    lot_choice: lotIndex(found, src),
    item_id: s(src.item_id), warehouse_id: s(src.warehouse_id), unit_cost: s(src.unit_cost), quantity: s(src.quantity) || '1', to_warehouse_id: s(src.to_warehouse_id),
  } });

  useEffect(() => {
    let live = true;
    (async () => {
      const d = today();
      const result = await request<{ stock?: StockLot[] }>(base + '/summary?' + new URLSearchParams({ date_from: d.slice(0, 4) + '-01-01', date_to: d }));
      if (!live) return;
      const stockLots = result?.stock || [];
      // A correction may need to select the original lot even when later movements have
      // reduced its current balance to zero; the server re-evaluates availability after
      // reversing the retained source.
      const found = kind === 'stock_correction' ? stockLots : stockLots.filter((x) => positive(x.quantity));
      setLots(found);
      if (kind === 'native_inventory_adjustment' && found.length === 1) set('lot_choice', found[0].lot_id);
      if (kind === 'stock_document') setLines(((row?.data as Data | undefined)?.lines || [{}]).map((x: Data) => makeLine(x, found)));
      if (kind === 'stock_correction') setLines((source.lines || []).map((x: Data) => makeLine(x, found)));
      setLoaded(true);
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可用库存暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可用库存…</p>;

  const references = () => Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null]));
  const lineFields = () => lines.map(({ id, v: x }) => {
    if (OUTGOING.includes(operation)) {
      const lot = x.lot_choice === '' ? undefined : lots[Number(x.lot_choice)];
      if (!lot) throw Error('请选择可用库存批次。');
      return { id, item_id: lot.item_id, warehouse_id: lot.warehouse_id, lot_id: lot.lot_id, quantity: x.quantity, ...(operation === 'transfer' ? { to_warehouse_id: x.to_warehouse_id } : {}) };
    }
    return { id, item_id: x.item_id, warehouse_id: x.warehouse_id, quantity: x.quantity, unit_cost: x.unit_cost };
  });
  const fields = (): Data => {
    if (kind === 'stock_document') return { posting_date: v.posting_date, operation, references: references(), lines: lineFields() };
    if (kind === 'stock_correction') return { stock_id: target!.id, stock_version: target!.version, posting_date: v.posting_date, operation, references: references(), lines: lineFields() };
    const n = inventory;
    if (!n || difference === null || difference === 0n) throw Error('当前盘点没有可办理的数量差异。');
    let line: Data = { id: 'native-count-adjustment', item_id: v.item_id, warehouse_id: v.warehouse_id, quantity: quantityText(difference < 0n ? -difference : difference) };
    line = operation === 'loss' ? { ...line, lot_id: v.lot_choice } : { ...line, lot_id: v.lot_id, unit_cost: v.unit_cost };
    return { posting_date: v.posting_date, operation, references: references(),
      native_stock_source: { stock_id: n.id, stock_version: n.version, count_id: n.count_id, expected: n.count_expected, counted: n.counted, difference: n.count_difference },
      lines: [line] };
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const path = kind === 'native_inventory_adjustment' ? '/inventory-adjustments'
        : row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: fields() } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const choose = (label: string, name: string, list: Option[], value: string, onChange: (value: string) => void, required = true) => (
    <label key={name}>{label}<select name={name} required={required} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const select = (label: string, name: string, list: Option[], required = true) => choose(label, name, list, v[name] ?? '', (value) => set(name, value), required);
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}) => (
    <label key={name}>{label}<input name={name} type={type} required {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const refFields = () => REFS.map(([k, label]) => select(label, 'ref_' + k, (masters[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), false));
  const lineSelect = (line: Line, label: string, name: string, list: Option[]) => choose(label, name, list, line.v[name] ?? '', (value) => setLineValue(line.id, name, value));
  const lineNumber = (line: Line, label: string, name: string) => (
    <label key={name}>{label}<input name={name} type="number" required min="0" step="0.000001" value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)} /></label>
  );
  const lineBody = (line: Line): ReactNode => <>
    {OUTGOING.includes(operation)
      ? lineSelect(line, '可用库存批次', 'lot_choice', lots.map((x, i) => ({ id: String(i), label: x.item_name + ' · ' + x.warehouse_name + ' · ' + (x.source_codes || []).join('、') + ' · ' + x.quantity + ' ' + (x.unit || '') })))
      : <>
        {lineSelect(line, '品目', 'item_id', catalog(items))}
        {lineSelect(line, '入库仓库', 'warehouse_id', catalog(warehouses))}
        {lineNumber(line, '单位账面成本（元，可填零）', 'unit_cost')}
      </>}
    {lineNumber(line, '办理数量', 'quantity')}
    {operation === 'transfer' && lineSelect(line, '调入仓库', 'to_warehouse_id', catalog(warehouses))}
  </>;

  let head: ReactNode;
  if (kind === 'native_inventory_adjustment') {
    const n = inventory!;
    head = <>
      <p>原生盘点：{n.code} · {n.title} · {n.count_on || '—'} · 盘点 {n.count_expected} / {n.counted} {n.unit}，差异 {n.count_difference} {n.unit}</p>
      {text('调整记账日期', 'posting_date', 'date')}
      {select('ERP品目', 'item_id', catalog(items))}
      {select('ERP仓库', 'warehouse_id', catalog(warehouses))}
      {operation === 'loss'
        ? select('对应库存批次', 'lot_choice', lots.map((x) => ({ id: x.lot_id, label: x.item_name + ' · ' + x.warehouse_name + ' · ' + x.lot_id + ' · ' + x.quantity + ' ' + (x.unit || '') })))
        : text('对应库存批次', 'lot_id', 'text', { maxLength: '160' })}
      {operation === 'gain' && text('盘盈单位成本（元）', 'unit_cost', 'number', { min: '0', step: '0.000001' })}
      <fieldset><legend>业务归属</legend>{refFields()}</fieldset>
      <p>请核对 ERP 品目、仓库、批次和成本。保存后会保留盘点来源并生成库存调整草稿，继续按库存审批流程提交和记账。</p>
    </>;
  } else if (kind === 'stock_document') {
    head = <>
      {choose('办理类型', 'operation', OPERATIONS, operation, (value) => { set('operation', value); setLines([makeLine({})]); })}
      {text('记账日期', 'posting_date', 'date')}
      <fieldset><legend>业务归属</legend>{refFields()}</fieldset>
    </>;
  } else {
    head = <>
      <p>原库存单：{source.code} · {OPERATIONS.find((x) => x.id === operation)?.label || '库存办理'}</p>
      {text('更正记账日期', 'posting_date', 'date')}
      <fieldset><legend>业务归属</legend>{refFields()}</fieldset>
      <p className="small muted">原库存流水和原凭证会保留；审批通过后按本次新明细生成替换库存单。</p>
    </>;
  }

  return (
    <form id="stock-document" aria-label={kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {head}
        {kind !== 'native_inventory_adjustment' && <>
          <div id="stock-lines">
            {lines.map((line, i) => (
              <fieldset key={line.id} className="business-line" data-line-id={line.id} aria-label={'业务明细 ' + (i + 1)}>
                <legend>业务明细</legend>
                <div className="business-form-grid">{lineBody(line)}</div>
                <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== line.id))}>移除此明细</button>
              </fieldset>
            ))}
          </div>
          <button type="button" onClick={() => setLines((all) => [...all, makeLine({})])}>增加明细</button>
        </>}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
