import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Policies } from './Policies';
import { Templates } from './Templates';

const policies = { can_edit: true, categories: ['人事'], items: [{ id: 'p1', version: 3, status: 'PUBLISHED', status_label: '已发布', title: '考勤管理制度',
  category: '人事', summary: '', version_label: '2026 版', effective_on: '2026-10-01', has_draft_changes: true }] };
const policy = { id: 'p1', version: 3, status: 'PUBLISHED', status_label: '已发布', can_edit: true,
  current: { title: '考勤管理制度', category: '人事', summary: '上下班打卡', content: '第五条 迟到三次以上按违纪处理。', version_label: '2026 版',
    effective_on: '2026-10-01', original_ids: ['o1'], published_at: '', published_by: '测试人事', note: '', originals: [{ id: 'o1', filename: '考勤.pdf', reason: '', size: 1 }] },
  draft: { title: '考勤管理制度', category: '人事', summary: '上下班打卡', content: '第五条 迟到五次以上按违纪处理。' }, draft_changed: true,
  originals: [{ id: 'o1', filename: '考勤.pdf', reason: '', size: 1 }], versions: [] };
const file = { id: 'f1', filename: '员工信息表.docx', format: 'DOCX', size: 9, sha256: '', placeholders: ['name', 'email'], uploaded_at: '2026-09-14', uploaded_by: '测试', reason: '' };
const templates = { modules: { ARCHIVE: '员工档案', VIOLATION: '违纪单' }, can_manage: true, can_create: true, can_upload: true, can_download: true,
  items: [{ id: 't1', version: 2, code: 'CARD', name: '员工信息表', module: 'ARCHIVE', module_label: '员工档案', status: 'PUBLISHED', status_label: '已发布',
    notes: '', published: file, files: [file] }] };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      posts.push({ url, body: JSON.parse(String(init.body)) });
      if (url.endsWith('/render')) return new Response(new Blob(['x']), { headers: { 'content-disposition': "attachment; filename*=UTF-8''a.docx" } });
      return new Response('{"id":"x","version":1}');
    }
    if (url.includes('/hr/policies/p1')) return new Response(JSON.stringify(policy));
    if (url.includes('/hr/policies')) return new Response(JSON.stringify(policies));
    if (url.includes('/check')) return new Response(JSON.stringify({ missing: ['邮箱'] }));
    if (url.includes('/hr/templates')) return new Response(JSON.stringify(templates));
    if (url.includes('/hr/archives')) return new Response(JSON.stringify({ items: [{ id: 'e1', values: { name: '测试张研发', employeeNo: 'TEST-E001' } }] }));
    return new Response('{"items":[]}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '66666666-6666-6666-6666-666666666666' });
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} }));
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('Policies', () => {
  it('shows the published text and publishes the draft as a new version', async () => {
    const posts = mockApi();
    render(<Policies />);
    fireEvent.click(await screen.findByRole('button', { name: /考勤管理制度/ }));
    expect(await screen.findByText('第五条 迟到三次以上按违纪处理。')).toBeTruthy();
    expect(screen.getByText('草稿（有未发布的修改）')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '发布新版本' }));
    fireEvent.change(screen.getByLabelText('版本号'), { target: { value: '2026 修订版' } });
    fireEvent.change(screen.getByLabelText('发布说明'), { target: { value: '办公会通过' } });
    fireEvent.click(screen.getByRole('button', { name: '发布' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/policies/p1/publish');
    expect(posts[0].body).toMatchObject({ version: 3, fields: { version_label: '2026 修订版', original_ids: ['o1'] } });
  });
});

describe('Templates', () => {
  it('warns about blank fields and generates with a POST', async () => {
    const posts = mockApi();
    render(<Templates />);
    await screen.findByRole('option', { name: '测试张研发 · TEST-E001' });
    fireEvent.change(screen.getByLabelText('员工'), { target: { value: 'e1' } });
    expect(await screen.findByText(/生成后会留空：邮箱/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '生成并下载' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/templates/t1/render');
    expect(posts[0].body).toMatchObject({ fields: { source_id: 'e1' } });
    expect(await screen.findByText(/文书已生成并下载/)).toBeTruthy();
  });
});
