import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeriodSourceBody, PeriodSourceForm, PeriodSourcesPanel, PeriodSourceView, periodDecision, type PeriodItem, type PeriodPosition } from './PeriodSources';
import type { BusinessRecord } from '../lib/api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(reply: (url: string, body: unknown) => unknown) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    const out = reply(url, body);
    return out instanceof Response ? out : new Response(JSON.stringify(out ?? { items: [] }));
  }));
  return calls;
}
const item = (key: string, extra: Partial<PeriodItem> = {}): PeriodItem => ({
  key, source_kind: 'erp_document', source_id: 'd-' + key, source_label: '服务分期', source_code: 'SV-' + key, source_date: '2026-11-20', amount: '100.00',
  accounted: '0.00', later_accounted: '0.00', state: 'accounted', basis: '依据' + key, state_digest: 'dg-' + key, documents: [], ...extra,
});
const position = (items: PeriodItem[]): PeriodPosition => ({ month: '2026-11', cutoff: '2026-11-30', pending_count: 2, ready: false, basis: '全公司来源', items });

describe('periodDecision', () => {
  it('follows the classic choice order', () => {
    expect(periodDecision(item('a', { state: 'pending_review' }))).toBe('performance_checked');
    expect(periodDecision(item('a', { state: 'pending_cross_period' }))).toBe('cross_period');
    expect(periodDecision(item('a', { state: 'blocked', source_kind: 'native_purchase_bridge' }))).toBe('native_purchase_excluded');
    expect(periodDecision(item('a', { state: 'blocked', cross_period_reviewable: true }))).toBe('cross_period');
    expect(periodDecision(item('a', { state: 'blocked' }))).toBeNull();
    expect(periodDecision(item('a', { state: 'pending' }))).toBeNull();
  });
});

describe('PeriodSourcesPanel', () => {
  const data = position([
    item('1', { state: 'pending_review', documents: [{ id: 'doc1', code: 'SA-1' }], prior_reviews: [{ id: 'rv0', code: 'PR-0' }] }),
    item('2', { state: 'blocked', source_kind: 'cash_entry', source_label: '原资金', source_code: 'BK-2' }),
    item('3', { state: 'accounted', source_code: 'SV-3' }),
  ]);

  it('filters pending sources and searches by code', () => {
    render(<PeriodSourcesPanel data={data} base="/b" operator />);
    const panel = screen.getByRole('region', { name: '期末业务来源核对 · 2026-11' });
    expect(within(panel).getByText('截至 2026-11-30 · 待处理 2 项 · 请先处理待办；账面平衡不能代替原业务入账核对。')).toBeTruthy();
    expect(within(panel).queryByText('SV-3')).toBeNull();
    fireEvent.click(within(panel).getByLabelText('只看待处理'));
    expect(within(panel).getByText('SV-3')).toBeTruthy();
    fireEvent.change(within(panel).getByLabelText('查找来源'), { target: { value: 'bk-2' } });
    expect(within(panel).queryByText('SV-3')).toBeNull();
    expect(within(panel).getByText('BK-2')).toBeTruthy();
    expect(within(panel).getByText('需修正原单')).toBeTruthy();
  });

  it('hands navigation and review back to the host', () => {
    const links = { open: vi.fn(), review: vi.fn(), detail: vi.fn(), source: vi.fn() };
    render(<PeriodSourcesPanel data={data} base="/b" operator links={links} />);
    fireEvent.click(screen.getAllByRole('button', { name: '查看原单' })[0]);
    expect(links.source).toHaveBeenCalledWith('erp_document', 'd-1', '');
    fireEvent.click(screen.getByRole('button', { name: 'SA-1' }));
    fireEvent.click(screen.getByRole('button', { name: '查看旧核对 PR-0' }));
    expect(links.open.mock.calls).toEqual([['doc1'], ['rv0']]);
    fireEvent.click(screen.getByRole('button', { name: '登记履约核对' }));
    expect(links.review).toHaveBeenCalledWith('2026-11', '1', 'performance_checked');
    fireEvent.click(screen.getAllByRole('button', { name: '查看详情' })[0]);
    expect(links.detail).toHaveBeenCalledWith('2026-11', '1', 'SV-1');
    expect(screen.getAllByRole('link', { name: 'Excel' })[0].getAttribute('href')).toBe('/b/period-sources/2026-11/detail/1/download/xlsx');
    // A blocked cash source has no action of its own.
    expect(screen.queryByRole('button', { name: /跨期/ })).toBeNull();
  });

  it('shows no actions or cash links to non-operators', () => {
    render(<PeriodSourcesPanel data={data} base="/b" />);
    expect(screen.queryByRole('button', { name: '登记履约核对' })).toBeNull();
    expect(screen.getByText('请由财务经办核对原资金')).toBeTruthy();
  });
});

describe('PeriodSourceForm', () => {
  const source = item('7', { state: 'pending_cross_period', source_label: '采购发票', source_code: 'BILL-7', documents: [{ id: 'p1', code: 'PAY-1', posting_date: '2026-12-02', amount: '50.00', journal_id: 'j1' }] });

  it('saves a cross-period draft with the source digest', async () => {
    const calls = mockApi((_url, body) => (body ? { id: 'n1', version: 1, kind: 'erp_business_period_source_review', data: {} } : position([source])));
    const onSaved = vi.fn(), onOpen = vi.fn();
    render(<PeriodSourceForm base="/b" month="2026-11" sourceKey="7" onSaved={onSaved} onOpenRecord={onOpen} />);
    const form = await screen.findByRole('form', { name: '期末跨期处理' });
    expect(screen.getByText('2026-11 · 采购发票 · BILL-7')).toBeTruthy();
    expect(screen.getByText(/确认关联后期入账的跨期依据/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看凭证' }));
    expect(onOpen).toHaveBeenCalledWith('j1');
    fireEvent.change(within(form).getByLabelText('处理原因'), { target: { value: '十二月补登发票' } });
    fireEvent.click(within(form).getByLabelText('已核对所列原单和入账依据'));
    fireEvent.click(within(form).getByRole('button', { name: '保存核对草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls[0].url).toBe('/b/period-sources?month=2026-11');
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/period_source_review');
    expect(post.body).toMatchObject({ version: 0, reason: '十二月补登发票', fields: { month: '2026-11', source_key: '7', state_digest: 'dg-7', decision: 'cross_period' } });
  });

  it('edits a draft and shows a server refusal', async () => {
    const calls = mockApi((_url, body) => (body ? new Response(JSON.stringify({ detail: '来源状态已变化' }), { status: 409 }) : position([item('8', { state: 'pending_review' })])));
    const row = { id: 'r1', version: 3, kind: 'erp_business_period_source_review', data: { month: '2026-11', source_key: '8', reason: '原核对原因' } } as unknown as BusinessRecord;
    render(<PeriodSourceForm base="/b" row={row} onSaved={() => {}} />);
    const form = await screen.findByRole('form', { name: '期末履约核对' });
    fireEvent.submit(form);
    expect(await within(form).findByText('来源状态已变化')).toBeTruthy();
    expect(calls.find((c) => c.body)).toMatchObject({ url: '/b/record/period_source_review/r1/actions/edit', body: { version: 3, reason: '原核对原因' } });
  });

  it('refuses a source that is no longer pending', async () => {
    mockApi(() => position([item('9', { state: 'accounted' })]));
    render(<PeriodSourceForm base="/b" month="2026-11" sourceKey="9" onSaved={() => {}} />);
    expect(await screen.findByText('来源已处理或仍需修正，请刷新期末清单，先核对原单。')).toBeTruthy();
    expect(screen.queryByRole('form')).toBeNull();
  });
});

describe('PeriodSourceView and body', () => {
  it('shows a source detail with its downloads', async () => {
    mockApi(() => ({ basis: '来源依据', item: { source_code: 'SV-1', amounts: { net: '1.00' }, note: null } }));
    render(<PeriodSourceView base="/b" view="detail" month="2026-11" sourceKey="k 1" />);
    expect(await screen.findByText('来源依据')).toBeTruthy();
    expect(screen.getByText('{"net":"1.00"}')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Markdown' }).getAttribute('href')).toBe('/b/period-sources/2026-11/detail/k%201/download/md');
  });

  it('shows the payroll summary only', async () => {
    const calls = mockApi(() => ({ period: '2026-11', code: 'PR-11', totals: { gross: '10.00', deductions: '1.00', net: '9.00' }, employer_contribution: '2.00', expense_reduction: '0.00' }));
    render(<PeriodSourceView base="/b" view="payroll" id="rel1" />);
    expect(await screen.findByText('2026-11 · PR-11')).toBeTruthy();
    expect(screen.getByText('9.00')).toBeTruthy();
    expect(calls[0].url).toBe('/b/payroll-sources/rel1');
  });

  it('renders a receipt with its saved rows, using the receipt month', () => {
    const review = vi.fn();
    const row = { id: 'x', version: 1, kind: 'erp_business_period_source_receipt',
      data: { month: '2026-10', cutoff: '2026-10-31', pending_count: 1, items: [item('5', { state: 'pending_review' })] } } as unknown as BusinessRecord;
    render(<PeriodSourceBody record={row} operator links={{ review }} />);
    expect(screen.getByText('核对月份 2026-10 · 截至 2026-10-31 · 当时待处理 1 项。原核对结果与来源保留，后续更正不会改写本记录。')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '登记履约核对' }));
    expect(review).toHaveBeenCalledWith('2026-10', '5', 'performance_checked');
  });
});
