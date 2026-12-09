import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, getPeopleProfile, getRecruitment, listPrincipals, listRecruitment, recruitmentOriginalUrl, recruitmentReportUrl, recruitmentReports, recruitmentWrite,
  uploadRecruitmentOriginal, type PeopleProfile, type Principal, type RecruitData, type RecruitDetail, type RecruitPurpose,
} from '../lib/api';
import { WriteForm, message } from './PeopleTime';

/** 人员与薪资 · 招聘与录用 (replaces web/office_recruitment.js). */
export const STAGES: Record<string, string> = {
  applied: '待安排面试', interviewing: '待面试结果', offer_pending: '待录用与答复', accepted: '待入职交接', handed_off: '已转入职清单', closed: '已结束',
};
const CHIP: Record<string, string> = { applied: 'draft', interviewing: 'pending', offer_pending: 'pending', accepted: 'pending', handed_off: 'posted', closed: 'cancelled' };
export const ACTIONS: Record<string, string> = {
  create: '登记候选人', edit: '更正候选人资料', interview: '安排面试', 'interview-result': '审核面试结果', 'offer-result': '审核录用及答复', handoff: '转入员工入职清单',
  close: '结束本次招聘', reconfirm: '重新核对录用依据', upload: '补充普通办理原件', report: '保存 Excel 与中文报告', adopt: '分配旧候选人记录', account: '核对候选人账号',
};
const EVENTS: Record<string, string> = {
  registered: '登记候选人', application_corrected: '更正候选人资料', interview_scheduled: '安排面试', interview_passed: '审核面试通过', interview_rejected: '审核面试未通过',
  offer_accepted: '审核录用及接受答复', offer_declined: '登记未接受录用', evidence_reconfirmed: '重新核对录用依据', onboarding_handoff: '转入员工入职清单', closed: '结束招聘办理',
  original_uploaded: '补充普通办理依据',
};
const PURPOSES: Record<RecruitPurpose, string> = { interview_result: '面试结果', offer_approval: '录用批准', offer_response: '候选人答复' };
const CONFIRM = '我已核对本次候选人、办理决定和依据';
const SAVED = '招聘办理已保存，原决定、原件和处理经过继续保留。';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const newCode = (mode: string, prefix: string) => (mode === 'production' ? prefix + '-' : 'TEST-' + prefix + '-') + crypto.randomUUID().replaceAll('-', '').slice(0, 12);

/** Ordinary originals of one purpose, picked as proof for a decision. */
function Evidence({ detail, purpose, value, onChange }: { detail: RecruitDetail; purpose: RecruitPurpose; value: string[]; onChange: (ids: string[]) => void }) {
  const files = detail.originals.filter((x): x is { id: string; filename: string; purpose: RecruitPurpose } => !('error' in x) && x.purpose === purpose);
  return (
    <fieldset className="business-form-wide" aria-label={PURPOSES[purpose] + '原件'}><legend>{PURPOSES[purpose]}原件</legend>
      {files.length === 0 && <p className="muted">尚无该用途的普通原件，请先补充普通办理原件。</p>}
      {files.map((x) => <label key={x.id} className="check-row"><input type="checkbox" checked={value.includes(x.id)}
        onChange={(e) => onChange(e.target.checked ? [...value, x.id] : value.filter((y) => y !== x.id))} />{x.filename}</label>)}
    </fieldset>
  );
}
const proof = (ids: string[], label: string) => { if (!ids.length) throw new ApiError('请由人事经办补齐并选择' + label + '普通原件。', 0); return ids; };

function CandidateForm({ mode, row, onCancel, onDone }: { mode: string; row?: { id: string; version: number; data: RecruitData }; onCancel: () => void; onDone: (id: string) => Promise<void> }) {
  const d: Partial<RecruitData> = row?.data ?? {};
  const [v, setV] = useState({
    code: newCode(mode, 'REC'), name: d.name ?? '', role: d.role ?? '', applied_on: d.applied_on ?? today(), review_due: d.review_due ?? today(), source_reference: d.source_reference ?? '',
  });
  const created = useRef('');
  const text = (k: keyof typeof v) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  return (
    <WriteForm label={row ? ACTIONS.edit : ACTIONS.create} confirm={CONFIRM} onCancel={onCancel} onDone={() => onDone(created.current)} submit={async (reason) => {
      const { code, ...rest } = v;
      const fields = row ? rest : { ...rest, code };
      created.current = (await recruitmentWrite(row ? `/${row.id}/actions/edit` : '', row?.version ?? 0, reason, fields)).id || row?.id || '';
    }}>
      {!row && <label>候选人编号<input required maxLength={39} value={v.code} onChange={text('code')} /></label>}
      <label>候选人姓名<input required maxLength={80} value={v.name} onChange={text('name')} /></label>
      <label>应聘岗位<input required maxLength={60} value={v.role} onChange={text('role')} /></label>
      <label>登记日期<input type="date" required value={v.applied_on} onChange={text('applied_on')} /></label>
      <label>初次核对日期<input type="date" required value={v.review_due} onChange={text('review_due')} /></label>
      <label>人才来源或人才库编号<input maxLength={120} value={v.source_reference} onChange={text('source_reference')} /></label>
      {mode !== 'production' && <p className="muted business-form-wide">当前为演示工作区，姓名请以“测试”开头。</p>}
    </WriteForm>
  );
}

/** One decision on the candidate: interview, results, handoff, close, reconfirm, upload, report or account. */
function ActionForm({ action, detail, mode, onCancel, onDone }: { action: string; detail: RecruitDetail; mode: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const r = detail.record, d = r.data;
  const [v, setV] = useState<Record<string, string>>({
    interview_on: today(), result: action === 'offer-result' ? 'accepted' : 'passed', decided_on: today(), offer_due: today(), approval_reference: '', acceptance_reference: '',
    handoff_due: today(), employee_code: newCode(mode, 'EMP'), start: today(), probation_end: today(), purpose: '',
    actor: detail.binding?.data.actor ?? '', active: 'yes',
  });
  const [ids, setIds] = useState<Record<string, string[]>>({});
  const [file, setFile] = useState<File | null>(null);
  const [ordinary, setOrdinary] = useState(false);
  const [inherit, setInherit] = useState(Boolean(detail.binding?.data.link_on_handoff));
  const [principals, setPrincipals] = useState<Principal[]>([]);
  const [loadError, setLoadError] = useState('');
  useEffect(() => { if (action === 'account') listPrincipals().then((x) => setPrincipals(x.items)).catch((err) => setLoadError(message(err))); }, [action]);
  const text = (k: string) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const pick = (name: string, purpose: RecruitPurpose) => <Evidence detail={detail} purpose={purpose} value={ids[name] ?? []} onChange={(x) => setIds({ ...ids, [name]: x })} />;
  const passed = v.result === 'passed', accepted = v.result === 'accepted';
  const submit = async (reason: string) => {
    let path = `/${r.id}/actions/${action}`, version = r.version, fields: Record<string, unknown> = {};
    if (action === 'upload') {
      if (!file) throw new ApiError('请选择对应用途的普通办理原件。', 0);
      await uploadRecruitmentOriginal(r.id, file, r.version, reason, v.purpose as RecruitPurpose);
      return;
    }
    if (action === 'interview') fields = { interview_on: v.interview_on };
    if (action === 'interview-result') fields = { result: v.result, decided_on: v.decided_on, offer_due: passed ? v.offer_due : null, evidence_ids: proof(ids.evidence_ids ?? [], '面试结果') };
    if (action === 'offer-result') fields = {
      result: v.result, decided_on: v.decided_on, approval_reference: accepted ? v.approval_reference : '', acceptance_reference: accepted ? v.acceptance_reference : '',
      handoff_due: accepted ? v.handoff_due : null, approval_evidence_ids: accepted ? proof(ids.approval_evidence_ids ?? [], '录用批准') : [],
      acceptance_evidence_ids: proof(ids.acceptance_evidence_ids ?? [], '候选人答复'),
    };
    if (action === 'handoff') fields = { employee_code: v.employee_code, start: v.start, probation_end: v.probation_end };
    if (action === 'reconfirm') {
      if (!detail.basis.source_event_sha256) throw new ApiError('原录用依据暂不可核对，请保留记录并联系人事负责人处理。', 0);
      fields = { expected_basis_sha256: detail.basis.source_event_sha256, interview_evidence_ids: proof(ids.interview_evidence_ids ?? [], '面试结果'),
        approval_evidence_ids: proof(ids.approval_evidence_ids ?? [], '录用批准'), acceptance_evidence_ids: proof(ids.acceptance_evidence_ids ?? [], '候选人答复') };
    }
    if (action === 'report') path = `/${r.id}/reports`;
    if (action === 'account') {
      path = `/${r.id}/account`; version = detail.binding?.version ?? 0;
      fields = { actor: v.actor, active: v.active === 'yes', link_on_handoff: v.active === 'yes' && inherit, candidate_version: r.version };
    }
    await recruitmentWrite(path, version, reason, fields);
  };
  return (
    <WriteForm label={ACTIONS[action] ?? '办理'} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>
      {loadError && <div className="react-error business-form-wide" role="alert"><p>{loadError}</p></div>}
      {action === 'upload' && <>
        <label>普通原件用途<select required value={v.purpose} onChange={text('purpose')}><option value="">请选择</option>
          {Object.entries(PURPOSES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
        <label>普通办理文件<input type="file" accept=".pdf,.png,.jpg,.jpeg,.docx,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label className="check-row business-form-wide"><input type="checkbox" required checked={ordinary} onChange={(e) => setOrdinary(e.target.checked)} />文件为普通面试、录用批准或答复依据，不包含简历、证件、薪酬或健康资料</label>
      </>}
      {action === 'report' && <p className="muted business-form-wide">保存本候选人面试、录用、交接与普通原件依据的新报告，旧报告继续保留。</p>}
      {action === 'close' && <p className="muted business-form-wide">结束本次招聘办理并保留原决定、原件和全部经过；已转入员工的记录从员工档案继续办理。</p>}
      {action === 'interview' && <label>面试日期<input type="date" required min={d.applied_on} value={v.interview_on} onChange={text('interview_on')} /></label>}
      {action === 'interview-result' && <>
        <label>审核后的面试结果<select required value={v.result} onChange={text('result')}><option value="passed">通过</option><option value="rejected">未通过</option></select></label>
        <label>结果日期<input type="date" required min={d.interview_on ?? undefined} max={today()} value={v.decided_on} onChange={text('decided_on')} /></label>
        {passed && <label>录用结果跟进日期<input type="date" required value={v.offer_due} onChange={text('offer_due')} /></label>}
        {pick('evidence_ids', 'interview_result')}
      </>}
      {action === 'offer-result' && <>
        <label>已核对的录用及答复<select required value={v.result} onChange={text('result')}><option value="accepted">录用获批且候选人接受</option><option value="declined">候选人未接受</option></select></label>
        <label>答复日期<input type="date" required max={today()} value={v.decided_on} onChange={text('decided_on')} /></label>
        {accepted && <>
          <label>录用批准编号<input required maxLength={300} value={v.approval_reference} onChange={text('approval_reference')} /></label>
          <label>候选人接受依据编号<input required maxLength={300} value={v.acceptance_reference} onChange={text('acceptance_reference')} /></label>
          <label>入职交接跟进日期<input type="date" required value={v.handoff_due} onChange={text('handoff_due')} /></label>
          {pick('approval_evidence_ids', 'offer_approval')}
        </>}
        {pick('acceptance_evidence_ids', 'offer_response')}
      </>}
      {action === 'handoff' && <>
        <label>新员工工号<input required maxLength={39} value={v.employee_code} onChange={text('employee_code')} /></label>
        <label>计划入职日期<input type="date" required min={d.accepted_on ?? undefined} value={v.start} onChange={text('start')} /></label>
        <label>试用期结束日期<input type="date" required value={v.probation_end} onChange={text('probation_end')} /></label>
        <p className="muted business-form-wide">建立待办入职清单，保留本次录用与接受依据；实际入职仍由其他审批人核对。</p>
      </>}
      {action === 'reconfirm' && <>
        <p className="muted business-form-wide">对照原录用决定重新核对三类普通原件，保留原决定及上次核对依据。</p>
        {pick('interview_evidence_ids', 'interview_result')}{pick('approval_evidence_ids', 'offer_approval')}{pick('acceptance_evidence_ids', 'offer_response')}
      </>}
      {action === 'account' && <>
        <p className="muted business-form-wide">仅对已有统一账号的候选人明确维护对应关系；请核对实际身份，不按姓名猜测。已转员工后从员工档案更正。</p>
        <label>已登录过工作台的账号<select required value={v.actor} onChange={text('actor')}><option value="">请选择</option>
          {principals.map((x) => <option key={x.actor} value={x.actor}>{x.display_name} · {x.actor.slice(-8)}</option>)}</select></label>
        <label>本次处理<select required value={v.active} onChange={(e) => { setV({ ...v, active: e.target.value }); if (e.target.value === 'no') setInherit(false); }}>
          <option value="yes">关联或重新核对</option><option value="no">解除当前关联</option></select></label>
        <label className="check-row business-form-wide"><input type="checkbox" disabled={v.active === 'no'} checked={inherit} onChange={(e) => setInherit(e.target.checked)} />管理员确认：转入员工时，在本次交接中继承此账号关联</label>
      </>}
    </WriteForm>
  );
}

function Detail({ id, profile, onChanged, onProfile, openEmployee }: {
  id: string; profile: PeopleProfile; onChanged: () => Promise<void>; onProfile: (p: PeopleProfile) => void; openEmployee?: (id: string) => void;
}) {
  const [detail, setDetail] = useState<RecruitDetail | null>(null);
  const [reports, setReports] = useState<Awaited<ReturnType<typeof recruitmentReports>> | null>(null);
  const [form, setForm] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try {
      // The classic page re-read the people profile (roles) before every open.
      onProfile(await getPeopleProfile());
      setDetail(await getRecruitment(id)); setError('');
      recruitmentReports(id).then(setReports).catch(() => setReports({ items: [] }));
    } catch (err) { setError(message(err)); }
  }, [id, onProfile]);
  useEffect(() => { void load(); }, [load]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取招聘记录…</p>;
  const r = detail.record, d = r.data, b = detail.binding?.data;
  const done = async () => { setForm(''); setNotice(SAVED); await onChanged(); await load(); };
  return (
    <section className="panel" aria-label={'招聘与录用 ' + d.name}>
      <header className="movement-detail-head"><h3>招聘与录用 · {d.name}</h3><span className="biz-state" data-state={CHIP[d.status] ?? 'draft'}>{STAGES[d.status] ?? d.status}</span></header>
      <p className="muted">{d.code} · {d.name} · {d.role}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!form && <div className="actions">
        {detail.actions.map((a) => <button key={a} type="button" className={a === 'handoff' || a.endsWith('result') ? 'primary' : 'secondary'} onClick={() => { setNotice(''); setForm(a); }}>{ACTIONS[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => { setNotice(''); setForm('report'); }}>{ACTIONS.report}</button>
        {profile.admin && d.status !== 'handed_off' && <button type="button" className="quiet" onClick={() => { setNotice(''); setForm('account'); }}>{ACTIONS.account}</button>}
        <button type="button" className="quiet" data-office-private-open="" data-domain="candidate" data-id={id}>核对私密资料</button>
      </div>}
      {form === 'edit' && <CandidateForm mode={profile.mode} row={r} onCancel={() => setForm('')} onDone={done} />}
      {form && form !== 'edit' && <ActionForm key={form} action={form} detail={detail} mode={profile.mode} onCancel={() => setForm('')} onDone={done} />}
      <table className="business-table"><thead><tr><th>登记日期</th><th>初次核对</th><th>面试日期</th><th>录用跟进</th><th>入职交接跟进</th></tr></thead>
        <tbody><tr><td>{d.applied_on}</td><td>{d.review_due}</td><td>{d.interview_on || '—'}</td><td>{d.offer_due || '—'}</td><td>{d.handoff_due || '—'}</td></tr></tbody></table>
      {detail.account_needs_recheck && <p className="access-notice" role="status">候选人姓名资料已更正，请管理员重新核对账号对应关系后继续办理。</p>}
      {b && <>
        <p>{d.status === 'handed_off' ? '转入职时的账号依据：' : '已核对账号：'}{b.display_name} · {b.active ? '已关联' : '已解除'}{b.active && b.link_on_handoff ? ' · 已选择转员工后保留关联' : ''}</p>
        <table className="business-table"><thead><tr><th>日期</th><th>核对人</th><th>处理</th><th>原因</th></tr></thead><tbody>
          {b.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{x.actor.display_name}</td><td>{x.active ? (x.link_on_handoff ? '关联并在转员工时继承' : '仅关联候选人') : '解除关联'}</td><td>{x.reason}</td></tr>)}</tbody></table>
      </>}
      <h4>录用和交接依据</h4>
      <p>{detail.basis.ready ? (detail.basis.all_originals ? '三类普通办理原件已核对。' : '原记录只有部分或编号依据，请补齐三类原件并由其他审批人重新核对后建立入职清单。') : detail.basis.message}</p>
      {detail.basis.handoff_message && <p>{detail.basis.handoff_message}</p>}
      {detail.employee ? <p>已建立员工 {openEmployee ? <button type="button" className="link" onClick={() => openEmployee(detail.employee!.id)}>{detail.employee.data.code} · {detail.employee.data.name}</button>
        : `${detail.employee.data.code} · ${detail.employee.data.name}`}，继续完成实际入职清单。</p>
        : detail.employee_link_pending && <p className="access-notice" role="status">原员工关系待核对，请管理员检查员工档案的公司分配；原招聘记录继续保留。</p>}
      <h4>本候选人的普通办理原件</h4>
      <ul className="movement-changes">
        {detail.originals.length === 0 && <li className="muted">尚未上传普通办理原件。</li>}
        {detail.originals.map((x) => <li key={x.id}>{'error' in x ? x.error : <>{PURPOSES[x.purpose]} · <a href={recruitmentOriginalUrl(id, x.id)}>{x.filename}</a>{x.reason ? ' · ' + x.reason : ''}</>}</li>)}
      </ul>
      <h4>面试、录用和交接轨迹</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th></tr></thead><tbody>
        {(d.history ?? []).map((x, i) => <tr key={i}><td>{x.on}</td><td>{EVENTS[x.action] ?? '招聘办理'}</td><td>{x.actor_identity?.display_name || x.actor || '原记录未分列'}</td><td>{x.note}</td></tr>)}</tbody></table>
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取历史报告…</p> : <table className="business-table"><thead><tr><th>保存日期</th><th>下载</th></tr></thead><tbody>
        {reports.items.length === 0 && <tr><td colSpan={2}>尚未保存报告。</td></tr>}
        {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td><a href={recruitmentReportUrl(id, x.id, 'xlsx')}>Excel</a> · <a href={recruitmentReportUrl(id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>}
    </section>
  );
}

export function PeopleRecruitment({ profile: initial, openId, openEmployee }: { profile: PeopleProfile; openId?: string; openEmployee?: (id: string) => void }) {
  const [profile, setProfile] = useState(initial);
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draft, setDraft] = useState(filters);
  const [legacy, setLegacy] = useState(false);
  const [data, setData] = useState<Awaited<ReturnType<typeof listRecruitment>> | null>(null);
  const [selected, setSelected] = useState(openId ?? '');
  const [creating, setCreating] = useState(false);
  const [adopting, setAdopting] = useState<{ id: string; version: number; data: RecruitData } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const showLegacy = legacy && profile.admin;
  const load = useCallback(async () => {
    try { setData(await listRecruitment({ ...filters, legacy: showLegacy })); setError(''); } catch (err) { setError(message(err)); }
  }, [filters, showLegacy]);
  useEffect(() => { void load(); }, [load]);
  const onProfile = useCallback((p: PeopleProfile) => setProfile(p), []);
  const open = (id: string) => { setCreating(false); setAdopting(null); setSelected(id); };
  // Rows are adoptable only when the list itself came back as the unassigned list.
  const rowsLegacy = Boolean(data?.legacy);
  return (
    <div className="movement-page people-recruitment">
      <p className="muted">此处办理面试、录用与入职交接。简历、证件、薪酬和健康材料使用受保护的人事资料入口。</p>
      <form className="business-search conduct-search" aria-label="查询招聘记录" onSubmit={(e) => { e.preventDefault(); setFilters({ q: draft.q.trim(), status: draft.status }); }}>
        <input aria-label="编号、姓名或岗位" placeholder="编号、姓名或岗位" type="search" maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        <select aria-label="办理阶段" value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}><option value="">全部阶段</option>
          {Object.entries(STAGES).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
        <button type="submit">查询</button>
        {profile.operator && !creating && <button type="button" className="primary" onClick={() => { setSelected(''); setAdopting(null); setNotice(''); setCreating(true); }}>{ACTIONS.create}</button>}
        {profile.admin && <button type="button" className="quiet" onClick={() => { setLegacy(!legacy); setData(null); setSelected(''); setAdopting(null); setDraft({ q: '', status: '' }); setFilters({ q: '', status: '' }); }}>
          {showLegacy ? '返回已分配记录' : '分配旧候选人记录'}</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {creating && <CandidateForm mode={profile.mode} onCancel={() => setCreating(false)} onDone={async (id) => { setCreating(false); setNotice(SAVED); await load(); if (id) open(id); }} />}
      {adopting && <WriteForm label={ACTIONS.adopt} confirm={CONFIRM} onCancel={() => setAdopting(null)}
        submit={(reason) => recruitmentWrite(`/${adopting.id}/adopt`, adopting.version, reason, {}).then(() => undefined)}
        onDone={async () => { const id = adopting.id; setAdopting(null); setLegacy(false); setNotice(SAVED); open(id); }}>
        <p className="business-form-wide">{adopting.data.code} · {adopting.data.name} · {adopting.data.role}。请确认原记录属于当前公司；分配不修改原候选人资料和历史。</p>
      </WriteForm>}
      {!data && !error && <p>正在读取可办理的招聘记录…</p>}
      {data && (data.items.length ? <div className="business-table-wrap"><table className="business-table">
        <thead><tr><th>编号</th><th>候选人</th><th>岗位</th><th>当前阶段</th>{rowsLegacy && <th>办理</th>}</tr></thead>
        <tbody>{data.items.map(({ record: r }) => <tr key={r.id} aria-selected={selected === r.id}>
          <td>{rowsLegacy ? r.data.code : <button type="button" className="link" onClick={() => open(r.id)}>{r.data.code}</button>}</td>
          <td>{r.data.name}</td><td>{r.data.role}</td>
          <td><span className="biz-state" data-state={CHIP[r.data.status] ?? 'draft'}>{STAGES[r.data.status] ?? r.data.status}</span></td>
          {rowsLegacy && <td><button type="button" onClick={() => { setCreating(false); setAdopting(r); }}>核对并分配</button></td>}
        </tr>)}</tbody>
      </table></div> : <p className="muted">{rowsLegacy ? '暂无待分配的旧候选人记录。' : '当前条件下暂无可办理的招聘记录。'}</p>)}
      {selected && !rowsLegacy && <Detail key={selected} id={selected} profile={profile} onChanged={load} onProfile={onProfile} openEmployee={openEmployee} />}
    </div>
  );
}
