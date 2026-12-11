import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { EmployeeAdvanceSourceForm } from './EmployeeAdvanceSourceForm';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(options: unknown) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) : null });
    if (!init?.body) return new Response(JSON.stringify(options));
    return new Response(JSON.stringify({ id: 'new-1', kind: 'erp_business_x', version: 1, data: {} }));
  }));
  return calls;
}

const clearance = (id: string, amount: string) => ({ id, source_id: 'src-' + id, code: 'BX-' + id, title: '差旅', claimant: '张三', approved_amount: amount,
  source_version: 3, original_count: 2, employee_advance_funding_id: 'f1', employee_advance_loan_basis: { loan: 'L1' }, references: { project: 'p1' } });

describe('EmployeeAdvanceSourceForm', () => {
  it('clears an advance with an expense, following the selected source', async () => {
    const calls = mockApi({ items: [clearance('a', '300.00'), clearance('b', '80.00')] });
    const onSaved = vi.fn();
    render(<EmployeeAdvanceSourceForm base="/b" kind="employee_advance_expense_clearance" sourceId="f1" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '报销核销员工借款' });
    expect(calls[0].url).toBe('/b/employee-advance-clearance-options/f1?limit=100');
    expect((within(form).getByLabelText('本次金额（元）') as HTMLInputElement).value).toBe('300.00');
    expect(within(form).getByText('原报销 BX-a，原件 2 份；员工、归属和借款余额由服务端重新核对。')).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('报销来源'), { target: { value: 'b' } });
    expect((within(form).getByLabelText('本次金额（元）') as HTMLInputElement).value).toBe('80.00');
    expect(within(form).getByRole('option', { name: 'BX-b · 差旅 · 张三 · 已核准 80.00 元 · 来源 v3' })).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('办理日期'), { target: { value: '2026-12-10' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '报销冲借款' } });
    fireEvent.click(within(form).getByLabelText('已核对员工、原件、金额、来源版本和历史保留规则'));
    fireEvent.click(within(form).getByRole('button', { name: '保存办理草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls[1].url).toBe('/b/create/employee_advance_expense_clearance');
    expect(calls[1].body).toMatchObject({ version: 0, reason: '报销冲借款', fields: {
      source_id: 'src-b', source_version: 3, posting_date: '2026-12-10', employee_advance_funding_id: 'f1',
      employee_advance_loan_basis: { loan: 'L1' }, amount: '80.00', references: { project: 'p1' } } });
  });

  it('adopts a legacy loan without date or amount', async () => {
    const calls = mockApi({ loan_id: 'loan1', loan_code: 'JK-1', employee_code: 'E1', employee_name: '李四', amount: '500', remaining: '200', loan_version: 5,
      employee_id: 'emp1', basis_sha256: 'abc' });
    render(<EmployeeAdvanceSourceForm base="/b" kind="employee_advance_legacy_adoption" sourceId="loan1" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '采用旧员工借款' });
    expect(calls[0].url).toBe('/b/employee-advance-legacy-options/loan1');
    expect(within(form).queryByLabelText('办理日期')).toBeNull();
    expect(within(form).queryByLabelText('本次金额（元）')).toBeNull();
    expect(within(form).getByText('原生往来 JK-1，原员工 李四；采用只建立历史归属，不新增债权。')).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '采用旧借款' } });
    fireEvent.click(within(form).getByRole('checkbox'));
    fireEvent.click(within(form).getByRole('button', { name: '保存办理草稿' }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toMatchObject({ fields: { source_id: 'loan1', source_version: 5, employee_id: 'emp1', basis_sha256: 'abc' } });
  });

  it('says when no source is currently usable', async () => {
    mockApi({ items: [] });
    render(<EmployeeAdvanceSourceForm base="/b" kind="employee_advance_payroll_offset" sourceId="f1" onSaved={vi.fn()} />);
    expect(await screen.findByText('当前没有满足员工、原件、版本和余额约束的可选来源。')).toBeTruthy();
    expect(screen.queryByRole('form')).toBeNull();
  });
});
