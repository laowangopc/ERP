// 用印与文件档案 (web/seals.js). The host reads, builds every text and sends every write; these
// pages lay the data out. Buttons keep data-seal-action / data-seal-open (and data-legal-open for
// the linked contract), forms keep seal-create / seal-command with their data-* and field names.
import { Confirm, Summary, type Rows } from './Legal';

export interface SealButton { action: string; label: string; className?: string }
export const SealAction = ({ action, label, className }: SealButton) =>
  <button type="button" data-seal-action={action} className={className}>{label}</button>;
const OpenSeal = ({ id, label }: { id: string; label: string }) => <button type="button" data-seal-open={id}>{label}</button>;

/** One input; the host decides type, value and limits. */
export interface SealField {
  label: string; name: string; value: string; type?: string; span?: boolean;
  min?: string; max?: string; minLength?: number; maxLength?: number; placeholder?: string; step?: string; pattern?: string; required?: boolean; readOnly?: boolean; inputMode?: "numeric";
}
export function Field({ label, name, value, type = 'text', span, required = true, ...rest }: SealField) {
  return <label className={span ? 'span-all' : undefined}>{label}<input name={name} type={type} defaultValue={value} required={required} {...rest} /></label>;
}

export interface SealsProps { rows: { id: string; title: string; status: string; code: string; seal: string }[] }

export function Seals({ rows }: SealsProps) {
  return <>
    <p>从申请、版本和授权核对，到线下用印、原件归档及借还，逐步登记。这里不会实际盖章。</p>
    <div className="actions"><SealAction action="new" label="新增用印申请" className="primary" /></div>
    <div className="section-gap">
      {rows.length ? rows.map(row => (
        <div key={row.id} className="record">
          <div className="record-main"><p className="record-title">{row.title}</p>
            <div className="record-meta"><span className="status">{row.status}</span><span>{row.code}</span><span>{row.seal}</span></div></div>
          <OpenSeal id={row.id} label="查看办理" />
        </div>
      )) : <p className="muted">尚无用印记录。新增申请后先上传待用印文件和授权依据。</p>}
    </div>
  </>;
}

export interface SealCreateProps { fields: SealField[]; contracts: { value: string; label: string }[]; contract: string; testCheck: boolean }

export function SealCreate({ fields, contracts, contract, testCheck }: SealCreateProps) {
  return (
    <form id="seal-create">
      <p className="note-block">请填文件版本、印章、用途和份数；合同只选择已确认的当前版本。批准前还需上传待用印文件与授权依据。</p>
      <div className="field-grid">
        {fields.map(f => <Field key={f.name} {...f} />)}
        <label className="span-all">关联合同定稿（可不选）<select name="contract_id" defaultValue={contract}><option value="">其他文件，不关联合同</option>
          {contracts.map(c => <option key={c.value} value={c.value}>{c.label}</option>)}</select></label>
        <label className="span-all">本次用印用途<textarea name="purpose" required minLength={2} maxLength={500} /></label>
        <label className="check span-all"><input type="checkbox" name="exceptional" />这次属于例外用印，需要登记升级核准</label>
        <label className="span-all">例外原因（普通用印留空）<textarea name="exception_reason" maxLength={1000} /></label>
      </div>
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <div className="form-footer"><button className="primary">保存申请</button><SealAction action="list" label="返回列表" /></div>
    </form>
  );
}

export interface SealDetailProps {
  status: string; title: string; lead: string; problems: string[];
  rows: Rows; contract: string | null; exception: string | null;
  actions: SealButton[]; archive: string | null; upload: boolean;
  originals: ({ error: string } | { href: string; filename: string; reason: string })[];
  history: { title: string; meta: string; note: string; number: string }[];
}

export function SealDetail(p: SealDetailProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.status}</p><h3>{p.title}</h3><p>{p.lead}</p></section>
    {p.problems.length ? <div className="note-block"><p>这条记录还需要核对：</p><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></div> : null}
    <Summary rows={p.rows} />
    {p.contract ? <p><button type="button" data-legal-open={p.contract}>查看关联合同</button></p> : null}
    {p.exception ? <p className="note-block">{p.exception}</p> : null}
    <div className="actions">
      {p.actions.map((b, i) => <SealAction key={i} {...b} />)}
      {p.archive ? <a className="link-button" href={p.archive}>下载用印归档包</a> : null}
      <SealAction action="list" label="返回用印列表" />
    </div>
    <section className="section-gap"><h3>文件与授权依据</h3>
      <p className="small muted">文件、批准依据和用印后的结果须分别上传。每件不超过 8 MB，保留历史。</p>
      {p.upload ? <SealAction action="upload" label="上传原件" /> : null}
      {p.originals.length ? p.originals.map((o, i) => 'error' in o ? <p key={i} className="note-block">{o.error}</p>
        : <div key={i} className="wf-material"><a href={o.href}>{o.filename}</a><p>{o.reason}</p></div>)
        : <p className="muted">还没有上传原件。请先上传待用印文件和授权依据。</p>}
    </section>
    <details className="section-gap"><summary>查看办理和借还历史（{p.history.length}）</summary>
      <ol className="wf-history">{p.history.map((h, i) => (
        <li key={i}>{h.title}<small>{h.meta}</small>{h.note ? <p>{h.note}</p> : null}{h.number ? <p>归档编号：{h.number}</p> : null}</li>
      ))}</ol>
    </details>
  </>;
}

export interface SealPick { legend: string; radio: boolean; items: { id: string; filename: string; reason: string }[] }
export type SealPart = { kind: 'text'; text: string; block?: boolean } | { kind: 'fields'; fields: SealField[] } | { kind: 'pick'; pick: SealPick };

function Pick({ pick }: { pick: SealPick }) {
  return (
    <fieldset className="emp-evidence"><legend>{pick.legend}</legend>
      {pick.items.length ? pick.items.map(o => (
        <label key={o.id} className="check"><input type={pick.radio ? 'radio' : 'checkbox'} name={pick.radio ? 'document_original_id' : 'evidence'} value={o.id} />
          <span>{o.filename}<small>{o.reason}</small></span></label>
      )) : <p>没有可选原件。请返回记录，先上传本次依据。</p>}
    </fieldset>
  );
}

export interface SealCommandProps { action: string; record: string; parts: SealPart[] }

export function SealCommand({ action, record, parts }: SealCommandProps) {
  const upload = action === 'upload';
  return (
    <form id="seal-command" data-action={action}>
      {parts.map((part, i) => part.kind === 'text' ? <p key={i} className={part.block ? 'note-block' : undefined}>{part.text}</p>
        : part.kind === 'fields' ? (part.fields.length > 1 ? <div key={i} className="field-grid">{part.fields.map(f => <Field key={f.name} {...f} />)}</div> : <Field key={i} {...part.fields[0]} />)
        : <Pick key={i} pick={part.pick} />)}
      {upload ? <>
        <label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg,.webp" required /></label>
        <label>这件原件用于什么核对<textarea name="reason" required minLength={2} maxLength={1000} /></label>
      </> : <>
        <label>办理说明<textarea name="note" required minLength={2} maxLength={1000} /></label>
        <Confirm />
      </>}
      <div className="form-footer"><button className="primary">确认保存</button><OpenSeal id={record} label="返回记录" /></div>
    </form>
  );
}
