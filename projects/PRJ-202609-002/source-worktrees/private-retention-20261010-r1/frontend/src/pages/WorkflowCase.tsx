/** 办理详情 (流程审批 › 办理记录 › 查看办理), mounted by web/workflows.js into #dialog-body.
 *
 *  The host (caseView() in web/workflows.js) reads the case, closeout check, incidents and
 *  feedback, keeps the owner/stale guards and decides every text, date and button. This page
 *  only lays that view out. Buttons keep the host's `data-wf` / `data-value` /
 *  `data-operation` contract, so the delegated click listener still opens the step, material,
 *  incident, feedback and case-action forms and the downloads. */

import { Fragment } from 'react';

export interface CaseButton { label: string; wf: string; value?: string; primary?: boolean; operation?: string }

export interface Citation {
  title: string; revision: string | number; clause: string | number; heading: string; text: string;
  materials: string[]; source_reference: string; effective_on: string; approval_reference: string; policy_id: string;
  source?: { original: { id: string; filename: string }; locator: string; method: string; actor: string; on: string } | null;
}

/** One line of a sidebar note: text (`\n` starts a new line) or a host button. */
export type NoteItem =
  | { text: string; small?: boolean; gap?: boolean; lead?: string }
  | { button: CaseButton };

export interface PolicyView {
  problems: string[];
  sources: { summary: string; citation: Citation }[];
  requirements: string[];
}

export interface CaseNote {
  title: string;
  /** Without a className the note is not boxed (办理对象). */
  className?: string;
  aria?: string;
  items: NoteItem[];
  /** 本事项制度依据: null means no policy is linked yet. */
  policy?: PolicyView | null;
}

export interface CaseStep {
  key: string; title: string; status: string; handled: boolean; instructions: string;
  ledger: string | null; condition: string | null; inactive: boolean; due: string; optional: boolean;
  blockers: string[];
  result: { note: string; meta: string; evidence: string[] } | null;
  /** null: the case or step is not open for handling (no action row). */
  buttons: CaseButton[] | null;
  history: { reason: string; at: string; note: string }[];
  stale: string | null;
  evidence: string | null;
}

export interface CaseMaterial {
  key: string; label: string;
  value?: string;
  file?: { error?: string; name?: string; size?: string; href?: string } | null;
  button?: CaseButton | null;
}

export interface CaseIncident {
  id: string; status: string; title: string; note: string; meta: string;
  prior: string | null;
  result: { note: string; evidence: string[] } | null;
  buttons: CaseButton[];
}

export type CaseFeedback =
  | { state: 'loading' }
  | { state: 'error' }
  | { state: 'ready'; rows: { id: string; note: string; meta: string; button: CaseButton }[] };

export interface WorkflowCaseProps {
  caseId: string;
  intro: { status: string; template: string; next: string; progress: string };
  /** null: the closeout check could not be read. */
  closeout: { summary: string; unresolved: string | null; blockers: string[]; footnote: string } | null;
  /** null: the incidents could not be read (never shown as "no incidents"). */
  incidents: { canHandle: boolean; rows: CaseIncident[] } | null;
  steps: CaseStep[];
  materials: CaseMaterial[];
  materialsEmpty: string;
  materialsButton: CaseButton | null;
  history: { label: string; note: string; at: string }[];
  sidebarTop: CaseNote[];
  sidebarBottom: CaseNote[];
  footer: CaseButton[];
  feedback: CaseFeedback;
}

export function Button({ label, wf, value = '', primary = false, operation }: CaseButton) {
  return (
    <button type="button" data-wf={wf} data-value={value} data-operation={operation || undefined} className={primary ? 'primary' : undefined}>
      {label}
    </button>
  );
}

function Lines({ text }: { text: string }) {
  const parts = text.split('\n');
  return <>{parts.map((part, i) => <span key={i}>{i > 0 && <br />}{part}</span>)}</>;
}

/** Same layout as PeoplePolicyUI's citation (web/people_policies.js); its `data-policy`
 *  button is handled by that module's delegated listener. */
export function PolicyCitation({ item }: { item: Citation }) {
  const root = '/api/people/policies';
  return (
    <div className="note-block">
      <strong>{item.title} · 第 {item.revision} 版 · 第 {item.clause} 条</strong>
      <p>{item.heading}：{item.text}</p>
      <p>{item.materials.length ? '原文列出的材料：' + item.materials.join('、') : '这条原文未列材料。'}</p>
      <p className="small muted">原文来源：{item.source_reference} · 生效日 {item.effective_on} · 审批依据 {item.approval_reference}</p>
      {item.source && <>
        <p className="small">原件：<a href={`${root}/${encodeURIComponent(item.policy_id)}/originals/${encodeURIComponent(item.source.original.id)}`} download>{item.source.original.filename}</a> · {item.source.locator}</p>
        <p className="small muted">{item.source.method === 'exact-text-and-human' ? '文本内容匹配，并已登记人工核对' : '已登记人工对照原件；未自动核验内容'} · 核对人 {item.source.actor} · {item.source.on}</p>
      </>}
      <button type="button" data-policy="open" data-id={item.policy_id}>查看制度版本</button>
    </div>
  );
}

function Note({ note }: { note: CaseNote }) {
  const body = <>
    <h3>{note.title}</h3>
    {note.policy === null && <p className="small muted">尚未关联制度；当前只按流程模板检查。不能据此声称符合公司全部制度。</p>}
    {note.policy && <>
      {note.policy.problems.map((message, i) => <p key={'p' + i} className="note-block">{message}</p>)}
      {note.policy.sources.map((source, i) => <details key={'s' + i}><summary>{source.summary}</summary><PolicyCitation item={source.citation} /></details>)}
      {note.policy.requirements.map((line, i) => <p key={'r' + i} className="small">{line}</p>)}
    </>}
    {note.items.map((item, i) => 'button' in item
      ? <Button key={i} {...item.button} />
      : <p key={i} className={[item.small && 'small', item.gap && 'section-gap'].filter(Boolean).join(' ') || undefined}>
          {item.lead && <strong>{item.lead}</strong>}<Lines text={item.text} />
        </p>)}
  </>;
  if (!note.className) return body;
  return <section className={note.className} aria-label={note.aria}>{body}</section>;
}

function Closeout({ closeout }: { closeout: WorkflowCaseProps['closeout'] }) {
  if (!closeout) {
    return (
      <section className="note-block section-gap" aria-label="结案与归档检查">
        <h3>结案与归档检查</h3>
        <p>暂时无法读取检查结果，请刷新后再决定是否结案或导出。</p>
      </section>
    );
  }
  return (
    <section className="note-block section-gap" aria-label="结案与归档检查">
      <h3>结案与归档检查 <span className="status">只读</span></h3>
      <p>{closeout.summary}</p>
      {closeout.unresolved && <p>{closeout.unresolved}</p>}
      {closeout.blockers.length
        ? <ul className="wf-blockers">{closeout.blockers.map((item, i) => <li key={i}>{item}</li>)}</ul>
        : <p>步骤、必填材料、结果依据和关联记录均可核对。</p>}
      <p className="small muted">{closeout.footnote}</p>
    </section>
  );
}

function Incidents({ incidents }: { incidents: WorkflowCaseProps['incidents'] }) {
  if (!incidents) {
    return (
      <section className="note-block section-gap" aria-label="异常与恢复">
        <h3>异常记录未读取</h3>
        <p>请检查连接后重新打开这条办理记录。</p>
      </section>
    );
  }
  return (
    <section className="note-block section-gap" aria-label="异常与恢复">
      <div className="panel-heading">
        <h3>异常与恢复</h3>
        {incidents.canHandle && <Button label="登记异常" wf="incident-new" primary />}
      </div>
      <p className="small muted">异常只记录失败、阻塞和人工接管；重试是人工确认后的请求，不会自动付款、签约或操作外部台账。每条异常最多 3 次重试，解决必须留下结果依据。未解决异常会阻止结案。</p>
      {!incidents.canHandle && <p>办理已结案或取消。需要继续处理原异常时，请先重新打开办理记录。</p>}
      {incidents.rows.length ? incidents.rows.map((row) => (
        <article className="record" key={row.id}>
          <div className="record-main">
            <p className="record-title"><span className="status">{row.status}</span> {row.title}</p>
            <p>{row.note}</p>
            <p className="small muted">{row.meta}</p>
            {row.prior && <p className="small">{row.prior}</p>}
            {row.result && <>
              <p className="small">处理结果：{row.result.note}</p>
              {row.result.evidence.map((item, i) => <p key={i} className="wf-evidence">{item}</p>)}
            </>}
          </div>
          <div className="actions">{row.buttons.map((button) => <Button key={button.operation} {...button} />)}</div>
        </article>
      )) : <p className="small muted">当前流程尚未登记异常。</p>}
    </section>
  );
}

function Step({ step }: { step: CaseStep }) {
  return (
    <li className={step.handled ? 'wf-handled' : undefined}>
      <div className="wf-step-heading">
        <h3>{step.title}</h3>
        {step.ledger && <p className="small">{step.ledger}</p>}
        <span className="status">{step.status}</span>
      </div>
      <p>{step.instructions}</p>
      {step.condition && <p className="small muted">{step.condition}</p>}
      {step.inactive
        ? <p className="small muted">按本次条件，无需办理这一步。</p>
        : <p className="small muted">办理期限：<time>{step.due}</time>{step.optional ? ' · 选办' : ''}</p>}
      {step.blockers.length > 0 && <ul className="wf-blockers">{step.blockers.map((item, i) => <li key={i}>{item}</li>)}</ul>}
      {step.result && <>
        <p className="small">办理说明：{step.result.note}</p>
        <p className="small muted">{step.result.meta}</p>
        {step.result.evidence.map((item, i) => <p key={i} className="wf-evidence">{item}</p>)}
      </>}
      {step.buttons && <div className="detail-actions">{step.buttons.map((button) => <Button key={button.wf} {...button} />)}</div>}
      {step.history.length > 0 && (
        <details>
          <summary>查看此前办理记录（{step.history.length}）</summary>
          {step.history.map((item, i) => <Fragment key={i}>
            <p className="small">{item.reason} · {item.at}</p>
            <p className="small muted">此前说明：{item.note}</p>
          </Fragment>)}
        </details>
      )}
      {step.stale && <p className="note-block">{step.stale}</p>}
      {step.evidence && <p className="wf-evidence">{step.evidence}</p>}
    </li>
  );
}

function Material({ item }: { item: CaseMaterial }) {
  if (item.file === undefined) {
    return <div className="wf-material"><strong>{item.label}</strong><p>{item.value}</p></div>;
  }
  const file = item.file;
  return (
    <div className="wf-material">
      <strong>{item.label}</strong>
      {!file ? <p>尚未上传</p>
        : file.error ? <p className="error">{file.error}</p>
        : <><p>{file.name} · {file.size}</p><a href={file.href} download>下载核对原件</a></>}
      {item.button && <Button {...item.button} />}
    </div>
  );
}

function Feedback({ feedback }: { feedback: CaseFeedback }) {
  return (
    <section id="wf-feedback" className="section-gap">
      <h3>流程改版反馈</h3>
      {feedback.state === 'loading' && <p className="small muted">正在读取这条办理的反馈…</p>}
      {feedback.state === 'error' && <p className="small muted">暂时无法读取反馈，请稍后重新打开这条办理记录。</p>}
      {feedback.state === 'ready' && (feedback.rows.length
        ? feedback.rows.map((row) => (
          <div className="wf-feedback-item" key={row.id}>
            <p>{row.note}</p>
            <p className="small muted">{row.meta}</p>
            <Button {...row.button} />
          </div>
        ))
        : <p className="small muted">还没有反馈。发现步骤或材料不合适，可在下方提出改版建议。</p>)}
    </section>
  );
}

export function WorkflowCase(props: WorkflowCaseProps) {
  const { intro } = props;
  return (
    <div data-case={props.caseId}>
      <div className="wf-case-intro">
        <p><span className="status">{intro.status}</span> {intro.template}</p>
        <p className="wf-next">{intro.next}</p>
        <p className="small muted">{intro.progress}</p>
      </div>
      <Closeout closeout={props.closeout} />
      <Incidents incidents={props.incidents} />
      <div className="wf-case-grid">
        <section>
          <h3>办理步骤</h3>
          <ol className="wf-timeline">{props.steps.map((step) => <Step key={step.key} step={step} />)}</ol>
        </section>
        <aside className="wf-materials">
          {props.sidebarTop.map((note, i) => <Note key={'top' + i} note={note} />)}
          <h3>办理材料</h3>
          {props.materials.length ? props.materials.map((item) => <Material key={item.key} item={item} />) : <p>{props.materialsEmpty}</p>}
          {props.materialsButton && <Button {...props.materialsButton} />}
          <p className="small muted section-gap">材料发生变化，相关步骤和后续确认会退回待办理，并保留此前记录。</p>
          <h3 className="section-gap">办理记录</h3>
          <ul className="wf-history">
            {props.history.length
              ? props.history.map((item, i) => <li key={i}>{item.label}<small>{item.note} · {item.at}</small></li>)
              : <li>尚未记录办理动作</li>}
          </ul>
          {props.sidebarBottom.map((note, i) => <Note key={'bottom' + i} note={note} />)}
          <Feedback feedback={props.feedback} />
        </aside>
      </div>
      <div className="form-footer">{props.footer.map((button, i) => <Button key={i} {...button} />)}</div>
    </div>
  );
}
