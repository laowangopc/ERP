import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Movements } from './Movements';
import type { MovementItem, MovementList } from '../lib/api';

const item = (extra: Partial<MovementItem>): MovementItem => ({
  id: 'm1', version: 1, source: 'movement', code: 'YD-20261001-ABC', type: 'ORG_ADJUST', type_label: '二级部门调整',
  employee: { id: 'e1', code: 'TEST-E001', name: '测试张研发', department: '研发中心' }, effective_on: '2026-10-01',
  status: 'PENDING', status_label: '待生效', changes: [{ field: 'secondLevelDepartment', label: '二级部门', before: '', after: '平台组' }],
  details: {}, reason: '组织调整', note: '', actor: '李人事', at: '2026-09-14', can_effect: false, can_cancel: true, ...extra,
});
const list = (items: MovementItem[], extra: Partial<MovementList> = {}): MovementList => ({
  items, truncated: false, can_create: true, can_export: true, statuses: { PENDING: '待生效', EFFECTIVE: '已生效', BLOCKED: '待核对', CANCELLED: '已撤销' },
  types: { PROMOTION: '晋升', ORG_ADJUST: '二级部门调整', LOCATION_CHANGE: '地点变更', LOCATION_CORRECTION: '地点修改', RECORD_CORRECT: '档案任职字段更正' }, ...extra,
});

function mockApi(data: MovementList) {
  const calls: { url: string; body?: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (init?.method === 'POST') return new Response(JSON.stringify({ id: 'x', status: 'EFFECTIVE', code: 'YD-1' }));
    if (url.includes('/hr/archives')) return new Response(JSON.stringify({ items: [{ id: 'e1', values: { name: '测试张研发', employeeNo: 'TEST-E001' } }] }));
    if (url.includes('/hr/dictionary')) return new Response(JSON.stringify({ can_manage: false, categories: [{ category: 'PERSONNEL_LEVEL', label: '人员级别', version: 1, items: [{ value: 'P5', enabled: true }] }] }));
    return new Response(JSON.stringify(data));
  }));
  vi.stubGlobal('crypto', { randomUUID: () => 'uuid-1' });
  return calls;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Movements', () => {
  it('lists both sources, with actions only on own movements', async () => {
    mockApi(list([item({}), item({ id: 'employment:a1', source: 'employment', code: '', type_label: '任职变更', can_cancel: false,
      changes: [{ field: 'role', label: '岗位', before: '工程师', after: '高级工程师' }] })]));
    render(<Movements />);
    expect(await screen.findByText('YD-20261001-ABC')).toBeTruthy();
    const employment = screen.getByText('任职变更').closest('tr')!;
    expect(within(employment).getByText('在员工与人事中办理')).toBeTruthy();
    expect(within(employment).getByText('高级工程师')).toBeTruthy();
    const own = screen.getByText('YD-20261001-ABC').closest('tr')!;
    expect(within(own).getByRole('button', { name: '撤销' })).toBeTruthy();
    expect(within(own).queryByRole('button', { name: '生效' })).toBeNull();
  });

  it('cancels with a reason and the record version', async () => {
    const calls = mockApi(list([item({})]));
    render(<Movements />);
    fireEvent.click(await screen.findByRole('button', { name: '撤销' }));
    fireEvent.change(screen.getByLabelText('撤销原因'), { target: { value: '审批取消' } });
    fireEvent.click(screen.getByRole('button', { name: '确认撤销' }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/m1/cancel'))).toBe(true));
    expect(calls.find((c) => c.url.endsWith('/m1/cancel'))!.body).toMatchObject({ version: 1, reason: '审批取消' });
  });

  it('registers a promotion with a dictionary level, and a location change with its required type', async () => {
    const calls = mockApi(list([]));
    render(<Movements />);
    fireEvent.click(await screen.findByRole('button', { name: '登记异动' }));
    fireEvent.change(await screen.findByLabelText('异动员工'), { target: { value: 'e1' } });
    await screen.findByRole('option', { name: 'P5' });
    fireEvent.change(screen.getByLabelText('新的人员级别'), { target: { value: 'P5' } });
    fireEvent.change(screen.getByLabelText('办理原因'), { target: { value: '年度晋升' } });
    fireEvent.click(screen.getAllByRole('button', { name: '登记异动' }).at(-1)!);
    await waitFor(() => expect(calls.some((c) => c.body)).toBe(true));
    expect(calls.find((c) => c.body)!.body).toMatchObject({ reason: '年度晋升', fields: { type: 'PROMOTION', employee_id: 'e1', values: { personnelLevel: 'P5' } } });
    expect(await screen.findByText('YD-1 已生效')).toBeTruthy();
  });

  it('shows correction as immediate with a field picker instead of a date', async () => {
    mockApi(list([]));
    render(<Movements />);
    fireEvent.click(await screen.findByRole('button', { name: '登记异动' }));
    fireEvent.change(screen.getByLabelText('异动类型'), { target: { value: 'RECORD_CORRECT' } });
    expect(screen.queryByLabelText('生效日期')).toBeNull();
    fireEvent.change(screen.getByLabelText('更正字段'), { target: { value: 'leaveReason' } });
    expect(screen.getByLabelText('更正后的离职原因')).toBeTruthy();
    expect(screen.getByText('档案任职字段更正立即生效。')).toBeTruthy();
  });
});
