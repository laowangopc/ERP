// 文件档案与借阅 (web/documents.js). The host reads, guards stale dialogs and forms, builds every
// text and sends every write; these pages lay the data out. Buttons keep data-doc-action /
// data-doc-open, forms keep doc-create / doc-command with their data-* and field names.
import { Confirm, Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

export interface DocButton { action: string; label: string; className?: string }
export const DocAction = ({ action, label, className }: DocButton) =>
  <button type="button" data-doc-action={action} className={className}>{label}</button>;
const OpenDoc = ({ id, label }: { id: string; label: string }) => <button type="button" data-doc-open={id}>{label}</button>;

export interface DocumentsProps { rows: { id: string; title: string; status: string; version: string }[] }

export function Documents({ rows }: DocumentsProps) {
  return <>
    <p>原件、版本、编号、保留期限和借还记录放在同一台账。登记保留期限不会自动删除文件。</p>
    <div className="actions"><DocAction action="new" label="建立文件档案" className="primary" /></div>
    <div className="section-gap">
      {rows.length ? rows.map(row => (
        <div key={row.id} className="record">
          <div className="record-main"><p className="record-title">{row.title}</p>
            <div className="record-meta"><span className="status">{row.status}</span><span>{row.version}</span></div></div>
          <OpenDoc id={row.id} label="查看档案" />
        </div>
      )) : <p className="muted">还没有文件档案。建立后上传原件，再编号归档。</p>}
    </div>
  </>;
}

export interface DocumentCreateProps {
  fields: SealField[]; category: string; due: SealField; previous: string; testCheck: boolean;
}

export function DocumentCreate({ fields, category, due, previous, testCheck }: DocumentCreateProps) {
  return (
    <form id="doc-create">
      <p className="note-block">请为每个文件版本单独建档。新版正式归档前，旧版仍是当前版本；旧版正在借阅时不能替换。</p>
      <div className="field-grid">
        {fields.map(f => <Field key={f.name} {...f} />)}
        <label>文件分类<select name="category" defaultValue={category}>
          <option value="company">公司资料</option><option value="policy">制度文件</option><option value="administrative">行政资料</option>
        </select></label>
        <Field {...due} />
      </div>
      <label>建档说明<textarea name="note" required minLength={2} maxLength={500} /></label>
      <input type="hidden" name="previous_id" value={previous} />
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <div className="form-footer"><button className="primary">保存版本</button><DocAction action="list" label="返回列表" /></div>
    </form>
  );
}

export type DocumentDetailProps = { loading: true } | {
  loading?: false;
  eyebrow: string; title: string; lead: string; problems: string[]; rows: Rows;
  actions: DocButton[]; packageHref: string | null; uploadLabel: string;
  originals: ({ error: string } | { href: string; filename: string; reason: string })[];
  related: { id: string; label: string }[];
  history: { title: string; meta: string; note: string }[];
};

export function DocumentDetail(p: DocumentDetailProps) {
  if (p.loading) return <><p>正在读取本份档案，请稍候。</p><DocAction action="list" label="返回档案列表" /></>;
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.title}</h3><p>{p.lead}</p></section>
    {p.problems.length ? <div className="note-block">{p.problems.map((t, i) => <p key={i}>{t}</p>)}</div> : null}
    <Summary rows={p.rows} />
    <div className="actions">
      {p.actions.map((b, i) => <DocAction key={i} {...b} />)}
      {p.packageHref ? <a className="link-button" href={p.packageHref}>下载档案包</a> : null}
      <DocAction action="list" label="返回档案列表" />
    </div>
    <section className="section-gap"><h3>文件原件与办理依据</h3>
      <p className="small muted">每件不超过 8 MB；历史原件和借还依据保留，不会因新版本覆盖。</p>
      <DocAction action="upload" label={p.uploadLabel} />
      {p.originals.length ? p.originals.map((o, i) => 'error' in o ? <p key={i} className="note-block">{o.error}</p>
        : <div key={i} className="wf-material"><a href={o.href}>{o.filename}</a><p>{o.reason}</p></div>)
        : <p className="muted">还没有原件。请先上传文件，再办理编号归档。</p>}
    </section>
    {p.related.length ? <section className="section-gap"><h3>同系列其他版本</h3>{p.related.map(r => <p key={r.id}><OpenDoc id={r.id} label={r.label} /></p>)}</section> : null}
    <details className="section-gap"><summary>查看版本与借还历史（{p.history.length}）</summary>
      <ol className="wf-history">{p.history.map((h, i) => <li key={i}>{h.title}<small>{h.meta}</small>{h.note ? <p>{h.note}</p> : null}</li>)}</ol>
    </details>
  </>;
}

export interface DocChoice { legend: string; radio: boolean; items: { id: string; filename: string; reason: string }[] }
export type DocPart = { kind: 'text'; text: string } | { kind: 'fields'; fields: SealField[] } | { kind: 'choice'; choice: DocChoice };

function Choice({ choice }: { choice: DocChoice }) {
  return (
    <fieldset className="emp-evidence"><legend>{choice.legend}</legend>
      {choice.items.length ? choice.items.map(o => (
        <label key={o.id} className="check">
          <input type={choice.radio ? 'radio' : 'checkbox'} name={choice.radio ? 'original_id' : 'evidence'} value={o.id} required={choice.radio} />
          <span>{o.filename}<small>{o.reason}</small></span></label>
      )) : <p>还没有可选依据。请返回档案，先上传本次记录。</p>}
    </fieldset>
  );
}

export interface DocumentCommandProps { action: string; record: string; parts: DocPart[] }

export function DocumentCommand({ action, record, parts }: DocumentCommandProps) {
  const upload = action === 'upload';
  return (
    <form id="doc-command" data-action={action}>
      {parts.map((part, i) => part.kind === 'text' ? <p key={i}>{part.text}</p>
        : part.kind === 'choice' ? <Choice key={i} choice={part.choice} />
        : part.fields.length > 1 ? <div key={i} className="field-grid">{part.fields.map(f => <Field key={f.name} {...f} />)}</div>
        : <Field key={i} {...part.fields[0]} />)}
      {upload ? <>
        <label>选择文件<input name="original" type="file" accept=".txt,.csv,.pdf,.docx,.png,.jpg,.jpeg,.webp" required /></label>
        <label>说明这件文件的用途<textarea name="reason" required minLength={2} maxLength={1000} /></label>
      </> : <>
        <label>办理说明<textarea name="note" required minLength={2} maxLength={1000} /></label>
        <Confirm />
      </>}
      <div className="form-footer"><button className="primary">确认保存</button><OpenDoc id={record} label="返回档案" /></div>
    </form>
  );
}
