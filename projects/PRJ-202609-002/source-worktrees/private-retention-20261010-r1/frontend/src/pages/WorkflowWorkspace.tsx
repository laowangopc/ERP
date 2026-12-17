/** 流程办理页主体：职能切换、办理记录、流程模板与执行复盘列表。
 *
 *  Hosted by web/workflows.js into #content. The host keeps reading the lists
 *  (with its stale-read guards), the dialogs and every action: buttons here carry
 *  the host's `data-wf` / `data-value` contract and the two selects keep their
 *  ids (`wf-domain`, `wf-filter`), so the host's delegated listeners handle them.
 *  This page only renders what it is given. */

export const DOMAINS: Record<string, string> = { finance: '财务', legal: '法务', people: '人力', admin: '行政' };
export const CASE_STATES: Record<string, string> = { active: '办理中', paused: '已暂停', completed: '已结案', cancelled: '已取消' };
const TEMPLATE_STATES: Record<string, string> = { draft: '待核对', active: '已启用', retired: '已停用' };
const REVIEW_STATES: Record<string, string> = { missing: '需登记复核', overdue: '已逾期复核', due: '今日复核', upcoming: '未到复核日' };
const TABS: [WorkflowTab, string][] = [['cases', '办理记录'], ['templates', '流程模板'], ['review', '执行复盘']];

export type WorkflowTab = 'cases' | 'templates' | 'review';

interface Step { key: string; title: string; action?: string }
interface Check { problems?: string[]; stale_steps?: string[]; stages?: Record<string, { problems: string[] } | undefined> }
export interface WorkflowCase {
  id: string;
  data: { title: string; status: string; template_revision: number; definition: { name: string; steps: Step[] }; steps: Record<string, { status: string }> };
  progress: { handled: number; total: number };
  ready_steps: string[];
  missing_materials: { label: string }[];
  applicability?: Record<string, string>;
  business_check?: Check | null;
  policy_check?: Check | null;
}
export interface WorkflowTemplate { id: string; data: { status: string; revision: number; definition: { code: string; name: string; steps: unknown[] } } }
export interface TemplateReview { template_id: string; state: string; review_due?: string | null; responsible?: string | null }
export interface CatalogItem { domain: string; definition: { code: string; name: string; purpose: string } }

interface Insight {
  case_id: string; title: string; template_name: string; template_revision: number; status: string;
  elapsed_calendar_hours?: unknown; exception_flags: string[]; return_events: number; manual_corrections: number; open_feedback: number;
  incident_count?: number; open_incidents?: number; retry_attempts?: number; human_takeovers?: number;
}
interface VersionRow {
  template_name: string; template_revision: number; case_count: number; completed: number; return_events: number;
  manual_corrections: number; open_feedback: number; average_completed_calendar_hours?: unknown;
  completed_duration_samples?: number; unavailable_completed_cases?: number;
  incident_count?: number; open_incidents?: number; retry_attempts?: number; human_takeovers?: number;
}
interface Feedback { id: string; data: { template_name: string; template_revision: number; status: string; note: string; case_id: string; created_at?: unknown; resolution_template_id?: string | null } }
export interface WorkflowMetrics {
  active: number; paused: number; completed: number; overdue_steps: number;
  activity: { return_events: number; manual_corrections: number };
  feedback_counts: { open: number };
  duration: { average_completed_calendar_hours?: unknown; completed_duration_samples?: number; unavailable_completed_cases?: number; unavailable_cases?: number };
  exceptions?: { workflow_incidents?: { total?: number; unresolved?: number; retry_requests?: number; takeover_events?: number } };
  by_template: VersionRow[];
  case_insights: Insight[];
  feedback: Feedback[];
}

export interface WorkflowWorkspaceProps {
  domain: string;
  tab: WorkflowTab;
  filter: string;
  cases: WorkflowCase[];
  templates: WorkflowTemplate[];
  templateReviews: TemplateReview[];
  catalog: CatalogItem[];
  metrics: WorkflowMetrics | null;
  /** The host's one calendar formatter (WorkflowUI.recordDate): an ISO day, or an instant as its Shanghai day. */
  recordDate: (value: unknown) => string;
}

export const needsReview = (row: WorkflowCase) =>
  !['cancelled', 'paused'].includes(row.data.status) && !!(row.business_check?.stale_steps?.length || row.policy_check?.stale_steps?.length);

/** The list's one-line next step (the detail dialog adds the close-out checks). */
export function nextMessage(row: WorkflowCase): string {
  if (row.policy_check?.problems?.length) return row.policy_check.problems[0];
  if (needsReview(row)) return '原业务结果已变化，请重新打开并退回相关步骤核对。';
  if (row.business_check?.problems?.length) return row.business_check.problems[0];
  const status = row.data.status;
  if (status !== 'active') return status === 'paused' ? '恢复办理后可继续处理。' : status === 'completed' ? '本次办理已结案，可查看记录或导出。' : '本次办理已取消，记录保留。';
  const steps = row.data.definition.steps;
  if (row.ready_steps.length) return '下一步：' + (steps.find((step) => step.key === row.ready_steps[0])?.title ?? '');
  if (row.missing_materials.length) return '待补：' + row.missing_materials.map((item) => item.label).join('、');
  if (row.business_check) {
    const pending = steps.find((step) => row.applicability?.[step.key] === 'active' && row.data.steps[step.key]?.status === 'pending');
    const problem = pending && row.business_check.stages?.[pending.key]?.problems[0];
    if (problem) return '下一步：' + problem;
  }
  return row.progress.handled === row.progress.total ? '步骤已处理；请打开记录，核对材料、异常和结案条件。' : '请查看各步骤的待办要求。';
}

function caseStatus(row: WorkflowCase): string {
  if (!needsReview(row)) return CASE_STATES[row.data.status];
  return row.policy_check?.stale_steps?.length ? '制度依据待重核' : '业务结果待重核';
}

export function scopeHint(domain: string): string {
  if (domain === 'finance') return '关联财务流程用于核对实际结果。批准、收付款和办结须在原业务中处理，再返回确认；旧记录与原件继续保留。';
  if (domain === 'legal') return '合同审查、文稿签署与合同履约分别核对。先在原合同保存实际结果，再返回流程确认；资料变化后请重新核对。';
  if (domain === 'admin') return '采购、续期、会议、用印与文件档案核对原台账和原件。资产维修流程经你核对并确认，会登记实际送修和结果；不会联络维修方、付款或维修实物。';
  return '原件保留在所属职能。标有“更新台账”的步骤经你确认后会实际更新记录；不会自动付款、签约或操作外部账号。';
}

export const hours = (value: unknown, missing = '暂不可计算') =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? `${value.toFixed(1)} 小时` : missing;

export const averageNote = (item: { completed_duration_samples?: number; unavailable_completed_cases?: number }) =>
  Number.isInteger(item.completed_duration_samples)
    ? `平均值按 ${item.completed_duration_samples} 次结案记录计算${item.unavailable_completed_cases ? `，另有 ${item.unavailable_completed_cases} 次时间待核对` : ''}。`
    : '';

/** A host-handled action button (WorkflowUI's delegated `button[data-wf]` listener). */
function Action({ label, action, value = '', primary = false }: { label: string; action: string; value?: string; primary?: boolean }) {
  return <button type="button" data-wf={action} data-value={value} className={primary ? 'primary' : undefined}>{label}</button>;
}

function Controls({ domain, tab }: { domain: string; tab: WorkflowTab }) {
  return (
    <section className="wf-controls">
      <label>所属职能
        <select id="wf-domain" defaultValue={domain}>
          {Object.entries(DOMAINS).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
      </label>
      <div className="actions" aria-label="流程视图">
        {TABS.map(([key, name]) => <button key={key} type="button" data-wf="tab" data-value={key} aria-pressed={tab === key}>{name}</button>)}
      </div>
    </section>
  );
}

function Incidents({ item }: { item: { incident_count?: number; open_incidents?: number; retry_attempts?: number; human_takeovers?: number } }) {
  return <p className="small muted">异常 {item.incident_count || 0} 条 · 未解决 {item.open_incidents || 0} 条 · 重试 {item.retry_attempts || 0} 次 · 人工接管 {item.human_takeovers || 0} 次</p>;
}

function CaseList({ domain, filter, cases }: Pick<WorkflowWorkspaceProps, 'domain' | 'filter' | 'cases'>) {
  const list = filter === 'all' ? cases : cases.filter((row) => row.data.status === filter || (filter === 'active' && needsReview(row)));
  return (
    <section className="panel">
      <div className="panel-heading">
        <h2>{DOMAINS[domain]}办理记录</h2>
        <label className="wf-filter">显示
          <select id="wf-filter" defaultValue={filter}>
            <option value="all">全部记录</option>
            {Object.entries(CASE_STATES).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
        </label>
      </div>
      {list.length ? list.map((row) => (
        <article className="record" key={row.id}>
          <div className="record-main">
            <p className="record-title">{row.data.title}</p>
            <div className="record-meta">
              <span className="status">{caseStatus(row)}</span>
              <span>{row.data.definition.name} · 第 {row.data.template_revision} 版</span>
              <span>已处理 {row.progress.handled} / {row.progress.total} 步</span>
            </div>
            <p className="small muted">{nextMessage(row)}</p>
          </div>
          <Action label="查看办理" action="case" value={row.id} />
        </article>
      )) : (
        <div className="empty">
          <h3>这里还没有{filter === 'all' ? '' : CASE_STATES[filter]}记录</h3>
          <p>先核对并启用适用模板，再为每次业务建立独立办理记录。</p>
          <Action label="查看流程模板" action="tab" value="templates" />
        </div>
      )}
    </section>
  );
}

function TemplateList({ domain, templates, templateReviews, catalog }: Pick<WorkflowWorkspaceProps, 'domain' | 'templates' | 'templateReviews' | 'catalog'>) {
  const existing = new Set(templates.map((row) => row.data.definition.code));
  return (
    <>
      <section className="panel">
        <div className="panel-heading"><h2>我的流程模板</h2><Action label="自建模板" action="custom" /></div>
        <p className="small muted">启用前请按实际工作核对。修改已启用模板需建立新版，原有办理记录仍按旧版继续；到期复核不会自动批准或修改模板。</p>
        {templates.length ? templates.map((row) => {
          const review = templateReviews.find((item) => item.template_id === row.id);
          const warn = review && (review.state === 'overdue' || review.state === 'missing');
          return (
            <article className="record" key={row.id}>
              <div className="record-main">
                <p className="record-title">{row.data.definition.name}</p>
                <div className="record-meta">
                  <span className="status">{TEMPLATE_STATES[row.data.status]}</span>
                  <span>{row.data.definition.code} · 第 {row.data.revision} 版</span>
                  <span>{row.data.definition.steps.length} 个步骤</span>
                </div>
                {row.data.status === 'active' && review && (
                  <p className={'small ' + (warn ? 'danger' : 'muted')}>
                    {REVIEW_STATES[review.state] || '待复核'} · {review.review_due || '未生成日期'}{review.responsible ? ' · 责任人：' + review.responsible : ''}
                  </p>
                )}
              </div>
              <Action label="查看模板" action="template" value={row.id} />
            </article>
          );
        }) : <p className="muted">尚无模板，可从下方参考流程建立草稿。</p>}
      </section>
      <section className="panel section-gap">
        <h2>参考流程</h2>
        <p className="muted">参考流程不是已生效制度。建立草稿后，可以调整材料、步骤与期限，再决定启用。</p>
        {catalog.filter((item) => item.domain === domain).map((item) => (
          <article className="record" key={item.definition.code}>
            <div className="record-main">
              <p className="record-title">{item.definition.name}</p>
              <p className="small muted">{item.definition.purpose}</p>
            </div>
            {existing.has(item.definition.code) ? <span className="small muted">已建立模板</span> : <Action label="建立草稿" action="catalog" value={item.definition.code} />}
          </article>
        ))}
      </section>
    </>
  );
}

const FEEDBACK_STATES: Record<string, string> = { open: '待处理', resolved: '已随新版处理', dismissed: '已说明不采纳' };

function Review({ domain, metrics: m, recordDate }: { domain: string; metrics: WorkflowMetrics | null; recordDate: (value: unknown) => string }) {
  if (!m) return <section className="panel"><p>复盘数据尚未读取，请刷新后重试。</p></section>;
  const incidents = m.exceptions?.workflow_incidents || { total: 0, unresolved: 0, retry_requests: 0, takeover_events: 0 };
  const counts: [string, number | undefined][] = [
    ['办理中', m.active], ['已暂停', m.paused], ['逾期步骤', m.overdue_steps], ['退回/重开次数', m.activity.return_events],
    ['人工修正', m.activity.manual_corrections], ['未解决异常', incidents.unresolved], ['待处理反馈', m.feedback_counts.open],
  ];
  const emptyAverage = m.completed === 0 ? '暂无已结案数据' : '暂不可计算';
  return (
    <>
      <section className="panel">
        <div className="panel-heading"><h2>{DOMAINS[domain]}流程概况</h2><span className="small muted">按当前记录统计</span></div>
        <div className="wf-review-grid">
          {counts.map(([name, count]) => <div key={name}><strong>{count}</strong><span>{name}</span></div>)}
        </div>
        <p className="small muted section-gap">
          已结案 {m.completed} 次，平均历时 {hours(m.duration.average_completed_calendar_hours, emptyAverage)}。{averageNote(m.duration)}
          异常共 {incidents.total || 0} 条，未解决 {incidents.unresolved || 0} 条，重试请求 {incidents.retry_requests || 0} 次，人工接管 {incidents.takeover_events || 0} 次；系统不会据此声称外部动作已执行。历时按日历时间计算，在办期间含暂停时间；记录完成不代表线下业务已执行。
        </p>
        {!!m.duration.unavailable_cases && (
          <p className="note-block section-gap" role="status">部分办理记录的时间不完整或先后不一致，暂不计入平均历时；仍可查看办理记录。请对照原记录核对时间依据，系统不会改写旧记录。</p>
        )}
      </section>
      <section className="panel section-gap">
        <h2>按模板版本查看</h2>
        {m.by_template.length ? m.by_template.map((item, index) => (
          <article className="record" key={index}>
            <div className="record-main">
              <p className="record-title">{item.template_name} · 第 {item.template_revision} 版</p>
              <p className="small muted">共 {item.case_count} 次办理 · 已结案 {item.completed} · 退回/重开 {item.return_events} 次 · 人工修正 {item.manual_corrections} 次 · 待处理反馈 {item.open_feedback} 条</p>
              <Incidents item={item} />
              <p className="small muted">结案平均历时：{hours(item.average_completed_calendar_hours, item.completed === 0 ? '暂无已结案数据' : '暂不可计算')} {averageNote(item)}</p>
            </div>
          </article>
        )) : <p className="muted">还没有办理记录；先启用模板并建立办理。</p>}
      </section>
      <section className="panel section-gap">
        <h2>逐条核对</h2>
        {m.case_insights.length ? m.case_insights.map((item) => (
          <article className="record" key={item.case_id}>
            <div className="record-main">
              <p className="record-title">{item.title}</p>
              <p className="small muted">{item.template_name} · 第 {item.template_revision} 版 · {CASE_STATES[item.status]} · 历时{hours(item.elapsed_calendar_hours)}</p>
              <p className="small muted">{item.exception_flags.length ? `需要核对：${item.exception_flags.join('、')} · ` : ''}退回/重开 {item.return_events} 次 · 人工修正 {item.manual_corrections} 次 · 待处理反馈 {item.open_feedback} 条</p>
              <Incidents item={item} />
            </div>
            <Action label="查看办理" action="case" value={item.case_id} />
          </article>
        )) : <p className="muted">还没有可复盘的办理记录。</p>}
      </section>
      <section className="panel section-gap">
        <h2>流程改版反馈</h2>
        <p className="small muted">反馈绑定提交时的模板版本；只有你确认并启用新版后，才能标记为已处理。在办事项不会被新版静默改动。</p>
        {m.feedback.length ? m.feedback.map((item) => {
          const d = item.data;
          return (
            <article className="record" key={item.id}>
              <div className="record-main">
                <p className="record-title">{d.template_name} · 第 {d.template_revision} 版 <span className="status">{FEEDBACK_STATES[d.status] || '待核对'}</span></p>
                <p>{d.note}</p>
                <p className="small muted">来源办理：{m.case_insights.find((row) => row.case_id === d.case_id)?.title || '请核对原记录'} · {recordDate(d.created_at)}{d.resolution_template_id ? ' · 已关联新版' : ''}</p>
              </div>
              <div className="actions">
                <Action label="查看来源办理" action="case" value={d.case_id} />
                {d.status === 'open' ? <Action label="处理反馈" action="feedback-manage" value={item.id} /> : <Action label="重新打开" action="feedback-reopen" value={item.id} />}
              </div>
            </article>
          );
        }) : <p className="muted">还没有流程反馈。打开一条办理记录即可提出建议。</p>}
      </section>
    </>
  );
}

export function WorkflowWorkspace(props: WorkflowWorkspaceProps) {
  const { domain, tab } = props;
  return (
    <>
      <Controls domain={domain} tab={tab} />
      {tab === 'review' ? <Review domain={domain} metrics={props.metrics} recordDate={props.recordDate} /> : (
        <>
          {tab === 'cases' ? <CaseList domain={domain} filter={props.filter} cases={props.cases} /> : (
            <TemplateList domain={domain} templates={props.templates} templateReviews={props.templateReviews} catalog={props.catalog} />
          )}
          <p className="small muted section-gap">{scopeHint(domain)}</p>
        </>
      )}
    </>
  );
}
