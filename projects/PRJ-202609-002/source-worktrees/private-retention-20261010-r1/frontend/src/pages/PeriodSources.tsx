import { useEffect, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { Table } from './BusinessTable';

/**
 * 业务办理 · 期末业务来源核对 (replaces web/office_period_sources.js): the overview panel, the source rows,
 * the 期末来源处理 draft form, the source detail and payroll summary views, and the body of both record kinds.
 * Same facts, wording and command as the classic module.
 */
interface Proof { id: string; code: string; posting_date?: string; amount?: string; journal_id?: string | null }
export interface PeriodItem {
  key: string; source_kind: string; source_id: string; parent_id?: string | null; source_label: string; source_code: string; source_date?: string;
  amount?: string; accounted?: string; later_accounted?: string; state: string; basis?: string; state_digest?: string;
  cross_period_reviewable?: boolean; documents: Proof[]; prior_reviews?: { id: string; code: string; applicable?: boolean }[];
}
export interface PeriodPosition { month: string; cutoff: string; pending_count: number; ready: boolean; basis: string; items: PeriodItem[] }
export type PeriodDecision = 'performance_checked' | 'cross_period' | 'native_purchase_excluded';

/** What the rows hand back to the host: navigation and dialogs it owns. */
export interface PeriodLinks {
  open?: (id: string) => void;
  review?: (month: string, sourceKey: string, decision: PeriodDecision) => void;
  detail?: (month: string, sourceKey: string, sourceCode: string) => void;
  /** Opens the original source (报销、公司往来、ERP 单据、原资金、核准薪资汇总). */
  source?: (kind: string, id: string, parent: string) => void;
}

const STATES: Record<string, string> = { blocked: '需修正原单', pending: '待入账或处理', pending_review: '待履约核对', pending_cross_period: '待跨期审批', accounted: '已入账',
  cross_period: '已核准跨期', reviewed: '已核准履约核对', excluded: '未计入' };
export const PERIOD_TITLES: Record<PeriodDecision, string> = { performance_checked: '期末履约核对', cross_period: '期末跨期处理', native_purchase_excluded: '原生采购不纳入 ERP 确认' };
const DECISION_LABELS: Record<string, string> = { performance_checked: '履约核对', cross_period: '跨期处理', native_purchase_excluded: '原生采购不纳入 ERP' };
const FORMATS: [string, string][] = [['xlsx', 'Excel'], ['html', '中文报告'], ['md', 'Markdown']];
const isPending = (x: PeriodItem) => ['blocked', 'pending', 'pending_review', 'pending_cross_period'].includes(x.state);
const shown = (v: unknown) => (v === null || v === undefined ? '—' : String(v));

/** The decision a pending source can take, or null when it has to be corrected at its origin first. */
export function periodDecision(x: PeriodItem): PeriodDecision | null {
  if (x.state === 'blocked' && x.source_kind === 'native_purchase_bridge') return 'native_purchase_excluded';
  if (x.state === 'blocked' && x.cross_period_reviewable) return 'cross_period';
  if (x.state === 'pending_review') return 'performance_checked';
  if (x.state === 'pending_cross_period') return 'cross_period';
  return null;
}
const detailRoot = (base: string, month: string, key: string) => base + '/period-sources/' + encodeURIComponent(month) + '/detail/' + encodeURIComponent(key);
function Downloads({ base, month, sourceKey }: { base: string; month: string; sourceKey: string }) {
  return <>{FORMATS.map(([format, label], i) => <span key={format}>{i > 0 && ' · '}<a className="button secondary" download href={detailRoot(base, month, sourceKey) + '/download/' + format}>{label}</a></span>)}</>;
}

function Proofs({ rows, onOpen }: { rows: Proof[]; onOpen?: (id: string) => void }) {
  return <Table headers={['入账单', '记账日期', '原单金额', '查看']} empty="暂无符合条件的来源。"
    rows={rows.map((x) => [shown(x.code), shown(x.posting_date), shown(x.amount), <>
      <button type="button" onClick={() => onOpen?.(x.id)}>查看入账</button>
      {x.journal_id && <button type="button" onClick={() => onOpen?.(x.journal_id!)}>查看凭证</button>}
    </>])} />;
}

function SourceLink({ x, operator, links }: { x: PeriodItem; operator: boolean; links: PeriodLinks }) {
  if (x.source_kind === 'cash_entry' && !operator) return <span>请由财务经办核对原资金</span>;
  if (x.source_kind === 'native_purchase_bridge') return <span>回行政采购台账核对原记录</span>;
  if (x.cross_period_reviewable) return <span>回采购来源/冲销/变更审计核对</span>;
  return <button type="button" onClick={() => links.source?.(x.source_kind, x.source_id, x.parent_id || '')}>查看原单</button>;
}

export function PeriodSourceRows({ items, month, base = BUSINESS_CORE, operator = false, links = {} }: {
  items: PeriodItem[]; month: string; base?: string; operator?: boolean; links?: PeriodLinks;
}) {
  return (
    <Table headers={['来源类型', '原单号', '来源日期', '参考金额', '当前有效关联的期末前入账', '当前有效关联的后期入账', '核对状态', '处理依据', '办理']} empty="暂无符合条件的来源。"
      rows={items.map((x) => {
        const decision = operator ? periodDecision(x) : null;
        const label = decision === 'native_purchase_excluded' ? '确认原生采购不纳入 ERP' : x.state === 'blocked' ? '申请跨期间更正处理'
          : x.state === 'pending_review' ? '登记履约核对' : '申请跨期处理';
        return [shown(x.source_label), shown(x.source_code), shown(x.source_date), shown(x.amount), shown(x.accounted), shown(x.later_accounted), STATES[x.state] || '待核对', shown(x.basis), <>
          <SourceLink x={x} operator={operator} links={links} />
          <button type="button" className="button secondary" onClick={() => links.detail?.(month, x.key, x.source_code)}>查看详情</button>{' · '}
          <Downloads base={base} month={month} sourceKey={x.key} />
          {x.documents.map((p) => <button key={p.id} type="button" onClick={() => links.open?.(p.id)}>{p.code}</button>)}
          {(x.prior_reviews || []).map((r) => <button key={r.id} type="button" onClick={() => links.open?.(r.id)}>{(r.applicable ? '查看核对 ' : '查看旧核对 ') + r.code}</button>)}
          {decision && <button type="button" onClick={() => links.review?.(month, x.key, decision)}>{label}</button>}
        </>];
      })} />
  );
}

/** 期末业务来源核对 panel of 经营核对总览. */
export function PeriodSourcesPanel({ data, base = BUSINESS_CORE, operator = false, links = {} }: { data: PeriodPosition; base?: string; operator?: boolean; links?: PeriodLinks }) {
  const [q, setQ] = useState('');
  const [only, setOnly] = useState(true);
  const needle = q.trim().toLowerCase();
  const items = (data.items || []).filter((x) => (!only || isPending(x)) && (!needle || (x.source_code + ' ' + x.source_label + ' ' + x.source_date).toLowerCase().includes(needle)));
  return (
    <section className="panel" aria-label={'期末业务来源核对 · ' + data.month}>
      <h2>期末业务来源核对 · {data.month}</h2>
      <p>截至 {data.cutoff} · 待处理 {data.pending_count} 项 · {data.ready ? '当前来源已完成核对，可按流程申请结转和结账。' : '请先处理待办；账面平衡不能代替原业务入账核对。'}</p>
      <p>{data.basis}</p>
      <p>本清单覆盖全公司，不随上方归属筛选缩小范围。各类来源分开核对，参考金额不相加作为本期费用。</p>
      <div className="business-search">
        <label>查找来源<input id="period-source-search" maxLength={160} placeholder="编号、类型或日期" value={q} onChange={(e) => setQ(e.target.value)} /></label>
        <label><input id="period-source-pending" type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} />只看待处理</label>
      </div>
      <div id="period-source-rows">
        <PeriodSourceRows items={items.slice(0, 100)} month={data.month} base={base} operator={operator} links={links} />
        {items.length > 100 && <p>符合条件 {items.length} 项，页面显示前100项。可缩小查找范围，或导出完整清单。</p>}
      </div>
    </section>
  );
}

/** Body section of 期末来源处理 / 期末来源核对记录 details. */
export function PeriodSourceBody({ record: row, base = BUSINESS_CORE, operator = false, links = {} }: { record: BusinessRecord; base?: string; operator?: boolean; links?: PeriodLinks }) {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const d = row.data as Record<string, any>;
  if (row.kind === 'erp_business_period_source_review') {
    return (
      <div data-body="period-source">
        <p>{d.month + ' · ' + d.source_code} · {DECISION_LABELS[d.decision] ?? '原生采购不纳入 ERP'}</p>
        <p>{d.basis}</p>
        <Proofs rows={d.source_snapshot?.documents || []} onOpen={links.open} />
      </div>
    );
  }
  if (row.kind === 'erp_business_period_source_receipt') {
    const items: PeriodItem[] = d.items || [];
    return (
      <div data-body="period-source">
        <p>核对月份 {d.month} · 截至 {d.cutoff} · 当时待处理 {d.pending_count} 项。原核对结果与来源保留，后续更正不会改写本记录。</p>
        <PeriodSourceRows items={items.slice(0, 100)} month={d.month} base={base} operator={operator} links={links} />
        {items.length > 100 && <p>本记录共 {items.length} 项，页面显示前100项；完整清单保留在核对记录和导出中。</p>}
      </div>
    );
  }
  return null;
}

export interface PeriodSourceFormProps {
  base?: string;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  month?: string | null;
  sourceKey?: string | null;
  onSaved: (record: BusinessRecord) => void;
  onOpenRecord?: (id: string) => void;
}

/** 期末履约核对 / 期末跨期处理 / 原生采购不纳入 ERP 确认 draft. */
export function PeriodSourceForm({ base = BUSINESS_CORE, row = null, month: seedMonth = null, sourceKey: seedKey = null, onSaved, onOpenRecord }: PeriodSourceFormProps) {
  const month = String(row?.data.month || seedMonth || '');
  const sourceKey = String(row?.data.source_key || seedKey || '');
  const [source, setSource] = useState<PeriodItem | null>(null);
  const [loadError, setLoadError] = useState('');
  const [reason, setReason] = useState(String(row?.data.reason || ''));
  const [checked, setChecked] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    (async () => {
      if (!month || !sourceKey) throw Error('请从期末来源清单选择一项待核对事项。');
      const result = await request<PeriodPosition>(base + '/period-sources?' + new URLSearchParams({ month }));
      if (!live) return;
      const found = result.items.find((x) => x.key === sourceKey);
      if (!found || !periodDecision(found)) throw Error('来源已处理或仍需修正，请刷新期末清单，先核对原单。');
      setSource(found);
    })().catch((err) => { if (live) setLoadError(formMessage(err, '期末来源暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
  }, [base, month, sourceKey]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!source) return <p className="muted">正在读取期末来源…</p>;
  const decision = periodDecision(source)!;
  const explanation = decision === 'performance_checked'
    ? '核对截至本期的实际履约，不能直接采用合同或分期总额。先保存草稿，再补充本次履约或未履约依据原件，提交给其他审批人。'
    : decision === 'cross_period'
      ? (source.state === 'blocked' ? '确认采购冲销或订单变更跨越当前期间的独立处理依据，保留原业务、审批和凭证日期；保存草稿后提交其他审批人。'
        : '确认关联后期入账的跨期依据，保留原业务和入账日期；本操作不补造本期费用或资金。保存草稿后提交其他审批人。')
      : '确认本期不把原生行政采购复制或计入 ERP；原生采购、付款、原件和历史继续留在原行政台账，需补充本次确认依据并交由其他审批人审批。';

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const fields = { month, source_key: source.key, state_digest: source.state_digest, decision };
      const path = row ? '/record/period_source_review/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/period_source_review';
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(formMessage(err, '草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <p>{month + ' · ' + source.source_label + ' · ' + source.source_code}</p>
      <p>{source.basis}</p>
      <Proofs rows={source.documents} onOpen={onOpenRecord} />
      <form id="period-source-document" aria-label={PERIOD_TITLES[decision]} onSubmit={submit}>
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        <label>处理原因<textarea name="reason" minLength={6} maxLength={1000} required value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <p>{explanation}</p>
        <label><input type="checkbox" required checked={checked} onChange={(e) => setChecked(e.target.checked)} />已核对所列原单和入账依据</label>
        <button type="submit" disabled={busy}>保存核对草稿</button>
      </form>
    </>
  );
}

export interface PeriodSourceViewProps {
  base?: string;
  view: 'detail' | 'payroll';
  month?: string;
  sourceKey?: string;
  /** Payroll release id for the payroll view. */
  id?: string;
}

/** Read-only dialogs: 期末来源详情 and 核准薪资汇总. */
export function PeriodSourceView({ base = BUSINESS_CORE, view, month = '', sourceKey = '', id = '' }: PeriodSourceViewProps) {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const [data, setData] = useState<Record<string, any> | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    const path = view === 'detail' ? detailRoot(base, month, sourceKey) : base + '/payroll-sources/' + encodeURIComponent(id);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    request<Record<string, any>>(path).then((r) => { if (live) setData(r); })
      .catch((err) => { if (live) setError(formMessage(err, '资料暂时无法读取，请稍后重试。')); });
    return () => { live = false; };
  }, [base, view, month, sourceKey, id]);
  if (error) return <p className="react-error" role="alert">{error}</p>;
  if (!data) return <p className="muted">正在读取…</p>;
  if (view === 'payroll') {
    return (
      <>
        <p>{data.period + ' · ' + data.code}</p>
        <Table headers={['项目', '核准金额']} empty="暂无符合条件的来源。"
          rows={([['收入总额', data.totals?.gross], ['扣款', data.totals?.deductions], ['工资净额', data.totals?.net], ['单位承担', data.employer_contribution],
            ['减少费用', data.expense_reduction]] as [string, unknown][]).map(([n, v]) => [n, shown(v)])} />
        <p>这里只展示财务汇总；员工明细和原件保留在人事工资资料中。</p>
      </>
    );
  }
  const item: Record<string, unknown> = data.item || {};
  return (
    <section className="panel">
      <p>{String(data.basis || item.basis || '')}</p>
      <p><Downloads base={base} month={month} sourceKey={sourceKey} /></p>
      <table className="business-table"><tbody>
        {Object.entries(item).map(([k, v]) => <tr key={k}><th>{k}</th><td>{v !== null && typeof v === 'object' ? JSON.stringify(v) : shown(v)}</td></tr>)}
      </tbody></table>
    </section>
  );
}
