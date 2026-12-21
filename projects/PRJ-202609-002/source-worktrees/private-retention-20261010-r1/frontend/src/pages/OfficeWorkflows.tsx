// 流程中心 (web/office_workflows.js): 报销、采购原单的核对流程、提醒、本人会话与报告。
// The host reads, guards, builds every text and sends every write; these pages only lay
// the data out. Buttons keep data-of (+ data-id/kind/action/step/cursor) and forms keep their
// office-flow-* ids and field names, so the host's delegated listeners still own them.
import type { Choice } from './WorkflowNewCase';

export interface OfButton {
  label: string; of: string; id?: string; kind?: string; action?: string; step?: string; cursor?: string;
  primary?: boolean; disabled?: boolean;
}

export function OfAction({ label, of, id, kind, action, step, cursor, primary, disabled }: OfButton) {
  return (
    <button type="button" data-of={of} data-id={id} data-kind={kind} data-action={action} data-step={step} data-cursor={cursor}
      className={primary ? 'primary' : undefined} disabled={disabled}>{label}</button>
  );
}

const buttons = (list: OfButton[]) => list.map((b, i) => <OfAction key={i} {...b} />);

function Table({ heads, children, empty }: { heads: string[]; children: React.ReactNode[]; empty?: boolean }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{heads.map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{empty || !children.length ? <tr><td colSpan={heads.length}>暂无记录。</td></tr> : children}</tbody>
      </table>
    </div>
  );
}

function TestCheck({ show }: { show: boolean }) {
  return show ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null;
}

const CONFIRM = '我已对照原单核对；此处只记录核对，不作审批、下单或付款';

// ---- 原单列表 (#content) ----

export interface OfficeWorkflowsProps {
  state: 'loading' | 'ready';
  kinds: Choice[];
  kind: string;
  query: string;
  rows: { id: string; kind: string; label: string; owner: string; amount: string }[];
  next: string | null;
}

export function OfficeWorkflows({ state, kinds, kind, query, rows, next }: OfficeWorkflowsProps) {
  if (state === 'loading') return <p>正在读取当前可查看原单…</p>;
  return (
    <section className="panel">
      <form id="office-flow-search">
        <label>业务类型<select name="kind" defaultValue={kind}>{kinds.map(k => <option key={k.value} value={k.value}>{k.label}</option>)}</select></label>
        <label>原单编号或名称<input name="q" type="search" defaultValue={query} maxLength={160} /></label>
        <button>查询</button>
        <OfAction label="回到最新" of="reset" />
      </form>
      <Table heads={['原单', '经办人', '金额（元）', '核对入口']}>
        {rows.map(row => (
          <tr key={row.id}>
            <td>{row.label}</td><td>{row.owner}</td><td>{row.amount}</td>
            <td><OfAction label="流程、提醒与助手" of="source" kind={row.kind} id={row.id} /></td>
          </tr>
        ))}
      </Table>
      {next ? <OfAction label="下一页" of="next" cursor={next} /> : null}
    </section>
  );
}

// ---- 原单的核对流程 (dialog) ----

export interface OfficeFlowSourceProps {
  source: string;
  cases: { id: string; title: string; meta: string }[];
  next: string | null;
  /** null: the account can only view (原单经办人或管理员可建立). */
  create: { title: string; templates: Choice[]; testCheck: boolean } | null;
  /** null: template management is not offered to this account. */
  templates: { label: string; buttons: OfButton[] }[] | null;
}

export function OfficeFlowSource({ source, cases, next, create, templates }: OfficeFlowSourceProps) {
  return (
    <>
      <p>{source}</p>
      <p>原单的审批和实际付款仍在业务办理中完成。此处只记录核对过程。</p>
      {cases.length ? cases.map(c => (
        <article key={c.id}><h3>{c.title}</h3><p>{c.meta}</p><OfAction label="打开核对、提醒和会话" of="case" id={c.id} /></article>
      )) : <p>尚无账号范围内的核对流程。</p>}
      {next ? <OfAction label="下一页流程" of="more-cases" cursor={next} /> : null}
      <OfAction label="最新流程" of="latest-cases" />
      {create ? (
        <>
          <form id="office-flow-create">
            <label>流程名称<input name="title" type="text" defaultValue={create.title} required minLength={2} maxLength={160} /></label>
            <label>已启用模板
              <select name="template_id" required defaultValue="">
                <option value="">请选择</option>
                {create.templates.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
              </select>
            </label>
            <TestCheck show={create.testCheck} />
            <label className="check-row"><input type="checkbox" name="confirmed" required />{CONFIRM}</label>
            <button className="primary" disabled={!create.templates.length}>建立核对流程</button>
          </form>
          {create.templates.length ? null : <p>请管理员先准备并启用核对模板。</p>}
        </>
      ) : <p>原单经办人或管理员可建立和登记核对流程。</p>}
      {templates ? (
        <details>
          <summary>核对模板管理</summary>
          <p>只准备原生台账观察模板，不在这里设计审批或付款动作。</p>
          {templates.map((t, i) => <p key={i}>{t.label} {buttons(t.buttons)}</p>)}
          <OfAction label="准备标准模板新版本" of="prepare" />
        </details>
      ) : null}
    </>
  );
}

// ---- 核对流程详情 (dialog) ----

export interface OfficeReport { meta: string; files: { xlsx: string; html: string; md: string; json: string } }

export function ReportCard({ meta, files }: OfficeReport) {
  return (
    <article>
      <p>{meta}</p>
      <a href={files.xlsx}>下载 Excel</a> · <a href={files.html}>下载中文报告</a> · <a href={files.md}>下载文字报告</a>
      <details><summary>其他格式</summary><a href={files.json}>下载归档数据</a></details>
    </article>
  );
}

export interface OfficeFlowStep {
  key: string; title: string; status: string; due: string; checks: string[]; result: string | null;
  history: string[]; button: OfButton | null;
}

export interface OfficeFlowCaseProps {
  summary: string;
  recheck: boolean;
  actions: OfButton[];
  steps: OfficeFlowStep[];
  history: string[];
  scanner: string;
  reminders: { id: string; title: string; next: string; buttons: OfButton[]; history: string[] }[];
  conversations: { rows: { id: string; text: string }[]; next: string | null };
  testCheck: boolean;
  reports: OfficeReport[];
  reportsNext: string | null;
}

export function OfficeFlowCase(props: OfficeFlowCaseProps) {
  const { summary, recheck, actions, steps, history, scanner, reminders, conversations, testCheck, reports, reportsNext } = props;
  return (
    <section className="panel">
      <p>{summary}</p>
      <p>只观察原台账，不作审批、下单或付款。</p>
      {recheck ? <p className="note-block">原单版本已变化。重新关联工作项或整体重核时，请先重新核对原单版本。</p> : null}
      <div className="actions">{buttons(actions)}</div>
      <Table heads={['核对步骤', '状态', '截止日期', '结果与待核对事项', '办理']}>
        {steps.map(step => (
          <tr key={step.key}>
            <td>{step.title}</td><td>{step.status}</td><td>{step.due}</td>
            <td>
              {step.checks.map((m, i) => <p key={i}>{m}</p>)}
              {step.result ? <p>{step.result}</p> : null}
              {step.history.length ? (
                <details><summary>旧确认与退回（{step.history.length} 次）</summary>{step.history.map((h, i) => <p key={i}>{h}</p>)}</details>
              ) : null}
            </td>
            <td>{step.button ? <OfAction {...step.button} /> : null}</td>
          </tr>
        ))}
      </Table>
      <details><summary>流程处理轨迹</summary>{history.length ? history.map((h, i) => <p key={i}>{h}</p>) : <p>尚无处理记录。</p>}</details>
      <h3>本流程提醒</h3>
      <p>站内提醒；最近扫描 {scanner}。查看列表不会触发扫描，不代表已向外部发送通知。</p>
      {reminders.length ? reminders.map(r => (
        <article key={r.id}>
          <p>{r.title}</p>
          <p>{r.next}</p>
          {buttons(r.buttons)}
          <details><summary>提醒处理记录</summary>{r.history.length ? r.history.map((h, i) => <p key={i}>{h}</p>) : <p>尚无记录。</p>}</details>
        </article>
      )) : <p>尚无已生成提醒，请稍后刷新核对。</p>}
      <h3>本人核对会话</h3>
      <p>使用本地规则读取当前流程，回答下一步、缺件、受阻、进度及历史依据；不发送模型或云端。</p>
      <div id="office-flow-conversations">
        {conversations.rows.map(c => <p key={c.id}>{c.text} <OfAction label="继续查看与提问" of="conversation" id={c.id} /></p>)}
        {conversations.next ? <OfAction label="下一页会话" of="more-conversations" cursor={conversations.next} /> : null}
      </div>
      <form id="office-flow-conversation-start"><TestCheck show={testCheck} /><button>新建本人会话</button></form>
      <h3>事项资料与报告</h3>
      <form id="office-flow-report">
        <label>生成说明<input name="reason" type="text" defaultValue="保存本次流程核对与处理轨迹" required minLength={2} maxLength={500} /></label>
        <TestCheck show={testCheck} />
        <button>生成 Excel 和中文报告</button>
      </form>
      {reports.length ? reports.map((r, i) => <ReportCard key={i} {...r} />) : <p>尚无本人生成的流程报告。</p>}
      {reportsNext ? <OfAction label="更多历史报告" of="more-reports" cursor={reportsNext} /> : null}
      <OfAction label="刷新当前流程" of="refresh" />
    </section>
  );
}

// ---- 历史报告 (dialog) ----

export function OfficeFlowReports({ reports, next }: { reports: OfficeReport[]; next: string | null }) {
  return (
    <>
      {reports.map((r, i) => <ReportCard key={i} {...r} />)}
      {next ? <OfAction label="下一页" of="more-reports" cursor={next} /> : null}
      <OfAction label="返回当前流程" of="refresh" />
    </>
  );
}

// ---- 本地核对会话 (dialog) ----

export interface OfficeFlowConversationProps {
  boundary: string;
  turns: { question: string; answer: string; recheck: boolean; historical: boolean; nextSteps: string[]; evidence: string[] }[];
  mine: boolean;
  testCheck: boolean;
}

const FOCUS: [string, string][] = [['next', '下一步'], ['missing', '缺少材料'], ['blockers', '受阻原因'], ['progress', '办理进度'], ['history', '历史依据']];

export function OfficeFlowConversation({ boundary, turns, mine, testCheck }: OfficeFlowConversationProps) {
  return (
    <>
      <p>{boundary}</p>
      {turns.length ? turns.map((t, i) => (
        <article className="attribution-history" key={i}>
          <p>提问：{t.question}</p>
          <p>{t.answer}</p>
          {t.recheck ? <p className="note-block">原流程或原单已变化，这条旧答复需重新核对。</p> : null}
          {t.historical ? <p>此答复只涉及保存的历史，不代表当前业务仍然有效。</p> : null}
          <ul>{t.nextSteps.map((s, n) => <li key={n}>{s}</li>)}</ul>
          <details><summary>所用流程依据</summary>{t.evidence.map((e, n) => <p key={n}>{e}</p>)}</details>
        </article>
      )) : <p>尚无提问。</p>}
      {mine ? (
        <form id="office-flow-conversation-turn">
          <label>问题<textarea name="question" required minLength={2} maxLength={2000} placeholder="下一步先核对什么？" /></label>
          <label>核对主题
            <select name="focus" defaultValue="">
              <option value="">按问题判断</option>
              {FOCUS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
          <TestCheck show={testCheck} />
          <button>保存提问并查看指引</button>
        </form>
      ) : <p>此为其他账号的对话，只可查阅。请新建本人会话提问。</p>}
      <OfAction label="返回当前流程与提醒" of="refresh" />
    </>
  );
}

// ---- 核对、模板、提醒、重核、关联表单 (dialog) ----

export type OfField =
  | { kind: 'textarea'; label: string; name: string; maxLength: number }
  | { kind: 'input'; label: string; name: string; type: 'date' | 'text'; required: boolean };

export interface OfficeFlowFormProps {
  id: string;
  lead: string | null;
  fields: OfField[];
  confirm: boolean;
  submit: string;
  primary: boolean;
}

export function OfficeFlowForm({ id, lead, fields, confirm, submit, primary }: OfficeFlowFormProps) {
  return (
    <form id={id}>
      {lead ? <p>{lead}</p> : null}
      {fields.map(f => f.kind === 'textarea'
        ? <label key={f.name}>{f.label}<textarea name={f.name} required minLength={2} maxLength={f.maxLength} /></label>
        : <label key={f.name}>{f.label}<input name={f.name} type={f.type} required={f.required} /></label>)}
      {confirm ? <label className="check-row"><input type="checkbox" name="confirmed" required />{CONFIRM}</label> : null}
      <button className={primary ? 'primary' : undefined}>{submit}</button>
    </form>
  );
}
