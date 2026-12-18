import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkflowCaseForm, type WorkflowCaseFormProps } from './WorkflowCaseForm';

afterEach(cleanup);

const props = (over: Partial<WorkflowCaseFormProps> = {}): WorkflowCaseFormProps => ({
  id: 'wf-action', data: { action: 'complete_step', step: 'review' },
  notes: [{ text: '确认后将核对合同，对象为“合同 <img>”。', block: true }, { text: '核对原件' }],
  fields: [
    { kind: 'textarea', name: 'note', label: '本次说明或原因', required: true, minLength: 2, maxLength: 500 },
    { kind: 'textarea', name: 'evidence', label: '办理结果依据（人工核对记录）', required: true, minLength: 2, maxLength: 2000, placeholder: '记录凭据' },
  ],
  confirm: true, testCheck: false, submit: '确认已核对', actions: [{ label: '返回办理记录', wf: 'back' }], documentCheck: null,
  ...over,
});
const form = (id = 'wf-action') => document.getElementById(id) as HTMLFormElement;

describe('WorkflowCaseForm', () => {
  it('keeps the host form id, dataset and field names', () => {
    render(<WorkflowCaseForm {...props()} />);
    expect(form().dataset.action).toBe('complete_step');
    expect(form().dataset.step).toBe('review');
    fireEvent.change(screen.getByLabelText('本次说明或原因'), { target: { value: '已核对' } });
    fireEvent.change(screen.getByLabelText('办理结果依据（人工核对记录）'), { target: { value: '凭据 7' } });
    fireEvent.click(screen.getByLabelText('我已核对以上内容，确认记录本次操作。'));
    expect(Object.fromEntries(new FormData(form()))).toEqual({ note: '已核对', evidence: '凭据 7', confirmed: 'on' });
    expect((screen.getByLabelText('本次说明或原因') as HTMLTextAreaElement).maxLength).toBe(500);
    expect(document.querySelector('.note-block')!.textContent).toContain('合同 <img>');
    expect(document.querySelector('img')).toBeNull();
    expect(document.querySelector('button.primary')!.textContent).toBe('确认已核对');
    expect(document.querySelector('button[data-wf="back"]')!.getAttribute('type')).toBe('button');
  });

  it('binds legal evidence forms to the case version and source fingerprint', () => {
    render(<WorkflowCaseForm {...props({ documentCheck: { domain: 'legal', caseId: 'c1', version: '4', fingerprint: 'f'.repeat(64) } })} />);
    expect(form().dataset.docCase).toBe('c1');
    expect(form().dataset.docCaseVersion).toBe('4');
    expect(form().dataset.docFingerprint).toBe('f'.repeat(64));
    cleanup();
    render(<WorkflowCaseForm {...props({ documentCheck: { domain: 'legal', caseId: 'c1', version: '4', fingerprint: null } })} />);
    expect(form().dataset.docFingerprint).toBeUndefined();
  });

  it('renders selects with a preselected value, a placeholder or the first option', () => {
    render(<WorkflowCaseForm {...props({ id: 'wf-incident-action', data: { incident: 'i1', 'case-version': '5' }, confirm: '本人已对照当前办理记录和材料，核对本次处理结果。', fields: [
      { kind: 'select', name: 'action', label: '处理动作', required: true, placeholder: '请选择处理动作', value: 'resolve', options: [{ value: 'retry', label: '登记重试请求' }, { value: 'resolve', label: '标记已解决' }] },
      { kind: 'select', name: 'kind', label: '异常类型', options: [{ value: 'failure', label: '执行失败' }, { value: 'blocked', label: '流程阻塞' }] },
      { kind: 'select', name: 'step', label: '关联步骤（可选）', placeholder: '不指定步骤', options: [{ value: 'a', label: '核对' }] },
    ] })} />);
    const f = form('wf-incident-action');
    expect(f.dataset.caseVersion).toBe('5');
    expect(Object.fromEntries(new FormData(f))).toEqual({ action: 'resolve', kind: 'failure', step: '' });
    expect(screen.getByLabelText('本人已对照当前办理记录和材料，核对本次处理结果。')).toBeTruthy();
  });

  it('offers the file input and the synthetic-data check', () => {
    render(<WorkflowCaseForm {...props({ id: 'wf-upload', data: { material: 'scan' }, testCheck: true, fields: [
      { kind: 'file', name: 'file', label: '选择原件', required: true, accept: '.pdf' },
      { kind: 'note', text: '每份不超过 8 MB。' },
    ] })} />);
    const file = screen.getByLabelText('选择原件') as HTMLInputElement;
    expect(file.type).toBe('file');
    expect(file.accept).toBe('.pdf');
    expect(screen.getByText('每份不超过 8 MB。').className).toBe('small muted');
    expect((document.querySelector('input[name="synthetic"]') as HTMLInputElement).required).toBe(true);
    expect(form('wf-upload').dataset.material).toBe('scan');
  });

  it('renders a read-only choice without a form or confirmation', () => {
    render(<WorkflowCaseForm {...props({ id: null, confirm: false, submit: undefined, fields: [],
      actions: [{ label: '已随新版处理', wf: 'feedback-resolve' }, { label: '不采纳并说明', wf: 'feedback-dismiss' }] })} />);
    expect(document.querySelector('form')).toBeNull();
    expect(document.querySelector('input[name="confirmed"]')).toBeNull();
    expect([...document.querySelectorAll('button[data-wf]')].map((b) => b.getAttribute('data-wf'))).toEqual(['feedback-resolve', 'feedback-dismiss']);
  });

  it('edits materials with current values, record choices and the repair originals of the bound asset', async () => {
    const load = vi.fn().mockResolvedValue([{ value: 'p1', label: '批准.pdf' }, { value: 'p2', label: '补充.pdf' }]);
    render(<WorkflowCaseForm {...props({ id: 'wf-materials', data: {}, fields: [{ kind: 'materials', subjectId: 'asset-1',
      materials: [
        { key: 'note', label: '说明', kind: 'text', required: true },
        { key: 'way', label: '方式', kind: 'choice', required: false, choices: ['询价', '直接'] },
        { key: 'holder', label: '领用人', kind: 'text', required: true },
        { key: 'approval_original', label: '送修批准原件', kind: 'text', required: true },
        { key: 'scan', label: '原件', kind: 'file', required: false },
      ],
      values: { note: '旧说明', way: '直接', holder: 'e2', approval_original: 'p2' },
      inputs: { holder: { label: '领用人', placeholder: '请选择在职员工', selected: 'e2', options: [{ value: 'e1', label: '甲' }, { value: 'e2', label: '乙' }] } },
      repairOriginals: { key: 'approval_original', label: '送修批准原件', selected: 'p2' }, loadRepairOriginals: load }] })} />);
    await waitFor(() => expect((screen.getByLabelText('送修批准原件') as HTMLSelectElement).options).toHaveLength(3));
    expect(load).toHaveBeenCalledWith('asset-1');
    expect(Object.fromEntries(new FormData(form('wf-materials')))).toEqual({ 'm-note': '旧说明', 'm-way': '直接', 'm-holder': 'e2', 'm-approval_original': 'p2' });
    expect(screen.getByText('原件：建立记录后上传原件。')).toBeTruthy();
  });
});
