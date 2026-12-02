import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, actOnTemplate, checkTemplate, generateDocument, listArchives, listTemplates, listViolations, saveTemplate, templateFields,
  templateFileUrl, uploadTemplateFile,
  type TemplateItem, type TemplateList,
} from '../lib/api';
import { ReasonPrompt } from './Conduct';

const message = (error: unknown, fallback = '模板暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const STATE: Record<string, string> = { DRAFT: 'draft', PUBLISHED: 'posted', DISABLED: 'cancelled' };

/* ------------------------------------------------------------ 生成文书 */
function Generate({ data }: { data: TemplateList }) {
  const usable = data.items.filter((t) => t.status === 'PUBLISHED');
  const [templateId, setTemplateId] = useState(usable[0]?.id ?? '');
  const [sources, setSources] = useState<{ id: string; label: string }[]>([]);
  const [sourceId, setSourceId] = useState('');
  const [missing, setMissing] = useState<string[] | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const template = usable.find((t) => t.id === templateId);
  useEffect(() => {
    setSources([]); setSourceId(''); setMissing(null); setError('');
    if (!template) return;
    const load = template.module === 'ARCHIVE'
      ? listArchives('').then((r) => r.items.map((p) => ({ id: p.id, label: `${p.values.name} · ${p.values.employeeNo}` })))
      : listViolations('', '').then((r) => r.items.filter((v) => v.status !== 'VOIDED').map((v) => ({ id: v.id, label: `${v.code} · ${v.employee.name} · ${v.title}` })));
    load.then(setSources).catch((err) => setError(message(err, '没有可用的记录，请确认相关查看权限。')));
  }, [template]);
  useEffect(() => {
    setMissing(null);
    if (templateId && sourceId) checkTemplate(templateId, sourceId).then((r) => setMissing(r.missing)).catch((err) => setError(message(err)));
  }, [templateId, sourceId]);
  if (usable.length === 0) return <p className="muted">还没有已发布的模板。</p>;
  return (
    <div className="ledger">
      <form className="business-search conduct-search" aria-label="生成文书" onSubmit={async (e: FormEvent) => {
        e.preventDefault(); setError(''); setNotice('');
        try { await generateDocument(templateId, sourceId, (template?.name ?? '文书') + '.docx'); setNotice('文书已生成并下载，请核对后再使用；系统不代为签署或送达。'); }
        catch (err) { setError(message(err, '生成未完成，请稍后重试。')); }
      }}>
        <select aria-label="模板" value={templateId} onChange={(e) => setTemplateId(e.target.value)}>
          {usable.map((t) => <option key={t.id} value={t.id}>{t.name}（{t.module_label}）</option>)}
        </select>
        <select aria-label={template?.module === 'VIOLATION' ? '违纪单' : '员工'} required value={sourceId} onChange={(e) => setSourceId(e.target.value)}>
          <option value="">{template?.module === 'VIOLATION' ? '选择违纪单…' : '选择员工…'}</option>
          {sources.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
        <button type="submit" className="primary" disabled={!sourceId}>生成并下载</button>
      </form>
      {missing && missing.length > 0 && <p className="muted" role="status">以下字段为空或无权查看，生成后会留空：{missing.join('、')}</p>}
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
    </div>
  );
}

/* ------------------------------------------------------------ 模板管理 */
function FieldsHelp({ module }: { module: string }) {
  const [fields, setFields] = useState<{ key: string; label: string }[]>([]);
  useEffect(() => { templateFields(module).then((r) => setFields(r.items)).catch(() => {}); }, [module]);
  return (
    <details className="template-fields">
      <summary>可用字段（在 Word / Excel 中写作 {'{{字段}}'}）</summary>
      <ul>{fields.map((f) => <li key={f.key}><code>{`{{${f.key}}}`}</code>{f.label}</li>)}</ul>
    </details>
  );
}

function TemplateForm({ modules, onCancel, onSaved }: { modules: Record<string, string>; onCancel: () => void; onSaved: () => Promise<void> }) {
  const [value, setValue] = useState({ code: '', name: '', module: 'ARCHIVE', notes: '' });
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  return (
    <form className="archive-contact-form" aria-label="新建模板" onSubmit={async (e) => {
      e.preventDefault(); setError('');
      try { await saveTemplate(value, 0, reason.trim()); await onSaved(); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
    }}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        <label>模板编码<input required pattern="[A-Za-z0-9_\-]{2,40}" placeholder="如 WJ_NOTICE" value={value.code} onChange={(e) => setValue({ ...value, code: e.target.value })} /></label>
        <label>模板名称<input required maxLength={100} value={value.name} onChange={(e) => setValue({ ...value, name: e.target.value })} /></label>
        <label>用途<select value={value.module} onChange={(e) => setValue({ ...value, module: e.target.value })}>
          {Object.entries(modules).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label>说明<input maxLength={1000} value={value.notes} onChange={(e) => setValue({ ...value, notes: e.target.value })} /></label>
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function TemplateCard({ item, data, onChanged }: { item: TemplateItem; data: TemplateList; onChanged: (note: string) => Promise<void> }) {
  const [file, setFile] = useState<File | null>(null);
  const [publishing, setPublishing] = useState<string>('');
  const [disabling, setDisabling] = useState(false);
  const [error, setError] = useState('');
  return (
    <section className="panel template-card" aria-label={'模板 ' + item.name}>
      <header className="movement-detail-head">
        <h3>{item.name} <small className="muted">{item.code} · {item.module_label}</small></h3>
        <span className="biz-state" data-state={STATE[item.status]}>{item.status_label}</span>
      </header>
      {item.notes && <p className="muted">{item.notes}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <table className="business-table">
        <thead><tr><th>文件版本</th><th>字段</th><th>上传</th><th>办理</th></tr></thead>
        <tbody>
          {item.files.length === 0 && <tr><td colSpan={4}>还没有上传模板文件。</td></tr>}
          {item.files.map((f) => (
            <tr key={f.id}>
              <td>{data.can_download ? <a href={templateFileUrl(item.id, f.id)} download={f.filename}>{f.filename}</a> : f.filename}
                {item.published?.id === f.id && <span className="biz-state" data-state="posted">使用中</span>}</td>
              <td>{f.placeholders.length} 个</td><td>{f.uploaded_by} · {f.uploaded_at.slice(0, 10)}</td>
              <td>{data.can_manage && item.published?.id !== f.id && <button type="button" className="quiet" onClick={() => setPublishing(f.id)}>发布此版本</button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {publishing && <ReasonPrompt label="发布说明" confirm="确认发布" onCancel={() => setPublishing('')} onConfirm={async (reason) => {
        try { await actOnTemplate(item.id, 'publish', item.version, reason, { file_id: publishing }); setPublishing(''); await onChanged('模板已发布。'); }
        catch (err) { setError(message(err, '发布未完成，请刷新后重试。')); }
      }} />}
      {disabling && <ReasonPrompt label="停用原因" confirm="确认停用" onCancel={() => setDisabling(false)} onConfirm={async (reason) => {
        try { await actOnTemplate(item.id, 'disable', item.version, reason); setDisabling(false); await onChanged('模板已停用。'); }
        catch (err) { setError(message(err, '停用未完成，请刷新后重试。')); }
      }} />}
      <div className="actions">
        {data.can_upload && <span className="certificate-upload">
          <input type="file" aria-label={'上传模板文件 ' + item.name} accept=".docx,.xlsx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <button type="button" className="secondary" disabled={!file} onClick={async () => {
            if (!file) return;
            setError('');
            try { await uploadTemplateFile(item.id, file, item.version, '上传模板文件'); setFile(null); await onChanged('模板文件已上传，发布后生效。'); }
            catch (err) { setError(message(err, '上传未完成，请检查文件后重试。')); }
          }}>上传新版本</button>
        </span>}
        {data.can_manage && item.status === 'PUBLISHED' && !disabling && <button type="button" className="quiet" onClick={() => setDisabling(true)}>停用</button>}
      </div>
      <FieldsHelp module={item.module} />
    </section>
  );
}

function Manage({ data, reload }: { data: TemplateList; reload: () => Promise<void> }) {
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState('');
  const changed = async (note: string) => { setNotice(note); await reload(); };
  return (
    <div className="ledger">
      {data.can_create && !creating && <div className="business-search conduct-search">
        <button type="button" className="primary" onClick={() => setCreating(true)}>新建模板</button>
        <span className="muted">支持 .docx、.xlsx；不支持含宏文件。生成的文书按生成人的字段权限填写。</span>
      </div>}
      {creating && <TemplateForm modules={data.modules} onCancel={() => setCreating(false)} onSaved={async () => { setCreating(false); await changed('模板已创建，请上传模板文件。'); }} />}
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {data.items.length === 0 && <p className="muted">还没有模板。</p>}
      {data.items.map((t) => <TemplateCard key={t.id + ':' + t.version} item={t} data={data} onChanged={changed} />)}
    </div>
  );
}

export function Templates() {
  const [tab, setTab] = useState<'GENERATE' | 'MANAGE'>('GENERATE');
  const [data, setData] = useState<TemplateList | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    try { setData(await listTemplates()); setError(''); } catch (err) { setError(message(err)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取文书模板…</p>;
  return (
    <div className="movement-page">
      {data.can_manage && (
        <nav className="business-tabs" aria-label="文书模板">
          <button type="button" aria-pressed={tab === 'GENERATE'} onClick={() => setTab('GENERATE')}>生成文书</button>
          <button type="button" aria-pressed={tab === 'MANAGE'} onClick={() => setTab('MANAGE')}>模板管理</button>
        </nav>
      )}
      {tab === 'GENERATE' ? <Generate key={data.items.map((t) => t.id + t.status).join()} data={data} /> : <Manage data={data} reload={load} />}
    </div>
  );
}
