import { useCallback, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';
import { listInventory, type StockItem, type StockPage } from '../lib/api';
import { usePagedList } from '../lib/usePagedList';

const decimal = (value: string | undefined) => {
  const parsed = Number.parseFloat(value ?? '');
  return Number.isFinite(parsed) ? parsed : null;
};

export function isLowStock(item: StockItem) {
  const quantity = decimal(item.quantity);
  const minimum = decimal(item.fields.minimum);
  return quantity !== null && minimum !== null && minimum > 0 && quantity < minimum;
}

export function Inventory() {
  const fetchPage = useCallback((q: string, before: string | undefined, signal: AbortSignal) =>
    listInventory({ q, before }, signal), []);
  const list = usePagedList<StockItem>(fetchPage, '库存目录暂不可读取，请刷新重试。', 'office-inventory');
  const [draft, setDraft] = useState('');
  const canManage = (list.meta as StockPage | null)?.can_manage ?? false;
  const low = list.items.filter(isLowStock).length;
  const pending = list.items.filter((item) => item.count_pending).length;
  const actions = typeof document !== 'undefined' ? document.getElementById('page-actions') : null;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    list.setQuery(draft.trim());
  };

  return (
    <>
      {canManage && actions && createPortal(
        // Opens the existing registration form in office_inventory.js.
        <button type="button" className="primary" data-inventory="create">登记库存品目</button>, actions)}

      <section className="business-metrics" aria-label="库存概况">
        <div><span>已加载品目</span><strong>{list.items.length}{list.next ? '+' : ''}</strong></div>
        <div><span>低于最低库存</span><strong className={low ? 'is-warn' : undefined}>{low}</strong></div>
        <div><span>盘点结果待处理</span><strong className={pending ? 'is-warn' : undefined}>{pending}</strong></div>
      </section>

      <section className="panel">
        <form className="react-filter" role="search" onSubmit={submit}>
          <label>
            编号、名称或规格
            <input type="search" value={draft} maxLength={160} placeholder="例如：复印纸、IT-A4" onChange={(e) => setDraft(e.target.value)} />
          </label>
          <button type="submit">查询</button>
          {list.query && <button type="button" className="quiet" onClick={() => { setDraft(''); list.setQuery(''); }}>清除条件</button>}
        </form>

        {list.state.status === 'loading' && <p className="shell-loading">正在读取库存目录…</p>}
        {list.state.status === 'error' && (
          <div className="react-error" role="alert">
            <p>{list.state.message}</p>
            <button type="button" onClick={() => void list.reload()}>重新读取</button>
          </div>
        )}
        {list.state.status === 'ready' && list.items.length === 0 && (
          <div className="wb-empty">
            <strong>{list.query ? '没有符合条件的库存品目' : '还没有库存品目'}</strong>
            <p className="small muted">{canManage ? '点击右上角“登记库存品目”建立目录。' : '库存品目由管理员登记。'}</p>
          </div>
        )}
        {list.state.status === 'ready' && list.items.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>编号</th><th>名称与规格</th><th className="num">当前库存</th><th className="num">最低 / 目标</th><th>位置</th><th>状态与核对</th></tr>
              </thead>
              <tbody>
                {list.items.map((item) => <StockRow key={item.id} item={item} canManage={canManage} />)}
              </tbody>
            </table>
          </div>
        )}
        {list.state.status === 'ready' && list.next && (
          <button type="button" className="react-more" disabled={list.loadingMore} onClick={() => void list.loadMore()}>
            {list.loadingMore ? '正在读取…' : '加载更多'}
          </button>
        )}
      </section>
    </>
  );
}

function StockRow({ item, canManage }: { item: StockItem; canManage: boolean }) {
  const f = item.fields;
  const low = isLowStock(item);
  return (
    <tr data-low={low || undefined}>
      <td className="mono">{f.code}</td>
      <td><strong>{f.title}</strong>{f.specification && <small className="react-sub">{f.specification}</small>}</td>
      <td className="num">{item.quantity} {f.unit}</td>
      <td className="num muted">{f.minimum ?? '—'} / {f.target ?? '—'}</td>
      <td>{f.location || '—'}</td>
      <td>
        <span className="react-badges">
          {low && <span className="biz-state" data-state="pending">低于最低库存</span>}
          {item.count_pending && <span className="biz-state" data-state="returned">盘点结果待处理</span>}
          {!low && !item.count_pending && <span className="biz-state" data-state="posted">正常</span>}
        </span>
        {canManage
          ? <button type="button" data-inventory="open" data-id={item.id}>维护资料与历史</button>
          : <small className="react-sub">在采购验收中选择同单位品目</small>}
      </td>
    </tr>
  );
}
