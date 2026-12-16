import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { BUSINESS_CORE, formMessage, request, type BusinessRecord } from '../lib/api';
import { dec } from './PurchaseForm';

/**
 * 业务办理 · 资产 (replaces the asset_* branches of web/office_business_forms.js):
 * 资产入账、资产折旧、资产保管办理、资产处置核销、资产维修费用应付、资产维修付款与退款.
 * Same fields, defaults, source reads and command per kind as the classic dialog.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Data = Record<string, any>;
interface Page<T> { items: T[]; next?: string | null }
interface Master { id: string; code: string; name: string; status?: string }
interface Account { data: { code: string; name: string; purpose?: string } }
type Option = { id: string; label: string };
type RefKey = 'organization' | 'supplier' | 'project' | 'cost_center';
/** One stock lot from the business summary. */
interface StockLot { lot_id: string; item_id: string; warehouse_id: string; item_name: string; warehouse_name: string; source_codes?: string[]; quantity: string; unit?: string }
/** A closed native repair with a cost that can become a payable. */
interface RepairSource { repair_id: string; asset_code: string; asset_title: string; vendor: string; cost: string; repair_closed: string; asset_card_id: string; asset_card_version: number }
/** An active employee who can hold an asset. */
interface Employee { id: string; code: string; name: string; version: number }

export type AssetKind = 'asset_acquisition' | 'asset_depreciation' | 'asset_operation' | 'asset_disposal' | 'asset_repair_accrual' | 'asset_repair_payment';

export const ASSET_ACTIONS: Record<string, string> = {
  loan: '领用资产', return: '归还资产', transfer: '保管人交接', locate: '变更保管位置', repair_start: '送修登记', repair_finish: '维修结果',
  dispose_request: '申请资产处置', dispose_approve: '核准资产处置', dispose_complete: '登记实际处置结果', dispose_cancel: '撤销待办处置',
};
/** The fields each 保管办理 action records, besides the action and its date. */
const ACTION_FIELDS: Record<string, string[]> = {
  loan: ['employee_id', 'location'], return: ['location'], transfer: ['employee_id', 'location'], locate: ['location'],
  repair_start: ['vendor', 'due', 'approval_reference'], repair_finish: ['outcome', 'amount'], dispose_approve: ['approval_reference'], dispose_complete: ['amount'],
};
const REFS: [RefKey, string][] = [['organization', '组织'], ['supplier', '供应商'], ['project', '项目'], ['cost_center', '成本中心']];
const today = () => new Date().toLocaleDateString('sv-SE');
const newId = () => crypto.randomUUID();
const s = (v: unknown) => (v === null || v === undefined ? '' : String(v));
const positive = (value: unknown) => { const n = dec(value); return n !== null && n > 0n; };
const cents = (value: unknown) => { const n = dec(value); return n === null ? 0n : n / 10000n; };
/** Only assets with an amount left to depreciate can be chosen. */
const depreciable = (rows: BusinessRecord[]) => rows.filter((x) => cents((x.data as Data).cost) > cents((x.data as Data).residual_value));
export function nextMonth(m: string) { const [y, n] = m.split('-').map(Number); return String(n === 12 ? y + 1 : y) + '-' + String(n === 12 ? 1 : n + 1).padStart(2, '0'); }
export function previousMonth(day = today()) { const [y, m] = day.split('-').map(Number); return String(m === 1 ? y - 1 : y) + '-' + String(m === 1 ? 12 : m - 1).padStart(2, '0'); }
const refValue = (refs: Data, k: string) => s(refs?.[k]?.id || (typeof refs?.[k] === 'string' ? refs[k] : ''));
const merge = <T extends { id: string }>(list: T[], found: T[]) => { const map = new Map(list.map((x) => [x.id, x])); found.forEach((x) => map.set(x.id, x)); return [...map.values()]; };
/** Defaults of the action-specific fields (classic `assetOperationFields`). */
function actionDefaults(action: string, d: Data, nativeLocation: string): Record<string, string> {
  const custody = ['loan', 'return', 'transfer'].includes(action);
  return { employee_id: s(d.employee_id), employee_query: '', location: s(d.location) || (custody ? nativeLocation : ''), vendor: s(d.vendor), due: s(d.due) || today(),
    approval_reference: s(d.approval_reference), outcome: s(d.outcome) || 'working', amount: s(d.amount) || '0.00' };
}

export interface AssetFormProps {
  base?: string;
  kind: AssetKind;
  /** The draft being edited, if any. */
  row?: BusinessRecord | null;
  /** The asset card a 保管办理 or 处置核销 starts from (or the draft's asset). */
  assetId?: string | null;
  /** The native repair a payable starts from. */
  repairId?: string | null;
  /** The repair payable a payment starts from. */
  accrualId?: string | null;
  direction?: string | null;
  masters: Record<RefKey, Master[]>;
  historicalMasters: Record<RefKey, Master[]>;
  accounts: Account[];
  /** The book's default bank account code. */
  defaultBank?: string;
  kindLabel: string;
  onSaved: (record: BusinessRecord) => void;
}

export function AssetForm({ base = BUSINESS_CORE, kind, row = null, assetId = null, repairId = null, accrualId = null, direction = null,
  masters, historicalMasters, accounts, defaultBank = '', kindLabel, onSaved }: AssetFormProps) {
  const d: Data = row?.data || {};
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [lots, setLots] = useState<StockLot[]>([]);
  const [assets, setAssets] = useState<BusinessRecord[]>([]);
  const [chosenAssets, setChosenAssets] = useState<string[]>(() => (d.lines || []).map((x: Data) => x.asset_id));
  const [asset, setAsset] = useState<{ record: BusinessRecord; native: Data } | null>(null);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [repairs, setRepairs] = useState<RepairSource[]>([]);
  const [accruals, setAccruals] = useState<BusinessRecord[]>([]);
  const [payments, setPayments] = useState<BusinessRecord[]>([]);
  const [note, setNote] = useState('');
  const [v, setV] = useState<Record<string, string>>((): Record<string, string> => {
    const nf: Data = d.native_fields || {};
    return {
      posting_date: s(d.posting_date) || today(), reason: '',
      // 资产入账
      lot_choice: '', asset_code: s(d.asset_code), title: s(d.title), location: s(d.location), serial: s(d.serial), life_months: s(d.life_months) || '36',
      residual_value: s(d.residual_value) || '0.00', depreciation_start: s(d.depreciation_start) || nextMonth(today().slice(0, 7)),
      // 资产折旧
      month: s(d.month) || previousMonth(), source_query: '',
      // 保管办理
      asset_action: s(nf.action) || 'locate', occurred_on: s(nf.occurred_on) || today(),
      // 处置核销 / 维修付款
      bank_account: s(d.bank_account) || defaultBank, bank_reference: s(d.bank_reference),
      // 维修应付
      repair_source: s(d.repair_id) || s(repairId), supplier_id: s(d.references?.supplier?.id), description: s(d.description) || '资产维修费用',
      party_relation: s(d.party_relation), invoice_number: s(d.invoice_number), invoice_date: s(d.invoice_date),
      // 维修付款
      repair_accrual: s(d.asset_repair_accrual_id) || s(accrualId), direction: s(d.direction) || s(direction) || 'payment', amount: s(d.amount), original_payment_id: s(d.original_payment_id),
      ...Object.fromEntries(REFS.map(([k]) => ['ref_' + k, refValue(d.references, k)])),
    };
  });
  // 保管办理 fields that depend on the chosen action; kept apart so a new action starts afresh.
  const [act, setAct] = useState<Record<string, string>>({});
  const [key] = useState(newId);
  const set = (name: string, value: string) => setV((all) => ({ ...all, [name]: value }));
  const setActField = (name: string, value: string) => setAct((all) => ({ ...all, [name]: value }));
  const documents = async (k: string, q = '') => (await request<Page<BusinessRecord>>(base + '/documents/' + k + '?'
    + new URLSearchParams({ status: k === 'fixed_asset' ? 'active' : 'posted', limit: '100', q }))).items;

  useEffect(() => {
    let live = true;
    (async () => {
      if (kind === 'asset_acquisition') {
        const day = today();
        const result = await request<{ stock?: StockLot[] }>(base + '/summary?' + new URLSearchParams({ date_from: day.slice(0, 4) + '-01-01', date_to: day }));
        if (!live) return;
        const found = (result?.stock || []).filter((x) => positive(x.quantity));
        setLots(found);
        const i = found.findIndex((x) => x.lot_id === d.lot_id && x.item_id === d.item_id && x.warehouse_id === d.warehouse_id);
        if (i >= 0) set('lot_choice', String(i));
      }
      if (kind === 'asset_depreciation') {
        const found = depreciable(await documents('fixed_asset'));
        if (!live) return;
        setAssets(found);
      }
      if (kind === 'asset_operation' || kind === 'asset_disposal') {
        const id = s(d.asset_id) || s(assetId);
        if (!id) throw Error('请从资产财务卡片发起办理。');
        const result = await request<{ record: BusinessRecord; native_asset: Data }>(base + '/record/' + encodeURIComponent(id));
        if (!live) return;
        setAsset({ record: result.record, native: result.native_asset });
        if (kind === 'asset_operation') {
          const nf: Data = d.native_fields || {};
          setAct(actionDefaults(s(nf.action) || 'locate', nf, s(result.native_asset?.data?.location)));
          const workers = await request<Page<Employee>>(base + '/asset-employees?limit=100');
          if (!live) return;
          setEmployees(workers?.items || []);
        }
      }
      if (kind === 'asset_repair_accrual') {
        const result = await request<Page<RepairSource>>(base + '/asset-repair-sources?limit=100');
        if (!live) return;
        setRepairs(result?.items || []);
      }
      if (kind === 'asset_repair_payment') {
        const [a, p] = await Promise.all([documents('asset_repair_accrual'), documents('asset_repair_payment')]);
        if (!live) return;
        setAccruals(a); setPayments(p);
      }
      setLoaded(true);
    })().catch((err) => { if (live) setLoadError(formMessage(err, '可选来源暂时无法读取，请刷新重试。')); });
    return () => { live = false; };
    // The opened draft and seeds do not change while the form is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base]);

  if (loadError) return <p className="react-error" role="alert">{loadError}</p>;
  if (!loaded) return <p className="muted">正在读取可选来源…</p>;

  const run = (action: () => Promise<void> | void, fallback = '暂时无法完成，请稍后重试。') => {
    setError('');
    Promise.resolve().then(action).catch((err) => setError(formMessage(err, fallback)));
  };
  const findAssets = () => run(async () => {
    const rows = depreciable(await documents('fixed_asset', v.source_query));
    setAssets((list) => merge(list, rows));
    setNote('找到 ' + rows.length + ' 件有可折旧金额的资产，已加入可选范围。');
  }, '暂时无法查找，请稍后重试。');
  const findEmployees = () => run(async () => {
    const result = await request<Page<Employee>>(base + '/asset-employees?' + new URLSearchParams({ q: act.employee_query || '', limit: '100' }));
    setEmployees((list) => merge(list, result.items));
    setNote('找到 ' + result.items.length + ' 位在职人员。');
  }, '暂时无法查找，请稍后重试。');

  const fields = (): Data => {
    switch (kind) {
      case 'asset_acquisition': {
        const lot = v.lot_choice === '' ? undefined : lots[Number(v.lot_choice)];
        if (!lot) throw Error('请选择资本化库存批次。');
        return { posting_date: v.posting_date, asset_code: v.asset_code, title: v.title, location: v.location, serial: v.serial,
          item_id: lot.item_id, warehouse_id: lot.warehouse_id, lot_id: lot.lot_id, life_months: Number(v.life_months), residual_value: v.residual_value,
          depreciation_start: v.depreciation_start, references: Object.fromEntries(REFS.map(([k]) => [k, v['ref_' + k] || null])) };
      }
      case 'asset_depreciation': return { month: v.month, posting_date: v.posting_date, asset_ids: chosenAssets };
      case 'asset_operation': {
        const native_fields: Data = { action: v.asset_action, occurred_on: v.occurred_on };
        for (const name of ACTION_FIELDS[v.asset_action] || []) {
          if (name !== 'employee_id') { native_fields[name] = act[name] ?? ''; continue; }
          const worker = employees.find((x) => x.id === act.employee_id);
          if (!worker) throw Error('请选择当前在职人员。');
          native_fields.employee_id = worker.id; native_fields.employee_version = worker.version;
        }
        return { asset_id: asset!.record.id, native_version: asset!.native.version, native_fields };
      }
      case 'asset_disposal': return { asset_id: asset!.record.id, native_version: asset!.native.version, posting_date: v.posting_date,
        bank_account: v.bank_account || null, bank_reference: v.bank_reference };
      case 'asset_repair_accrual': {
        const source = repairs.find((x) => x.repair_id === v.repair_source);
        if (!source) throw Error('请选择当前已关闭且有金额的原生维修来源。');
        return { asset_id: source.asset_card_id, asset_version: source.asset_card_version, repair_id: source.repair_id,
          supplier_id: v.supplier_id, posting_date: v.posting_date,
          references: { organization: v.ref_organization || null, supplier: v.supplier_id, project: v.ref_project || null, cost_center: v.ref_cost_center || null },
          party_relation: v.party_relation, description: v.description, invoice_number: v.invoice_number, invoice_date: v.invoice_date || null };
      }
      default: {
        const accrual = accruals.find((x) => x.id === v.repair_accrual);
        if (!accrual) throw Error('请选择已入账的资产维修应付。');
        return { source_id: accrual.id, source_version: accrual.version, direction: v.direction, posting_date: v.posting_date,
          bank_account: v.bank_account, amount: v.amount, original_payment_id: v.original_payment_id || null };
      }
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault(); if (busy) return;
    setBusy(true); setError('');
    try {
      const path = row ? '/record/' + kind + '/' + encodeURIComponent(row.id) + '/actions/edit' : '/create/' + kind;
      onSaved(await request<BusinessRecord>(base + path, { body: { key, version: row?.version || 0, reason: v.reason, fields: fields() } }));
    } catch (err) {
      setError(formMessage(err, '记录未能保存，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  const choose = (label: string, name: string, list: Option[], value: string, onChange: (value: string) => void, required = true) => (
    <label key={name}>{label}<select name={name} required={required} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">请选择</option>
      {list.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
    </select></label>
  );
  const select = (label: string, name: string, list: Option[], required = true) => choose(label, name, list, v[name] ?? '', (value) => set(name, value), required);
  const entry = (label: string, name: string, value: string, onChange: (value: string) => void, type = 'text', attrs: Record<string, string> = {}, required = true) => (
    <label key={name}>{label}<input name={name} type={type} required={required} {...attrs} value={value} onChange={(e) => onChange(e.target.value)} /></label>
  );
  const text = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) =>
    entry(label, name, v[name] ?? '', (value) => set(name, value), type, attrs, required);
  const actText = (label: string, name: string, type = 'text', attrs: Record<string, string> = {}, required = true) =>
    entry(label, name, act[name] ?? '', (value) => setActField(name, value), type, attrs, required);
  const banks = accounts.filter((x) => x.data.purpose === 'bank').map((x) => ({ id: x.data.code, label: x.data.code + ' · ' + x.data.name }));
  const masterOptions = (rows: Master[], historical: boolean) => rows.map((x) => ({ id: x.id, label: x.code + ' · ' + x.name + (historical && x.status !== 'active' ? '（历史资料）' : '') }));

  const actionFields = (): ReactNode => {
    const action = v.asset_action;
    if (['loan', 'return', 'transfer'].includes(action)) return <>
      {action !== 'return' && <>
        {choose('新保管人', 'employee_id', employees.map((x) => ({ id: x.id, label: x.code + ' · ' + x.name })), act.employee_id ?? '', (value) => setActField('employee_id', value))}
        {actText('查找在职人员', 'employee_query', 'text', { maxLength: '160' }, false)}
        <button type="button" onClick={findEmployees}>按工号或姓名查找</button>
        <p className="muted" role="status">{note}</p>
      </>}
      {actText('实际保管位置', 'location', 'text', { maxLength: '160' })}
    </>;
    if (action === 'locate') return actText('新保管位置', 'location', 'text', { maxLength: '160' });
    if (action === 'repair_start') return <>
      {actText('维修服务商', 'vendor', 'text', { maxLength: '120' })}
      {actText('预计完成日期', 'due', 'date')}
      {actText('送修批准依据', 'approval_reference', 'text', { maxLength: '300' })}
    </>;
    if (action === 'repair_finish') return <>
      {choose('维修后状况', 'outcome', [{ id: 'working', label: '可正常使用' }, { id: 'damaged', label: '仍有损坏' }], act.outcome ?? '', (value) => setActField('outcome', value))}
      {actText('实际维修费（元）', 'amount', 'number', { min: '0', step: '0.01' })}
    </>;
    if (action === 'dispose_approve') return actText('处置批准依据', 'approval_reference', 'text', { maxLength: '300' });
    if (action === 'dispose_complete') return actText('实际回收款（元）', 'amount', 'number', { min: '0', step: '0.01' });
    return null;
  };

  let body: ReactNode;
  if (kind === 'asset_acquisition') {
    body = <>
      {select('资本化库存批次', 'lot_choice', lots.map((x, i) => ({ id: String(i), label: x.item_name + ' · ' + x.warehouse_name + ' · ' + (x.source_codes || []).join('、') + ' · 可用 ' + x.quantity + ' ' + (x.unit || '') })))}
      {text('资产编号', 'asset_code', 'text', { maxLength: '40' })}
      {text('资产名称', 'title', 'text', { maxLength: '120' })}
      {text('入账日期', 'posting_date', 'date')}
      {text('保管位置', 'location', 'text', { maxLength: '160' })}
      {text('序列号（可选）', 'serial', 'text', { maxLength: '160' }, false)}
      {text('预计使用月数', 'life_months', 'number', { min: '1', max: '600', step: '1' })}
      {text('预计残值（元）', 'residual_value', 'number', { min: '0', step: '0.01' })}
      {text('开始折旧月份', 'depreciation_start', 'month')}
      <p>每份入账申请对应一件资产，成本从库存批次计价；零成本也保留实物卡片。有可折旧金额时从下一月份起按累计金额分配，单月可为零。</p>
      <fieldset><legend>资产归属</legend>{REFS.map(([k, label]) => select(label, 'ref_' + k, masterOptions(masters[k] || [], false), false))}</fieldset>
    </>;
  } else if (kind === 'asset_depreciation') {
    body = <>
      {text('计提月份', 'month', 'month')}
      {text('折旧记账日期', 'posting_date', 'date')}
      <p>须从各资产的开始月份依次计提，记账日期不能早于计提月末。更正后的新记录须晚于原冲销。金额由原值、残值和已计提记录计算。</p>
      <label>选择本次资产<select name="asset_ids" multiple size={8} required value={chosenAssets}
        onChange={(e) => setChosenAssets([...e.target.selectedOptions].map((x) => x.value))}>
        {assets.map((x) => <option key={x.id} value={x.id}>{(x.data as Data).code + ' · ' + (x.data as Data).title}</option>)}
      </select></label>
      {text('查找资产', 'source_query', 'text', { maxLength: '160' }, false)}
      <button type="button" onClick={findAssets}>查找并加入可选资产</button>
      <p className="muted" role="status">{note || '可按住 Ctrl 选择多件资产。'}</p>
    </>;
  } else if (kind === 'asset_operation') {
    const a = asset!.record.data as Data;
    body = <>
      <p>资产：{a.code} · {a.title} · 当前位置 {asset!.native?.data?.location || '未登记'}</p>
      {choose('办理事项', 'asset_action', Object.entries(ASSET_ACTIONS).map(([id, label]) => ({ id, label })), v.asset_action, (value) => {
        set('asset_action', value); setNote(''); setAct(actionDefaults(value, {}, s(asset!.native?.data?.location)));
      })}
      {text('实际办理日期', 'occurred_on', 'date')}
      <div id="asset-operation-fields" className="business-form-grid">{actionFields()}</div>
      <p>保存后补充本次依据原件，再提交审批；处置结果与原保管、维修记录均保留。</p>
    </>;
  } else if (kind === 'asset_disposal') {
    const a = asset!.record.data as Data;
    body = <>
      <p>资产：{a.code} · {a.title} · 实际处置回收款 {asset!.native?.data?.disposal?.recovery_amount || '0.00'} 元</p>
      {text('核销记账日期', 'posting_date', 'date')}
      {select('回收款银行科目', 'bank_account', banks, false)}
      {text('实际收款凭据编号（无回收款可留空）', 'bank_reference', 'text', { maxLength: '120' }, false)}
      <p>请先完成实物处置并计提至处置月份的折旧；此处登记实际回收款，不向银行发起收款。</p>
    </>;
  } else if (kind === 'asset_repair_accrual') {
    body = <>
      {select('原生资产维修来源', 'repair_source', repairs.map((x) => ({ id: x.repair_id, label: x.asset_code + ' · ' + x.asset_title + ' · ' + x.vendor + ' · ' + x.cost + ' 元 · 完成 ' + x.repair_closed })))}
      {text('应付记账日期', 'posting_date', 'date')}
      {select('供应商', 'supplier_id', masterOptions(historicalMasters.supplier || [], true))}
      {REFS.filter(([k]) => k !== 'supplier').map(([k, label]) => select(label, 'ref_' + k, masterOptions(historicalMasters[k] || [], true), false))}
      {text('维修费用名称', 'description', 'text', { maxLength: '160' })}
      {text('维修服务方与供应商关系说明', 'party_relation', 'text', { maxLength: '1000' }, false)}
      {text('维修发票或结算单号（可留空）', 'invoice_number', 'text', { maxLength: '100' }, false)}
      {text('开具日期（有单号时填写）', 'invoice_date', 'date', {}, false)}
      <p>来源金额、维修完成日期和原件由原生资产台账提供。应付审批会绑定原生维修版本，费用进入正式总账。</p>
    </>;
  } else {
    const originals = payments.filter((x) => (x.data as Data).asset_repair_accrual_id === v.repair_accrual && (x.data as Data).direction === 'payment');
    body = <>
      {choose('资产维修应付', 'repair_accrual', accruals.map((x) => { const a = x.data as Data; return { id: x.id, label: a.code + ' · ' + a.asset_code + ' · ' + a.total + ' 元' }; }),
        v.repair_accrual, (value) => setV((all) => ({ ...all, repair_accrual: value, original_payment_id: '' })))}
      {select('办理类型', 'direction', [{ id: 'payment', label: '维修付款' }, { id: 'refund', label: '维修退款' }])}
      {text('记账日期', 'posting_date', 'date')}
      {select('银行科目', 'bank_account', banks)}
      {text('本次金额（元）', 'amount', 'number', { min: '0.01', step: '0.01' })}
      {select('退款对应的原付款', 'original_payment_id', originals.map((x) => { const p = x.data as Data; return { id: x.id, label: p.code + ' · ' + p.amount + ' 元 · ' + p.posting_date }; }), false)}
      <p>退款只允许选择同一维修应付的已登记付款，并受原付款剩余金额限制。</p>
    </>;
  }

  return (
    <form id="asset-document" aria-label={kindLabel} onSubmit={submit}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {body}
        <label>办理说明<textarea name="reason" minLength={2} maxLength={1000} required value={v.reason} onChange={(e) => set('reason', e.target.value)} /></label>
        <button type="submit" className="primary" disabled={busy}>{'保存' + (row ? '修改' : '记录')}</button>
      </div>
    </form>
  );
}
