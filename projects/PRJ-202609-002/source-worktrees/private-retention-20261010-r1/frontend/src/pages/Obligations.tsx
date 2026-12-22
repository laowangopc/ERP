// 应收应付 (web/obligations.js). The host reads, decides, words and writes; these pages lay the data
// out and own what changes while a form is being filled in (terms, source, employee, cash choice).
// Buttons keep data-obli / data-id, forms keep their obli-* ids and field names.
import { useEffect, useRef, useState, type SyntheticEvent } from 'react';
import { Common, Originals, TextArea, type AreaField, type EvidenceItem, type Original } from './Cashbook';
import { Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

export interface ObliButton { label: string; action: string; id?: string }
const Act = ({ label, action, id = '' }: ObliButton) => <button type="button" data-obli={action} data-id={id}>{label}</button>;
const acts = (list: ObliButton[]) => list.map((b, i) => <Act key={i} {...b} />);
type Option = [string, string];
const options = (list: Option[]) => list.map(([value, label]) => <option key={value} value={value}>{label}</option>);
/** The host drops a form's command key when its content changes; our own state changes must say so too. */
const touched = (e: SyntheticEvent<HTMLElement>) => e.currentTarget.closest('form')?.dispatchEvent(new Event('input', { bubbles: true }));

/** Where the person came from, besides the ledger itself. */
export interface ObliReturns { settlement: string | null; subscription: string | null }
const Returns = ({ settlement, subscription }: ObliReturns) => <>
  {settlement ? <button type="button" data-settlement-return={settlement}>返回离职结算</button> : null}
  {subscription ? <div className="actions"><button type="button" data-sub-bill="return" data-owner-id={subscription}>返回订阅并刷新</button></div> : null}
</>;

export interface ObligationsProps {
  directions: Option[]; direction: string; states: Option[]; filter: string; query: string;
  rows: { id: string; title: string; meta: string; follow: string }[];
}

export function Obligations({ directions, direction, states, filter, query, rows }: ObligationsProps) {
  return <>
    <section className="wf-controls">
      <label>往来方向<select aria-label="往来方向" id="obli-filter-direction" defaultValue={direction}><option value="all">全部</option>{options(directions)}</select></label>
      <label>往来状态<select aria-label="往来状态" id="obli-filter-state" defaultValue={filter}><option value="all">全部</option>{options(states)}</select></label>
      <label>搜索对方、名称或编号<input aria-label="搜索往来" id="obli-query" maxLength={160} defaultValue={query} /></label>
      <Act label="查找" action="search" />
    </section>
    <section className="panel"><div className="panel-heading"><h2>往来与未结金额</h2><span>{rows.length} 项</span></div>
      {rows.length ? rows.map(row => (
        <article key={row.id} className="record"><div className="record-main"><p className="record-title">{row.title}</p><p>{row.meta}</p><p className="small muted">{row.follow}</p></div>
          <Act label="核对往来" action="open" id={row.id} /></article>
      )) : <div className="empty"><h3>当前没有这类往来</h3><p>可切换“全部”查看草稿及历史，或建立一笔有依据的应收应付。</p></div>}
    </section>
  </>;
}

export interface TermCard { title: string; due: string; rows: Rows }
const Terms = ({ list }: { list: TermCard[] }) => (
  <div className="obli-terms">{list.map((t, i) => (
    <article key={i} className="obli-term"><div><strong>{t.title}</strong><p>到期 {t.due}</p></div>
      <dl>{t.rows.map(([label, value], n) => <div key={n}><dt>{label}</dt><dd>{value}</dd></div>)}</dl></article>
  ))}</div>
);

export interface ObligationDetailProps {
  returns: ObliReturns; legalReturn: boolean; workflowReturn: boolean;
  eyebrow: string; party: string; lead: string; rows: Rows; problems: string[]; actions: ObliButton[]; terms: TermCard[];
  basis: { text: string; source: string | null; exception: string }; originals: Original[];
  settlements: { title: string; text: string; meta: string; lines: string[]; purchase: boolean; actions: ObliButton[] }[];
  noncash: { title: string; text: string; lines: string[] }[];
  followups: { meta: string; outcome: string; next: string }[];
  history: { meta: string; note: string; before: string[] | null }[];
}

export function ObligationDetail(p: ObligationDetailProps) {
  return <>
    <Returns {...p.returns} />
    <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.party}</h3><p>{p.lead}</p></section>
    <Summary rows={p.rows} />
    {p.problems.length ? <div className="note-block"><h3>请先核对</h3><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></div> : null}
    <div className="actions">
      {p.legalReturn ? <button type="button" data-obli-legal-return="">返回合同并刷新</button> : null}
      {p.workflowReturn ? <button type="button" data-wf="return-finance">返回财务流程</button> : null}
      {acts(p.actions)}
    </div>
    <section className="section-gap"><h3>分期与余额</h3><Terms list={p.terms} /></section>
    <section className="section-gap"><h3>往来依据</h3><p>{p.basis.text}</p>
      {p.basis.source ? <Act label={p.basis.source} action="source" /> : <p className="small muted">依据本地原件登记，请同时核对下方附件。</p>}
      {p.basis.exception ? <p>{p.basis.exception}</p> : null}
      <Originals list={p.originals} empty="尚无原件。请上传往来及分期依据，再确认。" /></section>
    <section className="section-gap"><h3>结算归属与解除历史</h3>
      {p.settlements.length ? p.settlements.map((v, i) => (
        <article key={i} className="wf-material"><p><strong>{v.title}</strong> · {v.text}</p><p>{v.meta}</p>
          {v.purchase ? <p className="small muted">引用采购已有付款分配，没有重复占款。</p> : null}
          {v.lines.map((t, n) => <p key={n}>{t}</p>)}<div className="actions">{acts(v.actions)}</div></article>
      )) : <p>尚未关联实际收付款。</p>}</section>
    <section className="section-gap"><h3>非现金结算依据</h3>
      <p>有效未结款减免抵扣原约定待收付金额；原退款余额减免单列，原约定和现金不改写。原差额及审批可在采购、库存与财务页面查看。</p>
      {p.noncash.map((v, i) => <article key={i} className="wf-material"><p><strong>{v.title}</strong> · {v.text}</p>{v.lines.map((t, n) => <p key={n}>{t}</p>)}</article>)}</section>
    <section className="section-gap"><h3>跟进结果</h3>
      {p.followups.length ? p.followups.map((h, i) => <article key={i} className="wf-material"><p>{h.meta}</p><p>{h.outcome}</p><p>{h.next}</p></article>) : <p>尚无跟进结果。</p>}</section>
    <details className="section-gap"><summary>办理与变更历史</summary>
      {p.history.map((h, i) => <article key={i} className="wf-material"><p>{h.meta}</p><p>{h.note}</p>
        {h.before ? <details><summary>变更前的分期</summary>{h.before.map((t, n) => <p key={n}>{t}</p>)}</details> : null}</article>)}</details>
  </>;
}

// ---- 建立 / 修改 ----

export interface EditTerm { key: string; title: string; due: string; amount: string }
export interface SourceOption { id: string; label: string; info: string }
export interface ObligationEditProps {
  returns: ObliReturns; isNew: boolean; day: string; testCheck: boolean; directions: Option[]; kinds: Option[]; categories: Option[];
  employees: { id: string; name: string; label: string }[];
  /** code, title / amount, booked_on */
  before: SealField[]; after: SealField[];
  facts: { direction: string; party: string; basisKind: string; basisId: string; basisReference: string; partyException: string; purpose: string; employee: string; category: string; terms: EditTerm[] };
  /** Reads usable contracts or purchases; null when it failed (the host has said so) or is stale. */
  findSources: (kind: string, query: string) => Promise<{ items: SourceOption[]; notice: string } | null>;
  warn: (message: string) => void;
}

const money = { min: '0.01', step: '0.01', max: '999999999999.99' };

export function ObligationEdit(p: ObligationEditProps) {
  const f = p.facts;
  const [employee, setEmployee] = useState(f.employee), [category, setCategory] = useState(f.employee ? f.category : '');
  const [direction, setDirection] = useState(f.direction), [party, setParty] = useState(f.party);
  const [kind, setKind] = useState(f.employee ? 'manual' : f.basisKind);
  const [terms, setTerms] = useState(f.terms), [source, setSource] = useState(f.basisId);
  const [found, setFound] = useState<{ items: SourceOption[]; notice: string }>({ items: [], notice: '' });
  const query = useRef<HTMLInputElement>(null), asked = useRef(0);
  const manual = kind === 'manual', bound = !!employee;

  const load = async (next: string, selected: string) => {
    const turn = ++asked.current;
    if (next === 'manual') { setFound({ items: [], notice: '' }); return; }
    const reply = await p.findSources(next, query.current?.value || '');
    if (turn !== asked.current || !reply) return;
    setFound(reply); setSource(reply.items.some(o => o.id === selected) ? selected : '');
  };
  useEffect(() => { void load(kind, f.basisId); return () => { ++asked.current; }; }, []); // eslint-disable-line

  // An employee settlement is always documented locally, and its category fixes the direction.
  const bind = (id: string, next: string) => {
    if (!id) { setEmployee(''); setCategory(''); return; }
    setEmployee(id); setCategory(next); setKind('manual'); void load('manual', '');
    if (next) setDirection(next === 'loan' ? 'receivable' : 'payable');
    const person = p.employees.find(x => x.id === id);
    if (person && p.isNew) setParty(person.name);
  };
  const add = (e: SyntheticEvent<HTMLElement>) => {
    if (terms.length >= 36) { p.warn('最多登记 36 期，请核对分期安排。'); return; }
    setTerms([...terms, { key: 't_' + crypto.randomUUID().replaceAll('-', ''), title: '', due: p.day, amount: '' }]); touched(e);
  };
  const remove = (key: string, e: SyntheticEvent<HTMLElement>) => {
    if (terms.length === 1) { p.warn('至少保留一期结算计划。'); return; }
    touched(e); setTerms(terms.filter(t => t.key !== key));
  };
  const picked = found.items.find(o => o.id === source);

  return <>
    <Returns {...p.returns} />
    <form id="obli-edit" data-new={String(p.isNew)}>
      <fieldset className="settlement-card"><legend>员工结算归属（普通业务往来可不选）</legend>
        <div className="field-grid">
          <label>归属员工<select aria-label="往来归属员工" name="employee_id" disabled={!p.isNew} value={employee} onChange={e => bind(e.target.value, category)}>
            <option value="">非员工结算往来</option>{p.employees.map(x => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
          <label>结算类别<select aria-label="员工往来结算类别" name="employee_category" disabled={!bound || !p.isNew} required={bound} value={category} onChange={e => bind(employee, e.target.value)}>
            <option value="">请选择结算类别</option>{options(p.categories)}</select></label>
        </div>
        <p className="small muted">工资和补偿登记应付，员工借款归还登记应收。员工归属按本人编号保留，建立后不能转给另一位同名员工；错误归属须先取消错误登记。</p>
      </fieldset>
      <div className="field-grid">
        {p.before.map(x => <Field key={x.name} {...x} />)}
        <label>收付方向<select aria-label="收付方向" name="direction" disabled={bound} value={direction} onChange={e => setDirection(e.target.value)}>{options(p.directions)}</select></label>
        <label>往来对方<input name="party" required minLength={2} maxLength={160} disabled={bound} value={party} onChange={e => setParty(e.target.value)} /></label>
        {p.after.map(x => <Field key={x.name} {...x} />)}
      </div>
      <label>依据类型<select aria-label="依据类型" name="basis_kind" id="obli-basis-kind" disabled={bound} value={kind} onChange={e => { setKind(e.target.value); void load(e.target.value, ''); }}>{options(p.kinds)}</select></label>
      <div id="obli-manual" hidden={!manual}><label>原件依据编号<input name="basis_reference" defaultValue={f.basisReference} minLength={2} maxLength={200} required={manual} disabled={!manual} /></label></div>
      <div id="obli-source-controls" hidden={manual}>
        <label>按来源名称或对方查找<input ref={query} aria-label="查找往来依据" id="obli-source-query" maxLength={160} /></label>
        <button type="button" onClick={e => { touched(e); void load(kind, ''); }}>查找来源</button>
        <label>选择来源<select aria-label="选择往来来源" name="basis_id" id="obli-source-id" required={!manual} disabled={manual} value={source} onChange={e => setSource(e.target.value)}>
          <option value="">请选择已核对的来源</option>{found.items.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}</select></label>
        <p id="obli-source-info" className="note-block">{picked ? picked.info : found.notice}</p>
      </div>
      <TextArea label="主体不一致时的关系依据" name="party_exception" value={f.partyException} maxLength={1000} />
      <TextArea label="业务用途" name="purpose" value={f.purpose} required minLength={2} maxLength={1000} />
      <h3>分期计划</h3><p className="small muted">各期合计须等于总金额。已有结算的分期不能直接删除或减到已结金额以下。</p>
      <div id="obli-edit-terms">{terms.map((t, i) => (
        <fieldset key={t.key} className="obli-edit-term" data-term={t.key}><legend>分期 {i + 1}</legend>
          <div className="field-grid">
            <Field label={'分期名称 ' + (i + 1)} name="term_title" value={t.title} minLength={2} maxLength={100} />
            <Field label={'到期日期 ' + (i + 1)} name="term_due" value={t.due} type="date" />
            <Field label={'分期金额 ' + (i + 1)} name="term_amount" value={t.amount} type="number" {...money} />
          </div>
          <button type="button" onClick={e => remove(t.key, e)}>移除此期</button></fieldset>
      ))}</div>
      <button type="button" onClick={add}>增加一期</button>
      {p.testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <div className="form-footer"><button className="primary">{p.isNew ? '保存往来草稿' : '预览变更依据'}</button></div>
    </form>
  </>;
}

// ---- 办理 ----

export interface CashCandidate { label: string; info: string; available: string; refund: boolean; exception: boolean }
export interface SettleProps {
  candidates: CashCandidate[]; terms: { key: string; label: string; remaining: string }[];
  /** null when the search failed or the dialog moved on. */
  find: (query: string) => Promise<CashCandidate[] | null>;
}

function Settle({ candidates, terms, find }: SettleProps) {
  const [list, setList] = useState(candidates), [index, setIndex] = useState(0), [term, setTerm] = useState(terms[0]?.key || ''), [busy, setBusy] = useState(false);
  const limit = (items: CashCandidate[], at: number, key: string) => {
    const v = items[at], t = terms.find(x => x.key === key);
    return !v ? '' : String(v.refund || !t ? Number(v.available) : Math.min(Number(v.available), Number(t.remaining)));
  };
  const fill = (value: string) => Number(value) > 0 ? value : '';
  const [amount, setAmount] = useState(() => fill(limit(candidates, 0, term)));
  const query = useRef<HTMLInputElement>(null), v = list[index], max = limit(list, index, term);
  const search = async (e: SyntheticEvent<HTMLElement>) => {
    const form = e.currentTarget.closest('form');
    setBusy(true);
    const next = await find(query.current?.value || '');
    setBusy(false);
    if (!next) return;
    setList(next); setIndex(0); setAmount(fill(limit(next, 0, term)));
    form?.dispatchEvent(new Event('input', { bubbles: true }));
  };
  return <>
    <label>查找流水编号、对方或账户<input ref={query} name="candidate_query" id="obli-candidate-query" maxLength={160} /></label>
    <button type="button" disabled={busy} onClick={search}>查找可结算资金</button>
    <p className="small muted">最多显示 100 项可用资金，可输入关键词缩小范围。</p>
    <label>实际收付款<select aria-label="实际收付款" name="candidate" id="obli-candidate" required value={v ? String(index) : ''}
      onChange={e => { const at = Number(e.target.value); setIndex(at); setAmount(fill(limit(list, at, term))); }}>
      {list.length ? list.map((x, i) => <option key={i} value={i}>{x.label}</option>) : <option value="">没有匹配的可用资金</option>}</select></label>
    <p id="obli-candidate-info" className="note-block">{v ? v.info : '未找到可用资金，请换一个关键词查找。'}</p>
    <label>结算归属分期<select aria-label="结算归属分期" name="term_key" id="obli-term" value={term}
      onChange={e => { setTerm(e.target.value); setAmount(fill(limit(list, index, e.target.value))); }}>{terms.map(t => <option key={t.key} value={t.key}>{t.label}</option>)}</select></label>
    <label>本次结算金额（元）<input name="amount" type="number" required min="0.01" step="0.01" max={max || undefined} value={amount} onChange={e => setAmount(e.target.value)} /></label>
    <TextArea label="对方不一致时的关系依据" name="party_exception" maxLength={1000} required={!!v?.exception} />
  </>;
}

export interface ObligationActionProps {
  returns: ObliReturns; action: string; submit: string; day: string; items: EvidenceItem[];
  allocation: string; notes: { text: string; block?: boolean }[]; terms: TermCard[] | null;
  settle: SettleProps | null; parts: ({ field: SealField } | { area: AreaField })[];
}

export function ObligationAction(p: ObligationActionProps) {
  return <>
    <Returns {...p.returns} />
    <form id="obli-action" data-action={p.action}>
      {p.settle ? <Settle {...p.settle} /> : null}
      {p.allocation ? <input type="hidden" name="allocation_id" value={p.allocation} /> : null}
      {p.notes.map((n, i) => <p key={i} className={n.block ? 'note-block' : undefined}>{n.text}</p>)}
      {p.terms ? <Terms list={p.terms} /> : null}
      {p.parts.map((x, i) => 'field' in x ? <Field key={i} {...x.field} /> : <TextArea key={i} {...x.area} />)}
      <Common legend="选择本次办理依据" day={p.day} items={p.items} />
      <button className="primary">{p.submit}</button>
    </form>
  </>;
}

export function ObligationUpload() {
  return (
    <form id="obli-upload">
      <label>合同、分期约定或跟进依据<input aria-label="往来依据文件" name="original" type="file" required /></label>
      <TextArea label="原件说明" name="reason" required minLength={2} maxLength={500} />
      <p className="small muted">单件不超过 8 MB。原件会保留；补充依据后请重新核对结清结果。</p>
      <button className="primary">保存往来依据</button>
    </form>
  );
}
