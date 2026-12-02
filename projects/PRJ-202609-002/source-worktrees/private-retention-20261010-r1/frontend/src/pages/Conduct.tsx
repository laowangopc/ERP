import { useCallback, useEffect, useState, type FormEvent } from 'react';
import {
  ApiError, actOnViolation, getDictionary, listArchives, listPolicies, listRewards, listViolations, rewardsExportUrl, saveReward, saveViolation,
  uploadViolationOriginal, violationOriginalUrl, voidReward,
  type ArchiveListItem, type PolicyListItem, type RewardDraft, type RewardItem, type RewardList, type ViolationAction, type ViolationDraft,
  type ViolationItem, type ViolationList,
} from '../lib/api';
import { LedgerSectionView } from './Ledger';

const message = (error: unknown, fallback = '资料暂不可读取，请刷新重试。') => (error instanceof ApiError ? error.message : fallback);

export function useOptions(category: string) {
  const [options, setOptions] = useState<string[]>([]);
  useEffect(() => {
    getDictionary().then((d) => setOptions(d.categories.find((c) => c.category === category)?.items.map((i) => i.value) ?? [])).catch(() => {});
  }, [category]);
  return options;
}

export function usePeople(enabled: boolean) {
  const [people, setPeople] = useState<ArchiveListItem[]>([]);
  useEffect(() => { if (enabled) listArchives('').then((r) => setPeople(r.items)).catch(() => {}); }, [enabled]);
  return people;
}

export function PersonSelect({ people, value, onChange }: { people: ArchiveListItem[]; value: string; onChange: (id: string) => void }) {
  return (
    <label>员工
      <select required value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">选择员工…</option>
        {people.map((p) => <option key={p.id} value={p.id}>{p.values.name} · {p.values.employeeNo}</option>)}
      </select>
    </label>
  );
}

export function Choice({ label, options, value, onChange, required = false }: {
  label: string; options: string[]; value: string; onChange: (v: string) => void; required?: boolean;
}) {
  return (
    <label>{label}
      {options.length
        ? <select required={required} value={value} onChange={(e) => onChange(e.target.value)}>
            <option value="">请选择…</option>{options.map((o) => <option key={o} value={o}>{o}</option>)}</select>
        : <input required={required} value={value} maxLength={64} onChange={(e) => onChange(e.target.value)} />}
    </label>
  );
}

/** Inline reason prompt for irreversible or recorded actions (作废、退回…). */
export function ReasonPrompt({ label, confirm, onCancel, onConfirm }: {
  label: string; confirm: string; onCancel: () => void; onConfirm: (reason: string) => Promise<void>;
}) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  return (
    <form className="business-inline-reason" onSubmit={async (e) => { e.preventDefault(); setBusy(true); try { await onConfirm(reason.trim()); } finally { setBusy(false); } }}>
      <label>{label}<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      <button type="submit" className="primary" disabled={busy || reason.trim().length < 2}>{confirm}</button>
      <button type="button" className="quiet" onClick={onCancel}>取消</button>
    </form>
  );
}

/* ------------------------------------------------------------ 奖惩管理 */
const EMPTY_REWARD: RewardDraft = { employee_id: '', rewardType: '', title: '', reason: '', awardedOn: '', documentNo: '', amount: '', notes: '' };
const REWARD_LABELS: [keyof RewardDraft, string][] = [['title', '奖励名称'], ['awardedOn', '奖励日期'], ['documentNo', '文件编号'], ['amount', '奖励金额（元）'],
  ['reason', '奖励事由'], ['notes', '备注']];

function RewardForm({ editing, people, onCancel, onSaved }: {
  editing: { draft: RewardDraft; version: number; editable: string[] | null }; people: ArchiveListItem[];
  onCancel: () => void; onSaved: () => Promise<void>;
}) {
  const types = useOptions('REWARD_TYPE');
  const [draft, setDraft] = useState(editing.draft);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const can = (key: string) => editing.editable === null || editing.editable.includes(key);
  const set = (key: keyof RewardDraft) => (v: string) => setDraft({ ...draft, [key]: v });
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    // Send only what this account may write; the server keeps the rest.
    const body = Object.fromEntries(Object.entries(draft).filter(([k]) => k === 'id' || k === 'employee_id' || can(k))) as RewardDraft;
    try { await saveReward(body, editing.version, reason.trim()); await onSaved(); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label={editing.version ? '修改奖励' : '新增奖励'}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {!editing.version && <PersonSelect people={people} value={draft.employee_id ?? ''} onChange={set('employee_id')} />}
        {can('rewardType') && <Choice label="奖励类型" required options={types} value={draft.rewardType} onChange={set('rewardType')} />}
        {REWARD_LABELS.filter(([k]) => can(k)).map(([k, label]) => (
          <label key={k}>{label}
            <input type={k === 'awardedOn' ? 'date' : 'text'} required={k === 'title' || k === 'awardedOn'} inputMode={k === 'amount' ? 'decimal' : undefined}
              value={draft[k] ?? ''} onChange={(e) => set(k)(e.target.value)} />
          </label>
        ))}
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

export function Rewards() {
  const [tab, setTab] = useState<'REWARDS' | 'PUNISHMENTS'>('REWARDS');
  const [query, setQuery] = useState('');
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<RewardList | null>(null);
  const [editing, setEditing] = useState<{ draft: RewardDraft; version: number; editable: string[] | null } | null>(null);
  const [voiding, setVoiding] = useState<RewardItem | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const people = usePeople(Boolean(data?.can_create));
  const load = useCallback(async () => {
    try { setData(await listRewards(query)); setError(''); } catch (err) { setError(message(err)); }
  }, [query]);
  useEffect(() => { void load(); }, [load]);

  const columns = ['rewardType', 'title', 'awardedOn', 'documentNo', 'amount'] as const;
  const visible = columns.filter((k) => data?.rewards.some((r) => k in r.values));
  const headers: Record<string, string> = { rewardType: '类型', title: '名称', awardedOn: '日期', documentNo: '文件编号', amount: '金额（元）' };
  return (
    <div className="movement-page">
      <nav className="business-tabs" aria-label="奖惩管理">
        <button type="button" aria-pressed={tab === 'REWARDS'} onClick={() => setTab('REWARDS')}>奖励记录</button>
        <button type="button" aria-pressed={tab === 'PUNISHMENTS'} onClick={() => setTab('PUNISHMENTS')}>惩处记录</button>
      </nav>
      <form className="business-search conduct-search" onSubmit={(e) => { e.preventDefault(); setQuery(draftQuery.trim()); }}>
        <input aria-label="查询员工" placeholder="员工编号、姓名或部门" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
        <button type="submit">查询</button>
        {data?.can_export && <a className="button secondary" href={rewardsExportUrl(query)} download="奖惩记录.xlsx">导出</a>}
        {tab === 'REWARDS' && data?.can_create && !editing &&
          <button type="button" className="primary" onClick={() => setEditing({ draft: { ...EMPTY_REWARD }, version: 0, editable: null })}>新增奖励</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!data && !error && <p>正在读取奖惩记录…</p>}
      {data && tab === 'REWARDS' && (
        <>
          {editing && <RewardForm key={editing.draft.id ?? 'new'} editing={editing} people={people} onCancel={() => setEditing(null)}
            onSaved={async () => { setEditing(null); setNotice('奖励记录已保存。'); await load(); }} />}
          {voiding && <ReasonPrompt label={`作废“${voiding.values.title ?? ''}”的原因`} confirm="确认作废" onCancel={() => setVoiding(null)}
            onConfirm={async (reason) => {
              try { await voidReward(voiding.id, voiding.version, reason); setVoiding(null); setNotice('已作废，记录保留在办理历史中。'); await load(); }
              catch (err) { setError(message(err, '作废未完成，请刷新后重试。')); }
            }} />}
          <div className="business-table-wrap">
            <table className="business-table">
              <thead><tr><th>员工</th><th>部门</th>{visible.map((k) => <th key={k}>{headers[k]}</th>)}<th>办理</th></tr></thead>
              <tbody>
                {data.rewards.length === 0 && <tr><td colSpan={visible.length + 3}>没有奖励记录。</td></tr>}
                {data.rewards.map((r) => (
                  <tr key={r.id}>
                    <td>{r.employee.name} · {r.employee.code}</td><td>{r.employee.department || '—'}</td>
                    {visible.map((k) => <td key={k} className={k === 'amount' ? 'business-number' : undefined}>{r.values[k] || '—'}</td>)}
                    <td>{r.writable && (
                      <>
                        <button type="button" className="quiet" onClick={() => setEditing({ draft: { id: r.id, ...EMPTY_REWARD, ...r.values }, version: r.version, editable: r.editable })}>修改</button>
                        <button type="button" className="quiet" onClick={() => setVoiding(r)}>作废</button>
                      </>
                    )}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {data && tab === 'PUNISHMENTS' && (
        <div className="business-table-wrap">
          <p className="muted">惩处记录来自已确认的违纪单，在“违纪单”中办理。</p>
          <table className="business-table">
            <thead><tr><th>违纪单号</th><th>员工</th><th>惩处类型</th><th>等级</th><th>事项</th><th>发生日期</th><th>送达</th></tr></thead>
            <tbody>
              {data.punishments.length === 0 && <tr><td colSpan={7}>没有已确认的惩处。</td></tr>}
              {data.punishments.map((p) => (
                <tr key={p.id}>
                  <td>{p.code}</td><td>{p.employee.name} · {p.employee.code}</td><td>{p.type}</td><td>{p.grade}</td><td>{p.title}</td><td>{p.occurred_on}</td>
                  <td><span className="biz-state" data-state={p.delivered ? 'posted' : 'pending'}>{p.delivered ? '已签收' : '待送达'}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------ 违纪单 */
const EMPTY_VIOLATION: ViolationDraft = { employee_id: '', title: '', facts: '', occurredOn: '', typeCode: '', grade: '', ruleReferences: '', decisionReason: '' };
const STATE: Record<string, string> = { DRAFT: 'draft', HR_REVIEW: 'pending', RETURNED: 'blocked', CONFIRMED: 'posted', VOIDED: 'cancelled' };

function ViolationForm({ editing, people, grades, onCancel, onSaved }: {
  editing: { draft: ViolationDraft; version: number }; people: ArchiveListItem[]; grades: string[];
  onCancel: () => void; onSaved: () => Promise<void>;
}) {
  const types = useOptions('PUNISHMENT_TYPE');
  const [policies, setPolicies] = useState<PolicyListItem[]>([]);
  useEffect(() => { listPolicies('').then((r) => setPolicies(r.items.filter((p) => p.status === 'PUBLISHED'))).catch(() => {}); }, []);
  const [draft, setDraft] = useState(editing.draft);
  const [reason, setReason] = useState('');
  const [error, setError] = useState('');
  const set = (key: keyof ViolationDraft) => (v: string) => setDraft({ ...draft, [key]: v });
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    try { await saveViolation(draft, editing.version, reason.trim()); await onSaved(); } catch (err) { setError(message(err, '保存未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label={editing.version ? '修改违纪单' : '新建违纪单'}>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <p className="muted">草稿可先保存；提交审核前须填写惩处类型、等级、制度依据和处理理由。</p>
      <div className="business-form-grid">
        {!editing.version && <PersonSelect people={people} value={draft.employee_id ?? ''} onChange={set('employee_id')} />}
        <label>标题<input required maxLength={200} value={draft.title} onChange={(e) => set('title')(e.target.value)} /></label>
        <label>发生日期<input type="date" required value={draft.occurredOn} onChange={(e) => set('occurredOn')(e.target.value)} /></label>
        <Choice label="惩处类型" options={types} value={draft.typeCode} onChange={set('typeCode')} />
        <label>等级<select value={draft.grade} onChange={(e) => set('grade')(e.target.value)}>
          <option value="">请选择…</option>{grades.map((g) => <option key={g} value={g}>{g} 级</option>)}</select></label>
        <label className="business-form-wide">事实说明<textarea required rows={4} value={draft.facts} onChange={(e) => set('facts')(e.target.value)} /></label>
        <label className="business-form-wide">制度依据<textarea rows={2} value={draft.ruleReferences} onChange={(e) => set('ruleReferences')(e.target.value)} /></label>
        {policies.length > 0 && (
          <label>引用制度库
            <select value="" onChange={(e) => {
              const p = policies.find((x) => x.id === e.target.value);
              if (p) set('ruleReferences')([draft.ruleReferences.trim(), `《${p.title}》（${p.version_label}）`].filter(Boolean).join('；'));
            }}>
              <option value="">选择制度…</option>
              {policies.map((p) => <option key={p.id} value={p.id}>{p.title}（{p.version_label}）</option>)}
            </select>
          </label>
        )}
        <label className="business-form-wide">处理理由<textarea rows={2} value={draft.decisionReason} onChange={(e) => set('decisionReason')(e.target.value)} /></label>
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={reason.trim().length < 2}>保存草稿</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Delivery({ item, results, onDone, onError }: {
  item: ViolationItem; results: Record<string, string>; onDone: (note: string) => Promise<void>; onError: (text: string) => void;
}) {
  const [form, setForm] = useState({ method: '当面送达', delivered_on: new Date().toISOString().slice(0, 10), result: 'RECEIVED', notes: '' });
  const [picked, setPicked] = useState<string[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const [reason, setReason] = useState('');
  const upload = async () => {
    if (!file) return;
    try {
      const updated = await uploadViolationOriginal(item.id, file, item.version, reason.trim() || '上传送达回执');
      const added = updated.originals.find((o) => !item.originals.some((x) => x.id === o.id));
      if (added) setPicked((p) => [...p, added.id]);
      setFile(null);
      await onDone('回执已上传。');
    } catch (err) { onError(message(err, '上传未完成，请检查文件后重试。')); }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await actOnViolation(item.id, 'deliver', item.version, reason.trim(), { ...form, original_ids: picked });
      setReason('');
      await onDone('送达记录已登记。');
    } catch (err) { onError(message(err, '登记未完成，请核对后重试。')); }
  };
  return (
    <form className="archive-contact-form" onSubmit={submit} aria-label="登记送达">
      <div className="business-form-grid">
        <label>送达方式<input required maxLength={64} value={form.method} onChange={(e) => setForm({ ...form, method: e.target.value })} /></label>
        <label>送达日期<input type="date" required value={form.delivered_on} onChange={(e) => setForm({ ...form, delivered_on: e.target.value })} /></label>
        <label>结果<select value={form.result} onChange={(e) => setForm({ ...form, result: e.target.value })}>
          {Object.entries(results).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label className="business-form-wide">送达说明<input required value={form.notes} onChange={(e) => setForm({ ...form, notes: e.target.value })} /></label>
        <fieldset className="business-form-wide">
          <legend>回执原件（签收须附回执）</legend>
          {item.originals.map((o) => (
            <label key={o.id} className="check-row">
              <input type="checkbox" checked={picked.includes(o.id)}
                onChange={(e) => setPicked(e.target.checked ? [...picked, o.id] : picked.filter((x) => x !== o.id))} />{o.filename}
            </label>
          ))}
          <label>上传回执<input type="file" accept=".pdf,.png,.jpg,.jpeg,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
          <button type="button" className="secondary" disabled={!file} onClick={() => void upload()}>上传</button>
        </fieldset>
        <label>办理原因<input required minLength={2} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
      </div>
      <div className="actions"><button type="submit" className="primary" disabled={reason.trim().length < 2}>登记送达</button></div>
    </form>
  );
}

function ViolationDetail({ item, list, onChanged, onEdit }: {
  item: ViolationItem; list: ViolationList; onChanged: (note: string) => Promise<void>; onEdit: () => void;
}) {
  const [prompt, setPrompt] = useState<ViolationAction | null>(null);
  const [error, setError] = useState('');
  const act = async (action: ViolationAction, reason: string) => {
    setError('');
    try {
      const fields = action === 'approve' || action === 'return' ? { comment: reason } : {};
      await actOnViolation(item.id, action, item.version, reason, fields);
      setPrompt(null);
      await onChanged({ submit: '已提交审核。', approve: '违纪单已确认。', return: '已退回经办人。', void: '已作废，记录保留。', deliver: '' }[action]);
    } catch (err) { setPrompt(null); setError(message(err, '办理未完成，请刷新后重试。')); }
  };
  const PROMPTS: Partial<Record<ViolationAction, [string, string]>> = {
    submit: ['提交说明', '提交审核'], approve: ['审核意见', '确认'], return: ['退回原因', '退回'], void: ['作废原因', '确认作废'],
  };
  return (
    <section className="panel" aria-label={'违纪单 ' + item.code}>
      <header className="movement-detail-head">
        <h3>{item.code} · {item.title}</h3>
        <span className="biz-state" data-state={STATE[item.status]}>{item.status_label}</span>
      </header>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <dl className="detail-list">
        <dt>员工</dt><dd>{item.employee.name} · {item.employee.code}（{item.employee.department || '未设部门'}）</dd>
        <dt>发生日期</dt><dd>{item.occurredOn}</dd>
        <dt>惩处类型 / 等级</dt><dd>{item.typeCode || '未填'} / {item.grade ? item.grade + ' 级' : '未填'}</dd>
        <dt>事实说明</dt><dd className="pre-wrap">{item.facts}</dd>
        <dt>制度依据</dt><dd className="pre-wrap">{item.ruleReferences || '未填'}</dd>
        <dt>处理理由</dt><dd className="pre-wrap">{item.decisionReason || '未填'}</dd>
        <dt>经办</dt><dd>{item.created_by} · {item.created_at.slice(0, 10)}</dd>
        {item.void_reason && <><dt>作废原因</dt><dd>{item.void_reason}</dd></>}
      </dl>
      {item.reviews.length > 0 && (
        <><h4>审核记录</h4><ul className="movement-changes">
          {item.reviews.map((r, i) => <li key={i}><span>{r.action === 'APPROVE' ? '确认' : '退回'} · {r.actor.display_name} · {r.at.slice(0, 10)}</span>{r.comment}</li>)}
        </ul></>
      )}
      {item.deliveries.length > 0 && (
        <><h4>送达记录</h4><ul className="movement-changes">
          {item.deliveries.map((d, i) => <li key={i}><span>{d.result_label} · {d.method} · {d.delivered_on}</span>{d.notes}</li>)}
        </ul></>
      )}
      {item.originals.length > 0 && (
        <><h4>原件</h4><ul className="movement-changes">
          {item.originals.map((o) => <li key={o.id}><span>{o.reason}</span>
            {item.can_download ? <a href={violationOriginalUrl(item.id, o.id)} download={o.filename}>{o.filename}</a> : o.filename}</li>)}
        </ul></>
      )}
      {!prompt && <div className="actions">
        {item.can_edit && <button type="button" className="secondary" onClick={onEdit}>修改</button>}
        {item.can_submit && <button type="button" className="primary" onClick={() => setPrompt('submit')}>提交审核</button>}
        {item.can_review && <button type="button" className="primary" onClick={() => setPrompt('approve')}>确认</button>}
        {item.can_review && <button type="button" className="secondary" onClick={() => setPrompt('return')}>退回</button>}
        {item.can_edit && <button type="button" className="quiet" onClick={() => setPrompt('void')}>作废</button>}
      </div>}
      {item.status === 'HR_REVIEW' && !item.can_review && <p className="muted">等待其他有审核权限的人员确认（经办人不能审核自己的违纪单）。</p>}
      {prompt && PROMPTS[prompt] && <ReasonPrompt label={PROMPTS[prompt]![0]} confirm={PROMPTS[prompt]![1]} onCancel={() => setPrompt(null)}
        onConfirm={(reason) => act(prompt, reason)} />}
      {item.can_deliver && <Delivery item={item} results={list.results} onDone={onChanged} onError={setError} />}
    </section>
  );
}

export function Violations() {
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draftQuery, setDraftQuery] = useState('');
  const [data, setData] = useState<ViolationList | null>(null);
  const [selected, setSelected] = useState('');
  const [editing, setEditing] = useState<{ draft: ViolationDraft; version: number } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const people = usePeople(Boolean(data?.can_create));
  const load = useCallback(async () => {
    try { setData(await listViolations(filters.q, filters.status)); setError(''); } catch (err) { setError(message(err)); }
  }, [filters]);
  useEffect(() => { void load(); }, [load]);
  const current = data?.items.find((v) => v.id === selected);
  const changed = async (note: string) => { if (note) setNotice(note); await load(); };
  return (
    <div className="movement-page">
      <form className="business-search conduct-search" onSubmit={(e) => { e.preventDefault(); setFilters({ ...filters, q: draftQuery.trim() }); }}>
        <input aria-label="查询员工" placeholder="员工编号、姓名或部门" value={draftQuery} onChange={(e) => setDraftQuery(e.target.value)} />
        <select aria-label="状态" value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
          <option value="">全部状态</option>
          {Object.entries(data?.statuses ?? {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <button type="submit">查询</button>
        {data?.can_create && !editing &&
          <button type="button" className="primary" onClick={() => setEditing({ draft: { ...EMPTY_VIOLATION }, version: 0 })}>新建违纪单</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!data && !error && <p>正在读取违纪单…</p>}
      {data && editing && <ViolationForm key={editing.draft.id ?? 'new'} editing={editing} people={people} grades={data.grades}
        onCancel={() => setEditing(null)}
        onSaved={async () => { setEditing(null); setNotice('违纪单已保存为草稿。'); await load(); }} />}
      {data && (
        <div className="business-table-wrap">
          <table className="business-table">
            <thead><tr><th>单号</th><th>员工</th><th>标题</th><th>发生日期</th><th>惩处类型</th><th>等级</th><th>状态</th></tr></thead>
            <tbody>
              {data.items.length === 0 && <tr><td colSpan={7}>没有违纪单。</td></tr>}
              {data.items.map((v) => (
                <tr key={v.id} aria-selected={v.id === selected}>
                  <td><button type="button" className="link" onClick={() => { setNotice(''); setSelected(v.id === selected ? '' : v.id); }}>{v.code}</button></td>
                  <td>{v.employee.name} · {v.employee.code}</td><td>{v.title}</td><td>{v.occurredOn}</td><td>{v.typeCode || '—'}</td><td>{v.grade || '—'}</td>
                  <td><span className="biz-state" data-state={STATE[v.status]}>{v.status_label}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && current && <ViolationDetail key={current.id + ':' + current.version} item={current} list={data} onChanged={changed}
        onEdit={() => setEditing({ draft: { id: current.id, title: current.title, facts: current.facts, occurredOn: current.occurredOn, typeCode: current.typeCode,
          grade: current.grade, ruleReferences: current.ruleReferences, decisionReason: current.decisionReason }, version: current.version })} />}
    </div>
  );
}

/* ------------------------------------------------------------ 项目派驻 */
export function Assignments() {
  return (
    <div className="movement-page">
      <p className="muted">项目派驻记录也是“指定项目”数据范围的依据：按项目授权的账号，只能看到派驻在该项目上的人员。</p>
      <LedgerSectionView group="assignments" sectionKey="PROJECT_HISTORY" />
    </div>
  );
}
