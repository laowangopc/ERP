import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { EmployeeArchive, changedValues } from './EmployeeArchive';
import type { ArchiveField, ArchiveView } from '../lib/api';

const f = (key: string, label: string, extra: Partial<ArchiveField> = {}): ArchiveField => ({
  key, label, group: '身份与任职', mode: 'WRITE', writable: true, locked: null, movement_only: false, dictionary: null, sensitive: false, ...extra,
});

const view: ArchiveView = {
  employee: { id: 'e1', employeeNo: 'TEST-E001', name: '测试张研发', department: '研发中心' },
  can_export: true,
  sections: [
    { key: 'BASE', label: '人员基础信息', multiple: false, writable: true, entries: [
      { record_key: 'main', version: 2, changes: 2, voided: null,
        values: { employeeNo: 'TEST-E001', name: '测试张研发', idNumber: '110************234', ethnicity: '汉族', residentCity: '上海', nativePlace: '北京' } }],
      fields: [
        f('employeeNo', '员工编号', { writable: false, locked: 'master', mode: 'READ' }),
        f('name', '姓名', { writable: false, locked: 'master', mode: 'READ' }),
        f('idNumber', '身份证号码', { writable: false, mode: 'MASKED', sensitive: true }),
        f('ethnicity', '民族', { dictionary: 'ETHNICITY' }),
        f('residentCity', '常驻地', { movement_only: true, group: '机构与地点' }),
        f('nativePlace', '籍贯', { group: '机构与地点' }),
      ] },
    { key: 'CONTACTS', label: '紧急联系人', multiple: true, writable: true, fields: [
      f('employeeNo', '员工编号', { writable: false, locked: 'master' }), f('contactName', '紧急联系人姓名'), f('relationship', '关系')],
    entries: [{ record_key: '11111111-1111-1111-1111-111111111111', version: 1, changes: 1, voided: null, values: { contactName: '王母', relationship: '母亲' } }] },
  ],
};

function mockApi(onPost?: (url: string, body: unknown) => unknown) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      const body = init.body && typeof init.body === 'string' ? JSON.parse(init.body) : init.body;
      posts.push({ url, body });
      return new Response(JSON.stringify(onPost?.(url, body) ?? view), { status: 200 });
    }
    if (url.includes('/hr/dictionary')) {
      return new Response(JSON.stringify({ can_manage: false, categories: [{ category: 'ETHNICITY', label: '民族', version: 0, items: [{ value: '汉族', enabled: true }, { value: '回族', enabled: true }] }] }));
    }
    if (url.includes('/archives?')) {
      return new Response(JSON.stringify({ items: [{ id: 'e1', values: { employeeNo: 'TEST-E001', name: '测试张研发', department: '研发中心' } }], truncated: false, can_import: true, can_export: true }));
    }
    return new Response(JSON.stringify(view));
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '22222222-2222-2222-2222-222222222222' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('changedValues', () => {
  it('keeps only writable fields whose trimmed value changed', () => {
    const fields = [f('a', 'A'), f('b', 'B', { writable: false }), f('c', 'C')];
    expect(changedValues(fields, { a: '1', b: '2', c: '3' }, { a: ' 1 ', b: 'x', c: '4' })).toEqual({ c: '4' });
  });
});

describe('EmployeeArchive', () => {
  it('shows grouped fields with lock, movement, encryption and mask badges', async () => {
    mockApi();
    render(<EmployeeArchive />);
    expect(await screen.findByRole('heading', { name: '测试张研发' })).toBeTruthy();
    expect(screen.getByText('110************234')).toBeTruthy();
    expect(screen.getByText('加密')).toBeTruthy();
    expect(screen.getByText('脱敏')).toBeTruthy();
    expect(screen.getAllByText('任职信息').length).toBe(2);
    expect(screen.getByText('异动办理')).toBeTruthy();
    expect(screen.getByRole('link', { name: '导出档案' }).getAttribute('href')).toBe('/api/erp/office/hr/archives/e1/export.xlsx');
  });

  it('edits only allowed fields and sends just the changes with the record version and a reason', async () => {
    const posts = mockApi();
    render(<EmployeeArchive />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑' }));
    expect(screen.queryByLabelText('常驻地')).toBeNull(); // registered movement-only field stays read-only
    expect(screen.queryByLabelText('姓名')).toBeNull();
    fireEvent.change(screen.getByLabelText('民族'), { target: { value: '回族' } });
    fireEvent.change(screen.getByLabelText('籍贯'), { target: { value: '天津' } });
    fireEvent.change(screen.getByLabelText('修改原因'), { target: { value: '更正民族与籍贯' } });
    fireEvent.click(screen.getByRole('button', { name: '保存档案' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/archives/e1/BASE/main');
    expect(posts[0].body).toMatchObject({ version: 2, reason: '更正民族与籍贯', fields: { values: { ethnicity: '回族', nativePlace: '天津' } } });
  });

  it('adds a contact with a fresh record key and voids one with a reason', async () => {
    const posts = mockApi();
    render(<EmployeeArchive />);
    fireEvent.click(await screen.findByRole('button', { name: /紧急联系人/ }));
    fireEvent.click(screen.getByRole('button', { name: '新增联系人' }));
    fireEvent.change(screen.getByLabelText('紧急联系人姓名'), { target: { value: '李父' } });
    fireEvent.change(screen.getByLabelText('修改原因'), { target: { value: '补充联系人' } });
    fireEvent.click(screen.getAllByRole('button', { name: '新增联系人' }).at(-1)!);
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/archives/e1/CONTACTS/22222222-2222-2222-2222-222222222222');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { values: { contactName: '李父' } } });
    const row = screen.getByText('王母').closest('tr')!;
    fireEvent.click(within(row).getByRole('button', { name: '作废' }));
    fireEvent.change(screen.getByLabelText('修改原因'), { target: { value: '联系人变更' } });
    fireEvent.click(screen.getByRole('button', { name: '确认作废' }));
    await waitFor(() => expect(posts.length).toBe(2));
    expect(posts[1].url).toBe('/api/erp/office/hr/archives/e1/CONTACTS/11111111-1111-1111-1111-111111111111/void');
  });

  it('checks an import before allowing it to be applied', async () => {
    let applied = false;
    const posts = mockApi((url) => {
      const apply = url.includes('mode=apply');
      if (apply) applied = true;
      return { rows: [{ row: 2, employee_no: 'TEST-E001', name: '测试张研发', fields: 2, error: '' }], total: 1, errors: 0, employees: 1, fields: 2, applied: apply };
    });
    render(<EmployeeArchive />);
    fireEvent.click(await screen.findByRole('button', { name: '导入' }));
    const confirm = screen.getByRole('button', { name: '确认导入' }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    const file = new File(['x'], 'a.xlsx');
    fireEvent.change(screen.getByLabelText('Excel 文件'), { target: { files: [file] } });
    fireEvent.change(screen.getByPlaceholderText('例如：导入 2026 年历史档案'), { target: { value: '导入历史档案' } });
    fireEvent.click(screen.getByRole('button', { name: '检查' }));
    expect(await screen.findByText(/检查结果：共 1 行，0 行有问题/)).toBeTruthy();
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(applied).toBe(true));
    expect(posts.map((p) => p.url)).toEqual(['/api/erp/office/hr/archives/import?mode=check', '/api/erp/office/hr/archives/import?mode=apply']);
  });
});
