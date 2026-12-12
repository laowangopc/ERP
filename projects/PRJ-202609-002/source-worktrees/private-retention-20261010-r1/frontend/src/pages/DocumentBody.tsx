import type { BusinessRecord } from '../lib/api';
import { amountOf, kindOf, money, recordState } from './BusinessDocuments';
import { Table } from './BusinessTable';
import { CashBody } from './CashAccountingForm';
import { ConclusionBody } from './ObligationConclusionForm';

/** Kinds whose extra body section still comes from another classic module (via `moduleBody`). */
export const MODULE_BODY_KINDS = new Set(['period_source_review', 'period_source_receipt']);

type Data = Record<string, unknown>;
type Ref = { name?: string } | null | undefined;
type Line = Data & { references?: Record<string, Ref> };

/** Classic `(v||'')` chains: falsy values (including 0) read as empty. */
const s = (value: unknown) => (value ? String(value) : '');
/** Classic `esc(v)`: empty only for null/undefined (0 prints). */
const e = (value: unknown) => (value === null || value === undefined ? '' : String(value));
/** Classic `td(v)`: empty only for null/undefined. */
const cell = (value: unknown) => (value === null || value === undefined ? '—' : String(value));
export const refLabel = (refs: Record<string, Ref> | undefined) =>
  Object.values(refs ?? {}).filter(Boolean).map((x) => (x as { name?: string }).name).join(' · ');

export interface Balance { total: unknown; paid: unknown; credit: unknown; settlement: unknown; outstanding: unknown; refund_due: unknown }


const BUDGET_PURPOSES: Record<string, string> = { purchase: '采购承诺', expense: '费用入账' };
const SETTLEMENT_REASONS: Record<string, string> = { rounding: '结算抹零', agreement: '结算协议减免', uncollectible: '经核准不再追收' };
const CASH_DIRECTIONS: Record<string, string> = { payment: '付款', receipt: '收款', refund_in: '付款收回', refund_out: '退回收款' };
// Kinds whose lines get their own table (or none) instead of the generic 品目或来源 table.
const OWN_LINES = ['service_accrual', 'service_credit', 'expense_accrual', 'asset_depreciation', 'budget', 'budget_adjustment', 'profit_close',
  'stock_document', 'stock_correction', 'order_change', 'settlement_adjustment', 'expense_commitment', 'obligation_conclusion'];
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
  /** Labels of native asset actions (OfficeBusinessForms.assetActions). */
  assetActionLabels?: Record<string, string>;
  /** Escaped HTML another classic module renders for its own kinds (期末来源). */
  moduleBody?: (record: BusinessRecord) => string;
  /** Opens a related record's detail (buttons inside a body section). */
  onOpenRecord?: (id: string) => void;
  /** Opens an employee advance request in 人员与薪资 (资金单 bodies). */
  onOpenAdvanceRequest?: (id: string) => void;
  /** Whether the viewer is an administrator (payroll cash originals). */
  admin?: boolean;
}

function Correction({ d, what }: { d: Data; what: string }) {
  return (
    <>
      <p>更正对象：{s(d.target_code) || s(d.target_id) || '—'} · 原版本 {String(d.target_version ?? '—')}</p>
      {Boolean(d.replacement_code) && <p>更正结果：原{what}已保留并冲销，替换{what} {s(d.replacement_code)} 已记账。</p>}
      {Boolean(d.reversal_journal_id) && <p>原凭证反向凭证：{s(d.reversal_journal_id)}</p>}
    </>
  );
}

function OrderChange({ d }: { d: Data }) {
  const before = ((d.order_snapshot as Data)?.data as Data)?.lines as Line[] | undefined;
  const old = new Map((before || []).map((x) => [x.id, x])), updated = new Map(((d.lines as Line[]) || []).map((x) => [x.id, x]));
  const ids = [...new Set([...old.keys(), ...updated.keys()])];
  return (
    <>
      <p>原订单 {s(d.order_code)} · 变更日期 {s(d.effective_on)} · {d.status === 'approved' ? '审批已通过，原订单现按本次变更执行。' : '本次尚未生效，原订单继续按原约定执行。'}</p>
      <Table headers={['采购明细', '原数量', '变更后数量', '原未税单价（元）', '新未税单价（元）', '原未税金额（元）', '新未税金额（元）']} numeric={[1, 2, 3, 4, 5, 6]}
        rows={ids.map((id) => {
          const a = old.get(id), b = updated.get(id);
          return [cell((b || a)?.item_name), cell(a?.quantity ?? '—'), cell(b?.quantity ?? '移除未履约行'), cell(a?.unit_price ?? '—'), cell(b?.unit_price ?? '—'),
            a ? money(a.net) : '—', b ? money(b.net) : '—'];
        })} />
    </>
  );
}

/** The kind-specific lines table, same choice order as the classic if/else chain. */
function Lines({ k, d }: { k: string; d: Data }) {
  const lines = d.lines as Line[] | undefined;
  if (lines && ['service_accrual', 'service_credit'].includes(k)) {
    return <Table headers={['原分期', '实际履约或抵减内容', '未税金额', '税额', '含税核准金额']} numeric={[2, 3, 4]}
      rows={lines.map((x) => [cell(x.term_key), cell(x.description), money(x.net), money(x.tax), money(x.gross)])} />;
  }
  if (lines && k === 'expense_accrual') {
    return <Table headers={['费用日期', '类别', '商家', '说明', '核准金额', '核准意见']} numeric={[4]}
      rows={lines.map((x) => [cell(x.expense_on), cell(x.category), cell(x.merchant), cell(x.description), money(x.amount), cell(x.approval_reason || '按原申请核准')])} />;
  }
  if (lines && k === 'asset_depreciation') {
    return <Table headers={['资产编号', '名称', '原值', '以前累计折旧', '本次折旧']} numeric={[2, 3, 4]}
      rows={lines.map((x) => [cell(x.asset_code), cell(x.title), money(x.cost), money(x.prior_depreciation), money(x.amount)])} />;
  }
  if (lines && ['budget', 'budget_adjustment'].includes(k)) {
    return (
      <>
        <p>预算月份：{e(d.month)} · {e(BUDGET_PURPOSES[s(d.purpose)])}</p>
        <Table headers={['分配名称', '归属范围', '分配额度（元）']} numeric={[2]}
          rows={lines.map((x) => [cell(x.title), refLabel(x.references), money(x.amount)])} />
      </>
    );
  }
  if (k === 'profit_close') {
    return (
      <>
        <p>结转月份：{e(d.month)} · 权益科目 {e(d.result_account) + ' · ' + e(d.result_account_name)} · 结转净利润 {money(d.profit)} 元</p>
        <p>{e(d.basis)}</p>
        <Table headers={['原科目', '名称', '原借方净余额', '归属']} numeric={[2]}
          rows={(lines || []).map((x) => [cell(x.account), cell(x.name), money(x.balance), refLabel(x.references)])} />
      </>
    );
  }
  if (lines && ['stock_document', 'stock_correction'].includes(k)) {
    return <Table headers={['品目', '出库仓库', '调入仓库', '批次', '数量', '来源版本', '调入仓库版本', '账面金额']} numeric={[4, 7]}
      rows={lines.map((x) => [s(x.item_name) || '库存品目', s(x.warehouse_name) || '—', s(x.to_warehouse_name) || '—', s(x.lot_id) || '—',
        s(x.quantity) + ' ' + s(x.unit), String(x.item_version ?? '—') + ' / ' + String(x.warehouse_version ?? '—'), String(x.to_warehouse_version ?? '—'),
        s(x.inventory_net) || s(x.unit_cost) || '—'])} />;
  }
  if (lines && !OWN_LINES.includes(k)) {
    return <Table headers={['品目或来源', '数量', '未税单价', '未税金额', '税额', '关联依据']} numeric={[1, 2, 3, 4]}
      rows={lines.map((x) => [
        s(x.item_name) || s(x.receipt_code) || '业务明细',
        s(x.quantity) + ' ' + s(x.unit),
        s(x.unit_price) || '—',
        s(x.net) || s(x.inventory_net) || '—',
        s(x.tax) || '—',
        s(x.receipt_code) || refLabel(x.references) || '—',
      ])} />;
  }
  return null;
}

/** Port of the classic documentBody() for every business kind; same facts, order and wording. */
export function DocumentBody({ record: row, balance, cashPosition, statusLabels, actionLabels, assetActionLabels = {}, moduleBody, onOpenRecord,
  onOpenAdvanceRequest, admin = false }: DocumentBodyProps) {
  const d = row.data as Data & {
    created_by?: { display_name?: string; username?: string }; customer?: { code: string; name: string };
    references?: Record<string, Ref>; lines?: Line[]; entries?: Data[]; allocations?: Data[];
    approval?: { display_name?: string; username?: string };
  };
  const k = kindOf(row);
  const date = s(d.posting_date) || s(d.effective_on) || s(d.order_date) || s(d.requested_date) || s(d.quoted_on)
    || s(d.quoted_date) || s(d.month) || '—';
  const amount = amountOf(row);
  const lines = (d.lines || []) as Line[];
  const module = MODULE_BODY_KINDS.has(k) && moduleBody ? moduleBody(row) : '';
  const stock = d.native_stock_source as Data | undefined;
  const totalLabel = k === 'order_change' ? '变更后订单含税合计：' : k === 'obligation_conclusion' ? '本次取消未履行余量：' : '单据总额：';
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
      {k === 'bill_correction' && <Correction d={d} what="发票" />}
      {k === 'stock_correction' && <Correction d={d} what="库存单" />}
      {Boolean(d.bank_reference) && <p>资金凭据编号：{s(d.bank_reference)}</p>}
      {k === 'sale_advance' && (
        <p>办理类型：{d.direction === 'refund' ? '原客户预收退款' : '客户预收登记'}
          {d.advance_code ? ' · 原预收 ' + s(d.advance_code) + ' · 原预收版本 ' + (s(d.advance_version) || '—') : ''}</p>)}
      {k === 'sale_advance_apply' && (
        <>
          <p>原客户预收：{s(d.advance_code) || s(d.advance_id)} · 交付应收：{s(d.delivery_code) || s(d.delivery_id)} · 预收版本 {s(d.advance_version) || '—'} · 交付版本 {s(d.delivery_version) || '—'}</p>
          <p>本次只转出客户预收并核销交付应收，不新增银行资金。</p>
        </>)}
      {/* Escaped by the module's own classic documentBody(). */}
      {module && <div data-body="module" dangerouslySetInnerHTML={{ __html: module }} />}
      {['native_cash_journal', 'native_cash_link'].includes(k) && <CashBody record={row} admin={admin} onOpenAdvanceRequest={onOpenAdvanceRequest} />}
      {k === 'obligation_conclusion' && <ConclusionBody data={d} onOpenRecord={onOpenRecord} />}
      {Boolean(d.native_claim_code) && <p>原报销申请：{s(d.native_claim_code)} · 报销人 {s(d.claimant)}</p>}
      {Boolean(d.native_cash_reference) && <p>实际资金凭据：{s(d.native_cash_reference)} · 原账户 {s(d.native_cash_account)}</p>}
      {Boolean(d.release_code) && <p>核准薪资汇总：{s(d.release_code)} · 工资月份 {s(d.payroll_period)}</p>}
      {Boolean(d.native_obligation_code) && (
        <p>原公司往来：{s(d.native_obligation_code)} · 对方 {s(d.party_name)} · {d.direction === 'payable' ? '应付' : '应收'}</p>)}
      {k === 'payroll_accrual' && (
        <Table headers={['项目', '金额（元）']} numeric={[1]}
          rows={([['工资收入总额', d.gross], ['原批次扣款', d.deductions], ['减少费用扣款', d.expense_reduction], ['单位承担部分', d.employer_contribution],
            ['应付工资净额', d.net], ['人员款项待缴', d.withheld_due]] as const).map(([n, v]) => [n, money(v)])} />)}
      {Boolean(d.direction) && !NO_DIRECTION.includes(k) && <p>办理类型：{directionLabel(k, d)}</p>}
      {Boolean(d.return_reference) && (
        <p>退回凭据：{s(d.return_reference)}{d.credit_reference ? ' · 红字或抵减凭据 ' + s(d.credit_reference) : ''}</p>)}
      {Boolean(d.operation) && (
        <p>{k === 'budget_usage' ? '预算办理：' + (actionLabels[s(d.operation)] || '业务办理')
          : '库存办理：' + (STOCK_OPERATIONS[s(d.operation)] || '库存核对')}</p>)}
      {stock && (
        <section>
          <h3>原生盘点来源</h3>
          <p>库存记录 {e(stock.stock_id)} · 盘点 {e(stock.count_id)} · 原生版本 {e(stock.stock_version)} · 预期 {e(stock.expected)} · 实数 {e(stock.counted)} · 差异 {e(stock.difference)}</p>
          <p>本次库存调整引用原生盘点记录，原生库存事件、原件和历史仍保留在原工作区。</p>
        </section>)}
      {Boolean(d.asset_code) && <p>资产编号：{s(d.asset_code)}</p>}
      {Boolean(d.life_months) && <p>预计使用 {e(d.life_months)} 个月 · 预计残值 {money(d.residual_value)} 元 · 从 {e(d.depreciation_start)} 起按月计提</p>}
      {Boolean(d.carrying_value) && <p>处置前账面净值 {money(d.carrying_value)} 元 · 已登记回收款 {money(d.proceeds)} 元</p>}
      {Boolean(d.native_fields) && (
        <p>资产办理：{assetActionLabels[s((d.native_fields as Data).action)] || '资产核对'} · {e((d.native_fields as Data).occurred_on)}</p>)}
      {balance && (
        <div className="business-metrics">
          {([['原单总额', balance.total], ['实际资金与预付核销净额', balance.paid], ['退货抵扣', balance.credit],
            ['非现金结算差额', balance.settlement], ['未付', balance.outstanding], ['待退款', balance.refund_due]] as const)
            .map(([name, n]) => <div key={name}><span>{name}（元）</span><strong>{money(n)}</strong></div>)}
        </div>
      )}
      {k === 'order_change' && <OrderChange d={d} />}
      <Lines k={k} d={d} />
      {k === 'expense_commitment' && (
        <>
          <p>原报销 {e(d.native_claim_code)} · 申请预算月份 {e(d.month)} · {d.basis_kind === 'cash_floor' ? '保留原实际资金对应预算' : '申请或核准金额预留'}</p>
          <p>费用提交入账或入账后，由费用来源替换本预留，不重复计算；当前占用以预算来源表为准。</p>
          <Table headers={['原费用明细', '预留金额（元）', '归属']} numeric={[1]} rows={lines.map((x) => [cell(x.description), money(x.amount), refLabel(x.references)])} />
        </>)}
      {k === 'settlement_adjustment' && (
        <>
          <p>{d.direction === 'reduce_due' ? (d.domain === 'payable' ? '对方减免应付款' : '本方减免应收款') : (d.domain === 'payable' ? '本方放弃待收退款' : '对方减免待退客户款')} · 核对编号 {e(d.reference)} · {e(SETTLEMENT_REASONS[s(d.reason_kind)])}</p>
          <p>差额科目：{e(d.difference_account) + ' · ' + e(d.difference_account_name)}</p>
          <p>本次只核销有依据的非现金余额，不改原票金额、税额或银行收付款。</p>
          <Table headers={['原结算明细', '非现金差额（元）', '原单归属']} numeric={[1]} rows={lines.map((x) => [cell(x.description), money(x.amount), refLabel(x.references)])} />
        </>)}
      {k === 'purchase_advance' && (
        <>
          <p>{d.direction === 'pay' ? '库存采购预付' : '原采购预付款退回'} · 原订单 {e(d.order_code)}{d.advance_code ? ' · 原预付款 ' + e(d.advance_code) : ''}</p>
          {d.direction === 'refund' && (
            <>
              <p>本次未用款退回 {money(d.unused_refund)} 元</p>
              <Table headers={['原核销单', '原发票', '本次核销款退回（元）']} numeric={[2]}
                rows={((d.applications || []) as Data[]).map((x) => [cell(x.application_code), cell(x.bill_code), money(x.amount)])} />
            </>)}
        </>)}
      {k === 'purchase_advance_apply' && (
        <>
          <p>原预付款 {e(d.advance_code)} · 原订单 {e(d.order_code)} · 核销发票 {e(d.bill_code)}</p>
          <p>本次只核销原预付款，不再登记银行付款或费用。</p>
        </>)}
      {k === 'obligation_cash' && (
        <>
          <p>原流水 {e(d.native_cash_reference)} · 原分期 {e(d.term_key)} · {e(CASH_DIRECTIONS[s(d.direction)])} · 履约核销 {money(d.applied)} 元 · 预付预收或退回 {money(d.advance)} 元</p>
          <Table headers={['对应履约单', '原分期', '核销或退回金额']} numeric={[2]}
            rows={((d.applications || []) as Data[]).map((x) => [cell(x.accrual_code), cell(x.term_key), money(x.amount)])} />
        </>)}
      {cashPosition && <p>当前未核销的原预付或预收 {money(cashPosition.advance)} 元</p>}
      {d.entries && (
        <Table headers={['摘要', '科目', '借方（元）', '贷方（元）']} numeric={[2, 3]}
          rows={d.entries.map((x) => [cell(x.summary), cell(x.account), money(x.debit), money(x.credit)])} />
      )}
      {Boolean(d.closing_receipt) && (
        <p>本次结账核对的损益结转：{e((d.closing_receipt as Data).profit_close_code)}。结账时的财务核对结果已保留，更正通过新的反结账与结转申请办理。</p>)}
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
      {amount && <p className="business-total">{totalLabel}{money(amount)} 元</p>}
      {d.approval && <p>审批人：{d.approval.display_name || d.approval.username} · {s(d.approval_reason) || '已核对并批准'}</p>}
      {Boolean(d.reason || d.note || d.last_reason) && <p>说明：{s(d.last_reason) || s(d.reason) || s(d.note)}</p>}
    </>
  );
}
