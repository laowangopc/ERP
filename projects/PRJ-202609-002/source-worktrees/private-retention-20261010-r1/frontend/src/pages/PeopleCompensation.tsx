import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, compAccess, compEmployees, compGet, compList, compOpenings, compOriginalUrl, compPerformanceOptions, compPriorReceipts, compProfile, compReports,
  compReportUrl, compWrite, uploadCompOriginal,
  type CompCalculation, type CompComponent, type CompDetail, type CompKind, type CompListItem, type CompRecord, type PeopleProfile,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';
import { useAccessProbe } from './useAccessProbe';

/** 人员与薪资 · 薪资方案与测算 (replaces web/office_compensation.js). */
const LABELS: Record<CompKind, string> = { structure: '工资结构', tax_rule: '税规则版本', assignment: '员工薪资方案', calculation: '工资测算' };
const STATES: Record<string, string> = { draft: '待完善', pending: '待核准', approved: '已核准', returned: '已退回', inactive: '已停用', deactivation_pending: '停用待核准', cancelled: '已取消' };
const CHIP: Record<string, string> = { draft: 'draft', pending: 'pending', approved: 'posted', returned: 'blocked', inactive: 'cancelled', deactivation_pending: 'pending', cancelled: 'cancelled' };
const ACTIONS: Record<string, string> = {
  edit: '修改', submit: '提交核准', approve: '核准', return: '退回核对', withdraw: '撤回', cancel: '取消草稿', revise: '创建新版本', request_deactivate: '申请停用',
  approve_deactivate: '核准停用', reject_deactivate: '保留启用', calculate: '填写并保存测算', upload: '补充依据',
};
const CATEGORY: Record<string, string> = { earning: '收入', deduction: '员工扣款', employer: '单位承担' };
const BASIS: Record<string, string> = { fixed: '固定金额', quantity_rate: '数量乘单价', performance_grade: '核准绩效等级系数' };
const TAX: Record<string, string> = { taxable_earning: '应税收入', exempt_earning: '凭依据免税收入', eligible_deduction: '凭依据专项扣除', post_tax_deduction: '税后扣款', employer_cost: '单位承担成本' };
export const CERTIFICATE: Record<string, string> = {
  prior_income: '本年前期本单位累计收入', prior_exempt: '本年前期累计免税收入', basic_deduction_total: '截至本月累计减除费用', special_deduction_total: '截至本月累计专项扣除',
  additional_deduction_total: '截至本月累计专项附加扣除', other_deduction_total: '截至本月累计其他扣除', relief_total: '截至本月累计减免税额', prior_withheld: '本年前期已预扣预缴税额',
};
const LEDGER_KEYS = ['prior_income', 'prior_exempt', 'prior_withheld'];
const CONFIRM = '已核对本次生效日期、金额、适用口径和依据，保留原方案及报告';
const day = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const opts = (o: Record<string, string>) => Object.entries(o).map(([k, v]) => <option key={k} value={k}>{v}</option>);
type Files = CompDetail['originals'];
const files = (x: Files) => x.filter((o): o is { id: string; filename: string; employee_visible?: boolean } => !('error' in o));

/** "A=1；B=0.8" -> [{grade, factor}] (throws on a malformed pair, like the classic form). */
export function parseGradeFactors(text: string): { grade: string; factor: string }[] {
  if (!text.trim()) return [];
  return text.split(/[;；\n]/).filter((v) => v.trim()).map((v) => {
    const p = v.trim().split('=');
    if (p.length !== 2 || !p[0].trim() || !p[1].trim()) throw new ApiError('等级系数请按 A=1；B=0.8 的形式逐项填写。', 0);
    return { grade: p[0].trim(), factor: p[1].trim() };
  });
}

/* ------------------------------------------------------------ structure / tax rule / plan / calculation header */
function RecordForm({ kind, row, revise, onCancel, onDone }: {
  kind: CompKind; row?: CompRecord | null; revise?: boolean; onCancel: () => void; onDone: (id: string) => Promise<void>;
}) {
  const f = row?.data.fields ?? ({} as CompRecord['data']['fields']);
  const seq = useRef(0);
  const [v, setV] = useState({
    code: revise ? '' : f.code ?? '', name: f.name ?? '', method: f.method ?? 'resident_wage_cumulative', starts_on: f.starts_on ?? (kind === 'tax_rule' ? day().slice(0, 4) + '-01-01' : day()),
    ends_on: f.ends_on ?? day().slice(0, 4) + '-12-31', legal_reference: f.legal_reference ?? '', applicability: f.applicability ?? '', period: f.period ?? day().slice(0, 7),
    employee_id: f.employee_id ?? '', structure_id: f.structure_id ?? '',
  });
  const [components, setComponents] = useState((f.components?.length ? f.components : [{} as CompComponent]).map((x) => ({
    key: seq.current++, code: x.code ?? '', name: x.name ?? '', category: x.category ?? 'earning', basis: x.basis ?? 'fixed', tax_treatment: x.tax_treatment ?? 'taxable_earning',
    unit: x.unit ?? '', grade_factors: (x.grade_factors ?? []).map((g) => `${g.grade}=${g.factor}`).join('；') })));
  const [bands, setBands] = useState((f.bands?.length ? f.bands : [{ up_to: null, rate_percent: '' }]).map((x) => ({ key: seq.current++, up_to: x.up_to ?? '', rate_percent: String(x.rate_percent ?? '') })));
  const [employees, setEmployees] = useState(f.employee_id ? [{ id: f.employee_id, label: row?.data.basis?.employee?.data.name ?? '原方案员工' }] : []);
  const [structures, setStructures] = useState<CompListItem[]>([]);
  const [loaded, setLoaded] = useState<{ id: string; version: number; components: CompComponent[] } | null>(null);
  const [values, setValues] = useState<Record<string, string>>(Object.fromEntries((f.values ?? []).map((x) => [x.component_code, x.unit_amount])));
  const [search, setSearch] = useState({ employee: '', structure: '' });
  const created = useRef('');
  useEffect(() => {
    if (kind !== 'assignment' || !f.structure_id) return;
    compGet('structure', f.structure_id).then((d) => {
      if (d.record.data.status !== 'approved') return;
      setStructures([{ ...d.record, approved_version: d.record.data.approved?.version }]);
      setLoaded({ id: d.record.id, version: f.structure_version ?? d.record.data.approved!.version, components: d.record.data.fields.components ?? [] });
    }).catch(() => {});
  }, [kind, f.structure_id, f.structure_version]);
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const manual = v.method === 'manual_verified';
  const submit = async (reason: string) => {
    const fields: Record<string, unknown> = { code: v.code, name: v.name };
    if (kind === 'structure') Object.assign(fields, { currency: 'CNY', components: components.map(({ code, name, category, basis, tax_treatment, unit, grade_factors }) =>
      ({ code, name, category, basis, tax_treatment, unit, grade_factors: parseGradeFactors(grade_factors) })) });
    else if (kind === 'tax_rule') Object.assign(fields, { jurisdiction: 'CN', currency: 'CNY', method: v.method, starts_on: v.starts_on, ends_on: v.ends_on,
      legal_reference: v.legal_reference, applicability: v.applicability, bands: manual ? [] : bands.map((b) => ({ up_to: b.up_to || null, rate_percent: b.rate_percent })) });
    else if (kind === 'assignment') {
      if (!loaded || loaded.id !== v.structure_id) throw new ApiError('请选择当前核准工资结构，并读取核对对应金额项目。', 0);
      Object.assign(fields, { employee_id: v.employee_id, structure_id: loaded.id, structure_version: loaded.version, starts_on: v.starts_on, ends_on: v.ends_on,
        values: loaded.components.map((c) => ({ component_code: c.code, unit_amount: values[c.code] ?? '' })) });
    } else Object.assign(fields, { employee_id: v.employee_id, period: v.period });
    const path = `/${kind}` + (row ? `/${row.id}/actions/${revise ? 'revise' : 'edit'}` : '');
    created.current = (await compWrite(path, row?.version ?? 0, reason, fields)).id;
  };
  return (
    <WriteForm label={(revise ? '创建更正' : '填写') + LABELS[kind]} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={() => onDone(created.current)}>
      <label>编号<input required maxLength={40} readOnly={Boolean(row) && !revise} value={v.code} onChange={text('code')} /></label>
      <label>名称<input required maxLength={100} value={v.name} onChange={text('name')} /></label>
      {kind === 'structure' && <>
        {components.map((x) => {
          const set = (patch: Partial<typeof x>) => setComponents(components.map((y) => (y.key === x.key ? { ...y, ...patch } : y)));
          return <fieldset key={x.key} className="business-form-wide"><legend>工资项目</legend>
            <label>项目代码<input required maxLength={40} value={x.code} onChange={(e) => set({ code: e.target.value })} /></label>
            <label>项目名称<input required maxLength={100} value={x.name} onChange={(e) => set({ name: e.target.value })} /></label>
            <label>类别<select value={x.category} onChange={(e) => set({ category: e.target.value })}>{opts(CATEGORY)}</select></label>
            <label>计量方式<select value={x.basis} onChange={(e) => set({ basis: e.target.value })}>{opts(BASIS)}</select></label>
            <label>税务用途<select value={x.tax_treatment} onChange={(e) => set({ tax_treatment: e.target.value })}>{opts(TAX)}</select></label>
            <label>计量单位<input required maxLength={32} value={x.unit} onChange={(e) => set({ unit: e.target.value })} /></label>
            <label className="business-form-wide">绩效等级系数（例如 A=1；B=0.8，仅绩效项目填写）<input maxLength={400} value={x.grade_factors} onChange={(e) => set({ grade_factors: e.target.value })} /></label>
            <button type="button" className="quiet" onClick={() => setComponents(components.filter((y) => y.key !== x.key))}>移除本项目</button>
          </fieldset>;
        })}
        <div className="business-form-wide"><button type="button" onClick={() => setComponents([...components, { key: seq.current++, code: '', name: '', category: 'earning', basis: 'fixed', tax_treatment: 'taxable_earning', unit: '', grade_factors: '' }])}>增加工资项目</button></div>
      </>}
      {kind === 'tax_rule' && <>
        <label>计算口径<select value={v.method} onChange={text('method')}><option value="resident_wage_cumulative">居民工资薪金累计预扣核对</option><option value="manual_verified">凭原依据人工核对税额</option></select></label>
        <label>生效日期<input type="date" required value={v.starts_on} onChange={text('starts_on')} /></label>
        <label>结束日期<input type="date" required value={v.ends_on} onChange={text('ends_on')} /></label>
        <label className="business-form-wide">法规或制度依据<textarea required minLength={2} maxLength={1000} value={v.legal_reference} onChange={text('legal_reference')} /></label>
        <label className="business-form-wide">本版本适用情形及需核对事项<textarea required minLength={2} maxLength={2000} value={v.applicability} onChange={text('applicability')} /></label>
        {!manual && <>
          {bands.map((b) => <fieldset key={b.key}><legend>税档</legend>
            <label>本档上限（最后一档留空）<input type="number" min="0.01" step="0.01" value={b.up_to} onChange={(e) => setBands(bands.map((y) => (y.key === b.key ? { ...y, up_to: e.target.value } : y)))} /></label>
            <label>本档税率%<input type="number" required min="0" max="100" step="0.0001" value={b.rate_percent} onChange={(e) => setBands(bands.map((y) => (y.key === b.key ? { ...y, rate_percent: e.target.value } : y)))} /></label>
            <button type="button" className="quiet" onClick={() => setBands(bands.filter((y) => y.key !== b.key))}>移除本税档</button>
          </fieldset>)}
          <div className="business-form-wide"><button type="button" onClick={() => setBands([...bands, { key: seq.current++, up_to: '', rate_percent: '' }])}>增加税档</button></div>
        </>}
      </>}
      {(kind === 'assignment' || kind === 'calculation') && <>
        <label>员工工号或姓名<span className="inline-search"><input type="search" maxLength={160} value={search.employee} onChange={(e) => setSearch({ ...search, employee: e.target.value })} />
          <button type="button" onClick={() => compEmployees(search.employee).then((r) => setEmployees(r.items.map((x) => ({ id: x.id, label: `${x.data.code} · ${x.data.name}` })))).catch(() => setEmployees([]))}>查询员工</button></span></label>
        <label>员工<select required value={v.employee_id} onChange={text('employee_id')}><option value="">请选择</option>{employees.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
      </>}
      {kind === 'assignment' && <>
        <label>工资结构编号或名称<span className="inline-search"><input type="search" maxLength={160} value={search.structure} onChange={(e) => setSearch({ ...search, structure: e.target.value })} />
          <button type="button" onClick={() => compList('structure', { q: search.structure }).then((r) => { setStructures(r.items.filter((x) => x.data.status === 'approved')); setLoaded(null); setV({ ...v, structure_id: '' }); }).catch(() => setStructures([]))}>查询核准工资结构</button></span></label>
        <label>采用工资结构<select required value={v.structure_id} onChange={(e) => { setV({ ...v, structure_id: e.target.value }); setLoaded(null); }}>
          <option value="">请选择</option>{structures.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.name}{x.approved_version ? ' · 核准 ' + x.approved_version : ''}</option>)}</select></label>
        <div className="business-form-wide"><button type="button" disabled={!v.structure_id} onClick={() => compGet('structure', v.structure_id).then((d) => {
          setLoaded({ id: d.record.id, version: d.record.data.approved!.version, components: d.record.data.fields.components ?? [] }); setValues({});
        }).catch(() => setLoaded(null))}>按所选结构填写金额</button></div>
        <label>生效日期<input type="date" required value={v.starts_on} onChange={text('starts_on')} /></label>
        <label>结束日期<input type="date" required value={v.ends_on} onChange={text('ends_on')} /></label>
        {loaded?.components.map((c) => <label key={c.code}>{c.name} · {c.unit} 金额或单价<input type="number" required min="0" max="999999999999.99" step="0.01"
          value={values[c.code] ?? ''} onChange={(e) => setValues({ ...values, [c.code]: e.target.value })} /></label>)}
      </>}
      {kind === 'calculation' && <label>工资月份<input type="month" required readOnly={Boolean(row) && !revise} value={v.period} onChange={text('period')} /></label>}
    </WriteForm>
  );
}

/* ------------------------------------------------------------ monthly calculation */
type Segment = { key: number; assignment_id: string; loaded: string; quantities: { code: string; label: string; value: string }[]; starts_on: string; ends_on: string;
  fixed_factor: string; proration_reference: string; performance_id: string };

function CalculateForm({ detail, onCancel, onDone }: { detail: CompDetail; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, f = r.data.fields, old = r.data.inputs ?? {};
  const seq = useRef(0);
  const [plans, setPlans] = useState<CompListItem[]>([]);
  const [taxes, setTaxes] = useState<CompListItem[]>([]);
  const [performance, setPerformance] = useState<{ performance_id: string; cycle_name: string; cycle_ends_on: string; grade: string }[]>([]);
  const blank = (): Segment => ({ key: seq.current++, assignment_id: '', loaded: '', quantities: [], starts_on: '', ends_on: '', fixed_factor: '', proration_reference: '', performance_id: '' });
  const [segments, setSegments] = useState<Segment[]>(() => [blank()]);
  const [v, setV] = useState({ income_on: old.income_event?.on ?? '', income_sequence: String(old.income_event?.sequence ?? ''), tax_rule_id: '',
    prior_basis: old.prior_basis ?? 'confirmed_receipts', receipt_opening: '', manual_withholding: '', basis_original_id: '', verification_reference: '' });
  const [certificate, setCertificate] = useState<Record<string, string>>(Object.fromEntries(Object.keys(CERTIFICATE).map((k) => [k, ''])));
  const [openings, setOpenings] = useState<{ id: string; label: string }[]>([]);
  const [prior, setPrior] = useState<null | { query: string; receipt_basis: unknown; certificate: Record<string, string>; preview: Awaited<ReturnType<typeof compPriorReceipts>>['snapshot'] }>(null);
  const [priorStatus, setPriorStatus] = useState('请先明确预计实际日期和同日顺序，再读取已核准的前期发生；缺少记录不能当作零。');
  useEffect(() => {
    Promise.all([compList('assignment', { employee_id: f.employee_id ?? '' }), compList('tax_rule', {}), compPerformanceOptions(f.employee_id ?? '', f.period ?? '')]).then(([a, t, p]) => {
      setPlans(a.items.filter((x) => x.approved_version && ['approved', 'deactivation_pending'].includes(x.data.status)));
      setTaxes(t.items.filter((x) => x.data.status === 'approved'));
      setPerformance(p.items);
    }).catch(() => {});
  }, [f.employee_id, f.period]);
  const tax = taxes.find((x) => x.id === v.tax_rule_id);
  const manual = tax?.data.fields.method === 'manual_verified';
  const ledger = !manual && v.prior_basis === 'confirmed_receipts';
  const query = JSON.stringify([v.income_on, v.income_sequence, v.receipt_opening, v.prior_basis, v.tax_rule_id]);
  // Changing what the prior totals depend on discards what was read (the classic page's clearPrior).
  const change = (k: keyof typeof v, value: string) => {
    const next = { ...v, [k]: value };
    if (['income_on', 'income_sequence', 'receipt_opening', 'prior_basis', 'tax_rule_id'].includes(k) && prior) {
      setPrior(null); setCertificate({ ...certificate, prior_income: '', prior_exempt: '', prior_withheld: '' });
      setPriorStatus('本次来源尚未读取，请核对日期、顺序及核准期初后重新读取。');
    }
    if (k === 'income_on') { setOpenings([]); next.receipt_opening = ''; }
    setV(next);
  };
  const queryOpenings = async () => {
    if (!/^20[0-9]{2}-[0-9]{2}-[0-9]{2}$/.test(v.income_on)) throw new ApiError('请先填写本次预计实际收入日期。', 0);
    const data = await compOpenings(f.employee_id ?? '', v.income_on.slice(0, 4));
    setOpenings(data.items.map((x) => ({ id: x.id, label: `${x.fields.code} · 接续 ${x.fields.managed_from} · 核准 ${x.approved_version}` })));
    setPriorStatus(data.items.length ? '请选择核准期初并读取前期累计。' : '该年度尚无可用核准期初，请先补齐台账，或凭完整依据选择人工核对。');
  };
  const loadPrior = async () => {
    const sequence = Number(v.income_sequence);
    if (!v.receipt_opening || !v.income_on || !Number.isInteger(sequence) || sequence < 1 || sequence > 999) throw new ApiError('请先选择本员工核准期初，并填写日期和正确的同日顺序。', 0);
    const data = await compPriorReceipts(r.id, v.receipt_opening, v.income_on, sequence);
    setPrior({ query, receipt_basis: data.receipt_basis, certificate: data.certificate, preview: data.snapshot });
    setCertificate({ ...certificate, ...data.certificate });
    setPriorStatus('已读取本单位前期累计。三项前期数随来源保存；其他累计扣除仍须凭本次原依据核对。');
  };
  const [helperError, setHelperError] = useState('');
  const helper = (fn: () => Promise<void>) => () => { setHelperError(''); fn().catch((err) => setHelperError(message(err, '读取未完成，请稍后重试。'))); };
  const setSegment = (key: number, patch: Partial<Segment>) => setSegments((all) => all.map((x) => (x.key === key ? { ...x, ...patch } : x)));
  const loadSegment = (s: Segment) => compGet('assignment', s.assignment_id).then((d) => setSegment(s.key, {
    loaded: s.assignment_id,
    quantities: (d.record.data.basis?.structure?.approved.fields.components ?? []).filter((c) => c.basis === 'quantity_rate').map((c) => ({ code: c.code, label: `${c.name} 数量（${c.unit}）`, value: '' })),
  }));
  const submit = async (reason: string) => {
    if (!tax) throw new ApiError('请选择预计实际日期适用的已核准税规则。', 0);
    if (ledger && (!prior || prior.query !== query)) throw new ApiError('请先读取并核对本次前期累计来源。', 0);
    const sequence = Number(v.income_sequence);
    if (!v.income_on || !Number.isInteger(sequence) || sequence < 1 || sequence > 999) throw new ApiError('请明确预计实际收入日期和正确的同日顺序。', 0);
    const rows = segments.map((s) => {
      const p = plans.find((x) => x.id === s.assignment_id);
      if (!p || s.loaded !== p.id) throw new ApiError('请读取并核对每个分段的方案及计量项目。', 0);
      return { assignment_id: p.id, approved_version: p.approved_version, starts_on: s.starts_on, ends_on: s.ends_on, fixed_factor: s.fixed_factor,
        proration_reference: s.proration_reference, quantities: s.quantities.map((q) => ({ component_code: q.code, value: q.value })), performance_id: s.performance_id || null };
    });
    await compWrite(`/calculation/${r.id}/actions/calculate`, r.version, reason, {
      segments: rows, income_event: { on: v.income_on, sequence }, prior_basis: ledger ? 'confirmed_receipts' : 'manual_certificate',
      receipt_basis: ledger ? prior!.receipt_basis : null, tax_rule_id: tax.id, tax_rule_version: tax.approved_version, basis_original_id: v.basis_original_id,
      certificate: manual ? null : certificate, manual_withholding: manual ? v.manual_withholding : null, verification_reference: v.verification_reference,
    });
  };
  return (
    <WriteForm label="填写本月薪资测算" confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      <p className="muted business-form-wide">工资服务月份 {f.period}。请按生效变化分段完整覆盖本月任职期间。折算系数、数量和扣除须有原依据。</p>
      {helperError && <div className="react-error business-form-wide" role="alert"><p>{helperError}</p></div>}
      <label>预计实际收入日期（不代替到账登记）<input type="date" required value={v.income_on} onChange={(e) => change('income_on', e.target.value)} /></label>
      <label>本员工该日收入顺序<input type="number" required min="1" max="999" step="1" value={v.income_sequence} onChange={(e) => change('income_sequence', e.target.value)} /></label>
      {segments.map((s) => <fieldset key={s.key} className="business-form-wide"><legend>薪资分段</legend>
        <label>本段员工方案<select required value={s.assignment_id} onChange={(e) => setSegment(s.key, { assignment_id: e.target.value, loaded: '', quantities: [] })}>
          <option value="">请选择</option>{plans.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.starts_on} 至 {x.data.fields.ends_on}</option>)}</select></label>
        <button type="button" disabled={!s.assignment_id} onClick={helper(() => loadSegment(s))}>读取本段计量项目</button>
        <label>本段开始日期<input type="date" required value={s.starts_on} onChange={(e) => setSegment(s.key, { starts_on: e.target.value })} /></label>
        <label>本段结束日期<input type="date" required value={s.ends_on} onChange={(e) => setSegment(s.key, { ends_on: e.target.value })} /></label>
        <label>月薪项目本段折算系数<input type="number" required min="0" max="1" step="0.000001" value={s.fixed_factor} onChange={(e) => setSegment(s.key, { fixed_factor: e.target.value })} /></label>
        <label>折算和数量依据<input required maxLength={300} value={s.proration_reference} onChange={(e) => setSegment(s.key, { proration_reference: e.target.value })} /></label>
        {s.quantities.map((q) => <label key={q.code}>{q.label}<input type="number" required min="0" max="999999.9999" step="0.0001" value={q.value}
          onChange={(e) => setSegment(s.key, { quantities: s.quantities.map((y) => (y.code === q.code ? { ...y, value: e.target.value } : y)) })} /></label>)}
        <label>本段采用绩效结果<select value={s.performance_id} onChange={(e) => setSegment(s.key, { performance_id: e.target.value })}>
          <option value="">请选择</option>{performance.map((x) => <option key={x.performance_id} value={x.performance_id}>{x.cycle_name} · {x.cycle_ends_on} · 等级 {x.grade}</option>)}</select></label>
        <button type="button" className="quiet" onClick={() => setSegments(segments.filter((y) => y.key !== s.key))}>移除本分段</button>
      </fieldset>)}
      <div className="business-form-wide"><button type="button" onClick={() => setSegments([...segments, blank()])}>增加薪资分段</button></div>
      <label>预计实际日期适用税规则<select required value={v.tax_rule_id} onChange={(e) => change('tax_rule_id', e.target.value)}>
        <option value="">请选择</option>{taxes.map((x) => <option key={x.id} value={x.id}>{x.data.fields.code} · {x.data.fields.name}</option>)}</select></label>
      {!manual && <label>前期累计来源<select value={v.prior_basis} onChange={(e) => change('prior_basis', e.target.value)}>
        <option value="confirmed_receipts">本单位核准实际收入台账</option><option value="manual_certificate">凭完整累计依据人工核对</option></select></label>}
      {ledger && <fieldset className="business-form-wide"><legend>前期累计（核准台账）</legend>
        <button type="button" onClick={helper(queryOpenings)}>查询本员工本年度核准期初</button>
        <label>采用期初<select required value={v.receipt_opening} onChange={(e) => change('receipt_opening', e.target.value)}>
          <option value="">请选择</option>{openings.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
        <button type="button" onClick={helper(loadPrior)}>读取并核对本单位前期累计</button>
        <p role="status">{priorStatus}</p>
        {prior && <>
          <table className="business-table"><thead><tr><th>前期项目</th><th>本单位合计</th></tr></thead><tbody>
            {Object.entries(prior.certificate).map(([k, x]) => <tr key={k}><td>{CERTIFICATE[k] ?? k}</td><td className="business-number">{x}</td></tr>)}</tbody></table>
          <table className="business-table"><thead><tr><th>核准前期发生</th><th>发生方式</th><th>实际日期</th><th>同日顺序</th><th>核准版本</th></tr></thead><tbody>
            {prior.preview.included.map((x) => <tr key={x.code}><td>{x.code}</td><td>{x.settlement_mode === 'zero_net' ? '零净额核对' : '银行到账'}</td><td>{x.paid_on}</td>
              <td className="business-number">{x.sequence}</td><td className="business-number">{x.approved_version}</td></tr>)}</tbody></table>
          <p className="muted">核准连续区间 {prior.preview.coverage.length} 段；采用摘要 {prior.preview.sha256}</p>
        </>}
      </fieldset>}
      {!manual && Object.entries(CERTIFICATE).map(([k, label]) => <label key={k}>{label}（元）<input type="number" required min="0" max="999999999999.99" step="0.01"
        readOnly={ledger && LEDGER_KEYS.includes(k)} value={certificate[k]} onChange={(e) => setCertificate({ ...certificate, [k]: e.target.value })} /></label>)}
      {manual && <label>人工核对本期税额（人工税务口径填写）<input type="number" required min="0" step="0.01" value={v.manual_withholding} onChange={(e) => change('manual_withholding', e.target.value)} /></label>}
      <label>本次工资及税务核对依据<select required value={v.basis_original_id} onChange={(e) => change('basis_original_id', e.target.value)}>
        <option value="">请选择</option>{files(detail.originals).map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
      <label className="business-form-wide">本次核对口径及原件定位<textarea required minLength={2} maxLength={1000} value={v.verification_reference} onChange={(e) => change('verification_reference', e.target.value)} /></label>
    </WriteForm>
  );
}

function CalculationView({ value, check, onReceipt }: { value?: CompCalculation | null; check?: { message: string } | null; onReceipt?: (kind: string, id: string) => void }) {
  if (!value) return null;
  const b = value.basis, event = b.income_event, prior = b.prior_receipts?.snapshot;
  return <>
    <h4>{value.provisional ? '保留的未结月试算' : '保留的本次测算'}</h4>
    <p>{event ? `工资服务月份 ${b.period}；预计实际日期 ${event.on}，同日顺序 ${event.sequence}；税务核对月份 ${b.tax_period}。`
      : '本旧版本未登记预计实际日期，保留原工资月份测算口径；新测算须明确日期。'}</p>
    {check && <p role="status">{check.message}</p>}
    <p>收入 {value.totals.gross} 元，员工扣款 {value.totals.deductions} 元，应付净额 {value.totals.net} 元，单位承担 {value.totals.employer} 元。</p>
    <p className="muted">此处为方案测算与核对，预计日期不是到账证明；工资单发布、实际申报和付款另行登记。</p>
    {prior && <>
      <h4>保留的前期累计采用依据</h4>
      {onReceipt && <button type="button" className="quiet" onClick={() => onReceipt('opening', prior.opening_id)}>查看原期初</button>}
      <table className="business-table"><thead><tr><th>原发生编号</th><th>发生方式</th><th>实际日期</th><th>同日顺序</th><th>核准版本</th><th>收入</th><th>免税</th><th>已预扣</th><th>原记录</th></tr></thead><tbody>
        {prior.included.map((x) => <tr key={x.id}><td>{x.code}</td><td>{x.settlement_mode === 'zero_net' ? '零净额核对' : '银行到账'}</td><td>{x.paid_on}</td>
          <td className="business-number">{x.sequence}</td><td className="business-number">{x.approved_version}</td><td className="business-number">{x.amounts.income}</td>
          <td className="business-number">{x.amounts.exempt}</td><td className="business-number">{x.amounts.withheld}</td>
          <td>{onReceipt && <button type="button" className="link" onClick={() => onReceipt('income', x.id)}>查看</button>}</td></tr>)}
      </tbody></table>
      <table className="business-table"><thead><tr><th>累计项</th><th>期初</th><th>接续发生</th><th>本单位前期合计</th></tr></thead><tbody>
        {(['income', 'exempt', 'withheld'] as const).map((k) => <tr key={k}><td>{{ income: '收入', exempt: '免税收入', withheld: '已预扣' }[k]}</td>
          <td className="business-number">{prior.totals.opening[k]}</td><td className="business-number">{prior.totals.managed[k]}</td><td className="business-number">{prior.totals.this_employer[k]}</td></tr>)}
      </tbody></table>
    </>}
    <table className="business-table"><thead><tr><th>分段</th><th>项目</th><th>单价</th><th>数量或折算系数</th><th>绩效系数</th><th>金额</th><th>计入依据</th></tr></thead><tbody>
      {value.lines.map((x, i) => <tr key={i}><td>{x.segment || '税额'}</td><td>{x.name}</td><td className="business-number">{x.unit_amount ?? ''}</td><td className="business-number">{x.quantity ?? ''}</td>
        <td className="business-number">{x.multiplier ?? ''}</td><td className="business-number">{x.amount}</td><td>{x.basis}</td></tr>)}
    </tbody></table>
  </>;
}

function SimpleAction({ kind, detail, action, onCancel, onDone }: { kind: CompKind; detail: CompDetail; action: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record;
  const [file, setFile] = useState<File | null>(null);
  const [visible, setVisible] = useState(false);
  const label = action === 'report' ? '保存薪资方案与测算报告' : action === 'upload' ? '补充本记录依据' : ACTIONS[action] ?? '办理';
  return (
    <WriteForm label={label} confirm={CONFIRM} onCancel={onCancel} onDone={onDone} submit={async (reason) => {
      if (action === 'upload') {
        if (!file || file.size > 8 * 1024 * 1024) throw new ApiError('请选择不超过八兆的本记录依据。', 0);
        await uploadCompOriginal(kind, r.id, file, r.version, reason, visible);
      } else if (action === 'report') await compWrite(`/${kind}/${r.id}/reports`, r.version, reason, {});
      else await compWrite(`/${kind}/${r.id}/actions/${action}`, r.version, reason, {});
    }}>
      {action === 'upload' ? <>
        <label>原始依据<input type="file" required accept=".pdf,.png,.jpg,.jpeg,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label className="check-row"><input type="checkbox" checked={visible} onChange={(e) => setVisible(e.target.checked)} />向本方案员工提供本原件</label>
      </> : <p className="muted business-form-wide">{action === 'report' ? '保存当前可见范围，原报告继续保留。' : `${r.data.fields.name} · ${ACTIONS[action]}`}</p>}
    </WriteForm>
  );
}

function Detail({ kind, id, onOpen, onReceipt, onChanged, onLost }: {
  kind: CompKind; id: string; onOpen: (kind: CompKind, id: string) => void; onReceipt?: (kind: string, id: string) => void; onChanged: () => Promise<void>; onLost: (text: string) => void;
}) {
  const [detail, setDetail] = useState<CompDetail | null>(null);
  const [action, setAction] = useState('');
  const [cursor, setCursor] = useState('');
  const [reports, setReports] = useState<Awaited<ReturnType<typeof compReports>> | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => { try { setDetail(await compGet(kind, id)); setError(''); } catch (err) { setError(message(err)); } }, [kind, id]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { compReports(kind, id, cursor).then(setReports).catch(() => setReports({ items: [] })); }, [kind, id, cursor, detail]);
  useAccessProbe(() => compAccess(kind, id), detail, action === 'edit' || action === 'revise' || action === 'calculate' ? action : action || undefined, onLost, {
    changed: '薪资岗位或员工关联已有变化，请重新打开当前可见资料。', gone: '当前账号已不能查看该薪资记录，请重新打开本人可见资料。' });
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取薪资记录…</p>;
  const r = detail.record, d = r.data, f = d.fields;
  const components = f.components ?? d.structure?.components ?? d.basis?.structure?.approved.fields.components ?? [];
  const done = async (next?: string) => {
    setAction(''); setNotice('薪资办理已保存，原方案和历史报告继续保留。'); await onChanged();
    if (next && next !== id) onOpen(kind, next); else await load();
  };
  return (
    <section className="panel" aria-label={LABELS[kind] + ' ' + f.name}>
      <header className="movement-detail-head"><h3>{LABELS[kind]} · {f.name}</h3><span className="biz-state" data-state={CHIP[d.status] ?? 'draft'}>{STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{f.code} · {f.period || (f.starts_on ? `${f.starts_on} 至 ${f.ends_on}` : '结构定义')}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!action && <div className="actions">
        {detail.actions.map((a) => <button key={a} type="button" className={a === 'approve' || a === 'submit' || a === 'calculate' ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setAction(a); }}>{ACTIONS[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => { setNotice(''); setAction('report'); }}>保存Excel与中文报告</button>
        {d.replaces_id && <button type="button" className="quiet" onClick={() => onOpen(kind, d.replaces_id!)}>查看原版本</button>}
      </div>}
      {(action === 'edit' || action === 'revise') && <RecordForm kind={kind} row={r} revise={action === 'revise'} onCancel={() => setAction('')} onDone={(next) => done(next)} />}
      {action === 'calculate' && <CalculateForm detail={detail} onCancel={() => setAction('')} onDone={() => done()} />}
      {action && !['edit', 'revise', 'calculate'].includes(action) && <SimpleAction key={action} kind={kind} detail={detail} action={action} onCancel={() => setAction('')} onDone={() => done()} />}
      <p className="muted">{detail.mode === 'self' ? '查看本人原核准方案；当前适用日期请联系薪资经办核对。'
        : detail.check.error || (detail.check.needs_recheck ? '本次方案尚未核准或依据需要重核。' : '当前依据与核准方案一致。')}</p>
      {components.length > 0 && <table className="business-table"><thead><tr><th>工资项目</th><th>类别</th><th>计量方式</th><th>税务用途</th><th>单位</th></tr></thead><tbody>
        {components.map((x) => <tr key={x.code}><td>{x.name}</td><td>{CATEGORY[x.category]}</td><td>{BASIS[x.basis]}</td><td>{TAX[x.tax_treatment]}</td><td>{x.unit}</td></tr>)}</tbody></table>}
      {f.values && <table className="business-table"><thead><tr><th>项目代码</th><th>核准金额或单价</th></tr></thead><tbody>
        {f.values.map((x) => <tr key={x.component_code}><td>{x.component_code}</td><td className="business-number">{x.unit_amount}</td></tr>)}</tbody></table>}
      {kind === 'tax_rule' && <>
        <p>{f.method === 'resident_wage_cumulative' ? '居民工资薪金累计预扣核对' : '凭原依据人工核对税额'}</p>
        <p className="pre-wrap">{f.legal_reference}</p><p className="pre-wrap">{f.applicability}</p>
        <table className="business-table"><thead><tr><th>本档上限</th><th>税率%</th></tr></thead><tbody>
          {(f.bands ?? []).map((x, i) => <tr key={i}><td className="business-number">{x.up_to ?? '无上限'}</td><td className="business-number">{x.rate_percent}</td></tr>)}</tbody></table>
      </>}
      <CalculationView value={d.calculated} check={detail.check.prior_receipts_current} onReceipt={onReceipt} />
      {(detail.successors ?? []).length > 0 && <><h4>关联的新版本</h4><div className="actions">
        {detail.successors!.map((x) => <button key={x.id} type="button" className="quiet" onClick={() => onOpen(kind, x.id)}>{x.code} · {x.name} · {STATES[x.status] ?? x.status}</button>)}</div></>}
      <h4>本记录依据</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传依据。</li>}
        {detail.originals.map((o, i) => <li key={i}>{'error' in o ? o.error : <><a href={compOriginalUrl(kind, r.id, o.id)}>{o.filename}</a><span> · {o.employee_visible ? '本人可见' : '薪资办理依据'}</span></>}</li>)}
      </ul>
      <h4>修改、核准与停用轨迹</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th><th>修改前</th></tr></thead><tbody>
        {d.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{ACTIONS[x.action] ?? '补充依据'}</td><td>{x.actor?.display_name ?? '薪资办理'}</td><td>{x.reason ?? ''}</td>
          <td><details><summary>查看原方案</summary><p>{x.previous.fields.name} · {STATES[x.previous.status] ?? x.previous.status} · 原版本 {x.previous_version}</p>
            {(x.previous.fields.values ?? []).map((y) => <p key={y.component_code}>{y.component_code}：{y.unit_amount}</p>)}</details></td></tr>)}
      </tbody></table>
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取…</p> : <>
        <table className="business-table"><thead><tr><th>保存日期</th><th>原记录版本</th><th>查看范围</th><th>下载</th></tr></thead><tbody>
          {reports.items.length === 0 && <tr><td colSpan={4}>尚未保存报告。</td></tr>}
          {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td className="business-number">{x.source_version}</td><td>{x.audience === 'self' ? '本人方案' : '薪资办理'}</td>
            <td><a href={compReportUrl(kind, r.id, x.id, 'xlsx')}>Excel</a> · <a href={compReportUrl(kind, r.id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>
        <div className="actions">{reports.next && <button type="button" onClick={() => setCursor(reports.next!)}>更早的报告</button>}
          {cursor && <button type="button" onClick={() => setCursor('')}>返回最新报告</button>}</div>
      </>}
    </section>
  );
}

export function PeopleCompensation({ open, openReceipt }: { profile?: PeopleProfile; open?: { kind: CompKind; id?: string }; openReceipt?: (kind: string, id: string) => void }) {
  const [profile, setProfile] = useState<PeopleProfile | null>(null);
  const [kind, setKind] = useState<CompKind>(open?.kind ?? 'assignment');
  const [q, setQ] = useState('');
  const [draft, setDraft] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof compList>> | null>(null);
  const [selected, setSelected] = useState<{ kind: CompKind; id: string } | null>(open?.id ? { kind: open.kind, id: open.id } : null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => { compProfile().then(setProfile).catch((err) => setError(message(err))); }, []);
  const staff = Boolean(profile?.operator || profile?.reviewer);
  const kinds: CompKind[] = staff ? ['structure', 'tax_rule', 'assignment', 'calculation'] : ['assignment'];
  const shown = kinds.includes(kind) ? kind : 'assignment';
  const load = useCallback(async () => {
    if (!profile) return;
    try { setData(await compList(shown, { q })); setError(''); } catch (err) { setError(message(err)); }
  }, [profile, shown, q]);
  useEffect(() => { void load(); }, [load]);
  const lost = useCallback((text: string) => { setSelected(null); setNotice(text); }, []);
  return (
    <div className="movement-page people-compensation">
      <nav className="business-tabs" aria-label="薪资方案与测算">
        {kinds.map((x) => <button key={x} type="button" aria-pressed={shown === x} onClick={() => { setKind(x); setQ(''); setDraft(''); setSelected(null); setCreating(false); }}>{LABELS[x]}</button>)}
      </nav>
      <form className="business-search conduct-search" aria-label="查询薪资记录" onSubmit={(e) => { e.preventDefault(); setQ(draft.trim()); }}>
        <input aria-label="编号或名称" placeholder="编号或名称" maxLength={160} value={draft} onChange={(e) => setDraft(e.target.value)} />
        <button type="submit">查询</button>
        {profile?.operator && !creating && <button type="button" className="primary" onClick={() => { setSelected(null); setCreating(true); }}>新建{LABELS[shown]}</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {creating && <RecordForm key={shown} kind={shown} onCancel={() => setCreating(false)} onDone={async (id) => { setCreating(false); await load(); if (id) setSelected({ kind: shown, id }); }} />}
      {!data && !error && <p>正在读取薪资记录…</p>}
      {data && <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>编号</th><th>名称</th><th>生效期间或工资月</th><th>状态</th><th>核准版本</th></tr></thead>
        <tbody>
          {data.items.length === 0 && <tr><td colSpan={5}>没有记录。</td></tr>}
          {data.items.map((r) => <tr key={r.id} aria-selected={selected?.id === r.id}>
            <td><button type="button" className="link" onClick={() => setSelected({ kind: shown, id: r.id })}>{r.data.fields.code}</button></td>
            <td>{r.data.fields.name}</td>
            <td>{r.data.fields.period || (r.data.fields.starts_on ? `${r.data.fields.starts_on} 至 ${r.data.fields.ends_on}` : '按员工方案生效')}</td>
            <td><span className="biz-state" data-state={CHIP[r.data.status] ?? 'draft'}>{STATES[r.data.status] ?? r.data.status}</span></td>
            <td className="business-number">{r.approved_version || '尚未核准'}</td>
          </tr>)}
        </tbody>
      </table></div>}
      {data && (data.source_issues ?? []).length > 0 && <>
        <h4>历史来源待核对</h4>
        <table className="business-table"><thead><tr><th>编号</th><th>名称</th><th>状态</th><th>问题</th></tr></thead><tbody>
          {data.source_issues!.map((x, i) => <tr key={i}><td>{x.code}</td><td>{x.name || '待核对'}</td><td>{x.status || '待核对'}</td><td>{x.problem}</td></tr>)}</tbody></table>
      </>}
      {selected && <Detail key={selected.kind + selected.id} kind={selected.kind} id={selected.id} onReceipt={openReceipt}
        onOpen={(k, id) => { setKind(k); setSelected({ kind: k, id }); }} onChanged={load} onLost={lost} />}
    </div>
  );
}
