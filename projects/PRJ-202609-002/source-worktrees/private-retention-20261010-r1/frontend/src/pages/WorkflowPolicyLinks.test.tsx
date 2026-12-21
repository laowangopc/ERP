import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { PolicyFields, WorkflowPolicyLinks, type PolicyFieldsProps } from './WorkflowPolicyLinks';

afterEach(cleanup);

describe('WorkflowPolicyLinks', () => {
  it('lists pending links with remove buttons and keeps both forms the host submits', () => {
    render(<WorkflowPolicyLinks policies={[{ value: 'p1', label: '考勤制度 · 第 2 版' }]}
      links={[{ title: '考勤制度 · 第 2 版 · 第 1 条 → 核对材料', materials: '申请说明 → 说明' }]} />);
    const remove = document.querySelector<HTMLButtonElement>('[data-hrlinks="remove"]')!;
    expect(remove.dataset.value).toBe('0');
    expect(screen.getByText('申请说明 → 说明').className).toBe('small');
    const add = document.querySelector('form#hr-links-add') as HTMLFormElement;
    expect((add.elements.namedItem('policy_id') as HTMLSelectElement).value).toBe('');
    expect(add.querySelector('#hr-links-fields')!.childNodes).toHaveLength(0);
    const save = document.querySelector('form#hr-links-save') as HTMLFormElement;
    expect(save.querySelector('textarea[name="reason"]')).toBeTruthy();
    expect(save.querySelector('input[name="confirmed"]')).toBeTruthy();
    expect(document.querySelector('#hr-links-recovery')!.getAttribute('role')).toBe('status');
    expect(document.querySelector('[data-hrlinks="back"]')).toBeTruthy();
  });

  it('says when nothing is selected yet', () => {
    render(<WorkflowPolicyLinks policies={[]} links={[]} />);
    expect(screen.getByText(/尚未选择关联/)).toBeTruthy();
  });
});

describe('PolicyFields', () => {
  const props: PolicyFieldsProps = {
    clauses: [{ value: '1', label: '第 1 条 · 申请依据', text: '请核对本人确认的申请说明。', materials: ['申请说明', '批准记录'] }],
    steps: [{ value: 'check', label: '核对材料', fields: [{ value: 'note', label: '说明' }, { value: 'approval', label: '批准' }] }, { value: 'archive', label: '归档', fields: [] }],
  };

  it('asks for a clause and a step, then maps each policy material to a workflow material', () => {
    render(<PolicyFields {...props} />);
    expect(screen.getByText('请先选择制度条目和办理步骤。')).toBeTruthy();
    fireEvent.change(document.querySelector('select[name="clause"]')!, { target: { value: '1' } });
    fireEvent.change(document.querySelector('select[name="step"]')!, { target: { value: 'check' } });
    expect(screen.getByText('请核对本人确认的申请说明。').className).toBe('note-block');
    expect(document.querySelectorAll('select[name^="map-"]')).toHaveLength(2);
    expect(screen.getByText('“批准记录”对应的流程材料')).toBeTruthy();
    expect([...document.querySelectorAll<HTMLOptionElement>('select[name="map-0"] option')].map(o => o.value)).toEqual(['', 'note', 'approval']);
  });

  it('warns when the chosen step has no material fields', () => {
    render(<PolicyFields {...props} />);
    fireEvent.change(document.querySelector('select[name="clause"]')!, { target: { value: '1' } });
    fireEvent.change(document.querySelector('select[name="step"]')!, { target: { value: 'archive' } });
    expect(screen.getByText(/本步骤未设置材料项目/)).toBeTruthy();
  });
});
