import type { BusinessRecord } from '../lib/api';
import { kindOf, recordState } from './BusinessDocuments';
import { DocumentBody, REACT_BODY_KINDS, type Balance } from './DocumentBody';

/** What `/record/<id>` returns (only the parts the drawer itself reads). */
export interface RecordDetail {
  record: BusinessRecord;
  actions: string[];
  related: BusinessRecord[];
  history: { data: { subject_version: number | string; action: string; reason?: string;
    actor: { display_name?: string; username?: string } } }[];
  originals?: ({ id: string; filename: string; reason?: string } | { error: string })[];
  private_originals?: boolean;
  purchase_advance_position?: unknown;
  cash_position?: unknown;
}

export interface Permissions {
  operator: boolean;
  admin: boolean;
  businessUser: boolean;
  payrollAccess: boolean;
}

/** One button in the action bar; `data` becomes data-* attributes for the
 *  classic `data-biz` delegation in office_business.js. */
export interface DetailAction {
  biz: string;
  label: string;
  data?: Record<string, string>;
}

const a = (biz: string, label: string, data?: Record<string, string>): DetailAction => ({ biz, label, data });

/** Action bar rules (ported unchanged from the classic showDetail). The server
 *  still checks every action; this only decides which buttons are offered. */
export function detailActions(detail: RecordDetail, can: Permissions, actionLabels: Record<string, string>): DetailAction[] {
  const row = detail.record;
  const k = kindOf(row);
  const d = row.data as Record<string, unknown> & { status?: string; direction?: string };
  const status = d.status ?? '';
  const out: DetailAction[] = detail.actions.map((x) => a('action',
    x === 'request_void' && k === 'native_cash_link' ? '申请撤销关联'
      : x === 'request_void' && k === 'obligation_conclusion' ? '申请撤销终结'
        : actionLabels[x] || '办理', { action: x }));
  const proposer = can.operator || can.businessUser;
  const op = can.operator;

  if (k === 'requisition' && status === 'approved' && proposer) out.push(a('from-requisition', '录入供应商报价'));
  if (k === 'order' && status === 'approved' && proposer) out.push(a('from-order-change', '申请订单变更'));
  if (k === 'sale_order' && status === 'approved' && proposer) out.push(a('from-sale-order-change', '申请销售订单变更'));
  if (op && k === 'receipt' && status === 'posted') {
    out.push(a('from-receipt', '登记应付发票', { kind: 'bill' }), a('from-receipt', '申请退货', { kind: 'return' }));
  }
  if (op && k === 'order' && status === 'approved') out.push(a('new-purchase-advance', '申请采购预付款'));
  if (op && k === 'bill' && status === 'posted') out.push(a('bill-advance-apply', '用原预付款核销'));
  if (op && detail.purchase_advance_position) {
    out.push(a('apply-purchase-advance', '核销原预付款'), a('refund-purchase-advance', '登记原预付款退回'));
  }
  if (op && k === 'bill' && status === 'posted') {
    out.push(a('from-bill', '申请付款', { direction: 'pay' }), a('from-bill', '登记退款申请', { direction: 'refund' }),
      a('bill-correction', '申请应付更正'));
  }
  if (op && k === 'stock_document' && status === 'posted') out.push(a('stock-correction', '申请库存更正'));
  if (op && k === 'fixed_asset' && status === 'active') {
    out.push(a('from-asset', '办理保管或处置', { kind: 'asset_operation' }), a('from-asset', '登记处置核销', { kind: 'asset_disposal' }));
  }
  if (op && k === 'expense_accrual' && status === 'posted') out.push(a('from-expense', '登记报销资金入账'));
  if (op && k === 'asset_repair_accrual' && status === 'posted') out.push(a('from-asset-repair-payment', '登记维修付款或退款'));
  if (op && k === 'payroll_accrual' && status === 'posted') out.push(a('from-payroll', '申请薪资付款或收回'));
  if (op && k === 'service_accrual' && status === 'posted') out.push(a('from-service', '登记履约抵减'));
  if (op && ['bill', 'service_accrual', 'sale_delivery'].includes(k) && status === 'posted') {
    out.push(a('from-settlement', '登记非现金结算差额'));
  }
  if (k === 'settlement_adjustment') out.push(a('open', '查看原结算单', { id: String(d.target_id ?? '') }));
  if (op && detail.cash_position) out.push(a('clear-company-advance', '核销本笔预付或预收'));
  if (d.native_obligation_id) out.push(a('native-obligation', '查看原公司往来'));
  if (k === 'payroll_accrual' && can.payrollAccess) out.push(a('payroll-release', '查看原汇总审批'));
  if (op && k === 'budget' && status === 'approved') out.push(a('from-budget', '申请调整预算'));
  if (op && k === 'sale_delivery' && status === 'posted') {
    out.push(a('from-sale-delivery', '登记销售发票', { kind: 'sale_invoice' }),
      a('from-sale-delivery', '登记销售退回', { kind: 'sale_return' }),
      a('from-sale-delivery', '登记客户收款', { kind: 'sale_collection', direction: 'receipt' }),
      a('from-sale-delivery', '登记客户退款', { kind: 'sale_collection', direction: 'refund' }),
      a('from-sale-delivery', '用客户预收核销', { kind: 'sale_advance_apply' }));
  }
  if (op && k === 'sale_advance' && status === 'posted' && d.direction === 'receive') {
    out.push(a('apply-sale-advance', '核销客户预收'), a('refund-sale-advance', '登记原预收退款'));
  }
  if (d.native_claim_id) out.push(a('native-expense', '查看原报销申请'));
  const editableUpload = ['draft', 'returned'].includes(status) && detail.actions.includes('edit')
    && (!['payroll_accrual', 'payroll_settlement'].includes(k) || can.admin);
  if (editableUpload || (k === 'bill' && ['pending', 'approved', 'posted'].includes(status) && op)) out.push(a('upload', '补充原件'));
  return out;
}

const dataAttributes = (data: Record<string, string> = {}) =>
  Object.fromEntries(Object.entries(data).map(([key, value]) => ['data-' + key, value]));

export interface BusinessDetailProps {
  base: string;
  detail: RecordDetail;
  permissions: Permissions;
  kindLabels: Record<string, string>;
  statusLabels: Record<string, string>;
  actionLabels: Record<string, string>;
  /** Classic documentBody() output (escaped), used for kinds React does not render yet. */
  bodyHtml: string;
  /** Classic kind panels (budget preview, positions, stock movement…), escaped. */
  panelsHtml?: string;
  balance?: Balance | null;
}

export function BusinessDetail({ base, detail, permissions, kindLabels, statusLabels, actionLabels, bodyHtml, panelsHtml = '', balance = null }: BusinessDetailProps) {
  const row = detail.record;
  const k = kindOf(row);
  const actions = detailActions(detail, permissions, actionLabels);
  const relatedLabel = (r: BusinessRecord) => kindLabels[kindOf(r)] || (kindOf(r) === 'stock_move' ? '库存流水' : '业务记录');

  return (
    <div className="business-detail">
      {actions.length > 0 && (
        <div className="actions business-detail-actions" role="toolbar" aria-label="可办理事项">
          {actions.map((action, index) => (
            <button key={action.biz + index} type="button" data-biz={action.biz} {...dataAttributes(action.data)}>{action.label}</button>
          ))}
        </div>
      )}

      {REACT_BODY_KINDS.has(k)
        ? (
          <div className="business-detail-body" data-body="react">
            <DocumentBody record={row} balance={balance} statusLabels={statusLabels} actionLabels={actionLabels}
              cashPosition={(detail.cash_position as { advance: unknown } | undefined) ?? null} />
          </div>
        )
        // Escaped by the classic documentBody(); same markup the drawer showed before.
        : <div className="business-detail-body" data-body="classic" dangerouslySetInnerHTML={{ __html: bodyHtml }} />}
      {panelsHtml && <div className="business-detail-panels" dangerouslySetInnerHTML={{ __html: panelsHtml }} />}

      <section>
        <h3>原件</h3>
        {(detail.originals ?? []).length === 0
          ? <p className="muted">暂无原件。</p>
          : (
            <ul>
              {(detail.originals ?? []).map((file, index) => ('error' in file
                ? <li key={'e' + index}>{file.error}</li>
                : (
                  <li key={file.id}>
                    <a href={`${base}/record/${k}/${encodeURIComponent(row.id)}/originals/${encodeURIComponent(file.id)}`}>{file.filename}</a>
                    {file.reason ? ' · ' + file.reason : ''}
                  </li>
                )))}
            </ul>
          )}
      </section>
      {detail.private_originals && <p>薪资原件由有薪资资料权限的管理员保管；本页仅展示核准汇总和资金记录。</p>}
      {Boolean(row.data.native_claim_id) && <p>原费用票据、核准依据和资金原件保留在原报销申请，可通过上方“查看原报销申请”核对。</p>}

      <section>
        <h3>关联单据与处理凭证</h3>
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>类型</th><th>编号</th><th>状态</th><th>查看</th></tr></thead>
            <tbody>
              {detail.related.length === 0 && <tr><td colSpan={4}>暂无关联单据。</td></tr>}
              {detail.related.map((r) => (
                <tr key={r.id}>
                  <td>{relatedLabel(r)}</td>
                  <td>{String(r.data.code ?? '—')}</td>
                  <td><span className="biz-state" data-state={r.data.status ?? ''}>{recordState(r, statusLabels)}</span></td>
                  <td><button type="button" data-biz="open" data-id={r.id}>查看</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h3>修改与审批历史</h3>
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>历史版本</th><th>办理事项</th><th>办理人</th><th>原因</th><th>查看</th></tr></thead>
            <tbody>
              {detail.history.length === 0 && <tr><td colSpan={5}>暂无修改记录。</td></tr>}
              {detail.history.map((h, index) => (
                <tr key={index}>
                  <td>修改前第 {h.data.subject_version} 版</td>
                  <td>{actionLabels[h.data.action] || '业务变更'}</td>
                  <td>{h.data.actor.display_name || h.data.actor.username}</td>
                  <td>{h.data.reason}</td>
                  <td><button type="button" data-biz="revision" data-index={String(index)}>查看修改前内容</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
