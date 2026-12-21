import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { DocumentCommand, DocumentCreate, DocumentDetail, Documents } from './DocumentArchive';

afterEach(cleanup);
const doc = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-doc-action="${action}"]`);

describe('DocumentArchive pages', () => {
  it('lists archives and opens them', () => {
    render(<Documents rows={[{ id: 'd1', title: '员工手册', status: '已归档', version: 'TEST-HB · 一版' }]} />);
    expect(document.querySelector('[data-doc-open="d1"]')).toBeTruthy();
    expect(doc('new')?.className).toBe('primary');
  });

  it('creates a version with category, due and previous id', () => {
    render(<DocumentCreate fields={[{ label: '文件系列编号', name: 'series', value: 'TEST-HB', pattern: 'TEST-.*' }]} category="policy"
      due={{ label: '本次跟进日期', name: 'due', value: '2026-12-21', type: 'date' }} previous="d0" testCheck />);
    const form = document.querySelector('form#doc-create') as HTMLFormElement;
    expect((form.elements.namedItem('category') as HTMLSelectElement).value).toBe('policy');
    expect((form.elements.namedItem('previous_id') as HTMLInputElement).value).toBe('d0');
    expect((form.elements.namedItem('series') as HTMLInputElement).value).toBe('TEST-HB');
    expect(form.querySelector('input[name="synthetic"]')).toBeTruthy();
  });

  it('shows loading, then the record with actions and related versions', () => {
    const { rerender } = render(<DocumentDetail loading />);
    expect(screen.getByText('正在读取本份档案，请稍候。')).toBeTruthy();
    rerender(<DocumentDetail eyebrow="制度文件 · 已归档" title="员工手册" lead="原件仍留在本机" problems={[]} rows={[['归档编号', 'GD-1']]}
      actions={[{ action: 'borrow', label: '登记借阅' }, { action: 'next', label: '建立下一版本' }]} packageHref="/pkg" uploadLabel="上传原件或依据"
      originals={[{ href: '/o', filename: 'f.pdf', reason: '原件' }]} related={[{ id: 'd0', label: '查看 旧版 · 历史版' }]} history={[]} />);
    expect(doc('borrow')).toBeTruthy();
    expect(doc('upload')?.textContent).toBe('上传原件或依据');
    expect(screen.getByText('下载档案包').getAttribute('href')).toBe('/pkg');
    expect(document.querySelector('[data-doc-open="d0"]')?.textContent).toBe('查看 旧版 · 历史版');
  });

  it('lays out command parts', () => {
    render(<DocumentCommand action="archive" record="d1" parts={[{ kind: 'text', text: '核对' },
      { kind: 'choice', choice: { legend: '选择正式归档原件', radio: true, items: [{ id: 'o1', filename: 'f', reason: 'r' }] } },
      { kind: 'fields', fields: [{ label: '归档编号', name: 'number', value: '' }, { label: '保留至', name: 'retention_until', value: '', type: 'date' }] }]} />);
    const form = document.querySelector('form#doc-command') as HTMLFormElement;
    expect(form.dataset.action).toBe('archive');
    const radio = form.querySelector('input[name="original_id"]') as HTMLInputElement;
    expect(radio.type).toBe('radio');
    expect(radio.required).toBe(true);
    expect(form.querySelector('input[name="confirmed"]')).toBeTruthy();
    expect(document.querySelector('[data-doc-open="d1"]')?.textContent).toBe('返回档案');
  });
});
