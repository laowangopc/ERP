import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AccessRoles, describeGrant } from './AccessRoles';
import { Dictionary } from './Dictionary';
import type { AccessCatalog } from '../lib/api';

const catalog: AccessCatalog = {
  resources: [
    { key: 'ARCHIVE', label: '员工档案', employee_scoped: true, actions: ['MENU', 'READ', 'UPDATE', 'EXPORT'],
      fields: [{ key: 'name', label: '姓名' }, { key: 'profile.idNumber', label: '身份证号码' }] },
    { key: 'SETTINGS', label: '字典与业务规则', employee_scoped: false, actions: ['MENU', 'READ', 'UPDATE'], fields: [] },
  ],
  actions: { MENU: '菜单', READ: '查看', UPDATE: '修改', EXPORT: '导出' },
  scopes: { ALL: '全部', DEPARTMENT: '指定部门', EMPLOYEE: '指定员工', PROJECT: '指定项目', SELF: '本人' },
  field_modes: { HIDDEN: '隐藏', MASKED: '脱敏', READ: '只读', WRITE: '可编辑' },
};

type Handler = (url: string, init?: RequestInit) => unknown;
function mockApi(handler: Handler) {
  const calls: { url: string; body?: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, body });
    const result = handler(url, init);
    return new Response(JSON.stringify(result), { status: (result as { status?: number })?.status && (result as { detail?: string }).detail ? (result as { status: number }).status : 200 });
  }));
  vi.stubGlobal('crypto', { randomUUID: () => 'uuid-1' });
  return calls;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('describeGrant', () => {
  it('summarises actions, scope and field modes in Chinese', () => {
    expect(describeGrant({ resource: 'ARCHIVE', actions: ['MENU', 'READ', 'UPDATE'], scope: { type: 'DEPARTMENT', values: ['研发中心'] },
      fields: { '*': 'READ', 'profile.idNumber': 'MASKED' } }, catalog))
      .toBe('员工档案：查看、修改 · 指定部门（研发中心） · 字段：全部只读，身份证号码脱敏');
    expect(describeGrant({ resource: 'SETTINGS', actions: ['MENU'], scope: { type: 'ALL', values: [] }, fields: {} }, catalog))
      .toBe('字典与业务规则：仅菜单 · 全部');
  });
});

describe('AccessRoles', () => {
  it('creates a department-scoped role for an account and sends the command envelope', async () => {
    const calls = mockApi((url, init) => {
      if (url.endsWith('/access/catalog')) return catalog;
      if (url.endsWith('/access/roles') && init?.method === 'POST') {
        return { id: 'r1', version: 1, data: JSON.parse(String(init.body)).fields, changes: 0 };
      }
      if (url.endsWith('/access/roles')) return { items: [] };
      if (url.includes('/people/directory')) return { items: [{ actor: 'platform:abc', display_name: '李人事', last_seen: '' }] };
      if (url.includes('/people/employees')) return { items: [{ id: 'e1', version: 1, data: { code: 'E001', name: '张三', department: '研发中心' } }] };
      return {};
    });
    render(<AccessRoles />);
    expect(await screen.findByText('还没有自定义角色。现有的职能岗位授权继续有效。')).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText('例如 hr-rd'), { target: { value: 'hr-rd' } });
    fireEvent.change(screen.getByPlaceholderText('例如 研发中心人事专员'), { target: { value: '研发中心人事专员' } });
    fireEvent.click(screen.getByLabelText('李人事'));
    fireEvent.change(screen.getByLabelText('添加授权的功能'), { target: { value: 'ARCHIVE' } });
    fireEvent.click(screen.getByRole('button', { name: '添加授权' }));
    fireEvent.change(screen.getByLabelText('员工档案数据范围'), { target: { value: 'DEPARTMENT' } });
    fireEvent.click(screen.getByLabelText('研发中心'));
    expect(screen.getByText('员工档案：查看 · 指定部门（研发中心） · 字段：全部只读')).toBeTruthy();
    const save = screen.getByRole('button', { name: '保存角色' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // reason required
    fireEvent.change(screen.getByPlaceholderText('例如：新增研发中心人事专员'), { target: { value: '新增研发中心人事专员' } });
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.body)).toBe(true));
    const sent = calls.find((c) => c.body)!;
    expect(sent.url).toBe('/api/erp/office/access/roles');
    expect(sent.body).toEqual({ key: 'k-uuid-1', version: 0, reason: '新增研发中心人事专员', fields: {
      code: 'hr-rd', name: '研发中心人事专员', enabled: true, members: { actors: ['platform:abc'], employees: [] },
      grants: [{ resource: 'ARCHIVE', actions: ['MENU', 'READ'], scope: { type: 'DEPARTMENT', values: ['研发中心'] }, fields: { '*': 'READ' } }] } });
  });

  it('offers only the "all" scope for resources that are not per employee', async () => {
    mockApi((url) => (url.endsWith('/access/catalog') ? catalog : url.includes('/roles') ? { items: [] } : { items: [] }));
    render(<AccessRoles />);
    fireEvent.change(await screen.findByLabelText('添加授权的功能'), { target: { value: 'SETTINGS' } });
    fireEvent.click(screen.getByRole('button', { name: '添加授权' }));
    const scope = screen.getByLabelText('字典与业务规则数据范围') as HTMLSelectElement;
    expect([...scope.options].map((o) => o.value)).toEqual(['ALL']);
  });
});

describe('Dictionary', () => {
  const data = { can_manage: true, categories: [
    { category: 'EDUCATION', label: '学历', version: 2, items: [{ value: '本科', enabled: true }, { value: '大专', enabled: true }] },
    { category: 'ETHNICITY', label: '民族', version: 0, items: [{ value: '汉族', enabled: true }] }] };

  it('reorders, disables and adds items, then saves with the category version', async () => {
    const calls = mockApi((_url, init) => (init?.method === 'POST' ? { category: 'EDUCATION', version: 3, items: [] } : data));
    render(<Dictionary />);
    expect(await screen.findByText('本科')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('下移 本科'));
    fireEvent.click(screen.getAllByRole('button', { name: '停用' })[0]); // 大专 is first now
    fireEvent.change(screen.getByLabelText('新选项'), { target: { value: '硕士研究生' } });
    fireEvent.click(screen.getByRole('button', { name: '添加' }));
    fireEvent.change(screen.getByPlaceholderText('例如：新增学历选项'), { target: { value: '调整学历选项' } });
    fireEvent.click(screen.getByRole('button', { name: '保存字典' }));
    await waitFor(() => expect(calls.some((c) => c.body)).toBe(true));
    const sent = calls.find((c) => c.body)!;
    expect(sent.url).toBe('/api/erp/office/hr/dictionary/EDUCATION');
    expect(sent.body).toMatchObject({ version: 2, reason: '调整学历选项', fields: { items: [
      { value: '大专', enabled: false }, { value: '本科', enabled: true }, { value: '硕士研究生', enabled: true }] } });
  });

  it('is read-only without the settings permission', async () => {
    mockApi(() => ({ ...data, can_manage: false }));
    render(<Dictionary />);
    expect(await screen.findByText('只读：需要“字典与业务规则”的修改权限')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '保存字典' })).toBeNull();
    expect(screen.queryByLabelText('上移 大专')).toBeNull();
  });
});
