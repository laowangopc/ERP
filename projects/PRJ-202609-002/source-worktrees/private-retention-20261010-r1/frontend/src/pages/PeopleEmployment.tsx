import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, employmentOriginalUrl, employmentReportUrl, employmentReports, employmentWrite, getEmployment, uploadEmploymentOriginal,
  type CatalogRequirement, type EmploymentCorrection, type EmploymentDetail as Detail, type EmploymentStage, type MaterialContext, type Placement,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 员工办理：入职、试用期、任职变更与更正、材料清单、离职 (replaces web/office_employment.js). */
export const PHASES: Record<EmploymentStage, string> = { onboarding: '入职办理', record: '在职资料', probation: '试用期', assignment: '任职变更', offboarding: '离职交接' };
const STATES: Record<string, string> = {
  onboarding: '入职办理', active: '在职', offboarding: '离职交接', departed: '已离职', scheduled: '待生效', blocked: '需重新核对', applied: '已生效', cancelled: '已取消',
  prepared: '待核对', used: '已用于任职计划',
};
export const ACTIONS: Record<string, string> = {
  recruitment_handoff: '招聘转入职', plan_effect: '核准计划到期核对', task: '核对办理清单', activate: '确认入职', depart: '发起离职交接', finish: '确认离职完成',
  probation: '登记试用期决定', assignment: '登记任职决定', 'assignment-correction': '更正任职记录', 'assignment-cancel': '撤销未生效任职计划', catalog: '保存材料清单',
  material: '核对员工材料', 'prepare-context': '准备目标岗位材料', 'cancel-context': '取消目标材料准备', upload: '上传员工原件', report: '保存 Excel 与中文报告',
};
const KINDS: Record<string, string> = { 'probation.confirm': '确认转正', 'probation.extend': '延长试用期', assignment: '任职变更', 'assignment.correction': '任职更正' };
const MATERIAL_STATES: Record<string, string> = {
  missing: '待补充', not_applicable: '当前不适用', facts_changed: '任职资料变化，需重核', waived: '已批准不需补收', applicability_unknown: '适用条件待核对',
  accepted: '已核对原件', original_unavailable: '原件待重新核对',
};
const MATERIAL_ACTIONS: Record<string, string> = { accept: '核对已补材料', followup: '安排补收', reopen: '重新核对', waive: '批准不需补收' };
const CHECKS: Record<string, string> = {
  materials: '员工材料', labor: '劳动合同', assets: '物品归还', accounts: '办公账号', 'workbench-account': '工作台账号关联', expenses: '员工报销', settlement: '员工结算',
};
const FACTS: Record<string, string> = {
  status: '员工状态', role: '岗位', department: '部门', location: '地点', start: '入职日期', probation_end: '试用期结束', probation_status: '试用期状态', end: '离职日期',
  confirmed_on: '转正日期', tasks: '办理清单', name: '姓名', code: '工号',
};
const CONFIRM = '我已核对本次员工、原件和办理依据';
const SAVED = '员工办理已保存，原档案、修改和处理记录继续保留。';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const place = (x?: Partial<Placement>) => [x?.role, x?.department, x?.location].filter(Boolean).join(' · ');
export function factValue(v: unknown, k: string): string {
  if (v === null || v === undefined) return '尚未登记';
  if (k === 'tasks') return Object.entries(v as Record<string, boolean>).map(([n, done]) => n + '：' + (done ? '已核对' : '待核对')).join('；');
  if (k === 'status') return STATES[String(v)] ?? '待核对';
  if (k === 'probation_status') return ({ pending: '待核对', confirmed: '已转正' } as Record<string, string>)[String(v)] ?? '待核对';
  return String(v);
}
const files = (d: Detail) => d.originals.filter((x): x is { id: string; filename: string } => !('error' in x));

/** The approval originals an employment decision rests on. */
function Evidence({ detail, value, onChange }: { detail: Detail; value: string[]; onChange: (ids: string[]) => void }) {
  return (
    <fieldset className="business-form-wide" aria-label="本员工的批准依据原件"><legend>本员工的批准依据原件</legend>
      {files(detail).length === 0 && <p className="muted">尚无员工原件，请先上传实际批准依据。</p>}
      {files(detail).map((x) => <label key={x.id} className="check-row"><input type="checkbox" checked={value.includes(x.id)}
        onChange={(e) => onChange(e.target.checked ? [...value, x.id] : value.filter((y) => y !== x.id))} />{x.filename}</label>)}
    </fieldset>
  );
}
const requireEvidence = (ids: string[]) => { if (!ids.length) throw new ApiError('请先上传并选择本员工的实际批准依据原件。', 0); return ids; };

function Target({ v, set }: { v: Placement; set: (k: keyof Placement) => (e: { target: { value: string } }) => void }) {
  return <>
    <label>目标岗位<input required maxLength={60} value={v.role} onChange={set('role')} /></label>
    <label>目标部门<input maxLength={60} value={v.department ?? ''} onChange={set('department')} /></label>
    <label>目标地点<input maxLength={120} value={v.location ?? ''} onChange={set('location')} /></label>
  </>;
}

/** 登记任职决定 / 更正任职记录 / 准备目标岗位材料. */
function AssignmentForm({ detail, action, correction, onCancel, onDone }: {
  detail: Detail; action: 'assignment' | 'assignment-correction' | 'prepare-context'; correction?: EmploymentCorrection; onCancel: () => void; onDone: () => Promise<void>;
}) {
  const d = detail.employee.data;
  const contexts: MaterialContext[] = action === 'prepare-context' ? [] : Object.values(d.assignment_material_contexts ?? {}).filter((x) => x.status === 'prepared'
    && (correction ? x.correction_event_id === correction.id && x.expected_event_id === correction.expected_event_id : !x.correction_event_id));
  const after = correction?.after ?? (action === 'prepare-context' ? { role: '' } : d);
  const [v, setV] = useState({
    role: after.role ?? '', department: after.department ?? '', location: after.location ?? '', effective_on: correction?.effective_on ?? today(), approval_reference: '',
    material_context_id: '', correction_event_id: '',
  });
  const [ids, setIds] = useState<string[]>([]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  // Picking a prepared target (or the decision to correct) fills in what it already recorded.
  const pickContext = (id: string) => {
    const x = contexts.find((c) => c.id === id);
    if (!x) { setV({ ...v, material_context_id: id }); return; }
    setV({ ...v, material_context_id: id, role: x.after.role, department: x.after.department ?? '', location: x.after.location ?? '', effective_on: x.effective_on, approval_reference: x.approval_reference });
    setIds(x.evidence_ids.filter((e) => files(detail).some((f) => f.id === e)));
  };
  const pickCorrection = (id: string) => {
    const x = (detail.corrections ?? []).find((c) => c.id === id);
    setV(x ? { ...v, correction_event_id: id, role: x.after.role, department: x.after.department ?? '', location: x.after.location ?? '', effective_on: x.effective_on } : { ...v, correction_event_id: id });
  };
  const submit = async (reason: string) => {
    const fields: Record<string, unknown> = { effective_on: v.effective_on, approval_reference: v.approval_reference, evidence_ids: requireEvidence(ids), role: v.role, department: v.department, location: v.location };
    if (action === 'prepare-context') {
      const original = (detail.corrections ?? []).find((x) => x.id === v.correction_event_id);
      if (original) Object.assign(fields, { correction_event_id: original.id, expected_event_id: original.expected_event_id, scope: original.scope });
    } else {
      fields.material_context_id = v.material_context_id || null;
      if (correction) Object.assign(fields, { event_id: correction.id, expected_event_id: correction.expected_event_id, scope: correction.scope });
    }
    await employmentWrite(detail.employee.id, '/actions/' + action, detail.employee.version, reason, fields);
  };
  return (
    <WriteForm label={ACTIONS[action]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {correction && <p className="business-form-wide">更正{correction.scope === 'current' ? '当前任职' : '历史任职'}，保留原决定和历次更正。</p>}
      {action === 'prepare-context' ? <label>需要更正的原任职决定<select value={v.correction_event_id} onChange={(e) => pickCorrection(e.target.value)}><option value="">请选择</option>
        {(detail.corrections ?? []).map((x) => <option key={x.id} value={x.id}>{x.effective_on} · {x.after.role} · {x.scope === 'current' ? '当前任职' : '历史任职'}</option>)}</select></label>
        : <label>已准备的目标材料<select value={v.material_context_id} onChange={(e) => pickContext(e.target.value)}><option value="">请选择</option>
          {contexts.map((x) => <option key={x.id} value={x.id}>{x.after.role} · {x.effective_on}</option>)}</select></label>}
      <Target v={v} set={set} />
      <label>{action === 'prepare-context' ? '计划或更正生效日期' : '生效日期'}<input type="date" required value={v.effective_on} onChange={set('effective_on')} /></label>
      <label>{action === 'prepare-context' ? '已核准决定编号' : '已核准的决定或批准依据编号'}<input required maxLength={300} value={v.approval_reference} onChange={set('approval_reference')} /></label>
      <Evidence detail={detail} value={ids} onChange={setIds} />
    </WriteForm>
  );
}

function ProbationForm({ detail, onCancel, onDone }: { detail: Detail; onCancel: () => void; onDone: () => Promise<void> }) {
  const [v, setV] = useState({ decision: 'confirm', effective_on: today(), evaluation: '', new_end: detail.employee.data.probation_end ?? '', compliance_reference: '', approval_reference: '' });
  const [ids, setIds] = useState<string[]>([]);
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const extend = v.decision === 'extend';
  return (
    <WriteForm label={ACTIONS.probation} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      await employmentWrite(detail.employee.id, '/actions/probation', detail.employee.version, reason, {
        effective_on: v.effective_on, approval_reference: v.approval_reference, evidence_ids: requireEvidence(ids), decision: v.decision, evaluation: v.evaluation,
        new_end: extend ? v.new_end : null, compliance_reference: extend ? v.compliance_reference : '',
      });
    }}>
      <label>已核准的试用期决定<select required value={v.decision} onChange={set('decision')}><option value="confirm">确认转正</option><option value="extend">延长试用期</option></select></label>
      <label>决定生效日期<input type="date" required value={v.effective_on} onChange={set('effective_on')} /></label>
      <label className="business-form-wide">试用期评价（仅人事办理可见）<textarea required minLength={2} maxLength={2000} value={v.evaluation} onChange={set('evaluation')} /></label>
      {extend && <>
        <label>新试用期结束日期<input type="date" required value={v.new_end} onChange={set('new_end')} /></label>
        <label>专业复核依据<input required maxLength={300} value={v.compliance_reference} onChange={set('compliance_reference')} /></label>
      </>}
      <label>已核准决定编号<input required maxLength={300} value={v.approval_reference} onChange={set('approval_reference')} /></label>
      <Evidence detail={detail} value={ids} onChange={setIds} />
    </WriteForm>
  );
}

type Row = CatalogRequirement & { when: Partial<Record<'role' | 'department' | 'location', string>> };
const newRow = (): Row => ({ key: 'm_' + crypto.randomUUID().replaceAll('-', '').slice(0, 16), label: '', required: true, stages: ['onboarding'], when: {} });

/** 保存材料清单: what each stage needs, and when it applies. */
function CatalogForm({ detail, onCancel, onDone }: { detail: Detail; onCancel: () => void; onDone: () => Promise<void> }) {
  const catalog = detail.employee.data.material_catalog;
  const [rows, setRows] = useState<Row[]>((catalog?.requirements ?? []).map((x) => ({ ...x, when: { ...(x.when ?? {}) } })));
  const [approval, setApproval] = useState(catalog?.approval_reference ?? '');
  const [allowEmpty, setAllowEmpty] = useState(false);
  const [emptyReason, setEmptyReason] = useState('');
  const edit = (i: number, patch: Partial<Row>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <WriteForm label={ACTIONS.catalog} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      if (rows.length > 40) throw new ApiError('材料较多，请按实际阶段核对并控制在四十项以内。', 0);
      if (!rows.length && (!allowEmpty || emptyReason.trim().length < 10)) throw new ApiError('请添加实际需要的材料；已核准无需另收时，请勾选并填写完整批准说明。', 0);
      const requirements = rows.map((r) => ({ key: r.key, label: r.label, required: r.required, stages: r.stages,
        when: Object.fromEntries((['role', 'department', 'location'] as const).filter((n) => (r.when[n] ?? '').trim()).map((n) => [n, r.when[n]!.trim()])) }));
      await employmentWrite(detail.employee.id, '/actions/catalog', detail.employee.version, reason, { requirements, approval_reference: approval, empty_reason: rows.length ? '' : emptyReason });
    }}>
      <label>材料清单批准依据<input required maxLength={300} value={approval} onChange={(e) => setApproval(e.target.value)} /></label>
      <p className="muted business-form-wide">按实际制度维护材料及阶段；适用条件留空时适用于所有岗位，填写多个条件时须同时满足。</p>
      <div className="business-table-wrap business-form-wide"><table className="business-table"><thead><tr><th>材料</th><th>要求</th><th>适用阶段</th><th>适用条件</th><th>办理</th></tr></thead><tbody>
        {rows.map((r, i) => <tr key={r.key} aria-label={'材料 ' + (i + 1)}>
          <td><label>材料名称<input required maxLength={80} value={r.label} onChange={(e) => edit(i, { label: e.target.value })} /></label></td>
          <td><label className="check-row"><input type="checkbox" checked={r.required} onChange={(e) => edit(i, { required: e.target.checked })} />必需</label></td>
          <td>{(Object.entries(PHASES) as [EmploymentStage, string][]).map(([p, l]) => <label key={p} className="check-row"><input type="checkbox" checked={r.stages.includes(p)}
            onChange={(e) => edit(i, { stages: e.target.checked ? [...r.stages, p] : r.stages.filter((s) => s !== p) })} />{l}</label>)}</td>
          <td>{([['role', '适用岗位'], ['department', '适用部门'], ['location', '适用地点']] as const).map(([n, l]) => <label key={n}>{l}<input maxLength={120} value={r.when[n] ?? ''}
            onChange={(e) => edit(i, { when: { ...r.when, [n]: e.target.value } })} /></label>)}</td>
          <td><button type="button" className="link" onClick={() => setRows(rows.filter((_, j) => j !== i))}>移除此项</button></td>
        </tr>)}</tbody></table></div>
      <div className="business-form-wide"><button type="button" onClick={() => setRows([...rows, newRow()])}>添加材料</button></div>
      <label className="check-row business-form-wide"><input type="checkbox" checked={allowEmpty} onChange={(e) => setAllowEmpty(e.target.checked)} />已核准各阶段均不另行补收材料</label>
      <label className="business-form-wide">不另补收材料的批准说明<textarea maxLength={1000} value={emptyReason} onChange={(e) => setEmptyReason(e.target.value)} /></label>
    </WriteForm>
  );
}

function MaterialForm({ detail, item, action, onCancel, onDone }: {
  detail: Detail; item: { key: string; label: string }; action: string; onCancel: () => void; onDone: () => Promise<void>;
}) {
  const [v, setV] = useState({ original_id: '', approval_reference: '', responsible: '', due: today() });
  const set = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  return (
    <WriteForm label={ACTIONS.material} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      const fields: Record<string, unknown> = { material_key: item.key, action, context_id: detail.context_id || null, original_id: action === 'accept' ? v.original_id : null };
      if (action === 'waive') fields.approval_reference = v.approval_reference;
      if (action === 'followup') Object.assign(fields, { responsible: v.responsible, due: v.due });
      await employmentWrite(detail.employee.id, '/actions/material', detail.employee.version, reason, fields);
    }}>
      <p className="business-form-wide">{item.label} · {MATERIAL_ACTIONS[action]}</p>
      {action === 'accept' && <label>已补交的本员工原件<select required value={v.original_id} onChange={set('original_id')}><option value="">请选择</option>
        {files(detail).map((x) => <option key={x.id} value={x.id}>{x.filename}</option>)}</select></label>}
      {action === 'waive' && <label>批准不需补收的依据<input required maxLength={300} value={v.approval_reference} onChange={set('approval_reference')} /></label>}
      {action === 'followup' && <>
        <label>补收负责人<input required maxLength={80} value={v.responsible} onChange={set('responsible')} /></label>
        <label>约定补收日期<input type="date" required value={v.due} onChange={set('due')} /></label>
      </>}
      {action === 'reopen' && <p className="muted business-form-wide">保留原核对结果和历史，重新检查本项材料。</p>}
    </WriteForm>
  );
}

type Form =
  | { kind: 'simple'; action: string; fields?: Record<string, unknown>; text?: string }
  | { kind: 'assignment'; action: 'assignment' | 'assignment-correction' | 'prepare-context'; correction?: EmploymentCorrection }
  | { kind: 'probation' } | { kind: 'catalog' } | { kind: 'upload' }
  | { kind: 'material'; item: { key: string; label: string }; action: string };

export function EmploymentDetail({ id, onChanged, openRecruitment }: { id: string; onChanged?: () => Promise<void>; openRecruitment?: (id: string) => void }) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [view, setView] = useState<{ stage: string; context: string }>({ stage: '', context: '' });
  const [draft, setDraft] = useState(view);
  const [reports, setReports] = useState<Awaited<ReturnType<typeof employmentReports>> | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const request = useRef(0);
  const load = useCallback(async (stage = view.stage, context = view.context) => {
    const n = ++request.current;
    try {
      const d = await getEmployment(id, stage, context);
      if (n !== request.current) return;
      setDetail(d); setError(''); setDraft({ stage: d.stage ?? '', context: d.context_id ?? '' });
      employmentReports(id).then((r) => { if (n === request.current) setReports(r); }).catch(() => setReports({ items: [] }));
    } catch (err) { if (n === request.current) setError(message(err)); }
  }, [id, view]);
  useEffect(() => { void load(); }, [load]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取员工办理…</p>;
  const r = detail.employee, d = r.data, can = (a: string) => detail.actions.includes(a);
  const done = (stage?: string) => async () => {
    setForm(null); setNotice(SAVED); await onChanged?.();
    if (stage !== undefined && stage !== view.stage) setView({ stage, context: '' }); else await load();
  };
  const contexts = Object.values(d.assignment_material_contexts ?? {});
  const close = () => setForm(null);
  const simple = (action: string, text: string, fields?: Record<string, unknown>) => { setNotice(''); setForm({ kind: 'simple', action, text, fields }); };
  return (
    <section className="panel" aria-label={'员工办理 ' + d.name}>
      <header className="movement-detail-head"><h3>员工办理 · {d.name}</h3><span className="biz-state" data-state={d.status === 'active' ? 'posted' : d.status === 'departed' ? 'cancelled' : 'pending'}>{STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{d.code} · {d.name}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!form && <div className="actions">
        {detail.actions.filter((x) => ['activate', 'depart', 'finish', 'probation', 'assignment', 'upload'].includes(x)).map((a) => <button key={a} type="button"
          className={a === 'activate' || a === 'finish' ? 'primary' : 'secondary'} onClick={() => {
            setNotice('');
            if (a === 'upload') setForm({ kind: 'upload' });
            else if (a === 'probation') setForm({ kind: 'probation' });
            else if (a === 'assignment') setForm({ kind: 'assignment', action: 'assignment' });
            else if (a === 'activate') simple(a, '请核对实际入职日期、材料、合同情况和已完成清单。由其他审批人确认入职结果。');
            else if (a === 'finish') simple(a, '请核对实际离职日期、工作交接、物品归还、账号关闭、报销及员工结算，再确认完成。');
            else simple(a, '开始离职交接后，仍需核对合同、工作交接、物品、账号及财务事项。', { end: today() });
          }}>{ACTIONS[a]}</button>)}
        <button type="button" className="quiet" onClick={() => simple('report', '按当前可查看的员工进度与资料保存新报告，旧报告继续保留。')}>{ACTIONS.report}</button>
        <button type="button" className="quiet" data-office-private-open="" data-domain="employee" data-id={r.id}>核对私密资料</button>
      </div>}
      {form?.kind === 'simple' && <SimpleForm detail={detail} form={form} onCancel={close} onDone={done()} />}
      {form?.kind === 'assignment' && <AssignmentForm detail={detail} action={form.action} correction={form.correction} onCancel={close} onDone={done('assignment')} />}
      {form?.kind === 'probation' && <ProbationForm detail={detail} onCancel={close} onDone={done()} />}
      {form?.kind === 'catalog' && <CatalogForm detail={detail} onCancel={close} onDone={done()} />}
      {form?.kind === 'material' && <MaterialForm detail={detail} item={form.item} action={form.action} onCancel={close} onDone={done()} />}
      {form?.kind === 'upload' && <WriteForm label={ACTIONS.upload} confirm={CONFIRM} onCancel={close} onDone={done()} submit={async (reason) => {
        if (!file) throw new ApiError('请选择员工原件。', 0);
        await uploadEmploymentOriginal(r.id, file, r.version, reason, detail.staff && visible);
      }}>
        <label>员工原件<input type="file" accept=".pdf,.png,.jpg,.jpeg,.docx,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        {detail.staff ? <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向员工本人提供此原件</label>
          : <p className="muted business-form-wide">本人上传的原件供本人及人事经办核对。</p>}
      </WriteForm>}
      <table className="business-table"><thead><tr><th>岗位</th><th>部门</th><th>地点</th><th>入职日期</th><th>试用期结束</th><th>离职日期</th></tr></thead>
        <tbody><tr><td>{d.role ?? '—'}</td><td>{d.department || '—'}</td><td>{d.location || '—'}</td><td>{d.start ?? '—'}</td><td>{d.probation_end ?? '—'}</td><td>{d.end ?? '—'}</td></tr></tbody></table>
      {detail.recruitment_source ? <p>原招聘与录用：{openRecruitment ? <button type="button" className="link" onClick={() => openRecruitment(detail.recruitment_source!.id)}>{detail.recruitment_source.code}</button>
        : detail.recruitment_source.code}</p>
        : detail.recruitment_source_pending && <p className="access-notice" role="status">原招聘交接关系待核对，请联系人事经办检查，原记录继续保留。</p>}
      <h4>办理清单</h4>
      <table className="business-table"><thead><tr><th>事项</th><th>当前结果</th><th>办理</th></tr></thead><tbody>
        {Object.keys(d.tasks ?? {}).length === 0 && <tr><td colSpan={3}>当前阶段没有办理清单。</td></tr>}
        {Object.entries(d.tasks ?? {}).map(([name, ok]) => <tr key={name}><td>{name}</td><td>{ok ? '已核对' : '待核对'}</td>
          <td>{can('task') && !form && <button type="button" className="link" onClick={() => simple('task', `${name}：${ok ? '恢复为待核对' : '确认已核对'}。`, { task: name, done: !ok })}>
            {ok ? '重新核对' : '确认已核对'}</button>}</td></tr>)}</tbody></table>
      {detail.staff && <>
        <h4>当前需核对事项</h4>
        <table className="business-table"><thead><tr><th>事项</th><th>当前结果</th><th>下一步</th></tr></thead><tbody>
          {(detail.checks ?? []).map((x) => <tr key={x.key}><td>{CHECKS[x.key] ?? x.key}</td><td>{x.ready ? (x.exception ? '保留缺件说明' : '已核对') : '待处理'}</td><td>{x.message}</td></tr>)}</tbody></table>
        <h4>材料清单与目标岗位</h4>
        {!form && <div className="actions">
          {can('catalog') && <button type="button" className="secondary" onClick={() => { setNotice(''); setForm({ kind: 'catalog' }); }}>{ACTIONS.catalog}</button>}
          {can('prepare-context') && <button type="button" className="secondary" onClick={() => { setNotice(''); setForm({ kind: 'assignment', action: 'prepare-context' }); }}>{ACTIONS['prepare-context']}</button>}
        </div>}
        <form className="business-search conduct-search" aria-label="查看材料" onSubmit={(e) => { e.preventDefault(); setView({ ...draft }); }}>
          <select aria-label="查看阶段" value={draft.stage} onChange={(e) => setDraft({ stage: e.target.value, context: e.target.value === 'assignment' ? draft.context : '' })}>
            {Object.entries(PHASES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
          <select aria-label="目标岗位核对" value={draft.context} onChange={(e) => setDraft({ context: e.target.value, stage: e.target.value ? 'assignment' : draft.stage })}><option value="">不按目标岗位</option>
            {contexts.filter((x) => x.status !== 'cancelled').map((x) => <option key={x.id} value={x.id}>{x.after.role} · {x.effective_on} · {STATES[x.status] ?? '待核对'}</option>)}</select>
          <button type="submit">查看材料</button>
        </form>
        {detail.assessment && <>
          <p>{detail.assessment.message}</p>
          <table className="business-table"><thead><tr><th>材料</th><th>要求</th><th>当前结果</th><th>办理</th></tr></thead><tbody>
            {detail.assessment.items.map((x) => <tr key={x.key}><td>{x.label}</td><td>{x.required ? '必需' : '可选'}</td><td>{MATERIAL_STATES[x.status] ?? '待核对'}</td>
              <td>{!form && <span className="actions">
                {can('material') && (['accept', 'followup', 'reopen'] as const).map((a) => <button key={a} type="button" className="link" onClick={() => { setNotice(''); setForm({ kind: 'material', item: x, action: a }); }}>{MATERIAL_ACTIONS[a]}</button>)}
                {detail.can_waive && <button type="button" className="link" onClick={() => { setNotice(''); setForm({ kind: 'material', item: x, action: 'waive' }); }}>{MATERIAL_ACTIONS.waive}</button>}
              </span>}</td></tr>)}</tbody></table>
        </>}
        {contexts.length > 0 && <table className="business-table"><thead><tr><th>目标岗位</th><th>生效日期</th><th>状态</th><th>办理</th></tr></thead><tbody>
          {contexts.map((x) => <tr key={x.id}><td>{place(x.after)}</td><td>{x.effective_on}</td><td>{STATES[x.status] ?? '待核对'}</td>
            <td>{x.status === 'prepared' && can('cancel-context') && !form && <button type="button" className="link"
              onClick={() => simple('cancel-context', '取消未使用的目标材料准备，原准备、原件及材料核对记录继续保留。', { context_id: x.id })}>取消本次准备</button>}</td></tr>)}</tbody></table>}
      </>}
      <h4>任职决定及历次更正</h4>
      <table className="business-table"><thead><tr><th>事项</th><th>生效日期</th><th>岗位或结果</th><th>状态</th><th>办理</th></tr></thead><tbody>
        {(d.employment_history ?? []).length === 0 && <tr><td colSpan={5}>暂无任职决定。</td></tr>}
        {(d.employment_history ?? []).map((x) => {
          const correction = (detail.corrections ?? []).find((c) => c.id === x.id);
          return <tr key={x.id}><td>{KINDS[x.kind] ?? '任职办理'}</td><td>{x.effective_on}</td>
            <td>{x.kind.startsWith('probation.') ? factValue(x.after?.probation_status, 'probation_status') : place(x.after)}</td><td>{STATES[x.status] ?? '待核对'}</td>
            <td>{!form && <span className="actions">
              {can('assignment-correction') && correction && <button type="button" className="link" onClick={() => { setNotice(''); setForm({ kind: 'assignment', action: 'assignment-correction', correction }); }}>核对并更正</button>}
              {can('assignment-cancel') && ['scheduled', 'blocked'].includes(x.status) && <button type="button" className="link"
                onClick={() => simple('assignment-cancel', '仅撤销未生效计划，原决定、材料和处理记录继续保留。', { event_id: x.id })}>撤销此计划</button>}
            </span>}</td></tr>;
        })}</tbody></table>
      <h4>员工原件</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传员工原件。</li>}
        {detail.originals.map((x) => <li key={x.id}>{'error' in x ? x.error : <><a href={employmentOriginalUrl(r.id, x.id)}>{x.filename}</a>{x.reason ? ' · ' + x.reason : ''}
          {detail.staff ? ' · ' + (x.office_employee_visible ? '本人可见' : '仅人事办理可见') : ''}</>}</li>)}
      </ul>
      <h4>修改与办理轨迹</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>事项</th><th>办理人</th><th>修改前后</th></tr></thead><tbody>
        {(d.office_employment_history ?? []).map((x, i) => <tr key={i}><td>{x.at}</td><td>{ACTIONS[x.action] ?? '员工办理'}</td><td>{x.actor.display_name}</td>
          <td>{Object.entries(x.changes ?? {}).map(([k, c]) => (FACTS[k] ?? '员工资料') + '：' + factValue(c.before, k) + ' → ' + factValue(c.after, k)).join('；') || '已保留本次办理记录'}</td></tr>)}</tbody></table>
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取历史报告…</p> : <table className="business-table"><thead><tr><th>保存日期</th><th>查看范围</th><th>下载</th></tr></thead><tbody>
        {reports.items.length === 0 && <tr><td colSpan={3}>尚未保存报告。</td></tr>}
        {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td>{x.audience === 'self' ? '本人进度' : '人事办理'}</td>
          <td><a href={employmentReportUrl(r.id, x.id, 'xlsx')}>Excel</a> · <a href={employmentReportUrl(r.id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>}
    </section>
  );
}

/** Actions whose form is only a note (plus a departure date): activate, depart, finish, task, cancel, report. */
function SimpleForm({ detail, form, onCancel, onDone }: { detail: Detail; form: { action: string; fields?: Record<string, unknown>; text?: string }; onCancel: () => void; onDone: () => Promise<void> }) {
  const [end, setEnd] = useState(String(form.fields?.end ?? today()));
  const depart = form.action === 'depart';
  return (
    <WriteForm label={ACTIONS[form.action] ?? '员工办理'} confirm={CONFIRM} onCancel={onCancel} onDone={onDone}
      submit={(reason) => employmentWrite(detail.employee.id, form.action === 'report' ? '/reports' : '/actions/' + form.action, detail.employee.version, reason,
        depart ? { end } : form.fields ?? {}).then(() => undefined)}>
      {depart && <label>预计或实际离职日期<input type="date" required value={end} onChange={(e) => setEnd(e.target.value)} /></label>}
      {form.text && <p className="muted business-form-wide">{form.text}</p>}
    </WriteForm>
  );
}
