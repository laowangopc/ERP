import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { RenewalCommand, RenewalCreate, RenewalDetail, Renewals, type RenewalDetailProps } from './Renewals';
import { BillingForm, BillingPreview, BillingUnlink, type BillingCardData, type BillingPeriod } from './SubscriptionBilling';

afterEach(cleanup);
const renew = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-renew-action="${action}"]`);
const bill = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-sub-bill="${action}"]`);

const detail: RenewalDetailProps = {
  phase: '当前期限有效', title: '办公订阅', cycle: null, readOnly: false, rows: [['类别', '办公订阅']], current: null,
  actions: [{ action: 'start', label: '开始', className: 'primary' }, { action: 'workflow', label: '查看流程', cycle: 'c1' }],
  changes: null, billing: null, accounts: null, originals: [], periods: [], history: [],
};
const period: BillingPeriod = { number: '1', title: '第 1 期', status: '账单待付款', rows: [['本期约定费用', '10 元']], problems: ['待核对'],
  bills: [{ id: 'b1', text: 'B1 · 账单' }], action: { action: 'unlink', label: '解除错误账单关联' } };

describe('Renewals pages', () => {
  it('lists records, or says there are none', () => {
    const { rerender } = render(<Renewals lead="说明" create="建立期限台账" empty="还没有" rows={[{ id: 'r1', title: '证照', status: '当前期限有效', category: '证照', until: '2027-01-01' }]} />);
    expect(document.querySelector('[data-renew-open="r1"]')).toBeTruthy();
    expect(renew('create')?.className).toBe('primary');
    rerender(<Renewals lead="说明" create="建立期限台账" empty="还没有" rows={[]} />);
    expect(screen.getByText('还没有')).toBeTruthy();
  });

  it('asks for plan and seats only for a subscription', () => {
    render(<RenewalCreate categories={[['certificate', '证照'], ['subscription', '办公订阅']]} category="certificate"
      fields={[{ label: '费用', name: 'fee', value: '0', type: 'number', min: '0', step: '0.01' }]} hint="提示" testCheck />);
    const form = document.querySelector('form#renew-create') as HTMLFormElement;
    const input = (name: string) => form.elements.namedItem(name) as HTMLInputElement;
    expect(input('fee').step).toBe('0.01');
    expect(input('plan').required).toBe(false);
    expect(input('plan').closest('label')?.hidden).toBe(true);
    fireEvent.change(form.elements.namedItem('category') as HTMLSelectElement, { target: { value: 'subscription' } });
    expect(input('plan').required).toBe(true);
    expect(input('seat_limit').closest('label')?.hidden).toBe(false);
    expect(input('synthetic')).toBeTruthy();
  });

  it('shows a record with changes, accounts, originals and ended cycles', () => {
    const terms = (title: string) => ({ title, rows: [['套餐', title]] as [string, string][] });
    render(<RenewalDetail {...detail}
      changes={{ lead: '说明', idle: '没有在办变更', pending: { status: '已提出', before: terms('变更前约定'), after: terms('拟变更约定'), effective: '拟生效日：今天', approval: null },
        actions: [{ action: 'subscription-approve', label: '核准这次变更' }], history: [{ title: '已撤回', before: terms('旧'), after: terms('新'), result: '原因', meta: '本人' }] }}
      accounts={{ lead: '1 / 2', canRequest: true, items: [{ id: 'a1', title: '员工', meta: '待核对开通', actions: [{ action: 'account-cancel', label: '取消申请', account: 'a1' }], history: [] }] }}
      originals={[{ error: '原件缺失' }, { href: '/o', filename: 'f.txt', reason: '报价' }]} periods={[{ id: 'p1', text: '第 1 轮' }]} />);
    expect(document.querySelector('[data-cycle-id="c1"]')?.textContent).toBe('查看流程');
    expect(document.querySelector('[data-cycle-id="p1"]')?.textContent).toBe('查看该轮核对流程');
    expect(renew('account-cancel')?.dataset.accountId).toBe('a1');
    expect(renew('account-request')).toBeTruthy();
    expect(renew('subscription-approve')).toBeTruthy();
    expect(renew('subscription-export')).toBeTruthy();
    expect(screen.queryByText('没有在办变更')).toBeNull();
    expect(screen.getByText('原件缺失').className).toBe('note-block');
  });

  it('fills the billing card in when the host has checked it', async () => {
    let settle!: (value: BillingCardData) => void;
    const load = new Promise<BillingCardData>(resolve => { settle = resolve; });
    render(<RenewalDetail {...detail} billing={{ owner: 'r1', load }} />);
    expect(document.querySelector('[data-subscription-billing-owner="r1"]')?.textContent).toContain('正在核对');
    await act(async () => { settle({ shown: period, others: null, history: ['已确认'] }); });
    expect(bill('bill')?.dataset.billId).toBe('b1');
    expect(bill('unlink')?.dataset.period).toBe('1');
    expect(screen.getByRole('alert').textContent).toBe('待核对');
    expect(screen.queryByText('查看其他周期账单')).toBeNull();
    expect(bill('export')).toBeTruthy();
  });

  it('shows why the billing card is unavailable', async () => {
    const load = Promise.resolve<BillingCardData>({ error: '订阅已更新' });
    await act(async () => { render(<RenewalDetail {...detail} billing={{ owner: 'r1', load }} />); });
    expect(screen.getByRole('alert').textContent).toBe('订阅已更新');
  });

  it('lays out command parts in order', () => {
    const { rerender } = render(<RenewalCommand action="account-request" account="" record="r1" parts={[{ kind: 'text', text: '说明' },
      { kind: 'select', label: '员工', name: 'employee_id', required: true, options: [['', '请选择员工']] },
      { kind: 'pick', hint: '不能复用', items: [{ id: 'o1', filename: 'f', reason: 'r' }] }, { kind: 'note', label: '说明', name: 'note', maxLength: 500 }]} />);
    const form = document.querySelector('form#renew-command') as HTMLFormElement;
    expect(form.dataset.action).toBe('account-request');
    expect([...form.elements].map(x => (x as HTMLInputElement).name).filter(Boolean)).toEqual(['employee_id', 'evidence', 'note', 'confirmed']);
    rerender(<RenewalCommand action="upload" account="" record="r1" parts={[{ kind: 'file' }]} />);
    expect(document.querySelector('input[type="file"][name="original"]')).toBeTruthy();
    expect(document.querySelector('input[name="confirmed"]')).toBeNull();
    expect(document.querySelector('[data-renew-open="r1"]')?.textContent).toBe('返回记录');
  });
});

describe('Subscription billing forms', () => {
  it('offers bills, with claimed ones disabled', () => {
    render(<BillingForm owner="r1" lead="对照" fee="10 元" notice="提示" items={[{ id: 'b1', label: '甲', claimed: false }, { id: 'b2', label: '乙', claimed: true }]} />);
    const boxes = [...document.querySelectorAll<HTMLInputElement>('#subscription-billing-form input[name="obligation_ids"]')];
    expect(boxes.map(x => x.disabled)).toEqual([false, true]);
    expect(document.querySelector('[data-billing-preview]')?.childNodes.length).toBe(0);
    expect(bill('return')?.dataset.ownerId).toBe('r1');
  });

  it('confirms only a clean preview', () => {
    const { rerender } = render(<BillingPreview rows={[['账单合计', '10 元']]} problems={[]} />);
    expect(bill('link')).toBeTruthy();
    rerender(<BillingPreview rows={[['账单合计', '10 元']]} problems={['金额不符']} />);
    expect(bill('link')).toBeNull();
    rerender(<BillingPreview rows={null} problems={[]} />);
    expect(screen.getByText('账单选择已改变，请重新核对金额。')).toBeTruthy();
  });

  it('unlinks with a reason and confirmation', () => {
    render(<BillingUnlink owner="r1" />);
    const form = document.querySelector('form#subscription-billing-unlink') as HTMLFormElement;
    expect(form.elements.namedItem('note')).toBeTruthy();
    expect(form.elements.namedItem('confirmed')).toBeTruthy();
  });
});
