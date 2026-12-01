import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, actOnMovement, createMovement, getDictionary, listArchives, listMovements, movementExportUrl,
  type ArchiveListItem, type MovementDraft, type MovementItem, type MovementList,
} from '../lib/api';

const message = (error: unknown, fallback = '异动记录暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);

/** Inputs per movement type (labels match the archive). */
export const TYPE_FIELDS: Record<string, { values: [string, string][]; details: [string, string, boolean][]; immediate?: boolean }> = {
  PROMOTION: { values: [['personnelLevel', '新的人员级别']], details: [] },
  ORG_ADJUST: { values: [['secondLevelDepartment', '新的二级部门']], details: [] },
  LOCATION_CHANGE: {
    values: [['currentSocialInsuranceCity', '新的社保地'], ['onboardingCity', '新的入职地'], ['residentCity', '新的常驻地']],
    details: [['changeType', '变更类型（如派驻、调动、个人申请）', true], ['changeReason', '变更原因', false], ['otherDescription', '其他说明', false]],
  },
  LOCATION_CORRECTION: {
    values: [['residentCity', '当前常驻地']],
    details: [['nonPaymentArea', '不核发区域', false], ['adjustmentDetails', '调整明细', false], ['otherDescription', '其他说明', false]],
  },
  RECORD_CORRECT: { values: [], details: [], immediate: true },
};
export const CORRECTABLE: [string, string][] = [
  ['secondLevelDepartment', '二级部门'], ['personnelLevel', '人员级别'], ['regularizationDate', '转正日期'], ['leaveReason', '离职原因'],
  ['destination', '去向'], ['previousSocialInsuranceCity', '原社保地'], ['currentSocialInsuranceCity', '现社保地'],
  ['onboardingCity', '入职地'], ['residentCity', '常驻地'],
];

const today = () => new Date().toISOString().slice(0, 10);

function Register({ types, onDone, onClose }: { types: Record<string, string>; onDone: (code: string) => void; onClose: () => void }) {
  const [people, setPeople] = useState<ArchiveListItem[]>([]);
  const [levels, setLevels] = useState<string[]>([]);
  const [draft, setDraft] = useState<MovementDraft>({ type: 'PROMOTION', employee_id: '', effective_on: today(), values: {}, details: {} });
  const [correctField, setCorrectField] = useState(CORRECTABLE[0][0]);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    listArchives('').then((r) => setPeople(r.items)).catch((err) => setError(message(err)));
    getDictionary().then((d) => setLevels(d.categories.find((c) => c.category === 'PERSONNEL_LEVEL')?.items.map((i) => i.value) ?? [])).catch(() => {});
  }, []);
  const spec = TYPE_FIELDS[draft.type];
  const valueFields: [string, string][] = draft.type === 'RECORD_CORRECT' ? CORRECTABLE.filter(([k]) => k === correctField).map(([k, l]) => [k, '更正后的' + l]) : spec.values;
  const set = (group: 'values' | 'details', key: string, value: string) => setDraft((d) => ({ ...d, [group]: { ...d[group], [key]: value } }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true); setError('');
    try {
      const values = Object.fromEntries(Object.entries(draft.values).filter(([k]) => valueFields.some(([key]) => key === k)));
      const result = await createMovement({ ...draft, values }, reason.trim());
      onDone(result.code + (result.status === 'EFFECTIVE' ? ' 已生效' : result.status === 'PENDING' ? ' 待生效' : ''));
    } catch (err) {
      setError(message(err, '登记未完成，请核对后重试。'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="panel movement-register" onSubmit={submit} aria-label="登记异动">
      <div className="panel-heading"><h2>登记异动</h2><button type="button" className="quiet" onClick={onClose}>关闭</button></div>
      <p className="muted">岗位、部门、工作地点的变化，以及入职、转正、离职，请在“员工与人事”中办理（需审批依据和原件）；这里登记档案中的人员级别、二级部门、地点等异动。</p>
      <div className="business-form-grid">
        <label>异动员工
          <select required value={draft.employee_id} onChange={(e) => setDraft({ ...draft, employee_id: e.target.value })}>
            <option value="">选择员工…</option>
            {people.map((p) => <option key={p.id} value={p.id}>{p.values.name} · {p.values.employeeNo}</option>)}
          </select>
        </label>
        <label>异动类型
          <select value={draft.type} onChange={(e) => setDraft({ ...draft, type: e.target.value, values: {}, details: {} })}>
            {Object.entries(types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {spec.immediate
          ? (
            <label>更正字段
              <select value={correctField} onChange={(e) => { setCorrectField(e.target.value); setDraft((d) => ({ ...d, values: {} })); }}>
                {CORRECTABLE.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </label>
          )
          : <label>生效日期<input type="date" required value={draft.effective_on} onChange={(e) => setDraft({ ...draft, effective_on: e.target.value })} /></label>}
        {valueFields.map(([key, label]) => (
          <label key={key}>{label}
            {key === 'personnelLevel' && levels.length
              ? (
                <select value={draft.values[key] ?? ''} onChange={(e) => set('values', key, e.target.value)}>
                  <option value="">选择…</option>{levels.map((l) => <option key={l} value={l}>{l}</option>)}
                </select>
              )
              : <input value={draft.values[key] ?? ''} maxLength={200} onChange={(e) => set('values', key, e.target.value)} />}
          </label>
        ))}
        {spec.details.map(([key, label, required]) => (
          <label key={key}>{label}<input required={required} value={draft.details[key] ?? ''} maxLength={1000} onChange={(e) => set('details', key, e.target.value)} /></label>
        ))}
        <label>办理原因<input required minLength={2} maxLength={1000} placeholder="例如：按 2026 年度晋升审批" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <p className="muted">{spec.immediate ? '档案任职字段更正立即生效。' : '生效日期为今天或更早的立即写入档案；之后的日期到期自动生效。'}</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="actions"><button type="submit" className="primary" disabled={busy || !draft.employee_id || reason.trim().length < 2}>{busy ? '正在登记…' : '登记异动'}</button></div>
    </form>
  );
}

function Act({ item, onDone }: { item: MovementItem; onDone: (text: string) => void }) {
  const [mode, setMode] = useState<'' | 'cancel'>('');
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const run = async (action: 'effect' | 'cancel', why: string) => {
    setError('');
    try {
      await actOnMovement(item.id, action, item.version ?? 0, why);
      onDone(item.code + (action === 'effect' ? ' 已生效' : ' 已撤销'));
    } catch (err) {
      setError(message(err, '办理未完成，请刷新后重试。'));
    }
  };
  return (
    <div className="business-row-actions">
      {item.can_effect && <button type="button" className="quiet" onClick={() => void run('effect', '已到生效日期，办理生效')}>生效</button>}
      {item.can_cancel && mode !== 'cancel' && <button type="button" className="quiet" onClick={() => setMode('cancel')}>撤销</button>}
      {mode === 'cancel' && (
        <span className="movement-cancel">
          <input aria-label="撤销原因" placeholder="撤销原因" value={reason} onChange={(e) => setReason(e.target.value)} />
          <button type="button" disabled={reason.trim().length < 2} onClick={() => void run('cancel', reason.trim())}>确认撤销</button>
        </span>
      )}
      {error && <span className="movement-error" role="alert">{error}</span>}
    </div>
  );
}

export function Movements() {
  const [filters, setFilters] = useState({ q: '', type: '', status: '' });
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<MovementList | null>(null);
  const [error, setError] = useState('');
  const [registering, setRegistering] = useState(false);
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setError('');
    try {
      setData(await listMovements(filters.q, filters.type, filters.status));
    } catch (err) {
      setError(message(err));
    }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  const done = (text: string) => { setNotice(text); setRegistering(false); void load(); };

  if (!data) {
    return error ? <div className="react-error" role="alert"><p>{error}</p><button type="button" onClick={() => void load()}>重新读取</button></div>
      : <p>正在读取异动记录…</p>;
  }
  return (
    <div className="movement-page">
      <form className="business-search" onSubmit={(e) => { e.preventDefault(); setFilters({ ...filters, q: draftQuery.trim() }); }}>
        <label>员工<input placeholder="工号或姓名" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} /></label>
        <label>类型
          <select value={filters.type} onChange={(e) => setFilters({ ...filters, type: e.target.value })}>
            <option value="">全部</option>
            {Object.entries(data.types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label>状态
          <select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
            <option value="">全部</option>
            {Object.entries(data.statuses).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <button type="submit">查询</button>
        {data.can_export && <a className="button secondary" href={movementExportUrl(filters.q, filters.type, filters.status)} download="异动记录.xlsx">导出</a>}
        {data.can_create && <button type="button" className="primary" onClick={() => setRegistering(true)}>登记异动</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {registering && <Register types={data.types} onDone={done} onClose={() => setRegistering(false)} />}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-table-wrap">
        <table className="business-table">
          <thead><tr><th>员工</th><th>类型</th><th>变更内容</th><th>生效日期</th><th>状态</th><th>原因与说明</th><th>办理</th></tr></thead>
          <tbody>
            {data.items.length === 0 && <tr><td colSpan={7}>暂无异动记录。</td></tr>}
            {data.items.map((item) => (
              <tr key={item.id}>
                <td><strong>{item.employee.name}</strong><span className="react-sub">{item.employee.code}{item.employee.department ? ' · ' + item.employee.department : ''}</span></td>
                <td>{item.type_label}<span className="react-sub">{item.source === 'movement' ? item.code : '员工与人事'}</span></td>
                <td>
                  <ul className="movement-changes">
                    {item.changes.map((c) => <li key={c.field}><span>{c.label}</span>{c.before || '（空）'} → <strong>{c.after || '（空）'}</strong></li>)}
                    {Object.entries(item.details).map(([k, v]) => <li key={k} className="muted">{v}</li>)}
                  </ul>
                </td>
                <td>{item.effective_on || '—'}</td>
                <td><span className="biz-state" data-state={{ EFFECTIVE: 'posted', applied: 'posted', PENDING: 'pending', scheduled: 'pending',
                  BLOCKED: 'returned', blocked: 'returned', CANCELLED: 'cancelled', cancelled: 'cancelled' }[item.status] ?? ''}>{item.status_label}</span></td>
                <td>{item.reason}{item.note && <span className="react-sub">{item.note}</span>}</td>
                <td>{item.source === 'movement' ? <Act item={item} onDone={done} /> : <span className="muted">在员工与人事中办理</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.truncated && <p className="muted">仅显示最近 1000 条，请按员工或类型筛选。</p>}
    </div>
  );
}
