// 会议决议 (web/meetings.js). The host reads, decides, words and writes; these pages lay the data
// out. Buttons keep data-meet-action / data-meet-open with data-decision-id, forms keep their
// meet-* ids, data-* and field names. Fields restored after an upload arrive as default values.
import { Confirm, Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

export interface MeetButton { action: string; label: string; id?: string; className?: string }
const Act = ({ action, label, id = '', className }: MeetButton) =>
  <button type="button" data-meet-action={action} data-decision-id={id} className={className}>{label}</button>;
const acts = (list: MeetButton[]) => list.map((b, i) => <Act key={i} {...b} />);
const Open = ({ id, label }: { id: string; label: string }) => <button type="button" data-meet-open={id}>{label}</button>;

export interface MeetingsProps { rows: { id: string; title: string; status: string; tags: string[] }[] }

export function Meetings({ rows }: MeetingsProps) {
  return <>
    <p>纪要确认后逐项跟进，结果核对后才归档。更正和重开不会抹去旧记录。</p>
    <div className="actions"><Act action="create" label="记录会议" className="primary" /></div>
    <div className="section-gap">
      {rows.length ? rows.map(row => (
        <div key={row.id} className="record meeting-record">
          <div className="record-main"><p className="record-title">{row.title}</p>
            <div className="record-meta"><span className="status">{row.status}</span>{row.tags.map((t, i) => <span key={i}>{t}</span>)}</div></div>
          <Open id={row.id} label="查看办理" />
        </div>
      )) : <p className="muted">还没有会议记录。记录会议后，先核对纪要原件。</p>}
    </div>
    <p className="small muted">旧版会议申请仍在行政事项台账；旧文本会议不会自动补造附件、版次或签收。</p>
  </>;
}

export interface MeetSource { id: string; filename: string }
const Sources = ({ list }: { list: MeetSource[] }) => <>{list.map((s, i) => (
  <div key={i} className="meeting-source"><span>{s.filename}</span><Act action="original" label="下载核对原件" id={s.id} /></div>
))}</>;

export interface MeetEvent { title: string; meta: string; note: string; sources: MeetSource[] }
const History = ({ list }: { list: MeetEvent[] }) => (
  <ol className="wf-history">{list.map((h, i) => <li key={i}>{h.title}<small>{h.meta}</small>{h.note ? <p>{h.note}</p> : null}<Sources list={h.sources} /></li>)}</ol>
);

/** One person or decision with a single button. */
export interface MeetPerson { title: string; status?: string; attention?: boolean; note?: string; button: MeetButton }
const Person = ({ p }: { p: MeetPerson }) => (
  <div className="record meeting-record">
    <div className="record-main"><p className="record-title">{p.title}</p>
      {p.status ? <p className={'small ' + (p.attention ? 'meeting-attention' : 'muted')}>{p.status}</p> : null}
      {p.note ? <p className="small">{p.note}</p> : null}</div>
    <Act {...p.button} />
  </div>
);

export interface MeetDecision {
  id: string; title: string; meta: string; criteria: string; progress: string; attention: boolean;
  updates: { text: string; meta: string }[];
  accepted: null | { result: string; reference: string; actor: string; sources: MeetSource[] };
  history: MeetEvent[]; actions: MeetButton[];
}

function Decision({ d }: { d: MeetDecision }) {
  return (
    <article className="record meeting-record">
      <div className="record-main"><p className="record-title">{d.title}</p><p className="small muted">{d.meta}</p><p>{d.criteria}</p>
        <p className={'small ' + (d.attention ? 'meeting-attention' : 'muted')}>{d.progress}</p>
        {d.updates.length ? <details><summary>查看全部进展（{d.updates.length}）</summary>
          <ol className="wf-history">{d.updates.map((u, i) => <li key={i}>{u.text}<small>{u.meta}</small></li>)}</ol></details> : null}
        {d.accepted ? <div className="note-block section-gap"><p>验收结果：{d.accepted.result}</p><p>核对依据：{d.accepted.reference}</p>
          <p className="small">确认人：{d.accepted.actor}</p><Sources list={d.accepted.sources} /></div> : null}
        <details className="section-gap"><summary>查看决议办理历史（{d.history.length}）</summary><History list={d.history} /></details>
      </div>
      <div className="actions">{acts(d.actions)}</div>
    </article>
  );
}

export interface MeetingDetailProps {
  eyebrow: string; title: string; next: string; legacy: boolean; rows: Rows;
  minutes: { heading: string; revise: boolean; text: string; meta: string | null; sources: MeetSource[] };
  revisions: { title: string; text: string; meta: string; sources: MeetSource[] }[];
  decisions: MeetDecision[];
  /** null = not applicable yet; `people: null` = the roster was never recorded. */
  attendees: null | { count: string; people: MeetPerson[] | null };
  actions: MeetButton[];
  files: null | { id: string; filename: string; error: boolean; meta: string }[];
  archive: boolean; history: MeetEvent[]; workflow: MeetButton[];
}

export function MeetingDetail(p: MeetingDetailProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.title}</h3><p>{p.next}</p></section>
    {p.legacy ? <p className="note-block">旧文本会议：保留原办理口径。本记录没有原件核对历史，不能下载新版材料包或自动补造附件。</p> : null}
    <Summary rows={p.rows} />
    <section className="section-gap">
      <div className="panel-heading"><h3>{p.minutes.heading}</h3>{p.minutes.revise ? <Act action="revise" label="更正纪要" /> : null}</div>
      <p className="meeting-text">{p.minutes.text}</p>
      {p.minutes.meta ? <p className="small muted">{p.minutes.meta}</p> : null}
      <Sources list={p.minutes.sources} />
      {p.revisions.length ? <details className="section-gap"><summary>查看纪要全部版本（{p.revisions.length}）</summary>
        {p.revisions.map((r, i) => <section key={i} className="meeting-revision"><h4>{r.title}</h4><p className="meeting-text">{r.text}</p><p className="small muted">{r.meta}</p><Sources list={r.sources} /></section>)}
      </details> : null}
    </section>
    <section className="section-gap">
      <div className="panel-heading"><h3>逐项决议</h3><span className="small muted">{p.decisions.length} 项</span></div>
      {p.decisions.length ? p.decisions.map(d => <Decision key={d.id} d={d} />) : <p className="muted">还没有拆分决议。请把需要落实的事逐项列出。</p>}
    </section>
    {!p.attendees ? null : !p.attendees.people ? (
      <section className="note-block section-gap"><h3>参会人核对</h3><p>可登记参会人并逐位记录对本版纪要的回复。这里不代表电子签名、身份认证或送达证明。</p>
        <div className="actions"><Act action="attendees" label="登记参会人" /></div></section>
    ) : (
      <section className="section-gap"><div className="panel-heading"><h3>参会人核对</h3><span className="small muted">{p.attendees.count}</span></div>
        <p className="small muted">逐位记录本人提供的实际回复和依据。纪要更正后，所有人都要重新核对；这里不代表电子签名、身份认证或送达证明。</p>
        {p.attendees.people.map((x, i) => <Person key={i} p={x} />)}</section>
    )}
    <div className="actions section-gap">{acts(p.actions)}</div>
    {p.files ? <section className="section-gap"><h3>本会议原件</h3>
      <p className="small muted">纪要与结果凭据分别保存，不上传云模型。下载不核验文件真伪、批准权限或线下结果。</p>
      {p.files.length ? p.files.map(f => (
        <div key={f.id} className="record meeting-record">
          <div className="record-main"><p className="record-title">{f.filename}</p>
            {f.error ? <p className="meeting-attention">该原件暂不能核对，请保留记录并检查实际文件。</p> : <p className="small muted">{f.meta}</p>}</div>
          {f.error ? null : <Act action="original" label="下载原件" id={f.id} />}
        </div>
      )) : <p className="muted">尚未保存原件，请先上传本会议实际资料。</p>}
    </section> : null}
    {p.archive ? <section className="meeting-package section-gap"><h3>会议材料包</h3>
      <p>包含本会议当前与历史纪要、逐轮进展和验收、原件、已有站内提醒及直接相关记录；不是公司完整审计档案。</p>
      <p className="small muted">提醒是已有的站内快照，不代表送达、签收或业务完成。下载后如会议更正，请重新核对并下载。</p>
      <Act action="package" label="下载会议材料 ZIP" className="primary" /></section> : null}
    <details className="section-gap"><summary>查看会议办理历史（{p.history.length}）</summary><History list={p.history} /></details>
    {p.workflow.length ? <section className="note-block section-gap"><h3>会议全过程核对</h3>
      <p>核对流程使用这里的实际记录和原件。这里办理后，请返回流程刷新核对；更正或重开会保留旧记录。</p>
      <div className="actions">{acts(p.workflow)}</div></section> : null}
  </>;
}

/** 参会签收清单, and the decisions to reopen before 更正纪要. */
export interface MeetingPeopleProps { lead: string; people: MeetPerson[]; actions: MeetButton[]; back: string | null }

export function MeetingPeople({ lead, people, actions, back }: MeetingPeopleProps) {
  return <>
    <p>{lead}</p>{people.map((x, i) => <Person key={i} p={x} />)}
    <div className="form-footer">{acts(actions)}{back ? <Open id={back} label="返回会议" /> : null}</div>
  </>;
}

export interface MeetArea { label: string; name: string; maxLength: number; value?: string; placeholder?: string; span?: boolean }
const Area = ({ label, name, maxLength, value, placeholder, span }: MeetArea) =>
  <label className={span ? 'span-all' : undefined}>{label}<textarea name={name} minLength={2} maxLength={maxLength} defaultValue={value} placeholder={placeholder} required /></label>;

export type MeetPart = { kind: 'text'; text: string; className?: string }
  | { kind: 'fields'; fields: SealField[] }
  | { kind: 'grid'; fields: SealField[]; areas: MeetArea[] }
  | { kind: 'area'; area: MeetArea }
  | { kind: 'select'; label: string; name: string; options: [string, string][] }
  | { kind: 'file'; label: string; accept: string }
  | { kind: 'pick'; legend: string; hint: string; empty: string; items: { id: string; filename: string; checked: boolean }[]; upload: boolean };

function Part({ part }: { part: MeetPart }) {
  switch (part.kind) {
    case 'text': return <p className={part.className}>{part.text}</p>;
    case 'fields': return <>{part.fields.map(f => <Field key={f.name} {...f} />)}</>;
    case 'grid': return <div className="field-grid">{part.fields.map(f => <Field key={f.name} {...f} />)}{part.areas.map(a => <Area key={a.name} {...a} />)}</div>;
    case 'area': return <Area {...part.area} />;
    case 'select': return <label>{part.label}<select name={part.name}>{part.options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>;
    case 'file': return <label>{part.label}<input type="file" name="original" accept={part.accept} required /></label>;
    case 'pick': return (
      <fieldset className="emp-evidence"><legend>{part.legend}</legend><p className="small muted">{part.hint}</p>
        {part.items.length ? part.items.map(o => <label key={o.id} className="check"><input type="checkbox" name="originals" value={o.id} defaultChecked={o.checked} />{o.filename}</label>)
          : <p className="meeting-attention">{part.empty}</p>}
        {part.upload ? <div className="actions"><Act action="upload" label="上传会议原件" /></div> : null}
      </fieldset>
    );
  }
}

export interface MeetingFormProps {
  form: string; action?: string; decision?: string; attendee?: string; parts: MeetPart[];
  confirm: boolean; testCheck?: boolean; submit: string; back: string | null;
}

export function MeetingForm({ form, action, decision, attendee, parts, confirm, testCheck, submit, back }: MeetingFormProps) {
  return (
    <form id={form} data-action={action} data-decision-id={decision} data-attendee-id={attendee}>
      {parts.map((part, i) => <Part key={i} part={part} />)}
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      {confirm ? <Confirm /> : null}
      <div className="form-footer"><button className="primary">{submit}</button>{back ? <Open id={back} label="返回会议" /> : <Act action="list" label="返回列表" />}</div>
    </form>
  );
}
