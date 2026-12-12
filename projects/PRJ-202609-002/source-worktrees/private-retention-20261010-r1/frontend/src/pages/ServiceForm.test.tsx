import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ServiceForm } from './ServiceForm';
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
const masters = { organization: [], supplier: [], project: [{ id: 'p1', code: 'PRJ', name: '项目甲' }], cost_center: [] };
const historical = { ...masters, supplier: [{ id: 's1', code: 'SUP', name: '旧供应商', status: 'inactive' }] };
const customers = [{ id: 'c1', data: { code: 'CUS', name: '客户甲' } }];
const obligation = (id: string, direction: 'payable' | 'receivable', extra = {}) => ({
  id, version: 5, code: 'OB-' + id, party: '对方' + id, title: '年度服务', direction, amount: '12000.00',
  terms: [{ key: 't1', title: '第一期', amount: '6000.00', due: '2026-10-31' }], ...extra,
});
const saved = { id: 'n1', version: 1, kind: 'erp_business_service_accrual', data: {} };

describe('ServiceForm', () => {
  it('starts from the seeded obligation and saves this time\'s performance', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/service-sources/ob9')) return obligation('ob9', 'payable');
      if (url.includes('/service-sources')) return { items: [obligation('ob1', 'receivable'), obligation('ob2', 'receivable', { can_select: false })] };
      return undefined;
    });
    const onSaved = vi.fn();
    render(<ServiceForm base="/b" kind="service_accrual" sourceId="ob9" masters={masters} historicalMasters={historical} customers={customers} kindLabel="服务履约入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建服务履约入账' });
    expect(await within(form).findByText(/OB-ob9 · 应付 · 对方ob9 · 约定总额 12,000.00 元/)).toBeTruthy();
    const source = within(form).getByLabelText('已审批原往来') as HTMLSelectElement;
    expect(source.value).toBe('ob9');
    // Obligations that cannot be chosen are left out.
    expect([...source.options].map((o) => o.value)).toEqual(['', 'ob9', 'ob1']);
    // A payable obligation needs no customer; the supplier list keeps historical masters.
    expect((within(form).getByLabelText('客户（应收必选）') as HTMLSelectElement).disabled).toBe(true);
    expect(within(form).getByRole('option', { name: 'SUP · 旧供应商（历史资料）' })).toBeTruthy();
    change(within(form).getByLabelText('本次履约名称'), '十月服务');
    change(within(form).getByLabelText('实际履约日期'), '2026-10-20');
    change(within(form).getByLabelText('记账日期'), '2026-10-31');
    change(within(form).getByLabelText('供应商（应付必选）'), 's1');
    const line = within(form).getByRole('group', { name: '本次办理明细 1' });
    expect((within(line).getByLabelText('本次核对税额（元）') as HTMLInputElement).value).toBe('0.00');
    change(within(line).getByLabelText('原往来分期'), 't1');
    change(within(line).getByLabelText('本次实际履约内容'), '运维');
    change(within(line).getByLabelText('本次未税金额（元）'), '5000');
    change(within(form).getByLabelText('办理说明'), '按验收单入账');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/service_accrual');
    expect(post.body).toMatchObject({ version: 0, reason: '按验收单入账', fields: {
      source_id: 'ob9', source_version: 5, title: '十月服务', performance_on: '2026-10-20', posting_date: '2026-10-31',
      invoice_number: '', invoice_date: null, customer_id: null, party_relation: '',
      references: { organization: null, supplier: 's1', project: null, cost_center: null },
      lines: [{ term_key: 't1', description: '运维', net: '5000', tax: '0.00' }],
    } });
  });

  it('asks to read the chosen source before saving or adding lines', async () => {
    mockApi((url) => (url.includes('/service-sources') ? { items: [obligation('ob1', 'receivable')] } : undefined));
    render(<ServiceForm base="/b" kind="service_accrual" masters={masters} historicalMasters={historical} customers={customers} kindLabel="服务履约入账" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '新建服务履约入账' });
    fireEvent.click(within(form).getByRole('button', { name: '增加本次明细' }));
    expect(await within(form).findByText('请先读取原单。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取并核对原单' }));
    expect(await within(form).findByText('请选择原往来或原履约单。')).toBeTruthy();
    change(within(form).getByLabelText('已审批原往来'), 'ob1');
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取并核对当前所选原单。')).toBeTruthy();
  });

  it('credits a posted accrual, dropping empty lines and keeping net and tax only when given', async () => {
    const accrual = { id: 'a1', version: 3, kind: 'erp_business_service_accrual', data: {
      code: 'SA-1', party_name: '对方', title: '年度服务', total: '5650.00', lines: [{ id: 'l1', description: '运维', gross: '5650.00' }],
    } } as unknown as BusinessRecord;
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/record/a1')) return { record: accrual };
      if (url.includes('q=SA')) return { items: [accrual], next: 'more' };
      return { items: [] };
    });
    const onSaved = vi.fn();
    render(<ServiceForm base="/b" kind="service_credit" sourceId="a1" masters={masters} historicalMasters={historical} customers={customers} kindLabel="服务履约抵减" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '新建服务履约抵减' });
    expect(await within(form).findByText('SA-1 · 原履约核准 5,650.00 元。抵减按原明细比例分摊，保存时核对已办理和待审批余量。')).toBeTruthy();
    change(within(form).getByLabelText('按原单编号、对方或事项查找'), 'SA');
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入来源' }));
    expect(await within(form).findByText('本次找到 1 项。还有更多记录，请用完整编号缩小范围。')).toBeTruthy();
    change(within(form).getByLabelText('红字或抵减依据编号'), 'HZ-1');
    const first = within(form).getByRole('group', { name: '本次办理明细 1' });
    change(within(first).getByLabelText('原履约明细'), 'l1');
    change(within(first).getByLabelText('本次含税抵减（元）'), '113.00');
    change(within(first).getByLabelText('抵减未税金额（按实际凭据，可留空）'), '100.00');
    change(within(first).getByLabelText('抵减税额（与未税金额同时填写）'), '13.00');
    fireEvent.click(within(form).getByRole('button', { name: '增加本次明细' }));
    const second = within(form).getByRole('group', { name: '本次办理明细 2' });
    change(within(second).getByLabelText('原履约明细'), 'l1');
    change(within(second).getByLabelText('本次含税抵减（元）'), '50');
    fireEvent.click(within(form).getByRole('button', { name: '增加本次明细' }));
    fireEvent.click(within(within(form).getByRole('group', { name: '本次办理明细 3' })).getByRole('button', { name: '移除此明细' }));
    change(within(form).getByLabelText('办理说明'), '红字抵减');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const fields = (calls.find((c) => c.body)!.body as { fields: { lines: unknown[] } }).fields;
    expect(fields).toMatchObject({ accrual_id: 'a1', credit_reference: 'HZ-1' });
    expect(fields.lines).toEqual([
      expect.objectContaining({ accrual_line_id: 'l1', amount: '113.00', net: '100.00', tax: '13.00' }),
      expect.not.objectContaining({ net: expect.anything() }),
    ]);
  });

  it('edits a draft and shows a server refusal inside the form', async () => {
    const row = { id: 'd1', version: 7, kind: 'erp_business_service_accrual', data: {
      native_obligation_id: 'ob1', title: '旧名称', performance_on: '2026-10-01', posting_date: '2026-10-02', customer: { id: 'old', code: 'OLD', name: '旧客户' },
      lines: [{ id: 'x1', term_key: 't1', description: '运维', net: '100.00', tax: '6.00' }],
    } } as unknown as BusinessRecord;
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '本次金额超过原往来分期余量。' }), { status: 409 });
      if (url.includes('/service-sources/ob1')) return obligation('ob1', 'receivable');
      return { items: [obligation('ob1', 'receivable')] };
    });
    const onSaved = vi.fn();
    render(<ServiceForm base="/b" kind="service_accrual" row={row} masters={masters} historicalMasters={historical} customers={customers} kindLabel="服务履约入账" onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '修改服务履约入账' });
    const line = await within(form).findByRole('group', { name: '本次办理明细 1' });
    expect((within(line).getByLabelText('本次核对税额（元）') as HTMLInputElement).value).toBe('6.00');
    expect((within(form).getByLabelText('客户（应收必选）') as HTMLSelectElement).value).toBe('old');
    expect(within(form).getByRole('option', { name: 'OLD · 旧客户（历史资料）' })).toBeTruthy();
    change(within(form).getByLabelText('办理说明'), '改名称');
    fireEvent.click(within(form).getByRole('button', { name: '保存本次草稿' }));
    expect(await within(form).findByText('本次金额超过原往来分期余量。')).toBeTruthy();
    expect(onSaved).not.toHaveBeenCalled();
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/service_accrual/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 7, fields: { customer_id: 'old', lines: [{ id: 'x1', tax: '6.00' }] } });
  });
});
