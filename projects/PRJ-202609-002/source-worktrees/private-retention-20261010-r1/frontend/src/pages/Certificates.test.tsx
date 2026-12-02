import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Certificates } from './Certificates';

const person = { id: 'e1', code: 'TEST-E001', name: '测试张研发', department: '研发中心' };
const certificates = {
  can_create: true, can_export: true, expiring_days: 30,
  items: [{ id: 'c1', version: 2, employee: person, writable: true, editable: ['certificateType', 'expiresOn', 'notes'], can_upload: true, can_download: true,
    values: { certificateType: '职业资格证书', certificateNo: 'ZG-********123', issuingAuthority: '测试机关', issuedOn: '2024-01-01', expiresOn: '2026-09-30', notes: '' },
    expiry: { state: 'EXPIRING', label: '16 天后到期', days: 16 }, originals: [{ id: 'o1', filename: '证件.pdf', reason: '上传', size: 9 }] }],
};
const reminders = {
  items: [{ id: 'p1', version: 1, name: '证件到期', module: 'CERTIFICATE', days_before: 30, repeat_days: 7, in_app: true, email: true,
    notify_employee: true, accounts: ['u-reader'], emails: ['hr@example.com'], enabled: true }],
  modules: { CERTIFICATE: '证件', CONTRACT: '劳动合同' }, smtp: { configured: false, description: '尚未配置内网邮箱' }, can_manage: true, can_view_outbox: true,
};
const notices = { unread: 1, items: [{ id: 'n1', title: '测试张研发（TEST-E001）的职业资格证书将于2026-09-30到期', module: '证件', due_on: '2026-09-30',
  overdue: false, active: true, read: false, created_at: '2026-09-14T00:00:00Z' }] };

function mockApi() {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"x","version":1,"ok":true}'); }
    if (url.includes('/hr/certificates')) return new Response(JSON.stringify(certificates));
    if (url.includes('/hr/reminders')) return new Response(JSON.stringify(reminders));
    if (url.includes('/hr/notices')) return new Response(JSON.stringify(notices));
    if (url.includes('/people/directory')) return new Response(JSON.stringify({ items: [{ actor: 'u-reader', display_name: '测试读者', last_seen: '' },
      { actor: 'u-hr', display_name: '测试人事', last_seen: '' }] }));
    if (url.includes('/hr/dictionary')) return new Response(JSON.stringify({ can_manage: false, categories: [
      { category: 'CERTIFICATE_TYPE', items: [{ value: '职业资格证书' }, { value: '健康证' }] }] }));
    return new Response('{"items":[]}');
  }));
  vi.stubGlobal('crypto', { randomUUID: () => '55555555-5555-5555-5555-555555555555' });
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Certificates', () => {
  it('shows expiry state and edits only writable fields', async () => {
    const posts = mockApi();
    render(<Certificates />);
    const row = (await screen.findByText('ZG-********123')).closest('tr')!;
    expect(within(row).getByText('16 天后到期')).toBeTruthy();
    expect(await screen.findByLabelText('1 条未读')).toBeTruthy();
    fireEvent.click(within(row).getByRole('button', { name: '修改' }));
    expect(screen.queryByLabelText('证件号码')).toBeNull();
    fireEvent.change(screen.getByLabelText('到期日期'), { target: { value: '2028-09-30' } });
    fireEvent.change(screen.getByLabelText('办理原因'), { target: { value: '换证' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 2, fields: { id: 'c1', expiresOn: '2028-09-30' } });
    expect((posts[0].body as { fields: object }).fields).not.toHaveProperty('certificateNo');
  });

  it('marks a notice read', async () => {
    const posts = mockApi();
    render(<Certificates />);
    fireEvent.click(await screen.findByRole('button', { name: /我的提醒/ }));
    fireEvent.click(await screen.findByRole('button', { name: '标为已读' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/hr/notices/n1/read');
  });

  it('saves a reminder rule with accounts and e-mail list', async () => {
    const posts = mockApi();
    render(<Certificates />);
    fireEvent.click(await screen.findByRole('button', { name: '提醒规则' }));
    expect(await screen.findByText('尚未配置内网邮箱')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '修改' }));
    fireEvent.click(await screen.findByLabelText('测试人事'));
    fireEvent.change(screen.getByLabelText('收件邮箱（每行一个）'), { target: { value: 'hr@example.com\nboss@example.com' } });
    fireEvent.change(screen.getByLabelText('办理原因'), { target: { value: '增加接收人' } });
    fireEvent.click(screen.getByRole('button', { name: '保存规则' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ version: 1, fields: { id: 'p1', accounts: ['u-reader', 'u-hr'], emails: ['hr@example.com', 'boss@example.com'] } });
    expect((posts[0].body as { fields: object }).fields).not.toHaveProperty('version');
  });
});
