import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleLeave } from './PeopleLeave';

const profile = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'synthetic', employee: null };
const employee = { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发', status: 'active' } };
const balance = { approved_days: '10.00', used_days: '2.00', reserved_days: '1.00', available_days: '7.00' };
const account = { id: 'a1', version: 4, data: { code: 'TEST-LB-1', label: '年休假', status: 'approved', starts_on: '2026-01-01', ends_on: '2026-12-31',
  allocations: {}, exclusions: {}, credits: [{ id: 'c1', on: '2026-01-02', kind: 'opening', days: '10.00', reference: 'NJ-2026' }],
  history: [{ on: '2026-01-02', action: 'approved', actor_identity: { display_name: '测试人事' }, note: '' }] } };
const source = { request_id: 't1', source_version: 3, quantity: '2.00', disposition: 'unclassified', problems: ['待明确归属'],
  source: { data: { code: 'TEST-HR-1', starts_on: '2026-09-10', ends_on: '2026-09-11', status: 'approved' } },
  peers: [{ account_id: 'a2', code: 'TEST-LB-2', days: '1.00', stage: 'reserved' }] };
const detail = { record: account, employee, balance, actions: ['allocate', 'exclude', 'reconcile', 'upload'], staff: true, allocation_open: true,
  issues: [], fingerprint: 'fp-9', sources: [source], originals: [{ id: 'o1', filename: '年假审批.pdf', reason: '核准依据' }] };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"a9"}'); }
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.includes('/leave-balances/a1') || url.endsWith('/leave-balances/a9')) return new Response(JSON.stringify(detail));
    if (url.includes('/people/employees')) return new Response(JSON.stringify({ items: [employee] }));
    if (url.includes('/leave-balances?')) return new Response(JSON.stringify({ items: [{ record: account, employee, balance, allocation_open: true }] }));
    return new Response('{"items":[]}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('PeopleLeave', () => {
  it('opens the new account after creating it', async () => {
    const posts = mockApi();
    const calls = vi.mocked(fetch).mock.calls;
    render(<PeopleLeave profile={profile} />);
    fireEvent.click(await screen.findByRole('button', { name: '登记假额账户' }));
    const form = screen.getByRole('form', { name: '登记假额账户' });
    await within(form).findByRole('option', { name: 'TEST-E001 · 测试张研发' });
    fireEvent.change(within(form).getByLabelText('员工'), { target: { value: 'e1' } });
    fireEvent.change(within(form).getByLabelText('公司核准假类'), { target: { value: '年休假' } });
    fireEvent.change(within(form).getByLabelText('待核准天数'), { target: { value: '10' } });
    fireEvent.change(within(form).getByLabelText('额度制度或批准依据编号'), { target: { value: 'NJ' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '登记' } });
    fireEvent.click(within(form).getByLabelText('我已核对本次员工、天数、来源和依据'));
    fireEvent.click(within(form).getByRole('button', { name: '确认登记假额账户' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 0, fields: { employee_id: 'e1', label: '年休假', opening_days: '10' } });
    await waitFor(() => expect(calls.some(([url]) => String(url).endsWith('/leave-balances/a9'))).toBe(true));
  });

  it('lists balances and allocates a request with evidence, dates and days', async () => {
    const posts = mockApi();
    render(<PeopleLeave profile={profile} />);
    const row = (await screen.findByRole('button', { name: 'TEST-LB-1 · 年休假' })).closest('tr')!;
    expect(within(row).getByText('7.00')).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: 'TEST-LB-1 · 年休假' }));
    fireEvent.click(await screen.findByRole('button', { name: '核对归属' }));
    const form = screen.getByRole('form', { name: '核对请假归属' });
    expect((within(form).getByLabelText('本账户归属天数') as HTMLInputElement).value).toBe('2.00');
    fireEvent.click(within(form).getByLabelText('年假审批.pdf'));
    fireEvent.change(within(form).getByLabelText('批准或核对依据编号'), { target: { value: 'GS-1' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按审批归属' } });
    fireEvent.click(within(form).getByLabelText('我已核对本次员工、天数、来源和依据'));
    fireEvent.click(within(form).getByRole('button', { name: '确认核对请假归属' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/leave-balances/a1/actions/allocate');
    expect(posts[0].body).toMatchObject({ version: 4, fields: { evidence_ids: ['o1'], reference: 'GS-1', days: '2.00', request_id: 't1',
      request_version: 3, starts_on: '2026-09-10', ends_on: '2026-09-11' } });
  });

  it('sends the balance fingerprint when reconciling and opens the source request through the page', async () => {
    const posts = mockApi();
    const openTime = vi.fn();
    render(<PeopleLeave profile={profile} openId="a1" openTime={openTime} />);
    fireEvent.click(await screen.findByRole('button', { name: 'TEST-HR-1' }));
    expect(openTime).toHaveBeenCalledWith('t1');
    fireEvent.click(screen.getByRole('button', { name: '确认余额核对' }));
    const form = screen.getByRole('form', { name: '确认余额核对' });
    fireEvent.click(within(form).getByLabelText('年假审批.pdf'));
    fireEvent.change(within(form).getByLabelText('批准或核对依据编号'), { target: { value: 'HD-1' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '年终核对' } });
    fireEvent.click(within(form).getByLabelText('我已核对本次员工、天数、来源和依据'));
    fireEvent.click(within(form).getByRole('button', { name: '确认确认余额核对' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { fingerprint: 'fp-9', evidence_ids: ['o1'] } });
  });

  it('refuses an evidence action without a chosen original', async () => {
    const posts = mockApi();
    render(<PeopleLeave profile={profile} openId="a1" />);
    fireEvent.click(await screen.findByRole('button', { name: '未计入本账户' }));
    const form = screen.getByRole('form', { name: '登记未计入依据' });
    fireEvent.change(within(form).getByLabelText('批准或核对依据编号'), { target: { value: 'X' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '不计入' } });
    fireEvent.click(within(form).getByLabelText('我已核对本次员工、天数、来源和依据'));
    fireEvent.click(within(form).getByRole('button', { name: '确认登记未计入依据' }));
    expect(await within(form).findByText('请由人事经办先上传本账户实际依据，再选择本次核对的原件。')).toBeTruthy();
    expect(posts.length).toBe(0);
  });
});
