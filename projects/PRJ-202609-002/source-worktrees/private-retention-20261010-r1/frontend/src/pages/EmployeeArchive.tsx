import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import {
  ApiError, archiveUrls, getArchive, getDictionary, importArchives, listArchives, saveArchive, voidContact,
  type ArchiveEntry, type ArchiveField, type ArchiveListItem, type ArchiveSection, type ArchiveView, type ImportReport,
} from '../lib/api';

const message = (error: unknown, fallback = '员工档案暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const LOCK_LABEL = { master: '任职信息', computed: '系统计算' } as const;

/** Only values the user actually changed, for fields they may write. */
export function changedValues(fields: ArchiveField[], before: Record<string, string>, draft: Record<string, string>) {
  const result: Record<string, string> = {};
  for (const field of fields) {
    if (!field.writable) continue;
    const next = (draft[field.key] ?? '').trim();
    if (next !== (before[field.key] ?? '')) result[field.key] = next;
  }
  return result;
}

function groups(fields: ArchiveField[]) {
  const map = new Map<string, ArchiveField[]>();
  for (const field of fields) map.set(field.group, [...(map.get(field.group) ?? []), field]);
  return [...map.entries()];
}

function FieldInput({ field, value, options, onChange }: {
  field: ArchiveField; value: string; options?: string[]; onChange: (value: string) => void;
}) {
  if (field.dictionary && options) {
    return (
      <select aria-label={field.label} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">（未填写）</option>
        {!options.includes(value) && value && <option value={value}>{value}（不在字典中）</option>}
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    );
  }
  return <input aria-label={field.label} value={value} maxLength={2000} onChange={(e) => onChange(e.target.value)} />;
}

function Badges({ field, value }: { field: ArchiveField; value: string }) {
  return (
    <>
      {field.locked && <span className="archive-badge">{LOCK_LABEL[field.locked]}</span>}
      {field.movement_only && value && <span className="archive-badge">异动办理</span>}
      {field.sensitive && <span className="archive-badge archive-badge-secure" title="加密保存">加密</span>}
      {field.mode === 'MASKED' && <span className="archive-badge">脱敏</span>}
    </>
  );
}

function ReasonBar({ busy, label, onSubmit, onCancel }: { busy: boolean; label: string; onSubmit: (reason: string) => void; onCancel: () => void }) {
  const [reason, setReason] = useState('');
  return (
    <div className="archive-reason">
      <input aria-label="修改原因" placeholder="修改原因（必填）" maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
      <button type="button" className="primary" disabled={busy || reason.trim().length < 2} onClick={() => onSubmit(reason.trim())}>{busy ? '正在保存…' : label}</button>
      <button type="button" className="quiet" onClick={onCancel}>取消</button>
    </div>
  );
}

function BaseSection({ section, employeeId, dictionary, onSaved }: {
  section: ArchiveSection; employeeId: string; dictionary: Record<string, string[]>; onSaved: (view: ArchiveView) => void;
}) {
  const entry = section.entries[0];
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { setEditing(false); setDraft({}); setError(''); }, [employeeId, entry.version]);
  const changes = changedValues(section.fields, entry.values, { ...entry.values, ...draft });

  const submit = async (reason: string) => {
    setBusy(true); setError('');
    try {
      onSaved(await saveArchive(employeeId, 'BASE', 'main', changes, entry.version, reason));
    } catch (err) {
      setError(message(err, '保存未完成，请重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel" aria-label={section.label}>
      <div className="panel-heading">
        <h2>{section.label}</h2>
        <span className="muted">{entry.changes ? `已修改 ${entry.changes} 次` : '尚未补充'}</span>
        {section.writable && !editing && <button type="button" onClick={() => setEditing(true)}>编辑</button>}
      </div>
      {groups(section.fields).map(([group, fields]) => (
        <div key={group} className="archive-group">
          <h3>{group}</h3>
          <dl className="archive-facts">
            {fields.map((field) => {
              const value = draft[field.key] ?? entry.values[field.key] ?? '';
              const locked = field.movement_only && !!entry.values[field.key];
              return (
                <div key={field.key} data-changed={field.key in changes || undefined}>
                  <dt>{field.label}<Badges field={field} value={entry.values[field.key] ?? ''} /></dt>
                  <dd>
                    {editing && field.writable && !locked
                      ? <FieldInput field={field} value={value} options={field.dictionary ? dictionary[field.dictionary] : undefined}
                          onChange={(v) => setDraft((d) => ({ ...d, [field.key]: v }))} />
                      : (entry.values[field.key] || <span className="muted">—</span>)}
                  </dd>
                </div>
              );
            })}
          </dl>
        </div>
      ))}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {editing && (
        <div className="archive-sticky">
          <span>{Object.keys(changes).length ? `已修改 ${Object.keys(changes).length} 项` : '尚未修改'}</span>
          {Object.keys(changes).length > 0
            ? <ReasonBar busy={busy} label="保存档案" onSubmit={(r) => void submit(r)} onCancel={() => { setEditing(false); setDraft({}); }} />
            : <button type="button" className="quiet" onClick={() => setEditing(false)}>退出编辑</button>}
        </div>
      )}
    </section>
  );
}

function ContactsSection({ section, employeeId, onSaved }: { section: ArchiveSection; employeeId: string; onSaved: (view: ArchiveView) => void }) {
  const own = section.fields.filter((f) => !f.locked);
  const [editing, setEditing] = useState<{ key: string; version: number; values: Record<string, string> } | null>(null);
  const [voiding, setVoiding] = useState<ArchiveEntry | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const before = editing ? section.entries.find((e) => e.record_key === editing.key)?.values ?? {} : {};
  const changes = editing ? changedValues(own, before, editing.values) : {};

  const run = async (work: () => Promise<ArchiveView>) => {
    setBusy(true); setError('');
    try {
      onSaved(await work()); setEditing(null); setVoiding(null);
    } catch (err) {
      setError(message(err, '保存未完成，请重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel" aria-label={section.label}>
      <div className="panel-heading">
        <h2>{section.label}</h2>
        {section.writable && !editing && (
          <button type="button" onClick={() => setEditing({ key: crypto.randomUUID(), version: 0, values: {} })}>新增联系人</button>
        )}
      </div>
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr>{own.map((f) => <th key={f.key}>{f.label}</th>)}<th>状态</th>{section.writable && <th>办理</th>}</tr></thead>
          <tbody>
            {section.entries.length === 0 && <tr><td colSpan={own.length + 2}>暂无紧急联系人。</td></tr>}
            {section.entries.map((entry) => (
              <tr key={entry.record_key} data-voided={entry.voided ? true : undefined}>
                {own.map((f) => <td key={f.key}>{entry.values[f.key] || '—'}</td>)}
                <td>{entry.voided ? <span className="biz-state" data-state="cancelled" title={entry.voided.reason}>已作废</span> : '有效'}</td>
                {section.writable && (
                  <td className="business-row-actions">
                    {!entry.voided && <button type="button" className="quiet" onClick={() => setEditing({ key: entry.record_key, version: entry.version, values: { ...entry.values } })}>修改</button>}
                    {!entry.voided && <button type="button" className="quiet" onClick={() => setVoiding(entry)}>作废</button>}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {editing && (
        <div className="archive-contact-form">
          <div className="business-form-grid">
            {own.filter((f) => f.writable).map((f) => (
              <label key={f.key}>{f.label}
                <input value={editing.values[f.key] ?? ''} maxLength={2000}
                  onChange={(e) => setEditing({ ...editing, values: { ...editing.values, [f.key]: e.target.value } })} />
              </label>
            ))}
          </div>
          {Object.keys(changes).length > 0
            ? <ReasonBar busy={busy} label={editing.version ? '保存修改' : '新增联系人'} onCancel={() => setEditing(null)}
                onSubmit={(r) => void run(() => saveArchive(employeeId, 'CONTACTS', editing.key, changes, editing.version, r))} />
            : <button type="button" className="quiet" onClick={() => setEditing(null)}>取消</button>}
        </div>
      )}
      {voiding && (
        <div className="archive-contact-form">
          <p>作废“{voiding.values.contactName || '联系人'}”：记录保留，标记为已作废。</p>
          <ReasonBar busy={busy} label="确认作废" onCancel={() => setVoiding(null)}
            onSubmit={(r) => void run(() => voidContact(employeeId, voiding.record_key, voiding.version, r))} />
        </div>
      )}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
    </section>
  );
}

function ImportPanel({ onDone, onClose }: { onDone: () => void; onClose: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [reason, setReason] = useState('');
  const [report, setReport] = useState<ImportReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async (mode: 'check' | 'apply') => {
    if (!file) return;
    setBusy(true); setError('');
    try {
      const result = await importArchives(file, mode, reason.trim());
      setReport(result);
      if (result.applied) onDone();
    } catch (err) {
      setError(message(err, '导入未完成，请检查文件后重试。'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel archive-import" aria-label="导入员工档案">
      <div className="panel-heading"><h2>导入员工档案</h2><button type="button" className="quiet" onClick={onClose}>关闭</button></div>
      <p className="muted">按员工编号匹配已有员工，留空不修改；先检查，全部通过后再导入（一次性写入，任何一行有问题都不会写入）。
        <a href={archiveUrls.template} download="员工档案导入模板.xlsx">下载导入模板</a></p>
      <div className="business-form-grid">
        <label>Excel 文件<input type="file" accept=".xlsx" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setReport(null); }} /></label>
        <label>导入说明<input value={reason} maxLength={1000} placeholder="例如：导入 2026 年历史档案" onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="button" disabled={!file || busy || reason.trim().length < 2} onClick={() => void run('check')}>检查</button>
        <button type="button" className="primary" disabled={!report || report.errors > 0 || report.applied || busy} onClick={() => void run('apply')}>确认导入</button>
      </div>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {report && (
        <>
          <p role="status">{report.applied ? '已导入：' : '检查结果：'}共 {report.total} 行，{report.errors} 行有问题，将修改 {report.employees} 位员工的 {report.fields} 项资料。</p>
          <div className="business-table-wrap">
            <table className="business-table">
              <thead><tr><th>行</th><th>员工编号</th><th>姓名</th><th>修改项</th><th>问题</th></tr></thead>
              <tbody>
                {report.rows.map((r) => (
                  <tr key={r.row} data-error={r.error ? true : undefined}>
                    <td>{r.row}</td><td>{r.employee_no || '—'}</td><td>{r.name || '—'}</td><td>{r.fields}</td><td>{r.error || '通过'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export function EmployeeArchive() {
  const [query, setQuery] = useState('');
  const [draftQuery, setDraftQuery] = useState('');
  const [list, setList] = useState<{ items: ArchiveListItem[]; truncated: boolean; can_import: boolean; can_export: boolean } | null>(null);
  const [selected, setSelected] = useState<string>('');
  const [view, setView] = useState<ArchiveView | null>(null);
  const [tab, setTab] = useState<'BASE' | 'CONTACTS'>('BASE');
  const [dictionary, setDictionary] = useState<Record<string, string[]>>({});
  const [error, setError] = useState('');
  const [importing, setImporting] = useState(false);

  const loadList = useCallback(async (q: string) => {
    setError('');
    try {
      const result = await listArchives(q);
      setList(result);
      setSelected((current) => current || result.items[0]?.id || '');
    } catch (err) {
      setError(message(err));
    }
  }, []);
  useEffect(() => { void loadList(query); }, [loadList, query]);
  useEffect(() => {
    getDictionary().then((d) => setDictionary(Object.fromEntries(d.categories.map((c) => [c.category, c.items.map((i) => i.value)])))).catch(() => {});
  }, []);
  useEffect(() => {
    if (!selected) { setView(null); return; }
    const abort = new AbortController();
    getArchive(selected, abort.signal).then(setView).catch((err) => { if ((err as Error).name !== 'AbortError') setError(message(err)); });
    return () => abort.abort();
  }, [selected]);

  const section = useMemo(() => view?.sections.find((s) => s.key === tab) ?? view?.sections[0], [view, tab]);
  const submit = (event: FormEvent) => { event.preventDefault(); setQuery(draftQuery.trim()); };

  if (!list) {
    return error ? <div className="react-error" role="alert"><p>{error}</p><button type="button" onClick={() => void loadList(query)}>重新读取</button></div>
      : <p>正在读取员工档案…</p>;
  }
  return (
    <div className="access-layout archive-layout">
      <section className="panel access-list" aria-label="员工">
        <form className="archive-search" onSubmit={submit}>
          <input aria-label="工号或姓名" placeholder="工号或姓名" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
          <button type="submit">查询</button>
        </form>
        <div className="archive-tools">
          {list.can_export && <a className="button secondary" href={archiveUrls.list(query)} download="员工档案.xlsx">导出列表</a>}
          {list.can_import && <button type="button" onClick={() => setImporting(true)}>导入</button>}
        </div>
        {list.items.length === 0 && <p className="muted">没有可查看的员工档案。</p>}
        <ul>
          {list.items.map((item) => (
            <li key={item.id}>
              <button type="button" aria-current={item.id === selected} onClick={() => { setSelected(item.id); setTab('BASE'); }}>
                <strong>{item.values.name ?? '（姓名不可见）'}</strong>
                <span className="muted">{[item.values.employeeNo, item.values.department, item.values.position, item.values.status].filter(Boolean).join(' · ')}</span>
              </button>
            </li>
          ))}
        </ul>
        {list.truncated && <p className="muted">仅显示前 500 位，请按工号或姓名查询。</p>}
      </section>

      <div className="archive-main">
        {importing && <ImportPanel onClose={() => setImporting(false)} onDone={() => { void loadList(query); if (selected) void getArchive(selected).then(setView); }} />}
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        {view && section && (
          <>
            <div className="archive-head">
              <div>
                <h2>{view.employee.name ?? '员工档案'}</h2>
                <span className="muted">{[view.employee.employeeNo, view.employee.department, view.employee.position, view.employee.status].filter(Boolean).join(' · ')}</span>
              </div>
              {view.can_export && <a className="button secondary" href={archiveUrls.one(view.employee.id)}
                download={`员工档案-${view.employee.employeeNo ?? view.employee.id.slice(0, 8)}.xlsx`}>导出档案</a>}
            </div>
            <nav className="business-tabs" aria-label="档案类别">
              {view.sections.map((s) => (
                <button key={s.key} type="button" aria-pressed={s.key === section.key} onClick={() => setTab(s.key)}>
                  {s.label}{s.multiple ? `（${s.entries.filter((e) => !e.voided).length}）` : ''}
                </button>
              ))}
            </nav>
            {section.key === 'BASE'
              ? <BaseSection section={section} employeeId={view.employee.id} dictionary={dictionary} onSaved={setView} />
              : <ContactsSection section={section} employeeId={view.employee.id} onSaved={setView} />}
          </>
        )}
        {!view && !error && list.items.length > 0 && <p>正在读取档案…</p>}
      </div>
    </div>
  );
}
