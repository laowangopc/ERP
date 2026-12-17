/** 流程模板：查看、编辑草稿、启用/复核/停用。
 *
 *  Hosted by web/workflows.js inside the classic #detail dialog. The host keeps the
 *  reads, the stale-dialog guards and the whole submit pipeline: the forms keep their
 *  ids (`wf-template-edit`, `wf-template-action`) and are submitted through the host's
 *  delegated `submit` listener, which locks the form, keeps one command key per
 *  attempt and reads the saved template back. The editor holds the definition in
 *  React state and hands the host the finished definition as `form.wfSpec`.
 *  Buttons that open other dialogs carry the host's `data-wf` contract. */
import { useLayoutEffect, useRef, useState } from 'react';

const DOMAINS: Record<string, string> = { finance: '财务', legal: '法务', people: '人力', admin: '行政' };
const TEMPLATE_STATES: Record<string, string> = { draft: '待核对', active: '已启用', retired: '已停用' };
const REVIEW_STATES: Record<string, string> = { missing: '需登记复核', overdue: '已逾期复核', due: '今日复核', upcoming: '未到复核日' };
const COMPARISONS: Record<string, string> = { eq: '等于', ne: '不等于', gt: '大于', gte: '大于或等于', lt: '小于', lte: '小于或等于' };
const MAX_ITEMS = 40;
const TERMS = 5;
/** Business actions that read one material as their input (离职日期 / 领用员工编号). */
const INPUT_ACTIONS = ['people.depart', 'admin.loan'];

export type MaterialKind = 'text' | 'date' | 'money' | 'file' | 'choice';
export interface Material { key: string; label: string; kind: MaterialKind | string; required: boolean; choices?: string[] }
export type Term = { material: string; equals: string } | { material: string; compare: string; value: string };
export type When = Term | { operator: 'all' | 'any'; conditions: Term[] } | null;
export interface Step {
  key: string; title: string; instructions: string; due_days: number; optional: boolean;
  depends_on: string[]; materials: string[]; action?: string | null; action_input?: string | null; when?: When;
}
export interface Definition {
  code: string; name: string; purpose: string; responsible?: string | null; policy_reference?: string | null;
  review_cycle_days?: number; materials: Material[]; steps: Step[]; [extra: string]: unknown;
}
export interface TemplateRow {
  id: string; version?: number;
  data: { status: string; revision: number; definition: Definition; governance?: { review_due?: string | null; reviewed_by?: string | null; reviewed_at?: string | null } };
}
export interface TemplateReview { template_id: string; state: string }

export const conditionTerms = (when: When | undefined): Term[] =>
  !when ? [] : 'conditions' in when ? when.conditions : [when];

export function conditionText(when: When | undefined, materials: Material[]): string {
  const terms = conditionTerms(when).map((term) => {
    const field = materials.find((m) => m.key === term.material);
    const label = field?.label || '材料';
    return 'equals' in term ? `${label}为“${term.equals}”` : `${label}${COMPARISONS[term.compare] || '符合'}“${term.value}”${field?.kind === 'money' ? '元' : ''}`;
  });
  return `仅当${terms.join(when && 'operator' in when && when.operator === 'any' ? '或' : '且')}时办理`;
}

function Action({ label, action, value = '', primary = false }: { label: string; action: string; value?: string; primary?: boolean }) {
  return <button type="button" data-wf={action} data-value={value} className={primary ? 'primary' : undefined}>{label}</button>;
}

/* ---------------------------------------------------------------- view */

export interface WorkflowTemplateViewProps { domain: string; template: TemplateRow; review?: TemplateReview | null }

export function WorkflowTemplateView({ domain, template, review }: WorkflowTemplateViewProps) {
  const d = template.data, spec = d.definition, governance = d.governance || {};
  const titleOf = (key: string) => spec.steps.find((step) => step.key === key)?.title ?? key;
  return (
    <>
      <p className="eyebrow">{DOMAINS[domain]} · 第 {d.revision} 版 · {TEMPLATE_STATES[d.status]}</p>
      <p>{spec.purpose}</p>
      <section className="note-block">
        <h3>SOP治理信息</h3>
        <p>责任人：{spec.responsible || '待指定'}</p>
        <p>制度依据：{spec.policy_reference || '未填写'}</p>
        <p>复核周期：{spec.review_cycle_days || 180} 天 · 下次复核：{governance.review_due || '启用后生成'}</p>
        {review && <p className={'small ' + (review.state === 'overdue' || review.state === 'missing' ? 'danger' : 'muted')}>复核状态：{REVIEW_STATES[review.state] || '待复核'}</p>}
        {governance.reviewed_by && <p className="small muted">最近核对：{governance.reviewed_by} · {governance.reviewed_at || ''}</p>}
      </section>
      <h3>材料要求</h3>
      <ul>
        {spec.materials.length ? spec.materials.map((m) => (
          <li key={m.key}>{m.label} · {m.required ? '结案前必填' : '选填'}{m.kind === 'choice' ? ' · 可选：' + (m.choices || []).join('、') : ''}</li>
        )) : <li>没有预设材料。</li>}
      </ul>
      <h3>办理步骤</h3>
      <ol className="wf-timeline">
        {spec.steps.map((step) => (
          <li key={step.key}>
            <h3>{step.title}{step.optional ? '（选办）' : ''}</h3>
            <p>{step.instructions}</p>
            <p className="small muted">
              开始后 {step.due_days} 天内办理{step.depends_on.length ? ' · 前置：' + step.depends_on.map(titleOf).join('、') : ''}{step.when ? ' · ' + conditionText(step.when, spec.materials) : ''}
            </p>
          </li>
        ))}
      </ol>
      <div className="form-footer">
        {d.status === 'draft' ? (
          <><Action label="修改草稿" action="edit-template" /><Action label="核对并启用" action="template-action" value="publish" primary /></>
        ) : (
          <>
            <Action label="建立新版本" action="revision" />
            {d.status === 'active' && <><Action label="登记本次复核" action="template-action" value="review" /><Action label="停用模板" action="template-action" value="retire" /></>}
          </>
        )}
      </div>
    </>
  );
}

/* ---------------------------------------------------------------- action */

const ACTION_COPY: Record<string, [string, string]> = {
  publish: ['核对并启用', '请核对材料、步骤和办理期限。启用新版后，旧版不再接受新事项；在办事项继续使用原版本。'],
  review: ['登记本次复核', '请重新核对当前模板、负责人和制度依据；登记复核只更新复核记录与下次复核日期，不会修改流程步骤或自动批准。'],
  retire: ['停用模板', '停用后不能按此模板新建办理，在办事项仍可继续。'],
};

export interface WorkflowTemplateActionProps { action: 'publish' | 'review' | 'retire'; template: TemplateRow }

/** Submitted by the host as `wf-template-action` (fields `note`, `confirmed`). */
export function WorkflowTemplateAction({ action, template }: WorkflowTemplateActionProps) {
  const [label, copy] = ACTION_COPY[action];
  return (
    <form id="wf-template-action" data-action={action}>
      <p>{template.data.definition.name} · 第 {template.data.revision} 版</p>
      <p className="note-block">{copy}</p>
      <label>{action === 'review' ? '本次复核说明' : '核对说明'}
        <textarea name="note" aria-label={action === 'review' ? '本次复核说明' : '核对说明'} required minLength={2} maxLength={1000} />
      </label>
      <label className="check"><input type="checkbox" name="confirmed" required />我已核对以上内容，确认记录本次操作。</label>
      <div className="form-footer"><button className="primary">{label}</button></div>
    </form>
  );
}

/* ---------------------------------------------------------------- editor */

type Mode = 'always' | 'single' | 'all' | 'any';
interface TermDraft { material: string; compare: string; value: string }
interface StepDraft extends Omit<Step, 'when'> { mode: Mode; terms: TermDraft[] }
interface Draft {
  code: string; name: string; purpose: string; responsible?: string | null; policy_reference?: string | null;
  review_cycle_days?: number; materials: Material[]; steps: StepDraft[]; [extra: string]: unknown;
}

const newKey = (prefix: string) => prefix + crypto.randomUUID().slice(0, 8);
const blankStep = (): StepDraft => ({ key: newKey('step_'), title: '', instructions: '', depends_on: [], materials: [], optional: false, due_days: 7, action: 'record', action_input: null, mode: 'always', terms: blankTerms() });
const blankTerms = (): TermDraft[] => Array.from({ length: TERMS }, () => ({ material: '', compare: 'choice', value: '' }));

function toDraft(spec: Definition): Draft {
  const copy = structuredClone(spec);
  return {
    ...copy,
    materials: copy.materials.map((m) => ({ ...m, choices: m.choices || [] })),
    steps: copy.steps.map((step) => {
      const { when, ...rest } = step;
      const terms = blankTerms();
      conditionTerms(when).slice(0, TERMS).forEach((term, j) => {
        terms[j] = 'equals' in term ? { material: term.material, compare: 'choice', value: term.equals } : { material: term.material, compare: term.compare, value: term.value };
      });
      const mode: Mode = !when ? 'always' : 'operator' in when ? when.operator : 'single';
      return { ...rest, action: rest.action || 'record', action_input: rest.action_input ?? null, mode, terms };
    }),
  };
}

/** The definition the host posts, built the way the classic editor read its form. */
export function toDefinition(draft: Draft): Definition {
  const { steps, ...rest } = structuredClone(draft);
  return {
    ...rest,
    responsible: (draft.responsible || '').trim() || null,
    policy_reference: (draft.policy_reference || '').trim() || null,
    review_cycle_days: Number(draft.review_cycle_days || 180),
    materials: rest.materials.map((m) => ({ ...m, choices: m.kind === 'choice' ? (m.choices || []).map((v) => v.trim()).filter(Boolean) : [] })),
    steps: steps.map(({ mode, terms, ...step }) => {
      const built: Term[] = terms.map((t) => (t.compare === 'choice' ? { material: t.material, equals: t.value } : { material: t.material, compare: t.compare, value: t.value }));
      const when: When = mode === 'single' ? (built[0].material ? built[0] : null)
        : mode === 'all' || mode === 'any' ? { operator: mode, conditions: built.filter((t) => t.material) } : null;
      return {
        ...step,
        due_days: Number(step.due_days),
        action: step.action || 'record',
        action_input: INPUT_ACTIONS.includes(step.action || '') ? step.action_input || null : null,
        when,
      };
    }),
  };
}

/** Comparisons a condition on this material kind may use. */
export function allowedComparisons(kind: string): string[] {
  if (kind === 'choice') return ['choice'];
  if (kind === 'money' || kind === 'date') return ['eq', 'ne', 'gt', 'gte', 'lt', 'lte'];
  return ['choice'];
}

const KINDS: [string, string][] = [['text', '文字'], ['date', '日期'], ['money', '金额'], ['file', '原件附件'], ['choice', '办理情况（分支选择）']];
const MODES: [Mode, string][] = [['always', '始终需要'], ['single', '满足一个条件'], ['all', '同时满足全部条件'], ['any', '满足任意一个条件']];
const COMPARE_OPTIONS: [string, string][] = [['choice', '办理情况为'], ['eq', '等于'], ['ne', '不等于'], ['gt', '大于'], ['gte', '大于或等于'], ['lt', '小于'], ['lte', '小于或等于']];

export interface WorkflowTemplateEditorProps {
  mode: 'new' | 'edit' | 'revision';
  spec: Definition;
  /** Step actions offered in this domain: [key, label], `record` first. */
  actions: [string, string][];
  /** Linked (finance, legal, admin purchase) templates only confirm recorded results: no action input. */
  linked: boolean;
}

type FormWithSpec = HTMLFormElement & { wfSpec?: Definition; _key?: string };

export function WorkflowTemplateEditor({ mode, spec, actions, linked }: WorkflowTemplateEditorProps) {
  const [draft, setDraft] = useState<Draft>(() => toDraft(spec));
  const [error, setError] = useState('');
  const formRef = useRef<FormWithSpec>(null);
  // The host's submit listener posts exactly what is on screen.
  useLayoutEffect(() => { if (formRef.current) formRef.current.wfSpec = toDefinition(draft); });

  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));
  // A structural change is a new attempt: drop the host's command key, as typing does.
  const restructured = () => { setError(''); if (formRef.current) delete formRef.current._key; };
  const setMaterial = (i: number, patch: Partial<Material>) => setDraft((d) => ({ ...d, materials: d.materials.map((m, j) => (j === i ? { ...m, ...patch } : m)) }));
  const setStep = (i: number, patch: Partial<StepDraft>) => setDraft((d) => ({ ...d, steps: d.steps.map((s, j) => (j === i ? { ...s, ...patch } : s)) }));
  const setTerm = (i: number, j: number, patch: Partial<TermDraft>) =>
    setDraft((d) => ({ ...d, steps: d.steps.map((s, k) => (k === i ? { ...s, terms: s.terms.map((t, n) => (n === j ? fixTerm({ ...t, ...patch }, d.materials) : t)) } : s)) }));
  const fixTerm = (t: TermDraft, materials: Material[]): TermDraft => {
    const kind = materials.find((m) => m.key === t.material)?.kind ?? '';
    const allowed = allowedComparisons(kind);
    return allowed.includes(t.compare) ? t : { ...t, compare: kind === 'money' || kind === 'date' ? 'gte' : 'choice' };
  };
  const toggle = (list: string[], value: string, on: boolean) => (on ? [...list.filter((v) => v !== value), value] : list.filter((v) => v !== value));

  const addMaterial = () => {
    if (draft.materials.length >= MAX_ITEMS) { setError('每份模板最多 40 项材料，请精简后保存。'); return; }
    restructured(); set({ materials: [...draft.materials, { key: newKey('field_'), label: '', kind: 'text', required: true, choices: [] }] });
  };
  const removeMaterial = (i: number) => {
    const key = draft.materials[i].key;
    restructured();
    set({
      materials: draft.materials.filter((_, j) => j !== i),
      steps: draft.steps.map((s) => ({
        ...s,
        materials: s.materials.filter((k) => k !== key),
        action_input: s.action_input === key ? null : s.action_input,
        ...(s.mode !== 'always' && s.terms.some((t) => t.material === key) ? { mode: 'always' as Mode, terms: blankTerms() } : {}),
      })),
    });
  };
  const addStep = () => {
    if (draft.steps.length >= MAX_ITEMS) { setError('每份模板最多 40 个步骤，请拆分流程。'); return; }
    restructured(); set({ steps: [...draft.steps, blankStep()] });
  };
  const removeStep = (i: number) => {
    const key = draft.steps[i].key;
    restructured(); set({ steps: draft.steps.filter((_, j) => j !== i).map((s) => ({ ...s, depends_on: s.depends_on.filter((k) => k !== key) })) });
  };

  const inputMaterials = draft.materials.filter((m) => m.kind === 'text' || m.kind === 'date');
  return (
    <form id="wf-template-edit" ref={formRef}>
      <label>模板编号
        <input aria-label="模板编号" value={draft.code} onChange={(e) => set({ code: e.target.value })} required pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){1,39}" readOnly={mode !== 'new'} />
      </label>
      <label>模板名称<input aria-label="模板名称" value={draft.name} onChange={(e) => set({ name: e.target.value })} required minLength={2} maxLength={100} /></label>
      <label>适用目的与范围<textarea aria-label="适用目的与范围" value={draft.purpose} onChange={(e) => set({ purpose: e.target.value })} required minLength={2} maxLength={1200} /></label>
      <section className="note-block">
        <h3>SOP治理信息</h3>
        <p className="small muted">每个启用版本都要有责任人；启用时会记录核对人和下次复核日期。周期不是法律保留期限。</p>
        <label>流程负责人<input aria-label="流程负责人" value={draft.responsible || ''} onChange={(e) => set({ responsible: e.target.value })} required minLength={1} maxLength={120} /></label>
        <label>制度或依据编号（可选）<input aria-label="制度或依据编号（可选）" value={draft.policy_reference || ''} onChange={(e) => set({ policy_reference: e.target.value })} maxLength={240} /></label>
        <label>复核周期（天）
          <input aria-label="复核周期（天）" type="number" min={1} max={3650} required value={draft.review_cycle_days ?? 180} onChange={(e) => set({ review_cycle_days: e.target.value === '' ? ('' as unknown as number) : Number(e.target.value) })} />
        </label>
      </section>

      <h3>材料清单</h3>
      <div className="wf-editor-list">
        {draft.materials.map((m, i) => (
          <fieldset key={m.key}>
            <legend>材料 {i + 1}</legend>
            <label>材料名称<input aria-label="材料名称" value={m.label} onChange={(e) => setMaterial(i, { label: e.target.value })} required minLength={2} maxLength={80} /></label>
            <label>填写类型
              <select aria-label="填写类型" value={m.kind} onChange={(e) => {
                const kind = e.target.value;
                setDraft((d) => {
                  const materials = d.materials.map((x, j) => (j === i ? { ...x, kind, required: kind === 'choice' ? true : x.required } : x));
                  return { ...d, materials, steps: d.steps.map((s) => ({ ...s, terms: s.terms.map((t) => fixTerm(t, materials)) })) };
                });
              }}>
                {KINDS.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            <label className="check"><input type="checkbox" checked={m.required} onChange={(e) => setMaterial(i, { required: e.target.checked })} />结案前必须填写</label>
            {m.kind === 'choice' && (
              <label>办理情况选项（每行一个）
                <textarea aria-label="办理情况选项（每行一个）" maxLength={1000} value={(m.choices || []).join('\n')} onChange={(e) => setMaterial(i, { choices: e.target.value.split(/\r?\n/) })} />
              </label>
            )}
            <button type="button" onClick={() => removeMaterial(i)}>移除此材料</button>
          </fieldset>
        ))}
      </div>
      <button type="button" onClick={addMaterial}>增加材料</button>

      <h3 className="section-gap">步骤与要求</h3>
      <p className="small muted">前置步骤和本步材料可以多选；不选前置步骤表示可以直接开始。</p>
      {draft.steps.map((step, i) => {
        const others = draft.steps.filter((p) => p.key !== step.key);
        return (
          <fieldset className="section-gap" key={step.key} aria-label={'步骤 ' + (i + 1)}>
            <legend>步骤 {i + 1}</legend>
            <label>步骤名称<input aria-label="步骤名称" value={step.title} onChange={(e) => setStep(i, { title: e.target.value })} required minLength={2} maxLength={100} /></label>
            <label>办理及完成要求<textarea aria-label="办理及完成要求" value={step.instructions} onChange={(e) => setStep(i, { instructions: e.target.value })} required minLength={2} maxLength={1200} /></label>
            <div className="field-grid">
              <label>开始后多少天内办理
                <input aria-label="开始后多少天内办理" type="number" min={0} max={3650} required value={step.due_days} onChange={(e) => setStep(i, { due_days: e.target.value === '' ? ('' as unknown as number) : Number(e.target.value) })} />
              </label>
              <label className="check"><input type="checkbox" checked={step.optional} onChange={(e) => setStep(i, { optional: e.target.checked })} />不适用时允许说明原因并跳过</label>
            </div>
            <div className="field-grid">
              <div>
                <p>前置步骤</p>
                {others.length ? others.map((p) => (
                  <label className="check" key={p.key}>
                    <input type="checkbox" checked={step.depends_on.includes(p.key)} onChange={(e) => setStep(i, { depends_on: toggle(step.depends_on, p.key, e.target.checked) })} />{p.title || '未命名步骤'}
                  </label>
                )) : <p className="small muted">没有其他步骤</p>}
              </div>
              <div>
                <p>本步必需材料</p>
                {draft.materials.length ? draft.materials.map((m) => (
                  <label className="check" key={m.key}>
                    <input type="checkbox" checked={step.materials.includes(m.key)} onChange={(e) => setStep(i, { materials: toggle(step.materials, m.key, e.target.checked) })} />{m.label || '未命名材料'}
                  </label>
                )) : <p className="small muted">没有材料</p>}
              </div>
            </div>
            <label>何时需要这一步
              <select aria-label="何时需要这一步" value={step.mode} onChange={(e) => setStep(i, { mode: e.target.value as Mode })}>
                {MODES.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            {step.terms.map((term, j) => {
              if (step.mode === 'always' || (step.mode === 'single' && j > 0)) return null;
              const kind = draft.materials.find((m) => m.key === term.material)?.kind ?? '';
              const allowed = allowedComparisons(kind);
              return (
                <div className="field-grid" key={j} data-condition-row={j}>
                  <label>条件 {j + 1} 的材料
                    <select aria-label={`条件 ${j + 1} 的材料`} value={term.material} onChange={(e) => setTerm(i, j, { material: e.target.value })}>
                      <option value="">{j < 2 ? '请选择' : '不增加'}</option>
                      {draft.materials.map((m) => <option key={m.key} value={m.key}>{m.label || '未命名材料'}</option>)}
                    </select>
                  </label>
                  <label>比较方式
                    <select aria-label={`条件 ${j + 1} 的比较方式`} value={term.compare} onChange={(e) => setTerm(i, j, { compare: e.target.value })}>
                      {COMPARE_OPTIONS.map(([key, name]) => <option key={key} value={key} disabled={!allowed.includes(key)}>{name}</option>)}
                    </select>
                  </label>
                  <label>比较值
                    <input aria-label={`条件 ${j + 1} 的比较值`} maxLength={80} value={term.value} onChange={(e) => setTerm(i, j, { value: e.target.value })}
                      placeholder={kind === 'date' ? '例如 2026-09-24' : kind === 'money' ? '例如 200.00' : '与办理情况选项完全一致'} />
                  </label>
                </div>
              );
            })}
            {step.mode !== 'always' && (
              <p className="small muted">选择必填的办理情况、金额或日期材料，再填写对应选项或比较值。组合条件为 2—5 项；条件未确定时不会放行步骤或发送提醒。</p>
            )}
            <label>确认完成时执行
              <select aria-label="确认完成时执行" value={step.action || 'record'} onChange={(e) => setStep(i, { action: e.target.value })}>
                {actions.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
              </select>
            </label>
            {!linked && (
              <label>动作所用材料（离职日期或领用员工编号）
                <select aria-label="动作所用材料（离职日期或领用员工编号）" value={step.action_input || ''} onChange={(e) => setStep(i, { action_input: e.target.value || null })}>
                  <option value="">不需要</option>
                  {inputMaterials.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
                </select>
              </label>
            )}
            <p className="small muted">
              {linked ? '核对只记录已发生的业务结果。关联模板须保留完整必办步骤及先后顺序，不能省略或设为选办。' : '更新台账后不能直接撤销此步；纠正需另建事项保留原结果。'}
            </p>
            {draft.steps.length > 1 && <button type="button" onClick={() => removeStep(i)}>移除此步骤</button>}
          </fieldset>
        );
      })}
      <div className="detail-actions"><button type="button" onClick={addStep}>增加步骤</button></div>
      {error && <p className="react-error" role="alert">{error}</p>}
      <div className="form-footer"><button className="primary" type="submit">保存草稿</button></div>
    </form>
  );
}
