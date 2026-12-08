import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleAdvances, advanceAudience } from './PeopleAdvances';

const employee = { id: 'e1', code: 'TEST-E001', name: '测试张研发' };
const fields = { code: 'TEST-EA-1', name: '出差备用金', employee_id: 'e1', category: 'expense_advance', amount: '3000.00', requested_on: '2026-12-01',
  expected_payment_on: '2026-12-02', return_by: '2026-12-31', purpose: '外地项目差旅备用' };
const funding = { reserved: '0.00', funded: '3000.00', current_linked_outstanding: '1200.00', problems: [], scope: '仅列本申请家族已关联的发放和员工应收。', sha256: 'f1',
  items: [{ id: 'b1', code: 'FK-9', actual_on: '2026-12-02', posting_date: '2026-12-02', amount: '3000.00', active: true, remaining: '1200.00', loan_status: 'open', document_id: 'doc1' }] };
const record = (over: Record<string, unknown> = {}) => ({ id: 'a1', version: 4, mode: 'finance', actions: ['revise', 'upload'], superseded: false, status_label: '已按申请关联发放',
  financial_stage: '批准申请与实际付款分别记录。', funding, originals: [{ id: 'o1', filename: '借款单.pdf' }],
  data: { status: 'approved', fields, employee, replaces_id: null, history: [{ at: '2026-12-01', action: 'approve', previous_version: 3, previous: { fields: { ...fields, amount: '2500.00' } } }] }, ...over });

function mockApi(profile: Record<string, unknown> = { operator: true, reviewer: false, employee: null, data_mode: 'test' }) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"a2"}'); }
    if (url.endsWith('/employee-advances/profile')) return new Response(JSON.stringify(profile));
    if (url.includes('/employee-advances/employees')) return new Response(JSON.stringify({ items: [employee] }));
    if (url.includes('/employee-advances?')) return new Response(JSON.stringify({ items: [{ id: 'a1', version: 4, fields, status: 'approved', status_label: '已按申请关联发放', employee }],
      source_issues: [{ code: 'OLD-1', employee: '', status: '', problem: '原申请字段不完整' }], next: null }));
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [{ id: 'r1', at: '2026-12-03', source_version: 4, audience: 'finance' }] }));
    if (url.endsWith('/funding-options')) return new Response(JSON.stringify({ request_id: 'a1', approved_version: 4, code: 'TEST-EA-1', available: '0.00' }));
    if (url.includes('employee-advance-return-options/doc1')) return new Response(JSON.stringify({ funding_id: 'doc1', remaining: '1200.00' }));
    if (url.endsWith('/employee-advances/a1') || url.endsWith('/employee-advances/a2')) return new Response(JSON.stringify(record()));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

const finish = (form: HTMLElement) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按原借款单登记' } });
  fireEvent.click(within(form).getByLabelText('已核对员工、金额、用途和日期，保留原申请及历史报告'));
  fireEvent.click(within(form).getByRole('button', { name: '保存本次办理' }));
};

describe('PeopleAdvances', () => {
  it('keys the audience on role and employee link', () => {
    expect(advanceAudience({ operator: true, reviewer: false, employee: null })).not.toBe(advanceAudience({ operator: true, reviewer: false, employee }));
  });

  it('lists requests with source issues and creates one for a searched employee', async () => {
    const posts = mockApi();
    render(<PeopleAdvances />);
    expect(await screen.findByText('TEST-EA-1')).toBeTruthy();
    expect(screen.getByText('原申请字段不完整')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '申请借款或备用金' }));
    const form = screen.getByRole('form', { name: '员工借款与备用金申请' });
    expect((within(form).getByLabelText('申请编号') as HTMLInputElement).value).toMatch(/^TEST-EA-/);
    fireEvent.change(within(form).getByLabelText('工号或姓名'), { target: { value: '张' } });
    fireEvent.click(within(form).getByRole('button', { name: '查询员工' }));
    await within(form).findByRole('option', { name: 'TEST-E001 · 测试张研发' });
    fireEvent.change(within(form).getByLabelText('申请员工'), { target: { value: 'e1' } });
    fireEvent.change(within(form).getByLabelText('申请名称'), { target: { value: '差旅备用金' } });
    fireEvent.change(within(form).getByLabelText('类别'), { target: { value: 'employee_loan' } });
    fireEvent.change(within(form).getByLabelText('申请金额（元）'), { target: { value: '5000' } });
    fireEvent.change(within(form).getByLabelText('预计归还日期'), { target: { value: '2027-01-31' } });
    fireEvent.change(within(form).getByLabelText('用途与归还安排'), { target: { value: '项目差旅，次月工资前归还' } });
    finish(form);
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/employee-advances');
    expect(posts[0].body).toMatchObject({ version: 0, reason: '按原借款单登记', fields: { employee_id: 'e1', category: 'employee_loan', amount: '5000', return_by: '2027-01-31', currency: 'CNY' } });
    expect(await screen.findByRole('region', { name: '借款申请 出差备用金' })).toBeTruthy();
  });

  it('shows funding, history and reports, and hands returns and clearance to the business page', async () => {
    mockApi();
    const openReturn = vi.fn(), openSource = vi.fn(), openFunding = vi.fn(), openDocument = vi.fn();
    render(<PeopleAdvances openId="a1" openReturn={openReturn} openSource={openSource} openFunding={openFunding} openDocument={openDocument} />);
    const detail = await screen.findByRole('region', { name: '借款申请 出差备用金' });
    expect(within(detail).getByText('已按申请关联发放')).toBeTruthy();
    expect(within(detail).getByText('2,500.00')).toBeTruthy();
    expect(within(detail).getByRole('link', { name: '借款单.pdf' }).getAttribute('href')).toBe('/api/erp/office/employee-advances/a1/originals/o1');
    expect(await within(detail).findByRole('link', { name: 'Excel' })).toBeTruthy();
    fireEvent.click(within(detail).getByRole('button', { name: '报销核销' }));
    expect(openSource).toHaveBeenCalledWith('employee_advance_expense_clearance', 'doc1');
    fireEvent.click(within(detail).getByRole('button', { name: '办理归还' }));
    await waitFor(() => expect(openReturn).toHaveBeenCalledWith({ funding_id: 'doc1', remaining: '1200.00' }));
    fireEvent.click(within(detail).getByRole('button', { name: '关联实际付款并入账' }));
    await waitFor(() => expect(openFunding).toHaveBeenCalledWith(expect.objectContaining({ request_id: 'a1', approved_version: 4 })));
    fireEvent.click(within(detail).getByRole('button', { name: '查看原单' }));
    expect(openDocument).toHaveBeenCalledWith('doc1');
  });

  it('revises an approved request against the shown version and opens the new one', async () => {
    const posts = mockApi();
    render(<PeopleAdvances openId="a1" />);
    const detail = await screen.findByRole('region', { name: '借款申请 出差备用金' });
    fireEvent.click(within(detail).getByRole('button', { name: '创建更正版本' }));
    const form = within(detail).getByRole('form', { name: '创建更正申请' });
    expect((within(form).getByLabelText('申请编号') as HTMLInputElement).value).toBe('');
    expect((within(form).getByLabelText('申请员工') as HTMLSelectElement).disabled).toBe(true);
    fireEvent.change(within(form).getByLabelText('申请编号'), { target: { value: 'TEST-EA-1R' } });
    finish(form);
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/employee-advances/a1/actions/revise');
    expect(posts[0].body).toMatchObject({ version: 4, fields: { code: 'TEST-EA-1R', amount: '3000.00', employee_id: 'e1' } });
  });

  it('an employee sees no funding actions and cannot pick another employee', async () => {
    mockApi({ operator: false, reviewer: false, employee, data_mode: 'test' });
    render(<PeopleAdvances openId="a1" openReturn={vi.fn()} openSource={vi.fn()} />);
    const detail = await screen.findByRole('region', { name: '借款申请 出差备用金' });
    expect(within(detail).queryByRole('button', { name: '办理归还' })).toBeNull();
    expect(within(detail).queryByRole('button', { name: '关联实际付款并入账' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '申请借款或备用金' }));
    const form = screen.getByRole('form', { name: '员工借款与备用金申请' });
    expect(within(form).queryByLabelText('工号或姓名')).toBeNull();
    expect((within(form).getByLabelText('申请员工') as HTMLSelectElement).value).toBe('e1');
  });
});
