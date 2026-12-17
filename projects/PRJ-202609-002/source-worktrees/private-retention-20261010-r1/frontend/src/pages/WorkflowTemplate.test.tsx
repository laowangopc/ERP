import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import {
  WorkflowTemplateAction, WorkflowTemplateEditor, WorkflowTemplateView, allowedComparisons, conditionText,
  type Definition, type TemplateRow,
} from './WorkflowTemplate';

const spec = (): Definition => ({
  code: 'B-10-CUSTOM', name: '采购核对', purpose: '核对采购原件', responsible: '王', policy_reference: null, review_cycle_days: 90,
  materials: [
    { key: 'amount', label: '采购金额', kind: 'money', required: true },
    { key: 'kind', label: '采购方式', kind: 'choice', required: true, choices: ['询价', '直接采购'] },
    { key: 'note', label: '说明', kind: 'text', required: false },
  ],
  steps: [
    { key: 's1', title: '核对需求', instructions: '核对需求原件', due_days: 3, optional: false, depends_on: [], materials: ['note'], action: 'record' },
    { key: 's2', title: '核对报价', instructions: '核对三家报价', due_days: 5, optional: true, depends_on: ['s1'], materials: ['amount'], action: 'record',
      when: { operator: 'all', conditions: [{ material: 'amount', compare: 'gte', value: '5000' }, { material: 'kind', equals: '询价' }] } },
  ],
});
const row = (status: string, over: Partial<TemplateRow['data']> = {}): TemplateRow => ({ id: 't1', version: 4, data: { status, revision: 2, definition: spec(), ...over } });
const wf = (c: HTMLElement) => [...c.querySelectorAll<HTMLButtonElement>('button[data-wf]')].map((b) => [b.dataset.wf, b.dataset.value]);
const actions: [string, string][] = [['record', '仅记录办理依据'], ['admin.loan', '登记资产领用'], ['admin.approve', '批准行政申请']];
type SpecForm = HTMLFormElement & { wfSpec?: Definition; _key?: string };
const posted = (c: HTMLElement) => (c.querySelector('#wf-template-edit') as SpecForm).wfSpec!;
const stepBox = (i: number) => screen.getByRole('group', { name: '步骤 ' + i });
afterEach(cleanup);

describe('WorkflowTemplateView', () => {
  it('shows a draft with its governance, conditions and the draft actions', () => {
    const { container } = render(<WorkflowTemplateView domain="admin" template={row('draft')} review={null} />);
    expect(container.textContent).toContain('行政 · 第 2 版 · 待核对');
    expect(container.textContent).toContain('复核周期：90 天 · 下次复核：启用后生成');
    expect(container.textContent).toContain('制度依据：未填写');
    expect(container.textContent).toContain('采购方式 · 结案前必填 · 可选：询价、直接采购');
    expect(container.textContent).toContain('核对报价（选办）');
    expect(container.textContent).toContain('开始后 5 天内办理 · 前置：核对需求 · 仅当采购金额大于或等于“5000”元且采购方式为“询价”时办理');
    expect(wf(container)).toEqual([['edit-template', ''], ['template-action', 'publish']]);
  });

  it('offers revision, review and retire for an active template and flags an overdue review', () => {
    const { container } = render(<WorkflowTemplateView domain="admin" template={row('active', { governance: { review_due: '2026-01-01', reviewed_by: '李', reviewed_at: '2025-07-01' } })} review={{ template_id: 't1', state: 'overdue' }} />);
    expect(container.querySelector('.danger')?.textContent).toBe('复核状态：已逾期复核');
    expect(container.textContent).toContain('最近核对：李 · 2025-07-01');
    expect(wf(container)).toEqual([['revision', ''], ['template-action', 'review'], ['template-action', 'retire']]);
  });

  it('only offers a new version for a retired template', () => {
    const { container } = render(<WorkflowTemplateView domain="admin" template={row('retired')} />);
    expect(wf(container)).toEqual([['revision', '']]);
  });
});

describe('WorkflowTemplateAction', () => {
  it('renders the host form with its action, note and confirmation', () => {
    const { container } = render(<WorkflowTemplateAction action="review" template={row('active')} />);
    const form = container.querySelector('#wf-template-action') as HTMLFormElement;
    expect(form.dataset.action).toBe('review');
    expect(form.textContent).toContain('采购核对 · 第 2 版');
    const data = new FormData(form);
    expect([...data.keys()]).toEqual(['note']);
    expect((form.elements.namedItem('confirmed') as HTMLInputElement).required).toBe(true);
    expect(screen.getByRole('button', { name: '登记本次复核' })).toBeTruthy();
  });
});

describe('WorkflowTemplateEditor', () => {
  it('hands the host the definition it was opened with', () => {
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    const out = posted(container);
    expect(out.steps[1].when).toEqual(spec().steps[1].when);
    expect(out.steps[0].when).toBeNull();
    expect(out.materials[1].choices).toEqual(['询价', '直接采购']);
    expect(out.materials[0].choices).toEqual([]);
    expect(out.review_cycle_days).toBe(90);
    expect((screen.getByLabelText('模板编号') as HTMLInputElement).readOnly).toBe(true);
  });

  it('edits fields, trims governance and keeps choices clean', () => {
    const { container } = render(<WorkflowTemplateEditor mode="new" spec={{ ...spec(), code: '' }} actions={actions} linked={false} />);
    expect((screen.getByLabelText('模板编号') as HTMLInputElement).readOnly).toBe(false);
    fireEvent.change(screen.getByLabelText('模板编号'), { target: { value: 'NEW-1' } });
    fireEvent.change(screen.getByLabelText('流程负责人'), { target: { value: '  赵  ' } });
    fireEvent.change(screen.getByLabelText('制度或依据编号（可选）'), { target: { value: '   ' } });
    fireEvent.change(screen.getByLabelText('办理情况选项（每行一个）'), { target: { value: ' 询价 \n\n比价\n' } });
    const out = posted(container);
    expect(out.code).toBe('NEW-1');
    expect(out.responsible).toBe('赵');
    expect(out.policy_reference).toBeNull();
    expect(out.materials[1].choices).toEqual(['询价', '比价']);
  });

  it('adds and removes materials, cleaning references and the command key', () => {
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    const form = container.querySelector('#wf-template-edit') as SpecForm;
    form._key = 'k1';
    fireEvent.click(screen.getByRole('button', { name: '增加材料' }));
    expect(form._key).toBeUndefined();
    expect(posted(container).materials).toHaveLength(4);
    expect(posted(container).materials[3]).toMatchObject({ label: '', kind: 'text', required: true });
    // Removing 采购金额 drops it from step 2 and clears the condition that used it.
    fireEvent.click(screen.getAllByRole('button', { name: '移除此材料' })[0]);
    const out = posted(container);
    expect(out.materials.map((m) => m.key)).not.toContain('amount');
    expect(out.steps[1].materials).toEqual([]);
    expect(out.steps[1].when).toBeNull();
    expect((within(stepBox(2)).getByLabelText('何时需要这一步') as HTMLSelectElement).value).toBe('always');
  });

  it('adds and removes steps and drops removed prerequisites', () => {
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    fireEvent.click(screen.getByRole('button', { name: '增加步骤' }));
    expect(posted(container).steps).toHaveLength(3);
    expect(posted(container).steps[2]).toMatchObject({ title: '', due_days: 7, optional: false, action: 'record', when: null });
    fireEvent.click(within(stepBox(1)).getByRole('button', { name: '移除此步骤' }));
    const out = posted(container);
    expect(out.steps.map((s) => s.key)).not.toContain('s1');
    expect(out.steps[0].depends_on).toEqual([]);
  });

  it('builds conditions with only the comparisons a material allows', () => {
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    const box = within(stepBox(1));
    fireEvent.change(box.getByLabelText('何时需要这一步'), { target: { value: 'single' } });
    expect(box.queryByLabelText('条件 2 的材料')).toBeNull();
    fireEvent.change(box.getByLabelText('条件 1 的材料'), { target: { value: 'amount' } });
    const compare = box.getByLabelText('条件 1 的比较方式') as HTMLSelectElement;
    expect(compare.value).toBe('gte');
    expect((compare.querySelector('option[value="choice"]') as HTMLOptionElement).disabled).toBe(true);
    expect((box.getByLabelText('条件 1 的比较值') as HTMLInputElement).placeholder).toBe('例如 200.00');
    fireEvent.change(box.getByLabelText('条件 1 的比较值'), { target: { value: '200' } });
    expect(posted(container).steps[0].when).toEqual({ material: 'amount', compare: 'gte', value: '200' });
    fireEvent.change(box.getByLabelText('条件 1 的材料'), { target: { value: 'kind' } });
    expect(compare.value).toBe('choice');
    expect(posted(container).steps[0].when).toEqual({ material: 'kind', equals: '200' });
    fireEvent.change(box.getByLabelText('何时需要这一步'), { target: { value: 'any' } });
    expect(posted(container).steps[0].when).toEqual({ operator: 'any', conditions: [{ material: 'kind', equals: '200' }] });
  });

  it('turns a material into a required branch choice', () => {
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    const third = screen.getAllByRole('group').find((g) => g.querySelector('legend')?.textContent === '材料 3')!;
    fireEvent.change(within(third).getByLabelText('填写类型'), { target: { value: 'choice' } });
    expect(posted(container).materials[2]).toMatchObject({ kind: 'choice', required: true });
    expect(within(third).getByLabelText('办理情况选项（每行一个）')).toBeTruthy();
  });

  it('sends an action input only for actions that read one, and hides it for linked templates', () => {
    const { container, unmount } = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked={false} />);
    const box = within(stepBox(1));
    const input = box.getByLabelText('动作所用材料（离职日期或领用员工编号）') as HTMLSelectElement;
    expect([...input.options].map((o) => o.textContent)).toEqual(['不需要', '说明']);
    fireEvent.change(input, { target: { value: 'note' } });
    expect(posted(container).steps[0].action_input).toBeNull();
    fireEvent.change(box.getByLabelText('确认完成时执行'), { target: { value: 'admin.loan' } });
    expect(posted(container).steps[0]).toMatchObject({ action: 'admin.loan', action_input: 'note' });
    unmount();
    const linked = render(<WorkflowTemplateEditor mode="edit" spec={spec()} actions={actions} linked />);
    expect(linked.container.textContent).toContain('关联模板须保留完整必办步骤及先后顺序');
    expect(screen.queryByLabelText('动作所用材料（离职日期或领用员工编号）')).toBeNull();
  });

  it('stops at 40 materials with a message', () => {
    const many = { ...spec(), materials: Array.from({ length: 40 }, (_, i) => ({ key: 'm' + i, label: '材料' + i, kind: 'text', required: false })) };
    const { container } = render(<WorkflowTemplateEditor mode="edit" spec={many} actions={actions} linked={false} />);
    fireEvent.click(screen.getByRole('button', { name: '增加材料' }));
    expect(container.querySelector('[role=alert]')?.textContent).toBe('每份模板最多 40 项材料，请精简后保存。');
    expect(posted(container).materials).toHaveLength(40);
  });
});

describe('template helpers', () => {
  it('describes conditions like the classic module', () => {
    expect(conditionText({ material: 'x', compare: 'lt', value: '3' }, [])).toBe('仅当材料小于“3”时办理');
    expect(conditionText({ operator: 'any', conditions: [{ material: 'a', equals: '是' }, { material: 'b', equals: '否' }] }, [{ key: 'a', label: 'A', kind: 'choice', required: true }])).toBe('仅当A为“是”或材料为“否”时办理');
  });
  it('limits comparisons by material kind', () => {
    expect(allowedComparisons('choice')).toEqual(['choice']);
    expect(allowedComparisons('date')).not.toContain('choice');
    expect(allowedComparisons('text')).toEqual(['choice']);
  });
});
