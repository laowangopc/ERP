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
  return window.state?.csrf ?? '';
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
