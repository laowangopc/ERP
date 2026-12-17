import { useEffect, useState } from 'react';
import { BUSINESS_CORE, formMessage, request } from '../lib/api';
import { BusinessOverview, type OverviewLinks, type OverviewQuery } from './BusinessOverview';
import { BusinessDocuments } from './BusinessDocuments';
import { BusinessPayroll, type PayrollLinks } from './BusinessPayroll';
import { BusinessObligations } from './BusinessObligations';
import { BusinessInventoryPosition, type InventoryQuery } from './BusinessInventoryPosition';

/**
 * 业务办理 page frame: business profile, the "set up the book first" panel, the company line,
 * group/tab navigation and the body of every tab (all React pages).
 * Hosted by web/office_business.js, which keeps the page heading and actions, the record and form
 * dialogs, deep links from other pages and the current tab for the shell's sidebar and breadcrumb.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type BusinessProfile = Record<string, any>;

export interface BusinessGroup { id: string; label: string; hint: string; keys: string[] }
export const GROUPS: BusinessGroup[] = [
  { id: 'procurement', label: '采购到付款', hint: '需求 → 订单 → 收货 → 应付 → 付款', keys: ['requisition', 'quotation', 'award', 'order', 'order_change', 'purchase_advance', 'purchase_advance_apply', 'receipt', 'bill', 'bill_correction', 'payment', 'return', 'settlement_adjustment'] },
  { id: 'inventory', label: '库存与资产', hint: '库存单据、盘点、资产卡片', keys: ['stock_document', 'stock_correction', 'inventory', 'item', 'warehouse', 'fixed_asset', 'asset_acquisition', 'asset_depreciation', 'asset_operation', 'asset_disposal', 'asset_repair_accrual', 'asset_repair_payment'] },
  { id: 'finance', label: '费用、资金与总账', hint: '报销、预算、资金、凭证、结账', keys: ['overview', 'budget', 'budget_adjustment', 'budget_usage', 'expense_accrual', 'expense_settlement', 'native_cash_journal', 'native_cash_link', 'native_obligations', 'service_accrual', 'service_credit', 'obligation_cash', 'service_advance_apply', 'obligation_conclusion', 'manual_journal', 'journal', 'void_request', 'period_request', 'profit_close', 'period_source_review', 'period_source_receipt', 'report'] },
  { id: 'sales', label: '销售与收款', hint: '报价、订单、交付、发票、收款', keys: ['customer', 'sale_quotation', 'sale_order', 'sale_order_change', 'sale_advance', 'sale_advance_apply', 'sale_delivery', 'sale_invoice', 'sale_return', 'sale_collection'] },
  { id: 'payroll', label: '工资与社保', hint: '工资核准、入账、缴费和付款', keys: ['payroll_native', 'payroll_accrual', 'payroll_settlement', 'social_rule', 'social_enrollment', 'social_contribution', 'social_settlement'] },
  { id: 'setup', label: '账套与资料', hint: '科目、会计月份和历史报告', keys: ['account', 'period'] },
];
/** First tab when a group is chosen. */
export const GROUP_START: Record<string, string> = { procurement: 'requisition', inventory: 'stock_document', finance: 'overview', sales: 'sale_order', payroll: 'payroll_native', setup: 'account' };
/** List endpoints that have typed (downloadable) views. */
const TYPED: Record<string, string> = { order: '/procurement/orders', receipt: '/procurement/receipts', return: '/procurement/returns', bill: '/finance/bills', payment: '/finance/payments',
  journal: '/finance/journals', stock_document: '/inventory/documents', stock_correction: '/inventory/corrections' };

/** Tabs this account may open, in display order (the same rules as OfficeBusinessUI.catalog). */
export function visibleKeys(isStaff: boolean, payrollAccess: boolean): string[] {
  const visible = isStaff
    ? ['overview', 'budget', 'budget_adjustment', 'budget_usage', 'requisition', 'quotation', 'award', 'order', 'order_change', 'sale_order_change', 'sale_advance', 'sale_advance_apply',
      'receipt', 'bill', 'bill_correction', 'payment', 'return', 'stock_document', 'stock_correction', 'inventory', 'expense_accrual', 'expense_settlement', 'sale_quotation', 'sale_order',
      'sale_delivery', 'sale_invoice', 'sale_return', 'sale_collection', 'customer', 'fixed_asset', 'asset_acquisition', 'asset_depreciation', 'asset_operation', 'asset_disposal',
      'asset_repair_accrual', 'asset_repair_payment', 'manual_journal', 'journal', 'void_request', 'period_request', 'item', 'warehouse', 'account', 'period', 'report']
    : ['requisition', 'quotation', 'order', 'order_change', 'sale_order_change', 'receipt', 'sale_quotation', 'sale_order', 'sale_delivery'];
  if (isStaff) visible.splice(visible.indexOf('payment') + 1, 0, 'purchase_advance', 'purchase_advance_apply', 'settlement_adjustment');
  if (isStaff) visible.splice(visible.indexOf('manual_journal'), 0, 'native_cash_journal', 'native_cash_link', 'profit_close');
  if (isStaff) visible.splice(visible.indexOf('profit_close'), 0, 'period_source_review', 'period_source_receipt');
  if (payrollAccess) visible.splice(1, 0, 'payroll_native');
  if (isStaff) visible.splice(1, 0, 'native_obligations', 'service_accrual', 'service_credit', 'obligation_cash', 'service_advance_apply', 'obligation_conclusion');
  const at = visible.indexOf('expense_settlement');
  if (isStaff && at >= 0) visible.splice(at + 1, 0, 'payroll_accrual', 'payroll_settlement', 'social_rule', 'social_enrollment', 'social_contribution', 'social_settlement');
  return visible;
}
export const isStaffProfile = (p: BusinessProfile) => (p.roles || []).some((x: string) => ['ADMIN', 'OPERATOR', 'REVIEWER'].includes(x));
/** Visible groups with only the tabs this account may open. */
export function visibleGroups(p: BusinessProfile): BusinessGroup[] {
  const visible = visibleKeys(isStaffProfile(p), !!p.payroll_access);
  return GROUPS.map((g) => ({ ...g, keys: g.keys.filter((k) => visible.includes(k)) })).filter((g) => g.keys.length);
}
/** A tab outside every visible group falls back to the first group's first tab (classic `tabs()`). */
export function resolveTab(p: BusinessProfile, want: string): string {
  const groups = visibleGroups(p);
  const active = groups.find((g) => g.keys.includes(want)) ?? groups[0];
  if (!active) return want;
  return active.keys.includes(want) ? want : active.keys[0];
}

/** What the page remembers across re-renders after a save: list filters, the overview range and the inventory query. */
export interface BusinessMemory {
  query: string; status: string;
  dateFrom: string; dateTo: string; filters: Record<string, string>;
  inventory: InventoryQuery;
}
/** Links that leave the page body; supplied by the host. */
export interface BusinessLinks extends Omit<OverviewLinks, 'tab'> {
  openForm?: (kind: string, options: { sourceId: string; allocationId?: string }) => void;
  payroll?: PayrollLinks;
}

export interface BusinessWorkspaceProps {
  base?: string;
  tab: string;
  /** The business profile when the host has already read it (it needs it before opening forms). */
  profile?: BusinessProfile | null;
  labels: Record<string, string>;
  statusLabels: Record<string, string>;
  memory: BusinessMemory;
  /** A payroll batch or release, or an obligation, to open once on arrival. */
  pending?: { payroll?: { batch?: string; release?: string } | null; obligation?: string | null };
  links?: BusinessLinks;
  /** The tab now showing (the host sets the page actions and the shell's breadcrumb from it). */
  onTab?: (tab: string, profile: BusinessProfile) => void;
  onProfile?: (profile: BusinessProfile) => void;
  onMemory?: (memory: Partial<BusinessMemory>) => void;
  onSummary?: (summary: unknown) => void;
}

export function BusinessWorkspace({ base = BUSINESS_CORE, tab: requested, profile: given = null, labels, statusLabels, memory, pending = {}, links = {}, onTab, onProfile, onMemory, onSummary }: BusinessWorkspaceProps) {
  const [profile, setProfile] = useState<BusinessProfile | null>(given);
  const [error, setError] = useState('');
  const [want, setWant] = useState(requested);
  // Deep links are honoured once; leaving the tab clears them.
  const [arrival, setArrival] = useState(pending);
  const [mem, setMem] = useState(memory);

  useEffect(() => {
    if (given) return;
    let live = true;
    request<BusinessProfile>(base + '/profile').then((p) => {
      if (!live) return;
      setProfile(p); onProfile?.(p);
    }).catch((err) => { if (live) setError(formMessage(err, '业务资料暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
  }, [base]); // eslint-disable-line react-hooks/exhaustive-deps

  const ready = profile && profile.book?.length;
  const tab = ready ? resolveTab(profile, want) : want;
  useEffect(() => { if (ready) onTab?.(tab, profile); }, [ready, profile, tab]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <section className="panel"><p>业务资料暂时无法读取，请刷新重试。</p><div className="react-error" role="alert"><p>{error}</p></div></section>;
  if (!profile) return <p>正在读取业务资料…</p>;
  if (!ready) {
    return (
      <section className="panel">
        <h2>先核对公司与会计资料</h2>
        <p>请由管理员设置公司名称、人民币科目和会计年度，再登记业务。</p>
        <p>原有采购、资金和历史报告继续保留在各自入口。</p>
      </section>
    );
  }

  const remember = (next: Partial<BusinessMemory>) => { setMem((all) => ({ ...all, ...next })); onMemory?.(next); };
  // Changing tab starts the list afresh, like the classic page.
  const go = (next: string) => { remember({ query: '', status: '' }); setArrival({}); setWant(next); };
  const groups = visibleGroups(profile);
  const active = groups.find((g) => g.keys.includes(tab)) ?? groups[0];
  const operator = (profile.roles || []).some((x: string) => ['ADMIN', 'OPERATOR'].includes(x));
  const overview: OverviewQuery = mem.dateTo ? { dateFrom: mem.dateFrom, dateTo: mem.dateTo, filters: mem.filters }
    : (() => { const day = new Date().toLocaleDateString('sv-SE'); return { dateFrom: day.slice(0, 4) + '-01-01', dateTo: day, filters: mem.filters }; })();

  let body;
  if (tab === 'overview') {
    body = <BusinessOverview initial={overview} masters={profile.historical_masters} kindLabels={labels} statusLabels={statusLabels} operator={operator}
      onQuery={(q) => remember(q)} onSummary={onSummary}
      links={{ ...links, tab: go }} />;
  } else if (tab === 'payroll_native') {
    // Only offered with payroll access (visibleKeys), so no separate denial here.
    body = <BusinessPayroll actor={profile.actor_username || ''} openId={arrival.payroll?.batch} openReleaseId={arrival.payroll?.release}
        onProfile={(p) => { Object.assign(profile, { roles: p.roles, payroll_access: true, payroll_operator: p.operator, payroll_reviewer: p.reviewer }); onProfile?.(profile); }}
        links={{ ...links.payroll, openDocument: links.open }} />;
  } else if (tab === 'native_obligations') {
    body = <BusinessObligations openId={arrival.obligation || undefined} links={{ openDocument: links.open, openForm: links.openForm }} />;
  } else if (tab === 'inventory') {
    body = <BusinessInventoryPosition initial={{ ...mem.inventory, as_of: mem.inventory.as_of || overview.dateTo }} filters={mem.filters}
      items={profile.items || []} warehouses={profile.warehouses || []} onQuery={(q) => remember({ inventory: q })} />;
  } else {
    // "按报价生成订单" is an action on approved quotations, not a document kind of its own.
    const award = tab === 'award';
    const note = tab === 'receipt' ? '从已批准的采购订单登记收货，保留订单和每次入库记录。'
      : award ? '这里列出已批准的供应商报价。打开报价后使用“按报价生成订单”，订单保留报价、需求和审批来源。' : '';
    body = <BusinessDocuments base={base} tab={tab} collection={TYPED[tab] || '/documents/' + (award ? 'quotation' : tab)} typed={!!TYPED[tab]}
      kindLabels={labels} statusLabels={statusLabels} defaultStatus={award ? 'approved' : ''} initialQuery={mem.query} initialStatus={mem.status} note={note}
      onFilters={(f) => remember({ query: f.query, status: f.status })} />;
  }

  return (
    <div className="business-workspace">
      <div className="business-scope">{profile.book[0].data.company_name} · 人民币</div>
      <nav className="business-domain-tabs" aria-label="业务域">
        {groups.map((g) => (
          <button key={g.id} type="button" data-group={g.id} aria-pressed={g.id === active.id}
            onClick={() => go(g.keys.includes(GROUP_START[g.id]) ? GROUP_START[g.id] : g.keys[0])}>
            <strong>{g.label}</strong><small>{g.hint}</small>
          </button>
        ))}
      </nav>
      <nav className="business-tabs" aria-label={active.label}>
        {active.keys.map((k) => <button key={k} type="button" data-tab={k} aria-pressed={k === tab} onClick={() => go(k)}>{labels[k]}</button>)}
      </nav>
      {/* `key` remounts a tab's page when the tab changes, so its initial props take effect. */}
      <section id="business-body" key={tab}>{body}</section>
    </div>
  );
}
