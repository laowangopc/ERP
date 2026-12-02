import { useCallback, useEffect, useRef, useState, type ReactElement } from 'react';
import {
  ApiError, perfAccess, perfCase, perfCases, perfCheckins, perfCycle, perfCycles, perfLookup, perfOriginalUrl, perfProfile, perfReports, perfReportUrl, perfWrite,
  uploadPerfOriginal,
  type PeopleProfile, type PerfBand, type PerfCaseDetail, type PerfCompetency, type PerfCycle, type PerfCycleFields, type PerfGoal, type PerfReview,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 绩效与发展 (replaces web/office_performance.js). */
export const STATES: Record<string, string> = {
  draft: '目标待完善', plan_pending: '目标待核准', tracking: '目标跟踪中', self_submitted: '已提交自评', manager_draft: '主管评价待完善', assessment_pending: '结果待独立核准',
  published: '结果已发布', acknowledged: '本人已知悉', disputed: '本人提出异议', closed: '本轮已结束', revision_pending: '更正待核准', cancel_pending: '取消待核准',
  cancelled: '已取消', active: '周期进行中', pending: '周期待核准', returned: '周期已退回', reopen_pending: '重开待核准',
};
export const NAMES: Record<string, string> = {
  edit: '修改周期', submit: '提交周期核准', approve: '核准周期', return: '退回周期', withdraw: '撤回周期', close: '结束本轮', request_reopen: '申请重开周期',
  approve_reopen: '核准重开', reject_reopen: '保留关闭', cancel: '取消草稿', plan_edit: '填写目标方案', plan_submit: '提交目标核准', plan_approve: '核准目标',
  plan_return: '退回目标', plan_withdraw: '撤回目标', checkin: '登记实际进度', select_progress: '采用历史进度', self_review: '本人提交自评', record_self: '凭签署依据代录自评',
  manager_edit: '填写主管评价', manager_submit: '提交结果核准', manager_return: '退回主管核对', manager_withdraw: '撤回主管评价', calibrate: '提出等级校准',
  clear_calibration: '取消本次校准', publish: '核准并发布结果', acknowledge: '本人确认知悉', record_ack: '凭签署依据登记知悉', dispute: '提出异议',
  request_revision: '申请更正', approve_revision: '核准更正', reject_revision: '保留原结果', reassign: '调整评价人', upload: '补充依据', cancel_case: '取消事项',
  request_cancel: '申请取消', approve_cancel: '核准取消', reject_cancel: '保留事项',
};
const CONFIRM = '已对照原目标和依据核对，保留原结果及历史';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const cycleState = (s: string) => (s === 'draft' ? '周期待完善' : STATES[s] ?? s);
type Files = PerfCaseDetail['originals'];
const usable = (files: Files, all: boolean) => files.filter((o): o is { id: string; filename: string; employee_visible?: boolean } => !('error' in o) && (all || Boolean(o.employee_visible)))
  .map((o) => ({ id: o.id, label: o.filename + (o.employee_visible ? ' · 本人可见' : ' · 管理依据') }));

function Select({ label, value, onChange, options, required = true }: {
  label: string; value: string; onChange: (v: string) => void; options: { id: string; label: string }[]; required?: boolean;
}) {
  return <label>{label}<select required={required} value={value} onChange={(e) => onChange(e.target.value)}>
    <option value="">请选择</option>{options.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}</select></label>;
}

/* ------------------------------------------------------------ cycles */
function CycleForm({ row, onCancel, onDone }: { row?: PerfCycle | null; onCancel: () => void; onDone: (id: string) => Promise<void> }) {
  const f = (row?.data.fields ?? {}) as Partial<PerfCycleFields>;
  const start = today().slice(0, 7) + '-01', end = today();
  const [v, setV] = useState({
    code: f.code ?? 'TEST-PERF-' + today().replaceAll('-', ''), name: f.name ?? '', starts_on: f.starts_on ?? start, ends_on: f.ends_on ?? end,
    goal_due: f.goal_due ?? start, self_due: f.self_due ?? end, manager_due: f.manager_due ?? end, kpi_weight: String(f.kpi_weight ?? 70),
    competency_weight: String(f.competency_weight ?? 30), achievement_cap: String(f.achievement_cap ?? 150), max_scale: String(f.max_scale ?? 5),
    include_self_review: f.include_self_review !== false,
  });
  const seq = useRef(0);
  const [competencies, setCompetencies] = useState<(PerfCompetency & { key: number })[]>(
    (f.competencies ?? [{ code: 'COLLAB', name: '协作与履职', weight: '100' }]).map((x) => ({ ...x, weight: String(x.weight), key: seq.current++ })));
  const [bands, setBands] = useState<(PerfBand & { key: number })[]>((f.bands ?? [{ grade: 'A', name: '优秀', minimum: '90' }, { grade: 'B', name: '良好', minimum: '75' },
    { grade: 'C', name: '达到要求', minimum: '60' }, { grade: 'D', name: '待改进', minimum: '0' }]).map((x) => ({ ...x, minimum: String(x.minimum), key: seq.current++ })));
  const created = useRef('');
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const submit = async (reason: string) => {
    const fields = { code: v.code, name: v.name, starts_on: v.starts_on, ends_on: v.ends_on, goal_due: v.goal_due, self_due: v.self_due, manager_due: v.manager_due,
      kpi_weight: Number(v.kpi_weight), competency_weight: Number(v.competency_weight), achievement_cap: Number(v.achievement_cap), max_scale: Number(v.max_scale),
      include_self_review: v.include_self_review, competencies: competencies.map(({ code, name, weight }) => ({ code, name, weight })),
      bands: bands.map(({ grade, name, minimum }) => ({ grade, name, minimum })) };
    created.current = (await perfWrite('/cycles' + (row ? `/${row.id}/actions/edit` : ''), row?.version ?? 0, reason, fields)).id;
  };
  const dates: [keyof typeof v, string][] = [['starts_on', '开始日期'], ['ends_on', '结束日期'], ['goal_due', '目标确认期限'], ['self_due', '自评期限'], ['manager_due', '主管评价期限']];
  const numbers: [keyof typeof v, string, string, string][] = [['kpi_weight', '目标组成权重（%）', '0', '100'], ['competency_weight', '能力组成权重（%）', '0', '100'],
    ['achievement_cap', '目标达成率上限（%）', '100', '200'], ['max_scale', '能力评分满分', '1', '10']];
  return (
    <WriteForm label="填写评价周期" confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={() => onDone(created.current)}>
      <label>周期编号<input required maxLength={40} readOnly={Boolean(row)} value={v.code} onChange={text('code')} /></label>
      <label>周期名称<input required maxLength={100} value={v.name} onChange={text('name')} /></label>
      {dates.map(([k, label]) => <label key={k}>{label}<input type="date" required value={v[k] as string} onChange={text(k)} /></label>)}
      {numbers.map(([k, label, min, max]) => <label key={k}>{label}<input type="number" required min={min} max={max} step="1" value={v[k] as string} onChange={text(k)} /></label>)}
      <label className="check-row business-form-wide"><input type="checkbox" checked={v.include_self_review} onChange={(e) => setV({ ...v, include_self_review: e.target.checked })} />发布前需要本轮自评（可凭签署依据代录）</label>
      {competencies.map((x) => <fieldset key={x.key} className="business-form-wide"><legend>能力项</legend>
        <label>能力项代码<input required maxLength={40} value={x.code} onChange={(e) => setCompetencies(competencies.map((y) => (y.key === x.key ? { ...y, code: e.target.value } : y)))} /></label>
        <label>能力项名称<input required maxLength={100} value={x.name} onChange={(e) => setCompetencies(competencies.map((y) => (y.key === x.key ? { ...y, name: e.target.value } : y)))} /></label>
        <label>能力项权重（%）<input type="number" required min="0.01" max="100" step="0.01" value={x.weight} onChange={(e) => setCompetencies(competencies.map((y) => (y.key === x.key ? { ...y, weight: e.target.value } : y)))} /></label>
        <button type="button" className="quiet" onClick={() => setCompetencies(competencies.filter((y) => y.key !== x.key))}>移除本项</button>
      </fieldset>)}
      <div className="business-form-wide"><button type="button" onClick={() => setCompetencies([...competencies, { code: '', name: '', weight: '', key: seq.current++ }])}>增加能力项</button></div>
      {bands.map((x) => <fieldset key={x.key} className="business-form-wide"><legend>等级</legend>
        <label>等级代码<input required maxLength={8} value={x.grade} onChange={(e) => setBands(bands.map((y) => (y.key === x.key ? { ...y, grade: e.target.value } : y)))} /></label>
        <label>等级名称<input required maxLength={60} value={x.name} onChange={(e) => setBands(bands.map((y) => (y.key === x.key ? { ...y, name: e.target.value } : y)))} /></label>
        <label>最低分<input type="number" required min="0" max="200" step="0.01" value={x.minimum} onChange={(e) => setBands(bands.map((y) => (y.key === x.key ? { ...y, minimum: e.target.value } : y)))} /></label>
        <button type="button" className="quiet" onClick={() => setBands(bands.filter((y) => y.key !== x.key))}>移除本项</button>
      </fieldset>)}
      <div className="business-form-wide"><button type="button" onClick={() => setBands([...bands, { grade: '', name: '', minimum: '', key: seq.current++ }])}>增加等级</button></div>
      <p className="muted business-form-wide">请按本次实际采用的制度确认组成与等级；目标或能力组成权重为零时，移除相应项目。</p>
    </WriteForm>
  );
}

function CycleDetail({ id, onCases, onChanged }: { id: string; onCases: (cycle: PerfCycle) => void; onChanged: () => Promise<void> }) {
  const [data, setData] = useState<{ record: PerfCycle; actions: string[] } | null>(null);
  const [action, setAction] = useState('');
  const [error, setError] = useState('');
  const load = useCallback(async () => { try { setData(await perfCycle(id)); setError(''); } catch (err) { setError(message(err)); } }, [id]);
  useEffect(() => { void load(); }, [load]);
  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取周期…</p>;
  const r = data.record, d = r.data, f = d.fields;
  const done = async () => { setAction(''); await load(); await onChanged(); };
  return (
    <section className="panel" aria-label={'评价周期 ' + f.name}>
      <header className="movement-detail-head"><h3>评价周期 · {f.name}</h3><span className="biz-state" data-state={d.status === 'active' ? 'posted' : 'pending'}>{cycleState(d.status)}</span></header>
      <p>{f.code} · {f.starts_on} 至 {f.ends_on}</p>
      <p className="muted">目标确认 {f.goal_due} · 自评 {f.self_due} · 主管评价 {f.manager_due}</p>
      <p className="muted">目标 {f.kpi_weight}%，能力 {f.competency_weight}%，达成率上限 {f.achievement_cap}%，能力满分 {f.max_scale}</p>
      {!action && <div className="actions">
        {data.actions.map((a) => <button key={a} type="button" className="secondary" onClick={() => setAction(a)}>{NAMES[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => onCases(r)}>查看本周期受评事项</button>
      </div>}
      {action === 'edit' && <CycleForm row={r} onCancel={() => setAction('')} onDone={done} />}
      {action && action !== 'edit' && <WriteForm label={NAMES[action] ?? '办理'} confirm={CONFIRM} onCancel={() => setAction('')} onDone={done}
        submit={(reason) => perfWrite(`/cycles/${r.id}/actions/${action}`, r.version, reason, {}).then(() => undefined)}>
        <p className="muted business-form-wide">{f.name} · {NAMES[action]}</p></WriteForm>}
      <table className="business-table"><thead><tr><th>能力项</th><th>权重</th></tr></thead><tbody>
        {f.competencies.map((x) => <tr key={x.code}><td>{x.name}</td><td>{x.weight}%</td></tr>)}</tbody></table>
      <table className="business-table"><thead><tr><th>等级</th><th>名称</th><th>最低分</th></tr></thead><tbody>
        {f.bands.map((x) => <tr key={x.grade}><td>{x.grade}</td><td>{x.name}</td><td className="business-number">{x.minimum}</td></tr>)}</tbody></table>
      <h4>周期处理历史</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>说明</th></tr></thead><tbody>
        {(d.history ?? []).map((x, i) => <tr key={i}><td>{x.at}</td><td>{NAMES[x.action] ?? '周期办理'}</td><td>{x.reason}</td></tr>)}</tbody></table>
    </section>
  );
}

/* ------------------------------------------------------------ cases */
function AssignmentForm({ cycleId, detail, onCancel, onDone }: { cycleId: string; detail?: PerfCaseDetail | null; onCancel: () => void; onDone: (id: string) => Promise<void> }) {
  const row = detail?.record;
  const [employees, setEmployees] = useState(row ? [{ id: row.data.employee_id, label: `${detail!.employee.data.code} · ${detail!.employee.data.name}` }] : []);
  const [assessors, setAssessors] = useState(row ? [{ id: row.data.manager_actor, label: row.data.assignment.manager.display_name },
    { id: row.data.final_actor, label: row.data.assignment.final.display_name }] : []);
  const [search, setSearch] = useState({ employee: '', assessor: '' });
  const [v, setV] = useState({ employee_id: row?.data.employee_id ?? '', manager_actor: row?.data.manager_actor ?? '', final_actor: row?.data.final_actor ?? '' });
  const created = useRef('');
  return (
    <WriteForm label="分配受评事项" confirm={CONFIRM} onCancel={onCancel} onDone={() => onDone(created.current)} submit={async (reason) => {
      created.current = (await perfWrite('/cases' + (row ? `/${row.id}/actions/reassign` : ''), row?.version ?? 0, reason, { cycle_id: row?.data.cycle_id ?? cycleId, ...v })).id;
    }}>
      {!row && <label>员工工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search.employee} onChange={(e) => setSearch({ ...search, employee: e.target.value })} />
        <button type="button" onClick={() => perfLookup('employees', search.employee).then((r) => setEmployees(r.items.map((x) => ({ id: x.id, label: `${x.data.code} · ${x.data.name}` })))).catch(() => setEmployees([]))}>查询员工</button></span></label>}
      <label>员工<select required disabled={Boolean(row)} value={v.employee_id} onChange={(e) => setV({ ...v, employee_id: e.target.value })}>
        <option value="">请选择</option>{employees.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
      <label>评价账号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search.assessor} onChange={(e) => setSearch({ ...search, assessor: e.target.value })} />
        <button type="button" onClick={() => perfLookup('assessors', search.assessor).then((r) => setAssessors(r.items.map((x) => ({ id: x.actor!, label: `${x.display_name} · ${x.actor}` })))).catch(() => setAssessors([]))}>查询绩效评价账号</button></span></label>
      <Select label="主管评价人" value={v.manager_actor} onChange={(x) => setV({ ...v, manager_actor: x })} options={assessors} />
      <Select label="最终核准人" value={v.final_actor} onChange={(x) => setV({ ...v, final_actor: x })} options={assessors} />
      <p className="muted business-form-wide">主管与最终核准人分别办理；受评人及事实准备人不能最终核准。账号权限在实际办理时重新核对。</p>
    </WriteForm>
  );
}

type GoalRow = PerfGoal & { excluded?: string };

function PlanForm({ detail, onCancel, onDone }: { detail: PerfCaseDetail; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, d = r.data, ends = detail.cycle.fields.ends_on;
  // Every goal ever in the plan, so a removed original goal can be restored.
  const archive: Record<string, PerfGoal> = {};
  for (const h of d.history) for (const g of h.previous.goals) archive[g.id] = g;
  for (const g of d.goals) archive[g.id] = g;
  const [rows, setRows] = useState<GoalRow[]>([
    ...d.goals.map((g) => ({ ...g, target: String(g.target), weight: String(g.weight), baseline: g.baseline == null ? '' : String(g.baseline) })),
    ...d.goal_exclusions.map((x) => ({ ...(archive[x.goal_id] ?? { id: x.goal_id, title: '原方案中的目标', unit: '', direction: 'higher', target: '', weight: '', due_on: ends }), excluded: x.reason })),
  ]);
  const set = (id: string, patch: Partial<GoalRow>) => setRows(rows.map((x) => (x.id === id ? { ...x, ...patch } : x)));
  const submit = async (reason: string) => {
    const goals = rows.filter((x) => x.excluded === undefined).map(({ id, title, description, unit, direction, target, weight, due_on, baseline }) =>
      ({ id, title, description: description ?? '', unit, direction, target: String(target), weight: String(weight), due_on, baseline: baseline === '' || baseline == null ? null : String(baseline) }));
    const exclusions = rows.filter((x) => x.excluded !== undefined).map((x) => ({ goal_id: x.id, reason: x.excluded! }));
    await perfWrite(`/cases/${r.id}/actions/plan_edit`, r.version, reason, { goals, exclusions });
  };
  return (
    <WriteForm label={NAMES.plan_edit} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {rows.map((g) => g.excluded !== undefined ? (
        <fieldset key={g.id} className="business-form-wide"><legend>移出的原目标</legend>
          <p>原目标“{archive[g.id]?.title ?? '原方案中的目标'}”保留，当前不计入。</p>
          <label>排除原因<input required maxLength={500} value={g.excluded} onChange={(e) => set(g.id, { excluded: e.target.value })} /></label>
          <button type="button" className="quiet" onClick={() => set(g.id, { excluded: undefined })}>恢复原目标</button>
        </fieldset>
      ) : (
        <fieldset key={g.id} className="business-form-wide"><legend>目标及计量依据</legend>
          <label>目标名称<input required maxLength={200} value={g.title} onChange={(e) => set(g.id, { title: e.target.value })} /></label>
          <label>目标说明<input maxLength={2000} value={g.description ?? ''} onChange={(e) => set(g.id, { description: e.target.value })} /></label>
          <label>计量单位<input required maxLength={32} value={g.unit} onChange={(e) => set(g.id, { unit: e.target.value })} /></label>
          <label>达成方向<select value={g.direction} onChange={(e) => set(g.id, { direction: e.target.value })}>
            <option value="higher">越高越好</option><option value="lower">越低越好</option><option value="exact">符合目标值</option></select></label>
          <label>目标值<input type="number" required min="0" step="0.0001" value={String(g.target)} onChange={(e) => set(g.id, { target: e.target.value })} /></label>
          <label>基线（递增目标选填）<input type="number" min="0" step="0.0001" value={String(g.baseline ?? '')} onChange={(e) => set(g.id, { baseline: e.target.value })} /></label>
          <label>本目标权重（%）<input type="number" required min="0.01" max="100" step="0.01" value={String(g.weight)} onChange={(e) => set(g.id, { weight: e.target.value })} /></label>
          <label>目标期限<input type="date" required value={g.due_on} onChange={(e) => set(g.id, { due_on: e.target.value })} /></label>
          <button type="button" className="quiet" onClick={() => (archive[g.id] ? set(g.id, { excluded: '' }) : setRows(rows.filter((x) => x.id !== g.id)))}>移出本轮目标</button>
        </fieldset>
      ))}
      <div className="business-form-wide"><button type="button" onClick={() => setRows([...rows, { id: crypto.randomUUID(), title: '', description: '', unit: '', direction: 'higher', target: '', baseline: '', weight: '', due_on: ends }])}>增加目标</button></div>
      <p className="muted business-form-wide">目标组成启用时，目标权重合计必须为百分之百；原目标移出须说明原因。</p>
    </WriteForm>
  );
}

function RatingForm({ detail, action, onCancel, onDone }: { detail: PerfCaseDetail; action: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, c = detail.cycle.fields;
  const old = action === 'manager_edit' ? r.data.manager_review?.input : r.data.self_review?.input;
  const [ratings, setRatings] = useState(c.competencies.map((x) => {
    const o = old?.ratings.find((y) => y.code === x.code);
    return { code: x.code, label: `${x.name} · 权重 ${x.weight}%`, score: String(o?.score ?? ''), comment: o?.comment ?? '' };
  }));
  const [v, setV] = useState({ strengths: old?.strengths ?? '', improvements: old?.improvements ?? '', development_plan: old?.development_plan ?? '', comment: old?.comment ?? '', signed_original_id: '' });
  const [picked, setPicked] = useState<string[]>(old?.original_ids ?? []);
  const files = usable(detail.originals, action === 'manager_edit');
  const submit = async (reason: string) => {
    await perfWrite(`/cases/${r.id}/actions/${action}`, r.version, reason, {
      ratings: ratings.map(({ code, score, comment }) => ({ code, score, comment })), strengths: v.strengths, improvements: v.improvements,
      development_plan: v.development_plan, comment: v.comment, original_ids: picked, ...(action === 'record_self' ? { signed_original_id: v.signed_original_id } : {}),
    });
  };
  const area = (k: 'strengths' | 'improvements' | 'development_plan' | 'comment', label: string) =>
    <label className="business-form-wide">{label}<textarea required minLength={2} maxLength={2000} value={v[k]} onChange={(e) => setV({ ...v, [k]: e.target.value })} /></label>;
  return (
    <WriteForm label={NAMES[action]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {ratings.map((x) => <fieldset key={x.code} className="business-form-wide"><legend>{x.label}</legend>
        <label>分数<input type="number" required min="0" max={c.max_scale} step="0.01" value={x.score} onChange={(e) => setRatings(ratings.map((y) => (y.code === x.code ? { ...y, score: e.target.value } : y)))} /></label>
        <label>该项评价依据<textarea required minLength={2} maxLength={1000} value={x.comment} onChange={(e) => setRatings(ratings.map((y) => (y.code === x.code ? { ...y, comment: e.target.value } : y)))} /></label>
      </fieldset>)}
      {area('strengths', '优势')}{area('improvements', '改进事项')}{area('development_plan', '发展计划')}{area('comment', '评价说明')}
      <fieldset className="business-form-wide"><legend>评价依据原件（按需选择）</legend>
        {files.length === 0 && <span className="muted">暂无可选原件。</span>}
        {files.map((o) => <label key={o.id} className="check-row"><input type="checkbox" checked={picked.includes(o.id)}
          onChange={(e) => setPicked(e.target.checked ? [...picked, o.id] : picked.filter((x) => x !== o.id))} />{o.label}</label>)}
      </fieldset>
      {action === 'record_self' && <Select label="员工签署的自评依据" value={v.signed_original_id} onChange={(x) => setV({ ...v, signed_original_id: x })} options={usable(detail.originals, false)} />}
    </WriteForm>
  );
}

function CaseAction({ detail, action, selection, onCancel, onDone }: {
  detail: PerfCaseDetail; action: string; selection?: { goal_id: string; checkin_id: string }; onCancel: () => void; onDone: (id?: string) => Promise<void>;
}) {
  const r = detail.record, c = detail.cycle.fields;
  const [v, setV] = useState({ goal_id: '', value: '', occurred_on: [today(), c.ends_on].sort()[0], original_id: '', reference: '', grade: '', explanation: '', comment: '', signed_original_id: '' });
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(true);
  if (action === 'plan_edit') return <PlanForm detail={detail} onCancel={onCancel} onDone={() => onDone()} />;
  if (action === 'reassign') return <AssignmentForm cycleId={r.data.cycle_id} detail={detail} onCancel={onCancel} onDone={(id) => onDone(id)} />;
  if (['self_review', 'record_self', 'manager_edit'].includes(action)) return <RatingForm detail={detail} action={action} onCancel={onCancel} onDone={() => onDone()} />;
  const set = (k: keyof typeof v) => (x: string) => setV({ ...v, [k]: x });
  const submit = async (reason: string) => {
    if (action === 'upload') {
      if (!file || file.size > 8 * 1024 * 1024) throw new ApiError('请选择不超过八兆的本绩效事项依据。', 0);
      await uploadPerfOriginal(r.id, file, r.version, reason, detail.mode === 'self' ? false : visible);
      return;
    }
    if (action === 'report') { await perfWrite(`/cases/${r.id}/reports`, r.version, reason, {}); return; }
    let fields: Record<string, unknown> = {};
    if (action === 'checkin') fields = { goal_id: v.goal_id, value: v.value, occurred_on: v.occurred_on, original_id: v.original_id, reference: v.reference };
    else if (action === 'select_progress') fields = selection ?? {};
    else if (action === 'calibrate') fields = { grade: v.grade, original_id: v.original_id, explanation: v.explanation };
    else if (['acknowledge', 'record_ack', 'dispute'].includes(action)) fields = { comment: v.comment, ...(action === 'record_ack' ? { signed_original_id: v.signed_original_id } : {}) };
    await perfWrite(`/cases/${r.id}/actions/${action}`, r.version, reason, fields);
  };
  const label = action === 'report' ? '保存绩效报告' : NAMES[action] ?? '办理';
  return (
    <WriteForm label={label} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={() => onDone()}>
      {action === 'checkin' && <>
        <Select label="当前目标" value={v.goal_id} onChange={set('goal_id')} options={r.data.goals.map((x) => ({ id: x.id, label: `${x.title} · ${x.unit}` }))} />
        <label>实际值<input type="number" required min="0" step="0.0001" value={v.value} onChange={(e) => set('value')(e.target.value)} /></label>
        <label>实际发生日期<input type="date" required value={v.occurred_on} onChange={(e) => set('occurred_on')(e.target.value)} /></label>
        <Select label="供本人核对的事实依据" value={v.original_id} onChange={set('original_id')} options={usable(detail.originals, false)} />
        <label>原件页码或事实定位<input required maxLength={200} value={v.reference} onChange={(e) => set('reference')(e.target.value)} /></label>
      </>}
      {action === 'select_progress' && <p className="muted business-form-wide">重新核对这条历史进度及当前目标单位；不改写原始记录。</p>}
      {action === 'calibrate' && <>
        <Select label="拟校准等级" value={v.grade} onChange={set('grade')} options={c.bands.map((x) => ({ id: x.grade, label: `${x.grade} · ${x.name}` }))} />
        <Select label="校准依据原件" value={v.original_id} onChange={set('original_id')} options={usable(detail.originals, true)} />
        <label className="business-form-wide">可向本人说明的校准依据<textarea required minLength={2} maxLength={1000} value={v.explanation} onChange={(e) => set('explanation')(e.target.value)} /></label>
      </>}
      {['acknowledge', 'record_ack', 'dispute'].includes(action) && <>
        <label className="business-form-wide">知悉意见或异议<textarea required minLength={2} maxLength={1000} value={v.comment} onChange={(e) => set('comment')(e.target.value)} /></label>
        {action === 'record_ack' && <Select label="员工签署的知悉依据" value={v.signed_original_id} onChange={set('signed_original_id')} options={usable(detail.originals, false)} />}
      </>}
      {action === 'upload' && <>
        <label>本绩效事项依据<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        {detail.mode === 'self' ? <p className="muted business-form-wide">本人上传的依据供本人及本事项负责人核对。</p>
          : <label className="check-row business-form-wide"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向受评本人提供本原件（实际进度和代录签署依据需要本人可见）</label>}
      </>}
      {action === 'report' && <p className="muted business-form-wide">保存当前可见范围的独立报告，原报告继续保留。</p>}
      {!['checkin', 'select_progress', 'calibrate', 'acknowledge', 'record_ack', 'dispute', 'upload', 'report'].includes(action) &&
        <p className="muted business-form-wide">{detail.employee.data.name} · {NAMES[action]}。原事实、已发布结果和历史报告继续保留。</p>}
    </WriteForm>
  );
}

function ReviewView({ title, value, detail }: { title: string; value?: PerfReview | null; detail: PerfCaseDetail }) {
  if (!value) return null;
  const names = Object.fromEntries(detail.cycle.fields.competencies.map((x) => [x.code, x.name]));
  return <>
    <h4>{title}</h4>
    <table className="business-table"><thead><tr><th>能力项</th><th>分数</th><th>评价依据</th></tr></thead><tbody>
      {value.ratings.map((x) => <tr key={x.code}><td>{names[x.code] ?? x.code}</td><td className="business-number">{x.score}</td><td>{x.comment}</td></tr>)}</tbody></table>
    <table className="business-table"><tbody>
      {[['优势', value.strengths], ['改进事项', value.improvements], ['发展计划', value.development_plan], ['评价说明', value.comment]].map(([k, v]) => <tr key={k}><td>{k}</td><td>{v}</td></tr>)}
    </tbody></table>
  </>;
}

function Paged<T>({ title, load, render, head }: { title: string; load: (before: string) => Promise<{ items: T[]; next?: string }>; render: (x: T) => ReactElement; head: string[] }) {
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<{ items: T[]; next?: string } | null>(null);
  useEffect(() => { load(cursor).then(setData).catch(() => setData({ items: [] })); }, [cursor, load]);
  return <>
    <h4>{title}</h4>
    {!data ? <p className="muted">正在读取…</p> : <>
      <table className="business-table"><thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead><tbody>
        {data.items.length === 0 && <tr><td colSpan={head.length}>暂无记录。</td></tr>}{data.items.map(render)}</tbody></table>
      <div className="actions">
        {data.next && <button type="button" onClick={() => setCursor(data.next!)}>更早的记录</button>}
        {cursor && <button type="button" onClick={() => setCursor('')}>返回最新</button>}
      </div>
    </>}
  </>;
}

function CaseDetail({ id, onOpen, onChanged, onLost }: { id: string; onOpen: (id: string) => void; onChanged: () => Promise<void>; onLost: (text: string) => void }) {
  const [detail, setDetail] = useState<PerfCaseDetail | null>(null);
  const [form, setForm] = useState<{ action: string; selection?: { goal_id: string; checkin_id: string } } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [stamp, setStamp] = useState(0);
  const load = useCallback(async () => { try { setDetail(await perfCase(id)); setError(''); setStamp((x) => x + 1); } catch (err) { setError(message(err)); } }, [id]);
  useEffect(() => { void load(); }, [load]);
  // The classic page re-checked access every 15 s and closed the case if the viewer's role or the case's people changed.
  const pinned = useRef<PerfCaseDetail | null>(null);
  const formRef = useRef(form);
  pinned.current = detail; formRef.current = form;
  useEffect(() => {
    const timer = window.setInterval(() => {
      const current = pinned.current;
      if (!current) return;
      perfAccess(id).then((a) => {
        const open = formRef.current?.action;
        const lost = open && open !== 'report' && !a.actions.includes(open);
        if (a.mode !== current.mode || lost || current.actions.some((x) => !a.actions.includes(x))) onLost('绩效岗位、负责人或员工关联已有变化，请重新打开当前可见的资料。');
      }).catch((err) => { if (err instanceof ApiError && [401, 403, 404].includes(err.status)) onLost('当前账号已不能查看本事项，请重新打开本人可见资料。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [id, onLost]);
  const checkins = useCallback((before: string) => perfCheckins(id, before), [id, stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  const reports = useCallback((before: string) => perfReports(id, before), [id, stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取绩效事项…</p>;
  const r = detail.record, d = r.data, c = detail.check, p = d.published;
  const done = async (next?: string) => {
    setForm(null); setNotice('本次绩效办理已保存，原事实和历史报告继续保留。'); await onChanged();
    if (next && next !== id) onOpen(next); else await load();
  };
  return (
    <section className="panel" aria-label={'绩效评价 ' + detail.employee.data.name}>
      <header className="movement-detail-head"><h3>绩效评价 · {detail.employee.data.name}</h3>
        <span className="biz-state" data-state={['published', 'acknowledged', 'closed'].includes(d.status) ? 'posted' : 'pending'}>{STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{detail.cycle.fields.name} · 第 {d.round} 轮</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!form && <div className="actions">
        {detail.actions.filter((a) => a !== 'select_progress').map((a) => <button key={a} type="button" className="secondary" onClick={() => { setNotice(''); setForm({ action: a }); }}>{NAMES[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => { setNotice(''); setForm({ action: 'report' }); }}>保存Excel与中文报告</button>
      </div>}
      {form && <CaseAction key={form.action + (form.selection?.checkin_id ?? '')} detail={detail} action={form.action} selection={form.selection} onCancel={() => setForm(null)} onDone={done} />}
      <h4>目标与实际进度</h4>
      <table className="business-table"><thead><tr><th>目标</th><th>权重</th><th>目标值与单位</th><th>已采用实际值</th><th>达成率</th><th>依据</th></tr></thead><tbody>
        {(c.basis?.goals ?? []).map((x) => <tr key={x.goal.id}><td>{x.goal.title}</td><td>{x.goal.weight}%</td><td>{x.goal.target} {x.goal.unit}</td>
          <td className="business-number">{x.observation?.value ?? '尚未核对'}</td><td>{x.achievement === null ? '尚未评分' : x.achievement + '%'}</td>
          <td>{x.observation && <a href={perfOriginalUrl(r.id, x.observation.original_id)}>实际依据</a>}</td></tr>)}
      </tbody></table>
      <p className="muted">{c.kpi ? `当前已评 ${c.kpi.scored_goals} 项，未评 ${c.kpi.unscored_goals} 项；未填写不当作零分。` : '目标或实际依据待核对。'}</p>
      {(c.problems ?? []).length > 0 && <ul className="note-block">{c.problems!.map((x, i) => <li key={i}>{x}</li>)}</ul>}
      {p ? <>
        <h4>保留的发布结果</h4>
        <p>原核准版本 {p.version} · 总分 {p.score.overall} · 计算等级 {p.score.raw_grade} · 发布等级 {p.final_grade}</p>
        <p className="muted">{c.published_ready ? '当前发布依据一致。' : '当前处于更正、异议或待重核阶段，原发布结果继续保留。'}</p>
      </> : <p className="muted">本轮尚未发布最终结果。</p>}
      <ReviewView title={c.self_review_current ? '本人自评（对应当前目标与进度）' : '保留的原自评（当前依据需另核）'} value={d.self_review?.input} detail={detail} />
      <ReviewView title={detail.mode === 'management' ? '当前主管评价' : '已发布主管评价'} value={detail.mode === 'management' ? d.manager_review?.input : p?.manager_input} detail={detail} />
      <h4>本事项依据</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传依据。</li>}
        {detail.originals.map((o, i) => <li key={i}>{'error' in o ? o.error : <><a href={perfOriginalUrl(r.id, o.id)}>{o.filename}</a><span> · {o.employee_visible ? '本人可见' : '管理依据'}</span></>}</li>)}
      </ul>
      <Paged title="原始进度与采用记录" load={checkins} head={['登记日期', '原目标与单位', '实际值', '原件定位', '处理']} render={(x) => (
        <tr key={x.id}><td>{x.occurred_on}</td><td>{x.goal.title} · {x.goal.unit}</td><td className="business-number">{x.value}</td><td>{x.reference}</td>
          <td><a href={perfOriginalUrl(r.id, x.original_id)}>原件</a>
            {!form && detail.actions.includes('select_progress') && <> <button type="button" className="quiet" onClick={() => setForm({ action: 'select_progress', selection: { goal_id: x.goal_id, checkin_id: x.id } })}>采用这条事实</button></>}</td></tr>
      )} />
      <h4>修改、发布与更正历史</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th><th>修改前</th></tr></thead><tbody>
        {d.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{NAMES[x.action] ?? '补充本事项依据'}</td><td>{x.actor?.display_name ?? '绩效办理'}</td><td>{x.reason ?? ''}</td>
          <td><details><summary>查看原记录</summary><p>原版本 {x.previous_version} · {STATES[x.previous.status] ?? x.previous.status} · 第 {x.previous.round} 轮；目标 {x.previous.goals.length} 项；原发布等级 {x.previous.published?.final_grade ?? '尚未发布'}</p></details></td></tr>)}
      </tbody></table>
      <Paged title="保留的历史报告" load={reports} head={['保存时间', '原事项版本', '查看范围', '下载']} render={(x) => (
        <tr key={x.id}><td>{x.at}</td><td className="business-number">{x.source_version}</td><td>{x.audience === 'self' ? '本人资料' : '负责的绩效资料'}</td>
          <td><a href={perfReportUrl(r.id, x.id, 'xlsx')}>Excel</a> · <a href={perfReportUrl(r.id, x.id, 'html')}>中文报告</a></td></tr>
      )} />
    </section>
  );
}

/* ------------------------------------------------------------ page */
export function PeoplePerformance({ openId }: { profile?: PeopleProfile; openId?: string }) {
  const [profile, setProfile] = useState<PeopleProfile | null>(null);
  const [view, setView] = useState<'cases' | 'cycles'>('cases');
  const [cycle, setCycle] = useState<PerfCycle | null>(null);
  const [q, setQ] = useState('');
  const [draft, setDraft] = useState('');
  const [cases, setCases] = useState<Awaited<ReturnType<typeof perfCases>>['items'] | null>(null);
  const [cycles, setCycles] = useState<PerfCycle[] | null>(null);
  const [selected, setSelected] = useState<{ kind: 'case' | 'cycle'; id: string } | null>(openId ? { kind: 'case', id: openId } : null);
  const [creating, setCreating] = useState<'' | 'cycle' | 'case'>('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => { perfProfile().then(setProfile).catch((err) => setError(message(err))); }, []);
  const load = useCallback(async () => {
    try {
      if (view === 'cycles') setCycles((await perfCycles(q)).items); else setCases((await perfCases(q, cycle?.id ?? '')).items);
      setError('');
    } catch (err) { setError(message(err)); }
  }, [view, q, cycle]);
  useEffect(() => { void load(); }, [load]);
  const lost = useCallback((text: string) => { setSelected(null); setCreating(''); setNotice(text); }, []);
  const go = (next: 'cases' | 'cycles', keepCycle = false) => { setView(next); setQ(''); setDraft(''); setSelected(null); setCreating(''); if (!keepCycle) setCycle(null); };
  return (
    <div className="movement-page people-performance">
      <nav className="business-tabs" aria-label="绩效评价">
        <button type="button" aria-pressed={view === 'cases'} onClick={() => go('cases')}>本人及负责的事项</button>
        <button type="button" aria-pressed={view === 'cycles'} onClick={() => go('cycles')}>评价周期</button>
      </nav>
      <form className="business-search conduct-search" aria-label="查询绩效" onSubmit={(e) => { e.preventDefault(); setQ(draft.trim()); }}>
        <input aria-label={view === 'cycles' ? '周期编号或名称' : '员工工号或姓名'} placeholder={view === 'cycles' ? '周期编号或名称' : '员工工号或姓名'} maxLength={160} value={draft} onChange={(e) => setDraft(e.target.value)} />
        <button type="submit">查询</button>
        {profile?.operator && !creating && view === 'cycles' && <button type="button" className="primary" onClick={() => { setSelected(null); setCreating('cycle'); }}>新建评价周期</button>}
        {profile?.operator && !creating && view === 'cases' && cycle?.data.status === 'active' && <button type="button" className="primary" onClick={() => { setSelected(null); setCreating('case'); }}>分配本周期受评事项</button>}
      </form>
      {cycle && view === 'cases' && <p>当前周期：{cycle.data.fields.name} <button type="button" className="quiet" onClick={() => setCycle(null)}>查看全部可见周期</button></p>}
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {creating === 'cycle' && <CycleForm onCancel={() => setCreating('')} onDone={async (id) => { setCreating(''); await load(); if (id) setSelected({ kind: 'cycle', id }); }} />}
      {creating === 'case' && cycle && <AssignmentForm cycleId={cycle.id} onCancel={() => setCreating('')} onDone={async (id) => { setCreating(''); await load(); if (id) setSelected({ kind: 'case', id }); }} />}
      {view === 'cycles' && cycles && <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>编号与周期</th><th>评价期间</th><th>组成</th><th>状态</th></tr></thead>
        <tbody>
          {cycles.length === 0 && <tr><td colSpan={4}>没有评价周期。</td></tr>}
          {cycles.map((r) => <tr key={r.id} aria-selected={selected?.id === r.id}>
            <td><button type="button" className="link" onClick={() => setSelected({ kind: 'cycle', id: r.id })}>{r.data.fields.code} · {r.data.fields.name}</button></td>
            <td>{r.data.fields.starts_on} 至 {r.data.fields.ends_on}</td><td>目标 {r.data.fields.kpi_weight}% · 能力 {r.data.fields.competency_weight}%</td><td>{cycleState(r.data.status)}</td>
          </tr>)}
        </tbody>
      </table></div>}
      {view === 'cases' && cases && <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>员工</th><th>周期</th><th>当前阶段</th><th>更正轮次</th><th>保留的发布等级</th></tr></thead>
        <tbody>
          {cases.length === 0 && <tr><td colSpan={5}>没有可见的绩效事项。</td></tr>}
          {cases.map((r) => <tr key={r.id} aria-selected={selected?.id === r.id}>
            <td><button type="button" className="link" onClick={() => setSelected({ kind: 'case', id: r.id })}>{r.employee.data.code} · {r.employee.data.name}</button></td>
            <td>{r.cycle_name}</td><td>{STATES[r.data.status] ?? r.data.status}</td><td className="business-number">{r.data.round}</td><td>{r.published_grade || '尚未发布'}</td>
          </tr>)}
        </tbody>
      </table></div>}
      {selected?.kind === 'cycle' && <CycleDetail key={selected.id} id={selected.id} onChanged={load} onCases={(c) => { setCycle(c); go('cases', true); }} />}
      {selected?.kind === 'case' && <CaseDetail key={selected.id} id={selected.id} onOpen={(id) => setSelected({ kind: 'case', id })} onChanged={load} onLost={lost} />}
    </div>
  );
}
