// 合同模板与标准条款库 (web/legal_library.js). The host reads, builds every text and sends
// every write; these pages lay the data out. Buttons keep data-legal-library-action + data-id,
// forms keep ll-editor / ll-decision with their data-* and field names.
import { Confirm } from './Legal';

export interface LibButton { action: string; label: string; id?: string; primary?: boolean }
export const LibAction = ({ action, label, id = '', primary }: LibButton) =>
  <button type="button" className={primary ? 'primary' : undefined} data-legal-library-action={action} data-id={id}>{label}</button>;

export interface LegalLibraryProps {
  sections: { title: string; rows: { id: string; title: string; version: string; category: string; status: string }[] }[];
}

export function LegalLibrary({ sections }: LegalLibraryProps) {
  return <>
    <p className="note-block">由你维护适用范围和有效版本。条款库是起草参考，不自动判断法律效力，也不会替你签约。</p>
    <div className="actions"><LibAction action="new-template" label="新建合同模板" /><LibAction action="new-clause" label="新建标准条款" /></div>
    {sections.map(s => (
      <section key={s.title} className="section-gap"><h3>{s.title}</h3>
        {s.rows.length ? s.rows.map(row => (
          <div key={row.id} className="record">
            <div className="record-main"><p className="record-title">{row.title}</p>
              <p className="record-meta"><span>{row.version}</span><span>{row.category}</span><span className="status">{row.status}</span></p></div>
            <LibAction action="detail" label="查看与办理" id={row.id} />
          </div>
        )) : <p className="muted">还没有记录。</p>}
      </section>
    ))}
  </>;
}

export interface LegalLibraryDetailProps {
  title: string; status: string; meta: string; actions: LibButton[];
  scope: string; conditions: string[]; body: string; sourceNote: string;
  linked: null | { items: { id: string; label: string; status: string }[]; needsReview: boolean };
  versions: { id: string; label: string }[];
  approval: string | null; retirement: string | null;
}

export function LegalLibraryDetail(p: LegalLibraryDetailProps) {
  return <>
    <div className="wf-step-heading"><h3>{p.title}</h3><span className="status">{p.status}</span></div>
    <p className="small muted">{p.meta}</p>
    <div className="actions"><LibAction action="list" label="返回模板库" />{p.actions.map((b, i) => <LibAction key={i} {...b} />)}</div>
    <section className="section-gap"><h3>适用范围</h3><p>{p.scope}</p>
      <h4>适用条件（由你核对，不自动判断）</h4><ul>{p.conditions.map((c, i) => <li key={i}>{c}</li>)}</ul>
      <h4>条款或模板原文</h4><pre className="source">{p.body}</pre>
      <p className="small muted">来源说明：{p.sourceNote}</p>
    </section>
    {p.linked ? (
      <section className="section-gap"><h3>引用的标准条款</h3>
        {p.linked.items.length ? p.linked.items.map(l => <p key={l.id}><LibAction action="detail" label={l.label} id={l.id} /> <span className="status">{l.status}</span></p>)
          : <p className="muted">未引用标准条款。</p>}
        {p.linked.needsReview ? <p className="note-block">引用条款的有效状态或版本已变化。现行模板不能直接用于新草稿；请修订模板，重新选择现行条款并人工启用。</p> : null}
      </section>
    ) : null}
    <details className="section-gap"><summary>版本历史与人工决定</summary>
      <ol>{p.versions.map(v => <li key={v.id}>{v.label} · <LibAction action="detail" label="查看版本" id={v.id} /></li>)}</ol>
      {p.approval ? <p>{p.approval}</p> : null}
      {p.retirement ? <p>{p.retirement}</p> : null}
    </details>
    <p className="small muted">本库仅保存本地参考内容；合同字段、原件、法务结论、签署和用印仍需分别人工核对。</p>
  </>;
}

export interface LegalLibraryEditorProps {
  mode: string; id: string; type: string; title: string; revise: boolean; locked: boolean;
  values: { code: string; category: string; title: string; scope: string; conditions: string; body: string; source_note: string };
  clauses: null | { id: string; label: string; checked: boolean }[];
  testCheck: boolean; cancel: LibButton;
}

export function LegalLibraryEditor(p: LegalLibraryEditorProps) {
  const v = p.values;
  return (
    <form id="ll-editor" data-mode={p.mode} data-id={p.id} data-type={p.type}>
      <p className="note-block">适用条件仅供本人核对；正文不会自动作为法律意见或直接发送。{p.revise ? '新草稿启用前，原版本继续有效。' : ''}</p>
      <div className="field-grid">
        <label>编号<input name="code" defaultValue={v.code} pattern="[A-Z0-9][A-Z0-9_\-]{1,39}" minLength={2} maxLength={40} readOnly={p.locked} required /></label>
        <label>分类<input name="category" defaultValue={v.category} minLength={2} maxLength={80} required /></label>
        <label className="span-all">名称<input name="title" defaultValue={v.title} minLength={2} maxLength={120} required /></label>
      </div>
      <label>适用范围<textarea name="scope" minLength={2} maxLength={500} required defaultValue={v.scope} /></label>
      <label>适用条件（每行一条，至少一条）<textarea name="conditions" required defaultValue={v.conditions} /></label>
      <label>模板或条款正文<textarea name="body" className="intake-text" minLength={15} maxLength={50000} required defaultValue={v.body} /></label>
      <label>来源和编制说明<textarea name="source_note" minLength={2} maxLength={500} required defaultValue={v.source_note} /></label>
      {p.clauses ? (
        <fieldset><legend>引用现行标准条款（可选，最多 20 条）</legend>
          {p.clauses.length ? p.clauses.map(c => (
            <label key={c.id} className="check"><input type="checkbox" name="clause_ids" value={c.id} defaultChecked={c.checked} /><span>{c.label}</span></label>
          )) : <p className="small muted">还没有启用的标准条款。可先保存模板草稿，再补充引用。</p>}
        </fieldset>
      ) : null}
      {p.testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      {p.revise ? <Confirm /> : null}
      <div className="form-footer"><button className="primary">{p.title}</button><LibAction {...p.cancel} /></div>
    </form>
  );
}

export interface LegalLibraryDecisionProps { action: string; id: string; label: string; item: string; note: string }

export function LegalLibraryDecision({ action, id, label, item, note }: LegalLibraryDecisionProps) {
  return (
    <form id="ll-decision" data-action={action} data-id={id}>
      <p>{item}</p><p className="note-block">{note}</p>
      <label>本人决定说明<textarea name="note" minLength={2} maxLength={500} required /></label>
      <Confirm />
      <div className="form-footer"><button className="primary">{label}</button><LibAction action="detail" label="返回详情" id={id} /></div>
    </form>
  );
}
