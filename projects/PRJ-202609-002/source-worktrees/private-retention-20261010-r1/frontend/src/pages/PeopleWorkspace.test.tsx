import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PeopleWorkspace, allowedTabs, resolveTab } from './PeopleWorkspace';
import type { PeopleProfile } from '../lib/api';

const operator = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'test', employee: { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } } } as PeopleProfile;
const employee = { roles: ['BUSINESS_USER'], operator: false, reviewer: false, admin: false, mode: 'test', employee: { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } } } as PeopleProfile;
const stranger = { ...employee, employee: null } as PeopleProfile;
const admin = { ...operator, roles: ['ADMIN'], admin: true } as PeopleProfile;

function mockApi(profile: PeopleProfile | null) {
  const calls: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push((init?.method ?? 'GET') + ' ' + url);
    if (url.endsWith('/people/directory/self')) return new Response('{}');
    if (url.endsWith('/people/profile')) return profile ? new Response(JSON.stringify(profile)) : new Response(JSON.stringify({ detail: '账号尚未启用人事功能。' }), { status: 403 });
    if (url.includes('/private/') && url.includes('/status?')) return new Response(JSON.stringify({ unlocked: false, expires_in: 0, count: 1, subject: { id: 's1', version: 1, code: 'TEST-E001', name: '测试张研发' }, staff: true, can_upload: false, can_export: false }));
    return new Response('{"items":[]}');
  }));
  return calls;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('allowedTabs / resolveTab', () => {
  it('follows the classic visibility rules', () => {
    expect(allowedTabs(employee)).not.toContain('recruitment');
    expect(allowedTabs(employee)).toContain('employees');
    expect(allowedTabs(stranger)).not.toContain('employees');
    expect(allowedTabs(operator)).toContain('recruitment');
    expect(allowedTabs(operator)).not.toContain('accounts');
    expect(allowedTabs(admin)).toContain('accounts');
    expect(resolveTab(operator, 'accounts')).toBe('time');
    expect(resolveTab(employee, 'recruitment')).toBe('time');
    expect(resolveTab(stranger, 'employees')).toBe('time');
    expect(resolveTab(admin, 'accounts')).toBe('accounts');
  });
});

describe('PeopleWorkspace', () => {
  it('checks the account, loads the profile and switches groups and tabs', async () => {
    const calls = mockApi(operator);
    const onTab = vi.fn(); const onProfile = vi.fn();
    render(<PeopleWorkspace onTab={onTab} onProfile={onProfile} />);
    expect(await screen.findByText('本人档案：TEST-E001 · 测试张研发')).toBeTruthy();
    expect(calls[0]).toBe('POST /api/erp/office/people/directory/self');
    expect(onProfile).toHaveBeenCalledWith(operator);
    expect(onTab).toHaveBeenLastCalledWith('time');
    const group = (name: string) => screen.getByRole('button', { name: new RegExp(name) });
    expect(group('员工事项').getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: '请假、加班与考勤更正' }).getAttribute('aria-pressed')).toBe('true');

    fireEvent.click(group('薪资与福利'));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('compensation'));
    expect(screen.getByRole('button', { name: '工资条与本人核对' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '借款与备用金申请' }));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('employee_advances'));

    fireEvent.click(group('人事管理'));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('employees'));
    expect(screen.getByRole('button', { name: '招聘与录用' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '职能岗位与操作记录' })).toBeNull();
  });

  it('falls back from a tab this account may not open', async () => {
    mockApi(stranger);
    const onTab = vi.fn();
    render(<PeopleWorkspace tab="accounts" onTab={onTab} />);
    expect(await screen.findByText('当前账号尚未关联员工档案，请管理员在员工名册中核对并关联。')).toBeTruthy();
    expect(onTab).toHaveBeenLastCalledWith('time');
    fireEvent.click(screen.getByRole('button', { name: /人事管理/ }));
    await waitFor(() => expect(onTab).toHaveBeenLastCalledWith('private'));
  });

  it('opens a deep link on its tab', async () => {
    const calls = mockApi(admin);
    render(<PeopleWorkspace tab="private" open={{ tab: 'private', value: { domain: 'employee', id: 's1', purpose: 'upload' } }} />);
    expect(await screen.findByRole('form', { name: '验证身份并打开资料' })).toBeTruthy();
    expect(calls.some((c) => c.includes('/private/employee/s1/status?purpose=upload'))).toBe(true);
    expect(screen.getByRole('button', { name: '私密资料' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('shows why the page cannot load', async () => {
    mockApi(null);
    render(<PeopleWorkspace />);
    expect(await screen.findByText('账号尚未启用人事功能。')).toBeTruthy();
  });
});
