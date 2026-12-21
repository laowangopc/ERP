// 合同履约 (web/legal.js): 履约清单、关联/修订/条款审阅、文稿与签署，以及各办理表单。
// The host reads, guards, builds every text and sends every write; these pages only lay the
// data out. Buttons keep data-legal-* (+ data-id/data-record, data-seal-*) and forms keep their
// legal-* ids, data-* and field names, so the host's delegated listeners still own them.
import { useState } from 'react';

export type Rows = [string, string | number][];
/** An original the record points at: a download link, or a warning when it needs checking. */
export interface Ref { label: string; href?: string }

export interface LegalButton {
  label: string;
  action?: string; id?: string; open?: string; financeOpen?: string; docAction?: string; record?: string;
  newSupplement?: string; reviewFields?: string; sealOpen?: string; sealNew?: string; primary?: boolean;
}

export function LegalAction(b: LegalButton) {
  return (
    <button type="button" className={b.primary ? 'primary' : undefined}
      data-legal-action={b.action} data-id={b.action === undefined ? undefined : b.id ?? ''}
      data-legal-open={b.open} data-legal-finance-open={b.financeOpen}
      data-legal-doc-action={b.docAction} data-record={b.record}
      data-legal-new-supplement={b.newSupplement} data-legal-review-fields={b.reviewFields}
      data-seal-open={b.sealOpen} data-seal-new={b.sealNew}>{b.label}</button>
  );
}

const buttons = (list: LegalButton[]) => list.map((b, i) => <LegalAction key={i} {...b} />);

export function Summary({ rows }: { rows: Rows }) {
  return <dl className="summary">{rows.map(([label, value], i) => [<dt key={'t' + i}>{label}</dt>, <dd key={'d' + i}>{value}</dd>])}</dl>;
}

export function Refs({ refs }: { refs: Ref[] }) {
  return <>{refs.map((r, i) => [i ? ' · ' : null, r.href
    ? <a key={i} href={r.href}>{r.label}</a>
    : <span key={i} className="note-block">{r.label}</span>])}</>;
}

export function Confirm() {
  return <label className="check"><input type="checkbox" name="confirmed" required />我已核对以上内容，确认记录本次操作。</label>;
}

const Back = () => <LegalAction label="返回履约清单" action="back" />;

export interface HistoryEntry { title: string; note?: string; meta: string; before?: Rows; after?: Rows; previous?: string; refs: Ref[] }

export function History({ entries }: { entries: HistoryEntry[] }) {
  return (
    <ol className="wf-history">
      {entries.map((h, i) => (
        <li key={i}>{h.title}{h.note ? '：' + h.note : ''}<small>{h.meta}</small>
          {h.before ? <details><summary>查看变更前后</summary><h4>变更前</h4><Summary rows={h.before} /><h4>变更后</h4><Summary rows={h.after || []} /></details> : null}
          {h.previous ? <p>上次结果：{h.previous}</p> : null}
          <Refs refs={h.refs} />
        </li>
      ))}
    </ol>
  );
}

// ---- 原合同与补充协议 ----

export type RelatedCard = { unavailable: true } | {
  unavailable?: false;
  parent: null | { id: string; title: string; current: boolean; review: string | null; reviewFields: string | null };
  children: { id: string; title: string; status: string; current: boolean }[];
  addFor: string | null;
  historyIssue: boolean;
  entries: { note: string; meta: string; before: string; after: string }[];
};

function Related({ card }: { card: RelatedCard }) {
  if (card.unavailable) return <section className="wf-material" aria-label="原合同与补充协议"><h3>原合同与补充协议</h3><p className="note-block">暂时无法读取合同关联，请刷新后重新核对。</p></section>;
  const { parent, children, addFor, historyIssue, entries } = card;
  return (
    <section className="wf-material" aria-label="原合同与补充协议">
      <div className="wf-step-heading"><h3>原合同与补充协议</h3><span className="status">{parent ? '独立补充协议' : '合同关联'}</span></div>
      {parent ? <>
        <h4>原合同</h4><p>{parent.title}</p>
        <p className={parent.current ? 'small muted' : 'note-block'}>{parent.current ? '已对照当前原合同保存关联；仍请核对完整原件。' : '原合同记录已变化或资料需要补齐，请对照原件重新核对关联。'}</p>
        <div className="actions"><LegalAction label="查看原合同与原件" open={parent.id} /></div>
        {parent.review ? (
          <form id="legal-base-review" data-record={parent.review}>
            <label>本次关联核对说明<textarea name="note" required minLength={2} maxLength={500} placeholder="说明本次对照原合同与补充协议的核对结果" /></label>
            <Confirm />
            <div className="form-footer"><button className="primary">保存关联核对</button></div>
          </form>
        ) : parent.current ? null : <p className="small muted">当前不能保存新的关联核对，请先核对原合同资料及本协议办理状态。</p>}
        {parent.reviewFields ? <div className="actions"><LegalAction label="继续核对合同信息" reviewFields={parent.reviewFields} /></div> : null}
      </> : null}
      {children.length ? <>
        <h4>已登记的补充协议</h4>
        <ul>{children.map(child => (
          <li key={child.id}><LegalAction label={child.title} open={child.id} />
            <p className={'small ' + (child.current ? 'muted' : 'note-block')}>{child.status} · {child.current ? '关联已核对' : '关联需要重新核对'}</p></li>
        ))}</ul>
      </> : <p className="small muted">尚未为这份记录登记其他补充协议。</p>}
      {addFor ? <div className="actions"><LegalAction label="新增补充协议" newSupplement={addFor} /></div> : null}
      {historyIssue ? <p className="note-block">关联历史资料需要核对，原记录仍保留；请保留原件并检查登记记录。</p> : null}
      {entries.length ? (
        <details className="section-gap"><summary>查看关联核对历史</summary>
          <ol className="wf-history">{entries.map((e, i) => (
            <li key={i}>{e.note}<small>{e.meta}</small>
              <details><summary>查看核对前后的原合同资料</summary><h4>核对前</h4><p>{e.before}</p><h4>核对后</h4><p>{e.after}</p></details></li>
          ))}</ol>
        </details>
      ) : null}
      <p className="small muted">原合同与补充协议分别保留，履约和签署结果各自登记。保存关联不代表专业核准、已签署或法律效力。</p>
    </section>
  );
}

function ObligationSummary({ rows }: { rows: Rows | null }) {
  if (!rows) return <section className="wf-material" aria-label="合同履约汇总"><h3>履约汇总</h3><p className="small muted">暂时无法读取履约汇总，请刷新后逐项核对合同。</p></section>;
  return (
    <section className="wf-material" aria-label="合同履约汇总">
      <div className="wf-step-heading"><h3>履约汇总</h3><span className="status">只读</span></div>
      <Summary rows={rows} />
      <p className="small muted">日期分层只针对本地登记事项；金额不是会计、税务或付款结论。请对照合同原文、签署依据和履约原件人工确认。</p>
    </section>
  );
}

// ---- 版本差异审阅 ----

export interface Opinion { title: string; note: string; meta: string }
const Opinions = ({ list }: { list: Opinion[] }) => <ol className="wf-history">{list.map((v, i) => <li key={i}>{v.title}：{v.note}<small>{v.meta}</small></li>)}</ol>;

export interface Location { lines: string; excerpt: string; truncated: boolean }
function Side({ value, label, cls }: { value: Location | null; label: string; cls: string }) {
  return (
    <div><h5>{label}</h5>{value ? <>
      <p className="small muted">{value.lines}</p><pre className={cls}>{value.excerpt}</pre>
      {value.truncated ? <p className="note-block">这里只显示节选，请打开完整原文核对。</p> : null}
    </> : <p className="small muted">此版本没有对应文字。</p>}</div>
  );
}

export interface ClauseChange {
  id: string; label: string; status: string; kind: string; previous: Location | null; current: Location | null;
  form: null | { record: string; fingerprint: string; value: string; note: string };
  opinion: string | null; history: Opinion[];
}
export interface Hunk { kind: string; place: string; removed: string | null; added: string | null }
export type RevisionCard = null | { available: false; reason: string; previous: string | null } | {
  available: true; status: string; stages: string; previous: string;
  comparison: null | {
    progress: string; notice: string; stale: boolean; available: boolean; reason: string; changes: ClauseChange[];
    older: null | { count: number; groups: { label: string; history: Opinion[] }[] };
  };
  diff: { count: string; hunks: Hunk[] };
  historical: boolean; last: string | null;
  overall: null | { record: string; fingerprint: string; value: string; note: string; allAccepted: boolean };
};

const OPINIONS: [string, string][] = [['accepted', '接受本项变更'], ['rejected', '退回本项修改'], ['deferred', '本项待复核']];

function Revision({ card }: { card: RevisionCard }) {
  if (!card) return null;
  if (!card.available) return (
    <section className="wf-material" aria-label="合同版本差异审阅"><h3>版本差异审阅</h3><p className="small muted">{card.reason}</p>
      {card.previous ? <p><LegalAction label="查看上一版" open={card.previous} /></p> : null}</section>
  );
  const c = card.comparison, o = card.overall;
  return (
    <section className="wf-material" aria-label="合同版本差异审阅">
      <div className="wf-step-heading"><h3>版本差异审阅</h3><span className="status">{card.status}</span></div>
      <p className="small muted">{card.stages}接受修订不代表已签署合同。</p>
      <p><LegalAction label="查看上一版" open={card.previous} /></p>
      {c ? <>
        <h4>逐项修订核对</h4><p>{c.progress}</p><p className="small muted">{c.notice}</p>
        {c.stale ? <p className="note-block">原文已变化，上次意见不计入本版；请重新逐项核对。</p> : null}
        {c.available ? (c.changes.length ? c.changes.map(change => (
          <article key={change.id} className="wf-material legal-clause-change">
            <div className="wf-step-heading"><h4>{change.label}</h4><span className="status">{change.status}</span></div>
            <p className="small muted">{change.kind}</p>
            <div className="legal-clause-sides"><Side value={change.previous} label="上一版" cls="diff-removed" /><Side value={change.current} label="当前版" cls="diff-added" /></div>
            {change.form ? (
              <form className="legal-clause-review section-gap" data-change={change.id} data-record={change.form.record} data-fingerprint={change.form.fingerprint}>
                <label>本项处理<select name="disposition" required defaultValue={change.form.value}>
                  <option value="" disabled>请选择本项意见</option>
                  {OPINIONS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                </select></label>
                <label>本项说明<textarea name="note" required minLength={2} maxLength={500} defaultValue={change.form.note} /></label>
                <Confirm />
                <div className="form-footer"><button className="primary">保存本项意见</button></div>
              </form>
            ) : change.opinion ? <p>人工意见：{change.opinion}</p> : null}
            {change.history.length ? <details className="section-gap"><summary>查看本项意见历史（{change.history.length}）</summary><Opinions list={change.history} /></details> : null}
          </article>
        )) : <p>两版正文没有检测到文字变化，请仍对照完整原件核对。</p>) : <p className="note-block">{c.reason}</p>}
        {c.older ? (
          <details className="section-gap"><summary>查看旧版意见（{c.older.count} 轮，不计入当前版）</summary>
            {c.older.groups.map((g, i) => <div key={i}><h4>{g.label}</h4><Opinions list={g.history} /></div>)}</details>
        ) : null}
      </> : <p className="note-block">暂时无法读取逐项意见，请刷新后重新核对。</p>}
      <details className="section-gap"><summary>查看逐行文字差异</summary>
        <p className="small muted">{card.diff.count}</p>
        {card.diff.hunks.length ? card.diff.hunks.map((h, i) => (
          <article key={i} className="wf-material">
            <div className="wf-step-heading"><h4>{h.kind}</h4><span className="status">{h.place}</span></div>
            {h.removed !== null ? <pre className="diff-removed">{h.removed}</pre> : null}
            {h.added !== null ? <pre className="diff-added">{h.added}</pre> : null}
          </article>
        )) : <p>没有检测到逐行文字差异。</p>}
      </details>
      {card.historical ? <p className="note-block">逐项意见已更新，上次总体处理不再适用；请重新作出总体处理。</p> : null}
      {card.last ? <p className="small muted">{card.last}</p> : null}
      {o ? (
        <form id="legal-revision-review" className="section-gap" data-record={o.record} data-fingerprint={o.fingerprint}>
          <label>总体处理<select name="disposition" required defaultValue={o.value}>
            <option value="" disabled>请选择总体处理结果</option>
            <option value="accepted" disabled={!o.allAccepted}>已逐项接受，接受当前版本</option>
            <option value="rejected">退回修改</option>
            <option value="deferred">待专业复核</option>
          </select></label>
          {o.allAccepted ? null : <p className="small muted">先为每处变更保存接受意见，才能总体接受；退回修改或待复核不受此限制。</p>}
          <label>总体处理说明<textarea name="note" minLength={2} maxLength={500} required defaultValue={o.note} /></label>
          <Confirm />
          <div className="form-footer"><button className="primary">保存总体处理</button></div>
        </form>
      ) : null}
    </section>
  );
}

// ---- 条款审阅线索 ----

export interface RiskRow {
  id: string; label: string; status: string; evidence: string | null; question: string;
  note: string | null; edit: null | { value: string; note: string };
}
export type RiskCard = null | { unavailable: true } | {
  unavailable?: false; status: string; boundary: string; locked: boolean;
  model: null | {
    state: string | null; failure: string | null;
    generate: null | { record: string; generation: number; disabled: boolean; label: string };
    dismiss: null | { record: string; generation: number };
  };
  rows: RiskRow[];
  form: null | { record: string; generation: number; note: string; disabled: boolean };
};

const RISK: [string, string][] = [['rejected', '驳回此线索'], ['accepted', '接受并保留'], ['deferred', '延期专业复核']];

function Risk({ card }: { card: RiskCard }) {
  if (!card) return null;
  if (card.unavailable) return <section className="wf-material" aria-label="合同条款审阅"><h3>条款审阅线索</h3><p className="small muted">暂时无法读取条款线索。请刷新页面重试，或直接对照原件人工核对。</p></section>;
  const m = card.model, f = card.form;
  return (
    <section className="wf-material" aria-label="合同条款审阅">
      <div className="wf-step-heading"><h3>条款审阅线索</h3><span className="status">{card.status}</span></div>
      <p className="small muted">{card.boundary}未命中不代表没有风险，仍须阅读完整条款。</p>
      {card.locked ? <p className="note-block">本稿已有核对的签署文件，当前审阅只供查看。请建立新版本后继续审阅，原文、意见和签署记录保留。</p> : null}
      {m ? (
        <div className="section-gap"><h4>智能审阅</h4>
          <p className="small muted">可让模型结合条款含义准备意见，原文摘录和行号仍由系统核对。不会替你修改、批准或签署合同。</p>
          {m.state ? <p>{m.state}</p> : null}
          {m.failure ? <p className="note-block">{m.failure}</p> : null}
          {m.generate ? (
            <form id="legal-semantic-review" data-record={m.generate.record} data-generation={m.generate.generation}>
              <label className="check"><input type="checkbox" name="allow_cloud" required /><span>本次允许将当前合同的完整提取文本发送至硅基流动，产生模型调用。意见只作待核对资料。</span></label>
              <button type="submit" disabled={m.generate.disabled}>{m.generate.label}</button>
            </form>
          ) : <p className="small muted">请先对照原件核对合同信息，再使用智能审阅。</p>}
          {m.dismiss ? (
            <form id="legal-semantic-dismiss" data-record={m.dismiss.record} data-generation={m.dismiss.generation} className="section-gap">
              <label>改为人工审阅的原因<textarea name="note" required minLength={2} maxLength={500} /></label>
              <Confirm />
              <button type="submit">记录人工接管</button>
              <p className="small muted">这不会把条款标为已核对，仍需逐项记录人工意见。处理中请求须先等待结束；上次中断的记录可经核对后接管。</p>
            </form>
          ) : null}
        </div>
      ) : null}
      {card.rows.length ? card.rows.map(row => (
        <article key={row.id} className="wf-material">
          <div className="wf-step-heading"><h4>{row.label}</h4><span className="status">{row.status}</span></div>
          {row.evidence ? <p className="small">原文证据：{row.evidence}</p> : <p className="small muted">本次文本未命中该检查词；不代表不存在问题。</p>}
          <p>{row.question}</p>
          {row.note !== null ? <p className="small">人工处理说明：{row.note}</p> : null}
          {row.edit ? <>
            <label>处理结果<select data-risk-check={row.id} required defaultValue={row.edit.value}>
              <option value="" disabled>请选择处理结果</option>
              {RISK.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select></label>
            <label>处理说明<textarea data-risk-note={row.id} minLength={2} maxLength={500} defaultValue={row.edit.note} /></label>
          </> : null}
        </article>
      )) : <p>尚无可展示的审阅检查项。</p>}
      {f ? (
        <form id="legal-risk-review" className="section-gap" data-record={f.record} data-generation={f.generation}>
          <label>本次审阅说明<textarea name="note" minLength={2} maxLength={500} required defaultValue={f.note} /></label>
          <Confirm />
          <div className="form-footer"><button className="primary" disabled={f.disabled}>保存人工处理</button></div>
        </form>
      ) : null}
    </section>
  );
}

// ---- 文稿与签署文件 / 线下签署结果 ----

export type DocumentCard = { unavailable: true } | {
  unavailable?: false; status: string;
  stages: { label: string; done: boolean; description: string; current: boolean }[];
  problems: string[]; finalized: string | null; signed: string | null;
  buttons: LegalButton[]; packageHref: string | null; nextHint: boolean;
  history: { title: string; note: string; meta: string }[];
};

function Document({ card }: { card: DocumentCard }) {
  if (card.unavailable) return <section className="wf-material" aria-label="合同文稿与签署文件"><h3>文稿与签署文件</h3><p className="note-block">暂时无法读取文稿记录，请刷新后再核对；原签署登记仍保留。</p></section>;
  return (
    <section className="wf-material legal-document-chain" aria-label="合同文稿与签署文件">
      <div className="wf-step-heading"><h3>文稿与签署文件</h3><span className="status">{card.status}</span></div>
      <ol className="legal-document-steps" aria-label="文稿办理阶段">
        {card.stages.map((s, i) => (
          <li key={i} className={s.done ? 'is-done' : undefined} aria-current={s.current ? 'step' : undefined}>
            <strong>{s.label}</strong><span>{s.done ? '已完成本步' : s.description}</span></li>
        ))}
      </ol>
      {card.problems.length ? <ul className="note-block">{card.problems.map((p, i) => <li key={i}>{p}</li>)}</ul> : null}
      {card.finalized ? <p>{card.finalized}</p> : null}
      {card.signed ? <p>{card.signed}</p> : null}
      <div className="actions section-gap">{buttons(card.buttons)}{card.packageHref ? <a className="link-button" href={card.packageHref}>下载文稿版本材料</a> : null}</div>
      {card.nextHint ? <p className="small muted">下一步：上传实际已签原件，并在下方登记双方线下签署结果，再核对已签文件。</p> : null}
      {card.packageHref ? <p className="small muted">这里只打包文稿及签署文件，不表示履约已经办结。</p> : null}
      {card.history.length ? (
        <details className="section-gap"><summary>查看文稿办理历史（{card.history.length}）</summary>
          <ol className="wf-history">{card.history.map((e, i) => <li key={i}>{e.title}：{e.note}<small>{e.meta}</small></li>)}</ol></details>
      ) : null}
      <p className="small muted">定稿、实际签署、已签文件核对分别保存；本人核对不验证签名真伪、授权或法律效力，履约事项另行办理。</p>
    </section>
  );
}

export interface ExecutionCard {
  label: string;
  record: null | { rows: Rows; evidence: Ref[]; seal: string | null; problem: string | null };
  buttons: LegalButton[];
  history: { title: string; meta: string; note: string; signed: string | null; refs: Ref[]; seal: string | null }[];
}

function Execution({ card }: { card: ExecutionCard }) {
  const r = card.record;
  return (
    <section className="wf-material" aria-label="线下签署结果">
      <div className="wf-step-heading"><h3>线下签署结果</h3><span className="status">{card.label}</span></div>
      {r ? <>
        <Summary rows={r.rows} />
        <p>签署依据：<Refs refs={r.evidence} /></p>
        {r.seal ? <p><LegalAction label="查看关联用印记录" sealOpen={r.seal} /></p> : <p className="small muted">本次签署未关联用印记录。</p>}
        {r.problem ? <p className="note-block">{r.problem}</p> : null}
      </> : <p>已确认合同内容，但还没有登记双方实际签署的结果。请先上传双方已签原件。</p>}
      <p className="small muted">此处仅保存人工核对的线下签署记录，不代替签署或验证签名真伪。</p>
      <div className="actions">{buttons(card.buttons)}</div>
      {card.history.length ? (
        <details className="section-gap"><summary>查看签署记录历史（{card.history.length}）</summary>
          <ol className="wf-history">{card.history.map((h, i) => (
            <li key={i}>{h.title}<small>{h.meta}</small>{h.note ? <p>{h.note}</p> : null}
              {h.signed !== null
                ? <p>签署日期 {h.signed} · 依据 <Refs refs={h.refs} />{h.seal ? <> · <LegalAction label="查看用印" sealOpen={h.seal} /></> : null}</p>
                : <p>撤回依据 <Refs refs={h.refs} /></p>}
            </li>
          ))}</ol>
        </details>
      ) : null}
    </section>
  );
}

// ---- 逐项履约 ----

export interface Milestone {
  id: string; title: string; status: string; terms: Rows; reminder: string; signatureStale: boolean;
  financial: null | { aria: string; rows: Rows | null; problems: string[]; opens: string[] };
  renewal: null | { aria: string; bound: null | { label: string; id: string }; problems: string[]; stale: boolean; buttons: LegalButton[] };
  result: null | { line: string; refs: Ref[] };
  buttons: LegalButton[];
  history: HistoryEntry[];
}

function MilestoneCard({ m }: { m: Milestone }) {
  const f = m.financial, r = m.renewal;
  return (
    <article className="legal-milestone">
      <div className="wf-step-heading"><h3>{m.title}</h3><span className="status">{m.status}</span></div>
      <Summary rows={m.terms} />
      <p className="small muted">{m.reminder}</p>
      {m.signatureStale ? <p className="note-block">签署结果已变化，原办理结果需重新核对。请核对签署原件，再重开本项重新登记；已办结合同须先重开。</p> : null}
      {f ? (
        <section className="wf-material" aria-label={f.aria}><h4>实际收付款核对</h4>
          {f.rows ? <Summary rows={f.rows} /> : <p>尚未关联财务分期。请先在应收应付中确认本合同往来，再回来关联。</p>}
          {f.problems.length ? <ul className="note-block">{f.problems.map((p, i) => <li key={i}>{p}</li>)}</ul> : null}
          {f.opens.map(id => <LegalAction key={id} label="查看关联往来" financeOpen={id} />)}
        </section>
      ) : null}
      {r ? (
        <section className="wf-material" aria-label={r.aria}><h4>续约合同核对</h4>
          {r.bound ? <><p>{r.bound.label}</p><LegalAction label="查看新合同" open={r.bound.id} /></> : <p>尚未关联已签署的新合同。若决定不续约，请凭核准依据登记不续约结果。</p>}
          {r.problems.length ? <ul className="note-block">{r.problems.map((p, i) => <li key={i}>{p}</li>)}</ul> : null}
          {r.stale ? <p className="note-block">原续约结果需重开后重新核对。</p> : null}
          <div className="actions">{buttons(r.buttons)}</div>
        </section>
      ) : null}
      {m.result ? <><p>{m.result.line}</p><p><Refs refs={m.result.refs} /></p></> : null}
      <div className="actions">{buttons(m.buttons)}</div>
      <details className="section-gap"><summary>查看本项历史</summary><History entries={m.history} /></details>
    </article>
  );
}

// ---- 履约清单 (#dialog-body) ----

export interface LegalRecordProps {
  eyebrow: string; heading: string;
  summary: Rows | null;
  actions: LegalButton[]; archive: null | { problem: boolean; href: string };
  problems: string[];
  related: RelatedCard; revision: RevisionCard; risk: RiskCard;
  parents: { id: string; label: string }[];
  document: DocumentCard; execution: ExecutionCard;
  milestones: Milestone[];
  source: string;
  obligationHistory: HistoryEntry[];
  sourceDocument: null | { href: string; filename: string };
  originals: ({ error: string } | { href: string; filename: string; reason: string })[];
  workflowReturn: boolean;
}

export function LegalRecord(p: LegalRecordProps) {
  return (
    <>
      <section className="wf-case-intro"><p className="eyebrow">{p.eyebrow}</p><h3>{p.heading}</h3><p>每次交付、付款和续约分别跟进。先核对原件，再记录实际办理结果。</p></section>
      <ObligationSummary rows={p.summary} />
      <div className="actions">{buttons(p.actions)}
        {p.archive ? (p.archive.problem
          ? <p className="note-block">原归档包暂不可下载。请先重开合同，逐项核对后重新归档。</p>
          : <a className="link-button" href={p.archive.href}>下载履约归档包</a>) : null}
      </div>
      {p.problems.length ? <details className="section-gap"><summary>还有 {p.problems.length} 项需要核对</summary><ul>{p.problems.map((t, i) => <li key={i}>{t}</li>)}</ul></details> : null}
      <p className="small muted section-gap">付款、签署、续约或解除仍须线下办理和核准；这里保存经你核对的记录与依据，不代作法律判断。</p>
      <div className="wf-case-grid">
        <section aria-label="逐项履约">
          <Related card={p.related} />
          <Revision card={p.revision} />
          <Risk card={p.risk} />
          {p.parents.length ? (
            <section className="wf-material" aria-label="原合同续约来源"><h3>原合同续约来源</h3>
              {p.parents.map((x, i) => <div key={i} className="wf-material"><p>{x.label}</p><LegalAction label="查看原合同" open={x.id} /></div>)}</section>
          ) : null}
          <Document card={p.document} />
          <Execution card={p.execution} />
          {p.milestones.length ? p.milestones.map(m => <MilestoneCard key={m.id} m={m} />)
            : <p className="muted">先根据合同原文建立完整履约清单，再逐项跟进。旧单事项的办理记录仍保留，不会自动生成完成依据。</p>}
          <details className="section-gap"><summary>查看合同原文</summary><pre className="source">{p.source}</pre></details>
          {p.obligationHistory.length ? <details className="section-gap"><summary>清单与合同重开记录</summary><History entries={p.obligationHistory} /></details> : null}
        </section>
        <aside className="wf-materials"><h3>合同与履约原件</h3>
          {p.sourceDocument ? <p><a href={p.sourceDocument.href}>下载合同：{p.sourceDocument.filename}</a></p> : <p className="small muted">合同通过粘贴文本登记，原文可在左侧查看。</p>}
          {p.originals.length ? p.originals.map((o, i) => 'error' in o
            ? <p key={i} className="note-block">{o.error}</p>
            : <div key={i} className="wf-material"><p><a href={o.href}>{o.filename}</a></p><p className="small">{o.reason}</p></div>)
            : <p className="muted">还没有履约依据。上传验收、收付款或其他核准记录后，才可登记完成或解除。</p>}
        </aside>
      </div>
      {p.workflowReturn ? <div className="form-footer"><LegalAction label="返回流程并刷新" action="return_workflow" primary /></div> : null}
    </>
  );
}

// ---- 完整合同正文 ----

export function LegalSource({ source, original }: { source: string; original: string | null }) {
  return <>
    <pre className="source">{source}</pre>
    {original ? <p><a href={original}>下载合同原件</a></p> : null}
    <div className="form-footer"><Back /></div>
  </>;
}

// ---- 文稿办理表单 ----

export interface LegalDocumentFormProps {
  action: 'finalize' | 'confirm_signed' | 'withdraw_final'; label: string; record: string; generation: number;
  source: string; candidates: { id: string; filename: string; href: string }[];
}

export function LegalDocumentForm({ action, label, record, generation, source, candidates }: LegalDocumentFormProps) {
  return (
    <form id="legal-document-command" data-action={action} data-record={record} data-generation={generation}>
      {action === 'finalize' ? <>
        <p>请对照完整原文和原件，确认这是本人认可的最终文稿。保存不会代替双方签署。</p>
        <details><summary>对照完整合同正文</summary><pre className="source">{source}</pre></details>
        <label className="check"><input type="checkbox" name="full_document_checked" required />我已核对完整文稿及当前修订意见</label>
      </> : action === 'confirm_signed' ? <>
        <p>请下载并逐页核对实际已签文件与当前定稿的对应关系；这里只保存本人的核对记录。</p>
        <fieldset className="emp-evidence"><legend>本次签署登记使用的原件</legend>
          {candidates.length ? candidates.map(c => (
            <div key={c.id} className="wf-material"><label className="check"><input type="checkbox" name="signed_originals" value={c.id} /><span>{c.filename}</span></label><a href={c.href}>下载核对原件</a></div>
          )) : <p>没有可核对的签署原件，请先返回签署登记补齐。</p>}
        </fieldset>
        <label className="check"><input type="checkbox" name="pages_checked" required />我已逐页核对所选签署文件与当前定稿对应</label>
      </> : <p className="note-block">只撤回当前定稿。线下签署事实、已签原件和既有核对历史都不会删除；需要时重新确认定稿并核对已签文件。</p>}
      <label>本次核对说明<textarea name="note" required minLength={2} maxLength={500} /></label>
      <Confirm />
      <div className="form-footer"><button className="primary">{label}</button><Back /></div>
    </form>
  );
}

// ---- 履约办理表单 (#legal-command) ----

export interface Evidence { id: string; label: string; meta: string; href: string }
export interface Terms { title: string; kind: string; responsible: string; due: string; notice_days: number | string; amount: string; source_reference: string }

function EvidenceList({ items }: { items: Evidence[] }) {
  return (
    <fieldset className="emp-evidence"><legend>选择本次依据（至少一件）</legend>
      {items.length ? items.map(o => (
        <div key={o.id} className="wf-material"><label className="check"><input type="checkbox" name="evidence" value={o.id} /><span>{o.label}<small>{o.meta}</small></span></label><a href={o.href}>下载核对原件</a></div>
      )) : <p>请返回清单，先上传本合同的履约依据。</p>}
    </fieldset>
  );
}

const Field = ({ label, name, value, type = 'text', ...rest }: { label: string; name: string; value: string | number; type?: string } & React.InputHTMLAttributes<HTMLInputElement>) =>
  <label>{label}<input name={name} type={type} defaultValue={value} required {...rest} /></label>;

export function Editor({ terms, kinds }: { terms: Terms; kinds: [string, string][] }) {
  return (
    <fieldset className="legal-edit"><legend>履约事项</legend>
      <div className="field-grid">
        <Field label="事项名称" name="title" value={terms.title} minLength={2} maxLength={200} />
        <label>事项类型<select name="kind" aria-label="事项类型" defaultValue={terms.kind}>{kinds.map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <Field label="责任人" name="responsible" value={terms.responsible} minLength={2} maxLength={100} />
        <Field label="合同约定日期" name="due" value={terms.due} type="date" />
        <Field label="提前几天提醒" name="notice_days" value={terms.notice_days} type="number" min={0} max={90} step={1} />
        <label>人民币金额（仅收付款类）<input name="amount" type="number" step="0.01" min="0.01" defaultValue={terms.amount} /></label>
      </div>
      <label>条款编号或原文位置<textarea name="source_reference" required minLength={2} maxLength={1000} defaultValue={terms.source_reference} /></label>
    </fieldset>
  );
}

const BLANK: Terms = { title: '', kind: 'delivery', responsible: '', due: '', notice_days: 7, amount: '', source_reference: '' };

function Editors({ first, kinds, plan }: { first: Terms; kinds: [string, string][]; plan: boolean }) {
  const [count, setCount] = useState(1);
  return <>
    <div id="legal-editors">{Array.from({ length: count }, (_, i) => <Editor key={i} terms={i ? BLANK : first} kinds={kinds} />)}</div>
    {plan ? (
      <button type="button" disabled={count >= 100} onClick={e => {
        setCount(n => Math.min(100, n + 1));
        // A new line changes the payload: the host's input listener then drops the old command key.
        e.currentTarget.form?.dispatchEvent(new Event('input', { bubbles: true }));
      }}>{count >= 100 ? '清单最多一百项' : '再添加一项'}</button>
    ) : null}
  </>;
}

export type LegalCommandContent =
  | { kind: 'upload' }
  | { kind: 'sign'; today: string; record: string; seals: { id: string; label: string; current: boolean }[]; evidence: Evidence[] }
  | { kind: 'evidence'; text: string; evidence: Evidence[] }
  | { kind: 'editors'; plan: boolean; terms: Terms; kinds: [string, string][]; evidence: Evidence[] }
  | { kind: 'result'; title: string; note: string; today: string; evidence: Evidence[] }
  | { kind: 'reschedule'; due: string }
  | { kind: 'plain'; text: string }
  | { kind: 'renewal'; rows: Rows; evidence: Evidence[] }
  | { kind: 'financial'; rows: Rows; items: string[]; evidence: Evidence[] };

export interface LegalCommandProps {
  action: string; item: string; label: string; noteLabel: string; noteMax: number; confirm: boolean;
  content: LegalCommandContent;
}

function CommandContent({ c }: { c: LegalCommandContent }) {
  switch (c.kind) {
    case 'upload': return <>
      <p>支持普通文档、文本、图片与 PDF；每件不超过 8 MB，仅在中心主机保留。</p>
      <label>选择原件<input type="file" name="original" accept=".txt,.pdf,.docx,.png,.jpg,.jpeg" required /></label>
    </>;
    case 'sign': return <>
      <p>请先取得双方签署后的合同原件，并核对签署日期与签署人。若本合同实际使用了公司印章，请选择已登记完成的对应用印记录。</p>
      <div className="field-grid">
        <Field label="实际签署日期" name="signed_on" value={c.today} type="date" max={c.today} />
        <label>签署方式<select name="method"><option value="paper">纸质签署</option><option value="electronic">电子方式签署</option></select></label>
        <Field label="我方签署人" name="our_signer" value="" minLength={2} maxLength={120} />
        <Field label="对方签署人" name="counterparty_signer" value="" minLength={2} maxLength={120} />
      </div>
      <label>关联合同用印结果<select name="seal_id"><option value="">未使用印章，或本次不关联</option>
        {c.seals.map(o => <option key={o.id} value={o.id} disabled={!o.current}>{o.label}</option>)}</select></label>
      <p><LegalAction label="先办理这份合同的用印" sealNew={c.record} /></p>
      <EvidenceList items={c.evidence} />
    </>;
    case 'evidence': return <><p>{c.text}</p><EvidenceList items={c.evidence} /></>;
    case 'editors': return <>
      {c.plan ? <p>请对照整份合同列齐安排；确认后新增或变更须保留依据。</p> : null}
      <Editors first={c.terms} kinds={c.kinds} plan={c.plan} />
      {c.plan ? null : <EvidenceList items={c.evidence} />}
    </>;
    case 'result': return <>
      <p>{c.title}</p><p className="note-block">{c.note}</p>
      <Field label="实际办理日期" name="occurred_on" value={c.today} type="date" max={c.today} />
      <EvidenceList items={c.evidence} />
    </>;
    case 'reschedule': return <>
      <p>只改变跟进提醒，不改变合同约定日期。</p>
      <Field label="再次提醒日期" name="reminder_due" value={c.due} type="date" />
    </>;
    case 'plain': return <p>{c.text}</p>;
    case 'renewal': return <>
      <Summary rows={c.rows} />
      <p>此操作只建立旧合同续约事项与新合同的核对关系，不替你签署合同，也不改变两份合同的状态。</p>
      <EvidenceList items={c.evidence} />
    </>;
    case 'financial': return <>
      <Summary rows={c.rows} />
      <ul>{c.items.map((t, i) => <li key={i}>{t}</li>)}</ul>
      <p>关联只建立核对关系，不会发起转账。尚有未结金额时，仍可关联并继续跟进。</p>
      <EvidenceList items={c.evidence} />
    </>;
  }
}

export function LegalCommand({ action, item, label, noteLabel, noteMax, confirm, content }: LegalCommandProps) {
  return (
    <form id="legal-command" data-action={action} data-item={item}>
      <CommandContent c={content} />
      <label>{noteLabel}<textarea name="note" required minLength={2} maxLength={noteMax} /></label>
      {confirm ? <Confirm /> : null}
      <div className="form-footer"><button className="primary">{label}</button><Back /></div>
    </form>
  );
}

// ---- 选择财务分期 / 已签署的新合同 ----

export interface LegalPreviewProps {
  kind: 'financial' | 'renewal'; item: string; notice: string | null; canSubmit: boolean;
  options: { value: string; label: string; meta: string; problems: string[]; disabled: boolean }[];
}

export function LegalPreview({ kind, item, notice, canSubmit, options }: LegalPreviewProps) {
  const financial = kind === 'financial';
  return (
    <form id={financial ? 'legal-financial-preview' : 'legal-renewal-preview'} data-item={item}>
      <p>{financial ? '只显示本合同已确认的同方向往来。可选择多期，合计金额与最后到期日须符合本项约定。' : '续约是一份独立的新合同，不是替换旧合同版本。请先在合同清单登记新合同，并核对双方签署原件。'}</p>
      <fieldset className="emp-evidence"><legend>{financial ? '选择对应分期' : '同一对方主体的合同'}</legend>
        {options.length ? options.map(o => (
          <label key={o.value} className="check">
            <input type={financial ? 'checkbox' : 'radio'} name={financial ? 'term' : 'successor_id'} value={o.value} disabled={o.disabled} />
            <span>{o.label}{o.meta ? <small>{o.meta}</small> : null}{o.problems.map((p, i) => <small key={i}>{p}</small>)}</span>
          </label>
        )) : <p>{financial ? '没有可关联的分期。请先在应收应付中以本合同为依据建立并确认往来。' : '还没有可关联的新合同。请先返回合同清单登记并核对签署原件。'}</p>}
      </fieldset>
      {notice ? <p>{notice}</p> : null}
      <div className="form-footer"><button className="primary" disabled={!canSubmit}>{financial ? '核对所选分期' : '核对所选新合同'}</button><Back /></div>
    </form>
  );
}
