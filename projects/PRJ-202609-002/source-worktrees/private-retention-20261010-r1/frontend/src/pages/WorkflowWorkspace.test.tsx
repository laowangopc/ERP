import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { WorkflowWorkspace, nextMessage, type WorkflowCase, type WorkflowMetrics, type WorkflowWorkspaceProps } from './WorkflowWorkspace';

const row = (id: string, over: Partial<WorkflowCase['data']> = {}, extra: Partial<WorkflowCase> = {}): WorkflowCase => ({
  id,
  data: { title: '办理 ' + id, status: 'active', template_revision: 2, definition: { name: '采购流程', steps: [{ key: 'a', title: '核对需求' }, { key: 'b', title: '核对订单' }] }, steps: { a: { status: 'pending' }, b: { status: 'pending' } }, ...over },
  progress: { handled: 0, total: 2 },
  ready_steps: ['a'],
  missing_materials: [],
  ...extra,
});

// Stands in for the host's WorkflowUI.recordDate (tested with the classic module).
const recordDate = (value: unknown) => (typeof value === 'string' ? 'DAY ' + value.slice(0, 10) : '时间待核对');
const base: WorkflowWorkspaceProps = { domain: 'admin', tab: 'cases', filter: 'all', cases: [], templates: [], templateReviews: [], catalog: [], metrics: null, recordDate };

const insight = (id: string, hoursValue: unknown) => ({ case_id: id, title: '合成记录 ' + id, template_name: '流程 <img onerror=bad()>', template_revision: 1, status: 'completed', elapsed_calendar_hours: hoursValue, exception_flags: hoursValue === null ? ['办理时间需核对'] : [], return_events: 0, manual_corrections: 0, open_feedback: 0 });
const metrics = (over: Partial<WorkflowMetrics> = {}): WorkflowMetrics => ({
  active: 1, paused: 0, completed: 2, overdue_steps: 0, activity: { return_events: 0, manual_corrections: 0 }, feedback_counts: { open: 1 },
  duration: { average_completed_calendar_hours: 4, completed_duration_samples: 1, unavailable_completed_cases: 1, unavailable_cases: 1 },
  by_template: [{ template_name: '流程 <img onerror=bad()>', template_revision: 1, case_count: 2, completed: 2, return_events: 0, manual_corrections: 0, open_feedback: 0, average_completed_calendar_hours: 4, completed_duration_samples: 1, unavailable_completed_cases: 1 }],
  case_insights: [insight('good-case', 4), insight('bad-case', null)],
  feedback: [{ id: 'fb1', data: { template_name: '采购流程', template_revision: 1, status: 'open', note: '步骤太多', case_id: 'good-case', created_at: '2026-03-01T20:00:00Z' } }],
  ...over,
});

const wf = (container: HTMLElement, action: string) => [...container.querySelectorAll<HTMLButtonElement>(`button[data-wf="${action}"]`)];

describe('WorkflowWorkspace', () => {
  it('renders the domain switch and tabs with the host contract', () => {
    const { container } = render(<WorkflowWorkspace {...base} domain="legal" />);
    expect((container.querySelector('#wf-domain') as HTMLSelectElement).value).toBe('legal');
    const tabs = [...container.querySelectorAll<HTMLButtonElement>('.wf-controls button[data-wf="tab"]')];
    expect(tabs.map((b) => [b.dataset.value, b.getAttribute('aria-pressed')])).toEqual([['cases', 'true'], ['templates', 'false'], ['review', 'false']]);
    expect(screen.getByText('法务办理记录')).toBeTruthy();
    expect(container.textContent).toContain('合同审查、文稿签署与合同履约分别核对');
  });

  it('filters cases, keeps stale ones under 办理中 and labels them for re-check', () => {
    const cases = [
      row('one'),
      row('done', { status: 'completed' }, { business_check: { stale_steps: ['a'] } }),
      row('closed', { status: 'completed' }),
      row('paused', { status: 'paused' }),
    ];
    const { container } = render(<WorkflowWorkspace {...base} cases={cases} filter="active" />);
    expect((container.querySelector('#wf-filter') as HTMLSelectElement).value).toBe('active');
    expect(wf(container, 'case').map((b) => b.dataset.value)).toEqual(['one', 'done']);
    expect(container.textContent).toContain('业务结果待重核');
    expect(container.textContent).toContain('原业务结果已变化，请重新打开并退回相关步骤核对。');
    expect(container.textContent).toContain('下一步：核对需求');
    expect(container.textContent).toContain('已处理 0 / 2 步');
  });

  it('shows the empty state with a link to templates', () => {
    const { container } = render(<WorkflowWorkspace {...base} filter="paused" />);
    expect(container.textContent).toContain('这里还没有已暂停记录');
    expect(wf(container, 'tab').at(-1)?.dataset.value).toBe('templates');
  });

  it('lists templates with review dates and offers drafts only for missing catalog items', () => {
    const templates = [{ id: 't1', data: { status: 'active', revision: 3, definition: { code: 'B-10-LINKED', name: '采购全过程', steps: [1, 2, 3] } } }];
    const catalog = [
      { domain: 'admin', definition: { code: 'B-10-LINKED', name: '采购全过程', purpose: '核对采购' } },
      { domain: 'admin', definition: { code: 'B-13-LINKED', name: '会议全过程', purpose: '核对会议' } },
      { domain: 'legal', definition: { code: 'L-1', name: '法务参考', purpose: '不显示' } },
    ];
    const { container } = render(<WorkflowWorkspace {...base} tab="templates" templates={templates} catalog={catalog}
      templateReviews={[{ template_id: 't1', state: 'overdue', review_due: '2026-01-01', responsible: '王' }]} />);
    expect(container.textContent).toContain('B-10-LINKED · 第 3 版');
    expect(container.textContent).toContain('3 个步骤');
    expect(container.querySelector('.danger')?.textContent).toBe('已逾期复核 · 2026-01-01 · 责任人：王');
    expect(wf(container, 'template')[0].dataset.value).toBe('t1');
    expect(wf(container, 'catalog').map((b) => b.dataset.value)).toEqual(['B-13-LINKED']);
    expect(container.textContent).toContain('已建立模板');
    expect(container.textContent).not.toContain('法务参考');
    expect(wf(container, 'custom')).toHaveLength(1);
  });

  it('shows the review with unavailable times kept apart and content escaped', () => {
    const { container } = render(<WorkflowWorkspace {...base} tab="review" metrics={metrics()} />);
    expect(container.textContent).toContain('行政流程概况');
    expect(container.textContent).toContain('平均历时 4.0 小时');
    expect(container.textContent).toContain('平均值按 1 次结案记录计算，另有 1 次时间待核对。');
    expect(container.textContent).toContain('历时暂不可计算');
    expect(container.textContent).toContain('部分办理记录的时间不完整或先后不一致');
    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toContain('流程 <img onerror=bad()>');
    expect(wf(container, 'case').map((b) => b.dataset.value)).toEqual(['good-case', 'bad-case', 'good-case']);
    expect(wf(container, 'feedback-manage')[0].dataset.value).toBe('fb1');
    expect(container.textContent).toContain('来源办理：合成记录 good-case · DAY 2026-03-01');
    expect(container.textContent).not.toMatch(/NaN|Infinity|undefined/);
  });

  it('distinguishes no completed cases, real zero hours and invalid values', () => {
    const empty = metrics({ completed: 0, by_template: [], case_insights: [], feedback: [], duration: { average_completed_calendar_hours: null, completed_duration_samples: 0, unavailable_completed_cases: 0, unavailable_cases: 0 } });
    const { container, rerender } = render(<WorkflowWorkspace {...base} tab="review" metrics={empty} />);
    expect(container.textContent).toContain('暂无已结案数据');
    expect(container.textContent).not.toContain('部分办理记录');
    expect(container.textContent).toContain('还没有可复盘的办理记录。');
    rerender(<WorkflowWorkspace {...base} tab="review" metrics={metrics({ duration: { average_completed_calendar_hours: 0, completed_duration_samples: 2, unavailable_completed_cases: 0, unavailable_cases: 0 }, case_insights: [insight('z', 0)] })} />);
    expect(container.textContent).toContain('0.0 小时');
    expect(container.textContent).not.toContain('历时暂不可计算');
    for (const bad of [-1, 'bad-time', Infinity, undefined]) {
      rerender(<WorkflowWorkspace {...base} tab="review" metrics={metrics({ duration: { average_completed_calendar_hours: bad }, case_insights: [insight('x', bad)] })} />);
      expect(container.textContent).toContain('历时暂不可计算');
      expect(container.textContent).not.toMatch(/NaN|Infinity|-1\.0 小时|undefined/);
    }
  });

  it('reads older metrics without sample counts', () => {
    const legacy = metrics({ duration: { average_completed_calendar_hours: 4 }, by_template: [{ ...metrics().by_template[0], completed_duration_samples: undefined, unavailable_completed_cases: undefined }], case_insights: [insight('good-case', 4)] });
    const { container } = render(<WorkflowWorkspace {...base} tab="review" metrics={legacy} />);
    expect(container.textContent).toContain('4.0 小时');
    expect(container.textContent).not.toContain('平均值按');
    expect(container.textContent).not.toContain('部分办理记录');
    expect(container.textContent).not.toContain('undefined');
  });

  it('asks to refresh when the review has not been read', () => {
    const { container } = render(<WorkflowWorkspace {...base} tab="review" />);
    expect(container.textContent).toContain('复盘数据尚未读取，请刷新后重试。');
    expect(wf(container, 'tab').find((b) => b.getAttribute('aria-pressed') === 'true')?.dataset.value).toBe('review');
  });
});

describe('workflow list helpers', () => {
  it('explains the next step in order of importance', () => {
    expect(nextMessage(row('p', {}, { policy_check: { problems: ['制度已更新'] } }))).toBe('制度已更新');
    expect(nextMessage(row('c', { status: 'cancelled' }))).toBe('本次办理已取消，记录保留。');
    expect(nextMessage(row('m', {}, { ready_steps: [], missing_materials: [{ label: '报价单' }, { label: '合同' }] }))).toBe('待补：报价单、合同');
    expect(nextMessage(row('b', {}, { ready_steps: [], applicability: { a: 'active' }, business_check: { stages: { a: { problems: ['先登记订单'] } } } }))).toBe('下一步：先登记订单');
    expect(nextMessage(row('h', {}, { ready_steps: [], progress: { handled: 2, total: 2 } }))).toBe('步骤已处理；请打开记录，核对材料、异常和结案条件。');
  });
});
