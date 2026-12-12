import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PayrollAccountingForm } from './PayrollAccountingForm';
import type { BusinessRecord } from '../lib/api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

type Reply = (url: string, body: unknown) => unknown;
function mockApi(reply: Reply) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    const out = reply(url, body);
    if (out instanceof Response) return out;
    return new Response(JSON.stringify(out ?? { items: [] }));
  }));
  return calls;
}
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const masters = {
  organization: [{ id: 'o1', code: 'ORG', name: '总部' }], supplier: [], project: [{ id: 'p1', code: 'PRJ', name: '项目甲' }], cost_center: [],
};
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }, { data: { code: '2211', name: '应付职工薪酬', purpose: 'payroll' } }];
const release = (id: string, code: string, active = false) => ({ id, version: 3, code, period: '2026-10', totals: { gross: '12000.00', net: '9800.5' }, accounting_active: active });
const rec = (id: string, data: Record<string, unknown>, version = 2): BusinessRecord => ({ id, kind: 'erp_business_x', version, data } as unknown as BusinessRecord);

describe('PayrollAccountingForm', () => {
  it('posts an approved payroll release with its references', async () => {
    const calls = mockApi((url, body) => body ? { id: 'n1', version: 1, kind: 'erp_business_payroll_accrual', data: {} }
      : url.includes('/payroll-sources') ? { items: [release('r1', 'PR-1'), release('r2', 'PR-2', true)] } : undefined);
    const onSaved = vi.fn();
    render(<PayrollAccountingForm base="/b" kind="payroll_accrual" masters={masters} accounts={accounts} kindLabel="薪资汇总入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建薪资汇总入账' });
    const source = within(form).getByLabelText('已核准薪资汇总') as HTMLSelectElement;
    // Releases that already have an active accrual are not offered.
    expect([...source.options].map((o) => o.textContent)).toEqual(['请选择', 'PR-1 · 2026-10 · 收入 12,000.00 元 · 应付净额 9,800.50 元']);
    change(source, 'r1');
    change(within(form).getByLabelText('记账日期'), '2026-10-31');
    change(within(form).getByLabelText('项目'), 'p1');
    change(within(form).getByLabelText('办理说明'), '十月工资入账');
    fireEvent.click(within(form).getByRole('button', { name: '保存草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/payroll_accrual');
    expect(post.body).toMatchObject({ version: 0, reason: '十月工资入账', fields: {
      release_id: 'r1', release_version: 3, posting_date: '2026-10-31',
      references: { organization: null, supplier: null, project: 'p1', cost_center: null },
    } });
  });

  it('records a refund against an earlier payment and resolves a correction code', async () => {
    const accrual = rec('a1', { code: 'PA-1', payroll_period: '2026-10', net: '9800.00' }, 4);
    const calls = mockApi((url, body) => {
      if (body) return { id: 'n2', version: 1, kind: 'erp_business_payroll_settlement', data: {} };
      if (url.includes('/record/a1')) return { record: accrual };
      if (url.includes('/documents/payroll_accrual')) return { items: [] };
      if (url.includes('status=cancelled')) return { items: [rec('c9', { code: 'PS-9' }), rec('c10', { code: 'PS-90' })] };
      if (url.includes('/documents/payroll_settlement')) return { items: [rec('s1', { code: 'PS-1', title: '十月工资', total: '9800.00', direction: 'pay' }), rec('s2', { code: 'PS-2', title: '收回', total: '1.00', direction: 'refund' })] };
      return undefined;
    });
    const onSaved = vi.fn();
    render(<PayrollAccountingForm base="/b" kind="payroll_settlement" accrualId="a1" masters={masters} accounts={accounts} kindLabel="薪资付款与收回" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建薪资付款与收回' });
    // The seeded accrual is fetched and selected even though it is not in the first page.
    expect((within(form).getByLabelText('已入账薪资汇总') as HTMLSelectElement).value).toBe('a1');
    expect([...(within(form).getByLabelText('银行科目') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', '1002']);
    expect([...(within(form).getByLabelText('收回对应的原付款') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 's1']);
    change(within(form).getByLabelText('办理方向'), 'refund');
    change(within(form).getByLabelText('本次金额（元）'), '100.00');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('收回对应的原付款'), 's1');
    change(within(form).getByLabelText('更正的已冲销资金单号（可选）'), 'PS-9');
    change(within(form).getByLabelText('办理说明'), '多付收回');
    fireEvent.click(within(form).getByRole('button', { name: '保存草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: {
      accrual_id: 'a1', accrual_version: 4, liability: 'salary', direction: 'refund', total: '100.00', bank_account: '1002', refund_of: 's1', correction_of: 'c9',
    } });
  });

  it('finds more sources by code and reports how many were found', async () => {
    mockApi((url) => {
      if (url.includes('q=PR-7')) return { items: [release('r7', 'PR-7')], next: 'x' };
      if (url.includes('/payroll-sources')) return { items: [release('r1', 'PR-1')] };
      return undefined;
    });
    render(<PayrollAccountingForm base="/b" kind="payroll_accrual" masters={masters} accounts={accounts} kindLabel="薪资汇总入账" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建薪资汇总入账' });
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入来源' }));
    expect(await within(form).findByText('请先填写来源编号或工资月份。')).toBeTruthy();
    change(within(form).getByLabelText('按汇总编号或工资月份查找来源'), 'PR-7');
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入来源' }));
    expect(await within(form).findByText('本次找到 1 项。还有更多记录，请用完整编号缩小范围。')).toBeTruthy();
    expect((within(form).getByLabelText('已核准薪资汇总') as HTMLSelectElement).options).toHaveLength(3);
  });

  it('edits a draft and shows a server refusal inside the form', async () => {
    const row = rec('d1', { release_id: 'r5', posting_date: '2026-10-30', references: { organization: { id: 'o1' } } }, 6);
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '该薪资汇总已有入账记录。' }), { status: 409 });
      if (url.includes('/payroll-sources/r5')) return release('r5', 'PR-5', true);
      if (url.includes('/payroll-sources')) return { items: [] };
      return undefined;
    });
    const onSaved = vi.fn();
    render(<PayrollAccountingForm base="/b" kind="payroll_accrual" row={row} masters={masters} accounts={accounts} kindLabel="薪资汇总入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '修改薪资汇总入账' });
    expect((within(form).getByLabelText('已核准薪资汇总') as HTMLSelectElement).value).toBe('r5');
    expect((within(form).getByLabelText('组织') as HTMLSelectElement).value).toBe('o1');
    change(within(form).getByLabelText('办理说明'), '改日期');
    fireEvent.click(within(form).getByRole('button', { name: '保存草稿' }));
    expect(await within(form).findByText('该薪资汇总已有入账记录。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/payroll_accrual/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 6, fields: { release_id: 'r5', release_version: 3, posting_date: '2026-10-30' } });
  });
  it('shows its own check when the correction code matches no cancelled payment', async () => {
    const accrual = rec('a1', { code: 'PA-1', payroll_period: '2026-10', net: '9800.00' }, 4);
    const calls = mockApi((url) => (url.includes('/documents/payroll_accrual') ? { items: [accrual] } : { items: [] }));
    render(<PayrollAccountingForm base="/b" kind="payroll_settlement" masters={masters} accounts={accounts} kindLabel="薪资付款与收回" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建薪资付款与收回' });
    change(within(form).getByLabelText('已入账薪资汇总'), 'a1');
    change(within(form).getByLabelText('本次金额（元）'), '10');
    change(within(form).getByLabelText('银行科目'), '1002');
    change(within(form).getByLabelText('更正的已冲销资金单号（可选）'), 'PS-404');
    change(within(form).getByLabelText('办理说明'), '更正付款');
    fireEvent.click(within(form).getByRole('button', { name: '保存草稿' }));
    expect(await within(form).findByText('未找到对应的已冲销薪资资金单，请核对编号。')).toBeTruthy();
    expect(calls.some((c) => c.body)).toBe(false);
  });
});
