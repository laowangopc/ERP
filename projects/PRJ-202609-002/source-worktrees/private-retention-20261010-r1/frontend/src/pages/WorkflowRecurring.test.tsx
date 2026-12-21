import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { RecurringForm, RecurringPeriod, RecurringSchedule, WorkflowRecurring, type RecurringFormProps } from './WorkflowRecurring';

afterEach(cleanup);

const rc = (name: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-rc="${name}"]`)];
const domains = [{ value: 'finance', label: '财务' }, { value: 'admin', label: '行政' }];

describe('WorkflowRecurring list', () => {
  it('lists schedules with the domain select and host-owned buttons', () => {
    render(<WorkflowRecurring domain="admin" domains={domains} state="ready" title="行政周期安排"
      rows={[{ id: 'r1', name: '月末盘点 <img>', status: '持续生成待办', cadence: '每 1 月一次', responsible: '张三', meta: '盘点流程 · 第 2 版 · 已生成 3 期', stale: true }]} />);
    expect((document.querySelector('#rc-domain') as HTMLSelectElement).value).toBe('admin');
    expect(screen.getByText('月末盘点 <img>').className).toBe('record-title');
    expect(screen.getByText('负责人：张三')).toBeTruthy();
    expect(screen.getByText('流程版本已变化，请重新核对后继续。').className).toBe('small danger');
    expect(rc('schedule')[0].dataset.id).toBe('r1');
    expect(rc('back').length + rc('refresh').length).toBe(2);
  });

  it('shows the empty, loading and error states', () => {
    const { rerender } = render(<WorkflowRecurring domain="admin" domains={domains} state="ready" title="行政周期安排" rows={[]} />);
    expect(screen.getByText('还没有周期安排')).toBeTruthy();
    expect(rc('new')).toHaveLength(1);
    rerender(<WorkflowRecurring domain="admin" domains={domains} state="loading" title="" rows={[]} />);
    expect(screen.getByRole('status').textContent).toBe('正在读取周期安排…');
    rerender(<WorkflowRecurring domain="admin" domains={domains} state="error" title="" rows={[]} />);
    expect(rc('reload')).toHaveLength(1);
  });
});

describe('RecurringSchedule and RecurringPeriod', () => {
  it('lays out the schedule summary, actions, periods and history', () => {
    render(<RecurringSchedule eyebrow="行政 · 持续生成待办" summary={[['周期', '每 1 月一次'], ['负责人', '张三']]} stale={false}
      actions={[{ label: '暂停周期', rc: 'action', id: 'pause' }]} periods={[{ id: 'p1', due: '2026-10-31', label: '第 1 期', status: '待核对本期' }]}
      history={[]} />);
    expect(screen.getByText('每 1 月一次').tagName).toBe('DD');
    expect(rc('action')[0].dataset.id).toBe('pause');
    expect(rc('period')[0].dataset.id).toBe('p1');
    expect(screen.getByText('2026-10-31').tagName).toBe('TIME');
    expect(screen.getByText('尚无变更记录。')).toBeTruthy();
  });

  it('explains a period that cannot start and keeps the case link', () => {
    render(<RecurringPeriod eyebrow="第 1 期 · 已建立办理记录" info="盘点流程 · 第 2 版 · 负责人：张三" blocked skipped={false}
      actions={[{ label: '打开本期办理记录', rc: 'case', id: 'c1', primary: true }]} history={[{ text: '已建立本期办理：本人核对', meta: '2026-10-31 · 张三' }]} />);
    expect(screen.getByText(/本期暂不能开始/)).toBeTruthy();
    expect(screen.getByText(/本期必须重新选择办理对象/).className).toBe('note-block');
    expect(rc('case')[0].className).toBe('primary');
    expect(screen.getByText('2026-10-31 · 张三').tagName).toBe('SMALL');
  });
});

describe('RecurringForm', () => {
  const base = (over: Partial<RecurringFormProps> = {}): RecurringFormProps => ({
    id: 'rc-start', data: {}, lead: '月末盘点 · 2026-10-31', note: true, confirm: true, testCheck: true, submit: '建立本期办理记录',
    back: { label: '返回本期待办', rc: 'period', id: 'p1' }, fields: [], ...over,
  });

  it('keeps the form id, data-* and field names the host reads', () => {
    render(<RecurringForm {...base({ id: 'rc-action', data: { action: 'retarget' }, testCheck: false, fields: [
      { kind: 'note', text: '仅更换尚未开始的期次。' },
      { kind: 'select', name: 'template_id', label: '重新核对后使用的流程版本', required: true, placeholder: '请选择同一流程的已启用版本', options: [{ value: 't2', label: '盘点 · 第 3 版' }], selected: '' },
    ] })} />);
    const form = document.querySelector('form#rc-action') as HTMLFormElement;
    expect(form.dataset.action).toBe('retarget');
    expect((form.elements.namedItem('template_id') as HTMLSelectElement).value).toBe('');
    expect(form.querySelector('textarea[name="note"]')).toBeTruthy();
    expect(form.querySelector('input[name="confirmed"]')).toBeTruthy();
    expect(form.querySelector('input[name="synthetic"]')).toBeNull();
    expect(form.querySelector('[data-rc-retry]')).toBeTruthy();
    expect(rc('period')[0].dataset.id).toBe('p1');
  });

  it('renders settings inputs with their limits and the start form subject and materials', () => {
    const { unmount } = render(<RecurringForm {...base({ id: 'rc-settings', data: { edit: 'false' }, note: false, confirm: false, fields: [
      { kind: 'grid', fields: [
        { kind: 'input', name: 'interval', label: '间隔几个单位', type: 'number', value: '1', required: true, min: 1, max: 365, step: 1 },
        { kind: 'select', name: 'cadence', label: '重复单位', selected: 'monthly', options: [{ value: 'weekly', label: '按周重复' }, { value: 'monthly', label: '按月重复' }] },
      ] },
    ] })} />);
    const interval = screen.getByLabelText('间隔几个单位') as HTMLInputElement;
    expect([interval.value, interval.min, interval.max, interval.required]).toEqual(['1', '1', '365', true]);
    expect((screen.getByLabelText('重复单位') as HTMLSelectElement).value).toBe('monthly');
    expect(document.querySelector('form#rc-settings')!.getAttribute('data-edit')).toBe('false');
    expect(document.querySelector('textarea[name="note"]')).toBeNull();
    unmount();
    render(<RecurringForm {...base({ fields: [
      { kind: 'subject', placeholder: '请选择办理对象', options: [{ value: 's1', label: '笔记本 · A-1' }] },
      { kind: 'materials', materials: [{ key: 'note', label: '说明', kind: 'text', required: false }, { key: 'scan', label: '原件', kind: 'file', required: true }] },
    ] })} />);
    expect((screen.getByLabelText('办理对象') as HTMLSelectElement).required).toBe(true);
    expect(document.querySelector('textarea[name="m-note"]')).toBeTruthy();
    expect(screen.getByText('原件：建立记录后上传原件。')).toBeTruthy();
    expect(document.querySelector('input[name="synthetic"]')).toBeTruthy();
  });
});
