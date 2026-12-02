import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, actOnPolicy, getPolicy, listPolicies, policyOriginalUrl, savePolicy, uploadPolicyOriginal,
  type PolicyDetail, type PolicyListItem,
} from '../lib/api';
import { ReasonPrompt } from './Conduct';

const message = (error: unknown, fallback = '制度暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const STATE: Record<string, string> = { DRAFT: 'draft', PUBLISHED: 'posted', RETIRED: 'cancelled' };
type Draft = { id?: string; title: string; category: string; summary: string; content: string };

function DraftForm({ value, version, onCancel, onSaved }: { value: Draft; version: number; onCancel: () => void; onSaved: (id: string) => Promise<void> }) {
  const [draft, setDraft] = useState(value);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    try { const saved = await savePolicy(draft, version, reason.trim()); await onSaved(saved.id); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label={draft.id ? '修改制度草稿' : '新建制度'}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>制度名称<input required maxLength={200} value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></label>
        <label>类别<input maxLength={50} placeholder="如：人事、行政、财务" value={draft.category} onChange={(e) => setDraft({ ...draft, category: e.target.value })} /></label>
        <label className="business-form-wide">摘要<input maxLength={1000} value={draft.summary} onChange={(e) => setDraft({ ...draft, summary: e.target.value })} /></label>
        <label className="business-form-wide">正文<textarea rows={12} value={draft.content} onChange={(e) => setDraft({ ...draft, content: e.target.value })} /></label>
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <p className="muted">保存的是草稿；发布后员工才能看到新内容，已发布的版本全部保留。</p>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存草稿</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function PublishForm({ detail, onDone, onCancel }: { detail: PolicyDetail; onDone: () => Promise<void>; onCancel: () => void }) {
  const [label, setLabel] = useState('');
  const [effectiveOn, setEffectiveOn] = useState(new Date().toISOString().slice(0, 10));
  const [picked, setPicked] = useState<string[]>(detail.current?.original_ids ?? []);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    try {
      await actOnPolicy(detail.id, 'publish', detail.version, reason.trim(), { version_label: label.trim(), effective_on: effectiveOn, original_ids: picked });
      await onDone();
    } catch (err) { setError(message(err, '发布未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label="发布制度">
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>版本号<input required maxLength={50} placeholder="如：2026 版" value={label} onChange={(e) => setLabel(e.target.value)} /></label>
        <label>生效日期<input type="date" required value={effectiveOn} onChange={(e) => setEffectiveOn(e.target.value)} /></label>
        {(detail.originals ?? []).length > 0 && (
          <fieldset className="business-form-wide">
            <legend>随本版本发布的原件</legend>
            {detail.originals!.map((o) => <label key={o.id} className="check-row">
              <input type="checkbox" checked={picked.includes(o.id)} onChange={(e) => setPicked(e.target.checked ? [...picked, o.id] : picked.filter((x) => x !== o.id))} />
              {o.filename}</label>)}
          </fieldset>
        )}
        <label>发布说明<input required minLength={2} placeholder="如：经办公会审议通过" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2 || !label.trim()}>发布</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Detail({ id, onChanged }: { id: string; onChanged: () => Promise<void> }) {
  const [detail, setDetail] = useState<PolicyDetail | null>(null);
  const [mode, setMode] = useState<'' | 'edit' | 'publish' | 'retire'>('');
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { setDetail(await getPolicy(id)); setError(''); } catch (err) { setError(message(err)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  const refresh = async (note: string) => { setMode(''); setNotice(note); await load(); await onChanged(); };
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取制度…</p>;
  const current = detail.current;
  return (
    <section className="panel policy-detail" aria-label="制度内容">
      <header className="movement-detail-head">
        <h3>{current?.title ?? detail.draft?.title}</h3>
        <span className="biz-state" data-state={STATE[detail.status]}>{detail.status_label}{current ? ' · ' + current.version_label : ''}</span>
      </header>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {current && (
        <>
          <p className="muted">{current.category || '未分类'} · {current.effective_on} 起生效 · {current.published_by} 发布</p>
          {current.summary && <p>{current.summary}</p>}
          {current.content && <div className="policy-content pre-wrap">{current.content}</div>}
          {current.originals.length > 0 && <ul className="movement-changes">
            {current.originals.map((o) => <li key={o.id}><span>原件</span><a href={policyOriginalUrl(detail.id, o.id)} download={o.filename}>{o.filename}</a></li>)}
          </ul>}
        </>
      )}
      {!current && <p className="muted">尚未发布。</p>}
      {detail.can_edit && detail.draft && (
        <div className="policy-editor">
          <h4>草稿{detail.draft_changed ? '（有未发布的修改）' : '（与当前版本一致）'}</h4>
          {mode === '' && <div className="actions">
            <button type="button" className="secondary" onClick={() => setMode('edit')}>修改草稿</button>
            <button type="button" className="primary" onClick={() => setMode('publish')}>发布新版本</button>
            {detail.status === 'PUBLISHED' && <button type="button" className="quiet" onClick={() => setMode('retire')}>废止</button>}
            <span className="certificate-upload">
              <input type="file" aria-label="上传制度原件" accept=".pdf,.png,.jpg,.jpeg,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
              <button type="button" className="quiet" disabled={!file} onClick={async () => {
                if (!file) return;
                try { await uploadPolicyOriginal(detail.id, file, detail.version, '上传制度原件'); setFile(null); await refresh('原件已上传，发布时可选择随版本发布。'); }
                catch (err) { setError(message(err, '上传未完成，请检查文件后重试。')); }
              }}>上传原件</button>
            </span>
          </div>}
          {mode === 'edit' && <DraftForm value={{ id: detail.id, ...detail.draft }} version={detail.version} onCancel={() => setMode('')}
            onSaved={() => refresh('草稿已保存。')} />}
          {mode === 'publish' && <PublishForm detail={detail} onCancel={() => setMode('')} onDone={() => refresh('新版本已发布。')} />}
          {mode === 'retire' && <ReasonPrompt label="废止原因" confirm="确认废止" onCancel={() => setMode('')} onConfirm={async (reason) => {
            try { await actOnPolicy(detail.id, 'retire', detail.version, reason); await refresh('制度已废止，员工不再看到。'); }
            catch (err) { setError(message(err, '废止未完成，请刷新后重试。')); }
          }} />}
          {(detail.versions ?? []).length > 0 && (
            <><h4>发布记录</h4><ul className="movement-changes">
              {detail.versions!.map((v) => <li key={v.version_label}><span>{v.version_label} · {v.effective_on} 起 · {v.published_by}</span>{v.note}</li>)}
            </ul></>
          )}
        </div>
      )}
    </section>
  );
}

export function Policies() {
  const [query, setQuery] = useState('');
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<{ items: PolicyListItem[]; can_edit: boolean } | null>(null);
  const [selected, setSelected] = useState('');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try { setData(await listPolicies(query)); setError(''); } catch (err) { setError(message(err)); }
  }, [query]);
  useEffect(() => { void load(); }, [load]);
  return (
    <div className="movement-page">
      <form className="business-search conduct-search" onSubmit={(e) => { e.preventDefault(); setQuery(draftQuery.trim()); }}>
        <input aria-label="查询制度" placeholder="制度名称、类别或正文关键词" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
        <button type="submit">查询</button>
        {data?.can_edit && !creating && <button type="button" className="primary" onClick={() => setCreating(true)}>新建制度</button>}
      </form>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {creating && <DraftForm value={{ title: '', category: '', summary: '', content: '' }} version={0} onCancel={() => setCreating(false)}
        onSaved={async (id) => { setCreating(false); await load(); setSelected(id); }} />}
      {!data && !error && <p>正在读取制度库…</p>}
      {data && (
        <div className="policy-layout">
          <ul className="policy-list" aria-label="制度列表">
            {data.items.length === 0 && <li className="muted">{query ? '没有找到相关制度。' : '还没有制度。'}</li>}
            {data.items.map((p) => (
              <li key={p.id}>
                <button type="button" aria-pressed={p.id === selected} onClick={() => setSelected(p.id)}>
                  <strong>{p.title}</strong>
                  <small>{p.category || '未分类'}{p.version_label ? ' · ' + p.version_label : ''}{data.can_edit && p.status !== 'PUBLISHED' ? ' · ' + p.status_label : ''}
                    {p.has_draft_changes ? ' · 有未发布修改' : ''}</small>
                </button>
              </li>
            ))}
          </ul>
          {selected ? <Detail key={selected} id={selected} onChanged={load} /> : <p className="muted">选择左侧制度查看内容。</p>}
        </div>
      )}
    </div>
  );
}
