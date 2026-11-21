import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { DocumentBody } from './DocumentBody';

const rec = (kind: string, data: Record<string, unknown>) => ({ id: 'r', kind: 'erp_business_' + kind, version: 1, data: { code: 'X-1', ...data } });
afterEach(cleanup);

describe('DocumentBody', () => {
  it('labels a customer advance by its own direction only (no purchase payment wording)', () => {
    render(<DocumentBody record={rec('sale_advance', { status: 'posted', direction: 'receive' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText(/办理类型：客户预收登记/)).toBeTruthy();
    expect(screen.queryByText(/采购付款登记|供应商退款登记/)).toBeNull();
  });

  it('keeps the supplier payment direction wording for payments and the customer wording for collections', () => {
    render(<DocumentBody record={rec('payment', { direction: 'refund', allocations: [] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('办理类型：供应商退款登记')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('sale_collection', { direction: 'receipt', allocations: [] })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('办理类型：客户收款登记')).toBeTruthy();
  });

  it('shows the quotation validity and advance application sources', () => {
    render(<DocumentBody record={rec('sale_quotation', {})} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('报价有效期至：待核对')).toBeTruthy();
    cleanup();
    render(<DocumentBody record={rec('sale_advance_apply', { advance_id: 'a1', delivery_code: 'D-1' })} statusLabels={{}} actionLabels={{}} />);
    expect(screen.getByText('原客户预收：a1 · 交付应收：D-1 · 预收版本 — · 交付版本 —')).toBeTruthy();
  });
});
