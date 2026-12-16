import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { dec } from './PurchaseForm';

/**
 * 业务办理 · 应付链 (replaces the bill / bill_correction / payment / return branches of
 * web/office_business_forms.js): 应付发票、应付发票更正、付款与退款、采购退货.
 * Same fields, defaults, source reads and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Page<T> { items: T[]; next?: string | null }
interface Supplier { id: string; code: string; name: string; status?: string; supplier_profile?: { payment_term_days?: number | string } }
interface Account { data: { code: string; name: string; purpose?: string } }
type Option = { id: string; label: string };
/** A supplier payment an allocation may refund. */
interface RefundSource { id: string; code: string; posting_date: string; unrefunded: string }
/** One 业务明细: its source facts, the values being edited and, for refunds, the original payments found. */
interface Line { id: string; src: Data; v: Record<string, string>; refunds?: RefundSource[]; refundNote?: string }

export type PayableKind = 'bill' | 'bill_correction' | 'payment' | 'return';

const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
const positive = (value: unknown) => { const n = dec(value); return n !== null && n > 0n; };
const cents = (value: unknown) => { const n = dec(value); return n === null ? 0n : n / 10000n; };
const money = (n: bigint) => (n < 0n ? '-' : '') + (n < 0n ? -n : n) / 100n + '.' + String((n < 0n ? -n : n) % 100n).padStart(2, '0');
/** What is still payable on a bill (pay) or owed back by the supplier (refund). */
export function billBalance(bill: BusinessRecord, direction: string) {
  const d = bill.data as Data;
  const balance = cents(d.totals?.total) - cents(d.paid_total) - cents(d.credit_total) - cents(d.settlement_total || '0');
  return money(direction === 'refund' ? (balance < 0n ? -balance : 0n) : (balance > 0n ? balance : 0n));
}
function addDays(value: string, days: number) {
  const date = new Date(value + 'T00:00:00Z');
  if (Number.isNaN(date.getTime())) return value;
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}
const sourceOptions = (rows: BusinessRecord[]): Option[] => rows.map((r) => {
  const d = r.data as Data;
  return { id: r.id, label: d.code + ' · ' + (d.title || d.invoice_number || d.delivery_reference || '') };
});
function merge(list: BusinessRecord[], found: BusinessRecord[]) {
  const map = new Map(list.map((x) => [x.id, x]));
  found.forEach((x) => map.set(x.id, x));
  return [...map.values()];
}
function lineValues(kind: PayableKind, line: Data): Record<string, string> {
  if (kind === 'bill' || kind === 'bill_correction') {
    return { quantity: s(line.quantity || line.available_quantity) || '0', unit_price: s(line.unit_price), tax_rate: s(line.tax_rate) || '0' };
  }
  if (kind === 'return') return { quantity: s(line.quantity) || '0' };
  return { bill_id: s(line.bill_id), amount: s(line.amount) || '0.00', refund_of: s(line.refund_of), refund_query: '' };
}

export interface PayableFormProps {
  base?: string;
  kind: PayableKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The receipt a bill or return starts from. */
  receipt?: BusinessRecord | null;
  /** The bill a payment or correction starts from. */
  bill?: BusinessRecord | null;
  direction?: string | null;
  /** Suppliers including inactive ones, with their payment terms. */
  suppliers: Supplier[];
  accounts: Account[];
  /** The book's default bank account code. */
  defaultBank?: string;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function PayableForm({ base = BUSINESS_CORE, kind, row = null, receipt: seedReceipt = null, bill: seedBill = null, direction: seedDirection = null,
  suppliers, accounts, defaultBank = '', kindLabel, onSaved }: PayableFormProps) {
  const d: Data = row?.data || {};
  const billLike = kind === 'bill' || kind === 'bill_correction';
  // A correction keeps the original bill and its version; a draft remembers them as target_id / target_version.
  const target = kind !== 'bill_correction' ? null : seedBill ? { id: seedBill.id, version: seedBill.version }
    : row ? { id: s(d.target_id) || row.id, version: Number(d.target_version ?? row.version) } : null;
  const sourceData: Data = billLike ? ((seedBill?.data as Data) || d) : d;
  const receiptDate = s((seedReceipt?.data as Data | undefined)?.posting_date);
  const postingDate = receiptDate > today() ? receiptDate : today();
  const supplierId = s(sourceData.references?.supplier?.id || (seedReceipt?.data as Data | undefined)?.references?.supplier?.id);
  const supplier = suppliers.find((x) => x.id === supplierId);
  const termDays = Number(supplier?.supplier_profile?.payment_term_days || 0);
  const invoiceDate = s(sourceData.invoice_date) || postingDate;
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [receipts, setReceipts] = useState<BusinessRecord[]>([]);
  const [bills, setBills] = useState<BusinessRecord[]>([]);
  const [lines, setLines] = useState<Line[]>([]);
  const [direction, setDirection] = useState<string>(d.direction || seedDirection || 'pay');
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => ({
    supplier_id: supplierId, invoice_number: s(sourceData.invoice_number), invoice_date: invoiceDate,
    due_date: s(sourceData.due_date) || addDays(invoiceDate, termDays),
    posting_date: billLike ? s(sourceData.posting_date) || postingDate : kind === 'return' ? s(d.posting_date) || postingDate : s(d.posting_date) || today(),
    return_reference: s(d.return_reference), bank_account: s(d.bank_account) || defaultBank, correction_code: '',
    receipt_source: '', source_query: '', reason: '',
  }));
  const [sourceNote, setSourceNote] = useState('');
  const [key] = useState(newId);
  // Only the latest refund-source read of a line, for its current bill and direction, may change it.
  const refundTickets = useRef<Record<string, number>>({});
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const patchLine = (id: string, patch: (line: Line) => Partial<Line>) => setLines((all) => all.map((x) => (x.id === id ? { ...x, ...patch(x) } : x)));
  const setLineValue = (id: string, name: string, value: string) => patchLine(id, (x) => ({ v: { ...x.v, [name]: value } }));
  const makeLine = (src: Data): Line => ({ id: src.id || newId(), src, v: lineValues(kind, src), refundNote: '请选择应付发票。' });
  const load = async (k: string, q = '') => (await request<Page<BusinessRecord>>(base + '/documents/' + k + '?' + new URLSearchParams({ status: 'posted', limit: '100', q }))).items;

  const loadRefunds = async (lineId: string, billId: string, query = '', selected = '') => {
    const t = (refundTickets.current[lineId] = (refundTickets.current[lineId] || 0) + 1);
    if (!billId) { patchLine(lineId, () => ({ refunds: [], refundNote: '请选择应付发票。' })); return; }
    patchLine(lineId, () => ({ refunds: [], refundNote: '正在读取原付款…' }));
    try {
      const result = await request<{ items: RefundSource[] }>(base + '/supplier-refund-sources/' + encodeURIComponent(billId) + '?' + new URLSearchParams({ q: query }));
      if (refundTickets.current[lineId] !== t) return;
      patchLine(lineId, (x) => ({ refunds: result.items, v: { ...x.v, refund_of: result.items.some((r) => r.id === selected) ? selected : '' },
        refundNote: result.items.length ? '请选择实际退款所对应的付款单。' : '没有可选原付款。请核对单号，或从原预付款办理退回。' }));
    } catch (err) {
      if (refundTickets.current[lineId] === t) { patchLine(lineId, () => ({ refundNote: '原付款未能读取，请重新查找。' })); throw err; }
    }
  };

  const addReceipt = async (id: string, postingOn: string) => {
    if (!id) throw Error('请选择收货来源。');
    const basis = await request<Data>(base + '/receipt-basis/' + encodeURIComponent(id) + '?' + new URLSearchParams({ posting_date: postingOn }));
    const rows: Data[] = billLike ? basis.billable_lines : basis.return_options;
    if (!rows.length) throw Error(billLike ? '此收货没有可开票数量。' : '此收货暂时没有可退数量，请核对库存和已退记录。');
    setLines((all) => [...all, ...rows.map((x) => makeLine({ ...x, id: newId(), receipt_code: basis.receipt.data.code, ...(kind === 'return' ? { quantity: '0' } : {}) }))]);
  };

  useEffect(() => {
    let live = true;
    (async () => {
      if (kind === 'bill_correction' && !target) throw Error('请从已记账的应付发票发起更正。');
      let initial: Data[] = [];
      if (kind === 'payment') {
        const found = await load('bill');
        if (!live) return;
        if (seedBill && !found.some((x) => x.id === seedBill.id)) found.unshift(seedBill);
        setBills(found);
        initial = d.allocations || [seedBill ? { bill_id: seedBill.id, amount: billBalance(seedBill, direction) } : {}];
      } else {
        const found = await load('receipt');
        if (!live) return;
        setReceipts(found);
        initial = billLike ? sourceData.lines || [] : d.lines || [];
      }
      const start = initial.map(makeLine);
      setLines(start);
      setLoaded(true);
      if (seedReceipt) await addReceipt(seedReceipt.id, v.posting_date);
      if (kind === 'payment' && direction === 'refund') {
        for (const line of start) if (line.v.bill_id) await loadRefunds(line.id, line.v.bill_id, '', line.v.refund_of);
      }
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可选来源暂时无法读取，请刷新重试。')); });
    return () => { live = false; refundTickets.current = {}; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError && !loaded) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选来源…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError(''); setLoadError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const findSource = () => run(async () => {
    const k = kind === 'payment' ? 'bill' : 'receipt';
    const rows = await load(k, v.source_query);
    if (k === 'bill') setBills((list) => merge(list, rows)); else setReceipts((list) => merge(list, rows));
    setSourceNote('找到 ' + rows.length + ' 份来源；可在来源选择框中选择。');
  }, '暂时无法查找，请稍后重试。');

  const changeDirection = (next: string) => {
    setDirection(next);
    setLines((all) => all.map((line) => {
      const bill = bills.find((x) => x.id === line.v.bill_id);
      return bill ? { ...line, v: { ...line.v, amount: billBalance(bill, next) } } : line;
    }));
    for (const line of lines) {
      if (next === 'refund') run(() => loadRefunds(line.id, line.v.bill_id, '', line.v.refund_of), '原付款未能读取，请重新查找。');
      else refundTickets.current[line.id] = (refundTickets.current[line.id] || 0) + 1;
    }
  };
  const changeBill = (line: Line, billId: string) => {
    const bill = bills.find((x) => x.id === billId);
    patchLine(line.id, (x) => ({ v: { ...x.v, bill_id: billId, refund_query: '', ...(bill ? { amount: billBalance(bill, direction) } : {}) } }));
    if (direction === 'refund') run(() => loadRefunds(line.id, billId), '原付款未能读取，请重新查找。');
  };

  const lineFields = () => lines.map(({ id, src, v: x }) => {
    if (billLike) return { id, receipt_id: src.receipt_id, receipt_line_id: src.receipt_line_id || src.id, quantity: x.quantity, unit_price: x.unit_price, tax_rate: x.tax_rate };
    if (kind === 'return') return { id, receipt_id: src.receipt_id, receipt_line_id: src.receipt_line_id, quantity: x.quantity, bill_id: src.bill_id || null };
    const bill = bills.find((b) => b.id === x.bill_id);
    if (!bill) throw Error('请选择应付发票。');
    const allocation: Data = { id, bill_id: bill.id, bill_version: bill.version, amount: x.amount };
    if (direction === 'refund') {
      allocation.refund_of = x.refund_of;
      if (!allocation.refund_of) throw Error('请选择退款对应的原付款单。');
    }
    return allocation;
  }).filter((x) => !['bill', 'return'].includes(kind) || positive((x as Data).quantity));

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      let data: Data;
      const invoice = { supplier_id: v.supplier_id, invoice_number: v.invoice_number, invoice_date: v.invoice_date, due_date: v.due_date, posting_date: v.posting_date };
      if (kind === 'bill') data = { ...invoice, lines: lineFields() };
      else if (kind === 'bill_correction') data = { bill_id: target!.id, bill_version: target!.version, ...invoice, lines: lineFields() };
      else if (kind === 'return') data = { posting_date: v.posting_date, return_reference: v.return_reference, lines: lineFields() };
      else {
        let correction: string | null = null;
        const code = v.correction_code.trim();
        if (code) {
          const found = (await request<Page<BusinessRecord>>(base + '/documents/payment?' + new URLSearchParams({ q: code, status: 'cancelled', limit: '100' })))
            .items.filter((x) => x.data.code === code);
          if (found.length !== 1) throw Error('未找到已冲销的原付款单，请核对编号。');
          correction = found[0].id;
        }
        data = { posting_date: v.posting_date, direction, bank_account: v.bank_account, correction_of: correction, allocations: lineFields() };
      }
      const path = row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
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
  const lineNumber = (line: Line, label: string, name: string, attrs: Record<string, string> = { min: '0', step: '0.000001' }) => (
    <label key={name}>{label}<input name={name} type="number" required {...attrs} value={line.v[name] ?? ''} onChange={(e) => setLineValue(line.id, name, e.target.value)} /></label>
  );
  const lineBody = (line: Line): ReactNode => {
    const src = line.src;
    if (billLike) {
      return <>
        <p>{src.item_name} · {src.receipt_code || '收货记录'}</p>
        {lineNumber(line, '本次开票数量', 'quantity')}
        {lineNumber(line, '发票未税单价（元）', 'unit_price')}
        {lineNumber(line, '税额比例（%）', 'tax_rate')}
      </>;
    }
    if (kind === 'return') {
      return <>
        <p>{src.item_name} · {src.bill_code || '未开票部分'} · 可选数量 {src.available_quantity || src.quantity || '0'}</p>
        {lineNumber(line, '本次退货数量', 'quantity')}
      </>;
    }
    const refund = direction === 'refund';
    return <>
      <label>应付发票<select name="bill_id" required value={line.v.bill_id} onChange={(e) => changeBill(line, e.target.value)}>
        <option value="">请选择</option>
        {sourceOptions(bills).map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
      </select></label>
      {lineNumber(line, '本次结算金额（元）', 'amount', { min: '0.01', step: '0.01' })}
      <fieldset data-refund-source hidden={!refund} disabled={!refund}>
        <legend>原付款</legend>
        <label>本次退款对应的付款单<select name="refund_of" required value={line.v.refund_of} onChange={(e) => setLineValue(line.id, 'refund_of', e.target.value)}>
          <option value="">请选择</option>
          {(line.refunds || []).map((r) => <option key={r.id} value={r.id}>{r.code + ' · ' + r.posting_date + ' · 原付款未退 ' + r.unrefunded + ' 元'}</option>)}
        </select></label>
        <label>按付款单号查找<input name="refund_query" type="search" maxLength={80} value={line.v.refund_query} onChange={(e) => setLineValue(line.id, 'refund_query', e.target.value)} /></label>
        <button type="button" onClick={() => run(() => loadRefunds(line.id, line.v.bill_id, line.v.refund_query, line.v.refund_of), '原付款未能读取，请重新查找。')}>查找原付款</button>
        <p className="small muted" role="status">{line.refundNote}</p>
      </fieldset>
    </>;
  };

  const supplierOptions = suppliers.map((x) => ({ id: x.id, label: x.code + ' · ' + x.name + (x.status !== 'active' ? '（历史资料）' : '') }));
  const addReceiptButton = (label: string) => <>
    {select(kind === 'return' ? '增加退货来源' : '增加收货来源', 'receipt_source', sourceOptions(receipts), { required: false })}
    <button type="button" onClick={() => run(() => addReceipt(v.receipt_source, v.posting_date), '收货来源暂时无法读取，请稍后重试。')}>{label}</button>
  </>;
  let head: ReactNode;
  if (billLike) {
    head = <>
      {select('原收货供应商', 'supplier_id', supplierOptions)}
      {text('发票或结算单号', 'invoice_number', 'text', { maxLength: '100' })}
      {text('开具日期', 'invoice_date', 'date')}
      {text('到期日期', 'due_date', 'date')}
      {text('记账日期', 'posting_date', 'date')}
      <p className="small muted">{supplier && termDays ? '供应商档案账期 ' + termDays + ' 天，已据此填入到期日建议；如本张发票有单独约定，可直接修改。'
        : '当前供应商未登记账期天数，请按发票或合同约定填写到期日。'}</p>
      {addReceiptButton('加入收货明细')}
    </>;
  } else if (kind === 'return') {
    head = <>
      {text('退货记账日期', 'posting_date', 'date')}
      {text('退货凭据编号', 'return_reference', 'text', { maxLength: '120' })}
      {addReceiptButton('加入可退明细')}
    </>;
  } else {
    head = <>
      {select('办理类型', 'direction', [{ id: 'pay', label: '采购付款' }, { id: 'refund', label: '供应商退款' }], { value: direction, onChange: changeDirection })}
      {text('记账日期', 'posting_date', 'date')}
      {select('银行科目', 'bank_account', accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })))}
      {text('更正的原付款单编号（可选）', 'correction_code', 'text', { maxLength: '50' }, false)}
    </>;
  }

  return (
    <form id="payable-document" aria-label={kindLabel} onSubmit={submit}>
      {(error || loadError) && <div className="react-error" role="alert"><p>{error || loadError}</p></div>}
      <div className="business-form-grid">
        {head}
        {kind !== 'bill_correction' && <>
          {text('查找更多来源单据', 'source_query', 'text', { maxLength: '160' }, false)}
          <button type="button" onClick={findSource}>按编号或名称查找来源</button>
          <p id="payable-source-result" className="muted">{sourceNote}</p>
        </>}
        <div id="payable-lines">
          {lines.map((line, i) => (
            <fieldset key={line.id} className="business-line" data-line-id={line.id} aria-label={'业务明细 ' + (i + 1)}>
              <legend>业务明细</legend>
              <div className="business-form-grid">{lineBody(line)}</div>
              <button type="button" onClick={() => setLines((all) => all.filter((x) => x.id !== line.id))}>移除此明细</button>
            </fieldset>
          ))}
        </div>
        {(kind === 'payment' || kind === 'bill_correction') && <button type="button" onClick={() => setLines((all) => [...all, makeLine({})])}>增加明细</button>}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
