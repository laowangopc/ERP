import { useEffect, useRef, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';
import { Table } from './BusinessTable';

/**
 * 业务办理 · 往来余量取消与最终结清 (replaces web/office_conclusion_forms.js): the form and the
 * position section of the obligation_conclusion document body. Same wording, steps and command.
 */
interface Term {
  term_key: string; title: string; original: string; performance_and_reserved: string; cash_net: string; non_cash: string;
  refund_waived: string; already_cancelled: string; pending_cancellation: string; cancellable: string;
}
/** GET /obligation-conclusion-basis/{id}; also stored as the conclusion's `position`. */
export interface ConclusionPosition {
  source_id?: string; source_version?: number; basis: string; terms: Term[]; financial_ready: boolean; problems: string[]; document_ids: string[]; document_codes: string[];
}
interface Obligation { id: string; code: string; party: string; title: string; can_select?: boolean }
interface Page<T> { items: T[]; next?: string | null }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
type Line = { id: string; term_key: string; amount: string; description: string };

const TERM_COLUMNS = ['original', 'performance_and_reserved', 'cash_net', 'non_cash', 'refund_waived', 'already_cancelled', 'pending_cancellation', 'cancellable'] as const;
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const label = (x: Obligation) => x.code + ' · ' + x.party + ' · ' + x.title;

/** The original obligation's position per term, its open problems and the documents behind them. */
export function ConclusionPositionView({ position: p, onOpenRecord }: { position: ConclusionPosition; onOpenRecord?: (id: string) => void }) {
  return (
    <>
      <p>{p.basis}</p>
      <Table headers={['分期', '原约定', '实际履约与待审批', '原资金净额', '未结款减免', '退款减免', '以前已取消', '其他待取消', '本次最多可取消']}
        numeric={[1, 2, 3, 4, 5, 6, 7, 8]} rows={p.terms.map((x) => [x.title ?? '—', ...TERM_COLUMNS.map((k) => money(x[k]))])} />
      <p>{p.financial_ready ? '实际履约和资金已完整入账，当前无财务待结余额。' : '最终结清前还需处理以下事项。'}</p>
      {p.problems.length > 0 && <ul>{p.problems.map((x, i) => <li key={i}>{x}</li>)}</ul>}
      {p.document_ids.length > 0 && (
        <p>{p.document_ids.map((id, i) => (
          <span key={id}>{i > 0 && ' '}<button type="button" onClick={() => onOpenRecord?.(id)}>查看 {p.document_codes[i]}</button></span>
        ))}</p>
      )}
    </>
  );
}

/** Body section of a saved obligation_conclusion (was OfficeConclusionForms.documentBody). */
export function ConclusionBody({ data: d, onOpenRecord }: { data: Data; onOpenRecord?: (id: string) => void }) {
  return (
    <div data-body="conclusion">
      <p>{d.decision === 'final_settlement' ? '最终结清：批准后结束原往来，实际业务、资金和协议原件继续保留。' : '取消尚未履行余量：原已履约和实际结算继续办理。'}</p>
      <p>终结依据 {d.reference}</p>
      {d.position && <ConclusionPositionView position={d.position} onOpenRecord={onOpenRecord} />}
      <Table headers={['原分期', '本次取消金额', '终结依据']} numeric={[1]}
        rows={((d.lines || []) as Data[]).map((x) => [x.term_key ?? '—', money(x.amount), x.description ?? '—'])} />
    </div>
  );
}

export interface ObligationConclusionFormProps {
  base?: string;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The obligation (and decision) the form was started from. */
  sourceId?: string | null;
  decision?: string | null;
  onSaved: (record: BusinessRecord) => void;
  /** Opens a related document's detail. */
  onOpenRecord?: (id: string) => void;
}

export function ObligationConclusionForm({ base = BUSINESS_CORE, row = null, sourceId = null, decision = null, onSaved, onOpenRecord }: ObligationConclusionFormProps) {
  const d: Data = row?.data || {};
  const startId: string = d.native_obligation_id || sourceId || '';
  const [sources, setSources] = useState<{ id: string; label: string }[] | null>(null);
  const [selected, setSelected] = useState(startId);
  const [basis, setBasis] = useState<ConclusionPosition | null>(null);
  const [positionNote, setPositionNote] = useState('请先读取原往来。');
  const [lines, setLines] = useState<Line[]>([]);
  const [v, setV] = useState({ query: '', decision: d.decision || decision || 'cancel_unperformed', posting_date: d.posting_date || today(), reference: d.reference || '' });
  const [reason, setReason] = useState(String(d.reason || ''));
  // A changed form gets a new command key, so the server treats it as a new request.
  const [key, setKey] = useState(newId);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const ticket = useRef(0);
  const touch = () => setKey(newId());

  const read = async (id: string) => {
    if (!id) throw Error('请先选择原公司往来。');
    setBasis(null);
    const t = ++ticket.current;
    setPositionNote('正在核对原约定、履约、资金及其他待办…');
    const p = await request<ConclusionPosition>(base + '/obligation-conclusion-basis/' + encodeURIComponent(id) + (row ? '?' + new URLSearchParams({ exclude: row.id }) : ''));
    if (t !== ticket.current) return;
    setBasis(p);
    const prior = d.native_obligation_id === id ? new Map(((d.lines || []) as Data[]).map((x) => [x.term_key as string, x])) : new Map<string, Data>();
    setLines(p.terms.map((t) => {
      const old = prior.get(t.term_key);
      return { id: old?.id || t.term_key, term_key: t.term_key, amount: old?.amount || '0.00', description: old?.description || '按本次协议核对原分期的未履行余量' };
    }));
  };

  useEffect(() => {
    let live = true;
    request<Page<Obligation>>(base + '/service-sources?limit=100').then(async (result) => {
      if (!live) return;
      const list = result.items.filter((x) => x.can_select).map((x) => ({ id: x.id, label: label(x) }));
      if (startId && !list.some((x) => x.id === startId)) list.unshift({ id: startId, label: d.native_obligation_code || '指定原往来，读取后核对' });
      setSources(list);
      if (startId) await read(startId).catch((err) => { if (live) setError(formMessage(err, '原往来暂时无法读取，请稍后重试。')); });
    }).catch((err) => { if (live) setLoadError(formMessage(err, '可选往来暂时无法读取，请刷新重试。')); });
    return () => { live = false; ticket.current++; };
    // The opened draft and seed do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!sources) return <p className="muted">正在读取可选往来…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).then(touch).catch((err) => setError(formMessage(err, fallback)));
  };
  const find = () => run(async () => {
    const t = ++ticket.current;
    const result = await request<Page<Obligation>>(base + '/service-sources?' + new URLSearchParams({ q: v.query, limit: '100' }));
    if (t !== ticket.current) return;
    setBasis(null); setLines([]);
    setSources(result.items.filter((x) => x.can_select).map((x) => ({ id: x.id, label: label(x) })));
    setSelected('');
    setPositionNote('选择原单后重新读取。' + (result.next ? '还有更多结果，可用完整编号缩小范围。' : ''));
  }, '往来暂时无法查找，请稍后重试。');

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setError('');
    try {
      if (!basis || basis.source_id !== selected) throw Error('请先读取当前选择的原往来。');
      ticket.current++; // Pending source queries cannot replace a saving form.
      setBusy(true);
      const fields = { source_id: basis.source_id, source_version: basis.source_version, decision: v.decision, posting_date: v.posting_date, reference: v.reference,
        lines: lines.map((l) => ({ id: l.id, term_key: l.term_key, amount: l.amount, description: l.description })) };
      const path = row ? '/record/obligation_conclusion/' + row.id + '/actions/edit' : '/create/obligation_conclusion';
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '终结草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <p>按协议取消尚未履行余量，原合同、实际履约和收付款继续保留。选择最终结清时，审批通过后结束原往来；更正时先重开并申请撤销终结。</p>
      <form id="obligation-conclusion-form" aria-label="往来余量取消与最终结清" onSubmit={submit} onChange={() => { if (!busy) touch(); }}>
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        <fieldset disabled={busy} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
          <div className="business-form-grid">
            <label>按编号或对方查找<input name="query" type="search" maxLength={160} value={v.query} onChange={(e) => setV({ ...v, query: e.target.value })} /></label>
            <button type="button" onClick={find}>查询原往来</button>
            <label>原公司往来<select name="source_id" required value={selected} onChange={(e) => {
              setSelected(e.target.value); ticket.current++; setBasis(null); setLines([]); setPositionNote('原单已更换，请重新读取。');
            }}>
              <option value="">请选择</option>
              {sources.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
            </select></label>
            <button type="button" onClick={() => run(() => read(selected), '原往来暂时无法读取，请稍后重试。')}>读取并核对原单</button>
            <label>办理类型<select name="decision" required value={v.decision} onChange={(e) => setV({ ...v, decision: e.target.value })}>
              <option value="">请选择</option><option value="cancel_unperformed">取消未履行余量</option><option value="final_settlement">最终结清（审批后结束往来）</option>
            </select></label>
            <label>实际办理日期<input name="posting_date" type="date" required value={v.posting_date} onChange={(e) => setV({ ...v, posting_date: e.target.value })} /></label>
            <label>协议或确认编号<input name="reference" required maxLength={120} value={v.reference} onChange={(e) => setV({ ...v, reference: e.target.value })} /></label>
          </div>
          <section id="conclusion-position">
            {basis ? <ConclusionPositionView position={basis} onOpenRecord={onOpenRecord} /> : <p>{positionNote}</p>}
          </section>
          <div id="conclusion-lines">
            {lines.map((l) => {
              const term = basis?.terms.find((t) => t.term_key === l.term_key);
              const set = (patch: Partial<Line>) => setLines((all) => all.map((x) => (x.term_key === l.term_key ? { ...x, ...patch } : x)));
              return (
                <fieldset key={l.term_key} data-conclusion-term={l.term_key} aria-label={term?.title || l.term_key}>
                  <legend>{term?.title}</legend>
                  <label>本次取消尚未履行金额（元）<input name="amount" type="number" required min="0" step="0.01" value={l.amount} onChange={(e) => set({ amount: e.target.value })} /></label>
                  <label>本分期终结依据<input name="description" required maxLength={300} value={l.description} onChange={(e) => set({ description: e.target.value })} /></label>
                </fieldset>
              );
            })}
          </div>
          <button type="button" onClick={() => run(() => {
            if (!basis) throw Error('请先读取当前原单。');
            const room = new Map(basis.terms.map((t) => [t.term_key, t.cancellable]));
            setLines((all) => all.map((l) => ({ ...l, amount: String(room.get(l.term_key) ?? l.amount) })));
          })}>填入全部可取消余量</button>
          <label>本次办理原因<textarea name="reason" required minLength={6} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
          <p>保存草稿后补充本次终结协议或未履行确认原件，再提交其他审批人核对。尚未完成的实际结算，请先从原业务处理。</p>
          <button type="submit">保存终结草稿</button>
        </fieldset>
      </form>
    </>
  );
}
