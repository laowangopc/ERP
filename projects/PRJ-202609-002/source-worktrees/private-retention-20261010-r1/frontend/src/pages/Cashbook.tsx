// 收付款记录与采购财务核对 (web/cashbook.js). The host reads, decides, words and writes; these pages
// lay the data out. Buttons keep data-cash / data-id, forms keep their cash-* ids and field names.
import { useState } from 'react';
import { AccountPicker, type AccountChoices } from './FinanceAccounts';
import { Confirm, Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

export interface CashButton { label: string; action: string; id?: string }
const Act = ({ label, action, id = '' }: CashButton) => <button type="button" data-cash={action} data-id={id}>{label}</button>;
const acts = (list: CashButton[]) => list.map((b, i) => <Act key={i} {...b} />);

export interface AreaField { label: string; name: string; value?: string; required?: boolean; minLength?: number; maxLength?: number }
export const TextArea = ({ label, value, ...rest }: AreaField) => <label>{label}<textarea aria-label={label} defaultValue={value} {...rest} /></label>;
export interface EvidenceItem { id: string; filename: string }
/** 实际办理日期、说明、依据原件和本人确认, shared by every 资金 / 往来 action. */
export function Common({ legend, day, items }: { legend: string; day: string; items: EvidenceItem[] }) {
  return <>
    <Field label="实际办理日期" name="occurred_on" value={day} type="date" />
    <TextArea label="办理说明" name="note" required minLength={2} maxLength={1000} />
    <fieldset className="emp-evidence"><legend>{legend}</legend>
      {items.map(o => <label key={o.id} className="check"><input type="checkbox" name="evidence_ids" value={o.id} />{o.filename}</label>)}</fieldset>
    <Confirm />
  </>;
}
export type Original = { error: string } | { href: string; filename: string; reason: string };
export function Originals({ list, empty }: { list: Original[]; empty: string }) {
  return <>{list.length ? list.map((o, i) => 'error' in o ? <p key={i} className="danger">{o.error}</p>
    : <p key={i}><a href={o.href}>{o.filename}</a> · {o.reason}</p>) : <p>{empty}</p>}</>;
}

export function Cashbook({ rows }: { rows: { id: string; title: string; meta: string }[] }) {
  return (
    <section className="panel"><div className="panel-heading"><h2>收付款凭据台账</h2><span>{rows.length} 条</span></div>
      <p className="note-block">更正作废只纠正登记错误，不代表银行撤销或退款。真实退款应另建退款记录并关联原收付款。</p>
      {rows.length ? rows.map(row => (
        <article key={row.id} className="record"><div className="record-main"><p className="record-title">{row.title}</p><p>{row.meta}</p></div>
          <Act label="核对收付款" action="open" id={row.id} /></article>
      )) : <p>尚未登记流水。先登记实际收付款，再上传银行回单等依据。</p>}
    </section>
  );
}

export interface CashDetailProps {
  eyebrow: string; title: string; purpose: string; rows: Rows; actions: CashButton[];
  allocations: { text: string; note: string; exception: string; actions: CashButton[] }[];
  originals: Original[]; history: string[]; corrections: { meta: string; rows: Rows }[];
}

export function CashDetail(p: CashDetailProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.title}</h3><p>{p.purpose}</p></section>
    <Summary rows={p.rows} />
    <div className="actions">{acts(p.actions)}</div>
    <section className="section-gap"><h3>采购分配及历史</h3>
      {p.allocations.length ? p.allocations.map((a, i) => (
        <article key={i} className="wf-material"><p>{a.text}</p><p>{a.note}</p>{a.exception ? <p>{a.exception}</p> : null}<div className="actions">{acts(a.actions)}</div></article>
      )) : <p>尚未分配到采购。</p>}</section>
    <section className="section-gap"><h3>原始凭据</h3><Originals list={p.originals} empty="请先上传银行回单或其他收付款依据，再确认。" /></section>
    <details className="section-gap"><summary>查看办理历史</summary>{p.history.map((t, i) => <p key={i}>{t}</p>)}</details>
    {p.corrections.length ? <details className="section-gap"><summary>查看更正前后事实（{p.corrections.length} 次）</summary>
      {p.corrections.map((c, i) => <article key={i} className="wf-material"><p>{c.meta}</p><Summary rows={c.rows} /></article>)}</details> : null}
  </>;
}

export interface CashPurchaseProps {
  eyebrow: string; title: string; lead: string; rows: Rows; problems: string[]; notes: string[]; actions: CashButton[];
  allocations: { text: string; problem: string; entry: string }[]; previous: string[] | null;
}

export function CashPurchase(p: CashPurchaseProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.title}</h3><p>{p.lead}</p></section>
    <Summary rows={p.rows} />
    {p.problems.length ? <div className="note-block"><h3>还需处理</h3><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></div> : null}
    {p.notes.map((t, i) => <p key={i} className="note-block">{t}</p>)}
    <div className="actions">{acts(p.actions)}</div>
    <section className="section-gap"><h3>关联收付款</h3>
      {p.allocations.length ? p.allocations.map((a, i) => (
        <article key={i} className="wf-material"><p>{a.text}</p>{a.problem ? <p className="danger">{a.problem}</p> : null}<Act label="核对收付款" action="open" id={a.entry} /></article>
      )) : <p>尚未分配收付款。</p>}</section>
    {p.previous ? <details className="section-gap"><summary>查看此前核对依据</summary>{p.previous.map((t, i) => <p key={i}>{t}</p>)}</details> : null}
  </>;
}

type Option = [string, string];
const options = (list: Option[]) => list.map(([value, label]) => <option key={value} value={value}>{label}</option>);

export interface CashNewProps {
  accounts: AccountChoices; directions: Option[]; fields: SealField[]; testCheck: boolean;
  /** Confirmed entries a refund can point at, by refund direction. */
  parents: Record<string, Option[]>;
}

export function CashNew({ accounts, directions, fields, parents, testCheck }: CashNewProps) {
  const [direction, setDirection] = useState(directions[0][0]);
  const refund = direction in parents;
  return (
    <form id="cash-new">
      <p className="note-block">填写实际发生的金额和流水编号。选择已登记的账户，或沿用旧记录的账户别名；不要填写密码。</p>
      <AccountPicker {...accounts} />
      <label>资金方向<select aria-label="资金方向" name="direction" id="cash-direction" value={direction} onChange={e => setDirection(e.target.value)}>{options(directions)}</select></label>
      <label id="cash-parent-label" hidden={!refund}>原收付款
        <select key={direction} aria-label="原收付款" name="parent_id" id="cash-parent" disabled={!refund} required={refund}><option value="">请选择原收付款</option>{options(parents[direction] || [])}</select></label>
      <div className="field-grid">{fields.map(f => <Field key={f.name} {...f} />)}</div>
      <TextArea label="业务用途" name="purpose" required minLength={2} maxLength={500} />
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <button className="primary">保存待核对记录</button>
    </form>
  );
}

export interface CashCorrectProps {
  accounts: AccountChoices; directions: Option[]; direction: string; parents: Option[]; parent: string;
  fields: SealField[]; purpose: string; day: string; items: EvidenceItem[];
}

export function CashCorrect({ accounts, directions, direction, parents, parent, fields, purpose, day, items }: CashCorrectProps) {
  return (
    <form id="cash-correct">
      <p className="note-block">旧事实、原件和更正理由都会保留。更正后返回待核对，须重新确认和分配，不会改变实际银行流水。</p>
      <AccountPicker {...accounts} />
      <label>资金方向<select name="direction" aria-label="资金方向" defaultValue={direction}>{options(directions)}</select></label>
      <label>退款对应的原收付款<select name="parent_id" aria-label="退款对应的原收付款" defaultValue={parent}><option value="">非退款不选择</option>{options(parents)}</select></label>
      <div className="field-grid">{fields.map(f => <Field key={f.name} {...f} />)}</div>
      <TextArea label="业务用途" name="purpose" value={purpose} required minLength={2} maxLength={500} />
      <Common legend="选择本次依据原件" day={day} items={items} />
      <button className="primary">保存更正并重新核对</button>
    </form>
  );
}

export function CashUpload() {
  return (
    <form id="cash-upload">
      <label>收付款原件<input type="file" name="original" accept=".txt,.docx,.pdf,.png,.jpg,.jpeg" required /></label>
      <TextArea label="凭据说明" name="reason" required minLength={2} maxLength={1000} />
      <button className="primary">保存收付款凭据</button>
    </form>
  );
}

export interface CashActionProps {
  action: string; submit: string; day: string; items: EvidenceItem[];
  allocation: string; purchases: Option[] | null; notes: { text: string; block?: boolean }[]; fields: SealField[]; areas: AreaField[];
}

export function CashAction({ action, submit, day, items, allocation, purchases, notes, fields, areas }: CashActionProps) {
  return (
    <form id="cash-action" data-action={action}>
      {allocation ? <input name="allocation_id" type="hidden" value={allocation} /> : null}
      {purchases ? <label>目标采购<select aria-label="目标采购" name="purchase_id">{options(purchases)}</select></label> : null}
      {notes.filter(n => n.block).map((n, i) => <p key={i} className="note-block">{n.text}</p>)}
      {fields.map(f => <Field key={f.name} {...f} />)}
      {areas.map(a => <TextArea key={a.name} {...a} />)}
      {notes.filter(n => !n.block).map((n, i) => <p key={i}>{n.text}</p>)}
      <Common legend="选择本次依据原件" day={day} items={items} />
      <button className="primary">{submit}</button>
    </form>
  );
}
