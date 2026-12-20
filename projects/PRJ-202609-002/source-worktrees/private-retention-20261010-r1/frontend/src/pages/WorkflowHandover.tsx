// 流程审批 › 月度财务交接核对。web/workflows.js reads the handover and the finance entry,
// builds every text and remounts this page when the finance link has been checked.
import { Button, type CaseButton } from './WorkflowCase';

export type HandoverLink =
  | { state: 'loading' }
  | { state: 'open'; href: string }
  | { state: 'message'; text: string };

export interface WorkflowHandoverProps {
  eyebrow: string;
  recipient: string;
  problems: string[];
  link: HandoverLink;
  rounds: { number: number; sent: string; receive: string; accept: string; pkg: string }[];
  roundsEmpty: string;
  issues: { question: string; status: string; answers: string[] }[];
  issuesEmpty: string;
  history: { text: string; meta: string }[];
  footer: CaseButton[];
}

function Link({ link }: { link: HandoverLink }) {
  if (link.state === 'loading') return <p role="status">正在检查财务入口…</p>;
  if (link.state === 'message') return <p>{link.text}</p>;
  return (
    <>
      <a className="link-button" target="_blank" rel="noopener noreferrer" href={link.href}>打开财务交接页 ↗</a>
      <p className="small muted">财务页需单独登录。办理后关闭该标签页，返回这里刷新。</p>
    </>
  );
}

export function WorkflowHandover(props: WorkflowHandoverProps) {
  const { eyebrow, recipient, problems, link, rounds, roundsEmpty, issues, issuesEmpty, history, footer } = props;
  return (
    <>
      <p className="eyebrow">{eyebrow}</p>
      <h3>{recipient}</h3>
      <p className="note-block">这里核对已登记的交接事实。交付、签收、退回及补件请在财务交接页办理，再返回流程确认。</p>
      {problems.map((problem, index) => <p className="note-block" role="status" key={index}>{problem}</p>)}
      <div id="handover-native-link"><Link link={link} /></div>
      <h3 className="section-gap">每次交付与接收</h3>
      <ol className="wf-timeline">
        {rounds.length ? rounds.map(round => (
          <li key={round.number}>
            <h3>第 {round.number} 次交付</h3>
            <p>交付：{round.sent}</p>
            <p>签收：{round.receive}</p>
            <p>最终接收：{round.accept}</p>
            <p className="small muted">本次月包：{round.pkg}</p>
          </li>
        )) : <li>{roundsEmpty}</li>}
      </ol>
      <h3>退回与补件</h3>
      {issues.length ? issues.map((issue, index) => (
        <section className="note-block" key={index}>
          <p>{issue.question}</p>
          <p>{issue.status}</p>
          {issue.answers.map((answer, n) => <p key={n}>{answer}</p>)}
        </section>
      )) : <p>{issuesEmpty}</p>}
      <h3 className="section-gap">办理历史</h3>
      <ol className="wf-history">
        {history.map((item, index) => <li key={index}>{item.text}<small>{item.meta}</small></li>)}
      </ol>
      <div className="form-footer">{footer.map((button, index) => <Button key={index} {...button} />)}</div>
    </>
  );
}
