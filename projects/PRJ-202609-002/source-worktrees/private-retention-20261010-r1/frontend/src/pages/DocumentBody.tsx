import type { ReactNode } from 'react';
import type { BusinessRecord } from '../lib/api';
import { amountOf, kindOf, money, recordState } from './BusinessDocuments';

/** Kinds whose body React renders; every other kind keeps the classic documentBody(). */
export const REACT_BODY_KINDS = new Set([
  // procurement chain
  'requisition', 'quotation', 'order', 'receipt', 'return', 'bill', 'payment',
  // sales chain
  'customer', 'sale_quotation', 'sale_order', 'sale_order_change', 'sale_advance', 'sale_advance_apply',
  'sale_delivery', 'sale_invoice', 'sale_return', 'sale_collection',
]);

type Data = Record<string, unknown>;
type Ref = { name?: string } | null | undefined;
type Line = Data & { references?: Record<string, Ref> };

/** Classic `(v||'')` chains: falsy values (including 0) read as empty. */
const s = (value: unknown) => (value ? String(value) : '');
/** Classic `td(v)`: empty only for null/undefined. */
const cell = (value: unknown) => (value === null || value === undefined ? '—' : String(value));
export const refLabel = (refs: Record<string, Ref> | undefined) =>
  Object.values(refs ?? {}).filter(Boolean).map((x) => (x as { name?: string }).name).join(' · ');

export interface Balance { total: unknown; paid: unknown; credit: unknown; settlement: unknown; outstanding: unknown; refund_due: unknown }

function Table({ headers, rows, numeric = [] }: { headers: string[]; rows: unknown[][]; numeric?: number[] }) {
  return (
    <div className="business-table-wrap">
      <table className="business-table">
        <thead><tr>{headers.map((h) => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan={headers.length}>暂无符合条件的记录。</td></tr>}
          {rows.map((row, i) => (
            <tr key={i}>{row.map((v, j) => <td key={j} className={numeric.includes(j) ? 'business-number' : undefined}>{v as ReactNode}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const STOCK_OPERATIONS: Record<string, string> = { issue: '领用', loss: '盘亏', transfer: '调拨', gain: '盘盈', opening: '期初登记' };
// sale_advance prints its own direction line (客户预收登记 / 原客户预收退款).
const NO_DIRECTION = ['sale_advance', 'service_accrual', 'service_credit', 'obligation_cash', 'service_advance_apply', 'purchase_advance',
  'settlement_adjustment', 'native_cash_journal', 'native_cash_link'];

function directionLabel(k: string, d: Data) {
  const refund = d.direction === 'refund';
  if (k === 'payroll_settlement') {
    const liability = ({ salary: '工资净额', withheld: '人员待缴款', other_deductions: '其他扣款待结算' } as Record<string, string>)[s(d.liability)];
    return s(liability) + (refund ? '收回' : '付款登记');
  }
  if (k === 'sale_collection') return refund ? '客户退款登记' : '客户收款登记';
  if (k === 'expense_settlement') return refund ? '报销退款入账' : '报销付款入账';
  return refund ? '供应商退款登记' : '采购付款登记';
}

export interface DocumentBodyProps {
  record: BusinessRecord;
  balance?: Balance | null;
  cashPosition?: { advance: unknown } | null;
  statusLabels: Record<string, string>;
  actionLabels: Record<string, string>;
}

/** Port of the classic documentBody() for the procurement chain; same facts, order and wording. */
export function DocumentBody({ record: row, balance, cashPosition, statusLabels, actionLabels }: DocumentBodyProps) {
  const d = row.data as Data & {
    created_by?: { display_name?: string; username?: string }; customer?: { code: string; name: string };
    references?: Record<string, Ref>; lines?: Line[]; entries?: Data[]; allocations?: Data[];
    approval?: { display_name?: string; username?: string };
  };
  const k = kindOf(row);
  const date = s(d.posting_date) || s(d.effective_on) || s(d.order_date) || s(d.requested_date) || s(d.quoted_on)
    || s(d.quoted_date) || s(d.month) || '—';
  const amount = amountOf(row);
  const supplierRefund = k === 'payment' && d.direction === 'refund';

  return (
    <>
      <dl className="business-facts">
        <div><dt>单据编号</dt><dd>{s(d.code)}</dd></div>
        <div><dt>办理状态</dt><dd>{recordState(row, statusLabels)}</dd></div>
        <div><dt>登记人</dt><dd>{d.created_by?.display_name || d.created_by?.username || '—'}</dd></div>
        <div><dt>业务日期</dt><dd>{date}</dd></div>
      </dl>
      {Boolean(d.title) && <h3>{s(d.title)}</h3>}
      {Boolean(d.name) && <h3>{s(d.name)}</h3>}
      {d.accounting_effect === 'no_amount' && <p>本次未产生金额变动，原单、数量和办理记录已保留。</p>}
      {d.customer && <p>客户：{d.customer.code + ' · ' + d.customer.name}</p>}
      {k === 'sale_quotation' && <p>报价有效期至：{s(d.valid_until) || '待核对'}</p>}
      {Boolean(d.quotation_id) && <p>来源销售报价：{s(d.quotation_code) || s(d.quotation_id)} · 保存报价版本 {s(d.quotation_version) || '—'}</p>}
      {d.references && <p>{refLabel(d.references)}</p>}
      {Boolean(d.invoice_number) && <p>发票或结算单号：{s(d.invoice_number)} · 到期日 {s(d.due_date)}</p>}
      {Boolean(d.delivery_reference) && <p>送货单号：{s(d.delivery_reference)} · 来源订单 {s(d.order_code)}</p>}
      {Boolean(d.target_code) && <p>原单：{s(d.target_code)}</p>}
      {Boolean(d.bank_reference) && <p>资金凭据编号：{s(d.bank_reference)}</p>}
      {k === 'sale_advance' && (
        <p>办理类型：{d.direction === 'refund' ? '原客户预收退款' : '客户预收登记'}
          {d.advance_code ? ' · 原预收 ' + s(d.advance_code) + ' · 原预收版本 ' + (s(d.advance_version) || '—') : ''}</p>)}
      {k === 'sale_advance_apply' && (
        <>
          <p>原客户预收：{s(d.advance_code) || s(d.advance_id)} · 交付应收：{s(d.delivery_code) || s(d.delivery_id)} · 预收版本 {s(d.advance_version) || '—'} · 交付版本 {s(d.delivery_version) || '—'}</p>
          <p>本次只转出客户预收并核销交付应收，不新增银行资金。</p>
        </>)}
      {Boolean(d.native_claim_code) && <p>原报销申请：{s(d.native_claim_code)} · 报销人 {s(d.claimant)}</p>}
      {Boolean(d.native_cash_reference) && <p>实际资金凭据：{s(d.native_cash_reference)} · 原账户 {s(d.native_cash_account)}</p>}
      {Boolean(d.release_code) && <p>核准薪资汇总：{s(d.release_code)} · 工资月份 {s(d.payroll_period)}</p>}
      {Boolean(d.native_obligation_code) && (
        <p>原公司往来：{s(d.native_obligation_code)} · 对方 {s(d.party_name)} · {d.direction === 'payable' ? '应付' : '应收'}</p>)}
      {Boolean(d.direction) && !NO_DIRECTION.includes(k) && <p>办理类型：{directionLabel(k, d)}</p>}
      {Boolean(d.return_reference) && (
        <p>退回凭据：{s(d.return_reference)}{d.credit_reference ? ' · 红字或抵减凭据 ' + s(d.credit_reference) : ''}</p>)}
      {Boolean(d.operation) && (
        <p>{k === 'budget_usage' ? '预算办理：' + (actionLabels[s(d.operation)] || '业务办理')
          : '库存办理：' + (STOCK_OPERATIONS[s(d.operation)] || '库存核对')}</p>)}
      {Boolean(d.asset_code) && <p>资产编号：{s(d.asset_code)}</p>}
      {balance && (
        <div className="business-metrics">
          {([['原单总额', balance.total], ['实际资金与预付核销净额', balance.paid], ['退货抵扣', balance.credit],
            ['非现金结算差额', balance.settlement], ['未付', balance.outstanding], ['待退款', balance.refund_due]] as const)
            .map(([name, n]) => <div key={name}><span>{name}（元）</span><strong>{money(n)}</strong></div>)}
        </div>
      )}
      {d.lines && (
        <Table headers={['品目或来源', '数量', '未税单价', '未税金额', '税额', '关联依据']} numeric={[1, 2, 3, 4]}
          rows={d.lines.map((x) => [
            s(x.item_name) || s(x.receipt_code) || '业务明细',
            s(x.quantity) + ' ' + s(x.unit),
            s(x.unit_price) || '—',
            s(x.net) || s(x.inventory_net) || '—',
            s(x.tax) || '—',
            s(x.receipt_code) || refLabel(x.references) || '—',
          ])} />
      )}
      {cashPosition && <p>当前未核销的原预付或预收 {money(cashPosition.advance)} 元</p>}
      {d.entries && (
        <Table headers={['摘要', '科目', '借方（元）', '贷方（元）']} numeric={[2, 3]}
          rows={d.entries.map((x) => [cell(x.summary), cell(x.account), money(x.debit), money(x.credit)])} />
      )}
      {d.allocations && (
        <>
          {k === 'payment' && Boolean(d.correction_of) && (
            <p>付款更正原单：{s(d.correction_of_code) || s(d.correction_of)} · 原版本 {String(d.correction_of_version ?? '历史缺来源版本')}。原付款必须先完成批准冲销并保留反向凭证。</p>)}
          <Table headers={[k === 'sale_collection' ? '交付应收单号' : '应付单号', '金额（元）', ...(supplierRefund ? ['退款对应的原付款'] : [])]}
            numeric={[1]}
            rows={d.allocations.map((x) => [
              cell(x.delivery_code || x.bill_code), money(x.amount),
              ...(supplierRefund ? [x.refund_of
                ? <button type="button" data-biz="open" data-id={s(x.refund_of)}>{s(x.refund_of_code) || '查看原付款'}</button>
                : '历史退款未指定原付款'] : []),
            ])} />
        </>
      )}
      {amount && <p className="business-total">单据总额：{money(amount)} 元</p>}
      {d.approval && <p>审批人：{d.approval.display_name || d.approval.username} · {s(d.approval_reason) || '已核对并批准'}</p>}
      {Boolean(d.reason || d.note || d.last_reason) && <p>说明：{s(d.last_reason) || s(d.reason) || s(d.note)}</p>}
    </>
  );
}
