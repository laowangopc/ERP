import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Rewards, Violations } from './Conduct';

const person = { id: 'e1', code: 'TEST-E001', name: '测试张研发', department: '研发中心' };
const rewards = {
  can_create: true, can_export: true,
  rewards: [{ id: 'r1', version: 3, employee: person, writable: true, editable: ['rewardType', 'title', 'awardedOn', 'reason', 'notes'],
    values: { rewardType: '通报表扬', title: '季度之星', awardedOn: '2026-09-01', amount: '****', reason: '', notes: '' } }],
  punishments: [{ id: 'v9', employee: person, type: '批评教育', title: '多次迟到', occurred_on: '2026-09-10', grade: 'C', code: 'WJ-1', delivered: false }],
};
const base = { id: 'v1', version: 4, code: 'WJ-20260910-ABC123', employee: person, title: '多次迟到', facts: '累计迟到 5 次', occurredOn: '2026-09-10',
  typeCode: '批评教育', grade: 'C', ruleReferences: '考勤制度第 5 条', decisionReason: '按制度', reviews: [], deliveries: [], originals: [],
  created_by: '经办人', created_at: '2026-09-11T00:00:00Z', void_reason: '',
  can_edit: false, can_submit: false, can_review: false, can_deliver: false, can_download: true };
const violations = (item: object) => ({ items: [{ ...base, ...item }], statuses: { DRAFT: '草稿', HR_REVIEW: '待审核', CONFIRMED: '已确认' },
  grades: ['A', 'B', 'C'], results: { RECEIVED: '已签收', REFUSED: '拒收', UNDELIVERED: '未送达' }, can_create: true });

function mockApi(violation: object = {}) {
  const posts: { url: string; body: unknown; headers?: HeadersInit }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      if (url.endsWith('/originals')) {
        posts.push({ url, body: null, headers: init.headers });
        return new Response(JSON.stringify({ ...base, ...violation, version: 5, originals: [{ id: 'o1', filename: '回执.pdf', reason: '上传送达回执', size: 9 }] }));
      }
      posts.push({ url, body: JSON.parse(String(init.body)) });
      return new Response('{"id":"x","version":1}');
    }
    if (url.includes('/hr/rewards')) return new Response(JSON.stringify(rewards));
    if (url.includes('/hr/violations')) return new Response(JSON.stringify(violations(violation)));
    if (url.includes('/hr/archives')) return new Response(JSON.stringify({ items: [{ id: 'e1', values: { name: '测试张研发', employeeNo: 'TEST-E001' } }] }));
    if (url.includes('/hr/dictionary')) return new Response(JSON.stringify({ can_manage: false, categories: [
      { category: 'REWARD_TYPE', items: [{ value: '通报表扬' }, { value: '项目奖励' }] }, { category: 'PUNISHMENT_TYPE', items: [{ value: '批评教育' }] }] }));
    return new Response('{}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '44444444-4444-4444-4444-444444444444' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Rewards', () => {
  it('edits only the fields this account may write', async () => {
    const posts = mockApi();
    render(<Rewards />);
    const row = (await screen.findByText('季度之星')).closest('tr')!;
    expect(within(row).getByText('****')).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: '修改' }));
    expect(screen.queryByLabelText('奖励金额（元）')).toBeNull();
    fireEvent.change(screen.getByLabelText('奖励名称'), { target: { value: '年度之星' } });
    fireEvent.change(screen.getByLabelText('办理原因'), { target: { value: '更正名称' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 3, reason: '更正名称', fields: { id: 'r1', title: '年度之星' } });
    expect((posts[0].body as { fields: object }).fields).not.toHaveProperty('amount');
  });

  it('lists confirmed punishments with delivery state', async () => {
    mockApi();
    render(<Rewards />);
    fireEvent.click(await screen.findByRole('button', { name: '惩处记录' }));
    const row = screen.getByText('WJ-1').closest('tr')!;
    expect(within(row).getByText('待送达')).toBeTruthy();
  });
});

describe('Violations', () => {
  it('approves with a review comment', async () => {
    const posts = mockApi({ status: 'HR_REVIEW', status_label: '待审核', can_review: true });
    render(<Violations />);
    fireEvent.click(await screen.findByRole('button', { name: 'WJ-20260910-ABC123' }));
    fireEvent.click(screen.getByRole('button', { name: '确认' }));
    fireEvent.change(screen.getByLabelText('审核意见'), { target: { value: '事实清楚，同意' } });
    fireEvent.click(screen.getByRole('button', { name: '确认' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/violations/v1/approve');
    expect(posts[0].body).toMatchObject({ version: 4, reason: '事实清楚，同意', fields: { comment: '事实清楚，同意' } });
  });

  it('uploads a receipt and records the delivery with it', async () => {
    const posts = mockApi({ status: 'CONFIRMED', status_label: '已确认', can_deliver: true });
    render(<Violations />);
    fireEvent.click(await screen.findByRole('button', { name: 'WJ-20260910-ABC123' }));
    const form = screen.getByRole('form', { name: '登记送达' });
    fireEvent.change(within(form).getByLabelText('上传回执'), { target: { files: [new File(['%PDF-'], '回执.pdf')] } });
    fireEvent.click(within(form).getByRole('button', { name: '上传' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].headers).toMatchObject({ 'X-Record-Version': '4', 'X-File-Name': encodeURIComponent('回执.pdf') });
    fireEvent.change(within(form).getByLabelText('送达说明'), { target: { value: '本人签收' } });
    fireEvent.change(within(form).getByLabelText('办理原因'), { target: { value: '登记送达' } });
    fireEvent.click(within(form).getByRole('button', { name: '登记送达' }));
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1].url).toBe('/api/erp/office/hr/violations/v1/deliver');
    expect(posts[1].body).toMatchObject({ fields: { result: 'RECEIVED', notes: '本人签收', original_ids: ['o1'] } });
  });
});
