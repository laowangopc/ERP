// 解除 / 争议 / 例外记录 (web/legal_resolution.js). The host reads, guards stale dialogs, builds
// every text and sends every write; these pages lay the data out. Buttons keep
// data-legal-resolution-action + data-id + data-contract, forms keep their lr-* ids and field names.
import { Confirm, Summary, type Rows } from './Legal';

export interface LrButton { action: string; label: string; id?: string; contract?: string }
export const LrAction = ({ action, label, id = '', contract = '' }: LrButton) =>
  <button type="button" data-legal-resolution-action={action} data-id={id} data-contract={contract}>{label}</button>;

/** What a decision row offers: buttons, or the note that the contract cannot be handled now. */
export type LrActions = { buttons: LrButton[]; blocked: boolean };
const Actions = ({ a }: { a: LrActions }) => <>{a.buttons.map((b, i) => <LrAction key={i} {...b} />)}{a.blocked ? <p className="small muted">当前合同不可办理，请先核对版本或重开合同。</p> : null}</>;

export interface LegalResolutionsProps {
  notice: string; contract: string;
  items: { id: string; title: string; line: string; actions: LrActions }[];
  canCreate: boolean;
}

export function LegalResolutions({ notice, contract, items, canCreate }: LegalResolutionsProps) {
  return <>
    <p className="note-block">{notice}</p><p>{contract}</p>
    {items.length ? items.map(item => (
      <article key={item.id} className="record"><p>{item.title}</p><p>{item.line}</p>
        <div className="actions"><LrAction action="detail" label="查看决定" id={item.id} /><Actions a={item.actions} /></div></article>
    )) : <p>尚未登记决定。</p>}
    <div className="actions">{canCreate ? <LrAction action="new" label="登记新的决定" /> : null}<LrAction action="back" label="返回合同详情" /></div>
    <p className="small muted">上传原件或换版后旧决定不能自动沿用。替代重核保留原件和历史，并创建新的待办决定。</p>
  </>;
}

export interface LegalResolutionDetailProps {
  stale: boolean; rows: Rows; reason: string; impact: string;
  review: null | { line: string; outcome: string };
  evidence: { href: string; label: string }[];
  history: string[];
  actions: LrActions;
}

export function LegalResolutionDetail(p: LegalResolutionDetailProps) {
  return <>
    <p className="note-block">{p.stale ? '合同版本或原件上下文已变化，请明确替代重核。' : '本记录按登记时的合同与原件上下文留存。'}不自动改变合同、付款、签署或用印。</p>
    <Summary rows={p.rows} />
    <h3>事实与影响</h3><p>{p.reason}</p><p>{p.impact}</p>
    {p.review ? <><p>{p.review.line}</p><p>{p.review.outcome}</p></> : null}
    <h3>原件依据</h3>
    {p.evidence.length ? p.evidence.map((e, i) => <p key={i}><a href={e.href} target="_blank" rel="noopener noreferrer">{e.label}</a></p>) : <p>未选择原件。</p>}
    <details open><summary>人工办理与替代历史</summary>{p.history.map((h, i) => <p key={i}>{h}</p>)}</details>
    <div className="actions"><Actions a={p.actions} /><LrAction action="list" label="返回列表" /></div>
  </>;
}

export interface LrEvidence { items: { id: string; label: string; size: string; href: string; checked: boolean }[] }
export interface LrDecisionFields {
  recheckKind: string | null;
  kinds: [string, string][]; kind: string;
  decisions: [string, string][]; decision: string;
  today: string; followUp: string; party: string; due: string; reviewRequired: boolean; impact: string;
}

export interface LegalResolutionFormProps {
  id: 'lr-create' | 'lr-recheck' | 'lr-review' | 'lr-action';
  notes: { text: string; block: boolean }[];
  fields: LrDecisionFields | null;
  review: null | { today: string };
  evidence: LrEvidence | null;
  note: boolean;
}

function DecisionFields({ f }: { f: LrDecisionFields }) {
  return <>
    {f.recheckKind !== null ? <input name="kind" type="hidden" value={f.recheckKind} />
      : <label>记录类型<select name="kind" defaultValue={f.kind}>{f.kinds.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>}
    <label>本次决定<select name="decision" defaultValue={f.decision}>{f.decisions.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
    <div className="field-grid">
      <label>发生日期<input name="occurred_on" type="date" defaultValue={f.today} max={f.today} required /></label>
      <label>跟进日期<input name="follow_up_due" type="date" defaultValue={f.followUp} /></label>
      <label>责任方<input name="responsible_party" minLength={2} maxLength={120} defaultValue={f.party} /></label>
      <label>责任期限<input name="responsible_due" type="date" defaultValue={f.due} /></label>
    </div>
    {f.reviewRequired ? <p className="note-block">新决定必须重新登记专业复核，旧复核不会自动沿用。</p>
      : <label className="check"><input name="requires_external_review" type="checkbox" />需要登记外部专业复核，勾选后须设置责任期限</label>}
    <label>本次事实与理由<textarea name="reason" minLength={2} maxLength={1000} required /></label>
    <label>业务影响与下一步<textarea name="impact" minLength={2} maxLength={1000} required defaultValue={f.impact} /></label>
  </>;
}

function Evidence({ e }: { e: LrEvidence }) {
  if (!e.items.length) return <p className="small muted">当前合同没有可核对原件。请返回合同先补原件，再重新核对；关闭或替代决定至少需要一件依据。</p>;
  return (
    <fieldset><legend>选择本次原件依据</legend>
      {e.items.map(o => (
        <label key={o.id} className="check"><input type="checkbox" name="evidence" value={o.id} defaultChecked={o.checked} />
          <a href={o.href} target="_blank" rel="noopener noreferrer">{o.label}</a> · {o.size} 字节</label>
      ))}
    </fieldset>
  );
}

export function LegalResolutionForm({ id, notes, fields, review, evidence, note }: LegalResolutionFormProps) {
  return (
    <form id={id}>
      {notes.map((n, i) => <p key={i} className={n.block ? 'note-block' : undefined}>{n.text}</p>)}
      {review ? <>
        <label>复核人/机构<input name="reviewer" minLength={2} maxLength={120} required /></label>
        <label>参考编号<input name="reference" minLength={2} maxLength={240} required /></label>
        <label>复核日期<input name="reviewed_on" type="date" defaultValue={review.today} max={review.today} required /></label>
        <label>复核结果摘要<textarea name="outcome" minLength={2} maxLength={1000} required /></label>
      </> : null}
      {fields ? <DecisionFields f={fields} /> : null}
      {evidence ? <Evidence e={evidence} /> : null}
      {note ? <label>本次操作说明<textarea name="note" minLength={2} maxLength={1000} required /></label> : null}
      <Confirm />
      <div className="form-footer"><button className="primary">确认保存</button><LrAction action="list" label="取消" /></div>
    </form>
  );
}
