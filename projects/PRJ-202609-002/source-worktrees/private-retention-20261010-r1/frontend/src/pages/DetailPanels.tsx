/* eslint-disable @typescript-eslint/no-explicit-any */
import type { ReactNode } from 'react';
import { money } from './BusinessDocuments';
import { refLabel } from './DocumentBody';

/** Kind-specific panels under a business record body (ported from the classic showDetail). */
type R = Record<string, any>;
const ASSET_STATES: Record<string, string> = { available: '可领用', loaned: '领用中', repair: '维修中', lost: '已核准丢失', disposed: '已处置' };
const BUDGET_DECISIONS: Record<string, string> = { pass: '预算预检通过', blocked: '预算不足，提交或审批会被拦截', no_budget: '暂无已批准采购预算', not_applicable: '订单不再占用预算' };

function Table({ head, rows, numeric = [] }: { head: string[]; rows: ReactNode[][]; numeric?: number[] }) {
  return (
    <div className="business-table-wrap"><table className="business-table">
      <thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>
        {rows.length ? rows.map((row, i) => (
          <tr key={i}>{row.map((v, j) => <td key={j} className={numeric.includes(j) ? 'business-number' : undefined}>{v ?? '—'}</td>)}</tr>
        )) : <tr><td colSpan={head.length}>暂无符合条件的记录。</td></tr>}
      </tbody>
    </table></div>
  );
}

export function DetailPanels({ detail, assetActionLabels = {} }: { detail: R; assetActionLabels?: Record<string, string> }) {
  const d: R = detail.record?.data ?? {};
  const sources = (rows: R[] = []) => (
    <Table head={['来源单号', '原单日期', '分配归属', '承诺或待入账', '已入账金额', '占用', '计入依据', '查看']} numeric={[3, 4, 5]}
      rows={rows.map((x) => [x.source_code, x.source_date, x.allocation_title, money(x.reserved), money(x.recognized), money(x.amount), x.basis,
        <button key="o" type="button" data-biz="open" data-id={x.source_id}>查看原单</button>])} />
  );
  const sp = detail.service_positions as R[] | undefined, pa = detail.purchase_advance_position as R | undefined, pb = detail.purchase_budget_preview as R | undefined;
  const pay = detail.payroll_balance as R | undefined, bp = detail.budget_position as R | undefined, bu = detail.budget_usage as R | undefined;
  const sm = detail.stock_movement as R | undefined, rc = detail.receivable as R | undefined, sa = detail.sale_advance_position as R | undefined;
  const na = detail.native_asset?.data as R | undefined;
  return (
    <div className="business-detail-panels">
      {sp && <section><h3>分期履约与会计资金核对</h3>
        <Table head={['原分期', '到期日', '核准金额', '抵减', '实际资金与预付核销净额', '非现金差额', '未结净额', '待付或待收', '待退款']} numeric={[2, 3, 4, 5, 6, 7, 8]}
          rows={sp.map((x) => [x.term_key, x.due_date, money(x.gross), money(x.credit), money(x.paid), money(x.settlement), money(x.balance), money(x.outstanding), money(x.refund_due)])} />
      </section>}
      {pa && <section><h3>原采购预付款核对</h3>
        <Table head={['原预付金额', '累计核销', '已关联未用款退回', '已关联核销款退回', '账面未用']} numeric={[0, 1, 2, 3, 4]}
          rows={[[money(d.total), money(pa.applied), money(pa.refunded_unused), money(pa.refunded_applied), money(pa.unused)]]} />
      </section>}
      {pb && <section><h3>采购预算预检</h3>
        <p>{BUDGET_DECISIONS[pb.decision] || '待核对'} · {pb.month || ''} · {pb.basis || ''}</p>
        <Table head={['预算单号', '预算版本', '控制总额', '当前占用', '可用额度', '本订单占用', '异常']} numeric={[2, 3, 4, 5]}
          rows={(pb.plans || []).map((x: R) => [x.code, x.version, money(x.limit), money(x.used), money(x.remaining), money(x.matched_amount), (x.violations || []).join('；') || '当前可核对'])} />
        {pb.problems?.length > 0 && <p className="muted">{pb.problems.join('；')}</p>}
      </section>}
      {pay && <section><h3>工资及待缴款核对</h3>
        <Table head={['款项', '核准应付', '已付或已缴净额', '尚未结清']} numeric={[1, 2, 3]}
          rows={[['工资净额', pay.salary_due, pay.salary_paid, pay.salary_outstanding], ['人员待缴款', pay.withheld_due, pay.withheld_paid, pay.withheld_outstanding]]
            .map(([n, a, b, c]) => [n, money(a), money(b), money(c)])} />
      </section>}
      {bp && <section><h3>额度核对</h3>
        <p>{bp.basis}</p>
        <p>总额 {money(bp.limit)} 元 · 当前占用 {money(bp.used)} 元 · 可用 {money(bp.remaining)} 元</p>
        <Table head={['分配名称', '归属范围', '分配额度', '占用', '可用']} numeric={[2, 3, 4]}
          rows={(bp.lines || []).map((x: R) => [x.title, refLabel(x.references), money(x.limit), money(x.used), money(x.remaining)])} />
        {sources(bp.sources)}
      </section>}
      {bu && <section><h3>当时保存的占用依据</h3>
        <p>总额 {money(bu.limit)} 元 · 占用 {money(bu.used)} 元 · 可用 {money(bu.remaining)} 元 · 保存时间 {d.recorded_at}</p>
        {sources(bu.sources)}
      </section>}
      {sm && <section><h3>实物流转</h3>
        <p>{sm.item_code + ' · ' + sm.item_name} · {sm.warehouse}</p>
        <Table head={['日期', '数量变动', '账面金额变动', '来源单']} numeric={[1, 2]} rows={[[d.posting_date, d.quantity + ' ' + sm.unit, money(d.value), d.source_code]]} />
        {d.value === '0.00' && <p>本次只变动实物数量，未改变账面金额。</p>}
      </section>}
      {rc && <div className="business-metrics">
        {[['交付应收', rc.total], ['退回抵减', rc.credit], ['已收净额', rc.collected], ['非现金结算差额', rc.settlement], ['应收未收', rc.outstanding], ['待退款', rc.refund_due]]
          .map(([label, value]) => <div key={label}><span>{label}（元）</span><strong>{money(value)}</strong></div>)}
      </div>}
      {sa && <section><h3>客户预收余额核对</h3>
        <Table head={['原预收金额', '已核销', '已退款', '未核销']} numeric={[0, 1, 2, 3]} rows={[[money(sa.total), money(sa.applied), money(sa.refunded), money(sa.unused)]]} />
      </section>}
      {na && <section><h3>资产实物台账</h3>
        <p>当前状态：{ASSET_STATES[na.status] || '待核对'} · 位置 {na.location || '未登记'}</p>
        <Table head={['日期', '办理事项', '经办人', '说明']}
          rows={(na.asset_history || []).map((h: R) => [h.occurred_on || h.at, assetActionLabels[h.action] || ({ fulfill: '验收入库' } as Record<string, string>)[h.action] || '资产变更',
            h.actor_identity?.display_name || h.actor, h.note])} />
      </section>}
    </div>
  );
}
