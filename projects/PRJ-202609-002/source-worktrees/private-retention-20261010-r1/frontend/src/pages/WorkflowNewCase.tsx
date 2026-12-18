/** 新建办理：选模板、选办理对象、填写本次材料。
 *
 *  Hosted by web/workflows.js inside the classic #detail dialog. The host reads the
 *  subjects, eligible employees and seal requests (with its stale-dialog guards) and
 *  passes ready-made choices; it also submits the form: the form keeps the id
 *  `wf-create` and the field names `title`, `subject_id`, `m-<material>` and
 *  `synthetic`, read by the host's delegated submit listener. */
import { useEffect, useRef, useState } from 'react';

export interface Choice { value: string; label: string }
export interface NewCaseMaterial { key: string; label: string; kind: string; required: boolean; choices?: string[] }
/** A material answered by choosing a record instead of typing (在职员工, 用印申请). */
export interface MaterialInput { label: string; placeholder: string; options: Choice[]; selected?: string }
/** Asset repair: 送修批准原件 is chosen from the selected asset's originals. */
export interface RepairOriginals { key: string; label: string; selected?: string }

export interface WorkflowNewCaseProps {
  templates: Choice[];
  templateId: string;
  materials: NewCaseMaterial[];
  /** 办理对象 for templates whose steps update a ledger; null when the template only records. */
  subject: { placeholder: string; options: Choice[]; selected: string } | null;
  note: string | null;
  inputs: Record<string, MaterialInput>;
  repairOriginals?: RepairOriginals | null;
  loadRepairOriginals?: (subjectId: string) => Promise<Choice[] | null>;
  testCheck: boolean;
  /** Legal evidence templates: the host refuses the submit if the template changed meanwhile. */
  documentCheck?: { domain: string; templateId: string; templateVersion: string } | null;
  onTemplate: (id: string) => void;
}

const suffix = (m: NewCaseMaterial, choice = false) => (m.required ? (choice ? '（结案前必选）' : '（结案前必填）') : '（选填）');

function RepairOriginal({ label, name, subjectId, load, selected = '' }: { label: string; name: string; subjectId: string; load?: WorkflowNewCaseProps['loadRepairOriginals']; selected?: string }) {
  const [options, setOptions] = useState<Choice[]>([]);
  const [error, setError] = useState('');
  const seq = useRef(0);
  useEffect(() => {
    const n = ++seq.current;
    setOptions([]); setError('');
    if (!subjectId || !load) return;
    load(subjectId).then(
      (rows) => { if (n === seq.current && rows) setOptions(rows); },
      () => { if (n === seq.current) setError('批准原件未读取，请检查连接并重新选择资产。'); },
    );
  }, [subjectId, load]);
  return (
    <>
      <label>{label}
        <select name={name} aria-label={label} defaultValue={options.some((o) => o.value === selected) ? selected : ''} key={subjectId + ':' + options.length}>
          <option value="">{subjectId ? '请选择本资产批准原件' : '先选择要维修的资产'}</option>
          {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </label>
      {error && <p className="react-error" role="alert">{error}</p>}
    </>
  );
}

export interface MaterialFieldsProps {
  materials: NewCaseMaterial[];
  /** Current values (补充或修改材料); empty for a new case. */
  values?: Record<string, string>;
  inputs: Record<string, MaterialInput>;
  repairOriginals?: RepairOriginals | null;
  /** The asset whose approval originals are offered (new case: the chosen 办理对象). */
  subjectId: string;
  loadRepairOriginals?: (subjectId: string) => Promise<Choice[] | null>;
}

/** The `m-<material>` fields shared by 新建办理 and 补充或修改材料. */
export function MaterialFields({ materials, values = {}, inputs, repairOriginals, subjectId, loadRepairOriginals }: MaterialFieldsProps) {
  return (
    <div className="field-grid">
      {materials.map((m) => {
        const name = 'm-' + m.key;
        const value = values[m.key] ?? '';
        if (m.kind === 'file') return <p className="note-block" key={m.key}>{m.label}：建立记录后上传原件。</p>;
        if (repairOriginals?.key === m.key) {
          return <RepairOriginal key={m.key} label={repairOriginals.label} name={name} subjectId={subjectId} load={loadRepairOriginals} selected={repairOriginals.selected} />;
        }
        const input = inputs[m.key];
        if (input) {
          return (
            <label key={m.key}>{input.label}
              <select name={name} aria-label={input.label} defaultValue={input.selected ?? ''}>
                <option value="">{input.placeholder}</option>
                {input.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </label>
          );
        }
        const label = m.label + suffix(m, m.kind === 'choice');
        if (m.kind === 'choice') {
          return (
            <label key={m.key}>{label}
              <select name={name} aria-label={label} defaultValue={value}>
                <option value="">请选择办理情况</option>
                {(m.choices || []).map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
          );
        }
        if (m.kind === 'text') return <label key={m.key}>{label}<textarea name={name} aria-label={label} maxLength={4000} defaultValue={value} /></label>;
        return (
          <label key={m.key}>{label}
            <input name={name} aria-label={label} type={m.kind === 'date' ? 'date' : 'number'} defaultValue={value} {...(m.kind === 'money' ? { min: 0, step: '0.01' } : {})} />
          </label>
        );
      })}
    </div>
  );
}

export function WorkflowNewCase(props: WorkflowNewCaseProps) {
  const { subject, inputs, repairOriginals } = props;
  const [subjectId, setSubjectId] = useState(subject?.selected ?? '');
  const doc = props.documentCheck;
  return (
    <form id="wf-create" data-doc-domain={doc?.domain} data-doc-template={doc?.templateId} data-doc-version={doc?.templateVersion}>
      {subject && (
        <label>办理对象
          <select name="subject_id" aria-label="办理对象" required value={subjectId} onChange={(e) => setSubjectId(e.target.value)}>
            <option value="">{subject.placeholder}</option>
            {subject.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
      )}
      {props.note && <p className="note-block">{props.note}</p>}
      <label>适用模板
        <select id="wf-case-template" aria-label="适用模板" value={props.templateId} onChange={(e) => props.onTemplate(e.target.value)}>
          {props.templates.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
        </select>
      </label>
      <label>本次事项名称
        <input name="title" aria-label="本次事项名称" required minLength={2} maxLength={160} placeholder="例如：九月办公电脑采购" />
      </label>
      <p className="small muted">材料可以先留空，保存后会显示待补项。切换模板会重新开始填写。</p>
      <MaterialFields materials={props.materials} inputs={inputs} repairOriginals={repairOriginals} subjectId={subjectId} loadRepairOriginals={props.loadRepairOriginals} />
      {props.testCheck && <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label>}
      <div className="form-footer"><button className="primary">建立办理记录</button></div>
    </form>
  );
}
