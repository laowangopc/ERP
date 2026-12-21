import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { ReminderDetail, ReminderForm, Reminders, type RemindersProps } from './Reminders';

afterEach(cleanup);

const list = (over: Partial<RemindersProps> = {}): RemindersProps => ({
  domain: 'admin', domains: [{ value: 'finance', label: '财务' }, { value: 'admin', label: '行政' }],
  filter: 'open', filters: [{ value: 'all', label: '全部记录' }, { value: 'open', label: '待跟进' }],
  caseOnly: false, warning: false, title: '行政办理提醒', unread: 1, description: '服务运行时每 30 秒检查。',
  rows: [{ id: 'r1', title: '核对到货 <b>', unread: true, caseTitle: '采购笔记本', status: '待跟进', level: '已逾期', due: '2026-12-01', trigger: '已逾期', snoozed: null, urgent: true }],
  ...over,
});

describe('Reminders', () => {
  it('lists reminders with the selects and detail buttons the host listens to', () => {
    render(<Reminders {...list()} />);
    expect((document.querySelector('#rem-domain') as HTMLSelectElement).value).toBe('admin');
    expect((document.querySelector('#rem-filter') as HTMLSelectElement).value).toBe('open');
    expect(screen.getByText('行政办理提醒').tagName).toBe('H2');
    expect(screen.getByText('1 条未读')).toBeTruthy();
    expect(screen.getByText('核对到货 <b>', { exact: false })).toBeTruthy();
    expect(document.querySelector('article')!.className).toBe('record rem-record rem-urgent');
    expect(screen.getByText('触发：已逾期')).toBeTruthy();
    expect(document.querySelector<HTMLButtonElement>('[data-rem="detail"]')!.dataset.id).toBe('r1');
    expect(document.querySelector('[data-rem="all-cases"]')).toBeNull();
  });

  it('shows the case filter note, the worker warning and the empty state', () => {
    render(<Reminders {...list({ caseOnly: true, warning: true, rows: [] })} />);
    expect(document.querySelector('[data-rem="all-cases"]')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toContain('自动检查暂未就绪');
    expect(screen.getByText('当前没有这类提醒')).toBeTruthy();
  });
});

describe('ReminderDetail and ReminderForm', () => {
  it('lays out the reminder, its actions and history', () => {
    render(<ReminderDetail eyebrow="行政 · 待跟进" caseTitle="采购笔记本" due="2026-12-01" snoozed="2026-12-05" reason="这次提醒是因为：已逾期。下一步：核对到货。"
      actions={[{ label: '打开办理记录', rem: 'source', primary: true }, { label: '稍后提醒', rem: 'snooze' }]} history={[]} />);
    expect(screen.getByText(/再次提醒：2026-12-05/)).toBeTruthy();
    expect(screen.getByText(/这次提醒是因为/).className).toBe('note-block');
    expect(document.querySelector('[data-rem="source"]')!.className).toBe('primary');
    expect(screen.getByText('尚无跟进记录。')).toBeTruthy();
  });

  it('keeps the form id, action and field names; snooze asks for a date', () => {
    render(<ReminderForm action="snooze" lead="采购笔记本 · 核对到货" snooze submit="稍后提醒" />);
    const form = document.querySelector('form#rem-action') as HTMLFormElement;
    expect(form.dataset.action).toBe('snooze');
    expect((form.elements.namedItem('until') as HTMLInputElement).type).toBe('date');
    expect(form.querySelector('textarea[name="note"]')).toBeTruthy();
  });
});
