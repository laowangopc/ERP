/** The forms opened from 办理详情 (流程审批): record/skip/reopen a step, pause/cancel/close/reopen
 *  a case, adjust a deadline, upload an original, change materials or the linked record,
 *  register and handle incidents, give and handle template feedback.
 *
 *  Mounted by web/workflows.js into #dialog-body. The host describes each form (caseForm()
 *  and friends): its id and data-* attributes, notes, fields and buttons. The host's delegated
 *  submit listener reads the form by id, FormData and dataset and owns locking, the command
 *  key, duplicate prevention and the saved-case continuation; buttons keep `data-wf`. */
import { Button, type CaseButton } from './WorkflowCase';
import { MaterialFields, type Choice, type MaterialFieldsProps } from './WorkflowNewCase';

export type CaseFormField =
  | { kind: 'textarea'; name: string; label: string; required?: boolean; minLength?: number; maxLength?: number; placeholder?: string }
  | { kind: 'input'; name: string; label: string; type: string; required?: boolean; value?: string }
  | { kind: 'select'; name: string; label: string; required?: boolean; placeholder?: string; options: Choice[]; value?: string }
  | { kind: 'file'; name: string; label: string; required?: boolean; accept?: string }
  | { kind: 'note'; text: string; block?: boolean }
  | ({ kind: 'materials' } & MaterialFieldsProps);

export interface WorkflowCaseFormProps {
  /** Form id read by the submit listener; null for a read-only choice (处理流程反馈). */
  id: string | null;
  /** data-* attributes, e.g. { action, step } or { incident, 'case-version' }. */
  data?: Record<string, string>;
  notes: { text: string; block?: boolean }[];
  fields: CaseFormField[];
  /** true: the standard confirmation; a string: its own wording; false: none. */
  confirm: boolean | string;
  testCheck: boolean;
  submit?: string;
  actions: CaseButton[];
  /** Legal evidence cases: the host refuses the submit when the case or its source changed. */
  documentCheck: { domain: string; caseId: string; version: string; fingerprint: string | null } | null;
}

const CONFIRM = '我已核对以上内容，确认记录本次操作。';

function Field({ field }: { field: CaseFormField }) {
  switch (field.kind) {
    case 'textarea':
      return (
        <label>{field.label}
          <textarea name={field.name} aria-label={field.label} required={field.required} minLength={field.minLength} maxLength={field.maxLength} placeholder={field.placeholder} />
        </label>
      );
    case 'input':
      return <label>{field.label}<input name={field.name} aria-label={field.label} type={field.type} required={field.required} defaultValue={field.value} /></label>;
    case 'select':
      return (
        <label>{field.label}
          <select name={field.name} aria-label={field.label} required={field.required} defaultValue={field.value ?? (field.placeholder === undefined ? field.options[0]?.value : '')}>
            {field.placeholder !== undefined && <option value="">{field.placeholder}</option>}
            {field.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
      );
    case 'file':
      return <label>{field.label}<input type="file" name={field.name} aria-label={field.label} required={field.required} accept={field.accept} /></label>;
    case 'note':
      return <p className={field.block ? 'note-block' : 'small muted'}>{field.text}</p>;
    case 'materials': {
      const { kind: _kind, ...props } = field;
      return <MaterialFields {...props} />;
    }
  }
}

export function WorkflowCaseForm(props: WorkflowCaseFormProps) {
  const body = <>
    {props.notes.map((note, i) => <p key={'n' + i} className={note.block ? 'note-block' : undefined}>{note.text}</p>)}
    {props.fields.map((field, i) => <Field key={'f' + i} field={field} />)}
    {props.testCheck && <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label>}
    {props.confirm !== false && <label className="check"><input type="checkbox" name="confirmed" required />{props.confirm === true ? CONFIRM : props.confirm}</label>}
    <div className="form-footer">
      {props.submit && <button className="primary">{props.submit}</button>}
      {props.actions.map((button, i) => <Button key={i} {...button} />)}
    </div>
  </>;
  if (!props.id) return <div>{body}</div>;
  const data = Object.fromEntries(Object.entries(props.data || {}).map(([key, value]) => ['data-' + key, value]));
  const doc = props.documentCheck;
  return (
    <form id={props.id} {...data}
      data-doc-domain={doc?.domain} data-doc-case={doc?.caseId} data-doc-case-version={doc?.version} data-doc-fingerprint={doc?.fingerprint ?? undefined}>
      {body}
    </form>
  );
}
