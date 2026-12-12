/* eslint-disable @typescript-eslint/no-explicit-any */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { businessSummary, integrityDetailUrl } from '../lib/api';
import { money } from './BusinessDocuments';
import { IntegrityDetail } from './BusinessInventoryPosition';
import { CHAIN_PATHS, ChainDetail, type ChainKind } from './ChainDetail';
import { message } from './PeopleTime';

/**
 * 业务办理 · 经营核对总览 (replaces renderOverview, overviewReconciliation, renderAssetSummary and
 * renderFinancialStatements in web/office_business.js). Read-only: integrity, chain and financial-close
 * details open under their panel; every write goes back to the classic forms through `links`.
 */
type R = Record<string, any>;
export interface OverviewQuery { dateFrom: string; dateTo: string; filters: Record<string, string> }
export interface OverviewLinks {
  open?: (id: string) => void;
  tab?: (key: string) => void;
  saveReport?: () => void;
  nativeInventoryAdjustment?: (stockId: string) => void;
  employeeAdvanceAdopt?: (loanId: string) => void;
  /** Classic 期末业务来源核对 renderer (web/office_period_sources.js), drawn into the given element. */
  periodSources?: (host: HTMLElement, data: unknown) => void;
}
interface Master { id: string; code: string; name: string; status: string }

const FILTERS: Record<string, string> = { organization: '组织', supplier: '供应商', project: '项目', cost_center: '成本中心' };
const FORMATS = { xlsx: 'Excel', html: '中文报告', md: 'Markdown' } as const;
const list = (value: unknown, sep: string, empty: string) => (Array.isArray(value) && value.length ? value.join(sep) : empty);
const problems = (x: R, empty = '当前可核对') => list(x.problems, '；', empty);
const version = (v: unknown) => (v ?? '历史缺来源版本') as string;
const journalVersions = (items: unknown[]) =>
  items.filter(Boolean).map((i: any) => (i.journal_id || '未记账') + '：' + version(i.version)).join('、') || '—';
const journals = (items: unknown[]) => items.filter(Boolean).join('、') || '未登记';
const chainVersionLabel = (value: any) => (!value || typeof value !== 'object' ? '' : String(value.code ?? value.id ?? '未命名原单') + ' v' + (value.version ?? '缺失'));
const CHAIN_VERSION_LABELS: [string, string][] = [['requisition', '采购需求'], ['quotation', '供应商报价'], ['order', '订单'], ['receipt', '收货'], ['changes', '订单变更'],
  ['returns', '退货'], ['bills', '应付'], ['payments', '付款'], ['pending_payments', '待付款'], ['advances', '预付'], ['advance_applications', '预付核销']];
function chainVersions(value: R) {
  const snapshot = value?.source_versions || {}, result: string[] = [];
  for (const [key, label] of CHAIN_VERSION_LABELS) {
    const raw = snapshot[key], rows = Array.isArray(raw) ? raw : raw ? [raw] : [];
    for (const item of rows) { const text = chainVersionLabel(item); if (text) result.push(label + '：' + text); }
  }
  return result.join('；') || '未保存来源版本快照';
}
function chainJournalVersions(value: R) {
  const result: string[] = [];
  for (const rows of Object.values(value?.journal_source_versions || {})) {
    for (const item of Array.isArray(rows) ? rows : []) if (item?.journal_id) result.push(item.journal_id + '：' + version(item.version));
  }
  return result.join('、') || '—';
}

/** A column: header, cell value (plain values show '—' when missing) and whether it is a number. */
type Col = [string, (x: R) => ReactNode, boolean?];
function Table({ cols, rows, keyOf }: { cols: Col[]; rows: R[]; keyOf?: (x: R, i: number) => string }) {
  return (
    <div className="business-table-wrap"><table className="business-table">
      <thead><tr>{cols.map(([h]) => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>
        {rows.length ? rows.map((x, i) => (
          <tr key={keyOf ? keyOf(x, i) : i}>{cols.map(([h, cell, num]) => {
            const v = cell(x);
            return <td key={h} className={num ? 'business-number' : undefined}>{v === null || v === undefined ? '—' : v}</td>;
          })}</tr>
        )) : <tr><td colSpan={cols.length}>暂无符合条件的记录。</td></tr>}
      </tbody>
    </table></div>
  );
}

export function BusinessOverview({ initial, masters, kindLabels = {}, statusLabels = {}, operator = false, onQuery, onSummary, links = {} }: {
  initial: OverviewQuery;
  masters?: Record<string, Master[]>;
  kindLabels?: Record<string, string>; statusLabels?: Record<string, string>;
  operator?: boolean;
  onQuery?: (query: OverviewQuery) => void;
  /** The host keeps the latest summary for its classic forms (盘点调整、结账明细). */
  onSummary?: (summary: R) => void;
  links?: OverviewLinks;
}) {
  const [query, setQuery] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [summary, setSummary] = useState<R | null>(null);
  const [error, setError] = useState('');
  const [detail, setDetail] = useState<{ path: string; id: string; query: string } | null>(null);
  const periodHost = useRef<HTMLDivElement>(null);
  const q = new URLSearchParams({ date_from: query.dateFrom, date_to: query.dateTo, ...query.filters }).toString();
  useEffect(() => {
    const abort = new AbortController();
    setError(''); setSummary(null); setDetail(null);
    businessSummary(q, abort.signal).then((s) => { setSummary(s); onSummary?.(s); }).catch((err) => {
      if ((err as Error).name !== 'AbortError') setError(message(err, '业务资料暂时无法读取，请刷新重试。'));
    });
    return () => abort.abort();
  }, [q]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (summary && periodHost.current) { periodHost.current.innerHTML = ''; links.periodSources?.(periodHost.current, summary.period_sources); }
  }, [summary]); // eslint-disable-line react-hooks/exhaustive-deps

  const open = (id: string, label: string) => <button type="button" onClick={() => links.open?.(id)}>{label}</button>;
  /** 查看链路 opens the read-only chain reconstruction under its panel. */
  const chain = (kind: Exclude<ChainKind, 'close'>, id: string) =>
    <button type="button" onClick={() => setDetail({ path: CHAIN_PATHS[kind], id, query: q })}>查看链路</button>;
  /** 查看详情 · JSON · Excel · 中文报告 · Markdown for one integrity object; the detail opens under its panel. */
  const reports = (path: string, id: string, params: string) => (
    <>
      <button type="button" className="button secondary" onClick={() => setDetail({ path, id, query: params })}>查看详情</button>
      {' · '}<a className="button secondary" href={integrityDetailUrl(path, id, params)}>JSON</a>
      {(Object.keys(FORMATS) as (keyof typeof FORMATS)[]).map((f) => (
        <span key={f}> · <a className="button secondary" download href={integrityDetailUrl(path, id, params, f)}>{FORMATS[f]}</a></span>
      ))}
    </>
  );
  const chainKind = (path: string) => (Object.keys(CHAIN_PATHS) as ChainKind[]).find((k) => CHAIN_PATHS[k] === path);
  const detailFor = (...paths: string[]) => {
    if (!detail || !paths.includes(detail.path)) return null;
    const key = detail.path + detail.id + detail.query, kind = chainKind(detail.path);
    return kind
      ? <ChainDetail key={key} kind={kind} id={detail.id} query={detail.query} onClose={() => setDetail(null)} />
      : <IntegrityDetail key={key} path={detail.path} id={detail.id} query={detail.query} onClose={() => setDetail(null)} />;
  };
  const panel = (title: string, intro: ReactNode, body: ReactNode, ...paths: string[]) => (
    <section className="panel" aria-label={title}><h2>{title}</h2>{intro}{body}{detailFor(...paths)}</section>
  );

  const form = (
    <form className="business-search" aria-label="经营核对期间" onSubmit={(e) => {
      e.preventDefault();
      const filters = Object.fromEntries(Object.keys(FILTERS).map((k) => [k, draft.filters[k] || '']).filter(([, v]) => v));
      const next = { ...draft, filters }; setQuery(next); onQuery?.(next);
    }}>
      <label>开始日期<input type="date" required value={draft.dateFrom} onChange={(e) => setDraft({ ...draft, dateFrom: e.target.value })} /></label>
      <label>结束日期<input type="date" required value={draft.dateTo} onChange={(e) => setDraft({ ...draft, dateTo: e.target.value })} /></label>
      {Object.entries(FILTERS).map(([k, label]) => (
        <label key={k}>{label}<select value={draft.filters[k] || ''} onChange={(e) => setDraft({ ...draft, filters: { ...draft.filters, [k]: e.target.value } })}>
          <option value="">全部</option>
          {(masters?.[k] || []).map((x) => <option key={x.id} value={x.id}>{x.code} · {x.name}{x.status !== 'active' ? '（历史资料）' : ''}</option>)}
        </select></label>
      ))}
      <button type="submit">查询</button>
    </form>
  );
  if (error) return <div className="business-overview">{form}<div className="react-error" role="alert"><p>{error}</p></div></div>;
  if (!summary) return <div className="business-overview">{form}<p>正在读取…</p></div>;

  const s = summary, m: R = s.metrics || {};
  const params = q;
  const asOf = (dateTo: string) => new URLSearchParams({ date_to: dateTo, ...query.filters }).toString();
  const metrics: [string, unknown][] = [['应付未付', m.outstanding], ['待收供应商退款', m.refund_due], ['库存账面金额', m.stock_value], ['应付与总账差额', m.payable_difference],
    ['库存与总账差额', m.stock_difference], ['维修费用待入账', m.asset_repair_cost_pending], ['维修ERP已入账', m.asset_repair_erp_posted_amount || '0.00'],
    ['维修ERP待付款', m.asset_repair_erp_payment_pending || '0.00']];
  const pending = Object.entries((s.pending || {}) as Record<string, number>).filter(([, n]) => n > 0);
  const coverage = s.expense_budget_coverage;
  const f = s.financial_statements;
  const nativeInventory: R = s.native_inventory || {}, nativePurchases: R = s.native_purchases || {};
  const costs = s.financial_costs;
  const purchasePayment: R = s.purchase_payment_integrity || {}, purchaseReversal: R = s.purchase_reversal_integrity || {}, purchaseChange: R = s.purchase_change_integrity || {};
  const purchaseSettlement: R = s.purchase_settlement_integrity || {}, salesSource: R = s.sales_source_integrity || {}, salesReversal: R = s.sales_reversal_integrity || {};
  const inventoryValuation: R = s.inventory_valuation_integrity || {}, stockCorrection: R = s.stock_correction_integrity || {}, financeReversal: R = s.finance_reversal_integrity || {};
  const employeeAdvanceSource: R = s.employee_advance_source_integrity || {}, close: R = s.financial_close_integrity || {};
  const top50 = (value: unknown) => (Array.isArray(value) ? value.slice(0, 50) : []);
  const items = (value: unknown) => (Array.isArray(value) ? value : []);
  const statusText = (x: R) => (x.status === 'pending' ? '待审批' : x.status === 'approved' ? '已批准待登记' : x.status === 'posted' ? '已登记' : x.status || '待核对');
  const balanceTotals: [string, string][] = [['资产合计', 'assets'], ['负债合计', 'liabilities'], ['已记账权益', 'booked_equity'], ['尚未转入权益的累计损益', 'untransferred_result'],
    ['权益含累计损益', 'equity'], ['资产减负债减权益', 'difference']];

  return (
    <div className="business-overview">
      {form}
      <div className="business-metrics">{metrics.map(([name, value]) => <div key={name}><span>{name}（元）</span><strong>{money(value)}</strong></div>)}</div>
      <section className="panel" aria-label="待审批事项"><h2>待审批事项</h2>
        {pending.length
          ? pending.map(([k, n]) => <button key={k} type="button" onClick={() => links.tab?.(k)}>{kindLabels[k] ?? k} {n} 份</button>)
          : <p>当前没有待审批的采购与财务单据。</p>}
      </section>
      {panel('应付与退款核对', null, <Table rows={items(s.payables)} cols={[
        ['应付单', (x) => x.code], ['供应商', (x) => x.supplier], ['到期日', (x) => x.due_date], ['非现金差额（元）', (x) => money(x.settlement), true],
        ['未付（元）', (x) => money(x.outstanding), true], ['待退款（元）', (x) => money(x.refund_due), true], ['办理', (x) => open(x.id, '查看')]]} />)}
      {panel('库存批次', null, <Table rows={items(s.stock).filter((x: R) => x.quantity !== '0.000000' || x.value !== '0.00' || x.problems?.length)} cols={[
        ['品目', (x) => x.item_name], ['仓库', (x) => x.warehouse_name], ['来源单', (x) => list(x.source_codes, '、', '')], ['数量', (x) => x.quantity + ' ' + x.unit, true],
        ['金额（元）', (x) => money(x.value), true], ['库存异常', (x) => problems(x, '当前无库存异常')]]} />)}
      {panel('科目余额', null, <Table rows={items(s.trial_balance?.accounts)} cols={[
        ['科目', (x) => x.account], ['名称', (x) => x.name], ['期初净额', (x) => money(x.opening), true], ['本期借方', (x) => money(x.debit), true],
        ['本期贷方', (x) => money(x.credit), true], ['期末净额', (x) => money(x.closing), true]]} />)}

      {panel('采购连续链路', <>
        <p>按采购需求、报价、订单、收货/库存、退货、应付、付款/预付和总账凭证重建当前筛选范围；原单版本、计入依据和异常保留。</p>
        <p className="report-actions">
          {([['xlsx', '下载采购链路 Excel'], ['html', '下载采购链路中文报告'], ['md', '下载采购链路 Markdown']] as const).map(([format, label], i) => (
            <span key={format}>{i > 0 && ' · '}<a className="button secondary" download href={`/api/erp/office/business-core/purchase-chain/download/${format}?${params}`}>{label}</a></span>
          ))}
          <span className="muted"> 按当前日期和归属筛选生成只读汇总，包含原单关联、计入依据和异常原因；原记录与历史报告不变。</span>
        </p>
      </>, <Table rows={items(s.purchase_chain?.items)} cols={[
        ['采购需求', (x) => x.requisition_code || '无需求'], ['供应商报价', (x) => x.quotation_code || '无报价'], ['采购订单', (x) => x.order_code],
        ['供应商档案', (x) => x.supplier_profile_label || '未补充供应商采购档案'], ['订单变更', (x) => list(x.change_codes, '、', '无变更')],
        ['预算判断', (x) => x.budget_decision || '待核对'], ['预算', (x) => list(x.budget_codes, '、', '无已批准预算')],
        ['预算匹配金额', (x) => money(x.budget_matched_amount || '0.00'), true], ['预算剩余', (x) => money(x.budget_remaining || '0.00'), true],
        ['预算核对', (x) => list(x.budget_problems, '；', '当前预算可核对')], ['收货', (x) => x.receipt_code || '未收货'],
        ['收货/退货/净收货/已开票', (x) => (x.receipt_quantity || '0.0000') + ' / ' + (x.returned_quantity || '0.0000') + ' / ' + (x.net_receipt_quantity || '0.0000') + ' / ' + (x.billed_quantity || '0.0000') + ' 件'],
        ['库存流水', (x) => String(items(x.stock_move_ids).length) + ' 笔入库 · ' + (x.stock_move_quantity || '0.0000') + ' 件 · ' + money(x.stock_move_value || '0.00') + ' 元；'
          + String(items(x.return_stock_move_ids).length) + ' 笔退货 · ' + (x.return_stock_move_quantity || '0.0000') + ' 件 · ' + money(x.return_stock_move_value || '0.00') + ' 元'],
        ['退货', (x) => list(x.return_codes, '、', '无退货')], ['预付', (x) => list(x.advance_codes, '、', '无预付')], ['预付凭据', (x) => list(x.advance_references, '、', '—')],
        ['预付退回', (x) => list(x.advance_refund_codes, '、', '无预付退回')], ['预付核销', (x) => list(x.advance_application_codes, '、', '无预付核销')],
        ['应付', (x) => list(x.bill_codes, '、', '未开票')], ['付款', (x) => list(x.payment_codes, '、', '未登记')], ['付款凭据', (x) => list(x.payment_references, '、', '—')],
        ['付款来源', (x) => list(x.payment_origins, '、', '—')], ['旧退款', (x) => list(x.legacy_refund_codes, '、', '无旧退款')],
        ['三单匹配', (x) => x.three_way_status || '待核对'], ['状态', (x) => x.stage], ['收货净额', (x) => money(x.received_value), true],
        ['应付净额', (x) => money(x.billed_net_total), true], ['暂估核销净额', (x) => money(x.clearing_net_total), true], ['未开票净额', (x) => money(x.unbilled_net), true],
        ['发票价差', (x) => money(x.invoice_price_variance), true], ['应付金额', (x) => money(x.billed_total), true], ['已付款', (x) => money(x.paid_total), true],
        ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.receipt, ...(j.bills || []), ...(j.payments || []), ...(j.returns || []), ...(x.advance_journal_ids || [])]); }],
        ['凭证来源版本', chainJournalVersions], ['来源版本', chainVersions], ['日期顺序', (x) => list(x.date_order_problems, '；', '当前日期顺序可核对')],
        ['供应商关系', (x) => list(x.supplier_problems, '；', '当前供应商关系可核对')], ['异常', (x) => problems(x)], ['查看链路', (x) => chain('purchase', x.order_id)]]} />, CHAIN_PATHS.purchase)}
      {panel('销售连续链路', <p>按订单、交付、发票、退回、收退款、库存流水和总账凭证只读重建；不修改原销售记录。</p>, <Table rows={items(s.sales_chain?.items)} cols={[
        ['销售订单', (x) => x.order_code], ['客户', (x) => x.customer], ['交付单', (x) => x.delivery_code || '未交付'],
        ['数量', (x) => (x.delivery_quantity || '0.0000') + ' / ' + (x.returned_quantity || '0.0000') + ' / ' + (x.invoiced_quantity || '0.0000') + ' 件'],
        ['交付金额', (x) => money(x.delivered_value || '0.00'), true], ['退回金额', (x) => money(x.returned_value || '0.00'), true], ['开票金额', (x) => money(x.invoiced_total || '0.00'), true],
        ['收退款净额', (x) => money(x.collected_total || '0.00'), true], ['应收未收', (x) => money(x.outstanding || '0.00'), true], ['销售发票', (x) => list(x.invoice_codes, '、', '未开票')],
        ['销售退回', (x) => list(x.return_codes, '、', '无退回')], ['客户收退款', (x) => list(x.collection_codes, '、', '未收款')], ['资金凭据', (x) => list(x.collection_references, '、', '—')],
        ['状态', (x) => x.stage || '待核对'], ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.delivery, ...(j.returns || []), ...(j.collections || [])]); }],
        ['来源版本', (x) => { const v = x.journal_source_versions || {}; return journalVersions([v.delivery, ...(v.returns || []), ...(v.collections || [])]); }],
        ['异常', (x) => problems(x)], ['查看链路', (x) => chain('sales', x.order_id)]]} />, CHAIN_PATHS.sales)}
      {panel('报销连续链路', <p>按原报销申请、费用入账、付款/退款和总账凭证重建；原件、审批和历史报告保留。</p>, <Table rows={items(s.expense_chain?.items)} cols={[
        ['费用入账', (x) => x.code], ['原报销申请', (x) => x.native_claim_code || '—'], ['报销人', (x) => x.claimant || '—'], ['申请名称', (x) => x.title || '—'],
        ['核准金额', (x) => money(x.total || '0.00'), true], ['付款合计', (x) => money(x.payment_total || '0.00'), true], ['退款合计', (x) => money(x.refund_total || '0.00'), true],
        ['已付款', (x) => money(x.paid || '0.00'), true], ['应付未付', (x) => money(x.outstanding || '0.00'), true], ['资金登记', (x) => list(x.settlement_codes, '、', '未付款')],
        ['资金凭据', (x) => list(x.payment_references, '、', '—')], ['状态', (x) => x.stage || '待核对'],
        ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.accrual, ...(j.settlements || [])]); }],
        ['来源版本', (x) => { const v = x.journal_source_versions || {}; return journalVersions([v.accrual, ...(v.settlements || [])]); }],
        ['异常', (x) => problems(x)], ['查看链路', (x) => chain('expense', x.id)]]} />, CHAIN_PATHS.expense)}
      {panel('固定资产连续链路', <p>按资本化、折旧、处置和总账凭证重建资产生命周期；资产卡片与原件历史保留。</p>, <Table rows={items(s.asset_chain?.items)} cols={[
        ['资产编号', (x) => x.code], ['资产名称', (x) => x.title], ['资本化单', (x) => x.acquisition_code], ['折旧单', (x) => list(x.depreciation_codes, '、', '未计提')],
        ['处置单', (x) => x.disposal_code || '未处置'], ['原值', (x) => money(x.cost || '0.00'), true], ['累计折旧', (x) => money(x.depreciation || '0.00'), true],
        ['账面净值', (x) => money(x.carrying_value || '0.00'), true], ['处置收入', (x) => money(x.disposal_proceeds || '0.00'), true], ['状态', (x) => x.stage || '待核对'],
        ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.acquisition, ...(j.depreciation || []), ...(j.disposal || [])]); }],
        ['来源版本', (x) => { const v = x.journal_source_versions || {}; return journalVersions([v.acquisition, ...(v.depreciation || []), ...(v.disposal || [])]); }],
        ['异常', (x) => problems(x)], ['查看链路', (x) => chain('asset', x.id)]]} />, CHAIN_PATHS.asset)}
      {panel('工资连续链路', <p>仅显示核准汇总和付款/收回统计，不展示员工明细；来源版本和凭证关系可回溯。</p>, <Table rows={items(s.payroll_chain?.items)} cols={[
        ['工资入账', (x) => x.code], ['核准汇总', (x) => x.release_code || '—'], ['工资月份', (x) => x.payroll_period || '—'], ['工资净额应付', (x) => money(x.net_due || '0.00'), true],
        ['待缴应付', (x) => money(x.withheld_due || '0.00'), true], ['其他扣款应付', (x) => money(x.other_due || '0.00'), true], ['工资已付', (x) => money(x.salary_paid || '0.00'), true],
        ['待缴已付', (x) => money(x.withheld_paid || '0.00'), true], ['其他扣款待结算', (x) => money(x.other_paid || '0.00'), true], ['状态', (x) => x.stage || '待核对'],
        ['资金登记', (x) => list(x.settlement_codes, '、', '未付款')], ['重复凭据', (x) => list(x.duplicate_payment_references, '、', '—')],
        ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.accrual, ...(j.settlements || [])]); }],
        ['来源版本', (x) => { const v = x.journal_source_versions || {}; return journalVersions([v.accrual, ...(v.settlements || [])]); }],
        ['异常', (x) => problems(x)], ['查看链路', (x) => chain('payroll', x.id)]]} />, CHAIN_PATHS.payroll)}
      {panel('服务履约连续链路', <p>按履约、抵减、实际资金、预付款核销、非现金差额和总账凭证只读重建。</p>, <Table rows={items(s.service_chain?.items)} cols={[
        ['履约单', (x) => x.code], ['原往来', (x) => x.native_obligation_code || '—'], ['对方', (x) => x.party || '—'], ['方向', (x) => (x.direction === 'payable' ? '应付' : '应收')],
        ['名称', (x) => x.title || '—'], ['履约金额', (x) => money(x.total || '0.00'), true], ['抵减', (x) => money(x.credit || '0.00'), true], ['已结算资金', (x) => money(x.paid || '0.00'), true],
        ['非现金差额', (x) => money(x.settlement || '0.00'), true], ['未结', (x) => money(x.outstanding || '0.00'), true], ['状态', (x) => x.stage || '待核对'],
        ['抵减单', (x) => list(x.credit_codes, '、', '无抵减')], ['资金单', (x) => list(x.cash_codes, '、', '无资金')], ['预付核销', (x) => list(x.advance_codes, '、', '无预付核销')],
        ['总账凭证', (x) => { const j = x.journal_ids || {}; return journals([j.accrual, ...(j.credits || []), ...(j.cash || []), ...(j.advances || []), ...(j.settlements || [])]); }],
        ['来源版本', (x) => { const v = x.journal_source_versions || {}; return journalVersions([v.accrual, ...(v.credits || []), ...(v.cash || []), ...(v.advances || []), ...(v.settlements || [])]); }],
        ['异常', (x) => problems(x)], ['查看链路', (x) => chain('service', x.id)]]} />, CHAIN_PATHS.service)}
      {panel('收货暂估核对', <p>按收货净额、未开票退货、应付 clearing 和入库凭证只读重建，原收货、退货、应付和凭证历史保留。</p>, <Table rows={items(s.grni_reconciliation?.items)} cols={[
        ['收货单', (x) => x.receipt_code], ['收货行', (x) => x.receipt_line_id], ['品目', (x) => x.item_name], ['数量', (x) => x.quantity, true],
        ['收货净额', (x) => money(x.received_net), true], ['未开票退货', (x) => money(x.unbilled_return), true], ['应核销暂估', (x) => money(x.expected_grni), true],
        ['已核销暂估', (x) => money(x.cleared_grni), true], ['未核销暂估', (x) => money(x.open_grni), true], ['应付单', (x) => list(x.bill_codes, '、', '未开票')],
        ['退货单', (x) => list(x.return_codes, '、', '无退货')], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证版本', (x) => version(x.journal_source_version)],
        ['关联版本', (x) => list(x.linked_journal_source_versions, '、', '—')], ['异常', (x) => problems(x, '当前暂估关系可核对')],
        ['查看/导出', (x) => reports('/grni-reconciliation', (x.receipt_id || '') + ':' + (x.receipt_line_id || ''), asOf(s.date_to))]]} />, '/grni-reconciliation')}
      {panel('进项税核对', <p>按应付发票税额和已记账供应商退货冲回核对，不读取外部税务申报状态。</p>, <Table rows={items(s.input_tax_reconciliation?.items)} cols={[
        ['应付单', (x) => x.bill_code], ['发票号码', (x) => x.invoice_number], ['发票税额', (x) => money(x.invoice_tax), true], ['退货冲回', (x) => money(x.return_tax), true],
        ['净进项税', (x) => money(x.net_input_tax), true], ['退货单', (x) => list(x.return_codes, '、', '无退货')], ['总账凭证', (x) => x.journal_id || '未记账'],
        ['凭证版本', (x) => version(x.journal_source_version)], ['退货凭证版本', (x) => list(x.return_journal_source_versions, '、', '—')],
        ['异常', (x) => problems(x, '当前税额关系可核对')], ['查看/导出', (x) => reports('/input-tax-reconciliation', x.bill_id, asOf(s.date_to))]]} />, '/input-tax-reconciliation')}
      {panel('销项税核对', <p>按销售交付税额和已记账客户退回冲回核对，销售发票登记不重复生成税额凭证。</p>, <Table rows={items(s.output_tax_reconciliation?.items)} cols={[
        ['交付单', (x) => x.delivery_code], ['交付税额', (x) => money(x.delivery_tax), true], ['退回冲回', (x) => money(x.return_tax), true], ['净销项税', (x) => money(x.net_output_tax), true],
        ['退回单', (x) => list(x.return_codes, '、', '无退回')], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证版本', (x) => version(x.journal_source_version)],
        ['退回凭证版本', (x) => list(x.return_journal_source_versions, '、', '—')], ['异常', (x) => problems(x, '当前税额关系可核对')],
        ['查看/导出', (x) => reports('/output-tax-reconciliation', x.delivery_id, asOf(s.date_to))]]} />, '/output-tax-reconciliation')}
      {coverage && (
        <section className="panel" aria-label="存量报销预算核对"><h2>存量报销预算核对</h2>
          <p>应核对 {coverage.required} 份 · 已有预算预留或费用来源 {coverage.covered} 份 · 尚未核对 {coverage.missing} 份。</p>
          <p>{coverage.basis}</p>
          {coverage.missing
            ? <p>请先在未核对的原报销申请办理“核对预算”。当前预算来源清单尚未包含这些申请，新提交或审批前须先补齐。</p>
            : <p>当前应核对申请已有对应来源，具体额度仍按所选预算月份与归属检查。</p>}
        </section>
      )}

      {f && (
        <>
          {panel('管理资产负债', <><p>{f.basis}</p><p>{f.scope_note}</p></>, <>
            <Table rows={items(f.balance_sheet?.rows)} cols={[['类别', (x) => x.category_label], ['科目', (x) => x.account], ['名称', (x) => x.name],
              ['期初金额', (x) => money(x.opening), true], ['期末金额', (x) => money(x.closing), true]]} />
            <Table rows={balanceTotals.map(([label, key]) => ({ label, key }))} cols={[['汇总项目', (x) => x.label],
              ['期初金额', (x) => money(f.balance_sheet?.opening?.[x.key]), true], ['期末金额', (x) => money(f.balance_sheet?.closing?.[x.key]), true]]} />
          </>)}
          {panel('管理收支利润', <p>{f.profit_basis}</p>, <>
            <Table rows={items(f.profit_loss?.rows)} cols={[['类别', (x) => x.category_label], ['科目', (x) => x.account], ['名称', (x) => x.name],
              ['本期金额', (x) => money(x.period), true], ['截止日所在年度累计', (x) => money(x.year_to_date), true]]} />
            <Table rows={[['收入', 'income'], ['费用', 'expense'], ['利润', 'profit']].map(([label, key]) => ({ label, key }))} cols={[['汇总项目', (x) => x.label],
              ['本期金额', (x) => money(f.profit_loss?.period?.[x.key]), true], ['截止日所在年度累计', (x) => money(f.profit_loss?.year_to_date?.[x.key]), true]]} />
            <p>{f.policy_note}</p>
          </>)}
          {panel('银行账面收付', <p>{f.bank_basis}</p>, <>
            <Table rows={items(f.bank?.accounts)} cols={[['银行科目', (x) => x.account], ['名称', (x) => x.name], ['期初余额', (x) => money(x.opening), true],
              ['本期收入', (x) => money(x.inflow), true], ['本期支出', (x) => money(x.outflow), true], ['内部转入', (x) => money(x.internal_inflow), true],
              ['内部转出', (x) => money(x.internal_outflow), true], ['期末余额', (x) => money(x.closing), true]]} />
            <Table rows={items(f.bank?.movements)} cols={[['记账日期', (x) => x.posting_date], ['银行科目', (x) => x.account + ' · ' + x.account_name], ['来源单', (x) => x.source_code],
              ['来源版本', (x) => version(x.source_version)], ['凭证', (x) => x.journal_code], ['类别', (x) => x.category], ['收入', (x) => money(x.inflow), true],
              ['支出', (x) => money(x.outflow), true], ['逐笔余额', (x) => money(x.balance), true],
              ['查看', (x) => <>{open(x.source_id, '查看原单')}{open(x.journal_id, '查看凭证')}</>]]} />
          </>)}
        </>
      )}
      {nativeInventory.available
        ? panel('原生耗材库存与盘点', <p>截至 {nativeInventory.date_to || s.date_to}，原生耗材品目 {items(nativeInventory.items).length} 个 · 待核准盘点 {nativeInventory.pending_count || 0} 个 · 低库存 {nativeInventory.low_stock_count || 0} 个 · 待形成 ERP 调整 {nativeInventory.adjustment_pending_count || 0} 个。这里读取原生库存事件、盘点状态和补货任务，不自动改写 ERP 库存流水。已核准的差异可从本表生成库存调整草稿，并继续按库存审批流程办理。</p>,
          <Table rows={items(nativeInventory.items)} cols={[
            ['品目', (x) => x.code + ' · ' + x.title], ['位置', (x) => x.location], ['截至数量', (x) => x.as_of_quantity + ' ' + x.unit, true], ['当前数量', (x) => x.current_quantity + ' ' + x.unit, true],
            ['最低库存', (x) => x.minimum + ' ' + x.unit, true], ['低库存', (x) => (x.low_stock ? '是' : '否')],
            ['补货状态', (x) => (x.replenishment_status === 'open' ? '补货中' : x.replenishment_status === 'closed' ? '已补足' : '无补货任务')],
            ['补货需求', (x) => x.replenishment_needed + ' ' + x.unit, true], ['关联采购数', (x) => x.replenishment_purchase_count, true],
            ['盘点状态', (x) => (x.count_status === 'pending' ? '待核准' : x.count_status === 'resolved' ? '已核准' : x.count_status === 'cancelled' ? '已撤销' : '未盘点')],
            ['盘点差异', (x) => x.count_difference + ' ' + x.unit, true], ['ERP调整状态', (x) => x.adjustment_status],
            ['已关联ERP调整', (x) => (x.adjustment_document_id ? open(x.adjustment_document_id, x.adjustment_document_code || '查看ERP调整') : '—')],
            ['盘点日期', (x) => x.count_on || '—'], ['盘点预期/实数', (x) => (x.count_expected || '—') + ' / ' + (x.counted || '—'), true], ['历史数', (x) => x.history_count, true],
            ['办理', (x) => (x.adjustment_status === '待形成ERP调整'
              ? <button type="button" onClick={() => links.nativeInventoryAdjustment?.(x.id)}>办理ERP调整</button> : '—')]]} />)
        : panel('原生耗材库存与盘点', <p>{nativeInventory.basis || '原生耗材库存暂不可读取。'}</p>, null)}
      {nativePurchases.available && panel('原生行政采购桥接',
        <p>原生采购 {items(nativePurchases.items).length} 笔 · 原生核准验收 {money(nativePurchases.totals?.expected || '0.00')} 元 · 已付 {money(nativePurchases.totals?.paid || '0.00')} 元 · 未结 {money(nativePurchases.totals?.unsettled || '0.00')} 元 · 异常 {nativePurchases.problem_count || 0} 项。这里仅投影原生行政采购的历史、验收和财务核对，不自动复制为 ERP 订单、库存、应付或付款。{nativePurchases.basis || ''}</p>,
        <Table rows={top50(nativePurchases.items)} cols={[
          ['原生采购单', (x) => x.code], ['标题', (x) => x.title], ['状态', (x) => x.status], ['财务状态', (x) => x.financial_status], ['订单状态', (x) => x.order_status || '—'],
          ['原生金额', (x) => money(x.amount), true], ['核准验收', (x) => money(x.expected), true], ['已付', (x) => money(x.paid), true], ['退款', (x) => money(x.refunded), true],
          ['未结', (x) => money(x.unsettled || '0.00'), true], ['ERP原资金', (x) => list(x.erp_cash_codes, '、', '未关联')], ['ERP总账凭证', (x) => list(x.erp_journal_ids, '、', '未记账')],
          ['来源记录', (x) => list(x.source_ids, '、', '无来源')], ['异常', (x) => problems(x)]]} />)}
      <div ref={periodHost} className="business-period-sources" />
      {panel('损益结转与更正', <p>以下为所选月份的全账套结转记录。原收入、费用与权益转移分别保留；已结转日期需要补记时，先反结账并从最后一份结转依次申请冲销。</p>,
        <Table rows={items(s.profit_closings)} cols={[
          ['结转单', (x) => x.code], ['月份', (x) => x.month], ['记账日期', (x) => x.posting_date],
          ['状态', (x) => (x.status === 'posted' && x.accounting_effect === 'no_amount' ? '已核对（无金额）' : statusLabels[x.status] || '待核对')],
          ['权益科目', (x) => x.result_account], ['结转净利润', (x) => money(x.profit), true], ['查看', (x) => open(x.id, '查看结转与原凭证')]]} />)}
      {costs && panel('其他费用预算来源', <p>按所选月份和归属显示当前费用占用，包含手工费用、库存领用损耗、折旧处置、采购价差与销售成本。已核准的退货只调整对应原单；待审批减少和独立收益不释放其他额度。本表用于预算核对，财务发生额请查看科目余额。</p>, <>
        <Table rows={items(costs.sources)} cols={[
          ['原单', (x) => x.source_code], ['费用明细', (x) => x.description], ['原单日期', (x) => x.source_date], ['费用用途', (x) => x.cost_label],
          ['原金额', (x) => money(x.original_cost), true], ['已核准原单调整', (x) => money(x.posted_credit), true], ['待审批占用', (x) => money(x.reserved), true],
          ['已核算', (x) => money(x.recognized), true], ['当前占用', (x) => money(x.amount), true],
          ['查看', (x) => <>{items(x.evidence_ids).map((id: string, i: number) => <span key={id + i}>{i > 0 && ' '}{open(id, '查看 ' + x.evidence_codes?.[i])}</span>)}</>]]} />
        <h3>未计入费用额度的来源</h3>
        <Table rows={items(costs.excluded)} cols={[['原单', (x) => x.code], ['明细', (x) => x.description], ['日期', (x) => x.date], ['金额', (x) => money(x.amount), true],
          ['原因', (x) => x.reason], ['查看', (x) => open(x.id, '查看原单')]]} />
      </>)}
      {panel('服务履约应收与应付', <p>按有独立依据且已核准的实际履约入账。约定分期与原生实际资金可在公司往来页核对，收入费用不按合同总额自动生成。</p>, <Table rows={items(s.services)} cols={[
        ['履约单', (x) => x.code], ['原往来', (x) => x.native_obligation_code], ['对方', (x) => x.party], ['方向', (x) => (x.direction === 'payable' ? '应付' : '应收')],
        ['核准金额', (x) => money(x.total), true], ['抵减', (x) => money(x.credit), true], ['实际资金与预付核销净额', (x) => money(x.paid), true],
        ['非现金差额', (x) => money(x.settlement), true], ['未结净额', (x) => money(x.balance), true], ['查看', (x) => open(x.id, '查看')]]} />)}
      {panel('预付与预收', <p>全部未核销预付款 {money(m.advance_outstanding)} 元（公司往来 {money(m.service_advance)} 元，库存采购 {money(m.purchase_advance)} 元） · 未核销预收款 {money(m.customer_advance)} 元 · 预付与总账差额 {money(m.service_advance_difference)} 元 · 预收与总账差额 {money(m.customer_advance_difference)} 元</p>,
        <Table rows={items(s.service_advances)} cols={[
          ['原资金单', (x) => x.code], ['原往来', (x) => x.native_obligation_code], ['分期', (x) => x.term_key], ['对方', (x) => x.party],
          ['类型', (x) => (x.direction === 'payable' ? '预付' : '预收')], ['尚未核销', (x) => money(x.advance), true], ['查看', (x) => open(x.id, '查看原资金')]]} />)}
      {panel('库存采购预付款', <p>原预付、核销、退款、银行凭据、ERP原资金关联和总账凭证按保存版本只读展示；办理单不会改写原付款或历史报告。</p>, <Table rows={items(s.purchase_advances)} cols={[
        ['原资金单', (x) => x.code], ['版本', (x) => x.version], ['原订单', (x) => x.order_code], ['供应商', (x) => x.supplier], ['原预付金额', (x) => money(x.total), true],
        ['累计核销', (x) => money(x.applied), true], ['未用预付款', (x) => money(x.unused), true], ['退款金额', (x) => money(x.refund_total || '0.00'), true],
        ['退款单', (x) => list(x.refund_codes, '、', '无')], ['核销单', (x) => list(x.application_codes, '、', '无')], ['总账凭证', (x) => list(x.journal_ids, '、', '未记账')],
        ['凭证来源版本', (x) => items(x.journal_source_versions).map((v: R) => (v.journal_id || '—') + '：' + version(v.version)).join('、') || '—'],
        ['ERP原资金', (x) => list(x.native_cash_link_codes, '、', '未关联')], ['查看', (x) => open(x.id, '查看原资金与核销')]]} />)}
      {panel('客户预收与核销', <p>按客户预收实际入账、核销交付应收和原预收退款重建截止日余额；预收、核销、退款和更正的原记录、版本、审批及总账凭证继续保留。</p>, <Table rows={items(s.sale_advances)} cols={[
        ['预收单', (x) => x.code], ['客户', (x) => x.customer], ['记账日期', (x) => x.posting_date], ['银行凭据', (x) => x.bank_reference || '—'], ['原预收金额', (x) => money(x.total), true],
        ['已核销', (x) => money(x.applied), true], ['已退款', (x) => money(x.refunded), true], ['未核销', (x) => money(x.unused), true], ['查看', (x) => open(x.id, '查看预收与历史')]]} />)}
      {panel('员工借款应收 · 已关联发放', <p>{'账面应收 ' + money(m.employee_advance_outstanding) + ' 元 · 与总账差额 ' + money(m.employee_advance_difference) + ' 元 · 原往来待核对 ' + m.employee_advance_source_problems + ' 项'}</p>,
        <Table rows={items(s.employee_advances)} cols={[
          ['发放原单', (x) => x.code], ['批准申请', (x) => x.request_code], ['实际付款日期', (x) => x.actual_on], ['记账日期', (x) => x.posting_date],
          ['账面应收', (x) => money(x.book_balance), true], ['待核对事项', (x) => items(x.source_problems).join('；')], ['查看', (x) => open(x.id, '查看原单')]]} />)}
      {panel('员工借款连续链路', <p>异常 {s.employee_advance_chain?.problem_count || 0} 项。只读串联批准申请、实际发放、员工应收及归还/核销/工资抵扣事实；原记录与历史报告继续保留。</p>,
        <Table rows={items(s.employee_advance_chain?.items)} cols={[
          ['发放凭证', (x) => x.code], ['申请编号', (x) => x.request_code], ['实际付款日期', (x) => x.actual_on], ['记账日期', (x) => x.posting_date], ['实际发放', (x) => money(x.funded), true],
          ['账面应收', (x) => money(x.book_balance), true], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证来源版本', (x) => version(x.journal_source_version)], ['阶段', (x) => x.stage],
          ['异常', (x) => problems(x, '当前来源可核对')], ['查看/导出', (x) => reports('/employee-advance-chain', x.id, params)]]} />, '/employee-advance-chain')}
      {panel('薪资汇总应付款', <p>工资净额未付 {money(m.payroll_outstanding)} 元 · 人员款项待缴 {money(m.payroll_withheld_outstanding)} 元 · 工资与总账差额 {money(m.payroll_payable_difference)} 元 · 待缴款与总账差额 {money(m.payroll_deductions_difference)} 元 · 其他扣款待结算 {money(m.payroll_other_outstanding)} 元 · 其他扣款与总账差额 {money(m.payroll_other_deductions_difference)} 元</p>,
        <Table rows={items(s.payroll)} cols={[
          ['入账单', (x) => x.code], ['核准汇总', (x) => x.release_code], ['工资月份', (x) => x.payroll_period], ['费用入账合计', (x) => money(x.expense_total), true],
          ['工资未付', (x) => money(x.salary_outstanding), true], ['人员款项待缴', (x) => money(x.withheld_outstanding), true], ['其他扣款待结算', (x) => money(x.other_outstanding), true],
          ['到账核对', (x) => (x.receipt_source_available === false ? '来源暂不可读' : String(x.receipt_linked_count || 0) + ' / ' + String(x.receipt_count || 0) + ' · ' + money(x.receipt_linked_net_paid || '0.00') + ' 元')],
          ['查看', (x) => open(x.id, '查看汇总')]]} />)}
      {panel('工资到账来源核对', <p>异常 {s.payroll_receipt_audit?.problem_count || 0} 项。{s.payroll_receipt_audit?.basis || ''}</p>, <Table rows={items(s.payroll_receipt_audit?.items)} cols={[
        ['工资入账', (x) => x.code], ['工资月份', (x) => x.payroll_period], ['来源可读', (x) => (x.available ? '是' : '否')], ['已核准到账', (x) => x.receipt_count],
        ['已关联', (x) => x.linked_count], ['未关联', (x) => x.unlinked_count], ['零净额', (x) => x.zero_net_count], ['已关联净额', (x) => money(x.linked_net_paid), true],
        ['未关联原因分布', (x) => Object.entries(x.unlinked_reasons || {}).map(([k, v]) => k + '：' + v + ' 条').join('；') || '—'], ['异常', (x) => problems(x)]]} />)}
      {panel('供应商退款来源核对', <p>异常 {s.supplier_refund_audit?.problem_count || 0} 项。{s.supplier_refund_audit?.basis || ''}</p>, <Table rows={items(s.supplier_refund_audit?.items)} cols={[
        ['退款单', (x) => x.code], ['日期', (x) => x.posting_date], ['金额', (x) => money(x.amount), true], ['供应商', (x) => (x.supplier_reference || {}).name || x.supplier_id || '—'],
        ['银行凭据', (x) => x.bank_reference || '—'], ['银行科目', (x) => x.bank_account || '—'], ['原付款', (x) => list(x.original_payment_codes, '、', '未关联')],
        ['原付款版本', (x) => list(x.original_payment_versions, '、', '—')], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证来源版本', (x) => version(x.journal_source_version)],
        ['异常', (x) => problems(x)], ['查看/导出', (x) => reports('/supplier-refund-audit', x.id, params)]]} />, '/supplier-refund-audit')}
      {panel('采购付款、退款与预付款核对', <p>异常 {purchasePayment.problem_count || 0} 项。付款 {money(purchasePayment.totals?.pay || '0.00')} 元 · 供应商退款 {money(purchasePayment.totals?.refund || '0.00')} 元 · 采购预付 {money(purchasePayment.totals?.purchase_advance || '0.00')} 元 · 预付款核销 {money(purchasePayment.totals?.purchase_advance_apply || '0.00')} 元。按应付明细、原付款、原资金关联、银行凭据和总账来源只读核对，不自动修复历史。</p>,
        <Table rows={top50(purchasePayment.items)} cols={[
          ['类型', (x) => x.kind], ['编号', (x) => x.code], ['日期', (x) => x.posting_date], ['状态', statusText], ['方向', (x) => x.direction], ['金额', (x) => money(x.amount), true],
          ['供应商', (x) => (x.supplier_reference || {}).name || x.supplier_id || '—'], ['银行凭据', (x) => x.bank_reference || '—'], ['退款对应原付款', (x) => list(x.refund_of_codes, '、', '—')],
          ['付款更正原单', (x) => x.correction_of_code || '—'], ['付款更正原版本', (x) => x.correction_of_version ?? '—'], ['原资金关联', (x) => list(x.native_cash_link_codes, '、', '未关联')],
          ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证来源版本', (x) => version(x.journal_source_version)], ['异常', (x) => problems(x)],
          ['查看/导出', (x) => reports('/purchase-payment-integrity', x.id, params)]]} />, '/purchase-payment-integrity')}
      {panel('采购冲销与反向凭证核对', <p>异常 {purchaseReversal.problem_count || 0} 项，其中跨期间更正 {items(purchaseReversal.items).filter((x: R) => x.cross_period).length} 项。核对采购原单、冲销申请、原凭证、反向凭证、来源版本和日期顺序；不自动补冲销或改写历史。</p>,
        <Table rows={top50(purchaseReversal.items)} cols={[...reversalCols('当前可核对', true), ['查看/导出', (x) => reports('/purchase-reversal-integrity', x.id, params)]]} />, '/purchase-reversal-integrity')}
      {panel('采购订单变更核对', <p>异常 {purchaseChange.problem_count || 0} 项，其中跨期间更正 {items(purchaseChange.items).filter((x: R) => x.cross_period).length} 项。核对原订单快照、申请版本、生效版本、独立审批、新报价和后续变更链；不自动重放变更。</p>,
        <Table rows={top50(purchaseChange.items)} cols={[
          ['变更单', (x) => x.code], ['原订单', (x) => x.order_code || x.order_id], ['状态', (x) => x.status], ['生效日期', (x) => x.effective_on], ['跨期间更正', (x) => (x.cross_period ? '是' : '否')],
          ['申请原版本', (x) => x.source_version || '—'], ['生效后版本', (x) => x.result_order_version || '—'], ['新报价', (x) => x.new_quotation_id || '无'], ['异常', (x) => problems(x)],
          ['查看/导出', (x) => reports('/purchase-change-integrity', x.id, params)]]} />, '/purchase-change-integrity')}
      {panel('采购非现金结算核对', <p>异常 {purchaseSettlement.problem_count || 0} 项。减免 {money(purchaseSettlement.totals?.reduce_due || '0.00')} 元 · 待收退款放弃 {money(purchaseSettlement.totals?.waive_refund || '0.00')} 元。按应付明细、累计余额、方向、来源版本和总账凭证只读核对。</p>,
        <Table rows={top50(purchaseSettlement.items)} cols={[
          ['差额单', (x) => x.code], ['原应付单', (x) => x.target_code], ['状态', (x) => x.status], ['日期', (x) => x.posting_date], ['方向', (x) => x.direction], ['金额', (x) => money(x.amount), true],
          ['核对编号', (x) => x.reference], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证来源版本', (x) => version(x.journal_source_version)], ['异常', (x) => problems(x)],
          ['查看/导出', (x) => reports('/purchase-settlement-integrity', x.id, params)]]} />, '/purchase-settlement-integrity')}
      {panel('销售来源完整性', <p>异常 {salesSource.problem_count || 0} 项。核对客户快照、订单版本、交付来源、发票/退回来源、收退款分配、库存流水、银行凭据和总账凭证；不自动修复销售或历史。</p>,
        <Table rows={top50(salesSource.items)} cols={[['类型', (x) => x.kind], ['编号', (x) => x.code], ['状态', (x) => x.status], ['发生日期', (x) => x.posting_date], ['读取版本', (x) => x.version],
          ['来源记录', (x) => list(x.source_ids, '、', '无')], ['异常', (x) => problems(x, '当前来源可核对')]]} />)}
      {panel('销售冲销完整性', <p>异常 {salesReversal.problem_count || 0} 项。核对原销售单、冲销申请、原总账凭证、反向凭证及其来源版本；不自动补冲销或改写历史。</p>,
        <Table rows={top50(salesReversal.items)} cols={reversalCols('当前冲销关系可核对', false)} />)}
      {panel('银行资金关联核对', <p>异常 {s.cash_link_audit?.problem_count || 0} 项。{s.cash_link_audit?.basis || ''}</p>, <Table rows={top50(s.cash_link_audit?.items)} cols={[
        ['类型', (x) => x.kind], ['编号', (x) => x.code], ['金额', (x) => money(x.amount), true], ['异常', (x) => problems(x)],
        ['查看/导出', (x) => reports('/cash-link-audit', x.id, new URLSearchParams({ date_from: query.dateFrom, date_to: query.dateTo }).toString())]]} />, '/cash-link-audit')}
      {panel('月度预算占用', <><p>额度覆盖所选月份的全部业务；归属筛选仅影响来源明细。这里显示当前占用，历史报表中的财务金额仍按原统计日期计算。</p><p>预算控制异常 {s.budget_control?.problem_count || 0} 项。{s.budget_control?.basis || ''}</p></>, <>
        <Table rows={items(s.budgets)} cols={[
          ['预算单号', (x) => x.code], ['月份', (x) => x.month], ['类型', (x) => x.purpose_label], ['总额', (x) => money(x.limit), true], ['承诺或待入账', (x) => money(x.reserved), true],
          ['已入账金额', (x) => money(x.recognized), true], ['当前占用', (x) => money(x.used), true], ['可用额度', (x) => money(x.remaining), true], ['筛选范围占用', (x) => money(x.selected_used), true],
          ['查看/导出', (x) => reports('/budget-control', x.id, params)]]} />
        {!items(s.budgets).length && <p>所选月份尚无已批准预算。请先编制、提交并审批预算，再执行对应额度控制。</p>}
      </>, '/budget-control')}
      {panel('凭证与总账完整性', <p>当前范围异常 {s.voucher_gl_integrity?.problem_count || 0} 项。系统按凭证借贷、来源原单、来源版本和总账明细逐笔核对，只读显示异常，不自动修复历史凭证；每条记录可打开对象详情并导出 Excel、中文报告或 Markdown。</p>,
        <Table rows={top50(s.voucher_gl_integrity?.items)} cols={[
          ['凭证', (x) => x.journal_code], ['日期', (x) => x.posting_date], ['来源', (x) => x.source_code], ['来源版本', (x) => version(x.source_version)], ['借方', (x) => money(x.debit), true],
          ['贷方', (x) => money(x.credit), true], ['分录/明细', (x) => String(x.entry_count || 0) + ' / ' + String(x.gl_entry_count || 0)], ['异常', (x) => problems(x)],
          ['查看/导出', (x) => reports('/voucher-gl-integrity', x.journal_id, params)]]} />, '/voucher-gl-integrity')}
      {panel('库存价值与流水完整性', <p>当前期间 {inventoryValuation.problem_count || 0} 项异常，核对 {inventoryValuation.movement_count || 0} 笔库存流水。系统重建批次余额、来源原单和存货科目变动，不自动修复历史库存或凭证；每条流水可打开对象详情并导出 Excel、中文报告或 Markdown。</p>,
        <Table rows={top50(inventoryValuation.items)} cols={[
          ['日期', (x) => x.posting_date], ['操作', (x) => x.operation], ['品目', (x) => (x.item_code || '') + ' · ' + (x.item_name || '')], ['仓库', (x) => x.warehouse_name],
          ['来源版本', (x) => (x.source_item_version ?? '—') + ' / ' + (x.source_warehouse_version ?? '—')], ['调入仓库版本', (x) => x.source_to_warehouse_version ?? '—'], ['批次', (x) => x.lot_id],
          ['数量', (x) => x.quantity], ['金额', (x) => money(x.value), true], ['来源单', (x) => x.source_code], ['总账凭证', (x) => x.journal_id || '未记账'],
          ['凭证来源版本', (x) => version(x.journal_source_version)], ['异常', (x) => problems(x)], ['查看/导出', (x) => reports('/inventory-valuation-integrity', x.id, params)]]} />, '/inventory-valuation-integrity')}
      {panel('库存更正来源完整性', <p>当前发现 {stockCorrection.problem_count || 0} 项异常。系统核对更正申请、原库存单取消关系、反向库存流水、反向凭证和替换库存单明细，不自动修复历史。</p>,
        <Table rows={top50(stockCorrection.items)} cols={[
          ['更正申请', (x) => x.code], ['原库存单', (x) => x.target_code], ['状态', (x) => x.status], ['日期', (x) => x.posting_date], ['原版本', (x) => x.target_version],
          ['结果版本', (x) => x.result_target_version], ['替换库存单', (x) => x.replacement_code || '尚未替换'], ['反向凭证', (x) => x.reversal_journal_id || '尚未冲销'],
          ['异常', (x) => problems(x, '当前更正来源可核对')]]} />)}
      {panel('财务结账完整性', <>
        <p>异常 {close.problem_count || 0} 项 · 试算平衡 {close.trial_balanced ? '通过' : '待核对'} · 管理报表差额 {close.statement_difference || '0.00'} 元 · 期末来源 {close.period_ready ? '可结账' : '待处理'} · 损益结转 {close.profit_close_count || 0} 份 · 结转凭证来源版本 {version(close.profit_close_journal_source_version)}。</p>
        <p>{list(close.problems, '；', '') || close.basis || '当前结账链路可核对'}</p>
        <p className="report-actions">结账前可将管理报表、损益结转、期末来源核对和异常清单保存为独立历史快照：
          <button type="button" onClick={() => links.saveReport?.()}>保存管理报表与期末依据</button>{' '}
          <button type="button" onClick={() => setDetail({ path: CHAIN_PATHS.close, id: close.month || query.dateTo.slice(0, 7), query: q })}>查看结账明细</button></p>
      </>, null, CHAIN_PATHS.close)}
      {panel('客户应收与退款', <p>应收未收 {money(m.receivable_outstanding)} 元 · 待退客户款 {money(m.customer_refund_due)} 元 · 与总账差额 {money(m.receivable_difference)} 元</p>,
        <Table rows={items(s.receivables)} cols={[
          ['交付单', (x) => x.code], ['客户', (x) => x.customer], ['到期日', (x) => x.due_date], ['交付金额', (x) => money(x.total), true], ['抵减', (x) => money(x.credit), true],
          ['已收净额', (x) => money(x.collected), true], ['非现金差额', (x) => money(x.settlement), true], ['应收未收', (x) => money(x.outstanding), true], ['待退款', (x) => money(x.refund_due), true],
          ['逾期天数', (x) => x.overdue_days, true], ['查看', (x) => open(x.id, '查看')]]} />)}
      {panel('报销应付款核对', <p>应付未付 {money(m.expense_outstanding)} 元 · 与总账差额 {money(m.expense_payable_difference)} 元</p>, <Table rows={items(s.expenses)} cols={[
        ['费用入账单', (x) => x.code], ['原报销单', (x) => x.native_claim_code], ['报销人', (x) => x.claimant], ['核准已入账费用', (x) => money(x.total), true],
        ['已入账付款净额', (x) => money(x.paid), true], ['应付未付', (x) => money(x.outstanding), true], ['查看', (x) => open(x.id, '查看')]]} />)}
      {panel('固定资产核对', <p>在用资产净值 {money(m.asset_net)} 元 · 原值与总账差额 {money(m.asset_cost_difference)} 元 · 累计折旧与总账差额 {money(m.asset_depreciation_difference)} 元</p>,
        <Table rows={items(s.assets)} cols={[
          ['资产编号', (x) => x.code], ['名称', (x) => x.title], ['原值', (x) => money(x.cost), true], ['累计折旧', (x) => money(x.depreciation), true], ['净值', (x) => money(x.carrying_value), true],
          ['状态', (x) => statusLabels[x.status] || '待核对'], ['查看', (x) => open(x.id, '查看卡片')]]} />)}
      {panel('资产盘点状态', <p>盘点批次 {m.asset_inventory_batches || 0} 个 · 进行中 {m.asset_inventory_open || 0} 个 · 未解决差异 {m.asset_inventory_unresolved || 0} 项。这里读取原生盘点记录，不会自动改写资产台账。</p>,
        <Table rows={items(s.asset_inventories)} cols={[
          ['盘点批次', (x) => x.title], ['开始日期', (x) => x.started_on], ['截止日期', (x) => x.finished_on || x.due],
          ['状态', (x) => (x.status === 'open' ? '进行中' : x.status === 'closed' ? '已结束' : '已取消')], ['资产数', (x) => x.asset_count, true], ['已盘点', (x) => x.counted_count, true],
          ['差异数', (x) => x.mismatch_count, true], ['未解决差异', (x) => x.unresolved_count, true]]} />)}
      {panel('职能冲销与反向凭证核对', <p>异常 {financeReversal.problem_count || 0} 项。覆盖报销、资产、工资、服务履约、资金归属和非现金结算，核对原单版本、已批准冲销申请、原总账凭证、反向凭证及其来源版本；不自动补冲销或改写历史。</p>,
        <Table rows={top50(financeReversal.items)} cols={reversalCols('当前冲销关系可核对', false, '职能类型')} />)}
      {panel('员工借款来源完整性', <p>异常 {employeeAdvanceSource.problem_count || 0} 项，其中申请结构异常 {employeeAdvanceSource.application_problem_count || m.employee_advance_application_problems || 0} 项。核对员工借款申请、原件、版本关系、批准封存、原生员工应收、实际发放、旧借款采用绑定、来源指纹、原件和凭证来源版本；未明确关联的旧借款只显示待核对，不自动新增债权。</p>,
        <Table rows={top50(employeeAdvanceSource.items)} cols={[
          ['类型', (x) => x.kind], ['绑定或原单号', (x) => x.code], ['状态', (x) => x.status], ['日期', (x) => x.posting_date || '—'], ['原生借款ID', (x) => x.loan_id || '—'],
          ['员工ID', (x) => x.employee_id || '—'], ['总账凭证', (x) => x.journal_id || '未记账'], ['凭证来源版本', (x) => version(x.journal_source_version)],
          ['来源记录', (x) => list(x.source_ids, '、', '无')], ['异常', (x) => problems(x, '当前来源可核对')],
          ['操作', (x) => (operator && x.kind === 'unmapped' && x.loan_id
            ? <button type="button" onClick={() => links.employeeAdvanceAdopt?.(x.loan_id)}>采用旧借款</button> : '—')]]} />)}
    </div>
  );
}

/** Original/reversal voucher columns shared by the purchase, sales and finance reversal panels. */
function reversalCols(empty: string, crossPeriod: boolean, kindLabel = '类型'): Col[] {
  return [
    [kindLabel, (x) => x.kind], ['原单号', (x) => x.code], ['状态', (x) => x.status], ['原日期', (x) => x.posting_date || '—'], ['冲销日期', (x) => x.void_posting_date || '—'],
    ...(crossPeriod ? [['跨期间更正', (x: R) => (x.cross_period ? '是' : '否')] as Col] : []),
    ['原凭证', (x) => x.journal_id || '无'], ['原凭证来源版本', (x) => version(x.journal_source_version)], ['反向凭证', (x) => x.reversal_journal_id || '无'],
    ['反向凭证来源版本', (x) => version(x.reversal_journal_source_version)], ['异常', (x) => problems(x, empty)],
  ];
}
