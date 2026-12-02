import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleTime } from './PeopleTime';

const profile = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'synthetic', employee: { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } } };
const employee = { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发', status: 'active' } };
const record = { id: 't1', version: 3, data: { code: 'TEST-HR-1', category: 'leave', status: 'approved', starts_on: '2026-09-10', ends_on: '2026-09-11',
  quantity: '2.00', unit: 'days', actual_quantity: null, request_reference: 'QJ-1', note: '年假',
  policy_links: [{ policy_id: 'p1', policy_version: 1, clause: 1, stage: 'decision', extra: 'x' }],
  history: [{ on: '2026-09-09', action: 'requested', actor_identity: { display_name: '测试张研发' }, note: '申请年假' }] } };
const detail = { record, employee, staff: true, actions: ['actual', 'cancel', 'policies'],
  originals: [{ id: 'o1', filename: '假条.pdf', reason: '上传', office_employee_visible: true }],
  policy: { fingerprint: 'fp-1', needs_recheck: false, sources: [{ stage: 'decision', citation: { title: '考勤制度', heading: '第五条' }, problems: [] }], requirements: [] } };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"t9"}'); }
    if (url.includes('/time/t1/reports')) return new Response(JSON.stringify({ items: [{ id: 'r1', at: '2026-09-12', audience: 'staff' }] }));
    if (url.includes('/time/t1')) return new Response(JSON.stringify(detail));
    if (url.includes('/time?')) return new Response(JSON.stringify({ items: [{ record, employee }] }));
    if (url.includes('/people/employees')) return new Response(JSON.stringify({ items: [employee] }));
    if (url.includes('/people/policies')) return new Response(JSON.stringify({ items: [{ id: 'p2', version: 4, title: '加班制度', clauses: [{ number: 2, heading: '第二条' }] }] }));
    return new Response('{}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '77777777-7777-7777-7777-777777777777' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('PeopleTime', () => {
  it('opens an item by id and records the actual result with the policy fingerprint', async () => {
    const posts = mockApi();
    render(<PeopleTime profile={profile} openId="t1" />);
    expect(await screen.findByText('申请 2.00 天 · 实际 尚未登记')).toBeTruthy();
    expect(screen.getByText('第五条')).toBeTruthy();
    expect(await screen.findByRole('link', { name: 'Excel' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '登记实际结果' }));
    fireEvent.change(screen.getByLabelText('实际数量'), { target: { value: '1.5' } });
    fireEvent.change(screen.getByLabelText('实际结果或更正依据编号'), { target: { value: 'KQ-9' } });
    fireEvent.change(screen.getByLabelText('办理说明'), { target: { value: '按考勤结果登记' } });
    fireEvent.click(screen.getByRole('button', { name: '确认登记实际结果' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/time/t1/actions/actual');
    expect(posts[0].body).toMatchObject({ version: 3, reason: '按考勤结果登记',
      fields: { actual_quantity: '1.5', reference: 'KQ-9', policy_fingerprint: 'fp-1' } });
    expect(await screen.findByText('登记实际结果已保存。')).toBeTruthy();
  });

  it('adds a policy link while keeping existing links (only their four keys)', async () => {
    const posts = mockApi();
    render(<PeopleTime profile={profile} openId="t1" />);
    fireEvent.click(await screen.findByRole('button', { name: '关联制度' }));
    await screen.findByRole('option', { name: '加班制度 · 第二条' });
    fireEvent.change(screen.getByLabelText('有效制度条款'), { target: { value: 'p2:2' } });
    fireEvent.change(screen.getByLabelText('办理说明'), { target: { value: '补充制度依据' } });
    fireEvent.click(screen.getByRole('button', { name: '确认关联制度' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { links: [
      { policy_id: 'p1', policy_version: 1, clause: 1, stage: 'decision' }, { policy_id: 'p2', policy_version: 4, clause: 2, stage: 'decision' }] } });
    expect(JSON.stringify(posts[0].body)).not.toContain('extra');
  });

  it('submits a new item with the unit for its category', async () => {
    const posts = mockApi();
    render(<PeopleTime profile={profile} />);
    fireEvent.click(await screen.findByRole('button', { name: '提交人事事项' }));
    const form = await screen.findByRole('form', { name: '提交人事事项' });
    await within(form).findByRole('option', { name: 'TEST-E001 · 测试张研发' });
    fireEvent.change(within(form).getByLabelText('事项类别'), { target: { value: 'overtime' } });
    fireEvent.change(within(form).getByLabelText('申请或事实依据编号'), { target: { value: 'JB-1' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '周末加班' } });
    fireEvent.click(within(form).getByRole('button', { name: '确认提交人事事项' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/time');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { category: 'overtime', unit: 'hours', employee_id: 'e1', code: 'TEST-HR-777777777777', request_reference: 'JB-1' } });
  });
});
