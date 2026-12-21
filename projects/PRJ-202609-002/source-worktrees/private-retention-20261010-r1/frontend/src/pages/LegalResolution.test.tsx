import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LegalResolutionDetail, LegalResolutionForm, LegalResolutions } from './LegalResolution';

afterEach(cleanup);
const lr = (action: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-legal-resolution-action="${action}"]`)];
const fields = { recheckKind: null, kinds: [['termination', '解除决定'], ['dispute', '争议处理']] as [string, string][], kind: 'dispute',
  decisions: [['terminate', '决定解除'], ['hold', '暂缓决定']] as [string, string][], decision: 'hold', today: '2026-12-21', followUp: '', party: '甲', due: '', reviewRequired: false, impact: '影响' };

describe('LegalResolution pages', () => {
  it('lists decisions with their action buttons', () => {
    render(<LegalResolutions notice="不改变合同状态" contract="合同版本 5 · active" canCreate
      items={[{ id: 'r1', title: '争议处理 · 升级处理', line: '进行中 · 原件依据 1 件', actions: { buttons: [{ action: 'replacement', label: '查看替代决定', id: 'r2', contract: 'c2' }], blocked: false } },
        { id: 'r3', title: '解除决定', line: '进行中 · 需重核', actions: { buttons: [], blocked: true } }]} />);
    expect(lr('detail').map(b => b.dataset.id)).toEqual(['r1', 'r3']);
    expect(lr('replacement')[0].dataset).toMatchObject({ id: 'r2', contract: 'c2' });
    expect(screen.getByText('当前合同不可办理，请先核对版本或重开合同。')).toBeTruthy();
    expect(lr('new')).toHaveLength(1);
  });

  it('shows the recorded decision', () => {
    render(<LegalResolutionDetail stale rows={[['类型', '争议处理']]} reason="理由" impact="影响" review={{ line: '复核人：甲', outcome: '结果' }}
      evidence={[{ href: '/o1', label: 'o1' }]} history={['close · 本人 · 时间：说明']} actions={{ buttons: [{ action: 'recheck', label: '对照当前原件替代重核', id: 'r1' }], blocked: false }} />);
    expect(screen.getByText(/请明确替代重核/)).toBeTruthy();
    expect(screen.getByText('o1').getAttribute('href')).toBe('/o1');
    expect(lr('recheck')[0].dataset.id).toBe('r1');
  });

  it('lays out the create, recheck and review forms', () => {
    const { rerender } = render(<LegalResolutionForm id="lr-create" notes={[{ text: '只记录本人决定', block: true }]} fields={fields} review={null}
      evidence={{ items: [{ id: 'o1', label: 'a.txt', size: '12', href: '/o1', checked: true }] }} note={false} />);
    const form = document.querySelector('form#lr-create') as HTMLFormElement;
    expect((form.elements.namedItem('kind') as HTMLSelectElement).value).toBe('dispute');
    expect((form.elements.namedItem('decision') as HTMLSelectElement).value).toBe('hold');
    expect((form.querySelector('input[name="evidence"]') as HTMLInputElement).checked).toBe(true);
    expect(form.querySelector('input[name="requires_external_review"]')).toBeTruthy();
    rerender(<LegalResolutionForm id="lr-recheck" notes={[]} fields={{ ...fields, recheckKind: 'dispute', reviewRequired: true }} review={null} evidence={{ items: [] }} note={false} />);
    expect((document.querySelector('input[name="kind"]') as HTMLInputElement).type).toBe('hidden');
    expect(screen.getByText(/新决定必须重新登记专业复核/)).toBeTruthy();
    expect(screen.getByText(/当前合同没有可核对原件/)).toBeTruthy();
    rerender(<LegalResolutionForm id="lr-review" notes={[]} fields={null} review={{ today: '2026-12-21' }} evidence={null} note={false} />);
    expect((document.querySelector('input[name="reviewed_on"]') as HTMLInputElement).value).toBe('2026-12-21');
    expect(lr('list')[0].textContent).toBe('取消');
  });
});
