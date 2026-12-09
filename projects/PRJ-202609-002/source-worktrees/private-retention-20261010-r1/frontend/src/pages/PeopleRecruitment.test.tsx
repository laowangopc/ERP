import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleRecruitment } from './PeopleRecruitment';
import type { PeopleProfile } from '../lib/api';

const profile: PeopleProfile = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'test', employee: null } as PeopleProfile;
const admin = { ...profile, roles: ['ADMIN'], admin: true } as PeopleProfile;
const data = { code: 'TEST-REC-1', name: '测试候选人', role: '研发工程师', status: 'offer_pending', applied_on: '2026-11-01', review_due: '2026-11-02',
  interview_on: '2026-11-10', offer_due: '2026-11-20', handoff_due: null,
  history: [{ on: '2026-11-01', action: 'registered', actor_identity: { display_name: '测试经办' }, note: '登记' }] };
const detail = (over: Record<string, unknown> = {}) => ({
  record: { id: 'c1', version: 5, data }, actions: ['offer-result', 'upload', 'close'], employee: null,
  originals: [{ id: 'o1', filename: '录用批准.pdf', purpose: 'offer_approval', reason: '批准' }, { id: 'o2', filename: '接受答复.pdf', purpose: 'offer_response', reason: '答复' },
    { id: 'o3', error: '原件待核对，请保留原件。' }],
  basis: { ready: false, message: '尚未录用。' }, ...over,
});

function mockApi(p: PeopleProfile = profile, legacy = false) {
  const posts: { url: string; body: unknown; headers?: HeadersInit }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: init.body instanceof File ? init.body.name : JSON.parse(String(init.body)), headers: init.headers });
      return new Response('{"id":"c2","version":1}');
    }
    if (url.endsWith('/people/profile')) return new Response(JSON.stringify(p));
    if (url.includes('/people/directory')) return new Response(JSON.stringify({ items: [{ actor: 'oidc:abcdef12345678', display_name: '测试候选人账号', last_seen: '' }] }));
    if (url.includes('/recruitment?')) return new Response(JSON.stringify({ legacy: url.includes('legacy=true'), mode: 'test',
      items: url.includes('legacy=true') && legacy ? [{ record: { id: 'old1', version: 2, data: { code: 'REC-OLD', name: '旧候选人', role: '会计', status: 'applied' } } }]
        : [{ record: { id: 'c1', version: 5, data } }] }));
    if (url.endsWith('/reports')) return new Response(JSON.stringify({ items: [{ id: 'r1', at: '2026-11-21', source_version: 5 }] }));
    if (url.endsWith('/recruitment/c1') || url.endsWith('/recruitment/c2')) return new Response(JSON.stringify(detail()));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '按原件办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对本次候选人、办理决定和依据'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('PeopleRecruitment', () => {
  it('registers a candidate and opens the new record', async () => {
    const posts = mockApi();
    render(<PeopleRecruitment profile={profile} />);
    await screen.findByText('TEST-REC-1');
    fireEvent.click(screen.getByRole('button', { name: '登记候选人' }));
    const form = screen.getByRole('form', { name: '登记候选人' });
    expect((within(form).getByLabelText('候选人编号') as HTMLInputElement).value).toMatch(/^TEST-REC-[0-9a-f]{12}$/);
    fireEvent.change(within(form).getByLabelText('候选人姓名'), { target: { value: '测试新人' } });
    fireEvent.change(within(form).getByLabelText('应聘岗位'), { target: { value: '测试岗位' } });
    finish(form, '登记候选人');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/recruitment');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { name: '测试新人', role: '测试岗位', source_reference: '' } });
    expect((posts[0].body as { fields: Record<string, string> }).fields.code).toMatch(/^TEST-REC-/);
    expect(await screen.findByRole('region', { name: '招聘与录用 测试候选人' })).toBeTruthy();
  });

  it('accepts an offer only with the picked approval and response originals', async () => {
    const posts = mockApi();
    render(<PeopleRecruitment profile={profile} openId="c1" />);
    const region = await screen.findByRole('region', { name: '招聘与录用 测试候选人' });
    expect(within(region).getByText('原件待核对，请保留原件。')).toBeTruthy();
    expect(within(region).getByRole('button', { name: '核对私密资料' }).getAttribute('data-domain')).toBe('candidate');
    fireEvent.click(within(region).getByRole('button', { name: '审核录用及答复' }));
    const form = within(region).getByRole('form', { name: '审核录用及答复' });
    fireEvent.change(within(form).getByLabelText('录用批准编号'), { target: { value: 'PZ-1' } });
    fireEvent.change(within(form).getByLabelText('候选人接受依据编号'), { target: { value: 'JS-1' } });
    finish(form, '审核录用及答复');
    expect(await within(form).findByText('请由人事经办补齐并选择录用批准普通原件。')).toBeTruthy();
    fireEvent.click(within(form).getByLabelText('录用批准.pdf'));
    fireEvent.click(within(form).getByLabelText('接受答复.pdf'));
    fireEvent.click(within(form).getByRole('button', { name: '确认审核录用及答复' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/recruitment/c1/actions/offer-result');
    expect(posts[0].body).toMatchObject({ version: 5, fields: { result: 'accepted', approval_reference: 'PZ-1', acceptance_reference: 'JS-1',
      approval_evidence_ids: ['o1'], acceptance_evidence_ids: ['o2'] } });
  });

  it('a declined offer drops the approval fields', async () => {
    const posts = mockApi();
    render(<PeopleRecruitment profile={profile} openId="c1" />);
    const region = await screen.findByRole('region', { name: '招聘与录用 测试候选人' });
    fireEvent.click(within(region).getByRole('button', { name: '审核录用及答复' }));
    const form = within(region).getByRole('form', { name: '审核录用及答复' });
    fireEvent.change(within(form).getByLabelText('已核对的录用及答复'), { target: { value: 'declined' } });
    expect(within(form).queryByLabelText('录用批准编号')).toBeNull();
    fireEvent.click(within(form).getByLabelText('接受答复.pdf'));
    finish(form, '审核录用及答复');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { result: 'declined', approval_reference: '', handoff_due: null, approval_evidence_ids: [], acceptance_evidence_ids: ['o2'] } });
  });

  it('uploads an ordinary original with its purpose and confirmation headers', async () => {
    const posts = mockApi();
    render(<PeopleRecruitment profile={profile} openId="c1" />);
    const region = await screen.findByRole('region', { name: '招聘与录用 测试候选人' });
    fireEvent.click(within(region).getByRole('button', { name: '补充普通办理原件' }));
    const form = within(region).getByRole('form', { name: '补充普通办理原件' });
    fireEvent.change(within(form).getByLabelText('普通原件用途'), { target: { value: 'offer_response' } });
    fireEvent.change(within(form).getByLabelText('普通办理文件'), { target: { files: [new File(['x'], '答复.txt', { type: 'text/plain' })] } });
    fireEvent.click(within(form).getByLabelText('文件为普通面试、录用批准或答复依据，不包含简历、证件、薪酬或健康资料'));
    finish(form, '补充普通办理原件');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/recruitment/c1/originals');
    expect(posts[0].headers).toMatchObject({ 'X-Evidence-Purpose': 'offer_response', 'X-Confirm-Ordinary-Evidence': 'true', 'X-Record-Version': '5' });
  });

  it('an admin assigns an old candidate and binds an account', async () => {
    const posts = mockApi(admin, true);
    render(<PeopleRecruitment profile={admin} />);
    await screen.findByText('TEST-REC-1');
    fireEvent.click(screen.getByRole('button', { name: '分配旧候选人记录' }));
    fireEvent.click(await screen.findByRole('button', { name: '核对并分配' }));
    const form = screen.getByRole('form', { name: '分配旧候选人记录' });
    finish(form, '分配旧候选人记录');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/recruitment/old1/adopt', body: { version: 2, fields: {} } });
    cleanup();
    render(<PeopleRecruitment profile={admin} openId="c1" />);
    const region = await screen.findByRole('region', { name: '招聘与录用 测试候选人' });
    fireEvent.click(within(region).getByRole('button', { name: '核对候选人账号' }));
    const account = within(region).getByRole('form', { name: '核对候选人账号' });
    await within(account).findByRole('option', { name: '测试候选人账号 · 12345678' });
    fireEvent.change(within(account).getByLabelText('已登录过工作台的账号'), { target: { value: 'oidc:abcdef12345678' } });
    fireEvent.click(within(account).getByLabelText('管理员确认：转入员工时，在本次交接中继承此账号关联'));
    fireEvent.change(within(account).getByLabelText('本次处理'), { target: { value: 'no' } });
    expect((within(account).getByLabelText('管理员确认：转入员工时，在本次交接中继承此账号关联') as HTMLInputElement).checked).toBe(false);
    finish(account, '核对候选人账号');
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1]).toMatchObject({ url: '/api/erp/office/people/recruitment/c1/account',
      body: { version: 0, fields: { actor: 'oidc:abcdef12345678', active: false, link_on_handoff: false, candidate_version: 5 } } });
  });
});
