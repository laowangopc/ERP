import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';

/**
 * 业务办理 · 非现金结算差额 (replaces web/office_settlement_forms.js).
 * Same steps, fields, wording and command as the classic dialog: choose a posted bill, service
 * accrual or sale delivery, read its open balance per line, then enter the documented non-cash
 * difference; the gain or loss account comes from the book's settings.
 */
type TargetKind = 'bill' | 'service_accrual' | 'sale_delivery';
const TYPES: [TargetKind, string][] = [['bill', '采购应付发票'], ['service_accrual', '实际服务履约'], ['sale_delivery', '销售交付应收']];
const REASONS: [string, string][] = [['rounding', '结算抹零'], ['agreement', '结算协议减免'], ['uncollectible', '经核准不再追收']];
interface Page<T> { items: T[]; next?: string | null }
interface BasisLine { id: string; description: string; balance: string; available_due: string; available_refund: string }
/** GET /settlement-basis/{kind}/{id}. */
interface Basis { record: BusinessRecord; lines: BasisLine[] }
interface Account { data: { code: string; name: string; purpose?: string } }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;

const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const cents = (value: string) => (/^\d+(?:\.\d{1,2})?$/.test(value) ? BigInt(value.split('.')[0]) * 100n + BigInt((value.split('.')[1] || '').padEnd(2, '0')) : null);
const yuan = (n: bigint) => (n / 100n).toString() + '.' + String(n % 100n).padStart(2, '0');
const label = (r: BusinessRecord) => r.data.code + ' · ' + (r.data.title || r.data.invoice_number || r.data.delivery_reference || '原结算单');
const PICK_NOTE = '选择原单后读取当前余额，再填写有依据的非现金差额。';
function merge(list: BusinessRecord[], found: BusinessRecord[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}

export interface SettlementAdjustmentFormProps {
  base?: string;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The posted document the adjustment was started from. */
  target?: { id: string; kind: string; code?: string } | null;
  accounts: Account[];
  /** The book's account settings (settlement_gain / settlement_loss codes). */
  bookAccounts?: Record<string, string>;
  onSaved: (record: BusinessRecord) => void;
}

export function SettlementAdjustmentForm({ base = BUSINESS_CORE, row = null, target = null, accounts, bookAccounts = {}, onSaved }: SettlementAdjustmentFormProps) {
  const d: Data = row?.data || {};
  const start = row ? { id: String(d.target_id), kind: String(d.target_kind), code: String(d.target_code || '') } : target ? { ...target, kind: target.kind.replace('erp_business_', '') } : null;
  const [kind, setKind] = useState<TargetKind>((start?.kind as TargetKind) || 'bill');
  const [sources, setSources] = useState<BusinessRecord[]>([]);
  const [targetSel, setTargetSel] = useState(start?.id || '');
  const [basis, setBasis] = useState<Basis | null>(null);
  const [amounts, setAmounts] = useState<Record<string, string>>({});
  const [lineIds, setLineIds] = useState<Record<string, string>>({});
  const [v, setV] = useState({ direction: d.direction || 'reduce_due', reason_kind: d.reason_kind || 'agreement', reference: d.reference || '', posting_date: d.posting_date || today() });
  const [confirmed, setConfirmed] = useState(false);
  const [notes, setNotes] = useState({ source: PICK_NOTE, find: '' });
  const [query, setQuery] = useState('');
  const [reason, setReason] = useState('');
  const [key] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // Only the latest read / search for the current choice may change the form.
  const tickets = useRef({ read: 0, search: 0 });
  const set = (name: keyof typeof v, value: string) => setV((all) => ({ ...all, [name]: value }));

  const clearSource = () => {
    tickets.current.read++;
    setBasis(null); setConfirmed(false); setAmounts({}); setLineIds({});
    setNotes((n) => ({ ...n, source: PICK_NOTE }));
  };
  const find = async (type: TargetKind, q: string) => {
    const t = ++tickets.current.search;
    const result = await request<Page<BusinessRecord>>(base + '/documents/' + type + '?' + new URLSearchParams({ status: 'posted', q: q.trim(), limit: '100' }));
    if (t !== tickets.current.search) return;
    setSources((list) => merge(list, result.items));
    setNotes((n) => ({ ...n, find: '找到 ' + result.items.length + ' 份原单。' + (result.next ? '还有更多，请输入完整编号缩小范围。' : '') }));
  };
  const read = async (type: TargetKind, id: string) => {
    clearSource();
    if (!id) throw Error('请先选择原结算单。');
    const t = tickets.current.read;
    setNotes((n) => ({ ...n, source: '正在读取原单、结算明细和待办占用…' }));
    const result = await request<Basis>(base + '/settlement-basis/' + type + '/' + encodeURIComponent(id));
    if (t !== tickets.current.read) return;
    const data = result.record.data as Data;
    setBasis(result);
    setSources((list) => (list.some((x) => x.id === id) ? list : [...list, result.record]));
    setNotes((n) => ({ ...n, source: data.code + ' · ' + (data.references?.supplier?.name || data.party_name || data.customer?.name || '') + ' · 以下可用金额已扣除其他待审批或待登记占用。' }));
    const old = (lineId: string) => (d.target_id === id ? ((d.lines || []) as Data[]).find((x) => x.source_line_id === lineId) : null);
    setAmounts(Object.fromEntries(result.lines.map((l) => [l.id, old(l.id)?.amount || ''])));
    setLineIds(Object.fromEntries(result.lines.map((l) => [l.id, old(l.id)?.id || newId()])));
  };

  useEffect(() => {
    let live = true;
    (async () => {
      if (start) await read(kind, start.id);
      if (live) await find(kind, '');
    })().catch((err) => { if (live) setError(formMessage(err, '原单暂时无法读取，请稍后重试。')); });
    return () => { live = false; tickets.current.read++; tickets.current.search++; };
    // The opened draft and seed do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  const run = (action: () => Promise<void>, fallback: string) => {
    setError('');
    action().catch((err) => setError(formMessage(err, fallback)));
  };

  // Direction and account notes need the read source.
  const payable = kind === 'bill' || (kind === 'service_accrual' && basis?.record.data.direction === 'payable');
  const reduce = v.direction === 'reduce_due';
  let accountNote = '';
  let directionNote = '';
  if (basis) {
    const gain = payable === reduce;
    const purpose = gain ? 'settlement_gain' : 'settlement_loss';
    const account = accounts.find((x) => x.data.code === bookAccounts[purpose] && x.data.purpose === purpose);
    accountNote = account ? '本次差额计入 ' + account.data.code + ' · ' + account.data.name + '。' : '请先由管理员按公司口径设置' + (gain ? '结算差额收入' : '结算差额费用') + '科目，再办理本次差额。';
    directionNote = (reduce ? (payable ? '对方有依据地减免本方应付款。' : '本方经核准减免应收款。') : (payable ? '本方经核准放弃向对方收取原待退回款项。' : '客户有依据地减免本方原应退客户款。'))
      + '本次不登记银行资金；实际收付款请走原收付款入口。';
  }
  const values = (basis?.lines || []).map((l) => cents(amounts[l.id] || '0'));
  const totalNote = values.some((x) => x === null) ? '金额最多填写两位小数。' : '本次非现金差额合计 ' + yuan(values.reduce<bigint>((a, x) => a + (x ?? 0n), 0n)) + ' 元。';
  const options = start && !sources.some((x) => x.id === start.id) && targetSel === start.id
    ? [...sources.map((r) => ({ id: r.id, label: label(r) })), { id: start.id, label: start.code || target?.code || '指定原单' }]
    : sources.map((r) => ({ id: r.id, label: label(r) }));

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      if (!basis || basis.record.id !== targetSel || basis.record.kind !== 'erp_business_' + kind) throw Error('请先读取当前原单并核对可用余额。');
      const lines: Data[] = [];
      for (const l of basis.lines) {
        const value = cents(amounts[l.id] || '0');
        if (value === null) throw Error('金额须为非负数，最多两位小数。');
        if (value > 0n) lines.push({ id: lineIds[l.id], source_line_id: l.id, amount: yuan(value) });
      }
      if (!lines.length) throw Error('请填写至少一项有依据的差额金额。');
      const fields = { target_kind: kind, target_id: basis.record.id, source_version: basis.record.version, direction: v.direction, reason_kind: v.reason_kind,
        reference: v.reference, posting_date: v.posting_date, confirmed_non_cash: confirmed, lines };
      const path = row ? '/record/settlement_adjustment/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/settlement_adjustment';
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '差额草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form id="settlement-form" aria-label={(row ? '修改' : '新建') + '非现金结算差额'} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>原结算单类型<select name="target_kind" required value={kind} onChange={(e) => {
          const next = e.target.value as TargetKind;
          clearSource(); setKind(next); setSources([]); setTargetSel('');
          run(() => find(next, query), '原单暂时无法查找，请稍后重试。');
        }}>
          <option value="">请选择</option>
          {TYPES.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
        </select></label>
        <label>按原单编号或名称查找<input name="query" maxLength={160} value={query} onChange={(e) => setQuery(e.target.value)} /></label>
        <button type="button" onClick={() => run(() => find(kind, query), '原单暂时无法查找，请稍后重试。')}>查找原单</button>
        <p id="settlement-find-note">{notes.find}</p>
        <label>原结算单<select name="target_id" required value={targetSel} onChange={(e) => { setTargetSel(e.target.value); clearSource(); }}>
          <option value="">请选择</option>
          {options.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
        </select></label>
        <button type="button" onClick={() => run(() => read(kind, targetSel), '原单暂时无法读取，请稍后重试。')}>读取原单与可用余额</button>
        <p id="settlement-source-note">{notes.source}</p>
        <label>差额方向<select name="direction" required value={v.direction} onChange={(e) => { set('direction', e.target.value); setConfirmed(false); }}>
          <option value="">请选择</option><option value="reduce_due">核销原未结款</option><option value="waive_refund">核销原退款余额</option>
        </select></label>
        <p id="settlement-direction-note">{directionNote}</p>
        <label>差额依据<select name="reason_kind" required value={v.reason_kind} onChange={(e) => set('reason_kind', e.target.value)}>
          <option value="">请选择</option>
          {REASONS.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
        </select></label>
        <label>结算协议或差额核对编号<input name="reference" required maxLength={120} value={v.reference} onChange={(e) => set('reference', e.target.value)} /></label>
        <label>差额记账日期<input name="posting_date" type="date" required value={v.posting_date} onChange={(e) => set('posting_date', e.target.value)} /></label>
        <p id="settlement-account-note">{accountNote}</p>
        <div id="settlement-lines">
          {basis?.lines.map((l) => (
            <fieldset key={l.id} data-settlement-line={l.id} aria-label={l.description}>
              <legend>{l.description}</legend>
              <p>未结净额 {money(l.balance)} 元 · 本方向当前可核销 <span data-room>{money(reduce ? l.available_due : l.available_refund) + ' 元'}</span></p>
              <label>本次非现金差额（元；不处理可留空）<input name="amount" type="number" min="0" step="0.01" value={amounts[l.id] ?? ''}
                onChange={(e) => setAmounts((all) => ({ ...all, [l.id]: e.target.value }))} /></label>
            </fieldset>
          ))}
        </div>
        <p id="settlement-total" aria-live="polite">{totalNote}</p>
        <p>原价、税额、实物和银行资金均沿用原记录。需要改价或改税时，请按退货或红字抵减办理。</p>
        <label><input type="checkbox" name="confirmed_non_cash" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />我已核对结算依据，确认本次为非现金差额</label>
        <label>办理说明<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>保存后补充结算依据原件，再提交另一账号审批；旧记录和历史报告继续保留。</p>
        <button type="submit" disabled={busy}>保存差额草稿</button>
      </div>
    </form>
  );
}
