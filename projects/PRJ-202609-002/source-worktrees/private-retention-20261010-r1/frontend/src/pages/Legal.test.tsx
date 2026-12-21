import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LegalCommand, LegalDocumentForm, LegalPreview, LegalRecord, LegalSource, type LegalRecordProps, type Terms } from './Legal';

afterEach(cleanup);

const terms: Terms = { title: '交付样品', kind: 'delivery', responsible: '张三', due: '2026-12-30', notice_days: 7, amount: '', source_reference: '第3条' };
const kinds: [string, string][] = [['delivery', '交付'], ['payable', '应付']];

const base: LegalRecordProps = {
  eyebrow: '已确认 · 测试对方', heading: '0 / 1 项已登记结果', summary: [['事项总数', 1]],
  actions: [{ label: '新增履约事项', action: 'add', id: '' }], archive: null, problems: ['付款待核对'],
  related: { parent: { id: 'p1', title: '原合同 <b>', current: false, review: 'r1', reviewFields: null }, children: [], addFor: 'r1', historyIssue: false, entries: [] },
  revision: {
    available: true, status: '待本人逐项核对', stages: '上一版：旧 · 当前版：新。', previous: 'old',
    comparison: {
      progress: '0 / 1 处已记录明确意见', notice: '按原文编号核对。', stale: false, available: true, reason: '',
      changes: [{ id: 'c1', label: '第1条', status: '本项待核对', kind: '修改', previous: null, current: { lines: '原文第 1—2 行', excerpt: '<img>', truncated: true },
        form: { record: 'r1', fingerprint: 'fp', value: '', note: '' }, opinion: null, history: [] }],
      older: null,
    },
    diff: { count: '显示 1 处文字差异。', hunks: [] }, historical: false, last: null,
    overall: { record: 'r1', fingerprint: 'fp2', value: '', note: '', allAccepted: false },
  },
  risk: {
    status: '待本人逐项处理', boundary: '仅扫描本地正文。', locked: false,
    model: { state: null, failure: null, generate: { record: 'r1', generation: 3, disabled: false, label: '生成智能审阅意见' }, dismiss: null },
    rows: [{ id: 'k1', label: '违约责任', status: '待核对', evidence: null, question: '请核对', note: null, edit: { value: 'accepted', note: '保留' } }],
    form: { record: 'r1', generation: 3, note: '', disabled: true },
  },
  parents: [],
  document: { status: '待本人定稿', stages: [{ label: '核对内容与修订', done: true, description: '', current: false }, { label: '本人定稿', done: false, description: '明确保存', current: true }],
    problems: [], finalized: null, signed: null, buttons: [{ label: '确认此稿定稿', docAction: 'finalize', record: 'r1' }], packageHref: null, nextHint: false, history: [] },
  execution: { label: '尚未登记签署结果', record: null, buttons: [{ label: '登记线下签署结果', action: 'execution_sign', id: '' }], history: [] },
  milestones: [{ id: 'm1', title: '交付样品', status: '待办理', terms: [['事项类型', '交付']], reminder: '提醒日期 2026-12-23', signatureStale: false,
    financial: null, renewal: null, result: null, buttons: [{ label: '登记本项完成', action: 'complete', id: 'm1' }],
    history: [{ title: '核对约定', note: '', meta: '本人 · 时间', refs: [{ label: '依据需要核对' }, { label: '验收单.pdf', href: '/x' }] }] }],
  source: '合同正文', obligationHistory: [], sourceDocument: null, originals: [{ error: '原件需要核对' }], workflowReturn: true,
};

describe('LegalRecord', () => {
  it('keeps the forms, data-* hooks and escaped text the host listens to', () => {
    render(<LegalRecord {...base} />);
    expect(screen.getByText('原合同 <b>')).toBeTruthy();
    expect(document.querySelector('form#legal-base-review')?.getAttribute('data-record')).toBe('r1');
    expect(document.querySelector('[data-legal-new-supplement="r1"]')).toBeTruthy();
    const clause = document.querySelector('form.legal-clause-review') as HTMLFormElement;
    expect(clause.dataset).toMatchObject({ change: 'c1', record: 'r1', fingerprint: 'fp' });
    expect((clause.elements.namedItem('disposition') as HTMLSelectElement).value).toBe('');
    expect(screen.getByText('这里只显示节选，请打开完整原文核对。')).toBeTruthy();
    const overall = document.querySelector('form#legal-revision-review') as HTMLFormElement;
    expect((overall.querySelector('option[value="accepted"]') as HTMLOptionElement).disabled).toBe(true);
    expect((document.querySelector('form#legal-semantic-review') as HTMLFormElement).dataset.generation).toBe('3');
    expect((document.querySelector('select[data-risk-check="k1"]') as HTMLSelectElement).value).toBe('accepted');
    expect((document.querySelector('#legal-risk-review button.primary') as HTMLButtonElement).disabled).toBe(true);
    expect(document.querySelector('[data-legal-doc-action="finalize"]')?.getAttribute('data-record')).toBe('r1');
    expect(document.querySelector('.legal-document-steps li[aria-current="step"]')?.textContent).toContain('本人定稿');
    expect(document.querySelector('[data-legal-action="complete"]')?.getAttribute('data-id')).toBe('m1');
    expect(document.querySelector('[data-legal-action="add"]')?.getAttribute('data-id')).toBe('');
    expect(document.querySelector('[data-legal-action="return_workflow"]')?.className).toBe('primary');
    expect(screen.getByText('验收单.pdf').getAttribute('href')).toBe('/x');
    expect(screen.getByText('原件需要核对').className).toBe('note-block');
  });

  it('shows unavailable cards without forms', () => {
    render(<LegalRecord {...base} related={{ unavailable: true }} revision={null} risk={{ unavailable: true }} document={{ unavailable: true }} summary={null} milestones={[]} />);
    expect(screen.getByText('暂时无法读取合同关联，请刷新后重新核对。')).toBeTruthy();
    expect(screen.getByText('暂时无法读取文稿记录，请刷新后再核对；原签署登记仍保留。')).toBeTruthy();
    expect(document.querySelector('form')).toBeNull();
  });
});

describe('legal forms', () => {
  it('lays out the document command per action', () => {
    const { rerender } = render(<LegalDocumentForm action="confirm_signed" label="核对已签文件" record="r1" generation={2} source="正文"
      candidates={[{ id: 'o1', filename: '已签.pdf', href: '/o1' }]} />);
    const form = document.querySelector('form#legal-document-command') as HTMLFormElement;
    expect(form.dataset).toMatchObject({ action: 'confirm_signed', record: 'r1', generation: '2' });
    expect(form.querySelector('input[name="signed_originals"]')?.getAttribute('value')).toBe('o1');
    rerender(<LegalDocumentForm action="finalize" label="确认此稿定稿" record="r1" generation={2} source="正文" candidates={[]} />);
    expect(document.querySelector('input[name="full_document_checked"]')).toBeTruthy();
  });

  it('adds editor lines locally and tells the host the payload changed', () => {
    render(<LegalCommand action="plan" item="" label="建立履约清单" noteLabel="办理说明或原因" noteMax={1000} confirm
      content={{ kind: 'editors', plan: true, terms, kinds, evidence: [] }} />);
    const form = document.querySelector('form#legal-command') as HTMLFormElement;
    const changed = vi.fn();
    form.addEventListener('input', changed);
    expect(form.querySelectorAll('.legal-edit')).toHaveLength(1);
    expect((form.querySelector('input[name="title"]') as HTMLInputElement).value).toBe('交付样品');
    fireEvent.click(screen.getByText('再添加一项'));
    expect(form.querySelectorAll('.legal-edit')).toHaveLength(2);
    expect((form.querySelectorAll('input[name="title"]')[1] as HTMLInputElement).value).toBe('');
    expect(changed).toHaveBeenCalled();
    expect(form.querySelector('input[name="evidence"]')).toBeNull();
  });

  it('renders signing, linking and preview forms with their field names', () => {
    const { rerender } = render(<LegalCommand action="execution_sign" item="" label="登记线下签署结果" noteLabel="办理说明或原因" noteMax={1000} confirm
      content={{ kind: 'sign', today: '2026-12-21', record: 'r1', seals: [{ id: 's1', label: '用印 · 需重新核对', current: false }],
        evidence: [{ id: 'o1', label: '第 1 件 · 原件', meta: '上传', href: '/o1' }] }} />);
    expect((document.querySelector('option[value="s1"]') as HTMLOptionElement).disabled).toBe(true);
    expect(document.querySelector('[data-seal-new="r1"]')).toBeTruthy();
    expect(document.querySelector('input[name="evidence"][value="o1"]')).toBeTruthy();
    rerender(<LegalCommand action="upload" item="" label="上传履约依据" noteLabel="上传说明" noteMax={1000} confirm={false} content={{ kind: 'upload' }} />);
    expect(document.querySelector('input[name="confirmed"]')).toBeNull();
    expect(document.querySelector('input[type="file"][name="original"]')).toBeTruthy();
    rerender(<LegalPreview kind="renewal" item="m1" notice={null} canSubmit={false} options={[{ value: 'n1', label: '新合同', meta: '', problems: ['未签署'], disabled: true }]} />);
    const preview = document.querySelector('form#legal-renewal-preview') as HTMLFormElement;
    expect(preview.dataset.item).toBe('m1');
    expect((preview.querySelector('input[name="successor_id"]') as HTMLInputElement).disabled).toBe(true);
    expect((preview.querySelector('button.primary') as HTMLButtonElement).disabled).toBe(true);
    rerender(<LegalSource source="全文" original="/orig" />);
    expect(screen.getByText('下载合同原件').getAttribute('href')).toBe('/orig');
    expect(document.querySelector('[data-legal-action="back"]')).toBeTruthy();
  });
});
