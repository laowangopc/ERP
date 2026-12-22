import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { MeetingDetail, MeetingForm, MeetingPeople, Meetings, type MeetingDetailProps } from './Meetings';

afterEach(cleanup);
const meet = (action: string) => document.querySelector<HTMLButtonElement>(`button[data-meet-action="${action}"]`);
const detail: MeetingDetailProps = {
  eyebrow: '决议跟进中', title: '周会', next: '下一步', legacy: false, rows: [['会议编号', 'M1']],
  minutes: { heading: '会议纪要 · 第 1 版', revise: true, text: '纪要', meta: '本人', sources: [{ id: 'o1', filename: '纪要.txt' }] },
  revisions: [], decisions: [], attendees: null, actions: [], files: [], archive: false, history: [], workflow: [],
};

describe('Meetings pages', () => {
  it('lists meetings, or says there are none', () => {
    const { rerender } = render(<Meetings rows={[{ id: 'm1', title: '周会', status: '待确认纪要', tags: ['M1', '1 项决议'] }]} />);
    expect(document.querySelector('[data-meet-open="m1"]')).toBeTruthy();
    expect(meet('create')?.className).toBe('primary');
    rerender(<Meetings rows={[]} />);
    expect(screen.getByText(/还没有会议记录/)).toBeTruthy();
  });

  it('shows minutes, decisions, replies and files', () => {
    render(<MeetingDetail {...detail} archive workflow={[{ action: 'workflow', label: '查看相关会议流程' }]}
      attendees={{ count: '0/1 已回复', people: [{ title: '甲', status: '待回复', attention: true, button: { action: 'attendee-response', label: '登记回复', id: 'p1' } }] }}
      files={[{ id: 'o1', filename: '纪要.txt', error: false, meta: '本人' }, { id: 'o2', filename: '坏文件', error: true, meta: '' }]}
      decisions={[{ id: 'd1', title: '决议', meta: '负责人', criteria: '标准', progress: '先登记', attention: true, updates: [{ text: '进展', meta: '本人' }],
        accepted: { result: '完成', reference: 'R1', actor: '本人', sources: [] }, history: [], actions: [{ action: 'reopen', label: '重新打开', id: 'd1' }] }]} />);
    expect(meet('revise')).toBeTruthy();
    expect(meet('reopen')?.dataset.decisionId).toBe('d1');
    expect(meet('attendee-response')?.dataset.decisionId).toBe('p1');
    expect(meet('package')).toBeTruthy();
    // one link under the minutes, one in the file list; the broken file offers none
    expect([...document.querySelectorAll<HTMLElement>('[data-meet-action="original"]')].map(x => x.dataset.decisionId)).toEqual(['o1', 'o1']);
    expect(screen.getByText('待回复').className).toBe('small meeting-attention');
  });

  it('keeps old text meetings free of originals and roster', () => {
    const { rerender } = render(<MeetingDetail {...detail} legacy files={null} />);
    expect(screen.getByText(/旧文本会议/)).toBeTruthy();
    expect(screen.queryByText('本会议原件')).toBeNull();
    rerender(<MeetingDetail {...detail} attendees={{ count: '', people: null }} />);
    expect(meet('attendees')?.textContent).toBe('登记参会人');
  });

  it('restores typed values and chosen originals', () => {
    render(<MeetingForm form="meet-command" action="accept" decision="d1" confirm submit="确认保存" back="m1" parts={[
      { kind: 'text', text: '说明', className: 'note-block' }, { kind: 'area', area: { label: '验收结果', name: 'result', maxLength: 2000, value: '已完成' } },
      { kind: 'pick', legend: '原件', hint: '提示', empty: '无', upload: true, items: [{ id: 'o1', filename: 'a', checked: true }, { id: 'o2', filename: 'b', checked: false }] }]} />);
    const form = document.querySelector('form#meet-command') as HTMLFormElement;
    expect([form.dataset.action, form.dataset.decisionId]).toEqual(['accept', 'd1']);
    const data = new FormData(form);
    expect(data.get('result')).toBe('已完成');
    expect(data.getAll('originals')).toEqual(['o1']);
    expect(data.has('confirmed')).toBe(false);
    expect(meet('upload')?.closest('#meet-command')).toBe(form);
    expect(document.querySelector('[data-meet-open="m1"]')).toBeTruthy();
  });

  it('creates with a test check and returns to the list', () => {
    render(<MeetingForm form="meet-create" confirm={false} testCheck submit="保存会议" back={null}
      parts={[{ kind: 'grid', fields: [{ label: '会议编号', name: 'code', value: '' }], areas: [{ label: '会议议题', name: 'agenda', maxLength: 2000, span: true }] }]} />);
    const form = document.querySelector('form#meet-create') as HTMLFormElement;
    expect(form.elements.namedItem('synthetic')).toBeTruthy();
    expect(form.elements.namedItem('confirmed')).toBeNull();
    expect(meet('list')?.textContent).toBe('返回列表');
  });

  it('lists people with one button each', () => {
    render(<MeetingPeople lead="请先重开" people={[{ title: '决议', button: { action: 'reopen', label: '重新打开', id: 'd1' } }]} actions={[]} back="m1" />);
    expect(meet('reopen')?.dataset.decisionId).toBe('d1');
    expect(document.querySelector('[data-meet-open="m1"]')?.textContent).toBe('返回会议');
  });
});
