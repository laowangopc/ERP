// 流程审批 › 人力事项的制度关联 (web/people_policy_workflow.js).
// The host reads the current policies and each policy's checked original, guards every
// continuation, adds/removes the pending links and sends the save. These pages only lay the
// data out: buttons keep data-hrlinks/data-value and forms keep the ids hr-links-add /
// hr-links-save and the field names policy_id, clause, step, map-<n>, reason, confirmed.
// 'workflow-policy-fields' is mounted by the host into #hr-links-fields once the chosen
// policy's original has been read; picking the clause and step is local to that page.
import { useState } from 'react';
import type { Choice } from './WorkflowNewCase';

export interface HrButton { label: string; action: string; value?: string }

export function HrAction({ label, action, value = '' }: HrButton) {
  return <button type="button" data-hrlinks={action} data-value={value}>{label}</button>;
}

export interface PolicyLink { title: string; materials: string }

export interface WorkflowPolicyLinksProps {
  links: PolicyLink[];
  policies: Choice[];
}

function Select({ label, name, options, onChange, value }: { label: string; name: string; options: Choice[]; value?: string; onChange?: (value: string) => void }) {
  return (
    <label>{label}
      <select name={name} required {...(onChange ? { value, onChange: e => onChange(e.target.value) } : { defaultValue: '' })}>
        <option value="">请选择</option>
        {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}

export function WorkflowPolicyLinks({ links, policies }: WorkflowPolicyLinksProps) {
  return (
    <>
      <p>请对照制度原文，选择适用步骤及对应材料。系统只检查你登记的要求，不判断制度是否适用于员工个案。材料不合适时，请先改版流程。</p>
      <h3>本次准备保存的关联</h3>
      <div>
        {links.length ? links.map((link, index) => (
          <section className="note-block" key={index}>
            <p>{link.title}</p>
            <p className="small">{link.materials}</p>
            <HrAction label="从本次关联中移除" action="remove" value={String(index)} />
          </section>
        )) : <p>尚未选择关联。移除全部关联后仍需说明原因并确认保存。</p>}
      </div>
      {/* The host writes save progress and recovery buttons here. */}
      <div id="hr-links-recovery" role="status" />
      <form id="hr-links-add">
        <Select label="选择当前制度" name="policy_id" options={policies} />
        <div id="hr-links-fields" />
        <div className="form-footer"><button>加入本次关联（尚未保存）</button></div>
      </form>
      <form id="hr-links-save" className="section-gap">
        <p className="note-block">保存将替换本事项的全部制度关联，并使已记录的可回退步骤重新核对。已更新实际业务台账的步骤不能直接退回；改动需另建纠正事项。尚未保存的选择关闭窗口后不会生效。</p>
        <label>关联或调整原因<textarea name="reason" minLength={2} maxLength={1000} required /></label>
        <label className="check"><input type="checkbox" name="confirmed" required />我已核对以上内容，确认记录本次操作。</label>
        <div className="form-footer"><button className="primary">确认保存制度关联</button><HrAction label="返回办理记录" action="back" /></div>
      </form>
    </>
  );
}

export interface PolicyFieldsProps {
  clauses: { value: string; label: string; text: string; materials: string[] }[];
  steps: { value: string; label: string; fields: Choice[] }[];
}

export function PolicyFields({ clauses, steps }: PolicyFieldsProps) {
  const [clauseId, setClause] = useState('');
  const [stepId, setStep] = useState('');
  const clause = clauses.find(c => c.value === clauseId);
  const step = steps.find(s => s.value === stepId);
  return (
    <>
      <Select label="原文条目" name="clause" options={clauses} value={clauseId} onChange={setClause} />
      <Select label="适用办理步骤" name="step" options={steps} value={stepId} onChange={setStep} />
      <div id="hr-links-mapping">
        {!clause || !step ? <p className="small muted">请先选择制度条目和办理步骤。</p> : (
          <>
            <p className="note-block">{clause.text}</p>
            {/* key: a different clause or step starts its mapping afresh. */}
            {clause.materials.map((name, index) => <Select key={clauseId + ':' + stepId + ':' + index} label={'“' + name + '”对应的流程材料'} name={'map-' + index} options={step.fields} />)}
            {clause.materials.length > 0 && !step.fields.length ? <p className="note-block">本步骤未设置材料项目。请先改版流程模板，不要把其他项目当作这项材料。</p> : null}
          </>
        )}
      </div>
    </>
  );
}
