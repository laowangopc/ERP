import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BusinessInventoryPosition } from './BusinessInventoryPosition';

const position = {
  as_of: '2026-12-01', basis: '按已过账库存单据重建。', item_count: 1, problem_count: 1, totals: { quantity: '5.0000', value: '500.00' },
  items: [{ item_id: 'i1', item_code: 'SKU-1', item_name: '测试螺丝', warehouse_name: '一号仓', lot_id: 'LOT-A', quantity: '5.0000', unit: '个', value: '500.00',
    source_codes: ['RK-1', 'RK-2'], problems: ['批次来源待核对'] }],
};

function mockApi() {
  const gets: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    gets.push(url);
    if (url.includes('/inventory-position/detail/i1')) return new Response(JSON.stringify({ basis: '只读重建', item: { item_code: 'SKU-1', sources: ['RK-1'], note: null } }));
    if (url.includes('/inventory-position?')) return new Response(JSON.stringify(position));
    return new Response('{}');
  }));
  return gets;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('BusinessInventoryPosition', () => {
  it('shows the as-of position, queries with filters and reports the query to the host', async () => {
    const gets = mockApi();
    const onQuery = vi.fn();
    render(<BusinessInventoryPosition initial={{ as_of: '2026-12-01', item_id: '', warehouse_id: '', lot_id: '' }} filters={{ project: 'p1' }}
      items={[{ id: 'i1', data: { code: 'SKU-1', name: '测试螺丝' } }]} warehouses={[{ id: 'w1', code: 'WH1', name: '一号仓' }]} onQuery={onQuery} />);
    expect(await screen.findByText('截至 2026-12-01 的库存余额')).toBeTruthy();
    expect(screen.getByText('RK-1、RK-2')).toBeTruthy();
    expect(screen.getByText('批次来源待核对')).toBeTruthy();
    expect(screen.getByText('5.0000 个')).toBeTruthy();
    expect(gets[0]).toBe('/api/erp/office/business-core/inventory-position?as_of=2026-12-01&project=p1');
    const excel = screen.getByRole('link', { name: 'Excel' });
    expect(excel.getAttribute('href')).toBe('/api/erp/office/business-core/inventory-position/detail/i1/download/xlsx?as_of=2026-12-01&project=p1');
    fireEvent.change(screen.getByLabelText('截至日期'), { target: { value: '2026-11-30' } });
    fireEvent.change(screen.getByLabelText('品目'), { target: { value: 'i1' } });
    fireEvent.change(screen.getByLabelText('仓库'), { target: { value: 'w1' } });
    fireEvent.change(screen.getByLabelText('批次'), { target: { value: ' LOT-A ' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(gets).toContain('/api/erp/office/business-core/inventory-position?as_of=2026-11-30&project=p1&item_id=i1&warehouse_id=w1&lot_id=LOT-A'));
    expect(onQuery).toHaveBeenCalledWith({ as_of: '2026-11-30', item_id: 'i1', warehouse_id: 'w1', lot_id: 'LOT-A' });
  });

  it('opens the read-only object detail in the page', async () => {
    const gets = mockApi();
    render(<BusinessInventoryPosition initial={{ as_of: '2026-12-01', item_id: '', warehouse_id: '', lot_id: '' }} />);
    fireEvent.click(await screen.findByRole('button', { name: '查看详情' }));
    const panel = await screen.findByRole('region', { name: '对象详情 · i1' });
    expect(await within(panel).findByText('只读重建')).toBeTruthy();
    expect(within(panel).getByText('["RK-1"]')).toBeTruthy();
    expect(within(panel).getByText('—')).toBeTruthy();
    expect(gets).toContain('/api/erp/office/business-core/inventory-position/detail/i1?as_of=2026-12-01');
    fireEvent.click(within(panel).getByRole('button', { name: '关闭详情' }));
    expect(screen.queryByRole('region', { name: '对象详情 · i1' })).toBeNull();
  });
});
