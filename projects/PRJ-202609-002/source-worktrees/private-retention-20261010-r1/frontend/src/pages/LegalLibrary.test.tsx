import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LegalLibrary, LegalLibraryDecision, LegalLibraryDetail, LegalLibraryEditor } from './LegalLibrary';

afterEach(cleanup);
const lib = (action: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-legal-library-action="${action}"]`)];

describe('LegalLibrary pages', () => {
  it('lists templates and clauses with their detail buttons', () => {
    render(<LegalLibrary sections={[{ title: '合同模板', rows: [{ id: 't1', title: '采购<模板>', version: 'T1 · 第 1 版', category: '采购', status: '现行有效' }] }, { title: '标准条款', rows: [] }]} />);
    expect(screen.getByText('采购<模板>')).toBeTruthy();
    expect(lib('detail')[0].dataset.id).toBe('t1');
    expect(lib('new-template')).toHaveLength(1);
    expect(screen.getByText('还没有记录。')).toBeTruthy();
  });

  it('shows linked clauses, the review warning and version buttons', () => {
    render(<LegalLibraryDetail title="采购模板" status="现行有效" meta="采购 · 第 2 版" actions={[{ action: 'revise', label: '建立修订草稿', id: 't2' }]}
      scope="采购" conditions={['金额小于十万']} body="正文" sourceNote="自拟"
      linked={{ items: [{ id: 'c1', label: '保密 · C1 第 1 版', status: '已停用' }], needsReview: true }}
      versions={[{ id: 't1', label: '第 1 版 · 已被新版替代' }]} approval="启用：本人" retirement={null} />);
    expect(lib('revise')[0].dataset.id).toBe('t2');
    expect(lib('detail').map(b => b.dataset.id)).toEqual(['c1', 't1']);
    expect(screen.getByText(/引用条款的有效状态或版本已变化/)).toBeTruthy();
  });

  it('keeps the editor and decision forms with their data-* and field names', () => {
    const { rerender } = render(<LegalLibraryEditor mode="revise" id="t2" type="template" title="建立修订草稿" revise locked
      values={{ code: 'T1', category: '采购', title: '采购模板', scope: '范围', conditions: 'a\nb', body: '正文', source_note: '自拟' }}
      clauses={[{ id: 'c1', label: '保密', checked: true }]} testCheck cancel={{ action: 'detail', label: '取消', id: 't2' }} />);
    const form = document.querySelector('form#ll-editor') as HTMLFormElement;
    expect(form.dataset).toMatchObject({ mode: 'revise', id: 't2', type: 'template' });
    expect((form.elements.namedItem('code') as HTMLInputElement).readOnly).toBe(true);
    expect((form.elements.namedItem('conditions') as HTMLTextAreaElement).value).toBe('a\nb');
    expect((form.querySelector('input[name="clause_ids"]') as HTMLInputElement).checked).toBe(true);
    expect(form.querySelector('input[name="synthetic"]')).toBeTruthy();
    expect(form.querySelector('input[name="confirmed"]')).toBeTruthy();
    rerender(<LegalLibraryDecision action="activate" id="t2" label="启用当前草稿" item="采购模板 · T1 第 2 版" note="启用后可作为现行起草参考" />);
    expect((document.querySelector('form#ll-decision') as HTMLFormElement).dataset).toMatchObject({ action: 'activate', id: 't2' });
  });
});
