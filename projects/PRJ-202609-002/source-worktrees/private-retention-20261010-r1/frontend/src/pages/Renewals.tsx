// 证照、租赁、服务续期与办公订阅 (web/renewals.js). The host reads, decides, words and writes; these
// pages lay the data out. Buttons keep data-renew-action / data-renew-open with data-cycle-id and
// data-account-id, forms keep renew-create / renew-command with their field names.
import { useState } from 'react';
import { Confirm, Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';
import { BillingCard, type BillingCardData } from './SubscriptionBilling';

export interface RenewButton { action: string; label: string; className?: string; cycle?: string; account?: string }
const Act = ({ action, label, className, cycle = '', account }: RenewButton) => (
  <button type="button" data-renew-action={action} data-cycle-id={account === undefined ? cycle : undefined} data-account-id={account} className={className}>{label}</button>
);
const acts = (list: RenewButton[]) => list.map((b, i) => <Act key={i} {...b} />);
const Open = ({ id, label }: { id: string; label: string }) => <button type="button" data-renew-open={id}>{label}</button>;

export interface RenewalsProps { lead: string; create: string; empty: string; rows: { id: string; title: string; status: string; category: string; until: string }[] }

export function Renewals({ lead, create, empty, rows }: RenewalsProps) {
  return <>
    <p>{lead}</p>
    <div className="actions"><Act action="create" label={create} className="primary" /></div>
    <div className="section-gap">
      {rows.length ? rows.map(row => (
        <div key={row.id} className="record">
          <div className="record-main"><p className="record-title">{row.title}</p>
            <div className="record-meta"><span className="status">{row.status}</span><span>{row.category}</span><span>{row.until}</span></div></div>
          <Open id={row.id} label="查看办理" />
        </div>
      )) : <p className="muted">{empty}</p>}
    </div>
  </>;
}

export interface RenewalCreateProps { categories: [string, string][]; category: string; fields: SealField[]; hint: string; testCheck: boolean }

export function RenewalCreate({ categories, category, fields, hint, testCheck }: RenewalCreateProps) {
  const [chosen, setChosen] = useState(category);
  const subscribed = chosen === 'subscription';
  return (
    <form id="renew-create">
      <div className="field-grid">
        <label>事项类别<select name="category" value={chosen} onChange={e => setChosen(e.target.value)}>
          {categories.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        {fields.map(f => <Field key={f.name} {...f} />)}
        <label data-subscription-field="" hidden={!subscribed}>订阅套餐<input name="plan" maxLength={80} required={subscribed} /></label>
        <label data-subscription-field="" hidden={!subscribed}>可用账号数量<input name="seat_limit" type="number" min="1" max="1000" required={subscribed} /></label>
        <label className="span-all">台账说明<textarea name="note" minLength={2} maxLength={1000} required /></label>
      </div>
      <p className="small muted">{hint}</p>
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <div className="form-footer"><button className="primary">保存台账</button><Act action="list" label="返回列表" /></div>
    </form>
  );
}

interface Terms { title: string; rows: Rows }
export interface RenewalChanges {
  lead: string;
  pending: null | { status: string; before: Terms; after: Terms; effective: string; approval: string | null };
  idle: string; actions: RenewButton[];
  history: { title: string; before: Terms; after: Terms; result: string; meta: string }[];
}
export interface RenewalAccounts {
  lead: string; canRequest: boolean;
  items: { id: string; title: string; meta: string; actions: RenewButton[]; history: { title: string; meta: string }[] }[];
}
export interface RenewalDetailProps {
  phase: string; title: string; cycle: null | { title: string; rows: Rows }; readOnly: boolean; rows: Rows;
  current: null | { title: string; rows: Rows };
  actions: RenewButton[]; changes: RenewalChanges | null;
  billing: null | { owner: string; load: Promise<BillingCardData | null> };
  accounts: RenewalAccounts | null;
  originals: ({ error: string } | { href: string; filename: string; reason: string })[];
  periods: { id: string; text: string }[];
  history: { title: string; meta: string }[];
}

const Compare = ({ before, after }: { before: Terms; after: Terms }) => (
  <div className="field-grid">{[before, after].map((t, i) => <section key={i} className="note-block"><h4>{t.title}</h4><Summary rows={t.rows} /></section>)}</div>
);

function Changes({ card }: { card: RenewalChanges }) {
  const p = card.pending;
  return (
    <section className="section-gap" data-subscription-changes=""><h3>套餐与席位变更</h3><p className="small muted">{card.lead}</p>
      {p ? <>
        <p className="status">{p.status}</p><Compare before={p.before} after={p.after} /><p>{p.effective}</p>
        <div className="actions">{acts(card.actions)}</div>
        {p.approval ? <p>{p.approval}</p> : null}
      </> : <><p className="small muted">{card.idle}</p>{acts(card.actions)}</>}
      <details className="section-gap"><summary>查看历次套餐变更（{card.history.length}）</summary>
        {card.history.length ? card.history.map((h, i) => (
          <section key={i} className="note-block"><h4>{h.title}</h4><Compare before={h.before} after={h.after} /><p>{h.result}</p><p className="small muted">{h.meta}</p></section>
        )) : <p className="muted">还没有已结束变更。</p>}
      </details>
      <div className="actions section-gap"><Act action="subscription-export" label="下载变更与直接凭据" /></div>
    </section>
  );
}

const History = ({ list }: { list: { title: string; meta: string }[] }) => (
  <ol className="wf-history">{list.map((h, i) => <li key={i}>{h.title}<small>{h.meta}</small></li>)}</ol>
);

function Accounts({ card }: { card: RenewalAccounts }) {
  return (
    <section className="section-gap"><h3>员工账号</h3><p className="small muted">{card.lead}</p>
      {card.items.length ? card.items.map(a => (
        <div key={a.id} className="record">
          <div className="record-main"><p className="record-title">{a.title}</p><p className="small muted">{a.meta}</p>
            <details><summary>查看账号办理依据（{a.history.length}）</summary><History list={a.history} /></details></div>
          <div className="actions">{acts(a.actions)}</div>
        </div>
      )) : <p className="muted">还没有员工账号记录。</p>}
      <div className="actions">{card.canRequest ? <Act action="account-request" label="登记员工账号" className="primary" /> : null}</div>
    </section>
  );
}

export function RenewalDetail(p: RenewalDetailProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.phase}</p><h3>{p.title}</h3><p>准备材料、人工决定和实际结果分别留痕；仅登记决定不会关闭到期任务。</p></section>
    {p.cycle ? <section className="note-block section-gap"><h3>{p.cycle.title}</h3><Summary rows={p.cycle.rows} /></section> : null}
    {p.readOnly ? <p className="note-block">你正在查看本流程所选的已结束周期。这里不会办理新一轮或修改当前账号；如需办理其他周期，请返回列表另行打开台账。</p> : null}
    <Summary rows={p.rows} />
    {p.current ? <section className="section-gap"><h3>{p.current.title}</h3><Summary rows={p.current.rows} /></section> : null}
    <div className="actions section-gap">{acts(p.actions)}</div>
    {p.changes ? <Changes card={p.changes} /> : null}
    {p.billing ? <BillingCard {...p.billing} /> : null}
    {p.accounts ? <Accounts card={p.accounts} /> : null}
    <section className="section-gap"><h3>{p.readOnly ? '所选周期原件' : '原件'}</h3>
      <p className="small muted">每件不超过 8 MB，原件与登记记录一并保留；请核对文件内容，上传不代表真伪验证。</p>
      {p.originals.length ? p.originals.map((o, i) => 'error' in o ? <p key={i} className="note-block">{o.error}</p>
        : <div key={i} className="wf-material"><a href={o.href}>{o.filename}</a><p>{o.reason}</p></div>)
        : <p className="muted">还没有上传材料或结果凭证。</p>}
    </section>
    <section className="section-gap"><h3>已结束的周期</h3>
      {p.periods.length ? p.periods.map(x => <section key={x.id} className="note-block"><p>{x.text}</p><Act action="workflow" label="查看该轮核对流程" cycle={x.id} /></section>)
        : <p className="muted">还没有已结束周期。</p>}
    </section>
    <details className="section-gap"><summary>查看办理历史（{p.history.length}）</summary><History list={p.history} /></details>
  </>;
}

export type RenewPart = { kind: 'text'; text: string } | { kind: 'fields'; fields: SealField[] }
  | { kind: 'select'; label: string; name: string; required?: boolean; options: [string, string][] }
  | { kind: 'note'; label: string; name: string; maxLength: number }
  | { kind: 'file' }
  | { kind: 'pick'; hint: string | null; items: { id: string; filename: string; reason: string }[] };

function Part({ part }: { part: RenewPart }) {
  switch (part.kind) {
    case 'text': return <p>{part.text}</p>;
    case 'fields': return part.fields.length > 1 ? <div className="field-grid">{part.fields.map(f => <Field key={f.name} {...f} />)}</div> : <Field {...part.fields[0]} />;
    case 'select': return <label>{part.label}<select name={part.name} required={part.required}>{part.options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>;
    case 'note': return <label>{part.label}<textarea name={part.name} minLength={2} maxLength={part.maxLength} required /></label>;
    case 'file': return <label>选择原件<input name="original" type="file" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg,.webp" required /></label>;
    case 'pick': return (
      <fieldset className="emp-evidence"><legend>选择本次核对的原件</legend>
        {part.hint ? <p className="small">{part.hint}</p> : null}
        {part.items.length ? part.items.map(o => (
          <label key={o.id} className="check"><input type="checkbox" name="evidence" value={o.id} /><span>{o.filename}<small>{o.reason}</small></span></label>
        )) : <p>没有可选原件，请返回记录先上传。</p>}
      </fieldset>
    );
  }
}

export interface RenewalCommandProps { action: string; account: string; record: string; parts: RenewPart[] }

export function RenewalCommand({ action, account, record, parts }: RenewalCommandProps) {
  return (
    <form id="renew-command" data-action={action} data-account-id={account}>
      {parts.map((part, i) => <Part key={i} part={part} />)}
      {action === 'upload' ? null : <Confirm />}
      <div className="form-footer"><button className="primary">确认保存</button><Open id={record} label="返回记录" /></div>
    </form>
  );
}
