// 流程审批 › 周期安排 (web/workflow_recurring.js).
// The host reads schedules and periods, checks they still belong to the open view, builds
// every text and sends every write. These pages only lay the data out. Buttons keep
// data-rc/data-id and forms keep their ids (rc-settings, rc-action, rc-start, rc-skip) and
// field names, so the host's delegated click/change/submit listeners still own them.
import { MaterialFields, type Choice, type NewCaseMaterial } from './WorkflowNewCase';

export interface RcButton { label: string; rc: string; id?: string; primary?: boolean }

export function RcAction({ label, rc, id = '', primary = false }: RcButton) {
  return <button type="button" data-rc={rc} data-id={id} className={primary ? 'primary' : undefined}>{label}</button>;
}

const footer = (buttons: RcButton[]) => buttons.map((b, i) => <RcAction key={i} {...b} />);

// ---- 周期安排列表 (#content) ----

export interface RecurringRow { id: string; name: string; status: string; cadence: string; responsible: string; meta: string; stale: boolean }

export interface WorkflowRecurringProps {
  domain: string;
  domains: Choice[];
  state: 'loading' | 'error' | 'ready';
  title: string;
  rows: RecurringRow[];
}

export function WorkflowRecurring({ domain, domains, state, title, rows }: WorkflowRecurringProps) {
  return (
    <>
      <section className="wf-controls">
        <label>所属职能
          <select id="rc-domain" aria-label="所属职能" defaultValue={domain}>
            {domains.map(d => <option key={d.value} value={d.value}>{d.label}</option>)}
          </select>
        </label>
        <RcAction label="返回流程办理" rc="back" />
        <RcAction label="检查到期待办" rc="refresh" />
      </section>
      <section className="panel">
        {state === 'loading' ? <p role="status">正在读取周期安排…</p>
          : state === 'error' ? <><p role="status">周期安排未读取，请检查连接后重新读取。</p><RcAction label="重新读取" rc="reload" /></>
          : (
            <>
              <h2>{title}</h2>
              {rows.length ? rows.map(row => (
                <article className="record" key={row.id}>
                  <div className="record-main">
                    <p className="record-title">{row.name}</p>
                    <div className="record-meta"><span className="status">{row.status}</span><span>{row.cadence}</span><span>负责人：{row.responsible}</span></div>
                    <p className="small muted">{row.meta}</p>
                    {row.stale ? <p className="small danger">流程版本已变化，请重新核对后继续。</p> : null}
                  </div>
                  <RcAction label="查看安排与期次" rc="schedule" id={row.id} />
                </article>
              )) : (
                <div className="empty">
                  <h3>还没有周期安排</h3>
                  <p>先启用适用的流程模板，再设置每月或每年的重复事项。</p>
                  <RcAction label="新增周期安排" rc="new" />
                </div>
              )}
            </>
          )}
      </section>
    </>
  );
}

// ---- 安排详情 (dialog) ----

export interface RecurringHistory { text: string; meta: string }

export interface RecurringScheduleProps {
  eyebrow: string;
  summary: [string, string][];
  stale: boolean;
  actions: RcButton[];
  periods: { id: string; due: string; label: string; status: string }[];
  history: RecurringHistory[];
}

export function RecurringSchedule({ eyebrow, summary, stale, actions, periods, history }: RecurringScheduleProps) {
  return (
    <>
      <p className="eyebrow">{eyebrow}</p>
      <dl className="summary">{summary.map(([label, value]) => [<dt key={label + ':t'}>{label}</dt>, <dd key={label + ':d'}>{value}</dd>])}</dl>
      {stale ? <p className="note-block">流程版本已变化。请重新核对流程版本后，再继续生成或开始本期待办。</p> : null}
      <div className="detail-actions">{footer(actions)}</div>
      <h3>各期办理</h3>
      <p className="small muted">“已生成”不等于“已办结”。打开本期查看材料与实际办理进度。</p>
      {periods.length ? (
        <ol className="wf-timeline">
          {periods.map(p => (
            <li key={p.id}>
              <p><time className="data">{p.due}</time> · {p.label}</p>
              <p>{p.status}</p>
              <RcAction label="打开本期" rc="period" id={p.id} />
            </li>
          ))}
        </ol>
      ) : <p>尚无期次。启用后由工作台检查到期事项，也可关闭窗口后点击“检查到期待办”。</p>}
      <details className="section-gap">
        <summary>查看周期变更记录</summary>
        <ol className="wf-history">
          {history.length ? history.map((h, i) => <li key={i}>{h.text}<small>{h.meta}</small></li>) : <li>尚无变更记录。</li>}
        </ol>
      </details>
    </>
  );
}

// ---- 本期详情 (dialog) ----

export interface RecurringPeriodProps {
  eyebrow: string;
  info: string;
  blocked: boolean;
  actions: RcButton[];
  skipped: boolean;
  history: RecurringHistory[];
}

export function RecurringPeriod({ eyebrow, info, blocked, actions, skipped, history }: RecurringPeriodProps) {
  return (
    <>
      <p className="eyebrow">{eyebrow}</p>
      <p>{info}</p>
      <p className="note-block">本期必须重新选择办理对象、核对本期材料。不会沿用上期原件或批准结果。</p>
      {blocked ? <p>本期暂不能开始：请先返回周期安排，核对暂停、停用或流程版本变化。</p> : null}
      <div className="detail-actions">{footer(actions)}</div>
      {skipped ? <p>已记录本期不办理的说明，不代表业务已经完成。</p> : null}
      <ol className="wf-history">{history.map((h, i) => <li key={i}>{h.text}<small>{h.meta}</small></li>)}</ol>
    </>
  );
}

// ---- 周期表单 (dialog) ----

interface Limits { required?: boolean; minLength?: number; maxLength?: number; min?: number; max?: number; step?: number }

export type RcField =
  | { kind: 'select'; name: string; label: string; placeholder?: string; required?: boolean; options: Choice[]; selected?: string }
  | ({ kind: 'input'; name: string; label: string; type: 'text' | 'number' | 'date'; value: string } & Limits)
  | { kind: 'grid'; fields: RcField[] }
  | { kind: 'note'; text: string }
  | { kind: 'subject'; placeholder: string; options: Choice[] }
  | { kind: 'materials'; materials: NewCaseMaterial[] };

export interface RecurringFormProps {
  id: 'rc-settings' | 'rc-action' | 'rc-start' | 'rc-skip';
  data: Record<string, string>;
  lead: string | null;
  fields: RcField[];
  /** 本次核对或操作说明 (all but the settings form). */
  note: boolean;
  testCheck: boolean;
  confirm: boolean;
  submit: string;
  back: RcButton;
}

function Field({ field }: { field: RcField }) {
  switch (field.kind) {
    case 'select':
      return (
        <label>{field.label}
          <select name={field.name} aria-label={field.label} required={field.required} defaultValue={field.selected ?? (field.placeholder === undefined ? field.options[0]?.value : '')}>
            {field.placeholder !== undefined ? <option value="">{field.placeholder}</option> : null}
            {field.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
      );
    case 'input': {
      const { name, label, type, value, required, minLength, maxLength, min, max, step } = field;
      return <label>{label}<input name={name} aria-label={label} type={type} defaultValue={value} required={required} minLength={minLength} maxLength={maxLength} min={min} max={max} step={step} /></label>;
    }
    case 'grid':
      return <div className="field-grid">{field.fields.map((f, i) => <Field key={i} field={f} />)}</div>;
    case 'note':
      return <p className="note-block">{field.text}</p>;
    case 'subject':
      return (
        <label>办理对象
          <select name="subject_id" aria-label="办理对象" required defaultValue="">
            <option value="">{field.placeholder}</option>
            {field.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
      );
    case 'materials':
      return <MaterialFields materials={field.materials} inputs={{}} repairOriginals={null} subjectId="" />;
  }
}

export function RecurringForm({ id, data, lead, fields, note, testCheck, confirm, submit, back }: RecurringFormProps) {
  const attrs = Object.fromEntries(Object.entries(data).map(([k, v]) => ['data-' + k, v]));
  return (
    <form id={id} {...attrs}>
      {lead ? <p>{lead}</p> : null}
      {fields.map((f, i) => <Field key={i} field={f} />)}
      {note ? <label>本次核对或操作说明<textarea name="note" aria-label="本次核对或操作说明" minLength={2} maxLength={1000} required /></label> : null}
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      {confirm ? <label className="check"><input type="checkbox" name="confirmed" required />我已核对以上内容，确认记录本次操作。</label> : null}
      <div className="form-footer"><button className="primary">{submit}</button><RcAction {...back} /></div>
      {/* The host adds 重试本次保存 here when a save could not be confirmed. */}
      <div data-rc-retry="" />
    </form>
  );
}
