// 费用报销 (web/reimbursements.js). The host reads, decides, words and writes; these pages lay the
// data out. Buttons keep data-exp / data-id, forms keep their exp-* ids and field names. What the
// host learns while a form is open (new lines, invoice or 收付款 search results) arrives via `attach`.
import { useEffect, useState } from 'react';
import { Common, Originals, TextArea, type EvidenceItem, type Original } from './Cashbook';
import { Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

export interface ExpButton { label: string; action: string; id?: string }
const Act = ({ label, action, id = '' }: ExpButton) => <button type="button" data-exp={action} data-id={id}>{label}</button>;
const acts = (list: ExpButton[]) => list.map((b, i) => <Act key={i} {...b} />);
type Option = [string, string];
const options = (list: Option[]) => list.map(([value, label]) => <option key={value} value={value}>{label}</option>);
/** Hands the open form's update functions to the host; returns the matching release. */
type Attach<V> = (view: V) => () => void;

export interface ReimbursementsProps { filters: Option[]; filter: string; query: string; rows: { id: string; title: string; meta: string; money: string }[] }

export function Reimbursements({ filters, filter, query, rows }: ReimbursementsProps) {
  return <>
    <section className="wf-controls">
      <label>报销状态<select id="exp-filter" aria-label="报销状态" defaultValue={filter}>{options(filters)}</select></label>
      <label>搜索报销人、名称或编号<input name="query" id="exp-query" maxLength={160} defaultValue={query} /></label>
      <Act label="查找报销" action="search" />
    </section>
    <section className="panel"><div className="panel-heading"><h2>费用申请与办理结果</h2><span>{rows.length} 项</span></div>
      {rows.length ? rows.map(row => (
        <article key={row.id} className="record"><div className="record-main"><p className="record-title">{row.title}</p><p>{row.meta}</p><p>{row.money}</p></div>
          <Act label="核对报销" action="open" id={row.id} /></article>
      )) : <div className="empty"><h3>当前没有这类报销</h3><p>可新增自己或员工的费用申请，也可切换状态查看历史。</p></div>}
    </section>
  </>;
}

export interface Review { rows: Rows; decisions: { title: string; reason: string }[] }
const ReviewDetails = ({ review }: { review: Review }) => <>
  <Summary rows={review.rows} />
  {review.decisions.map((d, i) => <article key={i} className="wf-material"><h4>{d.title}</h4><p>{d.reason}</p></article>)}
</>;

export interface DuplicateCheck {
  status: string; warnings: string[]; current: Review | null; approved: Review | null; blocked: boolean;
  candidates: { title: string; money: string; reference: string; shared: boolean; id: string }[];
}
function Duplicates({ status, warnings, current, approved, blocked, candidates }: DuplicateCheck) {
  return (
    <section className="section-gap"><h3>费用来源与重复核对</h3><p>{status}</p>
      {warnings.map((t, i) => <p key={i} className="note-block">{t}</p>)}
      {current ? <ReviewDetails review={current} /> : null}
      {approved ? <details><summary>此前批准时采用的核对意见（仅历史）</summary><ReviewDetails review={approved} /></details> : null}
      {candidates.map((v, i) => (
        <article key={i} className="wf-material"><h4>{v.title}</h4><p>{v.money}</p>{v.reference ? <p>交易／行程编号：{v.reference}</p> : null}
          {v.shared ? <p>两项费用的原始依据内容相同，请核对是否为同一笔费用。</p> : null}<Act label="查看对照报销" action="open" id={v.id} /></article>
      ))}
      {blocked ? <p>如需更新来源核对，请先退回修改；已发生付款和旧批准仍会保留。</p> : null}
    </section>
  );
}

export interface ReimbursementProps {
  status: string; code: string; claimant: string; purpose: string; dates: string; rows: Rows; problems: string[];
  /** Opened from a workflow: offer the way back to it. */
  workflow: boolean; actions: ExpButton[]; archive: string | null;
  lines: { title: string; meta: string; description: string; source: string; invoice: string; relation: string; receipt: string; requested: string; approved: string; reason: string }[];
  duplicates: DuplicateCheck | null; originals: Original[];
  settlements: { text: string; meta: string; exception: string; release: string; actions: ExpButton[] }[];
  approvals: { title: string; note: string; review: Review | null; amounts: string[] }[];
  history: { text: string; review: Review | null; before: string }[];
}

export function Reimbursement(p: ReimbursementProps) {
  return <>
    <section className="wf-case-intro"><p className="eyebrow">{p.status} · {p.code}</p><h3>{p.claimant}</h3><p>{p.purpose}</p><p>{p.dates}</p></section>
    <Summary rows={p.rows} />
    {p.problems.length ? <div className="note-block"><h3>需要重新核对</h3><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></div> : null}
    <div className="actions">
      {p.workflow ? <button type="button" data-wf="return-finance">返回财务流程</button> : null}
      {acts(p.actions)}
      {p.archive ? <a className="link-button" href={p.archive}>下载报销结案包</a> : null}
    </div>
    <section className="section-gap"><h3>费用明细与核准结果</h3>
      {p.lines.map((l, i) => (
        <article key={i} className="exp-line">
          <div><h4>{l.title}</h4><p>{l.meta}</p><p>{l.description}</p>{l.source ? <p>{l.source}</p> : null}<p>{l.invoice}</p>
            {l.relation ? <p>商家关系：{l.relation}</p> : null}{l.receipt ? <Act label="查看来源发票" action="receipt" id={l.receipt} /> : null}</div>
          <dl><div><dt>申请</dt><dd>{l.requested}</dd></div><div><dt>核准</dt><dd>{l.approved}</dd></div></dl>
          {l.reason ? <p>核准说明：{l.reason}</p> : null}
        </article>
      ))}</section>
    {p.duplicates ? <Duplicates {...p.duplicates} /> : null}
    <section className="section-gap"><h3>原始依据</h3><Originals list={p.originals} empty="请上传费用说明及原始凭据，再提交核对。" /></section>
    <section className="section-gap"><h3>实际付款与退款归属</h3>
      {p.settlements.length ? p.settlements.map((a, i) => (
        <article key={i} className="wf-material"><p>{a.text}</p><p>{a.meta}</p>{a.exception ? <p>代收付关系：{a.exception}</p> : null}
          {a.release ? <p>解除原因：{a.release}</p> : null}<div className="actions">{acts(a.actions)}</div></article>
      )) : <p>尚未关联实际付款。</p>}</section>
    <details className="section-gap"><summary>旧批准与办理历史</summary>
      {p.approvals.map((a, i) => <section key={'a' + i}><h4>{a.title}</h4><p>{a.note}</p>{a.review ? <ReviewDetails review={a.review} /> : null}{a.amounts.map((t, n) => <p key={n}>{t}</p>)}</section>)}
      {p.history.map((h, i) => <article key={'h' + i}><p>{h.text}</p>{h.review ? <ReviewDetails review={h.review} /> : null}{h.before ? <p>{h.before}</p> : null}</article>)}
    </details>
  </>;
}

export interface ExpLine {
  key: string; expense_on: string; category: string; merchant: string; amount: string; source_reference: string; source_amount: string;
  description: string; receipt_id: string; exception_reason: string; merchant_exception: string;
}
const money = { type: 'number', max: '999999999999.99', step: '0.01' };

function LineFields({ line, index, receipts }: { line: ExpLine; index: number; receipts: Option[] }) {
  const [receipt, setReceipt] = useState(line.receipt_id);
  return (
    <fieldset className="exp-edit-line" data-line={line.key}><legend>费用 {index + 1}</legend>
      <div className="field-grid">
        <Field label="费用日期" name="expense_on" value={line.expense_on} type="date" />
        <Field label="费用类别" name="category" value={line.category} minLength={2} maxLength={80} />
        <Field label="费用商家" name="merchant" value={line.merchant} minLength={2} maxLength={160} />
        <Field label="申请金额（元）" name="amount" value={line.amount} min="0.01" {...money} />
        <Field label="商家交易／行程编号（无发票费用）" name="source_reference" value={line.source_reference} minLength={2} maxLength={160} required={false} />
        <Field label="整笔实际金额（元）" name="source_amount" value={line.source_amount} min="0.01" required={false} {...money} />
        <p className="small muted">这两项请同时填写；有发票时不要兼填。整笔金额用于核对拆分报销额度，不会发起付款。</p>
        <TextArea label="费用说明" name="description" value={line.description} required minLength={2} maxLength={500} />
        <label>关联发票<select name="receipt_id" aria-label="关联发票" value={receipt} onChange={e => setReceipt(e.target.value)}><option value="">无发票或稍后补充</option>{options(receipts)}</select></label>
        <TextArea label="未关联发票的原因" name="exception_reason" value={line.exception_reason} maxLength={1000} />
        <TextArea label="商家与开票方不同时的依据" name="merchant_exception" value={line.merchant_exception} maxLength={1000} />
      </div>
      <Act label="移除此项费用" action="remove-line" />
    </fieldset>
  );
}

export interface ExpEditView { addLine(line: ExpLine): void; removeLine(key: string): void; receipts(list: Option[], notice: string): void }
export interface ReimbursementEditProps {
  isNew: boolean; heads: SealField[]; dates: SealField[]; purpose: string; kind: string; employee: string; claimant: string;
  employees: { id: string; name: string; label: string }[]; receipts: Option[]; notice: string; lines: ExpLine[];
  day: string; items: EvidenceItem[]; testCheck: boolean; submit: string; attach: Attach<ExpEditView>;
}

export function ReimbursementEdit(p: ReimbursementEditProps) {
  const [kind, setKind] = useState(p.kind), [employee, setEmployee] = useState(p.employee), [claimant, setClaimant] = useState(p.claimant);
  const [lines, setLines] = useState(p.lines), [receipts, setReceipts] = useState(p.receipts), [notice, setNotice] = useState(p.notice);
  const { attach } = p;
  useEffect(() => attach({
    addLine: line => setLines(list => [...list, line]),
    removeLine: key => setLines(list => list.filter(l => l.key !== key)),
    receipts: (list, text) => { setReceipts(list); setNotice(text); },
  }), [attach]);
  const staff = kind === 'employee', nameOf = (id: string) => p.employees.find(v => v.id === id)?.name || '';
  return (
    <form id="exp-edit" data-new={String(p.isNew)}>
      <div className="field-grid">
        {p.heads.map(f => <Field key={f.name} {...f} />)}
        <label>报销人类型<select name="claimant_kind" id="exp-kind" aria-label="报销人类型" value={kind}
          onChange={e => { setKind(e.target.value); if (e.target.value === 'employee') setClaimant(nameOf(employee)); }}><option value="self">本人</option><option value="employee">员工</option></select></label>
        <label>选择员工<select name="employee_id" id="exp-employee" aria-label="选择员工" value={employee} disabled={!staff} required={staff}
          onChange={e => { setEmployee(e.target.value); setClaimant(nameOf(e.target.value)); }}><option value="">请选择员工</option>
          {p.employees.map(v => <option key={v.id} value={v.id}>{v.label}</option>)}</select></label>
        <label>报销人姓名<input name="claimant" value={claimant} readOnly={staff} onChange={e => setClaimant(e.target.value)} required minLength={2} maxLength={160} /></label>
        {p.dates.map(f => <Field key={f.name} {...f} />)}
        <TextArea label="业务用途" name="purpose" value={p.purpose} required minLength={2} maxLength={1000} />
      </div>
      <section className="section-gap">
        <label>按发票号或开票方查找<input name="receipt_query" id="exp-receipt-query" maxLength={80} /></label>
        <Act label="查找可用发票" action="receipt-search" />
        <p id="exp-receipt-notice" className="small muted">{notice}</p>
      </section>
      <div id="exp-lines">{lines.map((line, i) => <LineFields key={line.key} line={line} index={i} receipts={receipts} />)}</div>
      <Act label="添加费用明细" action="add-line" />
      {p.isNew ? (p.testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null)
        : <Common legend="选择本次办理依据" day={p.day} items={p.items} />}
      <div className="form-footer"><button className="primary">{p.submit}</button></div>
    </form>
  );
}

export function ReimbursementUpload() {
  return (
    <form id="exp-upload">
      <label>报销原件<input type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required /></label>
      <TextArea label="原件说明" name="reason" required minLength={2} maxLength={1000} />
      <button className="primary">保存报销原件</button>
    </form>
  );
}

/** One 收付款 that can settle the claim; the host works out the most it may cover. */
export interface CashChoice { label: string; info: string; max: string; exception: boolean }
export interface ExpSettleView { candidates(list: CashChoice[]): void }

function Settle({ initial, attach }: { initial: CashChoice[]; attach: Attach<ExpSettleView> }) {
  const amountOf = (v?: CashChoice) => v && Number(v.max) > 0 ? v.max : '';
  const [list, setList] = useState(initial), [index, setIndex] = useState(0), [amount, setAmount] = useState(amountOf(initial[0]));
  useEffect(() => attach({ candidates: next => { setList(next); setIndex(0); setAmount(amountOf(next[0])); } }), [attach]);
  const chosen: CashChoice | undefined = list[index];
  return <>
    <label>查找流水编号、对方或账户<input name="query" id="exp-candidate-query" maxLength={160} /></label>
    <Act label="查找可用收付款" action="candidate-search" />
    <label>实际收付款<select id="exp-candidate" name="candidate" aria-label="实际收付款" required value={chosen ? String(index) : ''}
      onChange={e => { const next = Number(e.target.value); setIndex(next); setAmount(amountOf(list[next])); }}>
      {list.length ? list.map((v, i) => <option key={i} value={i}>{v.label}</option>) : <option value="">没有匹配的可用收付款</option>}</select></label>
    <p id="exp-candidate-info">{chosen ? chosen.info : '请先登记并确认实际收付款，或换个关键词查找。'}</p>
    <label>本次归属金额（元）<input name="amount" type="number" required min="0.01" step="0.01" max={chosen?.max} value={amount} onChange={e => setAmount(e.target.value)} /></label>
    <TextArea label="代收付关系及依据" name="party_exception" maxLength={1000} required={!!chosen?.exception} />
  </>;
}

export interface ReimbursementActionProps {
  action: string; submit: string; notes: { text: string; block?: boolean }[]; allocation: string;
  duplicates: { legend: string; money: string; reference: string; conclusion: Option }[];
  decisions: { key: string; legend: string; amount: string }[];
  settle: CashChoice[] | null; day: string; items: EvidenceItem[]; attach: Attach<ExpSettleView>;
}

export function ReimbursementAction(p: ReimbursementActionProps) {
  return (
    <form id="exp-action" data-action={p.action}>
      {p.allocation ? <input type="hidden" name="allocation_id" value={p.allocation} /> : null}
      {p.notes.map((n, i) => <p key={i} className={n.block ? 'note-block' : undefined}>{n.text}</p>)}
      {p.duplicates.map((v, i) => (
        <fieldset key={i} data-duplicate={i}><legend>{v.legend}</legend><p>{v.money}</p>{v.reference ? <p>交易／行程编号：{v.reference}</p> : null}
          <label>本人核对结论<select name="conclusion" aria-label="本人核对结论" required defaultValue=""><option value="">请对照原件后选择</option>{options([v.conclusion])}</select></label>
          <TextArea label="核对依据与原因（至少10个字）" name="reason" required minLength={10} maxLength={1000} />
        </fieldset>
      ))}
      {p.decisions.map(d => (
        <fieldset key={d.key} data-decision={d.key}><legend>{d.legend}</legend>
          <Field label="核准金额（元）" name="approved_amount" value={d.amount} type="number" min="0" max={d.amount} step="0.01" />
          <TextArea label="核准或核减说明" name="reason" maxLength={1000} />
        </fieldset>
      ))}
      {p.settle ? <Settle initial={p.settle} attach={p.attach} /> : null}
      <Common legend="选择本次办理依据" day={p.day} items={p.items} />
      <button className="primary">{p.submit}</button>
    </form>
  );
}

export function ReimbursementReceipt({ rows, href }: { rows: Rows; href: string | null }) {
  return <>
    <Summary rows={rows} />
    {href ? <><a className="link-button" target="_blank" rel="noopener noreferrer" href={href}>打开财务发票 ↗</a><p>财务工作台需单独登录。</p></>
      : <p>请启动财务工作台后，按发票号核对原件。</p>}
  </>;
}
