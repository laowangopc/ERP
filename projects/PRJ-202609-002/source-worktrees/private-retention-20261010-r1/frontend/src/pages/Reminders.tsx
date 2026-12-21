// 提醒 (web/reminders.js). The host reads reminders, decides every text and sends every
// action; these pages only lay them out. Buttons keep data-rem/data-id, the selects keep
// ids rem-domain / rem-filter and the form keeps id rem-action, so the host's delegated
// click/change/submit listeners still own them.
import type { Choice } from './WorkflowNewCase';

export interface RemButton { label: string; rem: string; id?: string; primary?: boolean }

export function RemAction({ label, rem, id = '', primary = false }: RemButton) {
  return <button type="button" data-rem={rem} data-id={id} className={primary ? 'primary' : undefined}>{label}</button>;
}

export interface ReminderRow {
  id: string; title: string; unread: boolean; caseTitle: string; status: string; level: string;
  due: string; trigger: string | null; snoozed: string | null; urgent: boolean;
}

export interface RemindersProps {
  domain: string;
  domains: Choice[];
  filter: string;
  filters: Choice[];
  /** Shown when the list is narrowed to one workflow case. */
  caseOnly: boolean;
  warning: boolean;
  title: string;
  unread: number;
  description: string;
  rows: ReminderRow[];
}

export function Reminders(props: RemindersProps) {
  const { domain, domains, filter, filters, caseOnly, warning, title, unread, description, rows } = props;
  return (
    <>
      {caseOnly ? (
        <p className="note-block">正在查看关联流程的提醒；未到期和已关闭的记录也会显示。<RemAction label="查看本职能全部提醒" rem="all-cases" /></p>
      ) : null}
      <section className="wf-controls">
        <label>提醒所属职能
          <select id="rem-domain" aria-label="提醒所属职能" defaultValue={domain}>
            {domains.map(d => <option key={d.value} value={d.value}>{d.label}</option>)}
          </select>
        </label>
        <label>显示提醒
          <select id="rem-filter" aria-label="显示提醒" defaultValue={filter}>
            {filters.map(f => <option key={f.value} value={f.value}>{f.label}</option>)}
          </select>
        </label>
      </section>
      {warning ? <p className="note-block" role="status">自动检查暂未就绪，请点击“检查更新”核对提醒；已有记录仍保留。</p> : null}
      <section className="panel">
        <div className="panel-heading"><h2>{title}</h2><span className="small muted">{unread} 条未读</span></div>
        <p className="small muted">{description}</p>
        {rows.length ? rows.map(r => (
          <article className={'record rem-record' + (r.urgent ? ' rem-urgent' : '')} key={r.id}>
            <div className="record-main">
              <p className="record-title">{r.title}{r.unread ? <> <span className="status">未读</span></> : null}</p>
              <p className="small muted">{r.caseTitle}</p>
              <div className="record-meta">
                <span className="status">{r.status}</span>
                <span>{r.level}</span>
                <span>办理期限 <time className="data">{r.due}</time></span>
                {r.trigger ? <span>触发：{r.trigger}</span> : null}
                {r.snoozed ? <span>再次提醒 {r.snoozed}</span> : null}
              </div>
            </div>
            <RemAction label="查看跟进" rem="detail" id={r.id} />
          </article>
        )) : (
          <div className="empty"><h3>当前没有这类提醒</h3><p>当前待办到提醒日期后会出现在这里。可切换“全部记录”查看未到期或已关闭事项。</p></div>
        )}
      </section>
    </>
  );
}

export interface ReminderDetailProps {
  eyebrow: string;
  caseTitle: string;
  due: string;
  snoozed: string | null;
  reason: string | null;
  actions: RemButton[];
  history: { text: string; meta: string }[];
}

export function ReminderDetail({ eyebrow, caseTitle, due, snoozed, reason, actions, history }: ReminderDetailProps) {
  return (
    <>
      <p className="eyebrow">{eyebrow}</p>
      <h3>{caseTitle}</h3>
      <p>办理期限：<time className="data">{due}</time>{snoozed ? ' · 再次提醒：' + snoozed : ''}</p>
      {reason ? <p className="note-block">{reason}</p> : null}
      <p className="note-block">稍后提醒只调整跟进时间，不会更改办理期限，也不会把业务标成完成。</p>
      <div className="actions">{actions.map((b, i) => <RemAction key={i} {...b} />)}</div>
      <h3 className="section-gap">跟进记录</h3>
      <ol className="wf-history">
        {history.length ? history.map((h, i) => <li key={i}>{h.text}<small>{h.meta}</small></li>) : <li>尚无跟进记录。</li>}
      </ol>
    </>
  );
}

export interface ReminderFormProps { action: string; lead: string; snooze: boolean; submit: string }

export function ReminderForm({ action, lead, snooze, submit }: ReminderFormProps) {
  return (
    <form id="rem-action" data-action={action}>
      <p>{lead}</p>
      {snooze ? (
        <>
          <p className="note-block">原办理期限保持不变；到所选日期时，会再次加入待跟进提醒。</p>
          <label>再次提醒日期<input name="until" type="date" required /></label>
        </>
      ) : null}
      <label>跟进说明<textarea name="note" aria-label="跟进说明" minLength={2} maxLength={1000} required /></label>
      <div className="form-footer"><button className="primary">{submit}</button></div>
    </form>
  );
}
