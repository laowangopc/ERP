import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Travel, describeStandard } from './Travel';
import { LedgerSectionView } from './Ledger';

const units = { DAY: '天', MONTH: '月', TIME: '次' };
const standards = { can_manage: true, can_export: true, types: { ALLOWANCE: '差补', TRAVEL: '差旅', LODGING: '住宿' }, units,
  items: [{ id: 's1', version: 2, allowance_type: 'ALLOWANCE', region: '上海', personnel_level: '', unit: 'DAY', amount: '150.00',
    effective_from: '2026-01-01', effective_to: null, enabled: true, notes: '', changes: 2 }] };
const ledger = {
  group: 'travel', label: '差旅差补', truncated: false, can_create: true, can_export: true,
  sections: [{ key: 'NO_ALLOWANCE', label: '不核发区域', resource: 'TRAVEL', fields: [
    { key: 'employeeNo', label: '员工编号', mode: 'READ', writable: false, sensitive: false },
    { key: 'name', label: '姓名', mode: 'READ', writable: false, sensitive: false },
    { key: 'nonPaymentArea', label: '不核发区域', mode: 'WRITE', writable: true, sensitive: false },
    { key: 'allowanceAdjustment', label: '差补费调整', mode: 'WRITE', writable: true, sensitive: false }] }],
  items: [{ section: 'NO_ALLOWANCE', employee: { id: 'e2', code: 'TEST-E002', name: '测试李销售', department: '' }, record_key: 'k1', version: 1,
    values: { employeeNo: 'TEST-E002', name: '测试李销售', nonPaymentArea: '杭州', allowanceAdjustment: '-50/天' }, writable: true, voided: null }],
};

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"x","version":1}'); }
    if (url.includes('/travel/standards')) return new Response(JSON.stringify(standards));
    if (url.includes('/travel/applicable/')) return new Response(JSON.stringify({ employee: { id: 'e1', code: 'TEST-E001', name: '测试' }, on: '2026-09-14',
      city: '上海', personnel_level: 'P5', basis: '按常驻地匹配', standards: standards.items,
      adjustments: [{ section: 'NO_ALLOWANCE', label: '不核发区域', effective_on: '2026-09-01', non_payment_area: '杭州', adjustments: { allowanceAdjustment: '-50/天' }, details: '' }] }));
    if (url.includes('/ledgers/travel')) return new Response(JSON.stringify(ledger));
    if (url.includes('/hr/archives')) return new Response(JSON.stringify({ items: [{ id: 'e1', values: { name: '测试张研发', employeeNo: 'TEST-E001' } }] }));
    if (url.includes('/hr/dictionary')) return new Response(JSON.stringify({ can_manage: false, categories: [] }));
    return new Response('{}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '33333333-3333-3333-3333-333333333333' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Travel', () => {
  it('describes a standard', () => expect(describeStandard({ amount: '1500.50', unit: 'MONTH' }, units)).toBe('1500.50 元/月'));

  it('edits a standard with its version and a reason', async () => {
    const posts = mockApi();
    render(<Travel />);
    const row = (await screen.findByText('150.00 元/天')).closest('tr')!;
    fireEvent.click(within(row).getByRole('button', { name: '修改' }));
    fireEvent.change(screen.getByLabelText('标准金额（元）'), { target: { value: '180' } });
    fireEvent.change(screen.getByLabelText('调整原因'), { target: { value: '上调上海差补' } });
    fireEvent.click(screen.getByRole('button', { name: '保存标准' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 2, reason: '上调上海差补', fields: { id: 's1', amount: '180', region: '上海', effective_to: null } });
  });

  it('looks up the standards and adjustments for an employee and day', async () => {
    mockApi();
    render(<Travel />);
    fireEvent.click(await screen.findByRole('button', { name: '适用标准查询' }));
    await screen.findByRole('option', { name: '测试张研发 · TEST-E001' });
    fireEvent.change(screen.getByLabelText('员工'), { target: { value: 'e1' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    expect(await screen.findByText('按常驻地匹配')).toBeTruthy();
    expect(screen.getByText('150.00 元/天')).toBeTruthy();
    expect(screen.getByText('杭州；-50/天')).toBeTruthy();
  });
});

describe('LedgerSectionView', () => {
  it('adds a row with a fresh key, sending only filled editable fields', async () => {
    const posts = mockApi();
    render(<LedgerSectionView group="travel" sectionKey="NO_ALLOWANCE" />);
    expect(await screen.findByText('杭州')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '新增' }));
    await screen.findByRole('option', { name: '测试张研发 · TEST-E001' });
    fireEvent.change(screen.getByLabelText('员工', { selector: 'select' }), { target: { value: 'e1' } });
    expect(screen.queryByLabelText('姓名')).toBeNull();
    fireEvent.change(screen.getByLabelText('不核发区域', { selector: 'input' }), { target: { value: '苏州' } });
    fireEvent.change(screen.getByLabelText('办理原因'), { target: { value: '按审批登记' } });
    fireEvent.click(screen.getByRole('button', { name: '新增' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/ledgers/travel/NO_ALLOWANCE/e1/33333333-3333-3333-3333-333333333333');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { values: { nonPaymentArea: '苏州' } } });
  });

  it('voids a row with a reason', async () => {
    const posts = mockApi();
    render(<LedgerSectionView group="travel" sectionKey="NO_ALLOWANCE" />);
    fireEvent.click(await screen.findByRole('button', { name: '作废' }));
    fireEvent.change(screen.getByLabelText('作废原因'), { target: { value: '重复登记' } });
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/ledgers/travel/NO_ALLOWANCE/e2/k1/void');
    expect(posts[0].body).toMatchObject({ version: 1, reason: '重复登记' });
  });
});
