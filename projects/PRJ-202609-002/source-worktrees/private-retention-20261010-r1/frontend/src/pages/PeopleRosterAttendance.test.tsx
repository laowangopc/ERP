import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PeopleRoster, facts } from './PeopleRoster';
import { PeopleAttendance, aware, localTime } from './PeopleAttendance';

const profile = { roles: ['OPERATOR'], operator: true, reviewer: false, admin: false, mode: 'synthetic', employee: null };
const employee = { id: 'e1', version: 7, data: { code: 'TEST-E001', name: '测试张研发' } };
const shift = { id: 's1', version: 2, data: { active: true, history: [], fields: { code: 'BC-1', name: '白班', starts_at: '09:00', ends_at: '18:00', crosses_midnight: false,
  break_minutes: 60, standard_minutes: 480, grace_in_minutes: 0, grace_out_minutes: 0, is_flexible: false, timezone: 'UTC+08:00' } } };

function mockApi(extra: (url: string) => Response | null = () => null) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { posts.push({ url, body: JSON.parse(String(init.body)) }); return new Response('{"id":"n1"}'); }
    const special = extra(url);
    if (special) return special;
    if (url.includes('/roster/calendar')) return new Response(JSON.stringify({ employees: [{ employee, days: [
      { work_date: '2026-09-14', source: 'assignment', shift, plans: [{ id: 'p1', code: 'RP-1' }] }] }] }));
    if (url.includes('/roster/definitions/shift')) return new Response(JSON.stringify({ items: [shift] }));
    if (url.includes('/roster/employees')) return new Response(JSON.stringify({ items: [employee] }));
    return new Response('{"items":[]}');
  }));
  return posts;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('PeopleRoster', () => {
  it('summarises a plan the way the classic page did', () => {
    expect(facts({ status: 'approved', fields: { code: 'RP-1', work_date: '2026-09-14', reference: 'PB-1' }, basis: { shift } })).toBe(
      '计划班次时段：09:00 至 18:00，标准 480 分钟，休息 60 分钟；编号：RP-1；工作日：2026-09-14；班次或周排班：白班；状态：已核准；安排依据：PB-1');
  });

  it('adjusts one day from the calendar as a single-day plan with employee and shift versions', async () => {
    const posts = mockApi();
    render(<PeopleRoster profile={profile} />);
    const row = (await screen.findByRole('button', { name: 'RP-1' })).closest('tr')!;
    fireEvent.click(within(row).getByRole('button', { name: '调整这一天' }));
    const form = await screen.findByRole('form', { name: '新建单日调班' });
    await within(form).findByRole('option', { name: 'BC-1 · 白班' });
    await within(form).findByRole('option', { name: 'TEST-E001 · 测试张研发' });
    expect((within(form).getByLabelText('工作日') as HTMLInputElement).value).toBe('2026-09-14');
    fireEvent.change(within(form).getByLabelText('班次'), { target: { value: 's1' } });
    fireEvent.change(within(form).getByLabelText('安排依据编号'), { target: { value: 'TB-9' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '临时调班' } });
    fireEvent.click(within(form).getByLabelText('我已核对人员、日期和本次安排'));
    fireEvent.click(within(form).getByRole('button', { name: '确认新建单日调班' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/roster/plans/override');
    expect(posts[0].body).toMatchObject({ version: 0, fields: { employee_id: 'e1', employee_version: 7, work_date: '2026-09-14', is_day_off: false,
      shift_id: 's1', shift_version: 2, reference: 'TB-9' } });
  });
});

const day = { id: 'd1', version: 5, data: { work_date: '2026-09-14', timezone: 'UTC+08:00', status: 'draft', history: [], approved: null,
  proposal: { selected_ids: ['p1'], exclusions: [], break_mode: 'recorded_only', disposition: 'normal', absence_original_id: null, shortfall_reason: '', leave_links: [], extra_time_ids: [] } } };
const attendance = { record: day, employee: { id: 'e1', data: { code: 'TEST-E001', name: '测试张研发' } }, actions: ['edit', 'manual'], staff: true,
  punches: [{ id: 'p1', occurred_at: '2026-09-14T01:00:00Z', type: 'CLOCK_IN', source: 'account_clock', capture_day_id: 'd1' },
    { id: 'p2', occurred_at: '2026-09-14T10:00:00Z', type: 'CLOCK_OUT', source: 'account_clock', capture_day_id: 'd1' }],
  originals: [{ id: 'o1', filename: '考勤机导出.pdf' }],
  assessment: { needs_recheck: true, metrics: { status: 'present', worked_minutes: 480, issues: ['unclassified_raw_punches'] }, basis: null } };

describe('PeopleAttendance', () => {
  it('converts between wall-clock and instants per day time zone', () => {
    expect(localTime('2026-09-14T01:00:00Z', 'UTC+08:00')).toBe('2026-09-14T09:00:00');
    expect(aware('2026-09-14T09:00:00', 'UTC+08:00')).toBe('2026-09-14T09:00:00+08:00');
    expect(aware('2026-09-14T09:00:00', 'UTC')).toBe('2026-09-14T09:00:00Z');
  });

  it('requires a reason for each unselected punch of the day, then sends the classification', async () => {
    const posts = mockApi((url) => (url.includes('/attendance/d1/time-sources') ? new Response(JSON.stringify({ items: [] }))
      : url.includes('/attendance/d1') ? new Response(JSON.stringify(attendance)) : url.includes('/attendance?') ? new Response(JSON.stringify({ items: [] })) : null));
    render(<PeopleAttendance profile={profile} openId="d1" />);
    expect(await screen.findByText('本日原始打卡尚未逐条归类')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '核对本日事实' }));
    const form = screen.getByRole('form', { name: '核对原始事实与关联' });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '核对' } });
    fireEvent.click(within(form).getByLabelText('已对照原始记录核对，本次办理保留旧版本'));
    fireEvent.click(within(form).getByRole('button', { name: '确认核对原始事实与关联' }));
    expect(await within(form).findByText('本日每条未选用打卡都须填写排除原因。')).toBeTruthy();
    fireEvent.click(within(form).getByLabelText('选用 2026-09-14T18:00:00 · 下班'));
    fireEvent.click(within(form).getByRole('button', { name: '确认核对原始事实与关联' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].url).toBe('/api/erp/office/people/attendance/d1/actions/edit');
    expect(posts[0].body).toMatchObject({ version: 5, fields: { selected_ids: ['p1', 'p2'], exclusions: [], disposition: 'normal', absence_original_id: null, leave_links: [] } });
  });

  it('sends a manual punch as an offset-aware instant with its original', async () => {
    const posts = mockApi((url) => (url.includes('/attendance/d1') ? new Response(JSON.stringify(attendance)) : url.includes('/attendance?') ? new Response(JSON.stringify({ items: [] })) : null));
    render(<PeopleAttendance profile={profile} openId="d1" />);
    fireEvent.click(await screen.findByRole('button', { name: '凭依据补录' }));
    const form = screen.getByRole('form', { name: '凭依据补录' });
    fireEvent.change(within(form).getByLabelText('打卡类型'), { target: { value: 'CLOCK_OUT' } });
    fireEvent.change(within(form).getByLabelText('原始时刻'), { target: { value: '2026-09-14T18:30:00' } });
    fireEvent.change(within(form).getByLabelText('原件依据'), { target: { value: 'o1' } });
    fireEvent.change(within(form).getByLabelText('原件定位或补录依据'), { target: { value: '第 3 页' } });
    fireEvent.change(within(form).getByLabelText('办理说明'), { target: { value: '补录下班' } });
    fireEvent.click(within(form).getByLabelText('已对照原始记录核对，本次办理保留旧版本'));
    fireEvent.click(within(form).getByRole('button', { name: '确认凭依据补录' }));
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({ fields: { type: 'CLOCK_OUT', occurred_at: '2026-09-14T18:30+08:00', original_id: 'o1', source_ref: '第 3 页' } });
  });
});
