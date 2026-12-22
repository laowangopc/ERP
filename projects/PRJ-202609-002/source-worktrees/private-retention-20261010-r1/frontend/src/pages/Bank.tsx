// 银行流水核对 (web/bank.js). The host reads, decides, words and writes; these pages lay the data
// out. Buttons keep data-bank / data-id (data-cash for a linked 收付款), forms keep their bank-* ids.
import { AccountPicker, type AccountChoices } from './FinanceAccounts';
import { Confirm } from './Legal';
import { TextArea, type AreaField } from './Cashbook';
import { Field, type SealField } from './Seals';

export interface BankButton { label: string; action: string; id?: string; cash?: boolean }
const Act = ({ label, action, id = '', cash }: BankButton) => cash
  ? <button type="button" data-cash={action} data-id={id}>{label}</button>
  : <button type="button" data-bank={action} data-id={id}>{label}</button>;
const acts = (list: BankButton[]) => list.map((b, i) => <Act key={i} {...b} />);

export interface FlowFacts { reference: string; date: string; party: string; account: string; amount: string; purpose: string }
const Facts = ({ f }: { f: FlowFacts }) => (
  <div className="field-grid">
    <p>流水号：<strong className="data">{f.reference}</strong><br />发生日期：{f.date}<br />对方：{f.party}</p>
    <p>账户：{f.account}<br /><strong>{f.amount}</strong><br />摘要：{f.purpose}</p>
  </div>
);
/** null: the row was excluded with a reason, so no matched amount applies. */
export type Balance = { matched: string; remaining: string } | null;
const BalanceLine = ({ b }: { b: Balance }) => b
  ? <p className="note-block">已匹配 <strong className="data">{b.matched}</strong> 元 · 剩余待核对 <strong className="data">{b.remaining}</strong> 元</p>
  : <p>本笔已说明排除，不计入已匹配金额。</p>;

export function BankImports({ rows }: { rows: { id: string; title: string; meta: string }[] }) {
  return (
    <section className="panel"><h2>已导入的银行文件</h2>
      <p className="note-block">支持人民币 CSV 流水，可指定列对应关系。每次最多 500 笔、256 KB；导入时选择已登记的财务账户。旧别名保留原样，不会自动合并。</p>
      {rows.length ? rows.map(row => (
        <article key={row.id} className="record"><div className="record-main"><p className="record-title">{row.title}</p><p>{row.meta}</p></div>
          <Act label="核对本批流水" action="batch" id={row.id} /></article>
      )) : <p>尚未导入流水。选择银行导出的文件后，先检查列和预览，再确认导入。</p>}
    </section>
  );
}

export interface BankBatchProps {
  eyebrow: string; totals: string; original: { error: string } | { href: string }; problems: string[]; action: BankButton;
  rows: { id: string; status: string; origin: string; facts: FlowFacts; balance: Balance; excluded: string }[];
  history: string[]; archive: string | null;
}

export function BankBatch(p: BankBatchProps) {
  return <>
    <p className="eyebrow">{p.eyebrow}</p><p>{p.totals}</p>
    <p className="note-block">以上是本文件的收支和处理金额，不是银行账户余额，也不是应收应付余额。</p>
    {'error' in p.original ? <p className="danger">{p.original.error}</p> : <p><a href={p.original.href}>下载银行原文件</a></p>}
    {p.problems.length ? <details><summary>还有 {p.problems.length} 项需要处理</summary><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></details> : null}
    <div className="actions"><Act {...p.action} /></div>
    <section className="section-gap"><h3>原始流水</h3>
      {p.rows.map(r => (
        <article key={r.id} className="wf-material"><p><strong>{r.status}</strong> · {r.origin}</p><Facts f={r.facts} /><BalanceLine b={r.balance} />
          {r.excluded ? <p>排除依据：{r.excluded}</p> : null}<Act label="核对这笔流水" action="row" id={r.id} /></article>
      ))}</section>
    <details><summary>批次办理历史</summary>{p.history.length ? p.history.map((t, i) => <p key={i}>{t}</p>) : <p>尚无结案记录。</p>}</details>
    {p.archive ? <>
      <p><a href={p.archive}>下载本批结案资料包</a></p>
      <p className="note-block">资料包保留银行原文件、匹配或排除依据、关联收付款原件和办理历史。金额仅属本批登记事实；离线校验不证明原件真实性或当前仍已结案。</p>
    </> : null}
  </>;
}

export interface BankCandidates {
  /** null: the candidate page could not be read because the row itself needs checking first. */
  page: { query: string; total: number; range: string; limit: number; unavailable: number; paging: BankButton[] } | null;
  items: { id: string; facts: FlowFacts; available: string; suggested: string; differences: string }[];
}
export interface BankRowProps {
  facts: FlowFacts; balance: Balance; problem: string; closed: boolean; actions: BankButton[];
  matches: { id: string; reference: string; amount: string; available: string | null; reason: string; actions: BankButton[] }[];
  drafts: BankButton[]; candidates: BankCandidates | null; history: { title: string; changes: string[] }[];
}

function Candidates({ page, items }: BankCandidates) {
  return (
    <section className="section-gap"><h3>可能对应的已确认收付款</h3>
      <p>账户、币种和收支方向必须相同；本人仍需核对对方、日期、编号和拆分金额。未确认、已用完或本笔已选择的记录不列出；不会自动匹配。</p>
      {page ? <>
        <form id="bank-candidate-search">
          <Field label="查询编号、对方、用途、金额或日期" name="query" value={page.query} maxLength={200} required={false} />
          <button type="submit">查询候选</button>
        </form>
        <p role="status">符合查询的有效候选共 <strong>{page.total}</strong> 条{page.range} · 每页最多 {page.limit} 条。</p>
        {page.unavailable ? <p className="danger">还有 {page.unavailable} 条对应资料暂不可核验，未列为可确认候选；不代表没有发生收付款，请先查看已有登记和原件。</p> : null}
        <div className="actions">{acts(page.paging)}</div>
        <p className="note-block">候选页确认有效期5分钟；确认时重新检查当前页和原件依据。过期或资料改变，请重新查询后核对。</p>
      </> : null}
      {items.length ? items.map(v => (
        <article key={v.id} className="wf-material"><Facts f={v.facts} />
          <p><strong>还可匹配 {v.available} 元</strong> · 本次最多 {v.suggested} 元</p><p>{v.differences || '流水号、日期及对方一致'}</p>
          <Act label="选择这条收付款" action="match" id={v.id} /></article>
      )) : <p>本页没有可用候选。可调整查询或返回上一页；未列出不代表公司没有收付款。</p>}
    </section>
  );
}

export function BankRow(p: BankRowProps) {
  return <>
    <Facts f={p.facts} /><BalanceLine b={p.balance} />
    {p.problem ? <p className="danger">{p.problem}</p> : null}
    {p.closed ? <p className="note-block">本批已结案。需要更改匹配时，请返回本批流水并重开核对。</p> : null}
    <div className="actions">{acts(p.actions)}</div>
    {p.matches.length ? <section className="section-gap"><h3>已经匹配的收付款</h3>
      {p.matches.map(m => (
        <article key={m.id} className="wf-material"><p><strong>{m.reference}</strong> · 本项匹配 <strong className="data">{m.amount}</strong> 元</p>
          {m.available !== null ? <p>这条收付款还可匹配 {m.available} 元。</p> : null}{m.reason ? <p>差异核对依据：{m.reason}</p> : null}
          <div className="actions">{acts(m.actions)}</div></article>
      ))}</section> : null}
    {p.drafts.length ? <section className="section-gap"><h3>本笔生成的收付款</h3>
      <p>已登记记录会一直保留；尚未确认的记录，请先核对资金事实。</p><div className="actions">{acts(p.drafts)}</div></section> : null}
    {p.candidates ? <Candidates {...p.candidates} /> : null}
    <details className="section-gap"><summary>本笔办理历史</summary>
      {p.history.length ? p.history.map((h, i) => <p key={i}>{h.title}{h.changes.map((t, n) => <span key={n}><br />{t}</span>)}</p>) : <p>尚未办理。</p>}</details>
  </>;
}

export function BankUpload({ accounts, testCheck }: { accounts: AccountChoices; testCheck: boolean }) {
  return (
    <form id="bank-upload">
      <AccountPicker {...accounts} />
      <label>银行流水文件<input name="file" type="file" accept=".csv" required /></label>
      <label>文件编码<select aria-label="文件编码" name="encoding"><option value="utf-8-sig">UTF-8（通用）</option><option value="gb18030">GB18030（常见中文银行导出）</option></select></label>
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <button className="primary">读取文件并选择列</button>
    </form>
  );
}

export interface BankMappingProps { sample: string[]; headers: string[]; columns: { label: string; name: string; value: string; required: boolean }[] }

export function BankMapping({ sample, headers, columns }: BankMappingProps) {
  return (
    <form id="bank-mapping">
      <p>前三条原始记录：</p><div className="note-block">{sample.map((t, i) => <p key={i}>{t}</p>)}</div>
      <p>日期、流水号、对方必选。金额选择“金额＋收支方向”或“收入金额＋支出金额”，另一组留空；未提供币种时按人民币处理。</p>
      <div className="field-grid">{columns.map(c => (
        <label key={c.name}>{c.label}<select aria-label={c.label} name={c.name} defaultValue={c.value} required={c.required}>
          <option value="">不使用此列</option>{headers.map((h, i) => <option key={i} value={h}>{h}</option>)}</select></label>
      ))}</div>
      <button className="primary">预览完整导入结果</button>
    </form>
  );
}

export function BankPreview({ rows, errors }: { rows: { number: number; facts: FlowFacts }[]; errors: string[] }) {
  return <>
    <p>{rows.length} 笔可读取，{errors.length} 项问题。存在问题时整份文件不会导入，不会跳过坏行。</p>
    {errors.length ? <ul>{errors.map((t, i) => <li key={i}>{t}</li>)}</ul> : null}
    <Act label="返回调整列" action="mapping" />
    <section>{rows.map(r => <article key={r.number} className="wf-material"><p>原文件第 {r.number} 条记录</p><Facts f={r.facts} /></article>)}</section>
    {errors.length ? null : <form id="bank-import"><Confirm /><button className="primary">确认导入这份银行流水</button></form>}
  </>;
}

type Option = [string, string];
export interface BankActionProps {
  action: string; submit: string;
  current: { facts: FlowFacts; balance: Balance } | null; chosen: FlowFacts | null;
  notes: { text: string; block?: boolean }[]; fields: SealField[]; areas: AreaField[]; after: string;
  /** 按银行流水登记收付款: 资金类型, the original entry of a refund, and 业务用途. */
  entry: { directions: Option[]; parents: Option[]; purpose: string } | null;
}

export function BankAction({ action, submit, current, chosen, notes, fields, areas, after, entry }: BankActionProps) {
  const options = (list: Option[]) => list.map(([value, label]) => <option key={value} value={value}>{label}</option>);
  return (
    <form id="bank-action" data-action={action}>
      {current ? <><Facts f={current.facts} /><BalanceLine b={current.balance} /></> : null}
      {chosen ? <><h3>选中的收付款</h3><Facts f={chosen} /></> : null}
      {notes.map((n, i) => <p key={i} className={n.block ? 'note-block' : undefined}>{n.text}</p>)}
      {fields.map(f => <Field key={f.name} {...f} />)}
      {entry ? <>
        <label>资金类型<select aria-label="资金类型" name="direction">{options(entry.directions)}</select></label>
        <label>退款对应原收付款<select aria-label="退款对应原收付款" name="parent_id"><option value="">不是退款，不选择</option>{options(entry.parents)}</select></label>
        <Field label="业务用途" name="purpose" value={entry.purpose} minLength={2} maxLength={500} />
      </> : null}
      {areas.map(a => <TextArea key={a.name} {...a} />)}
      {after ? <p>{after}</p> : null}
      <TextArea label="办理说明" name="note" required minLength={2} maxLength={1000} />
      <Confirm /><button className="primary">{submit}</button>
    </form>
  );
}
