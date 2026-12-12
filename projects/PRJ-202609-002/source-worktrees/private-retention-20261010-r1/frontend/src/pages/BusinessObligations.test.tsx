import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { BusinessObligations } from './BusinessObligations';

const operator = { mode: 'test', username: 'oidc:prep', roles: ['OPERATOR'] };
const reviewer = { mode: 'test', username: 'oidc:rev', roles: ['REVIEWER'] };
const admin = { mode: 'test', username: 'oidc:admin', roles: ['ADMIN', 'OPERATOR'] };
const header = { id: 'ob1', version: 3, status: 'active', code: 'OBL-1', title: '测试服务费', party: '测试供应商', direction: 'payable', amount: '1000.00',
  booked_on: '2026-11-01', basis_kind: 'manual', owner: { display_name: '测试经办' } };
const detail = (status: string, extra: Record<string, unknown> = {}) => ({
  obligation: { id: 'ob1', version: 3, data: { status, facts: {
    code: 'OBL-1', title: '测试服务费', direction: 'payable', party: '测试供应商', amount: '1000.00', booked_on: '2026-11-01', basis_kind: 'manual',
    basis_reference: 'LOCAL-1', purpose: '年度服务', terms: [{ key: 't1', title: '首期', due: '2026-12-01', amount: '1000.00' }],
  }, history: [
    { action: 'confirm', occurred_on: '2026-11-02', actor: 'oidc:rev', actor_identity: { display_name: '测试审批' }, note: '确认' },
    { action: 'close', occurred_on: '2026-11-20', actor: 'oidc:prep', note: '结清', settlement_summary: { net: '1000.00', non_cash: '0.00' } },
  ] } },
  owner: { actor: 'oidc:prep' }, basis: { id: 'b', label: '本地原件 LOCAL-1', party: '', total: '', fingerprint: 'fp-basis' }, fingerprint: 'fp-check',
  net: '400.00', remaining: '600.00', non_cash: '0.00', refund_waived: '0.00', cash_remaining: '600.00', problems: ['首期尚未收付'],
  terms: [{ key: 't1', title: '首期', due: '2026-12-01', amount: '1000.00', net: '400.00', non_cash: '0.00', refund_waived: '0.00', remaining: '600.00' }],
  settlements: [{ id: 'al1', data: { reference: 'BANK-1', direction: 'payment', term_key: 't1', amount: '400.00', status: 'active' } }],
  accounting_documents: [{ document_code: 'JZ-9', kind: 'erp_obligation_posting', active: true, posting_date: '2026-11-05', document_id: 'doc9' }],
  noncash_documents: [], conclusion_documents: [], originals: [{ id: 'o1', filename: '合同.pdf', reason: '原件' }],
  ...extra,
});
const cash = [{ entry: { id: 'c1', version: 2, data: { facts: { reference: 'BANK-2', party: '测试供应商' } } }, available: '600.00', purchase_allocation_id: null }];

function mockApi({ profile = operator as typeof operator, one = detail('active') } = {}) {
  const posts: { url: string; body: unknown; headers?: Record<string, string> }[] = [];
  const gets: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: typeof init.body === 'string' ? JSON.parse(init.body) : null, headers: init.headers as Record<string, string> });
      return new Response(JSON.stringify({ id: 'ob1' }));
    }
    gets.push(url);
    if (url.endsWith('/obligations/profile')) return new Response(JSON.stringify(profile));
    if (url.includes('/obligations?')) return new Response(JSON.stringify({ items: [header], next: null }));
    if (url.includes('/obligations/legacy')) return new Response(JSON.stringify({ items: [{ id: 'old1', version: 5, code: 'OLD-1', title: '旧往来', party: '旧对方', direction: 'payable', amount: '50.00', basis_kind: 'manual' }] }));
    if (url.includes('/cash-options')) return new Response(JSON.stringify({ items: cash }));
    if (url.includes('/contracts/catalog')) return new Response(JSON.stringify({ items: [{ id: 'k1', label: 'HT-1', party: '测试供应商', total: '1000.00', can_select: true, fingerprint: 'fp-k1' }] }));
    if (url.endsWith('/ob1/reports')) return new Response(JSON.stringify({ items: [{ id: 'rep1', at: '2026-12-03', source_version: 3 }] }));
    if (url.endsWith('/obligations/ob1')) return new Response(JSON.stringify(one));
    return new Response('{}');
  }));
  return { posts, gets };
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对后办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对本次原单、金额与办理内容'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('BusinessObligations', () => {
  it('lists obligations, searches and opens the detail with sections and links', async () => {
    const { gets } = mockApi();
    const openDocument = vi.fn(), openForm = vi.fn();
    render(<BusinessObligations links={{ openDocument, openForm }} />);
    expect(await screen.findByText('测试服务费')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('编号、对方或事项'), { target: { value: '服务' } });
    fireEvent.change(screen.getByLabelText('状态'), { target: { value: 'active' } });
    fireEvent.click(screen.getByRole('button', { name: '查询' }));
    await waitFor(() => expect(gets.some((u) => u.includes('q=%E6%9C%8D%E5%8A%A1') && u.includes('status=active'))).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: '查看与办理' }));
    const panel = await screen.findByRole('region', { name: '公司往来 · OBL-1' });
    expect(within(panel).getByText('首期尚未收付')).toBeTruthy();
    expect(within(panel).getByText(/约定尚未结清 600.00 元/)).toBeTruthy();
    expect(within(panel).getByRole('link', { name: '合同.pdf' }).getAttribute('href')).toBe('/api/erp/office/obligations/ob1/originals/o1');
    expect(await within(panel).findByRole('link', { name: 'Excel' })).toBeTruthy();
    expect(within(panel).getAllByText('确认结清').length).toBeGreaterThan(0);
    fireEvent.click(within(panel).getByRole('button', { name: '查看入账与历史' }));
    expect(openDocument).toHaveBeenCalledWith('doc9');
    fireEvent.click(within(panel).getByRole('button', { name: '登记本次实际履约' }));
    expect(openForm).toHaveBeenCalledWith('service_accrual', { sourceId: 'ob1' });
    fireEvent.click(within(panel).getByRole('button', { name: '取消未履行余量或最终结清' }));
    expect(openForm).toHaveBeenCalledWith('obligation_conclusion', { sourceId: 'ob1' });
    fireEvent.click(within(panel).getByRole('button', { name: '登记本往来资金凭证' }));
    expect(openForm).toHaveBeenCalledWith('obligation_cash', { sourceId: 'ob1' });
  });

  it('creates an obligation with terms and opens it', async () => {
    const { posts } = mockApi();
    render(<BusinessObligations />);
    fireEvent.click(await screen.findByRole('button', { name: '登记公司往来' }));
    const form = screen.getByRole('form', { name: '登记公司往来' });
    fireEvent.change(within(form).getByLabelText('事项名称'), { target: { value: '年度维护' } });
    fireEvent.change(within(form).getByLabelText('往来对方'), { target: { value: '测试对方' } });
    fireEvent.change(within(form).getByLabelText('约定总额（元）'), { target: { value: '300' } });
    fireEvent.change(within(form).getByLabelText('业务用途'), { target: { value: '系统维护' } });
    fireEvent.change(within(form).getByLabelText('分期名称'), { target: { value: '一期' } });
    fireEvent.change(within(form).getByLabelText('本期金额（元）'), { target: { value: '100' } });
    fireEvent.click(within(form).getByRole('button', { name: '增加约定分期' }));
    expect(within(form).getAllByLabelText('分期名称')).toHaveLength(2);
    fireEvent.click(within(form).getAllByRole('button', { name: '移除此分期' })[1]);
    finish(form, '登记公司往来');
    await waitFor(() => expect(posts).toHaveLength(1));
    const body = posts[0].body as { version: number; fields: { facts: Record<string, unknown>; share_contract_summary: boolean } };
    expect(posts[0].url).toBe('/api/erp/office/obligations');
    expect(body.version).toBe(0);
    expect(body.fields.share_contract_summary).toBe(false);
    expect(body.fields.facts).toMatchObject({ title: '年度维护', party: '测试对方', amount: '300', basis_kind: 'manual', basis_id: null, currency: 'CNY', direction: 'payable' });
    expect(body.fields.facts.terms).toMatchObject([{ title: '一期', amount: '100' }]);
    expect(await screen.findByRole('region', { name: '公司往来 · OBL-1' })).toBeTruthy();
    expect(screen.getByText('本次往来办理已保存，原单与历史继续保留。')).toBeTruthy();
  });

  it('settles against a confirmed cash entry and searches more cash', async () => {
    const { posts, gets } = mockApi();
    render(<BusinessObligations openId="ob1" />);
    const panel = await screen.findByRole('region', { name: '公司往来 · OBL-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '关联实际收付款' }));
    const form = within(panel).getByRole('form', { name: '关联实际收付款' });
    await within(form).findByRole('option', { name: /BANK-2/ });
    fireEvent.change(within(form).getByLabelText('按实际资金凭据或对方查找'), { target: { value: 'BANK' } });
    fireEvent.click(within(form).getByRole('button', { name: '查找并加入实际资金' }));
    await waitFor(() => expect(gets.some((u) => u.endsWith('/cash-options?q=BANK'))).toBe(true));
    fireEvent.change(within(form).getByLabelText('已确认的实际收付款'), { target: { value: '0' } });
    fireEvent.change(within(form).getByLabelText('关联分期'), { target: { value: 't1' } });
    fireEvent.change(within(form).getByLabelText('本次关联金额（元）'), { target: { value: '600' } });
    fireEvent.click(within(form).getByLabelText('合同.pdf'));
    finish(form, '关联实际收付款');
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].url).toBe('/api/erp/office/obligations/ob1/actions/settle');
    expect(posts[0].body).toMatchObject({ version: 3, reason: '核对后办理', fields: {
      entry_id: 'c1', entry_version: 2, amount: '600', term_key: 't1', evidence_ids: ['o1'], confirmed: true, purchase_allocation_id: null } });
  });

  it('releases an allocation, records a follow-up and saves a report', async () => {
    const { posts } = mockApi();
    render(<BusinessObligations openId="ob1" />);
    const panel = await screen.findByRole('region', { name: '公司往来 · OBL-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '解除原资金归属' }));
    finish(within(panel).getByRole('form', { name: '解除原资金归属' }), '解除原资金归属');
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/obligations/ob1/actions/release', body: { fields: { allocation_id: 'al1' } } });
    fireEvent.click(await within(panel).findByRole('button', { name: '记录跟进' }));
    const follow = within(panel).getByRole('form', { name: '记录跟进' });
    fireEvent.change(within(follow).getByLabelText('联系人'), { target: { value: '王经理' } });
    fireEvent.change(within(follow).getByLabelText('跟进结果'), { target: { value: '约定下周付款' } });
    finish(follow, '记录跟进');
    await waitFor(() => expect(posts).toHaveLength(2));
    expect(posts[1].body).toMatchObject({ fields: { contact: '王经理', outcome: '约定下周付款', next_followup: null } });
    fireEvent.click(await within(panel).findByRole('button', { name: '保存Excel与中文报告' }));
    finish(within(panel).getByRole('form', { name: '保存公司往来报告' }), '保存公司往来报告');
    await waitFor(() => expect(posts).toHaveLength(3));
    expect(posts[2]).toMatchObject({ url: '/api/erp/office/obligations/ob1/reports', body: { version: 3, fields: {} } });
  });

  it('lets a reviewer confirm a draft with the basis fingerprint', async () => {
    const { posts } = mockApi({ profile: reviewer, one: detail('draft') });
    render(<BusinessObligations openId="ob1" />);
    const panel = await screen.findByRole('region', { name: '公司往来 · OBL-1' });
    expect(within(panel).queryByRole('button', { name: '补充原件' })).toBeNull();
    expect(within(panel).queryByRole('button', { name: '修改约定' })).toBeNull();
    fireEvent.click(within(panel).getByRole('button', { name: '审批确认' }));
    finish(within(panel).getByRole('form', { name: '审批确认' }), '审批确认');
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/obligations/ob1/actions/confirm', body: { fields: { source_fingerprint: 'fp-basis', share_contract_summary: false } } });
  });

  it('amends a draft as owner and uploads an original', async () => {
    const { posts } = mockApi({ one: detail('draft') });
    render(<BusinessObligations openId="ob1" />);
    const panel = await screen.findByRole('region', { name: '公司往来 · OBL-1' });
    fireEvent.click(within(panel).getByRole('button', { name: '修改约定' }));
    const form = within(panel).getByRole('form', { name: '核对或更正公司往来' });
    expect((within(form).getByLabelText('往来编号') as HTMLInputElement).readOnly).toBe(true);
    fireEvent.change(within(form).getByLabelText('业务用途'), { target: { value: '更正后的用途' } });
    finish(form, '核对或更正公司往来');
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/obligations/ob1/actions/amend', body: { version: 3, fields: {
      facts: { code: 'OBL-1', purpose: '更正后的用途', basis_id: null, terms: [{ key: 't1', title: '首期' }] }, source_fingerprint: 'fp-basis', confirmed: true } } });
    fireEvent.click(await within(panel).findByRole('button', { name: '补充原件' }));
    const upload = within(panel).getByRole('form', { name: '保存往来原件' });
    finish(upload, '保存往来原件');
    expect(await within(upload).findByText('请选择原件。')).toBeTruthy();
    fireEvent.change(within(upload).getByLabelText('本单原件'), { target: { files: [new File(['x'], '补充.pdf')] } });
    fireEvent.click(within(upload).getByRole('button', { name: '确认保存往来原件' }));
    await waitFor(() => expect(posts).toHaveLength(2));
    expect(posts[1].url).toBe('/api/erp/office/obligations/ob1/originals');
    expect(posts[1].headers).toMatchObject({ 'X-Record-Version': '3', 'X-File-Name': encodeURIComponent('补充.pdf') });
  });

  it('lets an admin adopt a legacy obligation with a contract summary', async () => {
    const { posts } = mockApi({ profile: admin });
    render(<BusinessObligations />);
    fireEvent.click(await screen.findByRole('button', { name: '分配旧往来' }));
    const form = await screen.findByRole('form', { name: '分配旧公司往来' });
    fireEvent.change(within(form).getByLabelText('核对后分配给当前公司办理的旧记录'), { target: { value: 'old1' } });
    fireEvent.click(within(form).getByLabelText(/涉及合同时/));
    finish(form, '分配旧公司往来');
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/obligations/old1/adopt', body: { version: 5, fields: { share_contract_summary: true } } });
  });
});
