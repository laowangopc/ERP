import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, certificateOriginalUrl, certificatesExportUrl, getReminders, listCertificates, listNotices, listOutbox, listPrincipals,
  readNotice, runReminders, saveCertificate, saveReminderPolicy, uploadCertificateOriginal, voidCertificate,
  type ArchiveListItem, type CertificateDraft, type CertificateItem, type CertificateList, type MailItem, type NoticeItem,
  type Principal, type ReminderPolicy, type ReminderSettings,
} from '../lib/api';
import { Choice, PersonSelect, ReasonPrompt, useOptions, usePeople } from './Conduct';

const message = (error: unknown, fallback = '资料暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const EXPIRY_STATE: Record<string, string> = { EXPIRED: 'blocked', EXPIRING: 'pending', VALID: 'posted', NONE: 'draft' };
const MAIL_STATE: Record<string, string> = { SENT: 'posted', PENDING: 'pending', SENDING: 'pending', FAILED: 'blocked', UNKNOWN: 'blocked', CANCELLED: 'cancelled' };
const EMPTY: CertificateDraft = { employee_id: '', certificateType: '', certificateNo: '', issuingAuthority: '', issuedOn: '', expiresOn: '', notes: '' };
const LABELS: [keyof CertificateDraft, string][] = [['certificateNo', '证件号码'], ['issuingAuthority', '发证单位'], ['issuedOn', '发证日期'],
  ['expiresOn', '到期日期'], ['notes', '证件说明']];

/* ------------------------------------------------------------ 证件台账 */
function CertificateForm({ editing, people, onCancel, onSaved }: {
  editing: { draft: CertificateDraft; version: number; editable: string[] | null }; people: ArchiveListItem[];
  onCancel: () => void; onSaved: () => Promise<void>;
}) {
  const types = useOptions('CERTIFICATE_TYPE');
  const [draft, setDraft] = useState(editing.draft);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const can = (key: string) => editing.editable === null || editing.editable.includes(key);
  const set = (key: keyof CertificateDraft) => (v: string) => setDraft({ ...draft, [key]: v });
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    const body = Object.fromEntries(Object.entries(draft).filter(([k]) => k === 'id' || k === 'employee_id' || can(k))) as CertificateDraft;
    try { await saveCertificate(body, editing.version, reason.trim()); await onSaved(); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label={editing.version ? '修改证件' : '登记证件'}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {!editing.version && <PersonSelect people={people} value={draft.employee_id ?? ''} onChange={set('employee_id')} />}
        {can('certificateType') && <Choice label="证件类型" required options={types} value={draft.certificateType} onChange={set('certificateType')} />}
        {LABELS.filter(([k]) => can(k)).map(([k, label]) => (
          <label key={k}>{label}
            <input type={k === 'issuedOn' || k === 'expiresOn' ? 'date' : 'text'} value={draft[k] ?? ''} onChange={(e) => set(k)(e.target.value)} />
          </label>
        ))}
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <p className="muted">到期日期留空表示长期有效；证件号码加密保存，提醒消息中不含证件号码。</p>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Upload({ item, onDone, onError }: { item: CertificateItem; onDone: () => Promise<void>; onError: (text: string) => void }) {
  const [file, setFile] = useState<File | null>(null);
  return (
    <span className="certificate-upload">
      <input type="file" aria-label={'上传原件 ' + item.employee.name} accept=".pdf,.png,.jpg,.jpeg,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      <button type="button" className="quiet" disabled={!file} onClick={async () => {
        if (!file) return;
        try { await uploadCertificateOriginal(item.id, file, item.version, '上传证件原件'); setFile(null); await onDone(); }
        catch (err) { onError(message(err, '上传未完成，请检查文件后重试。')); }
      }}>上传</button>
    </span>
  );
}

function Ledger() {
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<CertificateList | null>(null);
  const [editing, setEditing] = useState<{ draft: CertificateDraft; version: number; editable: string[] | null } | null>(null);
  const [voiding, setVoiding] = useState<CertificateItem | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const people = usePeople(Boolean(data?.can_create));
  const load = useCallback(async () => {
    try { setData(await listCertificates(filters.q, filters.status)); setError(''); } catch (err) { setError(message(err)); }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  const cols = (['certificateNo', 'issuingAuthority', 'issuedOn', 'expiresOn'] as const).filter((k) => data?.items.some((x) => k in x.values));
  const head: Record<string, string> = { certificateNo: '证件号码', issuingAuthority: '发证单位', issuedOn: '发证日期', expiresOn: '到期日期' };
  return (
    <div className="ledger">
      <form className="business-search conduct-search" onSubmit={(e) => { e.preventDefault(); setFilters({ ...filters, q: draftQuery.trim() }); }}>
        <input aria-label="查询员工" placeholder="员工编号、姓名或部门" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
        <select aria-label="到期状态" value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
          <option value="">全部</option><option value="EXPIRED">已过期</option>
          <option value="EXPIRING">{data?.expiring_days ?? 30} 天内到期</option><option value="VALID">有效</option><option value="NONE">长期有效</option>
        </select>
        <button type="submit">查询</button>
        {data?.can_export && <a className="button secondary" href={certificatesExportUrl(filters.q, filters.status)} download="证件台账.xlsx">导出</a>}
        {data?.can_create && !editing && <button type="button" className="primary" onClick={() => setEditing({ draft: { ...EMPTY }, version: 0, editable: null })}>登记证件</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!data && !error && <p>正在读取证件台账…</p>}
      {editing && <CertificateForm key={editing.draft.id ?? 'new'} editing={editing} people={people} onCancel={() => setEditing(null)}
        onSaved={async () => { setEditing(null); setNotice('证件已保存。'); await load(); }} />}
      {voiding && <ReasonPrompt label={`作废 ${voiding.employee.name} 的${voiding.values.certificateType ?? '证件'}的原因`} confirm="确认作废"
        onCancel={() => setVoiding(null)} onConfirm={async (reason) => {
          try { await voidCertificate(voiding.id, voiding.version, reason); setVoiding(null); setNotice('已作废，记录保留。'); await load(); }
          catch (err) { setError(message(err, '作废未完成，请刷新后重试。')); }
        }} />}
      {data && (
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>员工</th><th>证件类型</th>{cols.map((k) => <th key={k}>{head[k]}</th>)}<th>状态</th><th>原件</th><th>办理</th></tr></thead>
            <tbody>
              {data.items.length === 0 && <tr><td colSpan={cols.length + 5}>没有证件记录。</td></tr>}
              {data.items.map((x) => (
                <tr key={x.id}>
                  <td>{x.employee.name} · {x.employee.code}</td><td>{x.values.certificateType}</td>
                  {cols.map((k) => <td key={k}>{x.values[k] || '—'}</td>)}
                  <td><span className="biz-state" data-state={EXPIRY_STATE[x.expiry.state]}>{x.expiry.label}</span></td>
                  <td>
                    {x.originals.map((o) => x.can_download
                      ? <a key={o.id} href={certificateOriginalUrl(x.id, o.id)} download={o.filename}>{o.filename}</a>
                      : <span key={o.id}>{o.filename}</span>)}
                    {x.can_upload && <Upload item={x} onError={setError} onDone={async () => { setNotice('原件已上传。'); await load(); }} />}
                  </td>
                  <td>{x.writable && (
                    <>
                      <button type="button" className="quiet" onClick={() => setEditing({ draft: { id: x.id, ...EMPTY, ...x.values }, version: x.version, editable: x.editable })}>修改</button>
                      <button type="button" className="quiet" onClick={() => setVoiding(x)}>作废</button>
                    </>
                  )}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------ 我的提醒 */
function Notices() {
  const [items, setItems] = useState<NoticeItem[] | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try { setItems((await listNotices()).items); } catch (err) { setError(message(err)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!items) return <p>正在读取提醒…</p>;
  return (
    <ul className="notice-list">
      {items.length === 0 && <li className="muted">没有到期提醒。</li>}
      {items.map((n) => (
        <li key={n.id} data-read={n.read || !n.active}>
          <span className="biz-state" data-state={!n.active ? 'cancelled' : n.overdue ? 'blocked' : 'pending'}>
            {!n.active ? '已处理' : n.overdue ? '已到期' : n.module}
          </span>
          <span className="notice-title">{n.title}</span>
          {n.active && !n.read && <button type="button" className="quiet" onClick={async () => {
            try { await readNotice(n.id); await load(); } catch (err) { setError(message(err, '操作未完成，请刷新后重试。')); }
          }}>标为已读</button>}
        </li>
      ))}
    </ul>
  );
}

/* ------------------------------------------------------------ 提醒规则 */
const EMPTY_POLICY: ReminderPolicy = { name: '', module: 'CERTIFICATE', days_before: 30, repeat_days: 7, in_app: true, email: false,
  notify_employee: false, accounts: [], emails: [], enabled: true };

function PolicyForm({ value, version, modules, principals, onCancel, onSaved }: {
  value: ReminderPolicy; version: number; modules: Record<string, string>; principals: Principal[];
  onCancel: () => void; onSaved: () => Promise<void>;
}) {
  const [draft, setDraft] = useState(value);
  const [emails, setEmails] = useState(value.emails.join('\n'));
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    const { id, ...rest } = draft;
    const body = { ...(id ? { id } : {}), ...rest, emails: emails.split(/[\s,，;；]+/).filter(Boolean) };
    delete (body as { version?: number }).version;
    try { await saveReminderPolicy(body, version, reason.trim()); await onSaved(); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
  };
  const toggle = (actor: string) => setDraft({ ...draft, accounts: draft.accounts.includes(actor) ? draft.accounts.filter((a) => a !== actor) : [...draft.accounts, actor] });
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label="提醒规则">
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>规则名称<input required maxLength={100} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></label>
        <label>提醒对象<select value={draft.module} onChange={(e) => setDraft({ ...draft, module: e.target.value as ReminderPolicy['module'] })}>
          {Object.entries(modules).map(([k, v]) => <option key={k} value={k}>{v}到期</option>)}</select></label>
        <label>提前天数<input type="number" min={1} max={365} required value={draft.days_before} onChange={(e) => setDraft({ ...draft, days_before: Number(e.target.value) })} /></label>
        <label>邮件重复间隔（天）<input type="number" min={1} max={90} required value={draft.repeat_days} onChange={(e) => setDraft({ ...draft, repeat_days: Number(e.target.value) })} /></label>
        <label className="check-row"><input type="checkbox" checked={draft.in_app} onChange={(e) => setDraft({ ...draft, in_app: e.target.checked })} />站内提醒</label>
        <label className="check-row"><input type="checkbox" checked={draft.email} onChange={(e) => setDraft({ ...draft, email: e.target.checked })} />邮件提醒</label>
        <label className="check-row"><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />启用</label>
        {draft.in_app && (
          <fieldset className="business-form-wide">
            <legend>站内提醒接收账号</legend>
            {principals.length === 0 && <span className="muted">暂无可选账号。</span>}
            {principals.map((p) => <label key={p.actor} className="check-row">
              <input type="checkbox" checked={draft.accounts.includes(p.actor)} onChange={() => toggle(p.actor)} />{p.display_name || p.actor}</label>)}
          </fieldset>
        )}
        {draft.email && (
          <>
            <label className="business-form-wide">收件邮箱（每行一个）<textarea rows={3} value={emails} onChange={(e) => setEmails(e.target.value)} /></label>
            <label className="check-row"><input type="checkbox" checked={draft.notify_employee} onChange={(e) => setDraft({ ...draft, notify_employee: e.target.checked })} />同时发给员工本人（员工档案中的邮箱）</label>
          </>
        )}
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存规则</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Rules() {
  const [data, setData] = useState<ReminderSettings | null>(null);
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [editing, setEditing] = useState<{ value: ReminderPolicy; version: number } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { setData(await getReminders()); setError(''); } catch (err) { setError(message(err)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { if (data?.can_manage) listPrincipals().then((r) => setPrincipals(r.items)).catch(() => {}); }, [data?.can_manage]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取提醒规则…</p>;
  const names = Object.fromEntries(principals.map((p) => [p.actor, p.display_name || p.actor]));
  return (
    <div className="ledger">
      <p className={data.smtp.configured ? 'access-notice' : 'muted'}>{data.smtp.description}</p>
      <div className="business-search conduct-search">
        {data.can_manage && !editing && <button type="button" className="primary" onClick={() => setEditing({ value: { ...EMPTY_POLICY }, version: 0 })}>新增规则</button>}
        {data.can_manage && <button type="button" onClick={async () => {
          try { const c = await runReminders(); setNotice(`已检查：新增站内提醒 ${c.notices} 条，关闭 ${c.closed} 条；生成邮件 ${c.queued} 封，发送成功 ${c.sent} 封，失败 ${c.failed} 封。`); }
          catch (err) { setError(message(err, '检查未完成，请稍后重试。')); }
        }}>立即检查</button>}
      </div>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {editing && <PolicyForm key={editing.value.id ?? 'new'} value={editing.value} version={editing.version} modules={data.modules} principals={principals}
        onCancel={() => setEditing(null)} onSaved={async () => { setEditing(null); setNotice('提醒规则已保存。'); await load(); }} />}
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr><th>规则</th><th>对象</th><th>提前</th><th>站内</th><th>邮件</th><th>状态</th>{data.can_manage && <th>办理</th>}</tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={7}>还没有提醒规则。</td></tr>}
            {data.items.map((p) => (
              <tr key={p.id}>
                <td>{p.name}</td><td>{data.modules[p.module]}</td><td>{p.days_before} 天</td>
                <td>{p.in_app ? p.accounts.map((a) => names[a] ?? a).join('、') : '—'}</td>
                <td>{p.email ? [...p.emails, ...(p.notify_employee ? ['员工本人'] : [])].join('、') + `；每 ${p.repeat_days} 天` : '—'}</td>
                <td><span className="biz-state" data-state={p.enabled ? 'posted' : 'cancelled'}>{p.enabled ? '启用' : '停用'}</span></td>
                {data.can_manage && <td><button type="button" className="quiet" onClick={() => setEditing({ value: { ...p }, version: p.version })}>修改</button></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------ 邮件记录 */
function Outbox() {
  const [status, setStatus] = useState('');
  const [data, setData] = useState<{ items: MailItem[]; statuses: Record<string, string> } | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { listOutbox(status).then(setData).catch((err) => setError(message(err))); }, [status]);
  if (error) return <div className="react-error" role="alert"><p>{error}</p></div>;
  if (!data) return <p>正在读取邮件记录…</p>;
  return (
    <div className="ledger">
      <div className="business-search conduct-search">
        <select aria-label="发送结果" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">全部结果</option>{Object.entries(data.statuses).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <span className="muted">“结果未知”表示发送中途中断，系统不会自动重发，请人工核对。</span>
      </div>
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr><th>员工</th><th>事项</th><th>到期日期</th><th>收件人</th><th>生成时间</th><th>结果</th></tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={6}>没有邮件记录。</td></tr>}
            {data.items.map((m) => (
              <tr key={m.id}>
                <td>{m.employee.name} · {m.employee.code}</td><td>{m.label}</td><td>{m.due_on}</td><td>{m.recipient || '—'}</td>
                <td>{m.created_at.slice(0, 16).replace('T', ' ')}</td>
                <td><span className="biz-state" data-state={MAIL_STATE[m.status]}>{m.status_label}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const TABS = [['LEDGER', '证件台账'], ['NOTICES', '我的提醒'], ['RULES', '提醒规则'], ['OUTBOX', '邮件记录']] as const;

export function Certificates() {
  const [tab, setTab] = useState<typeof TABS[number][0]>('LEDGER');
  const [unread, setUnread] = useState(0);
  useEffect(() => { listNotices().then((r) => setUnread(r.unread)).catch(() => {}); }, [tab]);
  return (
    <div className="movement-page">
      <nav className="business-tabs" aria-label="证件与提醒">
        {TABS.map(([key, label]) => <button key={key} type="button" aria-pressed={tab === key} onClick={() => setTab(key)}>
          {label}{key === 'NOTICES' && unread > 0 && <span className="tab-count" aria-label={`${unread} 条未读`}>{unread}</span>}
        </button>)}
      </nav>
      {tab === 'LEDGER' && <Ledger />}
      {tab === 'NOTICES' && <Notices />}
      {tab === 'RULES' && <Rules />}
      {tab === 'OUTBOX' && <Outbox />}
    </div>
  );
}
