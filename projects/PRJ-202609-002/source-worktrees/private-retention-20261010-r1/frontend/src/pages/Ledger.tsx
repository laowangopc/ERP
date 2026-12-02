import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, ledgerExportUrl, listArchives, listLedger, saveLedgerRow, voidLedgerRow,
  type ArchiveListItem, type LedgerList, type LedgerRow, type LedgerSection,
} from '../lib/api';

const message = (error: unknown, fallback = '台账暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const MASTER = new Set(['employeeNo', 'name', 'joinDate', 'leaveDate', 'rowNumber']);

type Editing = { employee: string; key: string; version: number; values: Record<string, string>; before: Record<string, string> };

function RowForm({ section, editing, people, onCancel, onSave }: {
  section: LedgerSection; editing: Editing; people: ArchiveListItem[];
  onCancel: () => void; onSave: (editing: Editing, changes: Record<string, string>, reason: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState(editing);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const editable = section.fields.filter((f) => f.writable && !MASTER.has(f.key));
  const changes = Object.fromEntries(editable.map((f) => [f.key, (draft.values[f.key] ?? '').trim()])
    .filter(([k, v]) => v !== (draft.before[k] ?? '')));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try { await onSave(draft, changes, reason.trim()); } finally { setBusy(false); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label={(draft.version ? '修改' : '新增') + section.label}>
      <div className="business-form-grid">
        {!draft.version && (
          <label>员工
            <select required value={draft.employee} onChange={(e) => setDraft({ ...draft, employee: e.target.value })}>
              <option value="">选择员工…</option>
              {people.map((p) => <option key={p.id} value={p.id}>{p.values.name} · {p.values.employeeNo}</option>)}
            </select>
          </label>
        )}
        {editable.map((f) => (
          <label key={f.key}>{f.label}{f.sensitive && <span className="archive-badge archive-badge-secure">加密</span>}
            <input value={draft.values[f.key] ?? ''} maxLength={2000} onChange={(e) => setDraft({ ...draft, values: { ...draft.values, [f.key]: e.target.value } })} />
          </label>
        ))}
        <label>办理原因<input required minLength={2} maxLength={1000} value={reason} placeholder="例如：按审批登记" onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || !draft.employee || !Object.keys(changes).length || reason.trim().length < 2}>
          {busy ? '正在保存…' : draft.version ? '保存修改' : '新增'}
        </button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

/** One section of a company-wide ledger: list, add, edit, void, export. */
export function LedgerSectionView({ group, sectionKey }: { group: string; sectionKey: string }) {
  const [query, setQuery] = useState('');
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<LedgerList | null>(null);
  const [people, setPeople] = useState<ArchiveListItem[]>([]);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [voiding, setVoiding] = useState<LedgerRow | null>(null);
  const [voidReason, setVoidReason] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setError('');
    try { setData(await listLedger(group, sectionKey, query)); } catch (err) { setError(message(err)); }
  }, [group, sectionKey, query]);
  useEffect(() => { void load(); setEditing(null); setVoiding(null); }, [load]);
  useEffect(() => { listArchives('').then((r) => setPeople(r.items)).catch(() => {}); }, []);

  const section = data?.sections.find((s) => s.key === sectionKey);
  const run = async (work: () => Promise<unknown>, done: string) => {
    setError(''); setNotice('');
    try { await work(); setNotice(done); setEditing(null); setVoiding(null); await load(); } catch (err) { setError(message(err, '办理未完成，请刷新后重试。')); }
  };

  if (!data || !section) {
    return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取…</p>;
  }
  const columns = section.fields;
  return (
    <div className="ledger">
      <form className="business-search" onSubmit={(e) => { e.preventDefault(); setQuery(draftQuery.trim()); }}>
        <label>员工<input placeholder="工号或姓名" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} /></label>
        <button type="submit">查询</button>
        {data.can_export && <a className="button secondary" href={ledgerExportUrl(group, sectionKey, query)} download={section.label + '.xlsx'}>导出</a>}
        {data.can_create && !editing && (
          <button type="button" className="primary" onClick={() => setEditing({ employee: '', key: crypto.randomUUID(), version: 0, values: {}, before: {} })}>新增</button>
        )}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {editing && (
        <RowForm key={editing.key} section={section} editing={editing} people={people} onCancel={() => setEditing(null)}
          onSave={(e, changes, reason) => run(() => saveLedgerRow(group, sectionKey, e.employee, e.key, changes, e.version, reason), '已保存。')} />
      )}
      {voiding && (
        <div className="archive-contact-form">
          <p>作废 {voiding.employee.name} 的这条记录：记录保留但不再出现在列表与导出中。</p>
          <div className="archive-reason">
            <input aria-label="作废原因" placeholder="作废原因（必填）" value={voidReason} onChange={(e) => setVoidReason(e.target.value)} />
            <button type="button" className="primary" disabled={voidReason.trim().length < 2}
              onClick={() => void run(() => voidLedgerRow(group, sectionKey, voiding.employee.id, voiding.record_key, voiding.version, voidReason.trim()), '已作废。')}>确认作废</button>
            <button type="button" className="quiet" onClick={() => setVoiding(null)}>取消</button>
          </div>
        </div>
      )}
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr>{columns.map((c) => <th key={c.key}>{c.label}</th>)}<th>办理</th></tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={columns.length + 1}>暂无记录。</td></tr>}
            {data.items.map((row) => (
              <tr key={row.record_key}>
                {columns.map((c) => <td key={c.key}>{row.values[c.key] || '—'}</td>)}
                <td className="business-row-actions">
                  {row.writable && <button type="button" className="quiet" onClick={() => setEditing({ employee: row.employee.id, key: row.record_key,
                    version: row.version, values: { ...row.values }, before: { ...row.values } })}>修改</button>}
                  {row.writable && <button type="button" className="quiet" onClick={() => { setVoiding(row); setVoidReason(''); }}>作废</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.truncated && <p className="muted">仅显示前 2000 条，请按员工查询。</p>}
    </div>
  );
}
