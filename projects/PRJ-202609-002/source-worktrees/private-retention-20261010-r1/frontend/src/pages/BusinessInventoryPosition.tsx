import { useEffect, useState } from 'react';
import { integrityDetail, integrityDetailUrl, inventoryPosition, type InventoryPosition } from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/** 业务办理 · 库存余额 (replaces renderInventory in web/office_business.js). Hosted in #business-body. */
export interface InventoryQuery { as_of: string; item_id: string; warehouse_id: string; lot_id: string }
interface Option { id: string; code?: string; name?: string; data?: { code?: string; name?: string } }

const FORMATS = { xlsx: 'Excel', html: '中文报告', md: 'Markdown' } as const;
const label = (x: Option) => (x.data?.code || x.code || '') + ' · ' + (x.data?.name || x.name || '');
const show = (value: unknown) => (value === null || value === undefined ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value));

export function BusinessInventoryPosition({ initial, filters = {}, items = [], warehouses = [], onQuery }: {
  initial: InventoryQuery;
  /** Period filters shared with the overview (organization, supplier, project, cost_center). */
  filters?: Record<string, string>;
  items?: Option[]; warehouses?: Option[];
  /** Keeps the host's query so switching tabs and back restores it. */
  onQuery?: (query: InventoryQuery) => void;
}) {
  const [query, setQuery] = useState(initial);
  const [draft, setDraft] = useState(initial);
  const [result, setResult] = useState<InventoryPosition | null>(null);
  const [error, setError] = useState('');
  const [detail, setDetail] = useState<{ id: string; query: string } | null>(null);
  const params = new URLSearchParams({ as_of: query.as_of, ...filters });
  if (query.item_id) params.set('item_id', query.item_id);
  if (query.warehouse_id) params.set('warehouse_id', query.warehouse_id);
  if (query.lot_id) params.set('lot_id', query.lot_id);
  const q = params.toString();
  useEffect(() => {
    const abort = new AbortController();
    setError(''); setResult(null);
    inventoryPosition(new URLSearchParams(q), abort.signal).then(setResult).catch((err) => {
      if ((err as Error).name !== 'AbortError') setError(message(err, '暂时无法读取库存余额，请刷新后重试。'));
    });
    return () => abort.abort();
  }, [q]);
  const set = (k: keyof InventoryQuery) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });

  return (
    <div className="business-inventory-position">
      <form className="business-search" aria-label="查询库存余额" onSubmit={(e) => {
        e.preventDefault(); const next = { ...draft, lot_id: draft.lot_id.trim() }; setQuery(next); setDetail(null); onQuery?.(next);
      }}>
        <label>截至日期<input type="date" required value={draft.as_of} onChange={set('as_of')} /></label>
        <label>品目<select value={draft.item_id} onChange={set('item_id')}><option value="">全部</option>{items.map((x) => <option key={x.id} value={x.id}>{label(x)}</option>)}</select></label>
        <label>仓库<select value={draft.warehouse_id} onChange={set('warehouse_id')}><option value="">全部</option>{warehouses.map((x) => <option key={x.id} value={x.id}>{label(x)}</option>)}</select></label>
        <label>批次<input maxLength={160} value={draft.lot_id} onChange={set('lot_id')} /></label>
        <button type="submit">查询</button>
      </form>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!result && !error && <p>正在读取…</p>}
      {result && (
        <>
          <div className="business-metrics">
            <div><span>批次数</span><strong>{result.item_count || 0}</strong></div>
            <div><span>数量</span><strong>{result.totals?.quantity || '0.0000'}</strong></div>
            <div><span>账面金额（元）</span><strong>{money(result.totals?.value || '0.00')}</strong></div>
            <div><span>异常</span><strong>{result.problem_count || 0}</strong></div>
          </div>
          {detail && <IntegrityDetail path="/inventory-position" id={detail.id} query={detail.query} onClose={() => setDetail(null)} />}
          <section className="panel">
            <h2>截至 {result.as_of} 的库存余额</h2>
            <p>{result.basis || ''}</p>
            <table className="business-table"><thead><tr>{['品目', '仓库', '批次', '数量', '账面金额（元）', '来源单号', '异常', '查看/导出'].map((h) => <th key={h}>{h}</th>)}</tr></thead><tbody>
              {(result.items || []).map((x, i) => (
                <tr key={x.item_id + x.lot_id + i}>
                  <td>{x.item_code} · {x.item_name}</td><td>{x.warehouse_name}</td><td>{x.lot_id}</td><td className="num">{x.quantity} {x.unit}</td>
                  <td className="num">{money(x.value)}</td><td>{(x.source_codes || []).join('、') || '无来源'}</td><td>{(x.problems || []).join('；') || '当前可核对'}</td>
                  <td>
                    <button type="button" className="button secondary" onClick={() => setDetail({ id: x.item_id, query: q })}>查看详情</button>
                    {' · '}<a className="button secondary" href={integrityDetailUrl('/inventory-position', x.item_id, q)}>JSON</a>
                    {(Object.keys(FORMATS) as (keyof typeof FORMATS)[]).map((f) => (
                      <span key={f}> · <a className="button secondary" download href={integrityDetailUrl('/inventory-position', x.item_id, q, f)}>{FORMATS[f]}</a></span>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody></table>
            {!(result.items || []).length && <p className="muted">没有记录。</p>}
          </section>
        </>
      )}
    </div>
  );
}

/** Read-only object detail behind an integrity/position row; replaces the classic 对象详情 dialog. */
export function IntegrityDetail({ path, id, query, onClose }: { path: string; id: string; query: string; onClose: () => void }) {
  const [result, setResult] = useState<{ basis?: string; item?: Record<string, unknown> | null; items?: Record<string, unknown>[] } | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const abort = new AbortController();
    integrityDetail(path, id, query, abort.signal).then(setResult).catch((err) => {
      if ((err as Error).name !== 'AbortError') setError(message(err, '暂时无法读取对象详情，请刷新后重试。'));
    });
    return () => abort.abort();
  }, [path, id, query]);
  const records = result ? (result.item ? [result.item] : result.items ?? []) : [];
  return (
    <section className="panel" aria-label={'对象详情 · ' + id}>
      <div className="actions"><h3>对象详情 · {id}</h3><button type="button" className="quiet" onClick={onClose}>关闭详情</button></div>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!result && !error && <p>正在读取…</p>}
      {result && (
        <>
          <p>{result.basis || '按原始业务记录与来源版本只读重建。'}</p>
          <p>{(Object.keys(FORMATS) as (keyof typeof FORMATS)[]).map((f, i) => (
            <span key={f}>{i > 0 && ' · '}<a className="button secondary" download href={integrityDetailUrl(path, id, query, f)}>下载{FORMATS[f]}</a></span>
          ))}</p>
          {records.map((record, i) => (
            <table key={i} className="business-table"><thead><tr><th>字段</th><th>值</th></tr></thead><tbody>
              {Object.entries(record).map(([k, v]) => <tr key={k}><th>{k}</th><td>{show(v)}</td></tr>)}
            </tbody></table>
          ))}
        </>
      )}
    </section>
  );
}
