// 财务账户 (web/finance_accounts.js) and the account picker shared by 收付款 forms. The host reads,
// words and writes; buttons keep data-finance-account / data-id, the form keeps its id and fields.
import { useState } from 'react';
import { Summary, type Rows } from './Legal';
import { Field, type SealField } from './Seals';

interface AccountButton { label: string; action: string; id?: string }
const Act = ({ label, action, id = '' }: AccountButton) => <button type="button" data-finance-account={action} data-id={id}>{label}</button>;

export function FinanceAccounts({ rows }: { rows: { id: string; title: string; meta: string }[] }) {
  return <>
    <p className="note-block">把常用账户登记一次，收付款和银行流水都从这里选择。这里只记识别资料，不连接银行；不要填写完整账号、密码或验证码。</p>
    <div className="actions"><Act label="登记财务账户" action="new" /></div>
    {rows.length ? rows.map(row => (
      <article key={row.id} className="record"><div className="record-main"><p className="record-title">{row.title}</p><p>{row.meta}</p></div>
        <Act label="查看账户资料" action="open" id={row.id} /></article>
    )) : <p>尚未登记账户。先登记常用账户，再在收付款和银行导入时选择。</p>}
  </>;
}

export interface FinanceAccountDetailProps { rows: Rows; actions: AccountButton[]; history: { title: string; note: string; change: string }[] }

export function FinanceAccountDetail({ rows, actions, history }: FinanceAccountDetailProps) {
  return <>
    <Summary rows={rows} />
    <p className="small muted">账户编号、银行和尾号保留登记时资料。账户实际变更时请另建账户；更改名称或暂停不会改写旧流水，也不代表银行关户。</p>
    <div className="actions">{actions.map(b => <Act key={b.action} {...b} />)}</div>
    <details className="section-gap"><summary>查看账户办理记录</summary>
      {history.map((h, i) => <article key={i} className="wf-material"><p>{h.title}</p><p>{h.note}</p>{h.change ? <p>{h.change}</p> : null}</article>)}</details>
  </>;
}

export interface FinanceAccountFormProps { action: string; id: string; version: string; fields: SealField[]; hint: string; testCheck: boolean; submit: string }

export function FinanceAccountForm({ action, id, version, fields, hint, testCheck, submit }: FinanceAccountFormProps) {
  const inputs = fields.map(f => <Field key={f.name} {...f} />);
  return (
    <form id="finance-account-form" data-action={action} data-id={id} data-version={version}>
      {fields.length > 1 ? <div className="field-grid">{inputs}</div> : inputs}
      {hint ? <p className={fields.length ? 'small muted' : undefined}>{hint}</p> : null}
      {testCheck ? <label className="check"><input type="checkbox" name="synthetic" required />我确认这里只填写测试资料，不含真实人员或合同信息。</label> : null}
      <label>核对说明<textarea name="note" required minLength={2} maxLength={500} /></label>
      <label className="check"><input name="confirmed" type="checkbox" required />我已核对账户资料和本次操作</label>
      <div className="form-footer"><button className="primary">{submit}</button><Act label="返回账户列表" action="list" /></div>
    </form>
  );
}

export interface AccountChoices { options: { id: string; key: string; version: number; label: string }[]; chosen: string; alias: string }

/** Pick a registered account, or keep the old free-text alias. Read back by FinanceAccountsUI.values(). */
export function AccountPicker({ options, chosen, alias }: AccountChoices) {
  const [id, setId] = useState(chosen);
  return (
    <fieldset className="section-gap"><legend>选择资金账户</legend>
      <label>财务账户<select name="account_choice" aria-label="财务账户" value={id} onChange={e => setId(e.target.value)}>
        <option value="">按原有账户别名登记</option>
        {options.map(o => <option key={o.id} value={o.id} data-match-key={o.key} data-version={o.version}>{o.label}</option>)}</select></label>
      <label data-legacy-account="" hidden={!!id}>账户别名<input name="account" defaultValue={alias} minLength={2} maxLength={80} disabled={!!id} required={!id} /></label>
      <p className="small muted">新账户请先登记后选择。旧别名保留原样，不会自动合并；暂停的账户不用于新登记。</p>
    </fieldset>
  );
}
