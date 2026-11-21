import { useCallback, useState, type FormEvent } from 'react';
import { listBusinessDocuments, type BusinessRecord } from '../lib/api';
import { usePagedList } from '../lib/usePagedList';

/** Configuration handed over by office_business.js for the current tab. */
export interface BusinessDocumentsProps {
  base: string;
  tab: string;
  /** Path below `base`: `/documents/<kind>` or a typed surface such as `/procurement/orders`. */
  collection: string;
  /** Typed surfaces offer per-record report downloads. */
  typed: boolean;
  kindLabels: Record<string, string>;
  statusLabels: Record<string, string>;
  /** Status applied when the filter is "全部" (e.g. award view lists approved quotations). */
  defaultStatus?: string;
  initialQuery?: string;
  initialStatus?: string;
  note?: string;
  /** Lets the legacy module keep the filters across re-renders (detail drawer, saves). */
  onFilters?: (filters: { query: string; status: string }) => void;
}

type Data = Record<string, unknown>;
const str = (value: unknown) => (typeof value === 'string' || typeof value === 'number' ? String(value) : '');
const pick = (data: Data, ...keys: string[]) => {
  for (const key of keys) {
    const value = str(data[key]);
    if (value) return value;
  }
  return '';
};

export const kindOf = (row: BusinessRecord) => row.kind.replace('erp_business_', '');

/** Thousands separators, two decimals; same as the classic `money()`. */
export function money(value: unknown) {
  const [whole, fraction = '00'] = String(value ?? '0.00').split('.');
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + '.' + fraction.padEnd(2, '0');
}

export function recordState(row: BusinessRecord, statusLabels: Record<string, string>) {
  const d = row.data;
  const kind = kindOf(row);
  if (d.status === 'posted' && kind === 'native_cash_link') return '已关联';
  if (d.status === 'posted' && kind === 'sale_invoice') return '已登记';
  if (d.status === 'posted' && (kind === 'asset_operation' || d.accounting_effect === 'no_amount')) return '已办理';
  return statusLabels[d.status ?? ''] || '待核对';
}

export function amountOf(row: BusinessRecord) {
  const d = row.data as Data & { totals?: Data; snapshot?: Data };
  return str(d.totals?.total) || str(d.total) || str(d.cost) || str(d.snapshot?.used);
}

export function titleOf(row: BusinessRecord, kindLabels: Record<string, string>) {
  return pick(row.data, 'title', 'name', 'invoice_number', 'month', 'target_code') || kindLabels[kindOf(row)] || '—';
}

export function dateOf(row: BusinessRecord) {
  const d = row.data;
  return pick(d, 'posting_date', 'effective_on', 'order_date', 'requested_date', 'quoted_on', 'quoted_date', 'month')
    || str(d.recorded_at).slice(0, 10) || pick(d, 'date_from') || '—';
}

const FORMATS = [['xlsx', 'Excel'], ['html', '中文报告'], ['md', 'Markdown']] as const;

export function BusinessDocuments(props: BusinessDocumentsProps) {
  const { base, tab, collection, typed, kindLabels, statusLabels, defaultStatus = '', note, onFilters } = props;
  const [status, setStatus] = useState(props.initialStatus ?? '');
  const [draftQuery, setDraftQuery] = useState(props.initialQuery ?? '');
  const [draftStatus, setDraftStatus] = useState(props.initialStatus ?? '');
  const fetchPage = useCallback((q: string, before: string | undefined, signal: AbortSignal) =>
    listBusinessDocuments(base + collection, { q, status: status || defaultStatus, before }, signal),
  [base, collection, status, defaultStatus]);
  const list = usePagedList<BusinessRecord>(fetchPage, '业务资料暂时无法读取，请刷新重试。', 'office-business',
    props.initialQuery ?? '');

  const apply = (query: string, nextStatus: string) => {
    list.setQuery(query);
    setStatus(nextStatus);
    onFilters?.({ query, status: nextStatus });
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    apply(draftQuery.trim(), draftStatus);
  };
  const reset = () => {
    setDraftQuery('');
    setDraftStatus('');
    apply('', '');
  };

  const downloads = (row: BusinessRecord) => {
    if (tab === 'report') {
      return FORMATS.map(([format, label]) => ({ href: `${base}/reports/${encodeURIComponent(row.id)}/${format}`, label: '下载' + label }));
    }
    if (!typed) return [];
    return FORMATS.map(([format, label]) => ({ href: `${base}${collection}/${encodeURIComponent(row.id)}/download/${format}`, label: '下载' + label }));
  };

  return (
    <>
      <form className="business-search" onSubmit={submit} aria-label="查询业务记录">
        <label>编号或名称
          <input name="q" value={draftQuery} maxLength={160} onChange={(event) => setDraftQuery(event.target.value)} />
        </label>
        <label>办理状态
          <select name="status" value={draftStatus} onChange={(event) => setDraftStatus(event.target.value)}>
            <option value="">全部</option>
            {Object.entries(statusLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <button type="submit">查询</button>
        <button type="button" onClick={reset}>重置</button>
      </form>

      {list.state.status === 'error' && (
        <div className="react-error" role="alert">
          <span>{list.state.message}</span>
          <button type="button" onClick={() => void list.reload()}>重新读取</button>
        </div>
      )}

      <div className="business-table-wrap" aria-busy={list.state.status === 'loading'}>
        <table className="business-table">
          <thead>
            <tr><th>编号</th><th>名称或来源</th><th>状态</th><th>业务日期</th><th>金额（元）</th><th>办理</th></tr>
          </thead>
          <tbody>
            {list.state.status === 'loading' && !list.items.length && <tr><td colSpan={6}>正在读取…</td></tr>}
            {list.state.status === 'ready' && !list.items.length && <tr><td colSpan={6}>暂无符合条件的记录。</td></tr>}
            {list.items.map((row) => {
              const amount = amountOf(row);
              const links = downloads(row);
              return (
                <tr key={row.id}>
                  <td>{str(row.data.code) || '—'}</td>
                  <td>{titleOf(row, kindLabels)}</td>
                  <td><span className="biz-state" data-state={row.data.status ?? ''}>{recordState(row, statusLabels)}</span></td>
                  <td>{dateOf(row)}</td>
                  <td className="business-number">{amount ? money(amount) : '—'}</td>
                  <td className="business-row-actions">
                    {/* Opens the classic detail drawer via office_business.js event delegation. */}
                    {tab !== 'report' && <button type="button" data-biz="open" data-id={row.id}>查看与办理</button>}
                    {links.map((link) => <a key={link.href} href={link.href}>{link.label}</a>)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {list.next && (
        <button type="button" className="react-more" disabled={list.loadingMore} onClick={() => void list.loadMore()}>
          {list.loadingMore ? '正在读取…' : '加载更多'}
        </button>
      )}
      {note && <p className="muted">{note}</p>}
    </>
  );
}
