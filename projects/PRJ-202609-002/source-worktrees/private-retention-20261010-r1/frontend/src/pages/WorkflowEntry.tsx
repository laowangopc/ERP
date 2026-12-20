// 流程审批 › 从会议、续期、采购台账进入时的选择页：同一对象有多个办理记录时列出供选择，
// 尚未启用对应模板时说明先查看参考模板。web/workflows.js decides which case to open and
// every text; buttons keep data-wf/data-value for the host's click listener.
import { Button, type CaseButton } from './WorkflowCase';

export interface WorkflowEntryProps {
  lead: string;
  records: { key: string; title: string; status: string; button: CaseButton }[];
  footer: CaseButton[];
}

export function WorkflowEntry({ lead, records, footer }: WorkflowEntryProps) {
  return (
    <>
      <p>{lead}</p>
      {records.map(record => (
        <article className="record" key={record.key}>
          <div className="record-main">
            <p className="record-title">{record.title}</p>
            <p>{record.status}</p>
          </div>
          <Button {...record.button} />
        </article>
      ))}
      {footer.length ? <div className="form-footer">{footer.map((button, index) => <Button key={index} {...button} />)}</div> : null}
    </>
  );
}
