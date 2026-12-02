import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { TravelReference, referenceDays } from './TravelReference';

const standard = { id: 's1', version: 1, allowance_type: 'ALLOWANCE', region: '杭州', personnel_level: '', unit: 'DAY', amount: '150.00',
  effective_from: '2026-01-01', effective_to: null, enabled: true, notes: '', changes: 1 };

function mockApi(applicableStatus = 200) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url);
    if (url.includes('/travel/standards')) return new Response(JSON.stringify({ items: [], types: { ALLOWANCE: '差补' }, units: { DAY: '天' }, can_manage: false, can_export: false }));
    if (url.includes('/travel/applicable/')) {
      if (applicableStatus !== 200) return new Response(JSON.stringify({ detail: '当前账号无权查看这位员工的差旅差补。' }), { status: applicableStatus });
      return new Response(JSON.stringify({ employee: { id: 'e1', code: 'TEST-E001', name: '测试' }, on: '', city: '杭州', personnel_level: '', basis: '按常驻地匹配',
        standards: [standard], adjustments: [{ section: 'NO_ALLOWANCE', label: '不核发区域', effective_on: '', non_payment_area: '杭州市区', adjustments: {}, details: '' }] }));
    }
    if (url.includes('/hr/archives')) return new Response(JSON.stringify({ items: [{ id: 'e1', values: { name: '测试张研发', employeeNo: 'TEST-E001' } }] }));
    return new Response('{}');
  }));
  return calls;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const lines = [{ category: '差旅住宿', expense_on: '2026-09-02', amount: '480.00' }, { category: '办公用品', expense_on: '2026-09-03', amount: '30.00' },
  { category: '出差交通', expense_on: '2026-09-02', amount: '120.00' }];

describe('referenceDays', () => {
  it('keeps travel-like expense dates once each', () => expect(referenceDays(lines)).toEqual(['2026-09-02']));
  it('uses the first and last day of a payroll month', () => expect(referenceDays(undefined, '2026-02')).toEqual(['2026-02-01', '2026-02-28']));
  it('shows nothing without travel expenses', () => {
    mockApi();
    const { container } = render(<TravelReference employeeId="e1" lines={[lines[1]]} />);
    expect(container.innerHTML).toBe('');
  });
});

describe('TravelReference', () => {
  it('lists standards and adjustments for each expense date', async () => {
    const calls = mockApi();
    render(<TravelReference employeeId="e1" lines={lines} />);
    expect(await screen.findByText('差补·杭州 150.00 元/天')).toBeTruthy();
    expect(screen.getByText('差旅住宿 480.00 元；出差交通 120.00 元')).toBeTruthy();
    expect(screen.getByText('不核发区域：杭州市区')).toBeTruthy();
    expect(calls.filter((u) => u.includes('/applicable/e1?')).length).toBe(1);
  });

  it('asks for the employee on a self claim', async () => {
    mockApi();
    render(<TravelReference employeeId={null} claimant="测试张研发" lines={lines} />);
    fireEvent.change(await screen.findByLabelText('报销人对应员工'), { target: { value: 'e1' } });
    expect(await screen.findByText('差补·杭州 150.00 元/天')).toBeTruthy();
  });

  it('shows the permission message instead of failing', async () => {
    mockApi(409);
    render(<TravelReference employeeId="e1" month="2026-09" />);
    expect(await screen.findByText('当前账号无权查看这位员工的差旅差补。')).toBeTruthy();
  });
});
