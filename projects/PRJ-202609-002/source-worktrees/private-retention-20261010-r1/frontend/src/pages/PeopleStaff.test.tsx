import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleAccounts, PeopleEmployees } from './PeopleStaff';
import type { PeopleProfile } from '../lib/api';

const operator = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'test', employee: null } as PeopleProfile;
const admin = { ...operator, roles: ['ADMIN'], admin: true } as PeopleProfile;
const history = [{ at: '2026-12-01', actor: { display_name: '测试管理员' }, reason: '入职关联' }];
const employees = [
  { id: 'e1', version: 3, data: { code: 'TEST-E001', name: '测试张研发', role: '研发', status: 'active' },
    binding: { version: 2, data: { actor: 'oidc:zhang12345678', display_name: '张研发账号', active: true, history } } },
  { id: 'e2', version: 1, data: { code: 'TEST-E002', name: '测试李会计', role: '会计', status: 'onboarding' }, binding: null },
];
const old = [{ id: 'old1', version: 4, data: { code: 'EMP-OLD', name: '旧员工', role: '行政', status: 'active' }, binding: null }];
const assignments = [{ id: 'g1', version: 5, data: { actor: 'oidc:zhang12345678', display_name: '张研发账号', domain: 'payroll', level: 'operator', active: true, history } }];

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"x"}'); }
    if (url.includes('/people/directory')) return new Response(JSON.stringify({ items: [{ actor: 'oidc:zhang12345678', display_name: '张研发账号', last_seen: '' },
      { actor: 'oidc:li0000abcdefgh', display_name: '李会计账号', last_seen: '' }] }));
    if (url.includes('/people/employees?')) return new Response(JSON.stringify({ items: url.includes('legacy=true') ? old : employees }));
    if (url.endsWith('/reports')) return new Response(JSON.stringify({ items: [] }));
    if (url.includes('/people/employment/e1')) return new Response(JSON.stringify({ employee: { id: 'e1', version: 3, data: employees[0].data }, staff: true, actions: [], originals: [] }));
    if (url.endsWith('/people/assignments')) return new Response(JSON.stringify({ items: assignments }));
    return new Response('{}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const finish = (form: HTMLElement, label: string) => {
  fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对后办理' } });
  fireEvent.click(within(form).getByLabelText('我已核对本次人员、账号或业务事实'));
  fireEvent.click(within(form).getByRole('button', { name: '确认' + label }));
};

describe('PeopleEmployees', () => {
  it('an operator registers an employee and sees no account details', async () => {
    const posts = mockApi();
    render(<PeopleEmployees profile={operator} />);
    await screen.findByText('TEST-E001');
    expect(screen.getAllByText('由管理员维护').length).toBe(2);
    expect(screen.queryByRole('button', { name: '关联或解除账号' })).toBeNull();
    expect(screen.getByText('入职办理')).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: '查看与办理' })[0]);
    expect(await screen.findByRole('region', { name: '员工办理 测试张研发' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '登记员工档案' }));
    const form = screen.getByRole('form', { name: '登记员工档案' });
    expect((within(form).getByLabelText('工号') as HTMLInputElement).value).toMatch(/^TEST-EMP-[0-9a-f]{8}$/);
    fireEvent.change(within(form).getByLabelText('姓名'), { target: { value: '测试王新' } });
    fireEvent.change(within(form).getByLabelText('岗位'), { target: { value: '销售' } });
    finish(form, '登记员工档案');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/employees', body: { version: 0, fields: { name: '测试王新', role: '销售' } } });
    expect(await screen.findByText('本次办理已保存，原记录与历史继续保留。')).toBeTruthy();
  });

  it('an admin unbinds an account against the binding and employee versions, and reads its history', async () => {
    const posts = mockApi();
    render(<PeopleEmployees profile={admin} />);
    await screen.findByText('张研发账号');
    expect(screen.getByText('尚未关联')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看关联历史' }));
    expect(within(screen.getByRole('region', { name: '员工账号关联记录' })).getByText('入职关联')).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: '关联或解除账号' })[0]);
    const form = screen.getByRole('form', { name: '核对员工与统一账号' });
    await within(form).findByRole('option', { name: '张研发账号 · 12345678' });
    expect((within(form).getByLabelText('统一账号') as HTMLSelectElement).value).toBe('oidc:zhang12345678');
    fireEvent.change(within(form).getByLabelText('本次处理'), { target: { value: 'no' } });
    finish(form, '核对员工与统一账号');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/employees/e1/account',
      body: { version: 2, fields: { actor: 'oidc:zhang12345678', active: false, employee_version: 3 } } });
  });

  it('an admin assigns an old employee record from the unassigned list', async () => {
    const posts = mockApi();
    render(<PeopleEmployees profile={admin} />);
    await screen.findByText('TEST-E001');
    fireEvent.click(screen.getByRole('button', { name: '分配旧员工档案' }));
    expect(await screen.findByText('EMP-OLD')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '查看与办理' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '核对并分配' }));
    finish(screen.getByRole('form', { name: '分配旧员工档案' }), '分配旧员工档案');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/employees/old1/adopt', body: { version: 4, fields: {} } });
    expect(await screen.findByText('TEST-E001')).toBeTruthy();
  });
});

describe('PeopleAccounts', () => {
  it('adjusts an existing assignment in place and creates a new one at version 0', async () => {
    const posts = mockApi();
    render(<PeopleAccounts />);
    expect(await screen.findByText('薪资')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看权限变更' }));
    expect(within(screen.getByRole('region', { name: '职能岗位变更记录' })).getByText('入职关联')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    fireEvent.click(screen.getByRole('button', { name: '分配或调整职能岗位' }));
    let form = screen.getByRole('form', { name: '分配或调整职能岗位' });
    await within(form).findByRole('option', { name: '张研发账号 · 12345678' });
    fireEvent.change(within(form).getByLabelText('统一账号'), { target: { value: 'oidc:zhang12345678' } });
    fireEvent.change(within(form).getByLabelText('业务职能'), { target: { value: 'payroll' } });
    fireEvent.change(within(form).getByLabelText('状态'), { target: { value: 'no' } });
    finish(form, '分配或调整职能岗位');
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0]).toMatchObject({ url: '/api/erp/office/people/assignments', body: { version: 5, fields: { domain: 'payroll', level: 'operator', active: false } } });
    fireEvent.click(await screen.findByRole('button', { name: '分配或调整职能岗位' }));
    form = screen.getByRole('form', { name: '分配或调整职能岗位' });
    await within(form).findByRole('option', { name: '李会计账号 · abcdefgh' });
    fireEvent.change(within(form).getByLabelText('统一账号'), { target: { value: 'oidc:li0000abcdefgh' } });
    fireEvent.change(within(form).getByLabelText('职能岗位'), { target: { value: 'reviewer' } });
    finish(form, '分配或调整职能岗位');
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1]).toMatchObject({ body: { version: 0, fields: { actor: 'oidc:li0000abcdefgh', domain: 'people', level: 'reviewer', active: true } } });
  });
});
