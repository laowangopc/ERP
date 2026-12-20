import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { WorkflowEntry } from './WorkflowEntry';
import { WorkflowHandover, type WorkflowHandoverProps } from './WorkflowHandover';
import { WorkflowHistory, type HistoryCard, type WorkflowHistoryProps } from './WorkflowHistory';

afterEach(cleanup);

const card = (over: Partial<HistoryCard> = {}): HistoryCard => ({
  key: 'snap-1', title: '核对入职材料', meta: '张三 · 管理员', at: '2026/10/9 08:00:00', previous: null,
  note: '已核对身份证原件', summary: '查看办理前后资料与当时原件', facts: [], factsNote: null,
  sections: [{ heading: '办理前', rows: [['姓名', '张三'], ['岗位', '未登记']] }, { heading: '办理后', rows: [['姓名', '张三'], ['岗位', '出纳']] }],
  remarks: [], materials: [{ label: '入职日期', value: '2026-10-01' }],
  originalsHeading: '本次直接引用的原件',
  originals: [{ wf: 'people-history-original', caseId: 'c1', id: 'o1', filename: '身份证.pdf', label: '身份证.pdf' }],
  originalsEmpty: '这次确认未直接引用员工或流程原件。', ...over,
});
const history = (over: Partial<WorkflowHistoryProps> = {}): WorkflowHistoryProps => ({
  eyebrow: '已保存 1 次本人确认 · 流程办理中', lead: '这里保留当时办理的资料。', small: '不会改写旧确认。', missing: null,
  cards: [card()], footnote: '请只交给有权接收的人。',
  footer: [{ label: '下载当时确认材料', wf: 'people-history-archive', value: 'c1', primary: true }, { label: '返回办理记录', wf: 'back' }], ...over,
});

describe('WorkflowHistory', () => {
  it('lays out each saved record with before/after data and download buttons the host owns', () => {
    render(<WorkflowHistory {...history()} />);
    expect(screen.getByText('核对入职材料')).toBeTruthy();
    expect(screen.getByText('2026/10/9 08:00:00').tagName).toBe('TIME');
    expect(screen.getByText('出纳').tagName).toBe('DD');
    expect(screen.getByText('入职日期：').tagName).toBe('STRONG');
    const download = screen.getByText('下载 身份证.pdf') as HTMLButtonElement;
    expect(download.dataset).toMatchObject({ wf: 'people-history-original', case: 'c1', value: 'o1', filename: '身份证.pdf' });
    const archive = document.querySelector<HTMLButtonElement>('[data-wf="people-history-archive"]')!;
    expect(archive.className).toBe('primary');
    expect(archive.dataset.value).toBe('c1');
    expect(screen.queryByText('这次确认未直接引用员工或流程原件。')).toBeNull();
  });

  it('says when no original was referenced, marks superseded records and shows missing retention', () => {
    render(<WorkflowHistory {...history({ missing: '1 次旧版本核对没有留存当时原件。', cards: [card({ originals: [], previous: '此前确认，之后已重新核对。' })] })} />);
    expect(screen.getByText('这次确认未直接引用员工或流程原件。')).toBeTruthy();
    expect(screen.getByText('此前确认，之后已重新核对。').className).toBe('small muted');
    expect(screen.getByText('1 次旧版本核对没有留存当时原件。').className).toBe('note-block');
  });

  it('renders lifecycle facts and an unheaded originals list', () => {
    render(<WorkflowHistory {...history({ cards: [card({ sections: [], materials: [], facts: ['前份合同截止：2026-12-31'], factsNote: '这是当时续签登记。', originalsHeading: null, originalsEmpty: null,
      originals: [{ wf: 'lifecycle-history-original', caseId: 'c1', id: 'o2', filename: '前份合同依据-1-a.txt', label: '前份合同依据 · 原件 1 · a.txt' }] })] })} />);
    expect(screen.getByText('前份合同截止：2026-12-31')).toBeTruthy();
    expect(screen.getByText('这是当时续签登记。').className).toBe('small');
    expect((screen.getByText('下载 前份合同依据 · 原件 1 · a.txt') as HTMLButtonElement).dataset.filename).toBe('前份合同依据-1-a.txt');
    expect(document.querySelector('h4')).toBeNull();
  });
});

describe('WorkflowEntry', () => {
  it('lists the cases to choose from with the host-owned open button', () => {
    render(<WorkflowEntry lead="同一会议可能有多个办理记录。" records={[{ key: 'c1', title: '会议核对', status: '会议结果待重核', button: { label: '打开核对流程', wf: 'case', value: 'c1' } }]} footer={[]} />);
    expect(screen.getByText('会议核对').className).toBe('record-title');
    expect((screen.getByText('打开核对流程') as HTMLButtonElement).dataset).toMatchObject({ wf: 'case', value: 'c1' });
    expect(document.querySelector('.form-footer')).toBeNull();
  });

  it('points to the reference template when no workflow is active', () => {
    render(<WorkflowEntry lead="先查看参考模板。" records={[]} footer={[{ label: '查看会议参考模板', wf: 'meeting-templates', primary: true }]} />);
    expect(document.querySelector('.form-footer [data-wf="meeting-templates"]')!.className).toBe('primary');
  });
});

describe('WorkflowHandover', () => {
  const handover = (over: Partial<WorkflowHandoverProps> = {}): WorkflowHandoverProps => ({
    eyebrow: '待接收 · 已交付 1 次', recipient: '代账公司', problems: ['月包缺少银行回单。'], link: { state: 'loading' },
    rounds: [{ number: 1, sent: '2026-10-05 · 李四 · 邮件', receive: '尚未登记', accept: '尚未登记', pkg: '2026-09.zip' }],
    roundsEmpty: '尚未交付。', issues: [], issuesEmpty: '没有登记退回问题。',
    history: [{ text: '登记交付：已发送', meta: '李四 · 2026-10-05' }], footer: [], ...over,
  });

  it('shows rounds, issues and history, and the finance link while it is checked', () => {
    render(<WorkflowHandover {...handover()} />);
    expect(document.querySelector('#handover-native-link')!.textContent).toBe('正在检查财务入口…');
    expect(screen.getByText('第 1 次交付')).toBeTruthy();
    expect(screen.getByText('交付：2026-10-05 · 李四 · 邮件')).toBeTruthy();
    expect(screen.getByText('没有登记退回问题。')).toBeTruthy();
    expect(screen.getByText('李四 · 2026-10-05').tagName).toBe('SMALL');
    expect(screen.getByText('月包缺少银行回单。').getAttribute('role')).toBe('status');
  });

  it('opens the finance page in a new tab once the entry is known, or explains why not', () => {
    const { rerender } = render(<WorkflowHandover {...handover({ link: { state: 'open', href: 'http://127.0.0.1:9000/handovers/h1' }, footer: [{ label: '返回流程并刷新', wf: 'return-finance', primary: true }] })} />);
    const link = screen.getByText('打开财务交接页 ↗') as HTMLAnchorElement;
    expect(link.getAttribute('href')).toBe('http://127.0.0.1:9000/handovers/h1');
    expect(link.target).toBe('_blank');
    expect(link.rel).toBe('noopener noreferrer');
    expect(document.querySelector('[data-wf="return-finance"]')).toBeTruthy();
    rerender(<WorkflowHandover {...handover({ link: { state: 'message', text: '财务入口未读取，请检查连接后重新打开交接记录。' }, rounds: [], issues: [{ question: '缺回单', status: '待补充答复', answers: ['已补 · 无原件'] }] })} />);
    expect(document.querySelector('#handover-native-link')!.textContent).toBe('财务入口未读取，请检查连接后重新打开交接记录。');
    expect(screen.getByText('尚未交付。')).toBeTruthy();
    expect(screen.getByText('已补 · 无原件')).toBeTruthy();
  });
});
