import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { SocialPayrollForm } from './SocialPayrollForm';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(lists: Record<string, unknown[]> = {}) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) : null });
    if (init?.body) return new Response(JSON.stringify({ id: 'n1', kind: 'erp_business_social_rule', version: 1, data: {} }));
    const hit = Object.keys(lists).find((k) => url.includes(k));
    return new Response(JSON.stringify({ items: hit ? lists[hit] : [] }));
  }));
  return calls;
}
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const finish = (form: HTMLElement, reason = '核对办理') => {
  change(within(form).getByLabelText('办理说明'), reason);
  fireEvent.click(within(form).getByLabelText('已核对适用地区、有效期、基数、比例、工资来源和历史保留'));
  fireEvent.click(within(form).getByRole('button', { name: '保存办理草稿' }));
};

describe('SocialPayrollForm', () => {
  it('saves a rule with several contribution items', async () => {
    const calls = mockApi();
    const onSaved = vi.fn();
    render(<SocialPayrollForm base="/b" kind="social_rule" onSaved={onSaved} />);
    const form = screen.getByRole('form', { name: '社保公积金规则' });
    change(within(form).getByLabelText('规则编码'), 'SZ-2026');
    change(within(form).getByLabelText('规则名称'), '深圳 2026');
    change(within(form).getByLabelText('生效日期'), '2026-01-01');
    change(within(form).getByLabelText('结束日期'), '2026-12-31');
    change(within(form).getByLabelText('法律/制度依据'), '地方通知');
    const first = within(form).getByRole('group', { name: '缴费项目 1' });
    change(within(first).getByLabelText('项目编码'), 'YL');
    change(within(first).getByLabelText('项目名称'), '养老保险');
    change(within(first).getByLabelText('基数上限'), '30000');
    change(within(first).getByLabelText('个人比例%'), '8');
    change(within(first).getByLabelText('单位比例%'), '16');
    fireEvent.click(within(form).getByRole('button', { name: '增加项目' }));
    const second = within(form).getByRole('group', { name: '缴费项目 2' });
    change(within(second).getByLabelText('项目编码'), 'HF');
    change(within(second).getByLabelText('项目名称'), '住房公积金');
    change(within(second).getByLabelText('类别'), 'provident_fund');
    change(within(second).getByLabelText('基数上限'), '30000');
    change(within(second).getByLabelText('个人比例%'), '5');
    change(within(second).getByLabelText('单位比例%'), '5');
    finish(form);
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls[0].url).toBe('/b/create/social_rule');
    expect(calls[0].body).toMatchObject({ version: 0, reason: '核对办理', fields: { code: 'SZ-2026', name: '深圳 2026', legal_basis: '地方通知', items: [
      { code: 'YL', name: '养老保险', category: 'social', base_min: '0.00', base_max: '30000', employee_rate: '8', employer_rate: '16', employee_fixed: '0.00' },
      { code: 'HF', name: '住房公积金', category: 'provident_fund', employee_rate: '5' },
    ] } });
    expect((calls[0].body as { fields: { items: object[] } }).fields.items[0]).not.toHaveProperty('key');
  });

  it('enrolls an employee and fills the rule version from the chosen rule', async () => {
    const calls = mockApi({
      'documents/social_rule': [{ id: 'r1', kind: 'erp_business_social_rule', version: 3, data: { code: 'SZ', name: '深圳' } }],
      'compensation/employees': [{ id: 'e1', code: 'E001', name: '张三' }],
    });
    render(<SocialPayrollForm base="/b" kind="social_enrollment" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '员工参保基数' });
    expect(calls.map((c) => c.url)).toEqual(['/b/documents/social_rule?status=approved&limit=100', '/api/erp/office/compensation/employees?limit=100']);
    change(within(form).getByLabelText('员工'), 'e1');
    change(within(form).getByLabelText('员工工号快照'), 'E001');
    change(within(form).getByLabelText('社保公积金规则'), 'r1');
    expect((within(form).getByLabelText('规则版本') as HTMLInputElement).value).toBe('3');
    expect((within(form).getByLabelText('结束日期') as HTMLInputElement).value).toBe('2199-12-31');
    change(within(form).getByLabelText('生效日期'), '2026-01-01');
    change(within(form).getByLabelText('缴费地'), '深圳');
    change(within(form).getByLabelText('月缴费基数'), '8000');
    finish(form);
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2].body).toMatchObject({ fields: { employee_id: 'e1', employee_code: 'E001', rule_id: 'r1', rule_version: 3,
      effective_from: '2026-01-01', effective_to: '2199-12-31', location: '深圳', base: '8000' } });
  });

  it('records a contribution and its settlement with source versions', async () => {
    let calls = mockApi({
      'documents/payroll_accrual': [{ id: 'a1', kind: 'erp_business_payroll_accrual', version: 2, data: { code: 'GZ-1', payroll_period: '2026-11' } }],
      'documents/social_enrollment': [{ id: 'en1', kind: 'erp_business_social_enrollment', version: 4, data: { employee_code: 'E001', location: '深圳', base: '8000' } }],
    });
    render(<SocialPayrollForm base="/b" kind="social_contribution" onSaved={vi.fn()} />);
    let form = await screen.findByRole('form', { name: '社保公积金缴费批次' });
    expect(within(form).getByRole('option', { name: 'E001 · 深圳 · 8000 元 v4' })).toBeTruthy();
    change(within(form).getByLabelText('已记账工资费用'), 'a1');
    change(within(form).getByLabelText('员工参保基数'), 'en1');
    change(within(form).getByLabelText('办理日期'), '2026-11-30');
    finish(form);
    await waitFor(() => expect(calls).toHaveLength(3));
    expect(calls[2].body).toMatchObject({ fields: { payroll_accrual_id: 'a1', payroll_accrual_version: 2, enrollment_id: 'en1', enrollment_version: 4, posting_date: '2026-11-30' } });
    cleanup();
    calls = mockApi({ 'documents/social_contribution': [{ id: 'c1', kind: 'erp_business_social_contribution', version: 1, data: { code: 'SB-1', payroll_period: '2026-11', total: '2400' } }] });
    render(<SocialPayrollForm base="/b" kind="social_settlement" onSaved={vi.fn()} />);
    form = await screen.findByRole('form', { name: '社保公积金缴费结果' });
    change(within(form).getByLabelText('社保公积金缴费批次'), 'c1');
    change(within(form).getByLabelText('批次版本'), '1');
    change(within(form).getByLabelText('实际缴费日期'), '2026-12-05');
    change(within(form).getByLabelText('实际缴费金额'), '2400');
    change(within(form).getByLabelText('缴费回单/申报编号'), 'HD-9');
    change(within(form).getByLabelText('原件说明'), '银行回单');
    finish(form);
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toMatchObject({ fields: { contribution_id: 'c1', contribution_version: 1, posting_date: '2026-12-05', amount: '2400', reference: 'HD-9', evidence_note: '银行回单' } });
  });

  it('shows a server refusal inside the form', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: '规则有效期与已有规则重叠。' }), { status: 409 })));
    render(<SocialPayrollForm base="/b" kind="social_rule" onSaved={vi.fn()} />);
    const form = screen.getByRole('form', { name: '社保公积金规则' });
    fireEvent.submit(form);
    expect(await within(form).findByText('规则有效期与已有规则重叠。')).toBeTruthy();
  });
});
