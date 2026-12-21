import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { SealCommand, SealCreate, SealDetail, Seals } from './Seals';

afterEach(cleanup);
const seal = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-seal-action="${action}"]`);

describe('Seals pages', () => {
  it('lists seal requests with open buttons', () => {
    render(<Seals rows={[{ id: 's1', title: '合同用印', status: '待核对授权', code: 'TEST-S1', seal: '公章' }]} />);
    expect(document.querySelector('[data-seal-open="s1"]')).toBeTruthy();
    expect(seal('new')?.className).toBe('primary');
  });

  it('creates with fields, contract choice and test check', () => {
    render(<SealCreate fields={[{ label: '申请编号', name: 'code', value: '', pattern: 'TEST-.*' }, { label: '申请份数', name: 'copies', value: '1', type: 'number', min: '1', max: '100' }]}
      contracts={[{ value: 'c1', label: '合同 · 甲' }]} contract="c1" testCheck />);
    const form = document.querySelector('form#seal-create') as HTMLFormElement;
    expect((form.elements.namedItem('contract_id') as HTMLSelectElement).value).toBe('c1');
    expect((form.elements.namedItem('copies') as HTMLInputElement).max).toBe('100');
    expect(form.querySelector('input[name="synthetic"]')).toBeTruthy();
  });

  it('shows the record and its actions', () => {
    render(<SealDetail status="待核对授权" title="合同用印" lead="请按顺序核对" problems={['缺授权']} rows={[['申请编号', 'S1']]} contract="c1" exception={null}
      actions={[{ action: 'approve', label: '核对并批准', className: 'primary' }, { action: 'cancel', label: '取消申请', className: 'danger' }]} archive={null} upload
      originals={[{ error: '原件缺失' }, { href: '/o', filename: 'f.pdf', reason: '待用印文件' }]} history={[{ title: '提交申请', meta: '本人', note: '', number: '' }]} />);
    expect(seal('approve')?.className).toBe('primary');
    expect(seal('cancel')?.className).toBe('danger');
    expect(seal('upload')).toBeTruthy();
    expect(document.querySelector('[data-legal-open="c1"]')).toBeTruthy();
    expect(screen.getByText('原件缺失').className).toBe('note-block');
  });

  it('lays out command parts in order', () => {
    const { rerender } = render(<SealCommand action="approve" record="s1" parts={[{ kind: 'text', text: '核对' },
      { kind: 'pick', pick: { legend: '选择待用印文件', radio: true, items: [{ id: 'o1', filename: 'f', reason: 'r' }] } },
      { kind: 'fields', fields: [{ label: '授权编号或出处', name: 'authorization_reference', value: '', maxLength: 300 }] }]} />);
    const form = document.querySelector('form#seal-command') as HTMLFormElement;
    expect(form.dataset.action).toBe('approve');
    expect((form.querySelector('input[name="document_original_id"]') as HTMLInputElement).type).toBe('radio');
    expect(form.querySelector('input[name="confirmed"]')).toBeTruthy();
    expect(document.querySelector('[data-seal-open="s1"]')?.textContent).toBe('返回记录');
    rerender(<SealCommand action="upload" record="s1" parts={[{ kind: 'text', text: '上传' }]} />);
    expect(document.querySelector('input[type="file"][name="original"]')).toBeTruthy();
    expect(document.querySelector('input[name="confirmed"]')).toBeNull();
  });
});
