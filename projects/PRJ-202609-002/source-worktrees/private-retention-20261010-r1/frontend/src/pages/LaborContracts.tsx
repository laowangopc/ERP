// 劳动合同 (web/labor_contracts.js). The host reads, guards stale reads, builds every text and
// sends every write; these pages lay the data out. Buttons keep data-lc + data-id, forms keep
// lc-link / lc-end with their data-* and field names.
import { Confirm } from './Legal';

export interface LcButton { action: string; label: string; id?: string; primary?: boolean }
export const LcAction = ({ action, label, id = '', primary }: LcButton) =>
  <button type="button" data-lc={action} data-id={id} className={primary ? 'primary' : undefined}>{label}</button>;

export interface LaborContractsProps {
  notice: string;
  review: string | null;
  actions: LcButton[];
  missing: boolean;
  rows: {
    id: string; focus: boolean; title: string; period: string; checked: boolean; attention: boolean;
    legal: string; originals: { href: string; label: string }[];
    problem: string | null; end: string | null; actions: LcButton[];
  }[];
}

export function LaborContracts(p: LaborContractsProps) {
  return <>
    <p className="note-block">{p.notice} 到期提醒提前 60 天在站内出现；已读不等于续签或终止。</p>
    {p.review ? <p className="note-block">{p.review}</p> : null}
    <div className="actions">{p.actions.map((b, i) => <LcAction key={i} {...b} />)}</div>
    {p.missing ? <p className="small muted">还没有与该员工姓名一致、且签署原件可核对的法务合同。请先在法务事项完成合同确认、上传双方签署原件并登记线下签署结果。</p> : null}
    <section className="section-gap"><h3>合同期限与历史</h3>
      {p.rows.length ? p.rows.map(row => (
        <article key={row.id} className="record lc-record" data-lc-focus={row.focus ? 'true' : undefined}>
          <div className="record-main">
            <p className="record-title">{row.title}</p>
            <p className="record-meta"><span>{row.period}</span><span className={'status' + (row.attention ? ' attention' : '')}>{row.checked ? '签署依据可核对' : '签署依据需复核'}</span></p>
            <p className="small muted">法务合同：{row.legal} · 原件：{row.originals.length ? row.originals.map((o, i) => [i ? '、' : null,
              <a key={i} href={o.href} target="_blank" rel="noopener noreferrer">{o.label}</a>]) : '无'}</p>
            {row.problem !== null ? <p className="note-block">{row.problem}</p> : null}
            {row.end ? <p className="small">{row.end}</p> : null}
          </div>
          <div className="actions">{row.actions.map((b, i) => <LcAction key={i} {...b} />)}</div>
        </article>
      )) : <p className="muted">尚未关联劳动合同。</p>}
    </section>
  </>;
}

export interface LaborContractLinkProps {
  previous: string; renew: boolean; start: string;
  choices: { value: string; label: string }[];
}

export function LaborContractLink({ previous, renew, start, choices }: LaborContractLinkProps) {
  return (
    <form id="lc-link" data-previous={previous}>
      <p className="note-block">请对照线下双方签署的完整原件逐项核对合同期限。续签必须选择另一份已签法务合同；不会自动改变员工在职状态。</p>
      <label>已签法务合同<select name="legal_contract_id" required>{choices.map(c => <option key={c.value} value={c.value}>{c.label}</option>)}</select></label>
      <div className="field-grid">
        <label>合同开始日期<input name="start_on" type="date" defaultValue={start} required /></label>
        <label>合同结束日期<input name="end_on" type="date" required /></label>
      </div>
      <label>核对说明<textarea name="note" minLength={2} maxLength={1000} required /></label>
      <Confirm />
      <div className="form-footer"><button className="primary">{renew ? '确认续签' : '确认关联'}</button><LcAction action="refresh" label="取消" /></div>
    </form>
  );
}

export interface LaborContractEndProps {
  today: string; endOn: string;
  decisions: { value: string; label: string }[];
  originals: { id: string; label: string }[];
}

export function LaborContractEnd({ today, endOn, decisions, originals }: LaborContractEndProps) {
  return (
    <form id="lc-end">
      <p className="note-block">只记录线下已经发生且已核对的结果。提前终止必须关联法务合同上已关闭的解除决定，并选择员工原件；本操作不会自动办理离职或改变在职状态。</p>
      <div className="field-grid">
        <label>结果类型<select name="result" required><option value="expired">到期终止</option><option value="early">提前终止</option></select></label>
        <label>实际生效日期<input name="effective_on" type="date" defaultValue={today} max={today} required /></label>
      </div>
      <p className="small muted">本期合同结束日期：{endOn}</p>
      <label>提前解除决定<select name="legal_resolution_id"><option value="">到期终止无需选择</option>
        {decisions.map(d => <option key={d.value} value={d.value}>{d.label}</option>)}</select></label>
      {decisions.length ? null : <p className="small muted">当前没有可用于提前终止的已关闭解除决定。可先在法务合同的“解除 / 争议 / 例外”中登记并关闭。</p>}
      <label>事实与依据说明<textarea name="reason" minLength={2} maxLength={1000} required /></label>
      <fieldset><legend>选择员工档案中的原件依据（至少一件）</legend>
        {originals.length ? originals.map(o => <label key={o.id} className="check"><input type="checkbox" name="evidence_ids" value={o.id} />{o.label}</label>)
          : <p className="small muted">暂无可用原件。请返回员工档案中的“转正与任职记录”上传。</p>}
      </fieldset>
      <Confirm />
      <div className="form-footer"><button className="primary">确认登记结果</button><LcAction action="refresh" label="取消" /></div>
    </form>
  );
}
