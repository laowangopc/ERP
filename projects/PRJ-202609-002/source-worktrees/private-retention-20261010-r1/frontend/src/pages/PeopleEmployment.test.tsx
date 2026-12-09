import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { EmploymentDetail, factValue } from './PeopleEmployment';

const context = { id: 'ctx1', after: { role: '高级工程师', department: '研发部', location: '上海' }, effective_on: '2027-01-01', status: 'prepared',
  approval_reference: 'RZ-9', evidence_ids: ['o1'] };
const detail = (over: Record<string, unknown> = {}) => ({
  employee: { id: 'e1', version: 7, data: {
    code: 'TEST-E001', name: '测试张研发', status: 'active', role: '工程师', department: '研发部', location: '北京', start: '2026-01-01', probation_end: '2026-07-01',
    probation_status: 'pending', tasks: {},
    assignment_material_contexts: { ctx1: context },
    material_catalog: { approval_reference: 'CL-1', requirements: [{ key: 'm1', label: '学历证明', required: true, stages: ['onboarding'], when: {} }] },
    employment_history: [{ id: 'h1', kind: 'assignment', status: 'applied', effective_on: '2026-03-01', after: { role: '工程师', department: '研发部' } },
      { id: 'h2', kind: 'assignment', status: 'scheduled', effective_on: '2027-02-01', after: { role: '组长' } }],
    office_employment_history: [{ at: '2026-03-01', action: 'assignment', actor: { display_name: '测试经办' }, changes: { role: { before: '助理', after: '工程师' }, status: { before: 'onboarding', after: 'active' } } }],
  } },
  staff: true, actions: ['probation', 'assignment', 'upload', 'catalog', 'material', 'prepare-context', 'cancel-context', 'assignment-correction', 'assignment-cancel'],
  originals: [{ id: 'o1', filename: '任职批准.pdf', reason: '批准', office_employee_visible: false }],
  recruitment_source: { id: 'c1', version: 9, code: 'TEST-REC-1' },
  stage: 'record', context_id: null, can_waive: true,
  corrections: [{ id: 'h1', expected_event_id: 'h1', effective_on: '2026-03-01', after: { role: '工程师', department: '研发部' }, scope: 'current' }],
  assessment: { message: '在职资料按当前岗位核对。', items: [{ key: 'm1', label: '学历证明', required: true, status: 'missing' }] },
  checks: [{ key: 'materials', ready: false, message: '补齐学历证明' }],
  ...over,
});

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  const gets: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"e1"}'); }
    gets.push(url);
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.includes('/people/employment/e1')) return new Response(JSON.stringify(detail(url.includes('stage=assignment') ? { stage: 'assignment', context_id: 'ctx1' } : {})));
    return new Response('{}');
  }));
  return { posts, gets };
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按批准办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对本次员工、原件和办理依据'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};
const open = async () => screen.findByRole('region', { name: '员工办理 测试张研发' });

describe('EmploymentDetail', () => {
  it('formats recorded changes like the classic history', () => {
    expect(factValue('active', 'status')).toBe('在职');
    expect(factValue({ 合同: true, 门禁: false }, 'tasks')).toBe('合同：已核对；门禁：待核对');
    expect(factValue(null, 'end')).toBe('尚未登记');
  });

  it('shows checks, materials, history and links back to recruitment', async () => {
    mockApi();
    const openRecruitment = vi.fn();
    render(<EmploymentDetail id="e1" openRecruitment={openRecruitment} />);
    const region = await open();
    expect(within(region).getByText('补齐学历证明')).toBeTruthy();
    expect(within(region).getByText('待补充')).toBeTruthy();
    expect(within(region).getByText('岗位：助理 → 工程师；员工状态：入职办理 → 在职')).toBeTruthy();
    expect(within(region).getByText(/仅人事办理可见/)).toBeTruthy();
    fireEvent.click(within(region).getByRole('button', { name: 'TEST-REC-1' }));
    expect(openRecruitment).toHaveBeenCalledWith('c1');
  });

  it('re-reads materials for a chosen target placement', async () => {
    const { gets } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.change(within(region).getByLabelText('目标岗位核对'), { target: { value: 'ctx1' } });
    expect((within(region).getByLabelText('查看阶段') as HTMLSelectElement).value).toBe('assignment');
    fireEvent.click(within(region).getByRole('button', { name: '查看材料' }));
    await waitFor(() => expect(gets.some((u) => u.includes('stage=assignment') && u.includes('context_id=ctx1'))).toBe(true));
  });

  it('records an assignment from a prepared target and its originals', async () => {
    const { posts } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.click(within(region).getByRole('button', { name: '登记任职决定' }));
    const form = within(region).getByRole('form', { name: '登记任职决定' });
    fireEvent.change(within(form).getByLabelText('已核准的决定或批准依据编号'), { target: { value: 'X' } });
    finish(form, '登记任职决定');
    expect(await within(form).findByText('请先上传并选择本员工的实际批准依据原件。')).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('已准备的目标材料'), { target: { value: 'ctx1' } });
    expect((within(form).getByLabelText('目标岗位') as HTMLInputElement).value).toBe('高级工程师');
    expect((within(form).getByLabelText('任职批准.pdf') as HTMLInputElement).checked).toBe(true);
    fireEvent.click(within(form).getByRole('button', { name: '确认登记任职决定' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/employment/e1/actions/assignment', body: { version: 7, fields: {
      role: '高级工程师', location: '上海', effective_on: '2027-01-01', approval_reference: 'RZ-9', evidence_ids: ['o1'], material_context_id: 'ctx1' } } });
  });

  it('corrects the current assignment with its event and scope', async () => {
    const { posts } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.click(within(region).getByRole('button', { name: '核对并更正' }));
    const form = within(region).getByRole('form', { name: '更正任职记录' });
    expect(within(form).getByText('更正当前任职，保留原决定和历次更正。')).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('目标岗位'), { target: { value: '资深工程师' } });
    fireEvent.change(within(form).getByLabelText('已核准的决定或批准依据编号'), { target: { value: 'GZ-1' } });
    fireEvent.click(within(form).getByLabelText('任职批准.pdf'));
    finish(form, '更正任职记录');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { event_id: 'h1', expected_event_id: 'h1', scope: 'current', role: '资深工程师', material_context_id: null } });
  });

  it('extends probation with the extension fields only when chosen', async () => {
    const { posts } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.click(within(region).getByRole('button', { name: '登记试用期决定' }));
    const form = within(region).getByRole('form', { name: '登记试用期决定' });
    expect(within(form).queryByLabelText('新试用期结束日期')).toBeNull();
    fireEvent.change(within(form).getByLabelText('已核准的试用期决定'), { target: { value: 'extend' } });
    fireEvent.change(within(form).getByLabelText('新试用期结束日期'), { target: { value: '2026-10-01' } });
    fireEvent.change(within(form).getByLabelText('专业复核依据'), { target: { value: 'FW-1' } });
    fireEvent.change(within(form).getByLabelText('试用期评价（仅人事办理可见）'), { target: { value: '需继续观察' } });
    fireEvent.change(within(form).getByLabelText('已核准决定编号'), { target: { value: 'SY-1' } });
    fireEvent.click(within(form).getByLabelText('任职批准.pdf'));
    finish(form, '登记试用期决定');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { decision: 'extend', new_end: '2026-10-01', compliance_reference: 'FW-1', evaluation: '需继续观察', evidence_ids: ['o1'] } });
  });

  it('saves the material catalog with conditions, and an empty one only with an approved reason', async () => {
    const { posts } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.click(within(region).getByRole('button', { name: '保存材料清单' }));
    let form = within(region).getByRole('form', { name: '保存材料清单' });
    fireEvent.click(within(form).getByRole('button', { name: '添加材料' }));
    const row = within(form).getByRole('row', { name: '材料 2' });
    fireEvent.change(within(row).getByLabelText('材料名称'), { target: { value: '驾驶证' } });
    fireEvent.click(within(row).getByLabelText('任职变更'));
    fireEvent.change(within(row).getByLabelText('适用岗位'), { target: { value: ' 司机 ' } });
    finish(form, '保存材料清单');
    await waitFor(() => expect(posts.length).toBe(1));
    expect((posts[0].body as { fields: { requirements: unknown[] } }).fields.requirements).toMatchObject([
      { key: 'm1', label: '学历证明', stages: ['onboarding'], when: {} },
      { label: '驾驶证', required: true, stages: ['onboarding', 'assignment'], when: { role: '司机' } }]);
    fireEvent.click(await within(region).findByRole('button', { name: '保存材料清单' }));
    form = within(region).getByRole('form', { name: '保存材料清单' });
    fireEvent.click(within(within(form).getByRole('row', { name: '材料 1' })).getByRole('button', { name: '移除此项' }));
    finish(form, '保存材料清单');
    expect(await within(form).findByText('请添加实际需要的材料；已核准无需另收时，请勾选并填写完整批准说明。')).toBeTruthy();
    expect(posts.length).toBe(1);
  });

  it('handles a material item and simple actions with their fields', async () => {
    const { posts } = mockApi();
    render(<EmploymentDetail id="e1" />);
    const region = await open();
    fireEvent.click(within(region).getByRole('button', { name: '安排补收' }));
    let form = within(region).getByRole('form', { name: '核对员工材料' });
    fireEvent.change(within(form).getByLabelText('补收负责人'), { target: { value: '测试经办' } });
    finish(form, '核对员工材料');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { material_key: 'm1', action: 'followup', responsible: '测试经办', original_id: null, context_id: null } });
    fireEvent.click(await within(region).findByRole('button', { name: '撤销此计划' }));
    form = within(region).getByRole('form', { name: '撤销未生效任职计划' });
    finish(form, '撤销未生效任职计划');
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1]).toMatchObject({ url: '/api/erp/office/people/employment/e1/actions/assignment-cancel', body: { fields: { event_id: 'h2' } } });
  });
});
