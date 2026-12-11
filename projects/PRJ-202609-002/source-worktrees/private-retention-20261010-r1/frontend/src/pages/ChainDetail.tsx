import { useEffect, useState } from 'react';
import { chainDetail, chainDetailUrl } from '../lib/api';
import { message } from './PeopleTime';

/**
 * 业务办理 · 链路明细 (replaces openPurchaseChain / openSalesChain / openExpenseChain / openAssetChain /
 * openPayrollChain / openServiceChain / openFinancialClose in web/office_business.js). Read-only:
 * one reconstructed chain object for the current overview period, shown under its overview panel,
 * with the same rows, wording and Excel / 中文报告 / Markdown snapshot links as the classic dialogs.
 */
export type ChainKind = 'purchase' | 'sales' | 'expense' | 'asset' | 'payroll' | 'service' | 'close';
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type R = Record<string, any>;
type Row = [string, unknown];

const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const journalVersion = (x: R) => (x.journal_id || '未记账') + '：' + (x.version ?? '历史缺来源版本');
const versionsOf = (values: unknown[]) => values.filter(Boolean).map((x) => journalVersion(x as R)).join('、') || '—';
const current = (item: R, fallback = '当前可核对') => item.problems || [fallback];

const SPECS: Record<ChainKind, {
  path: string; title: string; code: (item: R) => unknown; basis: string; note: string; rows: (item: R, month: string) => Row[];
}> = {
  purchase: {
    path: '/purchase-chain', title: '采购订单链路', code: (i) => i.order_code,
    basis: '按采购需求、报价、订单、收货库存、退货、应付、付款和总账凭证只读重建。',
    note: '下载为当前统计区间的只读链路快照，原单和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.source_versions || {}, jv = i.journal_source_versions || {};
      const journalVersions = [...(jv.receipt ? [journalVersion(jv.receipt)] : []),
        ...[...arr(jv.bills), ...arr(jv.payments), ...arr(jv.returns), ...arr(jv.advances)].map((x) => journalVersion(x as R))].join('、') || '—';
      const versions = [v.requisition, v.quotation, v.order, ...arr(v.changes), v.receipt, ...arr(v.returns), ...arr(v.bills), ...arr(v.payments),
        ...arr(v.pending_payments), ...arr(v.advances), ...arr(v.advance_applications)].filter(Boolean)
        .map((x) => ((x as R).code || (x as R).id || '未命名') + '：' + ((x as R).version ?? '历史缺来源版本')).join('、') || '—';
      return [['采购需求', i.requisition_code || '无需求'], ['供应商报价', i.quotation_code || '无报价'], ['采购订单', i.order_code], ['订单变更', i.change_codes],
        ['收货单', i.receipt_code || '未收货'], ['退货单', i.return_codes], ['库存流水', [...arr(i.stock_move_ids), ...arr(i.return_stock_move_ids)]],
        ['应付发票', i.bill_codes], ['付款登记', i.payment_codes], ['付款资金凭据', i.payment_references],
        ['预付与核销', [...arr(i.advance_codes), ...arr(i.advance_application_codes)]],
        ['收货 / 退货 / 净收 / 开票数量', [i.receipt_quantity, i.returned_quantity, i.net_receipt_quantity, i.billed_quantity].join(' / ')],
        ['收货净额', i.received_value], ['应付含税', i.billed_total], ['已付款净额', i.paid_total], ['三单匹配', i.three_way_status],
        ['总账凭证', [j.receipt, ...arr(j.bills), ...arr(j.payments), ...arr(j.returns), ...arr(i.advance_journal_ids)].filter(Boolean)],
        ['凭证来源版本', journalVersions], ['来源版本快照', versions], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  sales: {
    path: '/sales-chain', title: '销售订单链路', code: (i) => i.order_code,
    basis: '按订单、交付、发票、退回、收退款、库存流水和总账凭证只读重建。',
    note: '下载为当前统计区间的只读销售链路快照，原订单、交付、发票、收退款、凭证和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.journal_source_versions || {};
      return [['销售订单', i.order_code], ['客户', i.customer], ['交付单', i.delivery_code || '未交付'], ['订单变更', i.change_codes], ['销售发票', i.invoice_codes],
        ['销售退回', i.return_codes], ['客户收退款', i.collection_codes], ['资金凭据', i.collection_references],
        ['交付 / 退回 / 开票数量', [i.delivery_quantity, i.returned_quantity, i.invoiced_quantity].join(' / ')],
        ['交付金额', i.delivered_value], ['退回金额', i.returned_value], ['开票金额', i.invoiced_total], ['收退款净额', i.collected_total], ['应收未收', i.outstanding],
        ['总账凭证', [j.delivery, ...arr(j.returns), ...arr(j.collections)].filter(Boolean)],
        ['凭证来源版本', versionsOf([v.delivery, ...arr(v.returns), ...arr(v.collections)])], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  expense: {
    path: '/expense-chain', title: '报销连续链路', code: (i) => i.code,
    basis: '按原报销申请、费用入账、付款/退款、原资金归属和总账凭证只读重建。',
    note: '下载为当前统计区间的只读报销链路快照，原申请、付款/退款、凭证和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.journal_source_versions || {};
      return [['费用入账', i.code], ['原报销申请', i.native_claim_code || i.native_claim_id], ['原报销申请版本', i.native_claim_version], ['报销人', i.claimant],
        ['申请名称', i.title], ['核准金额', i.total], ['付款合计', i.payment_total], ['退款合计', i.refund_total], ['已付款净额', i.paid], ['应付未付', i.outstanding],
        ['资金登记', i.settlement_codes], ['资金凭据', i.payment_references], ['总账凭证', [j.accrual, ...arr(j.settlements)].filter(Boolean)],
        ['凭证来源版本', versionsOf([v.accrual, ...arr(v.settlements)])], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  asset: {
    path: '/asset-chain', title: '固定资产链路', code: (i) => i.code,
    basis: '按资本化、折旧、处置和总账凭证只读重建。',
    note: '下载固定资产链路只读快照，原记录、审批、凭证和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.journal_source_versions || {};
      return [['资产编号', i.code], ['资产名称', i.title], ['资本化单', i.acquisition_code], ['折旧单', i.depreciation_codes], ['处置单', i.disposal_code],
        ['资产原值', i.cost], ['累计折旧', i.depreciation], ['账面净值', i.carrying_value], ['处置收入', i.disposal_proceeds],
        ['总账凭证', [j.acquisition, ...arr(j.depreciation), ...arr(j.disposal)].filter(Boolean).join('、') || '未登记'],
        ['凭证来源版本', versionsOf([v.acquisition, ...arr(v.depreciation), ...arr(v.disposal)])], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  payroll: {
    path: '/payroll-chain', title: '工资连续链路', code: (i) => i.code,
    basis: '按核准汇总、工资费用、付款/收回和总账凭证只读重建；不展示员工明细。',
    note: '下载工资链路只读快照，原记录、审批、凭证和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.journal_source_versions || {};
      return [['工资入账', i.code], ['核准汇总', i.release_code], ['工资月份', i.payroll_period], ['工资净额应付', i.net_due], ['待缴应付', i.withheld_due],
        ['其他扣款应付', i.other_due], ['工资已付', i.salary_paid], ['待缴已付', i.withheld_paid], ['其他扣款已付', i.other_paid], ['资金登记', i.settlement_codes],
        ['重复资金凭据', i.duplicate_payment_references], ['总账凭证', [j.accrual, ...arr(j.settlements)].filter(Boolean).join('、') || '未登记'],
        ['凭证来源版本', versionsOf([v.accrual, ...arr(v.settlements)])], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  service: {
    path: '/service-chain', title: '服务履约链路', code: (i) => i.code,
    basis: '按原公司往来、实际履约、抵减、资金、预付款核销、非现金差额和总账凭证只读重建。',
    note: '下载服务履约链路只读快照，原记录、审批、凭证和历史报告不变。',
    rows: (i) => {
      const j = i.journal_ids || {}, v = i.journal_source_versions || {};
      return [['履约单', i.code], ['原公司往来', i.native_obligation_code], ['对方', i.party], ['方向', i.direction === 'payable' ? '应付' : '应收'], ['履约名称', i.title],
        ['履约金额', i.total], ['抵减', i.credit], ['已结算资金', i.paid], ['非现金差额', i.settlement], ['未结净额', i.outstanding], ['抵减单', i.credit_codes],
        ['资金单', i.cash_codes], ['预付核销', i.advance_codes],
        ['总账凭证', [j.accrual, ...arr(j.credits), ...arr(j.cash), ...arr(j.advances), ...arr(j.settlements)].filter(Boolean).join('、') || '未登记'],
        ['凭证来源版本', versionsOf([v.accrual, ...arr(v.credits), ...arr(v.cash), ...arr(v.advances), ...arr(v.settlements)])], ['链路状态', i.stage], ['待核对', current(i)]];
    },
  },
  close: {
    path: '/financial-close-integrity', title: '财务结账完整性', code: (i) => i.month,
    basis: '按试算平衡、管理报表、损益结转、期末来源和银行核对只读重建。',
    note: '下载当前结账区间的只读快照，原凭证、报表、审批和历史报告不变。',
    rows: (i, month) => {
      const statements = i.financial_statements || {};
      return [['结账月份', i.month || month], ['试算平衡', i.trial_balanced ? '通过' : '待核对'], ['管理报表差额', i.statement_difference],
        ['期末来源', i.period_ready ? '可结账' : '待处理'], ['损益结转', i.profit_close_count],
        ['结转凭证来源版本', i.profit_close_journal_source_version ?? '历史缺来源版本'], ['资产负债表', statements.balance_sheet || '—'],
        ['损益表', statements.profit_loss || '—'], ['银行核对', i.bank_reconciliation || {}], ['待核对', current(i, '当前结账链路可核对')]];
    },
  },
};

/** Same text as the classic dialogs: lists join with 、, objects (financial close) print as JSON, missing values as —. */
function text(value: unknown, json: boolean): string {
  if (Array.isArray(value)) return value.join('、');
  if (json && value && typeof value === 'object') return JSON.stringify(value);
  return value === null || value === undefined ? '—' : String(value);
}

const FORMATS = [['xlsx', '下载 Excel'], ['html', '下载中文报告'], ['md', '下载 Markdown']] as const;

export function ChainDetail({ kind, id, query, onClose }: {
  kind: ChainKind;
  /** Chain object id; the closing month for `close`. */
  id: string;
  /** date_from, date_to and the overview filters. */
  query: string;
  onClose?: () => void;
}) {
  const spec = SPECS[kind];
  const [result, setResult] = useState<R | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const abort = new AbortController();
    setResult(null); setError('');
    chainDetail(spec.path, id, query, abort.signal).then(setResult).catch((err) => {
      if ((err as Error).name !== 'AbortError') setError(message(err, '链路明细暂时无法读取，请刷新重试。'));
    });
    return () => abort.abort();
  }, [spec.path, id, query]);

  const item: R = result?.item || {};
  const label = spec.title + ' · ' + String(spec.code(item) || id);
  return (
    <section className="panel business-chain-detail" aria-label={result ? label : spec.title}>
      <h3>{result ? label : spec.title}</h3>
      {onClose && <p><button type="button" onClick={onClose}>收起链路明细</button></p>}
      {error && <p className="react-error" role="alert">{error}</p>}
      {!result && !error && <p className="muted">正在读取链路明细…</p>}
      {result && <>
        <p className="report-actions">
          {FORMATS.map(([format, text], i) => (
            <span key={format}>{i > 0 && ' · '}<a className="button secondary" download href={chainDetailUrl(spec.path, id, query, format)}>{text}</a></span>
          ))}
          <span className="muted"> {spec.note}</span>
        </p>
        <p>统计区间：{result.date_from} 至 {result.date_to}</p>
        <p>{(kind === 'close' ? item.basis : result.basis) || spec.basis}</p>
        <table className="business-table"><tbody>
          {spec.rows(item, id).map(([name, value]) => <tr key={name}><th scope="row">{name}</th><td>{text(value, kind === 'close')}</td></tr>)}
        </tbody></table>
      </>}
    </section>
  );
}

export const CHAIN_PATHS = Object.fromEntries(Object.entries(SPECS).map(([k, s]) => [k, s.path])) as Record<ChainKind, string>;
