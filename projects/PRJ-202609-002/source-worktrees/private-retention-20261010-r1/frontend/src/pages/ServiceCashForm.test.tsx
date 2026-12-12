import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ServiceCashForm } from './ServiceCashForm';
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
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const masters = { organization: [], supplier: [{ id: 's1', code: 'SUP', name: '供应商甲' }], project: [], cost_center: [] };
const accounts = [{ data: { code: '1002', name: '银行存款', purpose: 'bank' } }];
const customers = [{ id: 'c1', data: { code: 'CUS', name: '客户甲' } }];
const rec = (id: string, kind: string, data: Record<string, unknown>, version = 1) => ({ id, kind: 'erp_business_' + kind, version, data } as unknown as BusinessRecord);
const accrual = (id: string, obligation: string, term: string) => rec(id, 'service_accrual', { code: 'SA-' + id, party_name: '对方', title: '服务', native_obligation_id: obligation, lines: [{ term_key: term }] });
const obligation = { id: 'ob1', code: 'OB-1', party: '对方甲', title: '年度服务', direction: 'payable',
  settlements: [
    { id: 'al1', status: 'active', direction: 'payment', reference: 'BANK-1', term_key: 't1', amount: '1000.00' },
    { id: 'al0', status: 'released', direction: 'payment', reference: 'BANK-0', term_key: 't1', amount: '5.00' },
  ] };
const allocation = (direction = 'payment') => ({
  allocation: { id: 'al1', version: 3, data: { term_key: 't1', direction, amount: '1000.00' } },
  obligation: { id: 'ob1', code: 'OB-1', party: '对方甲', direction: 'payable' },
  cash: { facts: { reference: 'BANK-1', parent_id: 'nc1' } },
});
const saved = { id: 'n1', version: 1, kind: 'erp_business_obligation_cash', data: {} };
const lists = (url: string) => {
  if (url.includes('/documents/service_accrual')) return { items: [accrual('a1', 'ob1', 't1'), accrual('a2', 'ob1', 't2'), accrual('a3', 'ob9', 't1')] };
  if (url.includes('/documents/obligation_cash')) return { items: [
    rec('k1', 'obligation_cash', { code: 'OC-1', party_name: '对方', title: '预付', direction: 'payment', native_cash_id: 'nc1', native_obligation_id: 'ob1', term_key: 't1' }),
    rec('k2', 'obligation_cash', { code: 'OC-2', party_name: '对方', title: '退款', direction: 'refund_in' }),
  ] };
  if (url.includes('/service-sources?')) return { items: [] };
  return undefined;
};

describe('ServiceCashForm', () => {
  it('splits a cash allocation over accruals of the same term and shows the remainder', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/service-cash-sources/al1')) return allocation();
      if (url.includes('/service-sources/ob1')) return obligation;
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<ServiceCashForm base="/b" kind="obligation_cash" sourceId="ob1" allocationId="al1" masters={masters} accounts={accounts} customers={customers} kindLabel="公司资金归属入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建公司资金归属入账' });
    expect(await within(form).findByText('OB-1 · 对方甲 · 分期 t1 · 付款 1,000.00 元 · 原流水 BANK-1')).toBeTruthy();
    // The seeded obligation is fetched since it is not in the first page; released allocations are not offered.
    expect((within(form).getByLabelText('原公司往来') as HTMLSelectElement).value).toBe('ob1');
    expect([...(within(form).getByLabelText('实际资金归属') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'al1']);
    // A payment is not a refund: no refund source, and a payable obligation needs no customer.
    expect(within(form).getByLabelText('退款对应的原资金入账单').closest('label')!.hidden).toBe(true);
    expect(within(form).getByLabelText('客户（应收必选）').closest('label')!.hidden).toBe(true);
    change(within(form).getByLabelText('银行存款科目'), '1002');
    change(within(form).getByLabelText('供应商（应付必选）'), 's1');
    fireEvent.click(within(form).getByRole('button', { name: '增加本次履约核销' }));
    const part = await within(form).findByRole('group', { name: '本次核销履约 1' });
    // Only accruals of the same obligation and term can be cleared.
    expect([...(within(part).getByLabelText('本分期的已入账履约单') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'a1']);
    change(within(part).getByLabelText('本分期的已入账履约单'), 'a1');
    change(within(part).getByLabelText('本次核销或退回履约款（元）'), '400.5');
    expect(within(form).getByText('本次原资金 1000.00 元 · 履约核销 400.50 元 · 保留为预付或预收 599.50 元。')).toBeTruthy();
    change(within(part).getByLabelText('本次核销或退回履约款（元）'), '1.234');
    expect(within(form).getByText('请核对各项金额，最多填写两位小数。')).toBeTruthy();
    change(within(part).getByLabelText('本次核销或退回履约款（元）'), '400.50');
    change(within(form).getByLabelText('办理说明'), '按验收核销');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/obligation_cash');
    expect(post.body).toMatchObject({ version: 0, reason: '按验收核销', fields: {
      source_id: 'al1', source_version: 3, bank_account: '1002', cash_id: null, customer_id: null, party_relation: '',
      references: { organization: null, supplier: 's1', project: null, cost_center: null },
      applications: [{ accrual_id: 'a1', amount: '400.50' }],
    } });
  });

  it('for a refund offers the original cash entry and hides the references', async () => {
    mockApi((url) => {
      if (url.includes('/service-cash-sources/al1')) return allocation('refund_in');
      if (url.includes('/service-sources/ob1')) return obligation;
      if (url.includes('/service-sources?')) return { items: [obligation] };
      return lists(url);
    });
    render(<ServiceCashForm base="/b" kind="obligation_cash" masters={masters} accounts={accounts} customers={customers} kindLabel="公司资金归属入账" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建公司资金归属入账' });
    fireEvent.click(within(form).getByRole('button', { name: '增加本次履约核销' }));
    expect(await within(form).findByText('请先读取原流水。')).toBeTruthy();
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取原资金和核对余额。')).toBeTruthy();
    // Refund cash entries are never offered as a source.
    expect([...(within(form).getByLabelText('退款对应的原资金入账单') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'k1']);
    fireEvent.click(within(form).getByRole('button', { name: '读取本往来资金归属' }));
    expect(await within(form).findByText('请选择原公司往来。')).toBeTruthy();
    change(within(form).getByLabelText('原公司往来'), 'ob1');
    fireEvent.click(within(form).getByRole('button', { name: '读取本往来资金归属' }));
    expect(await within(form).findByText('请选择本往来的实际资金归属，再读取原流水。')).toBeTruthy();
    change(within(form).getByLabelText('实际资金归属'), 'al1');
    fireEvent.click(within(form).getByRole('button', { name: '读取原流水' }));
    expect(await within(form).findByText(/付款收回 1,000.00 元/)).toBeTruthy();
    expect(within(form).getByLabelText('退款对应的原资金入账单').closest('label')!.hidden).toBe(false);
    expect(within(form).getByLabelText('组织').closest('label')!.hidden).toBe(true);
    fireEvent.click(within(form).getByRole('button', { name: '增加本次履约核销' }));
    change(within(await within(form).findByRole('group', { name: '本次核销履约 1' })).getByLabelText('本次核销或退回履约款（元）'), '1000');
    expect(within(form).getByText('本次原资金 1000.00 元 · 履约核销 1000.00 元 · 退回原未用预付或预收 0.00 元。')).toBeTruthy();
    // Changing the chosen allocation after reading it must be read again.
    change(within(form).getByLabelText('实际资金归属'), '');
    fireEvent.submit(form);
    expect(await within(form).findByText('原往来或资金选择已改变，请重新读取。')).toBeTruthy();
  });

  it('clears part of an advance against an accrual', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/record/k1')) return { record: rec('k1', 'obligation_cash', { code: 'OC-1', term_key: 't1', native_obligation_id: 'ob1' }), cash_position: { advance: '800.00' } };
      if (url.includes('/record/k9')) return { record: rec('k9', 'obligation_cash', { code: 'OC-9' }), cash_position: null };
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<ServiceCashForm base="/b" kind="service_advance_apply" cashId="k1" masters={masters} accounts={accounts} customers={customers} kindLabel="预付预收核销" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建预付预收核销' });
    expect(await within(form).findByText('OC-1 · 原分期 t1 · 当前尚未核销预付或预收 800.00 元。')).toBeTruthy();
    expect([...(within(form).getByLabelText('本分期已入账履约单') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'a1']);
    change(within(form).getByLabelText('本分期已入账履约单'), 'a1');
    change(within(form).getByLabelText('本次核销金额（元）'), '300');
    change(within(form).getByLabelText('记账日期'), '2026-11-30');
    change(within(form).getByLabelText('办理说明'), '核销预付');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls.find((c) => c.body)!.body).toMatchObject({ fields: { cash_id: 'k1', accrual_id: 'a1', amount: '300', posting_date: '2026-11-30' } });
    // A cash entry without an open advance is refused by the form.
    change(within(form).getByLabelText('按原单编号或名称查找'), 'OC');
    change(within(form).getByLabelText('查找范围'), 'cash');
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(url.includes('/record/k9')
      ? { record: rec('k9', 'obligation_cash', { code: 'OC-9' }), cash_position: null }
      : { items: [rec('k9', 'obligation_cash', { code: 'OC-9', party_name: '对方', title: '收款', direction: 'receipt' })], next: 'more' }))));
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入可选记录' }));
    expect(await within(form).findByText('找到 1 项。还有更多，请用完整编号缩小范围。')).toBeTruthy();
    change(within(form).getByLabelText('原预付或预收资金入账单'), 'k9');
    fireEvent.click(within(form).getByRole('button', { name: '读取原预付款余额' }));
    expect(await within(form).findByText('请选择已入账的普通收付款，退款和已冲销记录不能作为原预付款。')).toBeTruthy();
  });

  it('edits a draft and shows a server refusal', async () => {
    const draft = rec('d1', 'obligation_cash', {
      native_obligation_id: 'ob1', native_allocation_id: 'al1', bank_account: '1002', references: { supplier: { id: 's1' } },
      applications: [{ id: 'p1', accrual_id: 'a1', amount: '200.00' }],
    }, 5);
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '核销金额超过履约单未结余额。' }), { status: 409 });
      if (url.includes('/service-cash-sources/al1')) return allocation();
      if (url.includes('/service-sources/ob1')) return obligation;
      return lists(url);
    });
    const onSaved = vi.fn();
    render(<ServiceCashForm base="/b" kind="obligation_cash" row={draft} masters={masters} accounts={accounts} customers={customers} kindLabel="公司资金归属入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '修改公司资金归属入账' });
    const part = await within(form).findByRole('group', { name: '本次核销履约 1' });
    expect((within(part).getByLabelText('本次核销或退回履约款（元）') as HTMLInputElement).value).toBe('200.00');
    expect((within(form).getByLabelText('实际资金归属') as HTMLSelectElement).value).toBe('al1');
    change(within(form).getByLabelText('办理说明'), '修改金额');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    expect(await within(form).findByText('核销金额超过履约单未结余额。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/obligation_cash/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 5, fields: { applications: [{ id: 'p1', accrual_id: 'a1', amount: '200.00' }] } });
  });
});
