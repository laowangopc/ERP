import { useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';

/**
 * 业务办理 · 账套与基础资料 (replaces the last branches of web/office_business_forms.js):
 * 业务账套、开设会计年度、业务科目设置、保存汇总报告，以及品目、仓库、会计科目、客户资料.
 * Same fields, defaults and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Master { id: string; code: string; name: string; status?: string }
interface Account { data: { code: string; name: string; purpose?: string } }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';

export type SetupKind = 'book' | 'open_year' | 'account_mapping' | 'report' | 'item' | 'warehouse' | 'account' | 'customer';
const MASTER_KINDS: SetupKind[] = ['item', 'warehouse', 'account', 'customer'];
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
const CATEGORIES: Option[] = [{ id: 'asset', label: '资产' }, { id: 'liability', label: '负债' }, { id: 'equity', label: '权益' }, { id: 'income', label: '收入' }, { id: 'expense', label: '费用' }];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
const refValue = (refs: Data | undefined, k: string) => s(refs?.[k]?.id || (typeof refs?.[k] === 'string' ? refs[k] : ''));

export interface SetupFormProps {
  base?: string;
  kind: SetupKind;
  /** The master record being edited, if any. */
  row?: BusinessRecord | null;
  /** The business purposes an account can serve, in display order. */
  accountPurposes?: { purpose: string; name: string }[];
  /** The book's current purpose → account code mapping. */
  bookAccounts?: Record<string, string>;
  accounts?: Account[];
  historicalMasters?: Record<RefKey, Master[]>;
  /** The overview's current range and filters a saved report starts from. */
  dateFrom?: string | null;
  dateTo?: string | null;
  filters?: Data | null;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function SetupForm({ base = BUSINESS_CORE, kind, row = null, accountPurposes = [], bookAccounts = {}, accounts = [],
  historicalMasters = { organization: [], supplier: [], project: [], cost_center: [] }, dateFrom = null, dateTo = null, filters = null, kindLabel, onSaved }: SetupFormProps) {
  const d: Data = row?.data || {};
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [v, setV] = useState<Record<string, string>>(() => ({
    company_name: '', year: today().slice(0, 4), date_from: s(dateFrom) || today(), date_to: s(dateTo) || today(),
    code: s(d.code), name: s(d.name), status: s(d.status), unit: s(d.unit), specification: s(d.specification), location: s(d.location), category: '', purpose: '', reason: '',
    ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, refValue(filters || {}, k)])),
    ...Object.fromEntries(accountPurposes.map(({ purpose }) => ['mapping_' + purpose, s(bookAccounts[purpose])])),
  }));
  const [key] = useState(newId);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));

  const fields = (): Data => {
    switch (kind) {
      case 'book': return { company_name: v.company_name, year: Number(v.year), currency: 'CNY', confirmed };
      case 'open_year': return { year: Number(v.year) };
      case 'account_mapping': return Object.fromEntries(accountPurposes.map(({ purpose }) => [purpose, v['mapping_' + purpose]]).filter(([, code]) => code));
      case 'report': return { date_from: v.date_from, date_to: v.date_to,
        filters: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k]]).filter(([, id]) => id)) };
      default: {
        const data: Data = { name: v.name, ...(row ? { status: v.status } : { code: v.code }) };
        if (kind === 'item') Object.assign(data, { specification: v.specification, ...(!row ? { unit: v.unit } : {}) });
        if (kind === 'warehouse') data.location = v.location;
        if (kind === 'account' && !row) Object.assign(data, { category: v.category, purpose: v.purpose });
        return data;
      }
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const path = row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit'
        : ['report', 'open_year', 'account_mapping'].includes(kind) ? '/book/' + kind : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: fields() } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const select = (label: string, name: string, list: Option[], required = true) => (
    <label key={name}>{label}<select name={name} required={required} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={v[name] ?? ''} onChange={(e) => set(name, e.target.value)} /></label>
  );
  const yearAttrs = { min: '2000', max: '2100', step: '1' };

  let body: ReactNode;
  if (kind === 'book') {
    body = <>
      {text('公司名称', 'company_name', 'text', { maxLength: '120' })}
      {text('会计年度', 'year', 'number', yearAttrs)}
      <p>币种为人民币。初始科目可在会计科目页核对和调整；原有业务和资金记录保留。</p>
      <label className="check-row"><input type="checkbox" name="confirmed" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />我已核对本公司的账套设置</label>
    </>;
  } else if (kind === 'open_year') {
    body = text('新开会计年度', 'year', 'number', yearAttrs);
  } else if (kind === 'account_mapping') {
    body = <>
      <p>业务单据将使用所选科目记账。已有余额的库存、往来和资产科目须先结清后调整。</p>
      {accountPurposes.map(({ purpose, name }) => select(name, 'mapping_' + purpose,
        accounts.filter((x) => x.data.purpose === purpose).map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name })),
        // A purpose already mapped must stay mapped; an unmapped one may stay empty.
        Boolean(bookAccounts[purpose])))}
    </>;
  } else if (kind === 'report') {
    body = <>
      {text('开始日期', 'date_from', 'date')}
      {text('结束日期', 'date_to', 'date')}
      <fieldset><legend>归属筛选（可选）</legend>{REFS.map(([k, label]) => select(label, 'ref_' + k,
        (historicalMasters[k] || []).map((x) => ({ id: x.id, label: x.code + ' · ' + x.name + (x.status !== 'active' ? '（历史资料）' : '') })), false))}</fieldset>
    </>;
  } else if (MASTER_KINDS.includes(kind)) {
    body = <>
      {!row && text('编号', 'code', 'text', { maxLength: '40' })}
      {text('名称', 'name', 'text', { maxLength: '120' })}
      {row && select('启用状态', 'status', [{ id: 'active', label: '启用' }, { id: 'inactive', label: '停用' }])}
      {kind === 'item' && <>
        {!row && text('计量单位', 'unit', 'text', { maxLength: '20' })}
        {text('规格', 'specification', 'text', { maxLength: '200' }, false)}
      </>}
      {kind === 'warehouse' && text('位置', 'location', 'text', { maxLength: '200' }, false)}
      {kind === 'account' && !row && <>
        {select('科目类别', 'category', CATEGORIES)}
        {select('业务用途', 'purpose', accountPurposes.map((x) => ({ id: x.purpose, label: x.name })))}
      </>}
    </>;
  }

  return (
    <form id="setup-document" aria-label={kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {body}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
