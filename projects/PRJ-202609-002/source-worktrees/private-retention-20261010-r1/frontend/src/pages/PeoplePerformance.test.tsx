import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeoplePerformance } from './PeoplePerformance';

const cycleFields = { code: 'PERF-1', name: '2026 下半年', starts_on: '2026-07-01', ends_on: '2026-12-31', goal_due: '2026-07-15', self_due: '2026-12-20',
  manager_due: '2026-12-31', kpi_weight: 70, competency_weight: 30, achievement_cap: 150, max_scale: 5,
  competencies: [{ code: 'COLLAB', name: '协作与履职', weight: '100' }], bands: [{ grade: 'A', name: '优秀', minimum: '90' }] };
const goal = { id: 'g1', title: '交付项目', unit: '个', direction: 'higher', target: '4', weight: '100', due_on: '2026-12-31', baseline: null };
const oldGoal = { id: 'g0', title: '旧目标', unit: '次', direction: 'higher', target: '1', weight: '50', due_on: '2026-12-31' };
const record = { id: 'c1', version: 6, data: { status: 'draft', round: 1, employee_id: 'e1', cycle_id: 'y1', manager_actor: 'm', final_actor: 'f',
  assignment: { manager: { display_name: '主管' }, final: { display_name: '核准人' } }, goals: [goal], goal_exclusions: [],
  self_review: null, manager_review: null, published: null,
  history: [{ at: '2026-07-02', action: 'plan_edit', previous_version: 5, previous: { status: 'draft', round: 1, goals: [oldGoal, goal], published: null } }] } };
const detail = { record, employee: { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } }, cycle: { fields: cycleFields },
  actions: ['plan_edit', 'self_review'], mode: 'self', check: { basis: { goals: [] }, kpi: null, problems: [] },
  originals: [{ id: 'o1', filename: '项目验收.pdf', employee_visible: true }] };

function mockApi(access = { mode: 'self', actions: ['plan_edit', 'self_review'] }) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"c1"}'); }
    if (url.includes('/performance/profile')) return new Response(JSON.stringify({ operator: false, roles: [], mode: 'synthetic', employee: null }));
    if (url.endsWith('/cases/c1/access')) return new Response(JSON.stringify(access));
    if (url.includes('/cases/c1/checkins') || url.includes('/cases/c1/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.endsWith('/cases/c1')) return new Response(JSON.stringify(detail));
    return new Response('{"items":[]}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => 'new-goal-id' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('PeoplePerformance', () => {
  it('removes an original goal as an exclusion with a reason, and restores another from history', async () => {
    const posts = mockApi();
    render(<PeoplePerformance openId="c1" />);
    fireEvent.click(await screen.findByRole('button', { name: '填写目标方案' }));
    const form = screen.getByRole('form', { name: '填写目标方案' });
    fireEvent.click(within(form).getByRole('button', { name: '移出本轮目标' }));
    fireEvent.change(within(form).getByLabelText('排除原因'), { target: { value: '项目取消' } });
    fireEvent.click(within(form).getByRole('button', { name: '增加目标' }));
    fireEvent.change(within(form).getByLabelText('目标名称'), { target: { value: '新目标' } });
    fireEvent.change(within(form).getByLabelText('计量单位'), { target: { value: '份' } });
    fireEvent.change(within(form).getByLabelText('目标值'), { target: { value: '2' } });
    fireEvent.change(within(form).getByLabelText('本目标权重（%）'), { target: { value: '100' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '调整目标' } });
    fireEvent.click(within(form).getByLabelText('已对照原目标和依据核对，保留原结果及历史'));
    fireEvent.click(within(form).getByRole('button', { name: '确认填写目标方案' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/performance/cases/c1/actions/plan_edit');
    expect(posts[0].body).toMatchObject({ version: 6, fields: {
      goals: [{ id: 'new-goal-id', title: '新目标', unit: '份', target: '2', weight: '100', baseline: null, due_on: '2026-12-31' }],
      exclusions: [{ goal_id: 'g1', reason: '项目取消' }] } });
  });

  it('sends ratings per competency with the chosen originals', async () => {
    const posts = mockApi();
    render(<PeoplePerformance openId="c1" />);
    fireEvent.click(await screen.findByRole('button', { name: '本人提交自评' }));
    const form = screen.getByRole('form', { name: '本人提交自评' });
    fireEvent.change(within(form).getByLabelText('分数'), { target: { value: '4.5' } });
    fireEvent.change(within(form).getByLabelText('该项评价依据'), { target: { value: '按期交付' } });
    for (const label of ['优势', '改进事项', '发展计划', '评价说明']) fireEvent.change(within(form).getByLabelText(label), { target: { value: label + '内容' } });
    fireEvent.click(within(form).getByLabelText('项目验收.pdf · 本人可见'));
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '自评' } });
    fireEvent.click(within(form).getByLabelText('已对照原目标和依据核对，保留原结果及历史'));
    fireEvent.click(within(form).getByRole('button', { name: '确认本人提交自评' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { ratings: [{ code: 'COLLAB', score: '4.5', comment: '按期交付' }], strengths: '优势内容', original_ids: ['o1'] } });
  });

  it('closes the case when the viewer loses an action', async () => {
    mockApi({ mode: 'self', actions: ['self_review'] });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<PeoplePerformance openId="c1" />);
    expect(await screen.findByRole('button', { name: '填写目标方案' })).toBeTruthy();
    await act(async () => { vi.advanceTimersByTime(15000); });
    expect(await screen.findByText('绩效岗位、负责人或员工关联已有变化，请重新打开当前可见的资料。')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '填写目标方案' })).toBeNull();
  });
});
