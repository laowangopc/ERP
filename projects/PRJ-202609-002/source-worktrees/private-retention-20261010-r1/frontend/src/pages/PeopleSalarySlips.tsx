import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ApiError, getSlip, listSlips, slipAccess, slipProfile, slipReplacementOptions, slipReports, slipReportUrl, slipSource, slipWrite,
  type PeopleProfile, type SlipDetail, type SlipProfile, type SlipSnapshot, type SlipSource,
} from '../lib/api';
import { money } from './BusinessDocuments';
import { message } from './PeopleTime';

/** 人员与薪资 · 工资条 (replaces web/office_salary_slips.js). */
const STATES: Record<string, string> = { draft: '待核对', pending: '待发布审批', returned: '已退回', published: '已发布', void_pending: '作废待审批', voided: '已作废', cancelled: '已取消' };
const CHIP: Record<string, string> = { draft: 'draft', pending: 'pending', returned: 'blocked', published: 'posted', void_pending: 'pending', voided: 'cancelled', cancelled: 'cancelled' };
export const LABELS: Record<string, string> = {
  edit: '修改并重新核对', submit: '提交发布审批', withdraw: '撤回发布审批', approve: '批准发布', return: '退回核对', cancel: '取消草稿', request_void: '申请作废',
  approve_void: '核准作废', reject_void: '保留原工资条', acknowledge: '本人已核对', question: '反馈核对问题', respond: '回复核对问题',
};
const CONFIRM = '已核对本次工资条和办理内容，保留原版本及历史';
/** Who the page was rendered for; a change closes what is open (the classic `audience`). */
export const audience = (p: SlipProfile) => [p.staff, p.operator, p.reviewer, p.employee_id, p.binding_version].join('|');

/** Like WriteForm, but the reason field is optional (questions and replies send a fixed reason) and needs 4+ characters. */
function SlipForm({ label, reasonLabel = '办理说明', fixedReason, submit, children, onCancel, onDone }: {
  label: string; reasonLabel?: string; fixedReason?: string; submit: (reason: string) => Promise<void>; children?: React.ReactNode; onCancel: () => void; onDone: () => Promise<void>;
}) {
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const value = fixedReason ?? reason.trim();
  return (
    <form className="archive-contact-form" aria-label={label} onSubmit={async (e) => {
      e.preventDefault(); setBusy(true); setError('');
      try { await submit(value); await onDone(); } catch (err) { setError(message(err, '办理未完成，请核对后重试。')); } finally { setBusy(false); }
    }}>
      <h4>{label}</h4>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {children}
        {fixedReason === undefined && <label className="business-form-wide">{reasonLabel}<textarea required minLength={4} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label>}
        <label className="check-row business-form-wide"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{CONFIRM}</label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || !confirmed || (fixedReason === undefined && value.length < 4)}>确认{label}</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function Amounts({ s }: { s: SlipSnapshot }) {
  const rows: [string, string | null][] = [['收入', s.totals.gross], ['员工扣款', s.totals.deductions], ['净额', s.totals.net], ['单位承担', s.employer], ['本期个税预扣核对', s.individual_tax]];
  return <table className="business-table"><thead><tr><th>项目</th><th>金额（元）</th></tr></thead><tbody>
    {rows.map(([k, v]) => <tr key={k}><td>{k}</td><td className={v === null ? undefined : 'business-number'}>{v === null ? '原批次未单列' : money(v)}</td></tr>)}</tbody></table>;
}

/** Draft (or edit a draft of) a slip from an archived payroll batch. */
function Compose({ batchId, employeeId, replacesId, row, onCancel, onDone }: {
  batchId: string; employeeId: string; replacesId?: string | null; row?: SlipDetail | null; onCancel: () => void; onDone: (id: string) => Promise<void>;
}) {
  const [source, setSource] = useState<SlipSource | null>(null);
  const [options, setOptions] = useState<{ id: string; code: string; status: string }[]>([]);
  const [replaces, setReplaces] = useState(row?.view.replaces_id ?? replacesId ?? '');
  const [explanation, setExplanation] = useState(row?.view.employee_explanation ?? '本工资条依据已核对的原工资批次编制，请核对收入、扣款与净额。');
  const [error, setError] = useState('');
  const created = useRef('');
  useEffect(() => {
    (async () => {
      const s = await slipSource(batchId, employeeId);
      const o = await slipReplacementOptions(employeeId, s.snapshot.period);
      const selected = row?.view.replaces_id ?? replacesId ?? '';
      if (selected && !o.items.some((x) => x.id === selected)) throw new ApiError('原工资条已有后续发布版本，请从当前版本继续更正。', 0);
      if (row && !selected && o.items.length) throw new ApiError('本月已有发布历史，请取消原草稿，并从当前原工资条编制更正版本。', 0);
      setSource(s); setOptions(o.items);
    })().catch((err) => setError(message(err)));
  }, [batchId, employeeId, replacesId, row]);
  if (error) return <div className="react-error" role="alert"><p>{error}</p><button type="button" className="quiet" onClick={onCancel}>返回</button></div>;
  if (!source) return <p>正在读取原工资批次…</p>;
  const s = source.snapshot;
  return (
    <SlipForm label={row ? '修改工资条草稿' : '编制工资条'} onCancel={onCancel} onDone={() => onDone(created.current)} submit={async (reason) => {
      created.current = (await slipWrite(row ? `/${row.id}/actions/edit` : '', row?.version ?? 0, reason, {
        batch_id: source.batch_id, batch_version: source.batch_version, employee_id: employeeId, employee_explanation: explanation.trim(),
        replaces_id: row ? row.view.replaces_id ?? null : replaces || null,
      })).id;
    }}>
      <p className="business-form-wide">{s.period} · {s.employee.code} · {s.employee.name} · {s.batch_code}</p>
      <div className="business-form-wide"><Amounts s={s} /></div>
      <label>关联原工资条（有发布历史时必选）<select required={options.length > 0} disabled={Boolean(row)} value={replaces} onChange={(e) => setReplaces(e.target.value)}>
        <option value="">首次编制，不关联原工资条</option>{options.map((x) => <option key={x.id} value={x.id}>{x.code} · {STATES[x.status] ?? x.status}</option>)}</select></label>
      <label className="business-form-wide">向员工展示的核对说明<textarea required minLength={4} maxLength={1000} value={explanation} onChange={(e) => setExplanation(e.target.value)} /></label>
      <p className="muted business-form-wide">金额取自原工资批次。需要变更金额时，先按原工资批次和财务流程更正，再编制新版本。</p>
    </SlipForm>
  );
}

function Action({ detail, action, questionId, onCancel, onDone }: { detail: SlipDetail; action: string; questionId?: string; onCancel: () => void; onDone: () => Promise<void> }) {
  const [text, setText] = useState('');
  const path = action === 'report' || action === 'employee-report' ? `/${detail.id}/reports` : `/${detail.id}/actions/${action}`;
  const fields = (): Record<string, unknown> => action === 'employee-report' ? { audience: 'self' } : action === 'request_void' ? { employee_explanation: text.trim() }
    : action === 'question' ? { message: text.trim() } : action === 'respond' ? { question_id: questionId, message: text.trim() } : {};
  const label = action === 'report' ? '保存工资条报告' : action === 'employee-report' ? '保存员工版工资条报告' : action === 'respond' ? '回复工资条核对问题' : LABELS[action] ?? '办理';
  const fixed = action === 'question' ? '反馈本人工资条核对问题' : action === 'respond' ? '回复员工工资条核对问题' : undefined;
  return (
    <SlipForm label={label} reasonLabel={action === 'acknowledge' ? '本人核对说明' : '办理说明'} fixedReason={fixed} onCancel={onCancel} onDone={onDone}
      submit={(reason) => slipWrite(path, detail.version, reason, fields()).then(() => undefined)}>
      {action === 'request_void' && <>
        <label className="business-form-wide">向员工说明作废原因<textarea required minLength={4} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} /></label>
        <p className="muted business-form-wide">核准作废后，原工资条和报告继续保留；金额更正仍按原工资批次和财务流程办理。</p>
      </>}
      {(action === 'question' || action === 'respond') && <label className="business-form-wide">{action === 'question' ? '需要核对的问题' : '向员工回复的处理说明'}
        <textarea required minLength={4} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} /></label>}
      {action === 'report' && <p className="muted business-form-wide">按当前可见范围保存新的 Excel 与中文报告，旧报告继续保留。</p>}
      {action === 'employee-report' && <p className="muted business-form-wide">保存仅含本员工工资、核对说明与反馈的 Excel 和中文报告，内部办理说明及其他员工资料不进入员工版。</p>}
      {!['request_void', 'question', 'respond', 'report', 'employee-report'].includes(action) && <p className="muted business-form-wide">办理“{LABELS[action]}”，工资条原版本和历史继续保留。</p>}
    </SlipForm>
  );
}

function Detail({ id, profile, onOpen, onBatch, onChanged, onLost }: {
  id: string; profile: SlipProfile; onOpen: (id: string) => void; onBatch?: (batchId: string) => void; onChanged: () => Promise<void>; onLost: (text: string) => void;
}) {
  const [detail, setDetail] = useState<SlipDetail | null>(null);
  const [mode, setMode] = useState<null | { action: string; questionId?: string } | { compose: 'edit' | 'revise' }>(null);
  const [history, setHistory] = useState<number | null>(null);
  const [reports, setReports] = useState<{ items: { id: string; at: string; source_version: number; audience: string }[]; next?: string } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const load = useCallback(async () => {
    try {
      const d = await getSlip(id); setDetail(d); setError('');
      slipReports(id).then(setReports).catch(() => setReports({ items: [] }));
    } catch (err) { setError(message(err)); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  const shown = useRef<SlipDetail | null>(null);
  shown.current = detail;
  useEffect(() => {
    const timer = window.setInterval(() => {
      const was = shown.current;
      if (!was) return;
      slipAccess(id).then((now) => {
        if (now.mode !== was.mode || now.version !== was.version || was.actions.some((x) => !now.actions.includes(x))) onLost('工资条、薪资岗位或员工关联已有变化，请重新打开当前可见资料。');
      }).catch((err) => { if (err instanceof ApiError && [401, 403, 404].includes(err.status)) onLost('当前账号已不能查看原工资条，请重新打开本人可见资料。'); });
    }, 15000);
    return () => window.clearInterval(timer);
  }, [id, onLost]);
  if (!detail) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取工资条…</p>;
  const d = detail.view, s = d.snapshot, m = detail.management;
  const done = async (next?: string) => { setMode(null); setNotice('工资条办理已保存，原版本和历史报告继续保留。'); await onChanged(); if (next && next !== id) onOpen(next); else await load(); };
  const old = history !== null ? m?.history[history] : null;
  return (
    <section className="panel" aria-label={'工资条 ' + d.code}>
      <header className="movement-detail-head"><h3>工资条 · {d.code}</h3><span className="biz-state" data-state={CHIP[d.status] ?? 'draft'}>{STATES[d.status] ?? d.status}</span></header>
      <p className="muted">{s.period} · {s.employee.code} · {s.employee.name} · 资料截止 {s.cutoff_on}</p>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {!mode && <div className="actions">
        {detail.actions.filter((a) => a !== 'respond').map((a) => <button key={a} type="button" className={a === 'approve' || a === 'submit' || a === 'acknowledge' ? 'primary' : 'secondary'}
          onClick={() => { setNotice(''); setMode(a === 'edit' ? { compose: 'edit' } : { action: a }); }}>{LABELS[a] ?? '办理'}</button>)}
        <button type="button" className="quiet" onClick={() => setMode({ action: 'report' })}>{detail.mode === 'self' ? '保存本人工资条与报告' : '保存薪资办理报告'}</button>
        {detail.mode === 'payroll' && d.published && <button type="button" className="quiet" onClick={() => setMode({ action: 'employee-report' })}>保存员工版工资条</button>}
        {profile.operator && d.published && m && <button type="button" className="quiet" onClick={() => setMode({ compose: 'revise' })}>编制更正版本</button>}
        {d.replaces_id && <button type="button" className="quiet" onClick={() => onOpen(d.replaces_id!)}>查看原工资条</button>}
        {m && onBatch && <button type="button" className="quiet" onClick={() => onBatch(m.batch_id)}>查看原工资批次</button>}
      </div>}
      {mode && 'compose' in mode && m && <Compose batchId={m.batch_id} employeeId={s.employee.id} row={mode.compose === 'edit' ? detail : null}
        replacesId={mode.compose === 'revise' ? detail.id : null} onCancel={() => setMode(null)} onDone={(next) => done(next)} />}
      {mode && 'action' in mode && <Action key={mode.action + (mode.questionId ?? '')} detail={detail} action={mode.action} questionId={mode.questionId} onCancel={() => setMode(null)} onDone={() => done()} />}
      <p>{d.employee_explanation}</p>
      <p className="muted">{detail.source_check.message}</p>
      <Amounts s={s} />
      <p className="muted">{s.payment_note}</p>
      <table className="business-table"><thead><tr><th>工资项目</th><th>类别</th><th>金额（元）</th></tr></thead><tbody>
        {s.lines.map((x, i) => <tr key={i}><td>{x.label}</td><td>{x.category === 'earning' ? '收入' : '员工扣款'}</td><td className="business-number">{money(x.amount)}</td></tr>)}</tbody></table>
      {(d.void_explanation || d.void_requested_explanation) && <p className="note-block">{d.void_explanation ? '作废说明：' : '待核准作废说明：'}{d.void_explanation || d.void_requested_explanation}</p>}
      {detail.successors.length > 0 && <><h4>后续版本</h4><div className="actions">
        {detail.successors.map((x) => <button key={x.id} type="button" className="quiet" onClick={() => onOpen(x.id)}>{x.code} · {STATES[x.status] ?? x.status}</button>)}</div></>}
      <h4>本人核对记录</h4>
      {d.acknowledgements.length ? <table className="business-table"><thead><tr><th>发布版本</th><th>核对日期</th></tr></thead><tbody>
        {d.acknowledgements.map((x, i) => <tr key={i}><td className="business-number">{x.published_version}</td><td>{x.at}</td></tr>)}</tbody></table> : <p className="muted">尚未登记本人核对。</p>}
      <h4>核对反馈与回复</h4>
      {d.questions.length === 0 && <p className="muted">当前没有核对反馈。</p>}
      {d.questions.map((x) => <section key={x.id} className="slip-question">
        <p>{x.at} · {x.message}</p>
        {x.replies.length ? x.replies.map((y, i) => <p key={i}>薪资经办回复：{y.message} · {y.at}</p>) : <p className="muted">已提交，等待薪资经办核对。</p>}
        {!mode && detail.actions.includes('respond') && <button type="button" className="quiet" onClick={() => setMode({ action: 'respond', questionId: x.id })}>回复此问题</button>}
      </section>)}
      {m && <>
        <h4>修改、发布与作废记录</h4>
        <table className="business-table"><thead><tr><th>日期</th><th>办理</th><th>办理人</th><th>说明</th><th>原版本</th></tr></thead><tbody>
          {m.history.map((x, i) => <tr key={i}><td>{x.at}</td><td>{LABELS[x.action] ?? x.action}</td><td>{x.actor.display_name}</td><td>{x.reason}</td>
            <td><button type="button" className="link" onClick={() => setHistory(history === i ? null : i)}>查看第 {x.previous_version} 版原内容</button></td></tr>)}</tbody></table>
        {old && <section className="note-block" aria-label={'修改前工资条 第 ' + old.previous_version + ' 版'}>
          <h4>修改前工资条 · 第 {old.previous_version} 版</h4>
          <p>{old.previous.code} · {STATES[old.previous.status] ?? old.previous.status} · {old.previous.source.snapshot.period} · {old.previous.source.snapshot.employee.name}</p>
          <p>{old.previous.employee_explanation}</p>
          <Amounts s={old.previous.source.snapshot} />
          <table className="business-table"><thead><tr><th>原项目</th><th>类别</th><th>原金额（元）</th></tr></thead><tbody>
            {old.previous.source.snapshot.lines.map((x, i) => <tr key={i}><td>{x.label}</td><td>{x.category === 'earning' ? '收入' : '员工扣款'}</td><td className="business-number">{money(x.amount)}</td></tr>)}</tbody></table>
        </section>}
      </>}
      <h4>历史报告</h4>
      {!reports ? <p className="muted">正在读取历史报告…</p> : reports.items.length === 0 ? <p className="muted">尚未生成报告，可先保存当前可见工资条的 Excel 与中文报告。</p> : <>
        <table className="business-table"><thead><tr><th>保存时间</th><th>工资条版本</th><th>报告范围</th><th>下载</th></tr></thead><tbody>
          {reports.items.map((x) => <tr key={x.id}><td>{x.at}</td><td className="business-number">{x.source_version}</td><td>{x.audience === 'self' ? '员工版' : '薪资办理版'}</td>
            <td><a href={slipReportUrl(id, x.id, 'xlsx')}>Excel</a> · <a href={slipReportUrl(id, x.id, 'html')}>中文报告</a></td></tr>)}</tbody></table>
        {reports.next && <button type="button" onClick={() => slipReports(id, reports.next).then((more) => setReports({ items: [...reports.items, ...more.items], next: more.next }))}>更早的报告</button>}
      </>}
    </section>
  );
}

export function PeopleSalarySlips({ open, openPayroll }: {
  profile?: PeopleProfile; open?: { id?: string; batchId?: string; employeeId?: string }; openPayroll?: (batchId?: string) => void;
}) {
  const [profile, setProfile] = useState<SlipProfile | null>(null);
  const [filters, setFilters] = useState({ period: '', q: '' });
  const [draft, setDraft] = useState(filters);
  const [cursor, setCursor] = useState('');
  const [data, setData] = useState<Awaited<ReturnType<typeof listSlips>> | null>(null);
  const [selected, setSelected] = useState(open?.id ?? '');
  const [composing, setComposing] = useState(open?.batchId && open.employeeId ? { batchId: open.batchId, employeeId: open.employeeId } : null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  useEffect(() => { slipProfile().then(setProfile).catch((err) => setError(message(err))); }, []);
  const load = useCallback(async () => {
    try { setData(await listSlips({ q: filters.q, ...(filters.period ? { period: filters.period } : {}), ...(cursor ? { before: cursor } : {}) })); setError(''); }
    catch (err) { setError(message(err)); }
  }, [filters, cursor]);
  useEffect(() => { void load(); }, [load]);
  // The classic page re-read the profile every 15 s and closed everything when the viewer's role or employee link changed (the open slip checks its own access).
  const pinned = useRef({ profile, selected });
  pinned.current = { profile, selected };
  useEffect(() => {
    const timer = window.setInterval(async () => {
      const { profile: was } = pinned.current;
      if (!was) return;
      try {
        const now = await slipProfile();
        if (audience(was) !== audience(now)) { setSelected(''); setComposing(null); setProfile(now); setNotice('工资条、薪资岗位或员工关联已有变化，请重新打开当前可见资料。'); }
      } catch (err) {
        if (err instanceof ApiError && [401, 403, 404].includes(err.status)) { setSelected(''); setComposing(null); setNotice('当前账号已不能查看原工资条，请重新打开本人可见资料。'); }
      }
    }, 15000);
    return () => window.clearInterval(timer);
  }, []);
  const lost = useCallback((text: string) => { setSelected(''); setComposing(null); setNotice(text); }, []);
  if (!profile) return error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取当前账号可查看的工资条…</p>;
  return (
    <div className="movement-page people-slips">
      <p className="muted">{profile.staff ? '核对原工资批次后，提交给其他薪资审批人发布；作废和更正保留原记录。' : '查看本人已发布工资条，核对收入、扣款与净额，反馈差异。'}</p>
      <form className="business-search conduct-search" aria-label="查询工资条" onSubmit={(e) => { e.preventDefault(); setCursor(''); setFilters({ period: draft.period, q: draft.q.trim() }); }}>
        <input aria-label="工资月份（可留空）" type="month" value={draft.period} onChange={(e) => setDraft({ ...draft, period: e.target.value })} />
        <input aria-label={profile.staff ? '工资条编号、工号或姓名' : '工资条编号'} placeholder={profile.staff ? '工资条编号、工号或姓名' : '工资条编号'} maxLength={160}
          value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        <button type="submit">查询工资条</button>
        {profile.operator && openPayroll && <button type="button" className="primary" onClick={() => openPayroll()}>从工资批次编制</button>}
      </form>
      {notice && <p className="access-notice" role="status">{notice}</p>}
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {composing && (profile.operator ? <Compose batchId={composing.batchId} employeeId={composing.employeeId} onCancel={() => setComposing(null)}
        onDone={async (id) => { setComposing(null); await load(); if (id) setSelected(id); }} />
        : <div className="react-error" role="alert"><p>请由已分配薪资经办岗位的账号编制工资条。</p></div>)}
      {!data && !error && <p>正在读取…</p>}
      {data && (data.items.length === 0 ? <p className="muted">{profile.staff ? '当前条件下暂无工资条。请从已归档工资批次选择员工编制。' : '当前条件下暂无本人已发布工资条，请调整月份或联系薪资经办核对。'}</p> : (
        <div className="business-table-wrap"><table className="business-table">
          <thead><tr><th>工资月份</th><th>工号与员工</th><th>工资条编号</th><th>收入（元）</th><th>扣款（元）</th><th>净额（元）</th><th>状态</th></tr></thead>
          <tbody>{data.items.map((x) => <tr key={x.id} aria-selected={x.id === selected}>
            <td>{x.period}</td><td>{x.employee.code} · {x.employee.name}</td>
            <td><button type="button" className="link" onClick={() => setSelected(x.id === selected ? '' : x.id)}>{x.code}</button></td>
            <td className="business-number">{money(x.totals.gross)}</td><td className="business-number">{money(x.totals.deductions)}</td><td className="business-number">{money(x.totals.net)}</td>
            <td><span className="biz-state" data-state={CHIP[x.status] ?? 'draft'}>{STATES[x.status] ?? x.status}</span></td>
          </tr>)}</tbody>
        </table></div>
      ))}
      {data?.next && <button type="button" onClick={() => setCursor(data.next!)}>下一页</button>}
      {selected && <Detail key={selected} id={selected} profile={profile} onOpen={setSelected} onBatch={openPayroll} onChanged={load} onLost={lost} />}
    </div>
  );
}
