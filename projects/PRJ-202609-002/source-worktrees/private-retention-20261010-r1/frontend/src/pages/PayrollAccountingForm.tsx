import { useEffect, useState, type FormEvent } from 'react';
import { BUSINESS_CORE, request, type BusinessRecord } from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/**
 * 业务办理 · 薪资汇总入账 / 薪资付款与收回 (replaces web/office_payroll_forms.js).
 * Same fields, wording and command as the classic dialog. Only approved payroll totals and their
 * source numbers are read here; employee lines stay on the payroll page.
 */
interface Master { id: string; code: string; name: string }
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商（可选）'], ['project', '项目'], ['cost_center', '成本中心']];
/** A payroll release offered by /payroll-sources. */
interface Release { id: string; version: number; code: string; period: string; totals: { gross: string; net: string }; accounting_active?: boolean }
interface Account { data: { code: string; name: string; purpose?: string } }
interface Page<T> { items: T[]; next?: string | null }
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;

export type PayrollAccountingKind = 'payroll_accrual' | 'payroll_settlement';

const today = () => new Date().toLocaleDateString('sv-SE');
const releaseLabel = (x: Release) => x.code + ' · ' + x.period + ' · 收入 ' + money(x.totals.gross) + ' 元 · 应付净额 ' + money(x.totals.net) + ' 元';
const accrualLabel = (x: BusinessRecord) => x.data.code + ' · ' + x.data.payroll_period + ' · 净额 ' + money(x.data.net) + ' 元';
const paymentLabel = (x: BusinessRecord) => x.data.code + ' · ' + x.data.title + ' · ' + money(x.data.total) + ' 元';
/** Adds new rows and refreshes rows already listed, keeping their place. */
function merge<T extends { id: string }>(list: T[], found: T[]) {
  const next = [...list];
  for (const row of found) { const i = next.findIndex((x) => x.id === row.id); if (i < 0) next.push(row); else next[i] = row; }
  return next;
}

export interface PayrollAccountingFormProps {
  base?: string;
  kind: PayrollAccountingKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** For a new settlement started from an accrual's detail. */
  accrualId?: string | null;
  masters: Record<RefKey, Master[]>;
  accounts: Account[];
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function PayrollAccountingForm({ base = BUSINESS_CORE, kind, row = null, accrualId = null, masters, accounts, kindLabel, onSaved }: PayrollAccountingFormProps) {
  const accrual = kind === 'payroll_accrual';
  const d: Data = row?.data || {};
  const [releases, setReleases] = useState<Release[] | null>(null);
  const [accruals, setAccruals] = useState<BusinessRecord[] | null>(null);
  const [payments, setPayments] = useState<BusinessRecord[]>([]);
  const [loadError, setLoadError] = useState('');
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => accrual
    ? { release_id: d.release_id || '', posting_date: d.posting_date || today(), ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, d.references?.[k]?.id || ''])) }
    : { accrual_id: d.accrual_id || accrualId || '', liability: d.liability || 'salary', direction: d.direction || 'pay', total: d.total || '', posting_date: d.posting_date || today(), bank_account: d.bank_account || '', refund_of: d.refund_of || '', correction_code: '' });
  const [query, setQuery] = useState({ source: '', payment: '' });
  const [found, setFound] = useState('');
  const [finding, setFinding] = useState(false);
  const [reason, setReason] = useState('');
  const [key] = useState(() => crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));

  useEffect(() => {
    const abort = new AbortController();
    const get = <T,>(path: string) => request<T>(base + path, { signal: abort.signal });
    (async () => {
      if (accrual) {
        const list = (await get<Page<Release>>('/payroll-sources?limit=100')).items;
        if (row && !list.some((x) => x.id === d.release_id)) list.unshift(await get<Release>('/payroll-sources/' + encodeURIComponent(d.release_id)));
        setReleases(list);
      } else {
        const list = (await get<Page<BusinessRecord>>('/documents/payroll_accrual?status=posted&limit=100')).items;
        const id = d.accrual_id || accrualId;
        if (id && !list.some((x) => x.id === id)) list.unshift((await get<{ record: BusinessRecord }>('/record/' + encodeURIComponent(id))).record);
        const paid = (await get<Page<BusinessRecord>>('/documents/payroll_settlement?status=posted&limit=100')).items;
        setPayments(paid.filter((x) => x.data.direction === 'pay'));
        setAccruals(list);
      }
    })().catch((err) => { if ((err as Error).name !== 'AbortError') setLoadError(message(err, '来源暂时无法读取，请刷新重试。')); });
    return () => abort.abort();
    // The opened draft and seed do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accrual, base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (accrual ? !releases : !accruals) return <p className="muted">正在读取来源…</p>;

  const find = async (payment: boolean) => {
    const q = (payment ? query.payment : query.source).trim();
    setError('');
    if (!q) { setError('请先填写来源编号或工资月份。'); return; }
    setFinding(true);
    try {
      const path = payment ? '/documents/payroll_settlement?' + new URLSearchParams({ status: 'posted', limit: '100', q })
        : accrual ? '/payroll-sources?' + new URLSearchParams({ limit: '100', q })
          : '/documents/payroll_accrual?' + new URLSearchParams({ status: 'posted', limit: '100', q });
      let count: number;
      let more: boolean;
      if (accrual && !payment) {
        const result = await request<Page<Release>>(base + path);
        const hits = result.items.filter((x) => !x.accounting_active || x.id === d.release_id);
        setReleases((list) => merge(list || [], hits)); count = hits.length; more = !!result.next;
      } else {
        const result = await request<Page<BusinessRecord>>(base + path);
        const hits = payment ? result.items.filter((x) => x.data.direction === 'pay') : result.items;
        if (payment) setPayments((list) => merge(list, hits)); else setAccruals((list) => merge(list || [], hits));
        count = hits.length; more = !!result.next;
      }
      setFound('本次找到 ' + count + ' 项。' + (more ? '还有更多记录，请用完整编号缩小范围。' : ''));
    } catch (err) {
      setError(message(err, '来源暂时无法查找，请稍后重试。'));
    } finally {
      setFinding(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      let fields: Data;
      if (accrual) {
        const source = releases!.find((x) => x.id === v.release_id);
        if (!source) throw Error('请选择当前核准薪资汇总。');
        fields = { release_id: source.id, release_version: source.version, posting_date: v.posting_date,
          references: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null])) };
      } else {
        const source = accruals!.find((x) => x.id === v.accrual_id);
        if (!source) throw Error('请选择已入账薪资汇总。');
        fields = { accrual_id: source.id, accrual_version: source.version, posting_date: v.posting_date, liability: v.liability, direction: v.direction,
          total: v.total, bank_account: v.bank_account, refund_of: v.direction === 'refund' ? v.refund_of || null : null, correction_of: d.correction_of || null };
        const code = v.correction_code.trim();
        if (code) {
          const result = await request<Page<BusinessRecord>>(base + '/documents/payroll_settlement?' + new URLSearchParams({ q: code, status: 'cancelled', limit: '100' }));
          const matches = result.items.filter((x) => x.data.code === code);
          if (matches.length !== 1) throw Error('未找到对应的已冲销薪资资金单，请核对编号。');
          fields.correction_of = matches[0].id;
        }
      }
      const path = row ? `/record/${kind}/${encodeURIComponent(row.id)}/actions/edit` : `/create/${kind}`;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason, fields } }));
    } catch (err) {
      setError(message(err, '草稿未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const choose = (label: string, name: string, list: { id: string; label: string }[], required = true) => (
    <label key={name}>{label}<select name={name} required={required} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );

  return (
    <form id="payroll-accounting-form" aria-label={(row ? '修改' : '新建') + kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {accrual ? <>
          {choose('已核准薪资汇总', 'release_id', releases!.filter((x) => !x.accounting_active || x.id === d.release_id).map((x) => ({ id: x.id, label: releaseLabel(x) })))}
          {text('记账日期', 'posting_date', 'date')}
          <p>这里只读取核准总额和来源编号。员工明细、个人账户和工资原件保留在人事工资资料页。</p>
          <fieldset><legend>费用归属</legend>
            {REFS.map(([k, label]) => choose(label, 'ref_' + k, masters[k].map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), false))}
          </fieldset>
        </> : <>
          {choose('已入账薪资汇总', 'accrual_id', accruals!.map((x) => ({ id: x.id, label: accrualLabel(x) })))}
          {choose('款项类别', 'liability', [{ id: 'salary', label: '工资净额' }, { id: 'withheld', label: '代扣及单位承担待缴款' }, { id: 'other_deductions', label: '其他扣款待结算' }])}
          {choose('办理方向', 'direction', [{ id: 'pay', label: '登记已发生的付款' }, { id: 'refund', label: '登记已付款项收回' }])}
          {text('本次金额（元）', 'total', 'number', { min: '0.01', step: '0.01' })}
          {text('实际资金记账日期', 'posting_date', 'date')}
          {choose('银行科目', 'bank_account', accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })))}
          {choose('收回对应的原付款', 'refund_of', payments.map((x) => ({ id: x.id, label: paymentLabel(x) })), false)}
          {text('更正的已冲销资金单号（可选）', 'correction_code', 'text', { maxLength: '80' }, false)}
          <p>付款和收回分别保留原登记与审批，不向银行发送指令。工资原件由有薪资资料权限的管理员上传和核对。</p>
        </>}
        <label>按汇总编号或工资月份查找来源<input name="source_query" maxLength={160} value={query.source} onChange={(e) => setQuery({ ...query, source: e.target.value })} /></label>
        <button type="button" disabled={finding} onClick={() => find(false)}>查找并加入来源</button>
        {!accrual && <>
          <label>按原付款编号查找收回来源<input name="payment_query" maxLength={160} value={query.payment} onChange={(e) => setQuery({ ...query, payment: e.target.value })} /></label>
          <button type="button" disabled={finding} onClick={() => find(true)}>查找并加入原付款</button>
        </>}
        <p id="payroll-source-result" className="muted" aria-live="polite">{found}</p>
        <label>办理说明<textarea name="reason" required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <button type="submit" disabled={busy}>保存草稿</button>
      </div>
    </form>
  );
}
