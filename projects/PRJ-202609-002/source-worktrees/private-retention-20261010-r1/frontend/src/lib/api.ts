/** Typed client for the workbench API. Mirrors app.js `api()` rules:
 *  same-origin JSON, CSRF header on writes, Chinese-only error text to users. */

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

const FALLBACK = '操作未完成，请刷新后重试。';
const hasChinese = (text: unknown): text is string => typeof text === 'string' && /[一-鿿]/.test(text);

export function csrfToken(): string {
  // The classic `const state` is reachable by name from any script, but is not window.state.
  const legacy = typeof state !== 'undefined' ? state : undefined;
  return legacy?.csrf || window.state?.csrf || '';
}

export async function request<T>(path: string, init: { body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  const write = init.body !== undefined;
  let response: Response;
  try {
    response = await fetch(path, {
      method: write ? 'POST' : 'GET',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
      body: write ? JSON.stringify(init.body) : undefined,
      signal: init.signal,
      credentials: 'same-origin',
    });
  } catch (error) {
    if ((error as Error).name === 'AbortError') throw error;
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    throw new ApiError(FALLBACK, response.status);
  }
  if (!response.ok) {
    if (response.status === 401) window.showLogin?.();
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(hasChinese(detail) ? detail : FALLBACK, response.status);
  }
  return data as T;
}

/* ------------------------------------------------------------ work items */
export type WorkDomain = 'shared' | 'finance' | 'admin' | 'legal' | 'people';
export type WorkStatus = 'pending' | 'in_progress' | 'waiting_approval' | 'completed' | 'blocked' | 'cancelled';
export type WorkPriority = 'low' | 'normal' | 'high';

export interface BusinessSource {
  available: boolean;
  kind?: 'reimbursement' | 'purchase';
  message?: string;
  needs_recheck?: boolean;
  current?: { code: string; title: string; amount: string };
}

export interface WorkItem {
  id: string;
  version: number;
  data: {
    title: string;
    domain: WorkDomain;
    status: WorkStatus;
    priority: WorkPriority;
    due_date: string | null;
    source: string;
    office_owner: { display_name: string };
    links: { business_source?: BusinessSource | null };
  };
}

export interface Page<T> {
  items: T[];
  next: string | null;
}

export function listWorkItems(query: { q?: string; before?: string }, signal?: AbortSignal): Promise<Page<WorkItem>> {
  const params = new URLSearchParams({ q: query.q ?? '' });
  if (query.before) params.set('before', query.before);
  return request<Page<WorkItem>>('/api/erp/office/work-items?' + params.toString(), { signal });
}

/* ------------------------------------------------------------ inventory */
export interface StockItem {
  id: string;
  version: number;
  quantity: string;
  count_pending: boolean;
  fields: {
    code: string; title: string; specification: string; unit: string; location: string;
    minimum?: string; target?: string; status?: string;
  };
}

export interface StockPage extends Page<StockItem> {
  can_manage: boolean;
}

export function listInventory(query: { q?: string; before?: string }, signal?: AbortSignal): Promise<StockPage> {
  const params = new URLSearchParams({ q: query.q ?? '' });
  if (query.before) params.set('before', query.before);
  return request<StockPage>('/api/erp/office/inventory/items?' + params.toString(), { signal });
}

/* ------------------------------------------------------------ business documents */
export interface BusinessRecord {
  id: string;
  kind: string;
  version: number;
  data: Record<string, unknown> & { status?: string; code?: string };
}

/** One page of a business document list (generic `/documents/<kind>` or a typed surface). */
export function listBusinessDocuments(collection: string, query: { q?: string; status?: string; before?: string },
                                      signal?: AbortSignal): Promise<Page<BusinessRecord>> {
  const params = new URLSearchParams({ q: query.q ?? '', status: query.status ?? '', limit: '50' });
  if (query.before) params.set('before', query.before);
  return request<Page<BusinessRecord>>(`${collection}?${params}`, { signal });
}

/* ------------------------------------------------------------ roles, grants, dictionary */
export type ScopeType = 'ALL' | 'DEPARTMENT' | 'EMPLOYEE' | 'PROJECT' | 'SELF';
export type FieldMode = 'HIDDEN' | 'MASKED' | 'READ' | 'WRITE';
export interface Grant {
  resource: string;
  actions: string[];
  scope: { type: ScopeType; values: string[] };
  fields: Record<string, FieldMode>;
}
export interface RoleData {
  code: string;
  name: string;
  enabled: boolean;
  grants: Grant[];
  members: { actors: string[]; employees: string[] };
}
export interface Role { id: string; version: number; data: RoleData; changes: number }
export interface CatalogResource {
  key: string;
  label: string;
  employee_scoped: boolean;
  actions: string[];
  fields: { key: string; label: string }[];
}
export interface AccessCatalog {
  resources: CatalogResource[];
  actions: Record<string, string>;
  scopes: Record<ScopeType, string>;
  field_modes: Record<FieldMode, string>;
}
export interface AccessMe { admin: boolean; roles: string[]; resources: Record<string, { actions: string[]; scopes: string[] }> }
export interface Principal { actor: string; display_name: string; last_seen: string }
export interface EmployeeRef { id: string; version: number; data: { code: string; name: string; department?: string; status?: string } }
export interface DictionaryCategory { category: string; label: string; version: number; items: { value: string; enabled: boolean }[] }

/** Writes use the classic command envelope: idempotency key, expected version, Chinese reason. */
export function command(fields: unknown, version: number, reason: string) {
  return { key: 'k-' + crypto.randomUUID(), version, reason, fields };
}

export const getAccessMe = (signal?: AbortSignal) => request<AccessMe>('/api/erp/office/access/me', { signal });
export const getAccessCatalog = (signal?: AbortSignal) => request<AccessCatalog>('/api/erp/office/access/catalog', { signal });
export const listRoles = (signal?: AbortSignal) => request<{ items: Role[] }>('/api/erp/office/access/roles', { signal });
export const saveRole = (data: RoleData, version: number, reason: string) =>
  request<Role>('/api/erp/office/access/roles', { body: command(data, version, reason) });
export const listPrincipals = (signal?: AbortSignal) => request<{ items: Principal[] }>('/api/erp/office/people/directory', { signal });
export const listEmployees = (signal?: AbortSignal) => request<{ items: EmployeeRef[] }>('/api/erp/office/people/employees?q=', { signal });
export const getDictionary = (signal?: AbortSignal) =>
  request<{ can_manage: boolean; categories: DictionaryCategory[] }>('/api/erp/office/hr/dictionary', { signal });
export const saveDictionary = (category: string, items: DictionaryCategory['items'], version: number, reason: string) =>
  request<DictionaryCategory>('/api/erp/office/hr/dictionary/' + encodeURIComponent(category), { body: command({ items }, version, reason) });

/* ------------------------------------------------------------ employee archive */
export interface ArchiveListItem { id: string; values: Record<string, string> }
export interface ArchiveField {
  key: string; label: string; group: string; mode: FieldMode; writable: boolean;
  locked: 'master' | 'computed' | null; movement_only: boolean; dictionary: string | null; sensitive: boolean;
}
export interface ArchiveEntry {
  record_key: string; version: number; changes: number; values: Record<string, string>;
  voided: { at: string; reason: string; actor: { display_name: string } } | null;
}
export interface ArchiveSection { key: 'BASE' | 'CONTACTS'; label: string; multiple: boolean; writable: boolean; fields: ArchiveField[]; entries: ArchiveEntry[] }
export interface ArchiveView { employee: { id: string } & Record<string, string>; sections: ArchiveSection[]; can_export: boolean }
export interface ImportReport {
  rows: { row: number; employee_no: string; name: string; fields: number; error: string }[];
  total: number; errors: number; employees: number; fields: number; applied?: boolean;
}

const ARCHIVES = '/api/erp/office/hr/archives';
export const listArchives = (q: string, signal?: AbortSignal) =>
  request<{ items: ArchiveListItem[]; truncated: boolean; can_import: boolean; can_export: boolean }>(
    ARCHIVES + '?q=' + encodeURIComponent(q), { signal });
export const getArchive = (id: string, signal?: AbortSignal) => request<ArchiveView>(ARCHIVES + '/' + encodeURIComponent(id), { signal });
export const saveArchive = (id: string, section: string, recordKey: string, values: Record<string, string>, version: number, reason: string) =>
  request<ArchiveView>(`${ARCHIVES}/${encodeURIComponent(id)}/${section}/${encodeURIComponent(recordKey)}`, { body: command({ values }, version, reason) });
export const voidContact = (id: string, recordKey: string, version: number, reason: string) =>
  request<ArchiveView>(`${ARCHIVES}/${encodeURIComponent(id)}/CONTACTS/${encodeURIComponent(recordKey)}/void`, { body: command({}, version, reason) });
export const archiveUrls = {
  list: (q: string) => ARCHIVES + '/export.xlsx?q=' + encodeURIComponent(q),
  one: (id: string) => `${ARCHIVES}/${encodeURIComponent(id)}/export.xlsx`,
  template: ARCHIVES + '/template.xlsx',
};

/** Excel import: raw file body, idempotency key and reason in headers (like other uploads). */
export async function importArchives(file: Blob, mode: 'check' | 'apply', reason: string): Promise<ImportReport> {
  let response: Response;
  try {
    response = await fetch(`${ARCHIVES}/import?mode=${mode}`, {
      method: 'POST', credentials: 'same-origin', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrfToken(),
        'X-Command-Key': 'k-' + crypto.randomUUID(), 'X-Change-Reason': encodeURIComponent(reason) },
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(typeof detail === 'string' && /[一-鿿]/.test(detail) ? detail : '导入未完成，请检查文件后重试。', response.status);
  }
  return data as ImportReport;
}

/* ------------------------------------------------------------ movements (异动) */
export interface MovementChange { field: string; label: string; before: string; after: string }
export interface MovementItem {
  id: string; version?: number; source: 'movement' | 'employment'; code: string; type: string; type_label: string;
  employee: { id: string; code: string; name: string; department: string };
  effective_on: string; status: string; status_label: string; changes: MovementChange[]; details: Record<string, string>;
  reason: string; note: string; actor: string; at: string; can_effect: boolean; can_cancel: boolean;
}
export interface MovementList {
  items: MovementItem[]; truncated: boolean; types: Record<string, string>; statuses: Record<string, string>;
  can_create: boolean; can_export: boolean;
}
export interface MovementDraft {
  type: string; employee_id: string; effective_on: string; values: Record<string, string>; details: Record<string, string>;
}
const MOVEMENTS = '/api/erp/office/hr/movements';
const query = (q: string, type: string, status: string) =>
  new URLSearchParams({ q, type, status }).toString();
export const listMovements = (q: string, type: string, status: string, signal?: AbortSignal) =>
  request<MovementList>(MOVEMENTS + '?' + query(q, type, status), { signal });
export const movementExportUrl = (q: string, type: string, status: string) => MOVEMENTS + '/export.xlsx?' + query(q, type, status);
export const createMovement = (draft: MovementDraft, reason: string) =>
  request<{ id: string; status: string; code: string }>(MOVEMENTS, { body: command(draft, 0, reason) });
export const actOnMovement = (id: string, action: 'effect' | 'cancel', version: number, reason: string) =>
  request<{ id: string; status: string }>(`${MOVEMENTS}/${encodeURIComponent(id)}/${action}`, { body: command({}, version, reason) });

/* ------------------------------------------------------------ ledgers (差旅差补、项目派驻) and allowance standards */
export interface LedgerField { key: string; label: string; mode: FieldMode; writable: boolean; sensitive: boolean }
export interface LedgerSection { key: string; label: string; resource: string; fields: LedgerField[] }
export interface LedgerRow {
  section: string; employee: { id: string; code: string; name: string; department: string };
  record_key: string; version: number; values: Record<string, string>; writable: boolean; voided: { reason: string } | null;
}
export interface LedgerList {
  group: string; label: string; sections: LedgerSection[]; items: LedgerRow[]; truncated: boolean; can_create: boolean; can_export: boolean;
}
const LEDGERS = '/api/erp/office/hr/ledgers/';
export const listLedger = (group: string, section: string, q: string, signal?: AbortSignal) =>
  request<LedgerList>(LEDGERS + group + '?' + new URLSearchParams({ section, q }), { signal });
export const ledgerExportUrl = (group: string, section: string, q: string) => LEDGERS + group + '/export.xlsx?' + new URLSearchParams({ section, q });
export const saveLedgerRow = (group: string, section: string, employee: string, recordKey: string, values: Record<string, string>, version: number, reason: string) =>
  request<{ id: string; version: number }>(`${LEDGERS}${group}/${section}/${encodeURIComponent(employee)}/${encodeURIComponent(recordKey)}`,
    { body: command({ values }, version, reason) });
export const voidLedgerRow = (group: string, section: string, employee: string, recordKey: string, version: number, reason: string) =>
  request<{ id: string }>(`${LEDGERS}${group}/${section}/${encodeURIComponent(employee)}/${encodeURIComponent(recordKey)}/void`,
    { body: command({}, version, reason) });

export interface AllowanceStandard {
  id: string; version: number; allowance_type: string; region: string; personnel_level: string; unit: string; amount: string;
  effective_from: string; effective_to: string | null; enabled: boolean; notes: string; changes: number;
}
export interface StandardList { items: AllowanceStandard[]; types: Record<string, string>; units: Record<string, string>; can_manage: boolean; can_export: boolean }
export interface Applicable {
  employee: { id: string; code: string; name: string }; on: string; city: string; personnel_level: string; basis: string;
  standards: AllowanceStandard[];
  adjustments: { section: string; label: string; effective_on: string; non_payment_area: string; adjustments: Record<string, string>; details: string }[];
}
const TRAVEL = '/api/erp/office/hr/travel';
export const listStandards = (signal?: AbortSignal) => request<StandardList>(TRAVEL + '/standards', { signal });
export const standardsExportUrl = TRAVEL + '/standards/export.xlsx';
export const saveStandard = (value: Omit<AllowanceStandard, 'id' | 'version' | 'changes'> & { id?: string }, version: number, reason: string) =>
  request<{ id: string; version: number }>(TRAVEL + '/standards', { body: command(value, version, reason) });
export const getApplicable = (employee: string, on: string, city: string, signal?: AbortSignal) =>
  request<Applicable>(`${TRAVEL}/applicable/${encodeURIComponent(employee)}?` + new URLSearchParams({ on, city }), { signal });

/* ------------------------------------------------------------ 奖惩管理、违纪单 */
export interface PersonRef { id: string; code: string; name: string; department: string }
export interface RewardItem { id: string; version: number; employee: PersonRef; values: Record<string, string>; writable: boolean; editable: string[] }
export interface PunishmentItem { id: string; employee: PersonRef; type: string; title: string; occurred_on: string; grade: string; code: string; delivered: boolean }
export interface RewardList { rewards: RewardItem[]; punishments: PunishmentItem[]; can_create: boolean; can_export: boolean }
export interface RewardDraft {
  id?: string; employee_id?: string; rewardType: string; title: string; reason: string; awardedOn: string; documentNo: string; amount: string; notes: string;
}
const HR = '/api/erp/office/hr';
export const listRewards = (q: string, signal?: AbortSignal) => request<RewardList>(HR + '/rewards?' + new URLSearchParams({ q }), { signal });
export const rewardsExportUrl = (q: string) => HR + '/rewards/export.xlsx?' + new URLSearchParams({ q });
export const saveReward = (draft: RewardDraft, version: number, reason: string) =>
  request<{ id: string; version: number }>(HR + '/rewards', { body: command(draft, version, reason) });
export const voidReward = (id: string, version: number, reason: string) =>
  request<{ id: string }>(`${HR}/rewards/${encodeURIComponent(id)}/void`, { body: command({}, version, reason) });

export interface ViolationActor { username: string; display_name: string }
export interface ViolationItem {
  id: string; version: number; code: string; employee: PersonRef;
  title: string; facts: string; occurredOn: string; typeCode: string; grade: string; ruleReferences: string; decisionReason: string;
  status: 'DRAFT' | 'HR_REVIEW' | 'RETURNED' | 'CONFIRMED' | 'VOIDED'; status_label: string;
  reviews: { at: string; actor: ViolationActor; action: 'APPROVE' | 'RETURN'; comment: string }[];
  deliveries: { at: string; actor: ViolationActor; method: string; delivered_on: string; result: string; result_label: string; notes: string; original_ids: string[] }[];
  originals: { id: string; filename: string; reason: string; size: number; error?: string | null }[];
  created_by: string; created_at: string; void_reason: string;
  can_edit: boolean; can_submit: boolean; can_review: boolean; can_deliver: boolean; can_download: boolean;
}
export interface ViolationList {
  items: ViolationItem[]; statuses: Record<string, string>; grades: string[]; results: Record<string, string>; can_create: boolean;
}
export type ViolationDraft = Pick<ViolationItem, 'title' | 'facts' | 'occurredOn' | 'typeCode' | 'grade' | 'ruleReferences' | 'decisionReason'> & {
  id?: string; employee_id?: string;
};
export type ViolationAction = 'submit' | 'approve' | 'return' | 'deliver' | 'void';
export const listViolations = (q: string, status: string, signal?: AbortSignal) =>
  request<ViolationList>(HR + '/violations?' + new URLSearchParams({ q, status }), { signal });
export const saveViolation = (draft: ViolationDraft, version: number, reason: string) =>
  request<{ id: string; version: number }>(HR + '/violations', { body: command(draft, version, reason) });
export const actOnViolation = (id: string, action: ViolationAction, version: number, reason: string, fields: Record<string, unknown> = {}) =>
  request<{ id: string; version: number }>(`${HR}/violations/${encodeURIComponent(id)}/${action}`, { body: command(fields, version, reason) });
export const violationOriginalUrl = (id: string, originalId: string) =>
  `${HR}/violations/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;

/** 签收回执等原件：raw body; key, version, file name and reason in headers. */
export async function uploadViolationOriginal(id: string, file: File, version: number, reason: string): Promise<ViolationItem> {
  let response: Response;
  try {
    response = await fetch(`${HR}/violations/${encodeURIComponent(id)}/originals`, {
      method: 'POST', credentials: 'same-origin', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrfToken(), 'X-Command-Key': 'k-' + crypto.randomUUID(),
        'X-Record-Version': String(version), 'X-File-Name': encodeURIComponent(file.name), 'X-Change-Reason': encodeURIComponent(reason) },
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(typeof detail === 'string' && /[一-鿿]/.test(detail) ? detail : '上传未完成，请检查文件后重试。', response.status);
  }
  return data as ViolationItem;
}

/* ------------------------------------------------------------ 证件台账、到期提醒 */
export interface CertificateItem {
  id: string; version: number; employee: PersonRef; values: Record<string, string>;
  expiry: { state: 'NONE' | 'EXPIRED' | 'EXPIRING' | 'VALID'; label: string; days: number | null };
  originals: { id: string; filename: string; reason: string; size: number; error?: string | null }[];
  writable: boolean; editable: string[]; can_upload: boolean; can_download: boolean;
}
export interface CertificateList { items: CertificateItem[]; can_create: boolean; can_export: boolean; expiring_days: number }
export interface CertificateDraft {
  id?: string; employee_id?: string; certificateType: string; certificateNo: string; issuingAuthority: string; issuedOn: string; expiresOn: string; notes: string;
}
export const listCertificates = (q: string, status: string, signal?: AbortSignal) =>
  request<CertificateList>(HR + '/certificates?' + new URLSearchParams({ q, status }), { signal });
export const certificatesExportUrl = (q: string, status: string) => HR + '/certificates/export.xlsx?' + new URLSearchParams({ q, status });
export const saveCertificate = (draft: CertificateDraft, version: number, reason: string) =>
  request<{ id: string; version: number }>(HR + '/certificates', { body: command(draft, version, reason) });
export const voidCertificate = (id: string, version: number, reason: string) =>
  request<{ id: string }>(`${HR}/certificates/${encodeURIComponent(id)}/void`, { body: command({}, version, reason) });
export const certificateOriginalUrl = (id: string, originalId: string) =>
  `${HR}/certificates/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;

/** Raw-body upload shared by 违纪单回执 and 证件原件. */
export async function uploadOriginal(path: string, file: File, version: number, reason: string): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: 'POST', credentials: 'same-origin', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrfToken(), 'X-Command-Key': 'k-' + crypto.randomUUID(),
        'X-Record-Version': String(version), 'X-File-Name': encodeURIComponent(file.name), 'X-Change-Reason': encodeURIComponent(reason) },
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(typeof detail === 'string' && /[一-鿿]/.test(detail) ? detail : '上传未完成，请检查文件后重试。', response.status);
  }
  return data;
}
export const uploadCertificateOriginal = (id: string, file: File, version: number, reason: string) =>
  uploadOriginal(`${HR}/certificates/${encodeURIComponent(id)}/originals`, file, version, reason);

export interface ReminderPolicy {
  id?: string; version?: number; name: string; module: 'CERTIFICATE' | 'CONTRACT'; days_before: number; repeat_days: number;
  in_app: boolean; email: boolean; notify_employee: boolean; accounts: string[]; emails: string[]; enabled: boolean;
}
export interface SmtpState { configured: boolean; description: string }
export interface ReminderSettings {
  items: (ReminderPolicy & { id: string; version: number })[]; modules: Record<string, string>; smtp: SmtpState;
  can_manage: boolean; can_view_outbox: boolean;
}
export interface MailItem {
  id: string; employee: { name: string; code: string }; module: string; label: string; recipient: string; due_on: string;
  status: string; status_label: string; created_at: string; sent_at: string; error: string;
}
export interface NoticeItem { id: string; title: string; module: string; due_on: string; overdue: boolean; active: boolean; read: boolean; created_at: string }
export const getReminders = (signal?: AbortSignal) => request<ReminderSettings>(HR + '/reminders', { signal });
export const saveReminderPolicy = (value: ReminderPolicy, version: number, reason: string) =>
  request<{ id: string; version: number }>(HR + '/reminders/policies', { body: command(value, version, reason) });
export const runReminders = () => request<Record<string, number>>(HR + '/reminders/run', { body: {} });
export const listOutbox = (status: string, signal?: AbortSignal) =>
  request<{ items: MailItem[]; statuses: Record<string, string>; smtp: SmtpState }>(HR + '/reminders/outbox?' + new URLSearchParams({ status }), { signal });
export const listNotices = (signal?: AbortSignal) => request<{ items: NoticeItem[]; unread: number }>(HR + '/notices', { signal });
export const readNotice = (id: string) => request<{ ok: boolean }>(`${HR}/notices/${encodeURIComponent(id)}/read`, { body: {} });

/* ------------------------------------------------------------ 制度库 */
export interface PolicyVersion {
  title: string; category: string; summary: string; content: string; version_label: string; effective_on: string;
  original_ids: string[]; published_at: string; published_by: string; note: string;
}
export interface PolicyListItem {
  id: string; version: number; status: 'DRAFT' | 'PUBLISHED' | 'RETIRED'; status_label: string; title: string; category: string; summary: string;
  version_label: string; effective_on: string; has_draft_changes: boolean;
}
export interface PolicyOriginal { id: string; filename: string; reason: string; size: number; error?: string | null }
export interface PolicyDetail {
  id: string; version: number; status: PolicyListItem['status']; status_label: string; can_edit: boolean;
  current: (PolicyVersion & { originals: PolicyOriginal[] }) | null;
  draft?: { title: string; category: string; summary: string; content: string }; draft_changed?: boolean; originals?: PolicyOriginal[];
  versions?: { version_label: string; effective_on: string; title: string; published_at: string; published_by: string; note: string }[];
}
const POLICIES = HR + '/policies';
export const listPolicies = (q: string, signal?: AbortSignal) =>
  request<{ items: PolicyListItem[]; can_edit: boolean; categories: string[] }>(POLICIES + '?' + new URLSearchParams({ q }), { signal });
export const getPolicy = (id: string, signal?: AbortSignal) => request<PolicyDetail>(`${POLICIES}/${encodeURIComponent(id)}`, { signal });
export const savePolicy = (value: { id?: string; title: string; category: string; summary: string; content: string }, version: number, reason: string) =>
  request<{ id: string; version: number }>(POLICIES, { body: command(value, version, reason) });
export const actOnPolicy = (id: string, action: 'publish' | 'retire', version: number, reason: string, fields: Record<string, unknown> = {}) =>
  request<{ id: string; version: number }>(`${POLICIES}/${encodeURIComponent(id)}/${action}`, { body: command(fields, version, reason) });
export const uploadPolicyOriginal = (id: string, file: File, version: number, reason: string) =>
  uploadOriginal(`${POLICIES}/${encodeURIComponent(id)}/originals/upload`, file, version, reason);
export const policyOriginalUrl = (id: string, originalId: string) => `${POLICIES}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;

/* ------------------------------------------------------------ 文书模板 */
export interface TemplateFile {
  id: string; filename: string; format: 'DOCX' | 'XLSX'; size: number; sha256: string; placeholders: string[];
  uploaded_at: string; uploaded_by: string; reason: string;
}
export interface TemplateItem {
  id: string; version: number; code: string; name: string; module: 'ARCHIVE' | 'VIOLATION'; module_label: string;
  status: 'DRAFT' | 'PUBLISHED' | 'DISABLED'; status_label: string; notes: string; published: TemplateFile | null; files: TemplateFile[];
}
export interface TemplateList {
  items: TemplateItem[]; modules: Record<string, string>; can_manage: boolean; can_create: boolean; can_upload: boolean; can_download: boolean;
}
const TEMPLATES = HR + '/templates';
export const listTemplates = (signal?: AbortSignal) => request<TemplateList>(TEMPLATES, { signal });
export const templateFields = (module: string, signal?: AbortSignal) =>
  request<{ items: { key: string; label: string }[] }>(TEMPLATES + '/fields?' + new URLSearchParams({ module }), { signal });
export const saveTemplate = (value: { id?: string; code: string; name: string; module: string; notes: string }, version: number, reason: string) =>
  request<{ id: string; version: number }>(TEMPLATES, { body: command(value, version, reason) });
export const actOnTemplate = (id: string, action: 'publish' | 'disable', version: number, reason: string, fields: Record<string, unknown> = {}) =>
  request<{ id: string; version: number }>(`${TEMPLATES}/${encodeURIComponent(id)}/${action}`, { body: command(fields, version, reason) });
export const uploadTemplateFile = (id: string, file: File, version: number, reason: string) =>
  uploadOriginal(`${TEMPLATES}/${encodeURIComponent(id)}/files/upload`, file, version, reason);
export const templateFileUrl = (id: string, fileId: string) => `${TEMPLATES}/${encodeURIComponent(id)}/files/${encodeURIComponent(fileId)}`;
export const checkTemplate = (id: string, sourceId: string, signal?: AbortSignal) =>
  request<{ missing: string[] }>(`${TEMPLATES}/${encodeURIComponent(id)}/check?` + new URLSearchParams({ source_id: sourceId }), { signal });

/** Generate a filled document and hand it to the browser as a download. */
export async function generateDocument(id: string, sourceId: string, fallbackName: string): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${TEMPLATES}/${encodeURIComponent(id)}/render`, {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
      body: JSON.stringify(command({ source_id: sourceId }, 0, '生成文书')),
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(typeof detail === 'string' && /[一-鿿]/.test(detail) ? detail : '生成未完成，请稍后重试。', response.status);
  }
  const match = /filename\*=UTF-8''([^;]+)/.exec(response.headers.get('content-disposition') ?? '');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = match ? decodeURIComponent(match[1]) : fallbackName;
  document.body.appendChild(link);
  link.click();
  // Removing the link or revoking the URL at once can lose the file name in some browsers.
  setTimeout(() => { link.remove(); URL.revokeObjectURL(url); }, 1000);
}

/* ------------------------------------------------------------ 人员与薪资 · 假勤事项 */
export interface PeopleProfile {
  roles: string[]; operator: boolean; reviewer: boolean; admin: boolean; mode: string;
  employee: { id: string; data: { code: string; name: string } } | null;
}
export interface TimeRecord {
  id: string; version: number;
  data: {
    code: string; category: 'leave' | 'overtime' | 'attendance_correction'; status: string; starts_on: string; ends_on: string;
    quantity: string; unit: string; actual_quantity?: string | null; request_reference?: string; note?: string;
    policy_links?: { policy_id: string; policy_version: number; clause: number; stage: string }[];
    history?: { on: string; action: string; actor?: string; actor_identity?: { display_name?: string }; note?: string }[];
  };
}
export interface TimeEmployee { id: string; data: { code: string; name: string; status?: string } }
export interface TimeDetail {
  record: TimeRecord; employee: TimeEmployee; actions: string[]; staff: boolean;
  originals: ({ id: string; filename: string; reason: string; office_employee_visible?: boolean } | { id?: string; error: string })[];
  policy?: {
    fingerprint: string; needs_recheck: boolean;
    sources: { stage: string; citation: { title: string; heading: string }; problems: string[] }[];
    requirements: { stage: string; material: string; status: string; policy_id: string; clause: number }[];
  } | null;
}
export interface PeoplePolicy { id: string; version: number; title: string; clauses: { number: number; heading: string }[] }
const PEOPLE = '/api/erp/office/people';
export const listTime = (q: string, status: string, signal?: AbortSignal) =>
  request<{ items: { record: TimeRecord; employee: TimeEmployee }[] }>(PEOPLE + '/time?' + new URLSearchParams({ q, status }), { signal });
export const getTime = (id: string, signal?: AbortSignal) => request<TimeDetail>(`${PEOPLE}/time/${encodeURIComponent(id)}`, { signal });
export const listTimeEmployees = (signal?: AbortSignal) => request<{ items: TimeEmployee[] }>(PEOPLE + '/employees', { signal });
export const listPeoplePolicies = (signal?: AbortSignal) => request<{ items: PeoplePolicy[] }>(PEOPLE + '/policies', { signal });
export const createTime = (fields: Record<string, unknown>, reason: string) => request<{ id: string }>(PEOPLE + '/time', { body: command(fields, 0, reason) });
export const timeAction = (id: string, action: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(`${PEOPLE}/time/${encodeURIComponent(id)}/actions/${action}`, { body: command(fields, version, reason) });
export const listTimeReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; audience: string }[] }>(`${PEOPLE}/time/${encodeURIComponent(id)}/reports`, { signal });
export const saveTimeReport = (id: string, version: number, reason: string) =>
  request<{ id: string }>(`${PEOPLE}/time/${encodeURIComponent(id)}/reports`, { body: command({}, version, reason) });
export const timeOriginalUrl = (id: string, originalId: string) => `${PEOPLE}/time/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const timeReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') =>
  `${PEOPLE}/time/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const uploadTimeOriginal = (id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${PEOPLE}/time/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);
export async function uploadPeopleOriginal(path: string, file: File, version: number, reason: string, employeeVisible: boolean | null, extra: Record<string, string> = {}): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: 'POST', credentials: 'same-origin', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrfToken(), 'X-Command-Key': 'k-' + crypto.randomUUID(),
        'X-Record-Version': String(version), 'X-File-Name': encodeURIComponent(file.name), 'X-Change-Reason': encodeURIComponent(reason),
        ...(employeeVisible === null ? {} : { 'X-Employee-Visible': String(employeeVisible) }), ...extra },
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(typeof detail === 'string' && /[一-鿿]/.test(detail) ? detail : '原件未保存，请刷新后核对。', response.status);
  }
  return data;
}

/* ------------------------------------------------------------ 人员与薪资 · 假额与请假归属 */
export interface LeaveBalance { approved_days: string; used_days: string; reserved_days: string; available_days: string; verified?: boolean; ledger_remaining_days?: string }
export interface LeaveAccount {
  id: string; version: number;
  data: {
    code: string; label: string; status: 'draft' | 'approved' | 'closed'; starts_on: string; ends_on: string; opening_days?: string; reference?: string;
    allocations?: Record<string, { state: string; days: string }>; exclusions?: Record<string, { state: string }>;
    credits: { id: string; on: string; kind: string; days: string; reference: string }[];
    history: { on: string; action: string; actor?: string; actor_identity?: { display_name?: string }; note?: string }[];
  };
}
export interface LeaveSource {
  request_id: string; source_version: number; quantity: string; disposition: string; account_days?: string; basis_note?: string; problems: string[];
  source: { data: { code: string; starts_on: string; ends_on: string; status: string } } | null;
  peers: { account_id: string; code: string; days: string; stage: string }[];
}
export interface LeaveDetail {
  record: LeaveAccount; employee: TimeEmployee; balance: LeaveBalance; actions: string[]; staff: boolean; allocation_open: boolean;
  issues: string[]; fingerprint: string; sources: LeaveSource[];
  originals: ({ id: string; filename: string; reason: string; office_employee_visible?: boolean } | { id?: string; error: string })[];
}
const LEAVE = PEOPLE + '/leave-balances';
export const listLeave = (q: string, year: string, signal?: AbortSignal) =>
  request<{ items: { record: LeaveAccount; employee: TimeEmployee; balance: LeaveBalance; allocation_open: boolean }[] }>(
    LEAVE + '?' + new URLSearchParams(year ? { q, year } : { q }), { signal });
export const getLeave = (id: string, signal?: AbortSignal) => request<LeaveDetail>(`${LEAVE}/${encodeURIComponent(id)}`, { signal });
export const leaveAction = (id: string | null, action: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(id ? `${LEAVE}/${encodeURIComponent(id)}/actions/${action}` : LEAVE, { body: command(fields, version, reason) });
export const listLeaveReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; audience: string }[] }>(`${LEAVE}/${encodeURIComponent(id)}/reports`, { signal });
export const saveLeaveReport = (id: string, version: number, reason: string) =>
  request<{ id: string }>(`${LEAVE}/${encodeURIComponent(id)}/reports`, { body: command({}, version, reason) });
export const leaveOriginalUrl = (id: string, originalId: string) => `${LEAVE}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const leaveReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${LEAVE}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
/** Same raw-body upload as 假勤事项, for a leave account. */
export const uploadLeaveOriginal = (id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${LEAVE}/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ 人员与薪资 · 排班 */
export interface ShiftFields {
  code: string; name: string; starts_at: string; ends_at: string; crosses_midnight: boolean; break_minutes: number; standard_minutes: number;
  grace_in_minutes: number; grace_out_minutes: number; is_flexible: boolean; timezone: string;
}
export interface ScheduleFields { code: string; name: string; working_days: number[]; shift_id: string | null; shift_version?: number | null }
export interface RosterDefinition<F = ShiftFields | ScheduleFields> {
  id: string; version: number;
  data: { fields: F; active: boolean; reason?: string; history: { at: string; actor: { display_name: string }; reason: string; previous: RosterPlanData }[] };
}
export interface RosterPlanData {
  status?: string; fields: Record<string, unknown> & { code?: string; name?: string; starts_on?: string; ends_on?: string; work_date?: string; reference?: string; working_days?: number[] };
  basis?: { employee?: { data: { code: string; name: string } }; schedule?: { data: { fields: ScheduleFields; shift_snapshot?: { data: { fields: ShiftFields } } } }; shift?: { data: { fields: ShiftFields } } };
  replaces_id?: string; replaced_by?: string;
  history?: { at: string; action: string; actor?: { display_name: string }; reason?: string; previous?: RosterPlanData }[];
}
export interface RosterPlan { id: string; version: number; data: RosterPlanData & { status: string; fields: RosterPlanData['fields'] & { code: string } } }
export interface RosterDay {
  work_date: string; source: string; holiday?: boolean; is_day_off?: boolean; shift?: { data: { fields: ShiftFields } } | null;
  plans: { id: string; code: string; version?: number }[];
}
export interface RosterEmployee { id: string; version: number; data: { code: string; name: string } }
const ROSTER = PEOPLE + '/roster';
export const rosterCalendar = (starts_on: string, ends_on: string, q: string, signal?: AbortSignal) =>
  request<{ employees: { employee: RosterEmployee; days: RosterDay[] }[] }>(ROSTER + '/calendar?' + new URLSearchParams({ starts_on, ends_on, q }), { signal });
export const rosterDefinitions = (kind: 'shift' | 'schedule', q = '', signal?: AbortSignal) =>
  request<{ items: RosterDefinition[] }>(`${ROSTER}/definitions/${kind}?` + new URLSearchParams({ q }), { signal });
export const rosterDefinition = (kind: string, id: string, signal?: AbortSignal) =>
  request<{ record: RosterDefinition; operator: boolean }>(`${ROSTER}/definitions/${kind}/${encodeURIComponent(id)}`, { signal });
export const rosterPlans = (kind: string, q: string, status: string, signal?: AbortSignal) =>
  request<{ items: { record: RosterPlan }[] }>(ROSTER + '/plans?' + new URLSearchParams({ q, kind, status }), { signal });
export const rosterPlan = (kind: string, id: string, signal?: AbortSignal) =>
  request<{ record: RosterPlan; actions: string[]; staff: boolean }>(`${ROSTER}/plans/${kind}/${encodeURIComponent(id)}`, { signal });
export const rosterEmployees = (q = '', signal?: AbortSignal) => request<{ items: RosterEmployee[] }>(ROSTER + '/employees?' + new URLSearchParams({ q }), { signal });
export const rosterWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(ROSTER + path, { body: command(fields, version, reason) });
export const rosterReports = (before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; starts_on: string; ends_on: string; audience: string }[]; next?: string }>(
    ROSTER + '/reports' + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const rosterReportUrl = (id: string, format: 'xlsx' | 'html') => `${ROSTER}/reports/${encodeURIComponent(id)}/${format}`;

/* ------------------------------------------------------------ 人员与薪资 · 打卡与日考勤 */
export interface AttendanceMetrics {
  status: string; worked_minutes?: number | null; late_minutes?: number; early_leave_minutes?: number; short_seconds?: number; candidate_overtime_seconds?: number;
  explicit_break_seconds?: number; configured_break_seconds?: number; inter_session_gap_seconds?: number; issues: string[];
}
export interface AttendanceDay {
  id: string; version: number;
  data: {
    work_date: string; timezone: string; status: string;
    proposal: { selected_ids: string[]; exclusions: { punch_id: string; reason: string }[]; break_mode: string; disposition: string; absence_original_id?: string | null;
      shortfall_reason: string; leave_links: { time_request_id: string; days: string; starts_at?: string | null; ends_at?: string | null }[]; extra_time_ids: string[] };
    approved?: { version: number; at: string; metrics: AttendanceMetrics } | null;
    history: { at: string; action: string; actor?: { display_name: string }; reason?: string; previous_version?: number }[];
  };
}
export interface AttendancePunch { id: string; occurred_at: string; type: string; source: string; original_id?: string | null; capture_day_id: string }
export interface AttendanceDetail {
  record: AttendanceDay; employee: TimeEmployee; actions: string[]; staff: boolean; punches: AttendancePunch[];
  originals: ({ id: string; filename: string } | { id?: string; error: string })[];
  assessment: { metrics?: AttendanceMetrics | null; source_error?: string; needs_recheck: boolean;
    basis?: { roster: RosterDay & { shift?: { data: { fields: ShiftFields } } | null }; leave_links: { code: string; days?: string; actual_quantity?: string; time_request_id: string; category?: string }[];
      extra_time: { code: string; actual_quantity?: string; time_request_id: string; category?: string }[] } | null };
}
export interface AttendanceSource { time_request_id: string; code: string; category: string; actual_quantity: string }
const ATTENDANCE = PEOPLE + '/attendance';
export const listAttendance = (starts_on: string, ends_on: string, q: string, status: string, signal?: AbortSignal) =>
  request<{ items: { id: string; employee: TimeEmployee; work_date: string; status: string; metrics?: AttendanceMetrics | null; source_error?: string; needs_recheck?: boolean }[] }>(
    ATTENDANCE + '?' + new URLSearchParams({ starts_on, ends_on, q, status }), { signal });
export const getAttendance = (id: string, signal?: AbortSignal) => request<AttendanceDetail>(`${ATTENDANCE}/${encodeURIComponent(id)}`, { signal });
export const attendanceSources = (id: string, signal?: AbortSignal) =>
  request<{ items: AttendanceSource[]; blocked?: { time_request_id: string; reason: string }[] }>(`${ATTENDANCE}/${encodeURIComponent(id)}/time-sources`, { signal });
export const attendanceWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(ATTENDANCE + path, { body: command(fields, version, reason) });
export const attendanceReports = (before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; audience: string; filter: { starts_on: string; ends_on: string } }[]; next?: string }>(
    ATTENDANCE + '/reports' + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const attendanceReportUrl = (id: string, format: 'xlsx' | 'html') => `${ATTENDANCE}/reports/${encodeURIComponent(id)}/${format}`;
export const attendanceOriginalUrl = (dayId: string, originalId: string) => `${ATTENDANCE}/${encodeURIComponent(dayId)}/originals/${encodeURIComponent(originalId)}`;
export async function uploadAttendanceOriginal(id: string, file: File, version: number, reason: string): Promise<unknown> {
  return uploadPeopleOriginal(`${ATTENDANCE}/${encodeURIComponent(id)}/originals`, file, version, reason, null);
}

/* ------------------------------------------------------------ 人员与薪资 · 绩效与发展 */
export interface PerfCompetency { code: string; name: string; weight: string | number }
export interface PerfBand { grade: string; name: string; minimum: string | number }
export interface PerfCycleFields {
  code: string; name: string; starts_on: string; ends_on: string; goal_due: string; self_due: string; manager_due: string;
  kpi_weight: number; competency_weight: number; achievement_cap: number; max_scale: number; include_self_review?: boolean;
  competencies: PerfCompetency[]; bands: PerfBand[];
}
export interface PerfCycle { id: string; version: number; data: { status: string; fields: PerfCycleFields; history?: { at: string; action: string; reason: string }[] } }
export interface PerfGoal {
  id: string; title: string; description?: string; unit: string; direction: string; target: string | number; baseline?: string | number | null;
  weight: string | number; due_on: string;
}
export interface PerfReview {
  ratings: { code: string; score: string | number; comment: string }[]; strengths: string; improvements: string; development_plan: string; comment: string;
  original_ids: string[];
}
export interface PerfCaseData {
  status: string; round: number; employee_id: string; cycle_id: string; manager_actor: string; final_actor: string;
  assignment: { manager: { display_name: string }; final: { display_name: string } };
  goals: PerfGoal[]; goal_exclusions: { goal_id: string; reason: string }[];
  self_review?: { input: PerfReview } | null; manager_review?: { input: PerfReview } | null;
  published?: { version: number; score: { overall: string | number; raw_grade: string }; final_grade: string; manager_input?: PerfReview } | null;
  history: { at: string; action: string; actor?: { display_name: string }; reason?: string; previous_version: number;
    previous: { status: string; round: number; goals: PerfGoal[]; published?: { final_grade: string } | null } }[];
}
export interface PerfCase { id: string; version: number; data: PerfCaseData }
export interface PerfCaseDetail {
  record: PerfCase; employee: TimeEmployee; cycle: { fields: PerfCycleFields }; actions: string[]; mode: 'self' | 'management';
  check: {
    basis?: { goals: { goal: PerfGoal; observation?: { value: string; original_id: string } | null; achievement: number | null }[] } | null;
    kpi?: { scored_goals: number; unscored_goals: number } | null; problems?: string[]; published_ready?: boolean; self_review_current?: boolean;
  };
  originals: ({ id: string; filename: string; employee_visible?: boolean } | { id?: string; error: string })[];
}
const PERF = PEOPLE + '/performance';
export const perfProfile = (signal?: AbortSignal) => request<PeopleProfile>(PERF + '/profile', { signal });
export const perfCycles = (q: string, signal?: AbortSignal) => request<{ items: PerfCycle[] }>(PERF + '/cycles?' + new URLSearchParams({ q }), { signal });
export const perfCycle = (id: string, signal?: AbortSignal) => request<{ record: PerfCycle; actions: string[] }>(`${PERF}/cycles/${encodeURIComponent(id)}`, { signal });
export const perfCases = (q: string, cycleId: string, signal?: AbortSignal) =>
  request<{ items: (PerfCase & { employee: TimeEmployee; cycle_name: string; published_grade?: string | null })[] }>(
    PERF + '/cases?' + new URLSearchParams(cycleId ? { q, cycle_id: cycleId } : { q }), { signal });
export const perfCase = (id: string, signal?: AbortSignal) => request<PerfCaseDetail>(`${PERF}/cases/${encodeURIComponent(id)}`, { signal });
export const perfAccess = (id: string, signal?: AbortSignal) =>
  request<{ mode: string; actions: string[] }>(`${PERF}/cases/${encodeURIComponent(id)}/access`, { signal });
export const perfCheckins = (id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; occurred_on: string; goal_id: string; goal: { title: string; unit: string }; value: string; reference: string; original_id: string }[]; next?: string }>(
    `${PERF}/cases/${encodeURIComponent(id)}/checkins` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const perfReports = (id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number; audience: string }[]; next?: string }>(
    `${PERF}/cases/${encodeURIComponent(id)}/reports` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const perfLookup = (kind: 'employees' | 'assessors', q: string, signal?: AbortSignal) =>
  request<{ items: ({ id: string; data: { code: string; name: string } } & { actor?: string; display_name?: string })[] }>(
    `${PERF}/${kind}?` + new URLSearchParams({ q }), { signal });
export const perfWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(PERF + path, { body: command(fields, version, reason) });
export const perfOriginalUrl = (caseId: string, originalId: string) => `${PERF}/cases/${encodeURIComponent(caseId)}/originals/${encodeURIComponent(originalId)}`;
export const perfReportUrl = (caseId: string, reportId: string, format: 'xlsx' | 'html') =>
  `${PERF}/cases/${encodeURIComponent(caseId)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const uploadPerfOriginal = (caseId: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${PERF}/cases/${encodeURIComponent(caseId)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ 人员与薪资 · 薪资方案与测算 */
export type CompKind = 'structure' | 'tax_rule' | 'assignment' | 'calculation';
export interface CompComponent {
  code: string; name: string; category: string; basis: string; tax_treatment: string; unit: string; grade_factors?: { grade: string; factor: string }[];
}
export interface CompFields {
  code: string; name: string; period?: string; starts_on?: string; ends_on?: string; employee_id?: string; structure_id?: string; structure_version?: number;
  components?: CompComponent[]; values?: { component_code: string; unit_amount: string }[];
  method?: string; legal_reference?: string; applicability?: string; bands?: { up_to: string | null; rate_percent: string }[];
}
export interface CompCalculation {
  provisional?: boolean; totals: { gross: string; deductions: string; net: string; employer: string };
  basis: { period: string; tax_period?: string; income_event?: { on: string; sequence: number } | null;
    prior_receipts?: { snapshot: { opening_id: string; included: { id: string; code: string; settlement_mode: string; paid_on: string; sequence: number; approved_version: number;
      amounts: { income: string; exempt: string; withheld: string } }[]; totals: Record<'opening' | 'managed' | 'this_employer', { income: string; exempt: string; withheld: string }> } } | null };
  lines: { segment?: string; name: string; unit_amount?: string; quantity?: string; multiplier?: string; amount: string; basis: string }[];
}
export interface CompRecord {
  id: string; version: number;
  data: {
    status: string; fields: CompFields; replaces_id?: string;
    structure?: { components: CompComponent[] }; basis?: { employee?: { data: { name: string } }; structure?: { approved: { fields: { components: CompComponent[] } } } };
    approved?: { version: number }; calculated?: CompCalculation | null; inputs?: { income_event?: { on: string; sequence: number }; prior_basis?: string };
    history: { at: string; action: string; actor?: { display_name: string }; reason?: string; previous_version: number;
      previous: { status: string; fields: CompFields } }[];
  };
}
export interface CompDetail {
  record: CompRecord; actions: string[]; mode: string; successors?: { id: string; code: string; name: string; status: string }[];
  check: { error?: string; needs_recheck?: boolean; prior_receipts_current?: { message: string } | null };
  originals: ({ id: string; filename: string; employee_visible?: boolean } | { id?: string; error: string })[];
}
export type CompListItem = CompRecord & { approved_version?: number | null };
const COMP = '/api/erp/office/compensation';
export const compProfile = (signal?: AbortSignal) => request<PeopleProfile>(COMP + '/profile', { signal });
export const compList = (kind: CompKind, params: Record<string, string>, signal?: AbortSignal) =>
  request<{ items: CompListItem[]; source_issues?: { code: string; name?: string; status?: string; problem: string }[] }>(`${COMP}/${kind}?` + new URLSearchParams(params), { signal });
export const compGet = (kind: CompKind, id: string, signal?: AbortSignal) => request<CompDetail>(`${COMP}/${kind}/${encodeURIComponent(id)}`, { signal });
export const compAccess = (kind: CompKind, id: string, signal?: AbortSignal) =>
  request<{ mode: string; actions: string[] }>(`${COMP}/${kind}/${encodeURIComponent(id)}/access`, { signal });
export const compEmployees = (q: string, signal?: AbortSignal) => request<{ items: TimeEmployee[] }>(COMP + '/employees?' + new URLSearchParams({ q }), { signal });
export const compPerformanceOptions = (employee_id: string, period: string, signal?: AbortSignal) =>
  request<{ items: { performance_id: string; cycle_name: string; cycle_ends_on: string; grade: string }[] }>(COMP + '/performance-options?' + new URLSearchParams({ employee_id, period }), { signal });
export const compOpenings = (employee_id: string, tax_year: string, signal?: AbortSignal) =>
  request<{ items: { id: string; approved_version: number; fields: { code: string; managed_from: string } }[] }>(
    '/api/erp/office/payroll/receipts/options/openings?' + new URLSearchParams({ employee_id, tax_year }), { signal });
export const compPriorReceipts = (calcId: string, opening_id: string, income_on: string, sequence: number, signal?: AbortSignal) =>
  request<{ certificate: Record<string, string>; receipt_basis: unknown; snapshot: { included: { code: string; settlement_mode: string; paid_on: string; sequence: number; approved_version: number }[];
    coverage: unknown[]; sha256: string } }>(`${COMP}/calculation/${encodeURIComponent(calcId)}/prior-receipts?` + new URLSearchParams({ opening_id, income_on, sequence: String(sequence) }), { signal });
export const compWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(COMP + path, { body: command(fields, version, reason) });
export const compReports = (kind: CompKind, id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number; audience: string }[]; next?: string }>(
    `${COMP}/${kind}/${encodeURIComponent(id)}/reports` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const compReportUrl = (kind: CompKind, id: string, reportId: string, format: 'xlsx' | 'html') =>
  `${COMP}/${kind}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const compOriginalUrl = (kind: CompKind, id: string, originalId: string) => `${COMP}/${kind}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const uploadCompOriginal = (kind: CompKind, id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${COMP}/${kind}/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ 人员与薪资 · 工资条 */
export interface SlipSnapshot {
  period: string; cutoff_on: string; batch_code: string; employee: { id: string; code: string; name: string };
  totals: { gross: string; deductions: string; net: string }; employer: string | null; individual_tax: string | null; payment_note: string;
  lines: { label: string; category: string; amount: string }[];
}
export interface SlipProfile { staff: boolean; operator: boolean; reviewer: boolean; employee_id?: string | null; binding_version?: number | null }
export interface SlipDetail {
  id: string; version: number; mode: 'self' | 'payroll'; actions: string[];
  view: {
    code: string; status: string; snapshot: SlipSnapshot; employee_explanation: string; published?: boolean; replaces_id?: string | null;
    void_explanation?: string; void_requested_explanation?: string;
    acknowledgements: { published_version: number; at: string }[];
    questions: { id: string; at: string; message: string; replies: { at: string; message: string }[] }[];
  };
  management?: { batch_id: string; history: { at: string; action: string; actor: { display_name: string }; reason: string; previous_version: number;
    previous: { code: string; status: string; employee_explanation: string; source: { snapshot: SlipSnapshot } } }[] } | null;
  source_check: { message: string };
  successors: { id: string; code: string; status: string }[];
}
export interface SlipSource { batch_id: string; batch_version: number; snapshot: SlipSnapshot }
const SLIPS = '/api/erp/office/payroll/slips';
export const slipProfile = (signal?: AbortSignal) => request<SlipProfile>(SLIPS + '/profile', { signal });
export const listSlips = (params: Record<string, string>, signal?: AbortSignal) =>
  request<{ items: { id: string; period: string; code: string; status: string; employee: { code: string; name: string }; totals: SlipSnapshot['totals'] }[]; next?: string }>(
    SLIPS + '?' + new URLSearchParams(params), { signal });
export const getSlip = (id: string, signal?: AbortSignal) => request<SlipDetail>(`${SLIPS}/${encodeURIComponent(id)}`, { signal });
export const slipAccess = (id: string, signal?: AbortSignal) =>
  request<{ mode: string; version: number; actions: string[] }>(`${SLIPS}/${encodeURIComponent(id)}/access`, { signal });
export const slipSource = (batch_id: string, employee_id: string, signal?: AbortSignal) =>
  request<SlipSource>(SLIPS + '/source?' + new URLSearchParams({ batch_id, employee_id }), { signal });
export const slipReplacementOptions = (employee_id: string, period: string, signal?: AbortSignal) =>
  request<{ items: { id: string; code: string; status: string }[] }>(SLIPS + '/replacement-options?' + new URLSearchParams({ employee_id, period }), { signal });
export const slipWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(SLIPS + path, { body: command(fields, version, reason) });
export const slipReports = (id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number; audience: string }[]; next?: string }>(
    `${SLIPS}/${encodeURIComponent(id)}/reports` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const slipReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${SLIPS}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;

/* ------------------------------------------------------------ 人员与薪资 · 工资回单（累计来源） */
export type ReceiptKind = 'opening' | 'income' | 'coverage';
export interface ReceiptAmounts { income: string; exempt: string; withheld: string }
export interface ReceiptFields {
  code: string; name: string; employee_id: string; tax_year: number;
  managed_from?: string; opening?: ReceiptAmounts; basis_reference?: string;
  batch_id?: string; batch_version?: number; settlement_mode?: 'bank' | 'zero_net'; payment_id?: string | null; zero_accrual_id?: string | null;
  settlement_reference?: string | null; settlement_original_id?: string | null; paid_on?: string; sequence?: number; amounts?: ReceiptAmounts;
  deductions?: string; net_paid?: string; withholding_reference?: string; bank_line_reference?: string | null; bank_original_id?: string | null;
  withholding_original_id?: string | null; opening_id?: string; starts_on?: string; ends_on?: string; zero_reason?: string | null;
}
export interface ReceiptRecord {
  id: string; version: number; kind: ReceiptKind; mode: 'self' | 'payroll'; actions: string[]; employee: TimeEmployee;
  data: {
    status: string; fields: ReceiptFields; approved?: unknown; replaces_id?: string | null;
    source?: { basis: { payment?: { payment_code: string }; batch: { code: string }; zero_net?: { accrual_code: string } } } | null;
    history: { at: string; action: string; actor: { display_name: string }; reason: string; previous_version: number; previous: { status: string; fields: ReceiptFields } }[];
  };
  check: { message?: string; error?: string; needs_recheck?: boolean };
  successors?: { id: string; code: string; status: string }[];
  originals: ({ id: string; filename: string } | { id?: string; error: string })[];
}
export interface ReceiptProfile { operator: boolean; reviewer: boolean; employee?: { id: string } | null; binding_version?: number | null }
export interface ReceiptOpeningOption { id: string; version: number; approved_version?: number; fields: { code: string; managed_from: string; employee_id: string; tax_year: number } }
export interface ReceiptCoverageItem { id: string; code: string; paid_on: string; sequence: number; approved_version: number; sha256: string; amounts: ReceiptAmounts }
export interface ReceiptSnapshot {
  totals: Record<'opening' | 'managed' | 'this_employer', ReceiptAmounts>; view_sha256: string;
  included: { id: string; code: string; settlement_mode?: string; paid_on: string; sequence: number; amounts: ReceiptAmounts }[];
  excluded: { id: string; code: string; reason: string }[]; coverage: { id: string; code: string; starts_on: string; ends_on: string }[];
}
const RECEIPTS = '/api/erp/office/payroll/receipts';
export const receiptProfile = (signal?: AbortSignal) => request<ReceiptProfile>(RECEIPTS + '/profile', { signal });
export const listReceipts = (kind: ReceiptKind, params: Record<string, string>, signal?: AbortSignal) =>
  request<{ items: { id: string; superseded?: boolean; employee: TimeEmployee; data: { status: string; fields: ReceiptFields } }[]; next?: string;
    source_issues?: { code: string; name?: string; status?: string; problem: string }[] }>(`${RECEIPTS}/${kind}?` + new URLSearchParams(params), { signal });
export const getReceipt = (kind: ReceiptKind, id: string, signal?: AbortSignal) => request<ReceiptRecord>(`${RECEIPTS}/${kind}/${encodeURIComponent(id)}`, { signal });
export const receiptAccess = (kind: ReceiptKind, id: string, signal?: AbortSignal) =>
  request<{ mode: string; version: number; actions: string[] }>(`${RECEIPTS}/${kind}/${encodeURIComponent(id)}/access`, { signal });
export const receiptEmployees = (q: string, signal?: AbortSignal) => request<{ items: TimeEmployee[] }>(RECEIPTS + '/employees?' + new URLSearchParams({ q }), { signal });
export const receiptOpenings = (employee_id: string, tax_year: string, signal?: AbortSignal) =>
  request<{ items: ReceiptOpeningOption[] }>(RECEIPTS + '/options/openings?' + new URLSearchParams({ employee_id, tax_year }), { signal });
export const receiptPayments = (batch_id: string, signal?: AbortSignal) =>
  request<{ batch_version: number; items: { id: string; version: number; code: string; posting_date: string; total: string }[];
    zero_accruals?: { id: string; version: number; code: string; posting_date: string }[] }>(RECEIPTS + '/options/payments?' + new URLSearchParams({ batch_id }), { signal });
export const receiptCoverage = (params: Record<string, string>, signal?: AbortSignal) =>
  request<{ items: ReceiptCoverageItem[] }>(RECEIPTS + '/options/coverage?' + new URLSearchParams(params), { signal });
export const receiptSnapshot = (opening_id: string, income_on: string, sequence: number, signal?: AbortSignal) =>
  request<ReceiptSnapshot>(RECEIPTS + '/snapshot?' + new URLSearchParams({ opening_id, income_on, sequence: String(sequence) }), { signal });
export const receiptWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(RECEIPTS + path, { body: command(fields, version, reason) });
export const receiptReports = (kind: ReceiptKind, id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number; report_type?: string }[]; next?: string }>(
    `${RECEIPTS}/${kind}/${encodeURIComponent(id)}/reports` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const receiptReportUrl = (kind: ReceiptKind, id: string, reportId: string, format: 'xlsx' | 'html') =>
  `${RECEIPTS}/${kind}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const receiptOriginalUrl = (kind: ReceiptKind, id: string, originalId: string) => `${RECEIPTS}/${kind}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const uploadReceiptOriginal = (kind: ReceiptKind, id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${RECEIPTS}/${kind}/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ 人员与薪资 · 员工借款与备用金 */
export interface AdvanceFields {
  code: string; name: string; employee_id: string; category: 'employee_loan' | 'expense_advance'; amount: string; requested_on: string;
  expected_payment_on: string; return_by: string; purpose: string; currency?: string;
}
export interface AdvanceEmployee { id: string; code: string; name: string }
export interface AdvanceProfile { operator: boolean; reviewer: boolean; employee: AdvanceEmployee | null; data_mode?: string }
export interface AdvanceFundingItem {
  id: string; code: string; actual_on: string; posting_date: string; amount: string; active: boolean; remaining: string | null; loan_status: string;
  document_id?: string; obligation_id?: string;
}
export interface AdvanceFunding {
  reserved: string; funded: string; current_linked_outstanding: string | null; items: AdvanceFundingItem[]; problems: string[]; scope: string; sha256: string;
}
export interface AdvanceRecord {
  id: string; version: number; mode: 'self' | 'finance'; actions: string[]; superseded: boolean; status_label?: string; financial_stage: string; funding: AdvanceFunding | null;
  data: {
    status: string; fields: AdvanceFields; employee: AdvanceEmployee; replaces_id?: string | null;
    history: { at: string; action: string; previous_version: number; previous?: { fields: AdvanceFields }; previous_fields?: AdvanceFields }[];
  };
  originals: ({ id: string; filename: string } | { id?: string; error: string })[];
}
export interface AdvanceListItem { id: string; version: number; fields: AdvanceFields; status: string; status_label?: string; employee: AdvanceEmployee; superseded?: boolean }
const ADVANCES = '/api/erp/office/employee-advances';
export const advanceProfile = (signal?: AbortSignal) => request<AdvanceProfile>(ADVANCES + '/profile', { signal });
export const listAdvances = (params: Record<string, string>, signal?: AbortSignal) =>
  request<{ items: AdvanceListItem[]; next?: string | null; source_issues?: { code: string; employee?: string; status?: string; problem: string }[] }>(
    ADVANCES + '?' + new URLSearchParams(params), { signal });
export const getAdvance = (id: string, signal?: AbortSignal) => request<AdvanceRecord>(`${ADVANCES}/${encodeURIComponent(id)}`, { signal });
export const advanceAccess = (id: string, signal?: AbortSignal) =>
  request<{ mode: string; version: number; actions: string[] }>(`${ADVANCES}/${encodeURIComponent(id)}/access`, { signal });
export const advanceFunding = (id: string, signal?: AbortSignal) => request<AdvanceFunding>(`${ADVANCES}/${encodeURIComponent(id)}/funding`, { signal });
export const advanceFundingOptions = (id: string, signal?: AbortSignal) =>
  request<{ request_id: string; approved_version: number; code: string; available: string }>(`${ADVANCES}/${encodeURIComponent(id)}/funding-options`, { signal });
export const advanceReturnOptions = (fundingDocumentId: string, signal?: AbortSignal) =>
  request<Record<string, unknown>>('/api/erp/office/business-core/employee-advance-return-options/' + encodeURIComponent(fundingDocumentId), { signal });
export const advanceEmployees = (q: string, signal?: AbortSignal) => request<{ items: AdvanceEmployee[] }>(ADVANCES + '/employees?' + new URLSearchParams({ q }), { signal });
export const advanceWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(ADVANCES + path, { body: command(fields, version, reason) });
export const advanceReports = (id: string, before = '', signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number; audience: string }[]; next?: string | null }>(
    `${ADVANCES}/${encodeURIComponent(id)}/reports` + (before ? '?' + new URLSearchParams({ before }) : ''), { signal });
export const advanceReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${ADVANCES}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const advanceOriginalUrl = (id: string, originalId: string) => `${ADVANCES}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const uploadAdvanceOriginal = (id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${ADVANCES}/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ 人员与薪资 · 招聘与录用 */
export type RecruitPurpose = 'interview_result' | 'offer_approval' | 'offer_response';
export interface RecruitData {
  code: string; name: string; role: string; status: string; applied_on: string; review_due: string; source_reference?: string | null;
  interview_on?: string | null; offer_due?: string | null; handoff_due?: string | null; accepted_on?: string | null; employee_id?: string | null;
  history?: { on: string; action: string; actor?: string; actor_identity?: { display_name: string }; note?: string }[];
}
export interface RecruitBinding {
  version: number;
  data: { actor: string; display_name: string; active: boolean; link_on_handoff?: boolean;
    history: { at: string; actor: { display_name: string }; active: boolean; link_on_handoff?: boolean; reason: string }[] };
}
export interface RecruitDetail {
  record: { id: string; version: number; data: RecruitData }; actions: string[]; employee: TimeEmployee | null; employee_link_pending?: boolean;
  account_needs_recheck?: boolean; binding?: RecruitBinding | null;
  originals: ({ id: string; filename: string; purpose: RecruitPurpose; reason?: string } | { id: string; error: string })[];
  basis: { ready: boolean; all_originals?: boolean; message?: string; source_event_sha256?: string; handoff_ready?: boolean; handoff_message?: string };
}
const RECRUIT = PEOPLE + '/recruitment';
export const listRecruitment = (params: { q: string; status: string; legacy: boolean }, signal?: AbortSignal) =>
  request<{ items: { record: { id: string; version: number; data: RecruitData } }[]; legacy: boolean; mode: string }>(
    RECRUIT + '?' + new URLSearchParams({ q: params.q, status: params.status, legacy: String(params.legacy) }), { signal });
export const getRecruitment = (id: string, signal?: AbortSignal) => request<RecruitDetail>(`${RECRUIT}/${encodeURIComponent(id)}`, { signal });
export const getPeopleProfile = (signal?: AbortSignal) => request<PeopleProfile>(PEOPLE + '/profile', { signal });
export const recruitmentWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(RECRUIT + path, { body: command(fields, version, reason) });
export const recruitmentReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number }[] }>(`${RECRUIT}/${encodeURIComponent(id)}/reports`, { signal });
export const recruitmentReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${RECRUIT}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const recruitmentOriginalUrl = (id: string, originalId: string) => `${RECRUIT}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const uploadRecruitmentOriginal = (id: string, file: File, version: number, reason: string, purpose: RecruitPurpose) =>
  uploadPeopleOriginal(`${RECRUIT}/${encodeURIComponent(id)}/originals`, file, version, reason, null, { 'X-Evidence-Purpose': purpose, 'X-Confirm-Ordinary-Evidence': 'true' });

/* ------------------------------------------------------------ 人员与薪资 · 员工与账号关联、职能岗位 */
export interface HistoryEvent { at: string; actor?: { display_name: string } | null; reason: string }
export interface StaffEmployee {
  id: string; version: number; data: { code: string; name: string; role: string; status: string };
  binding?: { version: number; data: { actor: string; display_name: string; active: boolean; history: HistoryEvent[] } } | null;
}
export interface StaffAssignment {
  id: string; version: number;
  data: { actor: string; display_name: string; domain: string; level: 'operator' | 'reviewer'; active: boolean; history: HistoryEvent[] };
}
export const listStaffEmployees = (q: string, legacy: boolean, signal?: AbortSignal) =>
  request<{ items: StaffEmployee[] }>(PEOPLE + '/employees?' + new URLSearchParams({ q, legacy: String(legacy) }), { signal });
export const listAssignments = (signal?: AbortSignal) => request<{ items: StaffAssignment[] }>(PEOPLE + '/assignments', { signal });
export const peopleWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(PEOPLE + path, { body: command(fields, version, reason) });

/* ------------------------------------------------------------ 人员与薪资 · 员工办理（入职、任职、材料、离职） */
export type EmploymentStage = 'onboarding' | 'record' | 'probation' | 'assignment' | 'offboarding';
export interface Placement { role: string; department?: string; location?: string }
export interface MaterialContext {
  id: string; after: Placement; effective_on: string; status: string; approval_reference: string; evidence_ids: string[];
  correction_event_id?: string | null; expected_event_id?: string | null;
}
export interface CatalogRequirement { key: string; label: string; required: boolean; stages: EmploymentStage[]; when?: Partial<Record<'role' | 'department' | 'location', string>> }
export interface EmploymentCorrection { id: string; expected_event_id: string; effective_on: string; after: Placement; scope: 'current' | 'historical' }
export interface EmploymentData {
  code: string; name: string; status: string; role?: string; department?: string; location?: string; start?: string; probation_end?: string; end?: string | null;
  probation_status?: string; tasks?: Record<string, boolean>;
  assignment_material_contexts?: Record<string, MaterialContext>;
  material_catalog?: { approval_reference?: string; requirements: CatalogRequirement[] } | null;
  employment_history?: { id: string; kind: string; status: string; effective_on: string; after?: Partial<Placement> & { probation_status?: string } }[];
  office_employment_history?: { at: string; action: string; actor: { display_name: string }; changes?: Record<string, { before: unknown; after: unknown }> }[];
}
export interface EmploymentDetail {
  employee: { id: string; version: number; data: EmploymentData }; staff: boolean; actions: string[];
  originals: ({ id: string; filename: string; reason?: string; office_employee_visible?: boolean } | { id: string; error: string })[];
  recruitment_source?: { id: string; version: number; code: string }; recruitment_source_pending?: boolean;
  stage?: EmploymentStage; context_id?: string | null; can_waive?: boolean; corrections?: EmploymentCorrection[];
  assessment?: { message: string; items: { key: string; label: string; required: boolean; status: string }[] };
  checks?: { key: string; ready: boolean; exception?: boolean; message: string }[];
}
const EMPLOYMENT = PEOPLE + '/employment';
export const getEmployment = (id: string, stage = '', contextId = '', signal?: AbortSignal) => {
  const params = new URLSearchParams();
  if (stage) params.set('stage', stage);
  if (contextId) params.set('context_id', contextId);
  return request<EmploymentDetail>(`${EMPLOYMENT}/${encodeURIComponent(id)}` + (params.size ? '?' + params : ''), { signal });
};
export const employmentWrite = (id: string, path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(`${EMPLOYMENT}/${encodeURIComponent(id)}${path}`, { body: command(fields, version, reason) });
export const employmentReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; audience: string }[] }>(`${EMPLOYMENT}/${encodeURIComponent(id)}/reports`, { signal });
export const employmentReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${EMPLOYMENT}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const employmentOriginalUrl = (id: string, originalId: string) => `${EMPLOYMENT}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const uploadEmploymentOriginal = (id: string, file: File, version: number, reason: string, employeeVisible: boolean) =>
  uploadPeopleOriginal(`${EMPLOYMENT}/${encodeURIComponent(id)}/originals`, file, version, reason, employeeVisible);

/* ------------------------------------------------------------ people · private materials */
const PRIVATE = PEOPLE + '/private';
export type PrivateDomain = 'employee' | 'candidate';
export type PrivatePurpose = 'review' | 'upload' | 'export';
export interface PrivateSubject { id: string; version: number; code: string; name: string; status?: string }
export interface PrivateStatus {
  unlocked: boolean; expires_in: number; count: number; subject: PrivateSubject; staff: boolean; can_upload: boolean; can_export: boolean;
}
export interface PrivateRetention { purpose?: string; basis?: string; basis_reference?: string; retain_until?: string; consent_confirmed?: boolean }
export interface PrivateOriginal {
  id: string; version: number; filename: string; category: string; status: string; retention_state?: string;
  office_employee_visible?: boolean; office_personal_submission?: boolean; retention?: PrivateRetention;
}
export interface PrivateAudit { at: string; action: string; actor_identity?: { display_name?: string } }
export interface PrivateDetail { originals: PrivateOriginal[]; audit: PrivateAudit[]; staff: boolean }
const privatePath = (domain: PrivateDomain, id: string) => `${PRIVATE}/${domain}/${encodeURIComponent(id)}`;
export const privateProfile = (signal?: AbortSignal) => request<{ operator: boolean; reviewer: boolean; personal: boolean }>(PRIVATE + '/profile', { signal });
export const listPrivateSubjects = (domain: PrivateDomain, q: string, signal?: AbortSignal) =>
  request<{ items: PrivateSubject[] }>(PRIVATE + '/subjects?' + new URLSearchParams({ domain, q }), { signal });
export const privateStatus = (domain: PrivateDomain, id: string, purpose: PrivatePurpose, signal?: AbortSignal) =>
  request<PrivateStatus>(privatePath(domain, id) + '/status?' + new URLSearchParams({ purpose }), { signal });
export const privateDetail = (domain: PrivateDomain, id: string, purpose: PrivatePurpose, signal?: AbortSignal) =>
  request<PrivateDetail>(privatePath(domain, id) + '?' + new URLSearchParams({ purpose }), { signal });
/** Starts the fresh sign-in; the server answers with the identity redirect, and returns to `/#office_private=…` afterwards. */
export const privateUnlock = (domain: PrivateDomain, id: string, purpose: PrivatePurpose) =>
  request<{ redirect?: string }>(privatePath(domain, id) + '/unlock', { body: { purpose, confirmed: true } });
export const privateLock = (domain: PrivateDomain, id: string) => request<unknown>(privatePath(domain, id) + '/lock', { body: {} });
export const privateWrite = (domain: PrivateDomain, id: string, path: string, body: Record<string, unknown>) =>
  request<unknown>(privatePath(domain, id) + path, { body: { key: 'k-' + crypto.randomUUID(), ...body } });

async function privateFailure(response: Response, fallback: string): Promise<never> {
  const data = await response.json().catch(() => null);
  if (response.status === 401) window.showLogin?.();
  const detail = (data as { detail?: unknown } | null)?.detail;
  throw new ApiError(typeof detail === 'string' && detail ? detail : fallback, response.status);
}
/** Download one original (`/originals/{id}/download?purpose=`) or the export package (`/package`) as a Blob. */
export async function privateDownload(domain: PrivateDomain, id: string, suffix: string): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(privatePath(domain, id) + suffix, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() }, body: JSON.stringify({ key: 'k-' + crypto.randomUUID() }),
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  if (!response.ok) return privateFailure(response, '下载未完成，请重新打开资料。');
  return response.blob();
}
/** Upload or replace a private original; all metadata travels in X-Private-Metadata, as the classic page sent it. */
export async function uploadPrivateOriginal(domain: PrivateDomain, id: string, file: File, metadata: Record<string, unknown>): Promise<unknown> {
  const body = { key: 'k-' + crypto.randomUUID(), filename: file.name, confirmed: true, ...metadata };
  let response: Response;
  try {
    response = await fetch(privatePath(domain, id) + '/originals', {
      method: 'POST', credentials: 'same-origin', body: file,
      headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrfToken(), 'X-Private-Metadata': encodeURIComponent(JSON.stringify(body)) },
    });
  } catch {
    throw new ApiError('网络连接中断，请检查后重试。', 0);
  }
  if (!response.ok) return privateFailure(response, '资料未保存，请重新打开后核对。');
  return response.json().catch(() => ({}));
}

/** Re-check the signed-in account's employee and function links before the 人员与薪资 page loads (was the first call of office_people.js render). */
export const checkPeopleSelf = () =>
  request<unknown>(PEOPLE + '/directory/self', { body: { key: crypto.randomUUID(), reason: '核对当前账号的员工与职能关联', fields: {} } });

/* ------------------------------------------------------------ business · payroll preparation (工资准备与结算核对) */
const PAYROLL = '/api/erp/office/payroll';
export interface PayrollProfile { mode: string; roles: string[]; operator: boolean; reviewer: boolean; admin: boolean; roster_access?: boolean }
export interface PayrollBatchHeader { id: string; code: string; period: string; cutoff_on: string; status: string }
export interface PayrollTotals { gross: string; deductions: string; net: string }
export interface PayrollLine { label: string; category: 'earning' | 'deduction'; amount: string; original_id: string; reference: string }
export interface PayrollEmployeeItem { included: boolean; lines: PayrollLine[]; compensation?: { calculation_id: string } | null }
export interface PayrollStatement { gross?: string; deductions?: string; net?: string; original_id?: string; reference?: string }
export interface PayrollHistory { at?: string; on?: string; action: string; actor?: string; actor_identity?: { display_name?: string }; note?: string }
export interface PayrollBatchData {
  code: string; period: string; status: string; cutoff_on?: string; due?: string;
  employees: Record<string, PayrollEmployeeItem>; statements: Record<string, PayrollStatement>;
  time_items: Record<string, { included: boolean }>; attendance_inputs?: Record<string, { included: boolean }>; history: PayrollHistory[];
}
export interface PayrollPerson { id: string; data: { code: string; name: string } }
export interface PayrollReleaseData {
  code: string; period: string; status: string; batch_id: string; totals: PayrollTotals; withheld: string; expense_reduction: string;
  other_deductions?: string; employer_contribution: string; other_original_id?: string | null; employer_original_id?: string | null;
  created_by: { username: string; display_name: string }; submitted_by?: { username: string } | null; revocation_requested_by?: { username: string } | null;
  private_contributors: string[]; reason: string; approval?: { display_name: string } | null; approved_on?: string;
  history: { at: string; action: string; actor: { display_name: string }; reason: string; previous_version: number; previous: PayrollReleaseData }[];
}
export interface PayrollRelease { id: string; version: number; data: PayrollReleaseData }
export interface PayrollBatch {
  record: { id: string; version: number; data: PayrollBatchData };
  totals: PayrollTotals; amounts: ({ employee_id: string } & PayrollTotals)[]; problems: string[]; differences: { name?: string; message: string }[];
  can_prepare: boolean; can_reconcile: boolean; salary_slip_lock: boolean; releases: PayrollRelease[];
  salary_slips?: { id: string; code: string; status: string }[];
  originals: ({ id: string; filename: string; reason: string } | { id: string; error: string })[];
  current_sources: {
    fingerprint: string; employees: PayrollPerson[];
    time_items: { record: { id: string; data: { code: string } }; usable: boolean }[];
    roster_items?: { plan_id: string; kind: string; code: string; version: number; effective_starts_on: string; effective_ends_on: string; schedule?: { name: string } | null; shift?: { name: string } | null }[];
    attendance_items?: { attendance_id: string; code: string; approved_version?: number | null; metrics?: { worked_minutes?: number }; source_error?: string; usable: boolean }[];
  };
}
export interface PayrollCompensationOption { id: string; code: string; name: string; totals: PayrollTotals; approved_version: number; approved_sha256: string }
export const payrollProfile = (signal?: AbortSignal) => request<PayrollProfile>(PAYROLL + '/profile', { signal });
export const listPayrollBatches = (q: string, legacy: boolean, before: string, signal?: AbortSignal) =>
  request<{ items: PayrollBatchHeader[]; next?: string | null }>(PAYROLL + '/native?' + new URLSearchParams({ q, limit: '50', legacy: String(legacy), ...(before ? { before } : {}) }), { signal });
export const listPayrollReleases = (q: string, signal?: AbortSignal) => request<{ items: PayrollRelease[] }>(PAYROLL + '/releases?' + new URLSearchParams({ q }), { signal });
export const getPayrollBatch = (id: string, signal?: AbortSignal) => request<PayrollBatch>(`${PAYROLL}/native/${encodeURIComponent(id)}`, { signal });
export const getPayrollRelease = (id: string, signal?: AbortSignal) =>
  request<{ record: PayrollRelease; accounting?: { data: { active: boolean; document_code: string; document_id: string } } | null }>(`${PAYROLL}/releases/${encodeURIComponent(id)}`, { signal });
export const payrollReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number }[] }>(`${PAYROLL}/native/${encodeURIComponent(id)}/reports`, { signal });
export const payrollReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${PAYROLL}/native/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const payrollOriginalUrl = (id: string, originalId: string) => `${PAYROLL}/native/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const payrollCompensationOptions = (id: string, employeeId: string) =>
  request<{ batch_version: number; source_fingerprint: string; items: PayrollCompensationOption[] }>(`${PAYROLL}/native/${encodeURIComponent(id)}/compensation-options?` + new URLSearchParams({ employee_id: employeeId }));
/** Any payroll write: `path` below /api/erp/office/payroll. */
export const payrollWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(PAYROLL + path, { body: command(fields, version, reason) });
export const uploadPayrollOriginal = (id: string, file: File, version: number, reason: string) =>
  uploadPeopleOriginal(`${PAYROLL}/native/${encodeURIComponent(id)}/originals`, file, version, reason, null);

/* ------------------------------------------------------------ 业务办理 · 公司往来与履约 */
const OBLIGATIONS = '/api/erp/office/obligations';
export interface ObligationProfile { mode: string; username: string; roles: string[] }
export interface ObligationHeader {
  id: string; version: number; status: string; code: string; title: string; party: string; direction: 'payable' | 'receivable'; amount: string;
  booked_on: string; basis_kind: string; owner: { display_name: string; actor?: string };
}
export interface ObligationTerm { key: string; title: string; due: string; amount: string }
export interface ObligationFacts {
  code: string; title: string; direction: 'payable' | 'receivable'; party: string; amount: string; booked_on: string; basis_kind: string;
  basis_id?: string | null; basis_reference?: string; party_exception?: string; purpose: string; terms: ObligationTerm[];
}
export interface ObligationHistory {
  action: string; occurred_on: string; actor: string; actor_identity?: { display_name?: string }; note: string;
  settlement_summary?: { net?: string; non_cash?: string }; previous_closing?: { occurred_on?: string; net?: string; non_cash?: string };
}
export interface ContractOption { id: string; label: string; party: string; total: string; can_select?: boolean; fingerprint?: string }
export interface ObligationDetail {
  obligation: { id: string; version: number; data: { status: string; facts: ObligationFacts; history: ObligationHistory[] } };
  owner: { actor: string }; basis: ContractOption & { label: string }; admin_current_basis?: ContractOption | null; fingerprint: string;
  net: string; remaining: string; non_cash: string; refund_waived: string; cash_remaining: string; unperformed_cancelled?: string;
  final_conclusion_id?: string | null; closed_current?: boolean; accounting_locked?: boolean; problems: string[];
  terms: (ObligationTerm & { net: string; non_cash: string; refund_waived: string; remaining: string })[];
  settlements: { id: string; data: { reference: string; direction: string; term_key: string; amount: string; status: string } }[];
  accounting_documents?: { document_code: string; kind: string; active: boolean; posting_date: string; reversed_on?: string | null; document_id: string }[];
  noncash_documents?: { data: {
    document_code: string; accrual_code: string; reference: string; direction: string; domain: string; total: string; active: boolean; posting_date: string;
    reversed_on?: string | null; approval: { display_name?: string; username?: string }; document_id: string;
    history: { posting_date: string; action: string; actor: { display_name?: string; username?: string }; reason: string }[];
  } }[];
  conclusion_documents?: { data: { document_code: string; decision: string; posting_date: string; total: string; active: boolean; document_id: string } }[];
  originals: { id?: string; filename?: string; reason?: string; error?: string }[];
}
export interface CashOption {
  entry: { id: string; version: number; data: { facts: { reference: string; party: string } } }; available: string; purchase_allocation_id?: string | null;
}
export interface LegacyObligation { id: string; version: number; code: string; title: string; party: string; direction: string; amount: string; basis_kind: string }
export const obligationProfile = (signal?: AbortSignal) => request<ObligationProfile>(OBLIGATIONS + '/profile', { signal });
export const listObligations = (q: string, status: string, before = '', signal?: AbortSignal) =>
  request<{ items: ObligationHeader[]; next?: string | null }>(OBLIGATIONS + '?' + new URLSearchParams({ q, status, limit: '50', ...(before ? { before } : {}) }), { signal });
export const getObligation = (id: string, signal?: AbortSignal) => request<ObligationDetail>(`${OBLIGATIONS}/${encodeURIComponent(id)}`, { signal });
export const obligationReports = (id: string, signal?: AbortSignal) =>
  request<{ items: { id: string; at: string; source_version: number }[] }>(`${OBLIGATIONS}/${encodeURIComponent(id)}/reports`, { signal });
export const obligationReportUrl = (id: string, reportId: string, format: 'xlsx' | 'html') => `${OBLIGATIONS}/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/${format}`;
export const obligationOriginalUrl = (id: string, originalId: string) => `${OBLIGATIONS}/${encodeURIComponent(id)}/originals/${encodeURIComponent(originalId)}`;
export const obligationCashOptions = (id: string, q = '') =>
  request<{ items: CashOption[] }>(`${OBLIGATIONS}/${encodeURIComponent(id)}/cash-options` + (q ? '?' + new URLSearchParams({ q }) : ''));
export const legacyObligations = (q: string) => request<{ items: LegacyObligation[] }>(OBLIGATIONS + '/legacy?' + new URLSearchParams({ q }));
export const contractCatalog = (q = '') =>
  request<{ items: ContractOption[] }>('/api/erp/office/contracts/catalog?' + new URLSearchParams({ ...(q ? { q } : {}), limit: '100' }));
/** Any obligation write: `path` below /api/erp/office/obligations ('' creates). */
export const obligationWrite = (path: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(OBLIGATIONS + path, { body: command(fields, version, reason) });
export const uploadObligationOriginal = (id: string, file: File, version: number, reason: string) =>
  uploadPeopleOriginal(`${OBLIGATIONS}/${encodeURIComponent(id)}/originals`, file, version, reason, null);

/* ------------------------------------------------------------ 业务办理 · 库存余额 */
export const BUSINESS_CORE = '/api/erp/office/business-core';
export interface InventoryPositionRow {
  item_id: string; item_code: string; item_name: string; warehouse_name: string; lot_id: string; quantity: string; unit: string; value: string;
  source_codes?: string[]; problems?: string[];
}
export interface InventoryPosition {
  as_of: string; basis?: string; item_count?: number; problem_count?: number; totals?: { quantity?: string; value?: string }; items?: InventoryPositionRow[];
}
export const inventoryPosition = (query: URLSearchParams, signal?: AbortSignal) =>
  request<InventoryPosition>(BUSINESS_CORE + '/inventory-position?' + query, { signal });
/** Read-only reconstruction of one object behind an integrity or position row (`path` e.g. /inventory-position). */
export const integrityDetail = (path: string, id: string, query: string, signal?: AbortSignal) =>
  request<{ basis?: string; item?: Record<string, unknown> | null; items?: Record<string, unknown>[] }>(`${BUSINESS_CORE}${path}/detail/${encodeURIComponent(id)}?${query}`, { signal });
export const integrityDetailUrl = (path: string, id: string, query: string, format?: 'xlsx' | 'html' | 'md') =>
  `${BUSINESS_CORE}${path}/detail/${encodeURIComponent(id)}${format ? '/download/' + format : ''}?${query}`;

/** Read-only chain reconstruction (`path` e.g. /purchase-chain, /financial-close-integrity) for one object or closing month. */
export const chainDetail = (path: string, id: string, query: string, signal?: AbortSignal) =>
  request<{ basis?: string; date_from?: string; date_to?: string; item?: Record<string, unknown> | null }>(`${BUSINESS_CORE}${path}/${encodeURIComponent(id)}?${query}`, { signal });
export const chainDetailUrl = (path: string, id: string, query: string, format: 'xlsx' | 'html' | 'md') =>
  `${BUSINESS_CORE}${path}/${encodeURIComponent(id)}/download/${format}?${query}`;

/* ------------------------------------------------------------ 业务办理 · 经营核对总览 */
/** The read-only business summary behind the overview (a large report object; panels read it defensively). */
export const businessSummary = (query: string, signal?: AbortSignal) =>
  request<Record<string, unknown>>(BUSINESS_CORE + '/summary?' + query, { signal });

/* ------------------------------------------------------------ 业务办理 · 单据详情办理 */
/** A plain record action (approve, return, submit, register, request_void…) on /record/<kind>/<id>. */
export const businessRecordAction = (base: string, kind: string, id: string, action: string, version: number, reason: string, fields: Record<string, unknown>) =>
  request<{ id: string }>(`${base}/record/${kind}/${encodeURIComponent(id)}/actions/${action}`, { body: command(fields, version, reason) });
export const uploadBusinessOriginal = (base: string, kind: string, id: string, file: File, version: number, reason: string) =>
  uploadPeopleOriginal(`${base}/record/${kind}/${encodeURIComponent(id)}/originals`, file, version, reason, null);

/**
 * Message for a form: the server's refusal or the form's own check (a plain `Error`) is shown as
 * written; anything else (network failure, a bug) gets the fallback.
 */
export function formMessage(error: unknown, fallback: string) {
  return error instanceof ApiError || (error instanceof Error && error.name === 'Error') ? error.message : fallback;
}
