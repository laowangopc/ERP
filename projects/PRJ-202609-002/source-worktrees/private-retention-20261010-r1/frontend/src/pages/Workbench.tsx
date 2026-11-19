import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { ApiError, listWorkItems, type WorkItem } from '../lib/api';

const DOMAINS = { shared: '跨职能', finance: '财务', admin: '行政采购', legal: '法务', people: '人事' } as const;
const STATES = {
  pending: '待处理', in_progress: '跟进中', waiting_approval: '等待原单审批',
  completed: '跟进完成', blocked: '受阻', cancelled: '已取消',
} as const;
const PRIORITIES = { low: '低', normal: '普通', high: '高' } as const;
const KINDS = { reimbursement: '报销', purchase: '采购' } as const;

const today = () => new Date().toLocaleDateString('sv-SE');
const isLate = (item: WorkItem) =>
  !!item.data.due_date && item.data.due_date < today() && !['completed', 'cancelled'].includes(item.data.status);

interface Lane { title: string; steps: string[]; page: string; attr: Record<string, string> }
const LANES: Lane[] = [
  { title: '采购到付款', steps: ['需求', '订单', '收货', '应付', '付款'], page: 'office-business', attr: { 'data-shell-biz-group': 'procurement' } },
  { title: '费用与总账', steps: ['报销', '预算', '资金', '凭证', '结账'], page: 'office-business', attr: { 'data-shell-biz-group': 'finance' } },
  { title: '库存与资产', steps: ['单据', '余额', '盘点', '资产'], page: 'office-business', attr: { 'data-shell-biz-group': 'inventory' } },
  { title: '人员到薪资', steps: ['假勤', '绩效', '薪资', '入账'], page: 'office-people', attr: { 'data-shell-people-group': 'employee' } },
];

type Load = { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready' };

export function Workbench() {
  const [items, setItems] = useState<WorkItem[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [draft, setDraft] = useState('');
  const [load, setLoad] = useState<Load>({ status: 'loading' });
  const [more, setMore] = useState(false);
  const controller = useRef<AbortController | null>(null);

  const fetchPage = useCallback(async (q: string, before?: string) => {
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    const page = await listWorkItems({ q, before }, abort.signal);
    return page;
  }, []);

  const reload = useCallback(async (q: string) => {
    setLoad({ status: 'loading' });
    try {
      const page = await fetchPage(q);
      setItems(page.items);
      setNext(page.next);
      setLoad({ status: 'ready' });
    } catch (error) {
      if ((error as Error).name === 'AbortError') return;
      setLoad({ status: 'error', message: error instanceof ApiError ? error.message : '工作项暂时无法读取，请重试。' });
    }
  }, [fetchPage]);

  useEffect(() => {
    void reload(query);
    return () => controller.current?.abort();
  }, [query, reload]);

  const loadMore = async () => {
    if (!next) return;
    setMore(true);
    try {
      const page = await fetchPage(query, next);
      setItems((current) => [...current, ...page.items]);
      setNext(page.next);
    } catch (error) {
      if ((error as Error).name !== 'AbortError') setLoad({ status: 'error', message: (error as Error).message });
    } finally {
      setMore(false);
    }
  };

  const counts = useMemo(() => ({
    pending: items.filter((x) => x.data.status === 'pending' || x.data.status === 'in_progress').length,
    approval: items.filter((x) => x.data.status === 'waiting_approval').length,
    blocked: items.filter((x) => x.data.status === 'blocked').length,
    late: items.filter(isLate).length,
    done: items.filter((x) => x.data.status === 'completed').length,
  }), [items]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setQuery(draft.trim());
  };

  return (
    <>
      <section className="wb-kpis" aria-label="工作项概况">
        <Kpi label="待处理" value={counts.pending} hint="需要你推进" tone={counts.pending ? 'focus' : undefined} />
        <Kpi label="等待审批" value={counts.approval} hint="原单审批中" />
        <Kpi label="受阻" value={counts.blocked} hint="需协调解决" tone={counts.blocked ? 'danger' : undefined} />
        <Kpi label="已逾期" value={counts.late} hint="超过截止日期" tone={counts.late ? 'warn' : undefined} />
        <Kpi label="已完成" value={counts.done} hint="跟进完成" tone="ok" />
      </section>

      <section className="wb-lanes" aria-label="业务主线">
        <div className="wb-lanes-head">
          <div>
            <p className="ia-kicker">业务主线</p>
            <h2>从这里进入对应链路</h2>
          </div>
          <p className="small muted">工作项负责发现与跟进；审批、收货、付款和登记回到原单页面办理，完成后在报表与审计中追溯。</p>
        </div>
        <div className="wb-lane-grid">
          {LANES.map((lane) => (
            <button key={lane.title} type="button" className="wb-lane" data-page={lane.page} {...lane.attr}>
              <strong>{lane.title}</strong>
              <span>{lane.steps.map((step, i) => <span key={step}>{i > 0 && <i aria-hidden="true">›</i>}{step}</span>)}</span>
            </button>
          ))}
        </div>
      </section>

      <section className="panel wb-list">
        <div className="panel-heading">
          <h2>我的工作项</h2>
          <span className="count">{items.length} 项{next ? '，还有更多' : ''}</span>
        </div>
        <form className="react-filter" role="search" onSubmit={submit}>
          <label>
            工作项名称
            <input type="search" value={draft} maxLength={160} placeholder="按名称查找" onChange={(e) => setDraft(e.target.value)} />
          </label>
          <button type="submit">查询</button>
          {query && <button type="button" className="quiet" onClick={() => { setDraft(''); setQuery(''); }}>清除条件</button>}
        </form>

        {load.status === 'loading' && <p className="shell-loading">正在读取本人可查看的工作项…</p>}
        {load.status === 'error' && (
          <div className="react-error" role="alert">
            <p>{load.message}</p>
            <button type="button" onClick={() => void reload(query)}>重新读取</button>
          </div>
        )}
        {load.status === 'ready' && items.length === 0 && (
          <div className="wb-empty">
            <strong>{query ? '没有符合条件的工作项' : '还没有本人可查看的工作项'}</strong>
            <p className="small muted">新建一条工作项，或从原单页面发起跟进。</p>
          </div>
        )}
        {load.status === 'ready' && items.length > 0 && (
          <ul className="wb-items">
            {items.map((item) => <WorkRow key={item.id} item={item} />)}
          </ul>
        )}
        {load.status === 'ready' && next && (
          <button type="button" className="react-more" disabled={more} onClick={() => void loadMore()}>
            {more ? '正在读取…' : '加载更多'}
          </button>
        )}
      </section>
    </>
  );
}

function Kpi({ label, value, hint, tone }: { label: string; value: number; hint: string; tone?: string }) {
  return (
    <div className={'wb-kpi' + (tone ? ' wb-kpi-' + tone : '')}>
      <span>{label}</span>
      <strong>{value}</strong>
      <small>{hint}</small>
    </div>
  );
}

function WorkRow({ item }: { item: WorkItem }) {
  const d = item.data;
  const late = isLate(item);
  const source = d.links?.business_source;
  return (
    <li className="wb-item" data-status={d.status} data-priority={d.priority}>
      <span className="wb-dot" aria-hidden="true" />
      <div className="wb-item-main">
        <h3>{d.title}</h3>
        <p className="wb-meta">
          <span className="wb-tag">{DOMAINS[d.domain] ?? d.domain}</span>
          <span className="wb-state">{STATES[d.status] ?? '待核对'}</span>
          <span className="wb-priority">{PRIORITIES[d.priority] ?? ''}优先级</span>
          <span className={'wb-due' + (late ? ' is-late' : '')}>{late ? '已逾期 · ' : ''}{d.due_date ?? '未设截止日期'}</span>
          <span>创建人：{d.office_owner?.display_name}</span>
        </p>
        {!source && <p>尚未关联报销或采购原单。</p>}
        {source && !source.available && <p className="note-block">{source.message}</p>}
        {source?.available && source.current && (
          <>
            <p>原单：{KINDS[source.kind ?? 'purchase']} · {source.current.code} · {source.current.title}；{source.current.amount} 元</p>
            <p className={source.needs_recheck ? 'note-block' : 'small muted'}>{source.message}</p>
          </>
        )}
      </div>
      <div className="wb-item-action">
        {/* Opens the existing detail drawer through office_work_items.js. */}
        <button type="button" data-ow="open" data-id={item.id}>查看与跟进</button>
      </div>
    </li>
  );
}
