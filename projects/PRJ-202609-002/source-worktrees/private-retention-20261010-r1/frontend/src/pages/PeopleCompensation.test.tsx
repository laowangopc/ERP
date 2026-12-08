import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleCompensation, parseGradeFactors } from './PeopleCompensation';

const components = [{ code: 'BASE', name: '基本工资', category: 'earning', basis: 'fixed', tax_treatment: 'taxable_earning', unit: '月' },
  { code: 'OT', name: '加班', category: 'earning', basis: 'quantity_rate', tax_treatment: 'taxable_earning', unit: '小时' }];
const structure = { id: 's1', version: 3, approved_version: 2, data: { status: 'approved', approved: { version: 2 }, fields: { code: 'GZ-1', name: '标准结构', components }, history: [] } };
const plan = { id: 'a1', version: 4, approved_version: 4, data: { status: 'approved', fields: { code: 'FA-1', name: '张研发方案', starts_on: '2026-01-01', ends_on: '2026-12-31' },
  basis: { structure: { approved: { fields: { components } } } }, history: [] } };
const tax = { id: 't1', version: 1, approved_version: 1, data: { status: 'approved', fields: { code: 'SL-1', name: '2026 累计预扣', method: 'resident_wage_cumulative' }, history: [] } };
const calc = { id: 'c1', version: 2, data: { status: 'draft', fields: { code: 'CS-1', name: '9 月测算', period: '2026-09', employee_id: 'e1' }, history: [] } };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"n1"}'); }
    if (url.includes('/compensation/profile')) return new Response(JSON.stringify({ operator: true, reviewer: false, roles: [], mode: 'synthetic', employee: null }));
    if (url.includes('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.endsWith('/compensation/structure/s1')) return new Response(JSON.stringify({ record: structure, actions: [], mode: 'management', check: {}, originals: [] }));
    if (url.endsWith('/compensation/assignment/a1')) return new Response(JSON.stringify({ record: plan, actions: [], mode: 'management', check: {}, originals: [] }));
    if (url.endsWith('/compensation/calculation/c1')) return new Response(JSON.stringify({ record: calc, actions: ['calculate'], mode: 'management', check: {}, originals: [{ id: 'o1', filename: '9月考勤汇总.pdf' }] }));
    if (url.includes('/compensation/structure?')) return new Response(JSON.stringify({ items: [structure] }));
    if (url.includes('/compensation/assignment?')) return new Response(JSON.stringify({ items: [plan] }));
    if (url.includes('/compensation/tax_rule?')) return new Response(JSON.stringify({ items: [tax] }));
    if (url.includes('/compensation/calculation?')) return new Response(JSON.stringify({ items: [calc] }));
    if (url.includes('/compensation/employees')) return new Response(JSON.stringify({ items: [{ id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } }] }));
    if (url.includes('/performance-options')) return new Response(JSON.stringify({ items: [] }));
    return new Response('{"items":[]}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对' } });
  fireEvent.click(within(form).getByLabelText('已核对本次生效日期、金额、适用口径和依据，保留原方案及报告'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('PeopleCompensation', () => {
  it('parses grade factors and refuses malformed pairs', () => {
    expect(parseGradeFactors('A=1；B=0.8\nC=0.5')).toEqual([{ grade: 'A', factor: '1' }, { grade: 'B', factor: '0.8' }, { grade: 'C', factor: '0.5' }]);
    expect(() => parseGradeFactors('A=1；B')).toThrow('等级系数请按 A=1；B=0.8 的形式逐项填写。');
  });

  it('needs the chosen structure loaded before saving a salary plan, then sends its approved version and amounts', async () => {
    const posts = mockApi();
    render(<PeopleCompensation open={{ kind: 'assignment' }} />);
    fireEvent.click(await screen.findByRole('button', { name: '新建员工薪资方案' }));
    const form = screen.getByRole('form', { name: '填写员工薪资方案' });
    fireEvent.change(within(form).getByLabelText('编号'), { target: { value: 'FA-9' } });
    fireEvent.change(within(form).getByLabelText('名称'), { target: { value: '新方案' } });
    fireEvent.click(within(form).getByRole('button', { name: '查询员工' }));
    await within(form).findByRole('option', { name: 'TEST-E001 · 测试张研发' });
    fireEvent.change(within(form).getByLabelText('员工'), { target: { value: 'e1' } });
    fireEvent.click(within(form).getByRole('button', { name: '查询核准工资结构' }));
    await within(form).findByRole('option', { name: /GZ-1 · 标准结构/ });
    fireEvent.change(within(form).getByLabelText('采用工资结构'), { target: { value: 's1' } });
    finish(form, '填写员工薪资方案');
    expect(await within(form).findByText('请选择当前核准工资结构，并读取核对对应金额项目。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '按所选结构填写金额' }));
    fireEvent.change(await within(form).findByLabelText('基本工资 · 月 金额或单价'), { target: { value: '9000' } });
    fireEvent.change(within(form).getByLabelText('加班 · 小时 金额或单价'), { target: { value: '60' } });
    fireEvent.click(within(form).getByRole('button', { name: '确认填写员工薪资方案' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 0, fields: { code: 'FA-9', employee_id: 'e1', structure_id: 's1', structure_version: 2,
      values: [{ component_code: 'BASE', unit_amount: '9000' }, { component_code: 'OT', unit_amount: '60' }] } });
  });

  it('calculates with a manual certificate, segment quantities and the chosen tax rule', async () => {
    const posts = mockApi();
    render(<PeopleCompensation open={{ kind: 'calculation', id: 'c1' }} />);
    fireEvent.click(await screen.findByRole('button', { name: '填写并保存测算' }));
    const form = screen.getByRole('form', { name: '填写本月薪资测算' });
    fireEvent.change(within(form).getByLabelText('预计实际收入日期（不代替到账登记）'), { target: { value: '2026-10-10' } });
    fireEvent.change(within(form).getByLabelText('本员工该日收入顺序'), { target: { value: '1' } });
    await within(form).findByRole('option', { name: 'FA-1 · 2026-01-01 至 2026-12-31' });
    fireEvent.change(within(form).getByLabelText('本段员工方案'), { target: { value: 'a1' } });
    fireEvent.click(within(form).getByRole('button', { name: '读取本段计量项目' }));
    fireEvent.change(await within(form).findByLabelText('加班 数量（小时）'), { target: { value: '12' } });
    fireEvent.change(within(form).getByLabelText('本段开始日期'), { target: { value: '2026-09-01' } });
    fireEvent.change(within(form).getByLabelText('本段结束日期'), { target: { value: '2026-09-30' } });
    fireEvent.change(within(form).getByLabelText('月薪项目本段折算系数'), { target: { value: '1' } });
    fireEvent.change(within(form).getByLabelText('折算和数量依据'), { target: { value: '考勤汇总第 2 页' } });
    fireEvent.change(within(form).getByLabelText('预计实际日期适用税规则'), { target: { value: 't1' } });
    // Ledger mode first: three prior-total fields are read-only (filled from the ledger), then switch to a manual certificate.
    expect((within(form).getByLabelText('本年前期本单位累计收入（元）') as HTMLInputElement).readOnly).toBe(true);
    fireEvent.change(within(form).getByLabelText('本次工资及税务核对依据'), { target: { value: 'o1' } });
    fireEvent.change(within(form).getByLabelText('本次核对口径及原件定位'), { target: { value: '按考勤汇总' } });
    fireEvent.change(within(form).getByLabelText('前期累计来源'), { target: { value: 'manual_certificate' } });
    for (const label of ['本年前期本单位累计收入（元）', '本年前期累计免税收入（元）', '截至本月累计减除费用（元）', '截至本月累计专项扣除（元）',
      '截至本月累计专项附加扣除（元）', '截至本月累计其他扣除（元）', '截至本月累计减免税额（元）', '本年前期已预扣预缴税额（元）']) {
      fireEvent.change(within(form).getByLabelText(label), { target: { value: '0' } });
    }
    finish(form, '填写本月薪资测算');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/compensation/calculation/c1/actions/calculate');
    expect(posts[0].body).toMatchObject({ version: 2, fields: {
      segments: [{ assignment_id: 'a1', approved_version: 4, starts_on: '2026-09-01', ends_on: '2026-09-30', fixed_factor: '1', quantities: [{ component_code: 'OT', value: '12' }], performance_id: null }],
      income_event: { on: '2026-10-10', sequence: 1 }, prior_basis: 'manual_certificate', receipt_basis: null, tax_rule_id: 't1', tax_rule_version: 1,
      certificate: { prior_income: '0', prior_withheld: '0' }, manual_withholding: null, basis_original_id: 'o1' } });
  });
});
