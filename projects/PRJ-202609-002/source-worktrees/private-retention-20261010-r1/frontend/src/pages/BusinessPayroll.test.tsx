import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BusinessPayroll } from './BusinessPayroll';

const operator = { mode: 'test', roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, roster_access: true };
const reviewer = { ...operator, roles: ['REVIEWER'], operator: false, reviewer: true };
const totals = { gross: '10000.00', deductions: '1500.00', net: '8500.00' };
const people = [{ id: 'p1', data: { code: 'TEST-E001', name: '测试张研发' } }, { id: 'p2', data: { code: 'TEST-E002', name: '测试李销售' } }];
const line = { label: '基本工资', category: 'earning', amount: '10000.00', original_id: 'o1', reference: '工资表第1行' };
const batch = (status: string, extra: Record<string, unknown> = {}) => ({
  record: { id: 'b1', version: 4, data: {
    code: 'TEST-PAY-1', period: '2026-11', status, employees: { p1: { included: true, lines: [line] } }, statements: {}, time_items: {}, attendance_inputs: {},
    history: [{ at: '2026-12-01', action: 'created', actor_identity: { display_name: '测试薪资' }, note: '新建' }],
  } },
  totals, amounts: [{ employee_id: 'p1', ...totals }], problems: ['测试李销售 尚未核对'], differences: [], can_prepare: true, can_reconcile: true, salary_slip_lock: false,
  releases: [], salary_slips: [], originals: [{ id: 'o1', filename: '工资表.pdf', reason: '月度工资表' }, { id: 'o2', filename: '结算表.pdf', reason: '独立结算' }],
  current_sources: {
    fingerprint: 'fp-1', employees: people, time_items: [{ record: { id: 't1', data: { code: 'TEST-HR-1' } }, usable: true }],
    roster_items: [{ plan_id: 'r1', kind: 'assignment', code: 'RP-1', version: 2, effective_starts_on: '2026-11-01', effective_ends_on: '2026-11-30', schedule: { name: '早班周' }, shift: { name: '早班' } }],
    attendance_items: [{ attendance_id: 'a1', code: 'TEST-E001 · 2026-11-03', approved_version: 1, metrics: { worked_minutes: 480 }, usable: true }],
  },
  ...extra,
});
const release = (status: string, created = 'oidc:prep') => ({
  record: { id: 'r1', version: 2, data: {
    code: 'TEST-REL-1', period: '2026-11', status, batch_id: 'b1', totals, withheld: '1000.00', expense_reduction: '300.00', other_deductions: '200.00',
    employer_contribution: '2000.00', other_original_id: 'o2', created_by: { username: created, display_name: '测试薪资' }, private_contributors: [], reason: '月度汇总',
    history: [{ at: '2026-12-02', action: 'submit', actor: { display_name: '测试薪资' }, reason: '提交', previous_version: 1,
      previous: { code: 'TEST-REL-1', period: '2026-11', status: 'draft', totals, withheld: '900.00', expense_reduction: '400.00', employer_contribution: '2000.00' } }],
  } },
  accounting: { data: { active: true, document_code: 'JZ-1', document_id: 'doc1' } },
});

function mockApi({ profile = operator, detail = batch('draft'), rel = release('pending'), options = [] as unknown[] } = {}) {
  const posts: { url: string; body: unknown; headers?: Record<string, string> }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: typeof init.body === 'string' ? JSON.parse(init.body) : null, headers: init.headers as Record<string, string> });
      return new Response(JSON.stringify({ id: url.includes('/releases') ? 'r1' : 'b1' }));
    }
    if (url.endsWith('/payroll/profile')) return new Response(JSON.stringify(profile));
    if (url.includes('/payroll/native?')) return new Response(JSON.stringify({ items: [{ id: 'b1', code: 'TEST-PAY-1', period: '2026-11', cutoff_on: '2026-11-30', status: 'draft' }], next: null }));
    if (url.includes('/payroll/releases?')) return new Response(JSON.stringify({ items: [rel.record] }));
    if (url.includes('/compensation-options')) return new Response(JSON.stringify({ batch_version: 4, source_fingerprint: 'fp-2', items: options }));
    if (url.endsWith('/native/b1/reports')) return new Response(JSON.stringify({ items: [{ id: 'rep1', at: '2026-12-03', source_version: 4 }] }));
    if (url.endsWith('/native/b1')) return new Response(JSON.stringify(detail));
    if (url.endsWith('/releases/r1')) return new Response(JSON.stringify(rel));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对后办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对本次来源、金额与办理内容'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('BusinessPayroll', () => {
  it('lists batches and summaries, creates a batch and opens it', async () => {
    const posts = mockApi();
    render(<BusinessPayroll />);
    expect(await screen.findByText('TEST-PAY-1')).toBeTruthy();
    expect(screen.getByText('TEST-REL-1')).toBeTruthy();
    expect(screen.getByText('8,500.00')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '新建工资准备批次' }));
    const form = screen.getByRole('form', { name: '新建工资准备批次' });
    expect((within(form).getByLabelText('工资批次编号') as HTMLInputElement).value).toMatch(/^TEST-PAY-/);
    finish(form, '新建工资准备批次');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/native', body: { version: 0 } });
    expect(Object.keys((posts[0].body as { fields: object }).fields)).toEqual(['code', 'period', 'cutoff_on', 'due']);
    expect(await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' })).toBeTruthy();
  });

  it('a draft batch: prepare, employee lines, time and attendance references, links out', async () => {
    const posts = mockApi();
    const links = { openRoster: vi.fn(), openAttendance: vi.fn(), openCompensation: vi.fn() };
    render(<BusinessPayroll openId="b1" links={links} />);
    const panel = await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' });
    expect(within(panel).getByText('测试李销售 尚未核对')).toBeTruthy();
    expect(await within(panel).findByRole('link', { name: 'Excel' })).toBeTruthy();
    fireEvent.click(within(panel).getByRole('button', { name: '保存工资准备' }));
    finish(screen.getByRole('form', { name: '保存工资准备' }), '保存工资准备');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/native/b1/actions/prepare', body: { version: 4, fields: { source_fingerprint: 'fp-1' } } });

    fireEvent.click(within(panel).getAllByRole('button', { name: '人工核对明细' })[0]);
    let form = screen.getByRole('form', { name: '核对员工收入与扣款' });
    expect((within(form).getByLabelText('项目名称') as HTMLInputElement).value).toBe('基本工资');
    fireEvent.click(within(form).getByRole('button', { name: '增加收入或扣款' }));
    const second = within(form).getByRole('group', { name: '收入或扣款明细 2' });
    fireEvent.change(within(second).getByLabelText('项目名称'), { target: { value: '社保个人' } });
    fireEvent.change(within(second).getByLabelText('类别'), { target: { value: 'deduction' } });
    fireEvent.change(within(second).getByLabelText('金额（元）'), { target: { value: '1500.00' } });
    fireEvent.change(within(second).getByLabelText('本项原件'), { target: { value: 'o1' } });
    fireEvent.change(within(second).getByLabelText('依据参考'), { target: { value: '社保明细' } });
    finish(form, '核对员工收入与扣款');
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1]).toMatchObject({ url: '/api/erp/office/payroll/native/b1/employees/p1', body: { fields: { included: true, source_fingerprint: 'fp-1' } } });
    expect((posts[1].body as { fields: { lines: unknown[] } }).fields.lines).toEqual([line, { label: '社保个人', category: 'deduction', amount: '1500.00', original_id: 'o1', reference: '社保明细' }]);

    fireEvent.click(within(panel).getAllByRole('button', { name: '人工核对明细' })[1]);
    form = screen.getByRole('form', { name: '核对员工收入与扣款' });
    fireEvent.change(within(form).getByLabelText('是否纳入本轮'), { target: { value: 'no' } });
    expect(within(form).queryByLabelText('项目名称')).toBeNull();
    finish(form, '核对员工收入与扣款');
    await waitFor(() => expect(posts.length).toBe(3));
    expect(posts[2].body).toMatchObject({ fields: { included: false, lines: [] } });

    fireEvent.click(within(panel).getAllByRole('button', { name: '核对参考方式' })[1]);
    form = screen.getByRole('form', { name: '核对日考勤参考方式' });
    fireEvent.change(within(form).getByLabelText('本轮参考方式'), { target: { value: 'yes' } });
    finish(form, '核对日考勤参考方式');
    await waitFor(() => expect(posts.length).toBe(4));
    expect(posts[3]).toMatchObject({ url: '/api/erp/office/payroll/native/b1/attendance-items/a1', body: { fields: { included: true } } });

    fireEvent.click(within(panel).getByRole('button', { name: '查看原计划' }));
    expect(links.openRoster).toHaveBeenCalledWith('assignment', 'r1');
    fireEvent.click(within(panel).getByRole('button', { name: '查看原日记录' }));
    expect(links.openAttendance).toHaveBeenCalledWith('a1');
  });

  it('adopting a calculation needs an approved option', async () => {
    let posts = mockApi();
    render(<BusinessPayroll openId="b1" />);
    let panel = await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '采用核准测算' }));
    expect(await within(panel).findByText(/本月暂无可采用的核准测算/)).toBeTruthy();
    cleanup();
    posts = mockApi({ options: [{ id: 'c1', code: 'CALC-1', name: '测试李销售', totals, approved_version: 3, approved_sha256: 'abc' }] });
    render(<BusinessPayroll openId="b1" />);
    panel = await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '采用核准测算' }));
    const form = await screen.findByRole('form', { name: '采用核准工资测算' });
    fireEvent.change(within(form).getByLabelText('选择已核准的本月测算'), { target: { value: 'c1' } });
    finish(form, '采用核准工资测算');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/native/b1/employees/p2/compensation/adopt',
      body: { fields: { calculation_id: 'c1', approved_version: 3, approved_sha256: 'abc', source_fingerprint: 'fp-2' } } });
  });

  it('a prepared batch: statement excludes evidence originals; archived: release and slip links', async () => {
    let posts = mockApi({ detail: batch('prepared') });
    render(<BusinessPayroll openId="b1" />);
    let panel = await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '核对独立结算表' }));
    const form = screen.getByRole('form', { name: '核对独立结算表' });
    const options = [...(within(form).getByLabelText('独立结算表原件') as HTMLSelectElement).options].map((o) => o.textContent);
    expect(options).toEqual(['请选择', '结算表.pdf']);
    cleanup();
    posts = mockApi({ detail: batch('archived') });
    const links = { openSlips: vi.fn(), openReceipts: vi.fn() };
    render(<BusinessPayroll openId="b1" links={links} />);
    panel = await screen.findByRole('region', { name: '工资资料 TEST-PAY-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '编制本员工工资条' }));
    expect(links.openSlips).toHaveBeenCalledWith({ batchId: 'b1', employeeId: 'p1' });
    fireEvent.click(within(panel).getByRole('button', { name: '编制财务汇总' }));
    const rf = screen.getByRole('form', { name: '编制财务汇总' });
    fireEvent.change(within(rf).getByLabelText('代扣待缴金额（元）'), { target: { value: '1000.00' } });
    fireEvent.change(within(rf).getByLabelText('减少费用的扣款（元）'), { target: { value: '300.00' } });
    fireEvent.change(within(rf).getByLabelText('其他扣款待结算（元）'), { target: { value: '200.00' } });
    finish(rf, '编制财务汇总');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/releases', body: { version: 0, fields: {
      batch_id: 'b1', batch_version: 4, withheld: '1000.00', expense_reduction: '300.00', other_deductions: '200.00', employer_contribution: '0.00',
      employer_original_id: null, other_original_id: null } } });
    expect(await screen.findByRole('region', { name: '工资财务汇总 TEST-REL-1' })).toBeTruthy();
  });

  it('a pending summary: a separate reviewer approves; the preparer only withdraws', async () => {
    let posts = mockApi({ profile: reviewer });
    const links = { openDocument: vi.fn() };
    render(<BusinessPayroll actor="oidc:boss" openReleaseId="r1" links={links} />);
    let panel = await screen.findByRole('region', { name: '工资财务汇总 TEST-REL-1' });
    expect(within(panel).getByText('其他扣款待结算')).toBeTruthy();
    fireEvent.click(within(panel).getByRole('button', { name: '查看费用凭证' }));
    expect(links.openDocument).toHaveBeenCalledWith('doc1');
    fireEvent.click(within(panel).getByRole('button', { name: '查看修改前内容' }));
    expect(within(panel).getByRole('region', { name: '修改前财务汇总' }).textContent).toContain('900.00');
    fireEvent.click(within(panel).getByRole('button', { name: '批准财务汇总' }));
    finish(screen.getByRole('form', { name: '批准财务汇总' }), '批准财务汇总');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/releases/r1/actions/approve', body: { version: 2, fields: {} } });
    cleanup();
    posts = mockApi({ profile: { ...operator, reviewer: true } });
    render(<BusinessPayroll actor="oidc:prep" openReleaseId="r1" />);
    panel = await screen.findByRole('region', { name: '工资财务汇总 TEST-REL-1' });
    expect(within(panel).getByRole('button', { name: '撤回审批' })).toBeTruthy();
    expect(within(panel).queryByRole('button', { name: '批准财务汇总' })).toBeNull();
  });

  it('editing a returned summary reloads the batch and keeps the values', async () => {
    const posts = mockApi({ detail: batch('archived'), rel: release('returned') });
    render(<BusinessPayroll actor="oidc:prep" openReleaseId="r1" />);
    const panel = await screen.findByRole('region', { name: '工资财务汇总 TEST-REL-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '修改汇总来源' }));
    const form = await screen.findByRole('form', { name: '修改财务汇总' });
    expect((within(form).getByLabelText('代扣待缴金额（元）') as HTMLInputElement).value).toBe('1000.00');
    expect((within(form).getByLabelText('其他扣款分类的原件依据') as HTMLSelectElement).value).toBe('o2');
    finish(form, '修改财务汇总');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/payroll/releases/r1/actions/edit', body: { version: 2, fields: { batch_version: 4, other_original_id: 'o2', withheld: '1000.00' } } });
  });
});
