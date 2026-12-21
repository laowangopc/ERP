// 订阅账单与付款 (web/subscription_billing.js). The host loads, words and writes everything; these
// pages lay the data out. Buttons keep data-sub-bill / data-period, forms keep their ids and fields.
import { useEffect, useState } from 'react';
import { Confirm, Summary, type Rows } from './Legal';

function BillAction({ action, label, period = '', bill, owner }: { action: string; label: string; period?: string; bill?: string; owner?: string }) {
  return <button type="button" data-sub-bill={action} data-period={period} data-bill-id={bill} data-owner-id={owner}>{label}</button>;
}
const Problems = ({ list }: { list: string[] }) => <div role="alert"><ul>{list.map((t, i) => <li key={i}>{t}</li>)}</ul></div>;

export interface BillingPeriod {
  number: string; title: string; status: string; rows: Rows; problems: string[];
  bills: { id: string; text: string }[]; action: { action: string; label: string } | null;
}
export type BillingCardData = { error: string } | {
  shown: BillingPeriod; others: BillingPeriod[] | null; history: string[];
};

function Period({ p }: { p: BillingPeriod }) {
  return (
    <section className="note-block" data-billing-period={p.number}><h4>{p.title}</h4><p className="status">{p.status}</p>
      <Summary rows={p.rows} />
      {p.problems.length ? <Problems list={p.problems} /> : null}
      <div>{p.bills.map(b => <p key={b.id}>{b.text} <BillAction action="bill" label="打开原账单" period={p.number} bill={b.id} /></p>)}</div>
      <div className="actions">{p.action ? <BillAction {...p.action} period={p.number} /> : null}</div>
    </section>
  );
}

/** `load` settles with the card once the host has checked it, or null when a newer one replaced it. */
export function BillingCard({ owner, load }: { owner: string; load: Promise<BillingCardData | null> }) {
  const [card, setCard] = useState<BillingCardData | null>(null);
  useEffect(() => {
    let live = true;
    load.then(value => { if (live) setCard(value); });
    return () => { live = false; };
  }, [load]);
  return (
    <section className="section-gap" data-subscription-billing-owner={owner}><h3>账单与付款</h3>
      {!card ? <p>正在核对本期账单与实际付款…</p> : 'error' in card ? <p role="alert">{card.error}</p> : <>
        <p className="small muted">约定费用不等于已经付款。先对照原件确认账单所属周期，再读取财务台账的实际付款与退款；这里不会转账或扣费。</p>
        <Period p={card.shown} />
        {card.others ? <details className="section-gap"><summary>查看其他周期账单</summary>{card.others.map(p => <Period key={p.number} p={p} />)}</details> : null}
        <details className="section-gap"><summary>查看账单关联历史（{card.history.length}）</summary>
          {card.history.length ? card.history.map((t, i) => <p key={i}>{t}</p>) : <p>还没有账单关联历史。</p>}</details>
        <div className="actions section-gap"><BillAction action="export" label="下载账单、付款与直接凭据" /></div>
      </>}
    </section>
  );
}

export interface BillingFormProps { owner: string; lead: string; fee: string; notice: string; items: { id: string; label: string; claimed: boolean }[] }

export function BillingForm({ owner, lead, fee, notice, items }: BillingFormProps) {
  return (
    <form id="subscription-billing-form">
      <p>{lead}</p><p>{fee}</p>
      <fieldset><legend>选择本期完整账单</legend>{items.map(b => (
        <label key={b.id} className="check"><input name="obligation_ids" type="checkbox" value={b.id} disabled={b.claimed} /><span>{b.label}</span></label>
      ))}</fieldset>
      {items.length ? null : <p>没有可选账单。请先在财务“应收应付”中登记、上传原件并确认账单，再返回订阅核对。</p>}
      <p className="small muted">{notice}</p>
      <div className="actions"><button className="primary" id="billing-preview">核对所选账单与金额</button><BillAction action="return" label="返回订阅" owner={owner} /></div>
      {/* The host mounts BillingPreview here; React leaves this empty node alone. */}
      <div data-billing-preview="" />
    </form>
  );
}

/** Mounted inside BillingForm, so its fields belong to that form. `rows: null` = the choice changed. */
export function BillingPreview({ rows, problems }: { rows: Rows | null; problems: string[] }) {
  if (!rows) return <p>账单选择已改变，请重新核对金额。</p>;
  return (
    <section className="note-block section-gap"><h3>所选账单核对结果</h3><Summary rows={rows} />
      {problems.length ? <Problems list={problems} /> : <>
        <label>周期归属核对说明<textarea name="note" required minLength={2} maxLength={1000} /></label>
        <label className="check"><input name="confirmed" type="checkbox" required /><span>我已对照账单原件，确认所选账单属于这一订阅周期；关联不代表已付款。</span></label>
        <BillAction action="link" label="确认关联本期账单" />
      </>}
    </section>
  );
}

export function BillingUnlink({ owner }: { owner: string }) {
  return (
    <form id="subscription-billing-unlink">
      <p>只解除订阅与账单的对应关系，财务账单、实际付款、退款和历史均保留。不会撤销转账。</p>
      <label>解除原因<textarea name="note" required minLength={2} maxLength={1000} /></label>
      <Confirm />
      <div className="actions"><button className="primary">确认解除账单关联</button><BillAction action="return" label="返回订阅" owner={owner} /></div>
    </form>
  );
}
