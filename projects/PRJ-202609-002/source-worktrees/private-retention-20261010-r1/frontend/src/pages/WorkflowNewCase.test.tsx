import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkflowNewCase, type NewCaseMaterial, type WorkflowNewCaseProps } from './WorkflowNewCase';

afterEach(cleanup);

const materials: NewCaseMaterial[] = [
  { key: 'note', label: '说明', kind: 'text', required: true },
  { key: 'amount', label: '金额', kind: 'money', required: false },
  { key: 'day', label: '日期', kind: 'date', required: true },
  { key: 'way', label: '方式', kind: 'choice', required: true, choices: ['询价', '直接'] },
  { key: 'scan', label: '原件', kind: 'file', required: false },
];
const props = (over: Partial<WorkflowNewCaseProps> = {}): WorkflowNewCaseProps => ({
  templates: [{ value: 't1', label: '采购 · 第 1 版' }, { value: 't2', label: '会议 · 第 2 版' }],
  templateId: 't1', materials, subject: null, note: null, inputs: {}, testCheck: true, onTemplate: vi.fn(), ...over,
});
const form = () => document.querySelector('#wf-create') as HTMLFormElement;

describe('WorkflowNewCase', () => {
  it('renders the host form with material fields named for the submit listener', () => {
    render(<WorkflowNewCase {...props()} />);
    fireEvent.change(screen.getByLabelText('本次事项名称'), { target: { value: '九月采购' } });
    fireEvent.change(screen.getByLabelText('说明（结案前必填）'), { target: { value: '核对' } });
    fireEvent.change(screen.getByLabelText('金额（选填）'), { target: { value: '12.50' } });
    fireEvent.change(screen.getByLabelText('方式（结案前必选）'), { target: { value: '询价' } });
    const data = new FormData(form());
    expect(Object.fromEntries(data)).toEqual({ title: '九月采购', 'm-note': '核对', 'm-amount': '12.50', 'm-day': '', 'm-way': '询价' });
    expect((screen.getByLabelText('日期（结案前必填）') as HTMLInputElement).type).toBe('date');
    expect((screen.getByLabelText('金额（选填）') as HTMLInputElement).step).toBe('0.01');
    expect(form().textContent).toContain('原件：建立记录后上传原件。');
    expect((form().elements.namedItem('synthetic') as HTMLInputElement).required).toBe(true);
    expect(form().querySelector('[name="subject_id"]')).toBeNull();
  });

  it('hides the test-data check for real data and switches templates through the host', () => {
    const onTemplate = vi.fn();
    render(<WorkflowNewCase {...props({ testCheck: false, onTemplate })} />);
    expect(form().elements.namedItem('synthetic')).toBeNull();
    fireEvent.change(screen.getByLabelText('适用模板'), { target: { value: 't2' } });
    expect(onTemplate).toHaveBeenCalledWith('t2');
  });

  it('puts the subject and its note first and keeps a preselected subject', () => {
    render(<WorkflowNewCase {...props({
      subject: { placeholder: '请选择有原件留存的会议', options: [{ value: 'm1', label: '例会 · M1 · 已归档' }, { value: 'm2', label: '周会 · M2 · 待核对' }], selected: 'm2' },
      note: '选择有原件留存的会议。',
    })} />);
    const select = screen.getByLabelText('办理对象') as HTMLSelectElement;
    expect(select.value).toBe('m2');
    expect(select.required).toBe(true);
    expect(select.options[0].textContent).toBe('请选择有原件留存的会议');
    expect(form().firstElementChild?.contains(select)).toBe(true);
    expect(form().querySelector('.note-block')?.textContent).toBe('选择有原件留存的会议。');
    expect(new FormData(form()).get('subject_id')).toBe('m2');
  });

  it('answers employee and seal materials by choosing a record', () => {
    render(<WorkflowNewCase {...props({
      materials: [{ key: 'person', label: '领用员工', kind: 'text', required: true }, { key: 'seal_id', label: '用印', kind: 'text', required: false }],
      inputs: {
        person: { label: '领用员工', placeholder: '请选择在职员工', options: [{ value: 'e1', label: '张三 · E1' }] },
        seal_id: { label: '关联用印申请（需用印时选择）', placeholder: '先建立专用用印申请，再选择', options: [{ value: 's1', label: '合同用印 · S1 · v1 · approved' }] },
      },
    })} />);
    const person = screen.getByLabelText('领用员工') as HTMLSelectElement;
    expect(person.tagName).toBe('SELECT');
    fireEvent.change(person, { target: { value: 'e1' } });
    fireEvent.change(screen.getByLabelText('关联用印申请（需用印时选择）'), { target: { value: 's1' } });
    const data = new FormData(form());
    expect(data.get('m-person')).toBe('e1');
    expect(data.get('m-seal_id')).toBe('s1');
  });

  it('loads the chosen asset’s approval originals and ignores late answers', async () => {
    let release: (rows: { value: string; label: string }[]) => void = () => {};
    const load = vi.fn((id: string) => id === 'a1' ? new Promise<{ value: string; label: string }[]>((done) => { release = done; }) : Promise.resolve([{ value: 'f2', label: '批准-2.pdf' }]));
    render(<WorkflowNewCase {...props({
      materials: [{ key: 'approval_original', label: '送修批准原件', kind: 'text', required: true }],
      subject: { placeholder: '请选择已有员工或行政记录', options: [{ value: 'a1', label: '电脑' }, { value: 'a2', label: '打印机' }], selected: '' },
      repairOriginals: { key: 'approval_original', label: '送修批准原件' }, loadRepairOriginals: load,
    })} />);
    expect((screen.getByLabelText('送修批准原件') as HTMLSelectElement).options[0].textContent).toBe('先选择要维修的资产');
    expect(load).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('办理对象'), { target: { value: 'a1' } });
    fireEvent.change(screen.getByLabelText('办理对象'), { target: { value: 'a2' } });
    await waitFor(() => expect((screen.getByLabelText('送修批准原件') as HTMLSelectElement).options).toHaveLength(2));
    release([{ value: 'f1', label: '批准-1.pdf' }]);
    await Promise.resolve();
    const options = [...(screen.getByLabelText('送修批准原件') as HTMLSelectElement).options].map((o) => o.textContent);
    expect(options).toEqual(['请选择本资产批准原件', '批准-2.pdf']);
  });

  it('says so when the originals cannot be read', async () => {
    render(<WorkflowNewCase {...props({
      materials: [{ key: 'approval_original', label: '送修批准原件', kind: 'text', required: true }],
      subject: { placeholder: '请选择', options: [{ value: 'a1', label: '电脑' }], selected: 'a1' },
      repairOriginals: { key: 'approval_original', label: '送修批准原件' }, loadRepairOriginals: () => Promise.reject(new Error('x')),
    })} />);
    expect((await screen.findByRole('alert')).textContent).toBe('批准原件未读取，请检查连接并重新选择资产。');
  });

  it('marks legal evidence forms so the host can refuse a changed template', () => {
    render(<WorkflowNewCase {...props({ documentCheck: { domain: 'legal', templateId: 't1', templateVersion: '3' } })} />);
    expect({ ...form().dataset }).toEqual({ docDomain: 'legal', docTemplate: 't1', docVersion: '3' });
  });
});
