// 流程审批 › 当时留存资料 (人员当时确认资料、人力当时核对资料、资产当时办理资料).
// web/workflows.js reads the history, checks it still belongs to the open case and builds
// every text here; this page only lays it out. Download buttons keep data-wf/data-case/
// data-value/data-filename, so the host's click listener still owns every download.
import { Button, type CaseButton } from './WorkflowCase';

export interface HistoryOriginal { wf: string; caseId: string; id: string; filename: string; label: string }

export interface HistoryCard {
  key: string;
  title: string;
  /** "姓名 · 办理人" before the time. */
  meta: string;
  at: string;
  /** Shown when this record was superseded by a later re-check or re-binding. */
  previous: string | null;
  note: string;
  summary: string;
  /** Plain paragraphs (人力核对的当时决定), then an optional small remark. */
  facts: string[];
  factsNote: string | null;
  /** 办理前 / 办理后 summaries. */
  sections: { heading: string; rows: [string, string][] }[];
  remarks: string[];
  materials: { label: string; value: string }[];
  /** null: list the originals without a heading. */
  originalsHeading: string | null;
  originals: HistoryOriginal[];
  /** Shown instead of an empty list; null shows the (empty) list. */
  originalsEmpty: string | null;
}

export interface WorkflowHistoryProps {
  eyebrow: string;
  lead: string;
  small: string;
  missing: string | null;
  cards: HistoryCard[];
  footnote: string;
  footer: CaseButton[];
}

function Summary({ rows }: { rows: [string, string][] }) {
  return (
    <dl className="summary">
      {rows.map(([label, value]) => [<dt key={label + ':t'}>{label}</dt>, <dd key={label + ':d'}>{value}</dd>])}
    </dl>
  );
}

function Card({ card }: { card: HistoryCard }) {
  const list = card.originals.length || card.originalsEmpty === null;
  return (
    <li>
      <h3>{card.title}</h3>
      <p>{card.meta} · <time>{card.at}</time></p>
      {card.previous ? <p className="small muted">{card.previous}</p> : null}
      <p className="wf-evidence">{card.note}</p>
      <details>
        <summary>{card.summary}</summary>
        {card.facts.map((text, index) => <p key={'f' + index}>{text}</p>)}
        {card.factsNote ? <p className="small">{card.factsNote}</p> : null}
        {card.sections.length ? (
          <div className="field-grid">
            {card.sections.map(section => (
              <section key={section.heading}><h4>{section.heading}</h4><Summary rows={section.rows} /></section>
            ))}
          </div>
        ) : null}
        {card.remarks.map((text, index) => <p className="small" key={'r' + index}>{text}</p>)}
        {card.materials.length ? (
          <>
            <h4>当时步骤材料</h4>
            {card.materials.map((field, index) => <p className="small" key={index}><strong>{field.label}：</strong>{field.value}</p>)}
          </>
        ) : null}
        {card.originalsHeading ? <h4>{card.originalsHeading}</h4> : null}
        {list ? (
          <ul>
            {card.originals.map(item => (
              <li key={item.id}>
                <button type="button" data-wf={item.wf} data-case={item.caseId} data-value={item.id} data-filename={item.filename}>下载 {item.label}</button>
              </li>
            ))}
          </ul>
        ) : <p className="small muted">{card.originalsEmpty}</p>}
      </details>
    </li>
  );
}

export function WorkflowHistory({ eyebrow, lead, small, missing, cards, footnote, footer }: WorkflowHistoryProps) {
  return (
    <>
      <section className="wf-case-intro">
        <p className="eyebrow">{eyebrow}</p>
        <p>{lead}</p>
        <p className="small">{small}</p>
      </section>
      {missing ? <p className="note-block">{missing}</p> : null}
      <ol className="wf-timeline">{cards.map(card => <Card key={card.key} card={card} />)}</ol>
      <p className="small muted section-gap">{footnote}</p>
      <div className="form-footer">{footer.map((button, index) => <Button key={index} {...button} />)}</div>
    </>
  );
}
