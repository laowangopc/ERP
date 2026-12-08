import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleSalarySlips, audience } from './PeopleSalarySlips';

const snapshot = { period: '2026-09', cutoff_on: '2026-09-30', batch_code: 'PAY-09', employee: { id: 'e1', code: 'TEST-E001', name: '测试张研发' },
  totals: { gross: '10000.00', deductions: '1500.00', net: '8500.00' }, employer: '2000.00', individual_tax: null, payment_note: '按原批次发放',
  lines: [{ label: '基本工资', category: 'earning', amount: '10000.00' }, { label: '社保个人', category: 'deduction', amount: '1500.00' }] };
const slip = { id: 's1', version: 3, mode: 'self', actions: ['acknowledge', 'question'], source_check: { message: '依据一致' }, successors: [], management: null,
  view: { code: 'GZT-1', status: 'published', snapshot, employee_explanation: '请核对', published: true, acknowledgements: [], questions: [] } };
const self = { staff: false, operator: false, reviewer: false, employee_id: 'e1', binding_version: 1 };
const operator = { staff: true, operator: true, reviewer: false, employee_id: null, binding_version: null };

function mockApi(profile: object = self, access = { mode: 'self', version: 3, actions: ['acknowledge', 'question'] }) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"s9"}'); }
    if (url.includes('/slips/profile')) return new Response(JSON.stringify(profile));
    if (url.includes('/slips/s1/access')) return new Response(JSON.stringify(access));
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.endsWith('/slips/s1') || url.endsWith('/slips/s9')) return new Response(JSON.stringify(slip));
    if (url.includes('/slips/source')) return new Response(JSON.stringify({ batch_id: 'b1', batch_version: 5, snapshot }));
    if (url.includes('/replacement-options')) return new Response(JSON.stringify({ items: [{ id: 's0', code: 'GZT-0', status: 'published' }] }));
    if (url.includes('/payroll/slips?')) return new Response(JSON.stringify({ items: [] }));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('PeopleSalarySlips', () => {
  it('keys the audience on role and employee link', () => {
    expect(audience(self)).not.toBe(audience({ ...self, binding_version: 2 }));
  });

  it('composes from a payroll batch, requiring the earlier slip when one exists', async () => {
    const posts = mockApi(operator);
    render(<PeopleSalarySlips open={{ batchId: 'b1', employeeId: 'e1' }} openPayroll={() => {}} />);
    const form = await screen.findByRole('form', { name: '编制工资条' });
    const replaces = within(form).getByLabelText('关联原工资条（有发布历史时必选）') as HTMLSelectElement;
    expect(replaces.required).toBe(true);
    fireEvent.change(replaces, { target: { value: 's0' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按原批次更正' } });
    fireEvent.click(within(form).getByLabelText('已核对本次工资条和办理内容，保留原版本及历史'));
    fireEvent.click(within(form).getByRole('button', { name: '确认编制工资条' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/payroll/slips');
    expect(posts[0].body).toMatchObject({ version: 0, reason: '按原批次更正', fields: { batch_id: 'b1', batch_version: 5, employee_id: 'e1', replaces_id: 's0' } });
  });

  it('sends a question with the fixed reason and no reason field', async () => {
    const posts = mockApi();
    render(<PeopleSalarySlips open={{ id: 's1' }} />);
    fireEvent.click(await screen.findByRole('button', { name: '反馈核对问题' }));
    const form = screen.getByRole('form', { name: '反馈核对问题' });
    expect(within(form).queryByLabelText('办理说明')).toBeNull();
    fireEvent.change(within(form).getByLabelText('需要核对的问题'), { target: { value: '加班费缺少一天' } });
    fireEvent.click(within(form).getByLabelText('已核对本次工资条和办理内容，保留原版本及历史'));
    fireEvent.click(within(form).getByRole('button', { name: '确认反馈核对问题' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 3, reason: '反馈本人工资条核对问题', fields: { message: '加班费缺少一天' } });
  });

  it('closes the open slip when its version changed underneath', async () => {
    mockApi(self, { mode: 'self', version: 4, actions: ['acknowledge', 'question'] });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<PeopleSalarySlips open={{ id: 's1' }} />);
    expect(await screen.findByRole('button', { name: '本人已核对' })).toBeTruthy();
    await act(async () => { vi.advanceTimersByTime(15000); });
    expect(await screen.findByText('工资条、薪资岗位或员工关联已有变化，请重新打开当前可见资料。')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '本人已核对' })).toBeNull();
  });
});
