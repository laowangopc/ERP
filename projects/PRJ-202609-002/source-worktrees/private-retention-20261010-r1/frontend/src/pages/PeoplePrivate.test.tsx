import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeoplePrivate } from './PeoplePrivate';

const ID = '11111111-2222-3333-4444-555555555555';
const subject = { id: ID, version: 7, code: 'TEST-E001', name: '测试张研发' };
const originals = [
  { id: 'o1', version: 2, filename: '身份证.pdf', category: 'identity', status: 'retained', retention_state: 'active', office_employee_visible: false,
    retention: { purpose: '入职核对', basis: 'consent', basis_reference: 'C-1', retain_until: '2027-12-31', consent_confirmed: true } },
  { id: 'o2', version: 1, filename: '体检.pdf', category: 'health', status: 'retained', retention_state: 'stopped', office_employee_visible: true },
];
const audit = [{ at: '2026-12-01 10:00', action: 'reauth_confirmed', actor_identity: { display_name: '测试人事' } }];

function mockApi({ unlocked = true, staff = true, failUnlock = false } = {}) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const state = { unlocked };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (init?.method === 'POST') {
      if (url.endsWith('/unlock')) return failUnlock ? new Response(JSON.stringify({ detail: '请由获授权岗位打开资料。' }), { status: 403 }) : new Response(JSON.stringify({ redirect: '/api/identity/fresh' }));
      if (url.endsWith('/lock')) { state.unlocked = false; return new Response('{}'); }
      if (url.includes('/download') || url.endsWith('/package')) return new Response(new Blob(['x']));
      return new Response('{"id":"x"}');
    }
    if (url.includes('/subjects?')) return new Response(JSON.stringify({ items: url.includes('domain=candidate') ? [] : [subject] }));
    if (url.includes('/status?')) return new Response(JSON.stringify({ unlocked: state.unlocked, expires_in: state.unlocked ? 600 : 0, count: 2, subject, staff, can_upload: true, can_export: true }));
    if (url.includes(`/employee/${ID}?`)) return new Response(JSON.stringify({ originals, audit, staff }));
    return new Response('{}');
  }));
  return calls;
}
const posts = (calls: { url: string; init?: RequestInit }[]) => calls.filter((c) => c.init?.method === 'POST');

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers(); });

const finish = (form: HTMLElement) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对后办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对人员、资料和本次保管信息'));
  fireEvent.click(within(form).getByRole('button', { name: '保存本次办理' }));
};

describe('PeoplePrivate', () => {
  it('lists subjects and asks for a fresh sign-in on a locked case', async () => {
    const calls = mockApi({ unlocked: false });
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, assign });
    render(<PeoplePrivate />);
    fireEvent.click(await screen.findByRole('button', { name: '核对私密资料' }));
    const form = await screen.findByRole('form', { name: '验证身份并打开资料' });
    expect(within(form).getByText(/当前可核对 2 份原件/)).toBeTruthy();
    fireEvent.change(within(form).getByLabelText('本次用途'), { target: { value: 'export' } });
    fireEvent.click(within(form).getByLabelText('我确认本次资料用途'));
    fireEvent.click(within(form).getByRole('button', { name: '验证身份并打开资料' }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith('/api/identity/fresh'));
    expect(posts(calls)[0]).toMatchObject({ url: `/api/erp/office/people/private/employee/${ID}/unlock` });
    expect(JSON.parse(String(posts(calls)[0].init!.body))).toEqual({ purpose: 'export', confirmed: true });
  });

  it('shows the unlock error and an empty candidate list', async () => {
    mockApi({ unlocked: false, failUnlock: true });
    render(<PeoplePrivate />);
    await screen.findByText('TEST-E001');
    fireEvent.change(screen.getByLabelText('人员类别'), { target: { value: 'candidate' } });
    fireEvent.click(screen.getByRole('button', { name: '查询私密资料' }));
    expect(await screen.findByText(/未找到当前账号可查看的人员/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('人员类别'), { target: { value: 'employee' } });
    fireEvent.click(screen.getByRole('button', { name: '查询私密资料' }));
    fireEvent.click(await screen.findByRole('button', { name: '核对私密资料' }));
    const form = await screen.findByRole('form', { name: '验证身份并打开资料' });
    fireEvent.click(within(form).getByLabelText('我确认本次资料用途'));
    fireEvent.click(within(form).getByRole('button', { name: '验证身份并打开资料' }));
    expect(await screen.findByText('请由获授权岗位打开资料。')).toBeTruthy();
  });

  it('a resumed deep link opens the unlocked case with originals, audit and download', async () => {
    const calls = mockApi();
    const created = vi.fn(() => 'blob:x');
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    render(<PeoplePrivate open={{ domain: 'employee', id: ID, purpose: 'review' }} />);
    const panel = await screen.findByRole('region', { name: '私密资料 · 测试张研发' });
    await within(panel).findByText('身份证.pdf');
    expect(within(panel).getByText(/约 \d+ 秒后锁定/)).toBeTruthy();
    expect(within(panel).getByText('仅私密岗位可见')).toBeTruthy();
    expect(within(panel).getByText('已停止使用')).toBeTruthy();
    expect(within(panel).getByText('本人身份验证完成')).toBeTruthy();
    expect(within(panel).getByText('测试人事')).toBeTruthy();
    expect(within(panel).getAllByRole('button', { name: '下载原件' }).length).toBe(1);
    expect(within(panel).queryByRole('button', { name: '停止使用' })).toBeNull();
    fireEvent.click(within(panel).getByRole('button', { name: '下载原件' }));
    await waitFor(() => expect(created).toHaveBeenCalled());
    expect(click).toHaveBeenCalled();
    click.mockRestore();
    expect(posts(calls)[0].url).toBe(`/api/erp/office/people/private/employee/${ID}/originals/o1/download?purpose=review`);
    fireEvent.click(within(panel).getByRole('button', { name: '锁定资料' }));
    expect(await screen.findByRole('form', { name: '验证身份并打开资料' })).toBeTruthy();
    expect(posts(calls).some((c) => c.url.endsWith('/lock'))).toBe(true);
  });

  it('upload purpose: stop use, visibility, retention and a new original', async () => {
    const calls = mockApi();
    render(<PeoplePrivate open={{ domain: 'employee', id: ID, purpose: 'upload' }} />);
    const panel = await screen.findByRole('region', { name: '私密资料 · 测试张研发' });
    await within(panel).findByText('身份证.pdf');

    fireEvent.click(within(panel).getAllByRole('button', { name: '停止使用' })[0]);
    finish(screen.getByRole('form', { name: '停止使用私密原件' }));
    await waitFor(() => expect(posts(calls).length).toBe(1));
    expect(posts(calls)[0].url).toMatch(/\/originals\/o1\/retention\/stop$/);
    expect(JSON.parse(String(posts(calls)[0].init!.body))).toMatchObject({ version: 2, reason: '核对后办理', confirmed: true });
    expect(await screen.findByText('本次办理已保存，原件和修改记录继续保留。')).toBeTruthy();

    fireEvent.click(within(panel).getAllByRole('button', { name: '调整本人可见范围' })[0]);
    const vis = screen.getByRole('form', { name: '调整原件本人可见范围' });
    fireEvent.change(within(vis).getByLabelText('本人可见范围'), { target: { value: 'yes' } });
    finish(vis);
    await waitFor(() => expect(posts(calls).length).toBe(2));
    expect(JSON.parse(String(posts(calls)[1].init!.body))).toMatchObject({ visible: true, version: 2 });

    fireEvent.click(within(panel).getAllByRole('button', { name: '核对保管依据' })[0]);
    const ret = screen.getByRole('form', { name: '核对私密原件保管依据' });
    expect((within(ret).getByLabelText('资料使用用途') as HTMLInputElement).value).toBe('入职核对');
    fireEvent.change(within(ret).getByLabelText('保管依据'), { target: { value: 'verified_other' } });
    finish(ret);
    await waitFor(() => expect(posts(calls).length).toBe(3));
    expect(JSON.parse(String(posts(calls)[2].init!.body)).retention).toEqual({
      purpose: '入职核对', basis: 'verified_other', basis_reference: 'C-1', retain_until: '2027-12-31', consent_confirmed: true, confirmed: true,
    });

    fireEvent.click(within(panel).getByRole('button', { name: '上传新原件' }));
    const up = screen.getByRole('form', { name: '提交私密原件' });
    fireEvent.change(within(up).getByLabelText('材料分类'), { target: { value: 'payroll' } });
    fireEvent.click(within(up).getByLabelText('向资料本人提供此原件'));
    fireEvent.change(within(up).getByLabelText('资料使用用途'), { target: { value: '薪资核对' } });
    fireEvent.change(within(up).getByLabelText('同意材料或其他依据编号'), { target: { value: 'C-2' } });
    fireEvent.change(within(up).getByLabelText('保管至'), { target: { value: '2028-01-01' } });
    finish(up);
    expect(await within(up).findByText('请选择本次私密原件。')).toBeTruthy();
    fireEvent.change(within(up).getByLabelText('私密原件'), { target: { files: [new File(['abc'], '合同.pdf', { type: 'application/pdf' })] } });
    fireEvent.click(within(up).getByRole('button', { name: '保存本次办理' }));
    await waitFor(() => expect(posts(calls).length).toBe(4));
    const headers = posts(calls)[3].init!.headers as Record<string, string>;
    const meta = JSON.parse(decodeURIComponent(headers['X-Private-Metadata']));
    expect(meta).toMatchObject({ version: 7, filename: '合同.pdf', category: 'payroll', employee_visible: true, replace_id: null, confirmed: true,
      retention: { purpose: '薪资核对', basis: 'consent', basis_reference: 'C-2', retain_until: '2028-01-01', consent_confirmed: false } });
  });

  it('locks locally at the deadline and offers purpose switches', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockApi();
    render(<PeoplePrivate open={{ domain: 'employee', id: ID, purpose: 'review' }} />);
    const panel = await screen.findByRole('region', { name: '私密资料 · 测试张研发' });
    await within(panel).findByText('身份证.pdf');
    expect(within(panel).getByRole('button', { name: '切换至上传与保管' })).toBeTruthy();
    expect(within(panel).getByRole('button', { name: '切换至导出' })).toBeTruthy();
    expect(within(panel).queryByRole('button', { name: '切换至查看与核对' })).toBeNull();
    await act(async () => { vi.advanceTimersByTime(601_000); });
    expect(await screen.findByRole('form', { name: '验证身份并打开资料' })).toBeTruthy();
  });
});
