import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, getApplicable, getDictionary, listArchives, listStandards, saveStandard, standardsExportUrl,
  type Applicable, type AllowanceStandard, type ArchiveListItem, type StandardList,
} from '../lib/api';
import { LedgerSectionView } from './Ledger';

const message = (error: unknown, fallback = '差旅差补资料暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);
const TABS = [['STANDARDS', '差补标准'], ['NO_ALLOWANCE', '不核发区域'], ['SPECIAL_TRAVEL', '住宿差旅差补特殊情况'],
  ['ALLOWANCE_APPROVALS', '差补特殊审批记录'], ['LOOKUP', '适用标准查询']] as const;
type Tab = typeof TABS[number][0];
type Draft = Omit<AllowanceStandard, 'id' | 'version' | 'changes'> & { id?: string; version: number };
const EMPTY: Draft = { allowance_type: 'ALLOWANCE', region: '', personnel_level: '', unit: 'DAY', amount: '', effective_from: '', effective_to: null,
  enabled: true, notes: '', version: 0 };

export function describeStandard(s: Pick<AllowanceStandard, 'amount' | 'unit'>, units: Record<string, string>) {
  return `${s.amount} 元/${units[s.unit] ?? s.unit}`;
}

function Standards() {
  const [data, setData] = useState<StandardList | null>(null);
  const [levels, setLevels] = useState<string[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try { setData(await listStandards()); } catch (err) { setError(message(err)); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { getDictionary().then((d) => setLevels(d.categories.find((c) => c.category === 'PERSONNEL_LEVEL')?.items.map((i) => i.value) ?? [])).catch(() => {}); }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    setError(''); setNotice('');
    try {
      const { version, ...value } = draft;
      await saveStandard({ ...value, effective_to: value.effective_to || null }, version, reason.trim());
      setNotice('差补标准已保存。'); setDraft(null); setReason(''); await load();
    } catch (err) {
      setError(message(err, '保存未完成，请核对后重试。'));
    }
  };

  if (!data) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取差补标准…</p>;
  return (
    <div className="ledger">
      <div className="business-search">
        <span className="muted">同一员工同一天按“地区＋级别 ＞ 地区 ＞ 级别 ＞ 通用”取最具体的有效标准。</span>
        {data.can_export && <a className="button secondary" href={standardsExportUrl} download="差补标准.xlsx">导出</a>}
        {data.can_manage && !draft && <button type="button" className="primary" onClick={() => setDraft({ ...EMPTY })}>新增标准</button>}
      </div>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {draft && (
        <form className="archive-contact-form" onSubmit={submit} aria-label="差补标准">
          <div className="business-form-grid">
            <label>类型<select value={draft.allowance_type} onChange={(e) => setDraft({ ...draft, allowance_type: e.target.value })}>
              {Object.entries(data.types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
            <label>适用地区<input placeholder="留空表示全部地区" value={draft.region} maxLength={100} onChange={(e) => setDraft({ ...draft, region: e.target.value })} /></label>
            <label>人员级别
              {levels.length
                ? <select value={draft.personnel_level} onChange={(e) => setDraft({ ...draft, personnel_level: e.target.value })}>
                    <option value="">全部级别</option>{levels.map((l) => <option key={l} value={l}>{l}</option>)}</select>
                : <input placeholder="留空表示全部级别" value={draft.personnel_level} maxLength={50} onChange={(e) => setDraft({ ...draft, personnel_level: e.target.value })} />}
            </label>
            <label>标准金额（元）<input required inputMode="decimal" value={draft.amount} onChange={(e) => setDraft({ ...draft, amount: e.target.value })} /></label>
            <label>计发单位<select value={draft.unit} onChange={(e) => setDraft({ ...draft, unit: e.target.value })}>
              {Object.entries(data.units).map(([k, v]) => <option key={k} value={k}>每{v}</option>)}</select></label>
            <label>生效日期<input type="date" required value={draft.effective_from} onChange={(e) => setDraft({ ...draft, effective_from: e.target.value })} /></label>
            <label>截止日期<input type="date" value={draft.effective_to ?? ''} onChange={(e) => setDraft({ ...draft, effective_to: e.target.value || null })} /></label>
            <label>备注<input value={draft.notes} maxLength={500} onChange={(e) => setDraft({ ...draft, notes: e.target.value })} /></label>
            <label className="check-row"><input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />启用</label>
            <label>调整原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
          </div>
          <div className="actions">
            <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存标准</button>
            <button type="button" className="quiet" onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      )}
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr><th>类型</th><th>地区</th><th>人员级别</th><th>标准</th><th>有效期</th><th>状态</th><th>备注</th>{data.can_manage && <th>办理</th>}</tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={8}>还没有差补标准。</td></tr>}
            {data.items.map((s) => (
              <tr key={s.id}>
                <td>{data.types[s.allowance_type]}</td><td>{s.region || '全部地区'}</td><td>{s.personnel_level || '全部级别'}</td>
                <td className="business-number">{describeStandard(s, data.units)}</td>
                <td>{s.effective_from} 至 {s.effective_to ?? '长期'}</td>
                <td><span className="biz-state" data-state={s.enabled ? 'posted' : 'cancelled'}>{s.enabled ? '启用' : '停用'}</span></td>
                <td>{s.notes || '—'}</td>
                {data.can_manage && <td><button type="button" className="quiet" onClick={() => { setDraft({ ...s }); setReason(''); }}>修改</button></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Lookup() {
  const [people, setPeople] = useState<ArchiveListItem[]>([]);
  const [form, setForm] = useState({ employee: '', on: new Date().toISOString().slice(0, 10), city: '' });
  const [result, setResult] = useState<Applicable | null>(null);
  const [units, setUnits] = useState<Record<string, string>>({});
  const [types, setTypes] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  useEffect(() => {
    listArchives('').then((r) => setPeople(r.items)).catch(() => {});
    listStandards().then((s) => { setUnits(s.units); setTypes(s.types); }).catch(() => {});
  }, []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    try { setResult(await getApplicable(form.employee, form.on, form.city.trim())); } catch (err) { setError(message(err)); setResult(null); }
  };
  return (
    <div className="ledger">
      <form className="business-search" onSubmit={submit} aria-label="适用标准查询">
        <label>员工<select required value={form.employee} onChange={(e) => setForm({ ...form, employee: e.target.value })}>
          <option value="">选择员工…</option>{people.map((p) => <option key={p.id} value={p.id}>{p.values.name} · {p.values.employeeNo}</option>)}</select></label>
        <label>日期<input type="date" required value={form.on} onChange={(e) => setForm({ ...form, on: e.target.value })} /></label>
        <label>出差地<input placeholder="留空按常驻地" value={form.city} onChange={(e) => setForm({ ...form, city: e.target.value })} /></label>
        <button type="submit" className="primary" disabled={!form.employee}>查询</button>
      </form>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {result && (
        <section className="panel" aria-label="查询结果">
          <p className="muted">{result.basis}</p>
          <div className="business-metrics">
            {result.standards.length === 0 && <div><span>适用标准</span><strong>无</strong></div>}
            {result.standards.map((s) => <div key={s.id}><span>{types[s.allowance_type]}{s.region ? ' · ' + s.region : ''}{s.personnel_level ? ' · ' + s.personnel_level : ''}</span>
              <strong>{describeStandard(s, units)}</strong></div>)}
          </div>
          <h3>当天有效的调整</h3>
          {result.adjustments.length === 0 ? <p className="muted">无不核发区域或特殊情况。</p> : (
            <ul className="movement-changes">
              {result.adjustments.map((a, i) => <li key={i}><span>{a.label}（{a.effective_on || '未填生效时间'}）</span>
                {[a.non_payment_area, a.details, ...Object.values(a.adjustments)].filter(Boolean).join('；')}</li>)}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}

export function Travel() {
  const [tab, setTab] = useState<Tab>('STANDARDS');
  return (
    <div className="movement-page">
      <nav className="business-tabs" aria-label="差旅差补">
        {TABS.map(([key, label]) => <button key={key} type="button" aria-pressed={tab === key} onClick={() => setTab(key)}>{label}</button>)}
      </nav>
      {tab === 'STANDARDS' && <Standards />}
      {tab === 'LOOKUP' && <Lookup />}
      {tab !== 'STANDARDS' && tab !== 'LOOKUP' && <LedgerSectionView key={tab} group="travel" sectionKey={tab} />}
    </div>
  );
}
