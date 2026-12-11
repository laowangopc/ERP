import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BudgetForm } from './BudgetForm';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const m = (id: string, status = 'active') => ({ id, code: id.toUpperCase(), name: '名称' + id, status });
const masters = { organization: [m('o1')], supplier: [m('s1')], project: [m('p1')], cost_center: [m('c1')] };
const historical = { organization: [m('o1'), m('o9', 'inactive'), m('o8', 'inactive')], supplier: [m('s1')], project: [m('p1')], cost_center: [m('c1')] };

function mockApi(record?: unknown) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: typeof init?.body === 'string' ? JSON.parse(init.body) : null });
    if (!init?.body) return new Response(JSON.stringify({ record }));
    return new Response(JSON.stringify({ id: 'saved-1', kind: 'erp_business_budget', version: 1, data: {} }));
  }));
  return calls;
}

describe('BudgetForm', () => {
  it('creates a budget with allocations and keeps one command key across retries', async () => {
    const calls = mockApi();
    const onSaved = vi.fn();
    render(<BudgetForm base="/b" kind="budget" masters={masters} historicalMasters={historical} kindLabel="预算" onSaved={onSaved} />);
    const form = screen.getByRole('form', { name: '新建预算' });
    fireEvent.change(within(form).getByLabelText('预算名称'), { target: { value: '十二月采购' } });
    fireEvent.change(within(form).getByLabelText('预算月份'), { target: { value: '2026-12' } });
    fireEvent.change(within(form).getByLabelText('预算总额（元）'), { target: { value: '5000' } });
    fireEvent.click(within(form).getByRole('button', { name: '增加归属额度' }));
    const line = within(form).getByRole('group', { name: '归属额度 1' });
    fireEvent.change(within(line).getByLabelText('分配名称'), { target: { value: '行政' } });
    fireEvent.change(within(line).getByLabelText('额度（元）'), { target: { value: '1200' } });
    fireEvent.change(within(line).getByLabelText('项目'), { target: { value: 'p1' } });
    expect(within(line).queryByRole('option', { name: 'O9 · 名称o9（历史资料）' })).toBeNull();
    fireEvent.change(within(form).getByLabelText('编制或调整说明'), { target: { value: '年度计划' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存预算草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ id: 'saved-1' })));
    expect(calls[0].url).toBe('/b/create/budget');
    expect(calls[0].body).toMatchObject({ version: 0, reason: '年度计划', fields: {
      title: '十二月采购', month: '2026-12', purpose: 'purchase', total: '5000',
      lines: [{ title: '行政', amount: '1200', references: { organization: null, supplier: null, project: 'p1', cost_center: null } }],
    } });
    fireEvent.click(within(form).getByRole('button', { name: '保存预算草稿' }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect((calls[1].body as { key: string }).key).toBe((calls[0].body as { key: string }).key);
  });

  it('edits a draft through the edit action and can remove an allocation', async () => {
    const calls = mockApi();
    const row = { id: 'b1', kind: 'erp_business_budget', version: 4, data: { title: '旧预算', month: '2026-11', purpose: 'expense', total: '100',
      lines: [{ id: 'l1', title: '甲', amount: '50', references: { project: { id: 'p1' } } }, { id: 'l2', title: '乙', amount: '50', references: {} }] } };
    render(<BudgetForm base="/b" kind="budget" row={row} masters={masters} historicalMasters={historical} kindLabel="预算" onSaved={vi.fn()} />);
    const form = screen.getByRole('form', { name: '修改预算' });
    expect((within(form).getByLabelText('预算类型') as HTMLSelectElement).value).toBe('expense');
    fireEvent.click(within(within(form).getByRole('group', { name: '归属额度 2' })).getByRole('button', { name: '移除此分配' }));
    fireEvent.change(within(form).getByLabelText('编制或调整说明'), { target: { value: '删去乙' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存预算草稿' }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0].url).toBe('/b/record/budget/b1/actions/edit');
    expect(calls[0].body).toMatchObject({ version: 4, fields: { lines: [{ id: 'l1', references: { project: 'p1' } }] } });
  });

  it('adjusts an approved budget, offering inactive masters it already used', async () => {
    const target = { id: 'b1', kind: 'erp_business_budget', version: 7, data: { code: 'BUDGET-1', month: '2026-12', title: '年度', total: '1000',
      lines: [{ id: 'l1', title: '甲', amount: '1000', references: { organization: { id: 'o9' } } }] } };
    const calls = mockApi(target);
    render(<BudgetForm base="/b" kind="budget_adjustment" budgetId="b1" masters={masters} historicalMasters={historical} kindLabel="预算调整" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建预算调整' });
    expect(within(form).getByText('原预算：BUDGET-1 · 2026-12 · 年度 · 当前总额 1,000.00 元')).toBeTruthy();
    expect(within(form).queryByLabelText('预算名称')).toBeNull();
    const line = within(form).getByRole('group', { name: '归属额度 1' });
    expect(within(line).getByRole('option', { name: 'O9 · 名称o9（历史资料）' })).toBeTruthy();
    expect(within(line).queryByRole('option', { name: 'O8 · 名称o8（历史资料）' })).toBeNull();
    fireEvent.change(within(form).getByLabelText('预算总额（元）'), { target: { value: '1500' } });
    fireEvent.change(within(form).getByLabelText('编制或调整说明'), { target: { value: '追加' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存预算草稿' }));
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0].url).toBe('/b/record/b1');
    expect(calls[1].url).toBe('/b/create/budget_adjustment');
    expect(calls[1].body).toMatchObject({ fields: { total: '1500', budget_id: 'b1', budget_version: 7, lines: [{ id: 'l1', references: { organization: 'o9' } }] } });
  });

  it('shows a server refusal inside the form', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: '分配的归属范围不能重叠。' }), { status: 409 })));
    render(<BudgetForm base="/b" kind="budget" masters={masters} historicalMasters={historical} kindLabel="预算" onSaved={vi.fn()} />);
    const form = screen.getByRole('form', { name: '新建预算' });
    fireEvent.change(within(form).getByLabelText('预算名称'), { target: { value: '甲' } });
    fireEvent.change(within(form).getByLabelText('编制或调整说明'), { target: { value: '测试' } });
    fireEvent.click(within(form).getByRole('button', { name: '保存预算草稿' }));
    expect(await within(form).findByText('分配的归属范围不能重叠。')).toBeTruthy();
  });
});
