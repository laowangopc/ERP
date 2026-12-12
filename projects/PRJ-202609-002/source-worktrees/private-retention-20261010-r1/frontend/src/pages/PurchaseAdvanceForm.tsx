import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';

/**
 * 业务办理 · 采购预付与退回 / 采购预付核销 (replaces web/office_purchase_advance_forms.js).
 * Same steps, fields, wording and command as the classic dialog: choose the order (to pay) or the
 * registered advance (to refund or clear), read it with its current balance, then fill the amount.
 */
interface Page<T> { items: T[]; next?: string | null }
/** GET /record/{order} for a payment. */
interface OrderSource { record: BusinessRecord; purchase_cash_position: { used_and_reserved: string; available: string } }
interface Bill { id: string; version: number; code: string; invoice_number: string; available: string }
interface Application { id: string; code: string; bill_code: string; refundable: string }
/** GET /purchase-advances/{id}/basis. */
interface Basis {
  record: BusinessRecord; order: { id: string; version: number; code: string };
  bills: Bill[]; applications?: Application[]; more_bills?: boolean;
  position: { unused: string }; available_position: { unused: string };
}
interface Account { data: { code: string; name: string; purpose?: string } }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Part = { id: string; application_id: string; amount: string };
type Direction = 'pay' | 'refund' | 'apply';
type Option = { id: string; label: string };

export type PurchaseAdvanceKind = 'purchase_advance' | 'purchase_advance_apply';

const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const cents = (value: string) => (/^\d+(?:\.\d{1,2})?$/.test(value) ? BigInt(value.split('.')[0]) * 100n + BigInt((value.split('.')[1] || '').padEnd(2, '0')) : null);
const yuan = (n: bigint) => (n < 0n ? '-' : '') + (n < 0n ? -n : n) / 100n + '.' + String((n < 0n ? -n : n) % 100n).padStart(2, '0');
const catalog = (rows: BusinessRecord[]): Option[] => rows.map((r) => ({ id: r.id, label: r.data.code + ' · ' + r.data.title }));
const billLabel = (x: Bill) => x.code + ' · ' + x.invoice_number + ' · 本订单可核销 ' + money(x.available) + ' 元';
const PICK_NOTE = '请选择来源后读取并核对原单。';
function merge<T extends { id: string }>(list: T[], found: T[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}

export interface PurchaseAdvanceFormProps {
  base?: string;
  kind: PurchaseAdvanceKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** Where the form was started from (order, advance or bill detail). */
  orderId?: string | null;
  advanceId?: string | null;
  direction?: 'pay' | 'refund' | null;
  billId?: string | null;
  billCode?: string | null;
  accounts: Account[];
  /** The book's default bank account code. */
  defaultBank?: string;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function PurchaseAdvanceForm({ base = BUSINESS_CORE, kind, row = null, orderId = null, advanceId = null, direction = null, billId = null, billCode = null,
  accounts, defaultBank = '', kindLabel, onSaved }: PurchaseAdvanceFormProps) {
  const applying = kind === 'purchase_advance_apply';
  const d: Data = row?.data || {};
  const wantedBill: string = d.bill_id || billId || '';
  const wantedBillCode: string = d.bill_code || billCode || '';
  const [dir, setDir] = useState<Direction>(applying ? 'apply' : d.direction || direction || 'pay');
  const [loaded, setLoaded] = useState(false);
  const [orders, setOrders] = useState<BusinessRecord[]>([]);
  const [advances, setAdvances] = useState<BusinessRecord[]>([]);
  const [correction, setCorrection] = useState<BusinessRecord | null>(null);
  const [order, setOrder] = useState<OrderSource | null>(null);
  const [basis, setBasis] = useState<Basis | null>(null);
  const [parts, setParts] = useState<Part[]>([]);
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => ({
    order_id: d.order_id || orderId || '', advance_id: d.advance_id || advanceId || '', bill_id: wantedBill,
    amount: d.total || '', posting_date: d.posting_date || today(), bank_account: d.bank_account || defaultBank, correction_code: '',
  }));
  const [notes, setNotes] = useState({ source: PICK_NOTE, find: '' });
  const [search, setSearch] = useState(() => ({ q: '', kind: dir === 'pay' ? 'order' : dir === 'apply' ? 'bill' : 'advance' }));
  const [reason, setReason] = useState('');
  const [key] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  // Only the latest read, for the current direction, may change the form.
  const ticket = useRef(0);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setPart = (id: string, patch: Partial<Part>) => setParts((all) => all.map((p) => (p.id === id ? { ...p, ...patch } : p)));

  const read = async (direction: Direction, id: string) => {
    if (!id) throw Error('请先选择原订单或已登记的原预付款。');
    const t = ++ticket.current;
    setOrder(null); setBasis(null);
    setNotes((n) => ({ ...n, source: '正在读取原单和可用余额…' }));
    if (direction === 'pay') {
      const result = await request<OrderSource>(base + '/record/' + encodeURIComponent(id));
      if (t !== ticket.current) return;
      const r = result.record;
      if (r.kind !== 'erp_business_order' || r.data.status !== 'approved') throw Error('请选择已审批且仍执行的原订单。');
      setOrder(result);
      setOrders((list) => (list.some((x) => x.id === id) ? list : [...list, r]));
      const data = r.data as Data;
      setNotes((n) => ({ ...n, source: data.code + ' · ' + data.references.supplier.name + ' · 核准订单合计 ' + money(data.totals.total) + ' 元 · 已登记及待办理 '
        + money(result.purchase_cash_position.used_and_reserved) + ' 元 · 当前可申请预付 ' + money(result.purchase_cash_position.available) + ' 元。' }));
      return;
    }
    const result = await request<Basis>(base + '/purchase-advances/' + encodeURIComponent(id) + '/basis');
    if (t !== ticket.current) return;
    if (direction === 'apply' && wantedBill && wantedBillCode && !result.bills.some((x) => x.id === wantedBill)) {
      const more = await request<Basis>(base + '/purchase-advances/' + encodeURIComponent(id) + '/basis?' + new URLSearchParams({ q: wantedBillCode, limit: '100' }));
      if (t !== ticket.current) return;
      result.bills = merge(result.bills, more.bills.filter((x) => !result.bills.some((b) => b.id === x.id)));
    }
    setBasis(result);
    setAdvances((list) => (list.some((x) => x.id === id) ? list : [...list, result.record]));
    setNotes((n) => ({ ...n, source: result.record.data.code + ' · 原订单 ' + result.order.code + ' · 账面未用 ' + money(result.position.unused) + ' 元 · 扣除其他待办后可用 '
      + money(result.available_position.unused) + ' 元。' + (result.more_bills ? '还有更多发票，可按编号查找。' : '') }));
    if (!applying && !row) set('bank_account', String(result.record.data.bank_account || ''));
    if (direction === 'apply') set('bill_id', wantedBill);
    if (direction === 'refund') setParts(((d.applications || []) as Data[]).map((x) => ({ id: x.id || newId(), application_id: x.application_id || '', amount: x.amount || '' })));
  };

  useEffect(() => {
    let live = true;
    (async () => {
      const [o, a, c] = await Promise.all([
        request<Page<BusinessRecord>>(base + '/documents/order?status=approved&limit=100'),
        request<Page<BusinessRecord>>(base + '/documents/purchase_advance?status=posted&limit=100'),
        d.correction_of ? request<{ record: BusinessRecord }>(base + '/record/' + encodeURIComponent(d.correction_of)) : Promise.resolve(null),
      ]);
      if (!live) return;
      setOrders(o.items); setAdvances(a.items.filter((x) => x.data.direction === 'pay'));
      if (c) { setCorrection(c.record); set('correction_code', String(c.record.data.code || '')); }
      setLoaded(true);
      const id = dir === 'pay' ? v.order_id : v.advance_id;
      if (id) await read(dir, id).catch((err) => { if (live) setError(formMessage(err, '原单暂时无法读取，请稍后重试。')); });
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
  const changeDirection = (next: Direction) => {
    ticket.current++;
    setDir(next); setOrder(null); setBasis(null);
    if (next !== 'refund') setParts([]);
    setNotes((n) => ({ ...n, source: PICK_NOTE }));
  };
  /** Keeps a seeded source selectable until it has been read. */
  const withPending = (list: Option[], id: string) => (id && !list.some((x) => x.id === id) ? [...list, { id, label: '读取指定原单' }] : list);

  let refundNote = '';
  if (dir === 'refund' && basis) {
    const total = cents(v.amount);
    const values = parts.map((p) => cents(p.amount));
    const sum = values.reduce<bigint>((acc, x) => acc + (x ?? 0n), 0n);
    refundNote = total === null || values.some((x) => x === null) ? '请填写本次退款总额和各项金额，最多两位小数。'
      : '原核销款退回 ' + yuan(sum) + ' 元 · 原未用预付款退回 ' + yuan(total - sum) + ' 元。';
  }

  const find = () => run(async () => {
    const q = search.q.trim();
    if (!q) throw Error('请填写原单或发票编号。');
    if (search.kind === 'bill') {
      if (!basis) throw Error('请先读取原预付款。');
      const t = ticket.current;
      const result = await request<Basis>(base + '/purchase-advances/' + encodeURIComponent(basis.record.id) + '/basis?' + new URLSearchParams({ q, limit: '100' }));
      if (t !== ticket.current) return;
      setBasis((b) => (b ? { ...b, bills: merge(b.bills, result.bills) } : b));
      setNotes((n) => ({ ...n, find: '找到 ' + result.bills.length + ' 份本订单可核销发票。' + (result.more_bills ? '还有更多，请缩小编号范围。' : '') }));
      return;
    }
    const isOrder = search.kind === 'order';
    const result = await request<Page<BusinessRecord>>(base + '/documents/' + (isOrder ? 'order' : 'purchase_advance') + '?' + new URLSearchParams({ q, status: isOrder ? 'approved' : 'posted', limit: '100' }));
    if (isOrder) setOrders((list) => merge(list, result.items)); else setAdvances((list) => merge(list, result.items.filter((x) => x.data.direction === 'pay')));
    setNotes((n) => ({ ...n, find: '找到 ' + result.items.length + ' 项。' + (result.next ? '还有更多，请用完整编号缩小范围。' : '') }));
  }, '暂时无法查找，请稍后重试。');

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const source = dir === 'pay' ? order?.record : basis?.order;
      if (!source || (dir === 'pay' && order!.record.id !== v.order_id) || (dir !== 'pay' && basis?.record.id !== v.advance_id)) throw Error('请先读取当前选择的来源并核对余额。');
      let fields: Data;
      if (dir === 'apply') {
        const bill = basis!.bills.find((x) => x.id === v.bill_id);
        if (!bill) throw Error('请选择本订单可核销的发票。');
        fields = { advance_id: basis!.record.id, advance_version: basis!.record.version, bill_id: bill.id, bill_version: bill.version, posting_date: v.posting_date, amount: v.amount };
      } else {
        let correctionOf: string | null = null;
        const code = v.correction_code.trim();
        if (code) {
          if (correction?.data.code === code) correctionOf = correction.id;
          else {
            const found = await request<Page<BusinessRecord>>(base + '/documents/purchase_advance?' + new URLSearchParams({ q: code, status: 'cancelled', limit: '100' }));
            const match = found.items.find((x) => x.data.code === code && x.data.bank_reference);
            if (!match) throw Error('未找到已冲销且登记过真实资金的原采购资金单，请核对完整编号。');
            correctionOf = match.id;
          }
        }
        fields = {
          order_id: source.id, source_version: source.version, direction: dir, posting_date: v.posting_date, bank_account: v.bank_account, amount: v.amount,
          advance_id: dir === 'refund' ? basis!.record.id : null, correction_of: correctionOf,
          applications: dir === 'refund' ? parts.map((p) => ({ id: p.id, application_id: p.application_id, amount: p.amount })) : [],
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

  const select = (label: string, name: string, list: Option[], opts: { required?: boolean; hidden?: boolean } = {}) => (
    <label key={name} hidden={opts.hidden}>{label}<select name={name} required={!opts.hidden && (opts.required ?? true)} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );

  return (
    <form id="purchase-advance-form" aria-label={(row ? '修改' : '新建') + kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {!applying && <label>办理类型<select name="direction" required value={dir} onChange={(e) => changeDirection(e.target.value as Direction)}>
          <option value="">请选择</option><option value="pay">采购预付款申请</option><option value="refund">原采购预付款退回</option>
        </select></label>}
        {select('原采购订单', 'order_id', withPending(catalog(orders), dir === 'pay' ? v.order_id : ''), { hidden: dir !== 'pay' })}
        {select('原已登记采购预付款', 'advance_id', withPending(catalog(advances), dir !== 'pay' ? v.advance_id : ''), { hidden: dir === 'pay' })}
        <button type="button" onClick={() => run(() => read(dir, dir === 'pay' ? v.order_id : v.advance_id), '原单暂时无法读取，请稍后重试。')}>读取原单与当前余额</button>
        <p id="purchase-advance-source-note">{notes.source}</p>
        {applying && select('本次核销的原发票', 'bill_id', (basis?.bills || []).map((x) => ({ id: x.id, label: billLabel(x) })))}
        {text(applying ? '本次核销金额（元）' : '本次预付或退回总额（元）', 'amount', 'number', { min: '0.01', step: '0.01' })}
        {text('记账日期', 'posting_date', 'date')}
        {!applying && <>
          {select('实际资金银行科目', 'bank_account', accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })))}
          {text('更正的原采购资金单编号（可选）', 'correction_code', 'text', { maxLength: '80' }, false)}
        </>}
        <div id="purchase-advance-refund-parts" hidden={dir !== 'refund'}>
          {dir === 'refund' && parts.map((p, i) => (
            <fieldset key={p.id} data-purchase-refund={p.id} aria-label={'原已核销款退回 ' + (i + 1)}>
              <legend>原已核销款退回</legend>
              <div className="business-form-grid">
                <label>原预付款核销单<select name="application_id" required value={p.application_id} onChange={(e) => setPart(p.id, { application_id: e.target.value })}>
                  <option value="">请选择</option>
                  {(basis?.applications || []).map((x) => <option key={x.id} value={x.id}>{x.code + ' · ' + x.bill_code + ' · 当前可退 ' + money(x.refundable) + ' 元'}</option>)}
                </select></label>
                <label>本次退回核销款（元）<input name="amount" type="number" required min="0.01" step="0.01" value={p.amount} onChange={(e) => setPart(p.id, { amount: e.target.value })} /></label>
              </div>
              <button type="button" onClick={() => setParts((all) => all.filter((x) => x.id !== p.id))}>移除此分配</button>
            </fieldset>
          ))}
        </div>
        <button id="purchase-advance-add-refund" type="button" hidden={dir !== 'refund'} onClick={() => run(() => {
          if (!basis || dir !== 'refund') throw Error('请先读取原预付款，再选择已核销款。');
          setParts((all) => [...all, { id: newId(), application_id: '', amount: '' }]);
        })}>增加已核销款退回分配</button>
        <p id="purchase-advance-refund-note" aria-live="polite">{refundNote}</p>
        <label>按编号查找原单或发票<input name="query" maxLength={160} value={search.q} onChange={(e) => setSearch({ ...search, q: e.target.value })} /></label>
        <label>查找范围<select name="query_kind" required value={search.kind} onChange={(e) => setSearch({ ...search, kind: e.target.value })}>
          <option value="order">原订单</option><option value="advance">原预付款</option><option value="bill">本订单可核销发票</option>
        </select></label>
        <button type="button" onClick={find}>查找并加入可选记录</button>
        <p id="purchase-advance-find-note" aria-live="polite">{notes.find}</p>
        <label>办理原因<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>保存草稿后补充付款、抵扣或退款核对依据，再提交另一账号审批。预付款与退款由其他财务人员登记已发生的结果；核销不再产生银行付款。</p>
        <button type="submit" disabled={busy}>保存本次草稿</button>
      </div>
    </form>
  );
}
