import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { OfficeFlowCase, OfficeFlowConversation, OfficeFlowForm, OfficeFlowSource, OfficeWorkflows, type OfficeFlowCaseProps } from './OfficeWorkflows';

afterEach(cleanup);
const of = (name: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-of="${name}"]`)];

describe('OfficeWorkflows list and source', () => {
  it('keeps the search form and source buttons the host listens to', () => {
    render(<OfficeWorkflows state="ready" kinds={[{ value: 'reimbursement', label: '报销' }, { value: 'purchase', label: '采购' }]} kind="purchase" query="BX"
      rows={[{ id: 's1', kind: 'purchase', label: 'CG-1 · 电脑', owner: '张三', amount: '9.00' }]} next="c2" />);
    const form = document.querySelector('form#office-flow-search') as HTMLFormElement;
    expect((form.elements.namedItem('kind') as HTMLSelectElement).value).toBe('purchase');
    expect((form.elements.namedItem('q') as HTMLInputElement).value).toBe('BX');
    expect(of('source')[0].dataset).toMatchObject({ kind: 'purchase', id: 's1' });
    expect(of('next')[0].dataset.cursor).toBe('c2');
  });

  it('offers creation only to managers and disables it without an active template', () => {
    const { rerender } = render(<OfficeFlowSource source="原单：电脑 · 9.00 元" cases={[]} next={null} create={{ title: '核对电脑', templates: [], testCheck: true }} templates={null} />);
    expect((document.querySelector('#office-flow-create button.primary') as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('请管理员先准备并启用核对模板。')).toBeTruthy();
    expect(screen.getByText('尚无账号范围内的核对流程。')).toBeTruthy();
    rerender(<OfficeFlowSource source="原单" cases={[{ id: 'f1', title: '核对', meta: '核对中 · 2026-12-20' }]} next={null} create={null}
      templates={[{ label: '报销核对 · 第 1 版 · 草稿', buttons: [{ label: '核对并启用', of: 'template', action: 'publish', id: 't1' }] }]} />);
    expect(document.querySelector('#office-flow-create')).toBeNull();
    expect(of('case')[0].dataset.id).toBe('f1');
    expect(of('template')[0].dataset).toMatchObject({ action: 'publish', id: 't1' });
  });
});

describe('OfficeFlowCase', () => {
  const props: OfficeFlowCaseProps = {
    summary: '核对中 · 已记录 0/1 步', recheck: true, actions: [{ label: '关联到当前工作项', of: 'link', disabled: true }],
    steps: [{ key: 's1', title: '核对发票', status: '待核对', due: '2026-12-30', checks: ['发票待核对'], result: null, history: ['已记录核对 · 旧 · 退回'],
      button: { label: '登记本步核对', of: 'action', action: 'complete_step', step: 's1' } }],
    history: [], scanner: '尚未扫描', reminders: [], conversations: { rows: [{ id: 'c1', text: '1 轮 · 2026-12-20' }], next: 'n2' },
    testCheck: false, reports: [{ meta: '2026-12-20 · 张三', files: { xlsx: '/a.xlsx', html: '/a.html', md: '/a.md', json: '/a.json' } }], reportsNext: null,
  };

  it('lays out steps, reminders, conversations and reports with host-owned controls', () => {
    render(<OfficeFlowCase {...props} />);
    expect(screen.getByText(/原单版本已变化/).className).toBe('note-block');
    expect(of('link')[0].disabled).toBe(true);
    expect(of('action')[0].dataset).toMatchObject({ action: 'complete_step', step: 's1' });
    expect(screen.getByText('旧确认与退回（1 次）')).toBeTruthy();
    expect(screen.getByText('尚无已生成提醒，请稍后刷新核对。')).toBeTruthy();
    expect(of('more-conversations')[0].dataset.cursor).toBe('n2');
    expect(screen.getByText('下载 Excel').getAttribute('href')).toBe('/a.xlsx');
    expect((document.querySelector('#office-flow-report input[name="reason"]') as HTMLInputElement).value).toBe('保存本次流程核对与处理轨迹');
    expect(document.querySelector('#office-flow-conversation-start')).toBeTruthy();
  });
});

describe('OfficeFlowConversation and OfficeFlowForm', () => {
  it('only lets the owner ask', () => {
    render(<OfficeFlowConversation boundary="只读取本流程。" mine={false} testCheck={false} turns={[]} />);
    expect(screen.getByText('此为其他账号的对话，只可查阅。请新建本人会话提问。')).toBeTruthy();
    expect(document.querySelector('#office-flow-conversation-turn')).toBeNull();
  });

  it('renders the requested fields with the confirm check', () => {
    render(<OfficeFlowForm id="office-flow-reminder" lead={null} confirm={false} primary={false} submit="保存提醒记录"
      fields={[{ kind: 'textarea', label: '跟进或调整说明', name: 'note', maxLength: 1000 }, { kind: 'input', label: '再次提醒日期', name: 'until', type: 'date', required: true }]} />);
    const form = document.querySelector('form#office-flow-reminder') as HTMLFormElement;
    expect((form.elements.namedItem('until') as HTMLInputElement).type).toBe('date');
    expect(form.querySelector('input[name="confirmed"]')).toBeNull();
  });
});
