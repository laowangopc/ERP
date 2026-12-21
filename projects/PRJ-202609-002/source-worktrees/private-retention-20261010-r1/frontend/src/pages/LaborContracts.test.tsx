import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LaborContractEnd, LaborContractLink, LaborContracts } from './LaborContracts';

afterEach(cleanup);
const lc = (action: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-lc="${action}"]`)];

describe('LaborContracts pages', () => {
  it('lists contract periods with their buttons and focus', () => {
    render(<LaborContracts notice="只登记已签合同。" review="入职办理核对：缺件" missing
      actions={[{ action: 'create', label: '关联已签劳动合同', primary: true }, { action: 'refresh', label: '刷新核对' }]}
      rows={[{ id: 'l1', focus: true, title: '劳动合同 · 当前合同', period: '2026-01-01 至 2028-12-31', checked: false, attention: true, legal: 'c1',
        originals: [{ href: '/a', label: 'a.pdf' }, { href: '/b', label: 'b.pdf' }], problem: '签署依据变化', end: null,
        actions: [{ action: 'renew', label: '登记续签', id: 'l1' }, { action: 'legal', label: '查看法务合同', id: 'c1' }] }]} />);
    expect(lc('create')[0].className).toBe('primary');
    expect(document.querySelector('.lc-record')?.getAttribute('data-lc-focus')).toBe('true');
    expect(document.querySelector('.status.attention')?.textContent).toBe('签署依据需复核');
    expect(screen.getByText('b.pdf').getAttribute('href')).toBe('/b');
    expect(lc('renew')[0].dataset.id).toBe('l1');
    expect(screen.getByText(/还没有与该员工姓名一致/)).toBeTruthy();
  });

  it('keeps the link and end forms', () => {
    const { rerender } = render(<LaborContractLink previous="l1" renew start="2028-12-31" choices={[{ value: 'c2', label: '续签合同' }]} />);
    const form = document.querySelector('form#lc-link') as HTMLFormElement;
    expect(form.dataset.previous).toBe('l1');
    expect((form.elements.namedItem('start_on') as HTMLInputElement).value).toBe('2028-12-31');
    expect(screen.getByText('确认续签')).toBeTruthy();
    rerender(<LaborContractEnd today="2026-12-21" endOn="2028-12-31" decisions={[]} originals={[{ id: 'o1', label: 'x.pdf · 1 字节' }]} />);
    expect(document.querySelector('input[name="evidence_ids"][value="o1"]')).toBeTruthy();
    expect(screen.getByText(/当前没有可用于提前终止/)).toBeTruthy();
  });
});
