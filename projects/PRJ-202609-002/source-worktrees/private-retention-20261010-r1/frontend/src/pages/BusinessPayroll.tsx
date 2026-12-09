import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  ApiError, getPayrollBatch, getPayrollRelease, listPayrollBatches, listPayrollReleases, payrollCompensationOptions, payrollOriginalUrl, payrollProfile,
  payrollReports, payrollReportUrl, payrollWrite, uploadPayrollOriginal,
  type PayrollBatch, type PayrollBatchHeader, type PayrollCompensationOption, type PayrollLine, type PayrollProfile, type PayrollRelease,
  type PayrollReleaseData,
} from '../lib/api';
import { money } from './BusinessDocuments';
import { message, WriteForm } from './PeopleTime';

/** 业务办理 · 工资准备与结算核对 (replaces web/office_payroll.js). Hosted by office_business.js in #business-body. */
export const NAMES: Record<string, string> = {
  draft: '待填写', prepared: '待核对结算表', reconciled: '已核对', archived: '已保存核对结果', cancelled: '已取消', pending: '待审批', approved: '已批准',
  returned: '已退回', revocation_pending: '撤销待审批', revoked: '已撤销',
};
export const ACTIONS: Record<string, string> = {
  'refresh-sources': '刷新人员与事项来源', prepare: '保存工资准备', reconcile: '确认独立结算表核对', archive: '保存核对结果', reopen: '重新打开更正', cancel: '取消',
  submit: '提交汇总审批', withdraw: '撤回审批', approve: '批准财务汇总', return: '退回修改', request_revoke: '申请撤销财务汇总', approve_revoke: '批准撤销',
  reject_revoke: '保留原汇总', edit: '修改汇总来源',
};
const HISTORY: Record<string, string> = {
  created: '创建批次', 'employee.compared': '核对收入扣款', 'time.compared': '核对人事参考', 'attendance.compared': '核对日考勤参考', 'compensation.adopt': '采用核准工资测算',
  'compensation.detach': '解除核准测算采用', 'sources.refreshed': '刷新来源', 'statement.compared': '核对独立结算表', prepared: '保存准备资料', reconciled: '确认结算核对',
  archived: '保存核对结果', reopened: '重新打开', cancelled: '取消批次',
};
const SLIP_STATES: Record<string, string> = { draft: '待核对', pending: '待发布审批', returned: '已退回', published: '已发布', void_pending: '作废待审批', voided: '已作废', cancelled: '已取消' };
const CONFIRM = '我已核对本次来源、金额与办理内容';
const SAVED = '工资资料已保存，原明细和历史继续保留。';
/** Fingerprint-bound actions; others send no fields. */
const FINGERPRINT_ACTIONS = ['prepare', 'reconcile', 'archive', 'refresh-sources'];
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

/** Links that leave this tab (people pages, salary slips, accounting documents). */
export interface PayrollLinks {
  openCompensation?: (kind?: string, id?: string) => void;
  openRoster?: (kind: string, id: string) => void;
  openAttendance?: (id: string) => void;
  openReceipts?: (options: { batchId: string; employee: unknown }) => void;
  openSlips?: (options: { id?: string; batchId?: string; employeeId?: string }) => void;
  openDocument?: (id: string) => void;
}

type View = { kind: 'batch' | 'release'; id: string } | null;

export function BusinessPayroll({ actor = '', openId, openReleaseId, onProfile, onDenied, links = {} }: {
  /** The signed-in username (business profile `actor_username`): separates preparers from reviewers. */
  actor?: string; openId?: string; openReleaseId?: string;
  onProfile?: (profile: PayrollProfile) => void; onDenied?: () => void; links?: PayrollLinks;
}) {
  const [profile, setProfile] = useState<PayrollProfile | null>(null);
  const [filters, setFilters] = useState({ q: today().slice(0, 7), legacy: false });
  const [draft, setDraft] = useState(filters.q);
  const [cursor, setCursor] = useState('');
  const [batches, setBatches] = useState<{ items: PayrollBatchHeader[]; next?: string | null } | null>(null);
  const [releases, setReleases] = useState<PayrollRelease[]>([]);
  const [view, setView] = useState<View>(openReleaseId ? { kind: 'release', id: openReleaseId } : openId ? { kind: 'batch', id: openId } : null);
  const [form, setForm] = useState<'create' | { adopt: PayrollBatchHeader } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const created = useRef('');

  const load = useCallback(async () => {
    setError('');
    try {
      const p = await payrollProfile();
      setProfile(p); onProfile?.(p);
      const legacy = filters.legacy && p.admin;
      const [b, r] = await Promise.all([listPayrollBatches(filters.q, legacy, cursor), listPayrollReleases(filters.q)]);
      setBatches(b); setReleases(r.items);
    } catch (err) {
      if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied?.();
      setError(message(err, '暂时无法读取工资资料，请刷新后重试。'));
    }
  }, [filters, cursor]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, [load]);

  const open = (next: View) => { setView(next); setNotice(''); };
  const saved = async (next?: View) => { setNotice(SAVED); await load(); if (next !== undefined) setView(next); };

  return (
    <div className="business-payroll">
      {profile && (
        <div className="actions">
          {profile.operator && <button type="button" onClick={() => { setForm('create'); setNotice(''); }}>新建工资准备批次</button>}
          <button type="button" onClick={() => links.openCompensation?.()}>薪资方案与测算</button>
          {profile.admin && (
            <button type="button" onClick={() => { setBatches(null); setCursor(''); setFilters((f) => ({ legacy: !f.legacy, q: f.legacy ? today().slice(0, 7) : '' })); setDraft(filters.legacy ? today().slice(0, 7) : ''); }}>
              {filters.legacy ? '返回公司工资批次' : '核对旧工资批次公司归属'}
            </button>
          )}
        </div>
      )}
      <form className="business-search" aria-label="查询工资资料" onSubmit={(e) => { e.preventDefault(); setCursor(''); setFilters((f) => ({ ...f, q: draft.trim() })); }}>
        <label>月份或编号<input maxLength={160} value={draft} onChange={(e) => setDraft(e.target.value)} /></label>
        <button type="submit">查询工资资料</button>
      </form>
      <p>员工收入、扣款、结算表和原件保留在人事工资资料内。财务只接收另行审批通过的汇总。</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {notice && <p className="note-block" role="status">{notice}</p>}
      {form === 'create' && profile && (
        <CreateBatch profile={profile} onCancel={() => setForm(null)} onCreated={(id) => { created.current = id; }}
          onDone={async () => { setForm(null); await saved({ kind: 'batch', id: created.current }); }} />
      )}
      {form && form !== 'create' && (
        <WriteForm label="核对旧工资批次归属" confirm={CONFIRM} onCancel={() => setForm(null)}
          submit={async (reason) => { await payrollWrite(`/native/${encodeURIComponent(form.adopt.id)}/adopt`, 0, reason, {}); }}
          onDone={async () => { const id = form.adopt.id; setForm(null); setCursor(''); setFilters((f) => ({ ...f, legacy: false })); await saved({ kind: 'batch', id }); }}>
          <p className="business-form-wide">{form.adopt.code} · {form.adopt.period}。请确认原批次属于本公司；历次人员和事项也须已核对公司归属。原工资版本、明细、审批和原件继续保留。</p>
        </WriteForm>
      )}
      {view && profile && (view.kind === 'batch'
        ? <BatchDetail key={'b' + view.id} id={view.id} profile={profile} links={links} onSaved={saved} onOpen={open} onClose={() => setView(null)} />
        : <ReleaseDetail key={'r' + view.id} id={view.id} profile={profile} actor={actor} links={links} onSaved={saved} onOpen={open} onClose={() => setView(null)} />)}
      {batches === null ? <p>正在读取…</p> : (
        <>
          <section className="panel">
            <h2>工资准备与结算核对</h2>
            <table className="business-table"><thead><tr><th>批次编号</th><th>工资月份</th><th>截止日期</th><th>状态</th><th>办理</th></tr></thead><tbody>
              {batches.items.map((x) => (
                <tr key={x.id}><td>{x.code}</td><td>{x.period}</td><td>{x.cutoff_on}</td><td>{NAMES[x.status] ?? '待核对'}</td><td>
                  {filters.legacy
                    ? <button type="button" onClick={() => setForm({ adopt: x })}>核对并归属本公司</button>
                    : <button type="button" onClick={() => open({ kind: 'batch', id: x.id })}>打开批次</button>}
                </td></tr>
              ))}
            </tbody></table>
            {!batches.items.length && <p className="muted">没有记录。</p>}
            {batches.next && <button type="button" onClick={() => setCursor(batches.next!)}>下一页</button>}
          </section>
          {!filters.legacy && (
            <section className="panel">
              <h2>财务汇总与审批</h2>
              <table className="business-table"><thead><tr><th>汇总编号</th><th>工资月份</th><th>收入总额</th><th>扣款</th><th>应付净额</th><th>单位承担部分</th><th>状态</th><th>办理</th></tr></thead><tbody>
                {releases.map((r) => (
                  <tr key={r.id}><td>{r.data.code}</td><td>{r.data.period}</td>
                    <td className="num">{money(r.data.totals.gross)}</td><td className="num">{money(r.data.totals.deductions)}</td><td className="num">{money(r.data.totals.net)}</td>
                    <td className="num">{money(r.data.employer_contribution)}</td><td>{NAMES[r.data.status] ?? '待核对'}</td>
                    <td><button type="button" onClick={() => open({ kind: 'release', id: r.id })}>核对与审批</button></td></tr>
                ))}
              </tbody></table>
            </section>
          )}
        </>
      )}
    </div>
  );
}

function CreateBatch({ profile, onCancel, onCreated, onDone }: { profile: PayrollProfile; onCancel: () => void; onCreated: (id: string) => void; onDone: () => Promise<void> }) {
  // Default to the previous month, cut off on its last day (classic behaviour).
  const [value, setValue] = useState(() => {
    let [y, m] = today().slice(0, 7).split('-').map(Number);
    if (--m === 0) { y--; m = 12; }
    const period = y + '-' + String(m).padStart(2, '0');
    return {
      code: (profile.mode === 'production' ? 'PAY-' : 'TEST-PAY-') + crypto.randomUUID().slice(0, 8), period,
      cutoff_on: period + '-' + String(new Date(y, m, 0).getDate()).padStart(2, '0'), due: today(),
    };
  });
  const set = (k: keyof typeof value) => (e: { target: { value: string } }) => setValue({ ...value, [k]: e.target.value });
  return (
    <WriteForm label="新建工资准备批次" confirm={CONFIRM} onCancel={onCancel} onDone={onDone}
      submit={async (reason) => { const r = await payrollWrite('/native', 0, reason, value); onCreated(r.id); }}>
      <label>工资批次编号<input required maxLength={40} value={value.code} onChange={set('code')} /></label>
      <label>工资月份<input type="month" required value={value.period} onChange={set('period')} /></label>
      <label>人员资料截止日期<input type="date" required value={value.cutoff_on} onChange={set('cutoff_on')} /></label>
      <label>本批办理期限<input type="date" required value={value.due} onChange={set('due')} /></label>
    </WriteForm>
  );
}

type Saved = (next?: View) => Promise<void>;
type BatchForm =
  | { type: 'upload' } | { type: 'report' } | { type: 'native-action'; action: string } | { type: 'release' }
  | { type: 'employee'; id: string } | { type: 'statement'; id: string } | { type: 'time'; id: string } | { type: 'attendance'; id: string }
  | { type: 'compensation-adopt'; id: string; options: PayrollCompensationOption[]; source: string } | { type: 'compensation-detach'; id: string };

function BatchDetail({ id, profile, links, onSaved, onOpen, onClose }: {
  id: string; profile: PayrollProfile; links: PayrollLinks; onSaved: Saved; onOpen: (v: View) => void; onClose: () => void;
}) {
  const [batch, setBatch] = useState<PayrollBatch | null>(null);
  const [reports, setReports] = useState<{ id: string; at: string; source_version: number }[] | null>(null);
  const [form, setForm] = useState<BatchForm | null>(null);
  const [error, setError] = useState('');
  const releaseId = useRef('');

  const load = useCallback(async () => {
    setError('');
    try {
      const b = await getPayrollBatch(id); setBatch(b);
      payrollReports(id).then((r) => setReports(r.items)).catch(() => setReports([]));
    } catch (err) { setError(message(err, '暂时无法读取工资批次，请刷新后重试。')); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  if (!batch) {
    return <section className="panel" aria-label="工资资料">{error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取工资批次…</p>}</section>;
  }
  const row = batch.record, d = row.data, src = batch.current_sources;
  const financialFrozen = batch.releases.some((x) => ['pending', 'approved', 'revocation_pending'].includes(x.data.status));
  const frozen = financialFrozen || batch.salary_slip_lock;
  const editable = !frozen && profile.operator;
  const originals = batch.originals.filter((x): x is { id: string; filename: string; reason: string } => !('error' in x));
  const choices: string[] = editable ? ({
    draft: ['refresh-sources', ...(batch.can_prepare ? ['prepare'] : []), 'cancel'], prepared: [...(batch.can_reconcile ? ['reconcile'] : []), 'reopen', 'cancel'],
    reconciled: ['archive', 'reopen'], archived: ['release-form', 'reopen'],
  } as Record<string, string[]>)[d.status] ?? [] : [];
  const releaseButton = choices.includes('release-form') || (batch.salary_slip_lock && !financialFrozen && profile.operator && d.status === 'archived');
  const base = `/native/${encodeURIComponent(row.id)}`;
  const done = async () => { setForm(null); await onSaved(); await load(); };

  const adopt = async (employeeId: string) => {
    setError('');
    try {
      const r = await payrollCompensationOptions(row.id, employeeId);
      if (r.batch_version !== row.version) { await load(); throw new ApiError('本批资料已有变化，请按当前资料重新办理。', 409); }
      if (!r.items.length) throw new ApiError('本月暂无可采用的核准测算。请先在薪资方案与测算中完成独立核准，并检查同月其他工资批次。', 409);
      setForm({ type: 'compensation-adopt', id: employeeId, options: r.items, source: r.source_fingerprint });
    } catch (err) { setError(message(err, '暂时无法读取核准测算，请刷新后重试。')); }
  };

  return (
    <section className="panel" aria-label={'工资资料 ' + d.code}>
      <h3>工资资料 · {d.code}</h3>
      <div className="actions">
        {editable && ['draft', 'prepared'].includes(d.status) && <button type="button" onClick={() => setForm({ type: 'upload' })}>上传工资或结算原件</button>}
        {choices.filter((x) => x !== 'release-form').map((x) => <button key={x} type="button" onClick={() => setForm({ type: 'native-action', action: x })}>{ACTIONS[x]}</button>)}
        {releaseButton && <button type="button" onClick={() => setForm({ type: 'release' })}>编制财务汇总</button>}
        <button type="button" onClick={() => setForm({ type: 'report' })}>保存Excel与中文报告</button>
        <button type="button" className="quiet" onClick={onClose}>返回列表</button>
      </div>
      <p>{d.period} · {d.code} · {NAMES[d.status]}</p>
      {financialFrozen && <p>本批已有待审批或已批准财务汇总。更正前先撤回或撤销汇总；如已入账，还须先处理相关资金和费用凭证。</p>}
      {batch.salary_slip_lock && <p>本批已有待发布或有效工资条。修改原批次前，先撤回发布审批或核准作废；原工资条和报告继续保留。</p>}
      <p>收入总额 {money(batch.totals.gross)} 元 · 扣款 {money(batch.totals.deductions)} 元 · 净额 {money(batch.totals.net)} 元</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {form && (
        <BatchWrite form={form} batch={batch} originals={originals} onCancel={() => setForm(null)}
          onCreatedRelease={(rid) => { releaseId.current = rid; }}
          onDone={form.type === 'release' ? async () => { setForm(null); await onSaved({ kind: 'release', id: releaseId.current }); } : done} base={base} />
      )}
      {(batch.problems.length > 0 || batch.differences.length > 0) && (
        <section><h4>待核对事项</h4><ul>
          {[...batch.problems, ...batch.differences.map((x) => (x.name ? x.name + '：' : '') + x.message)].map((x, i) => <li key={i}>{x}</li>)}
        </ul></section>
      )}
      <h4>本轮员工</h4>
      <table className="business-table"><thead><tr><th>员工编号</th><th>员工</th><th>纳入本轮</th><th>收入与扣款</th><th>结算表</th></tr></thead><tbody>
        {src.employees.map((person) => {
          const item = d.employees[person.id], amount = batch.amounts.find((x) => x.employee_id === person.id);
          return (
            <tr key={person.id}><td>{person.data.code}</td><td>{person.data.name}</td><td>{item ? (item.included ? '纳入' : '不纳入') : '未核对'}</td>
              <td>
                {amount && <span>收入 {money(amount.gross)} · 扣款 {money(amount.deductions)} · 净额 {money(amount.net)}</span>}
                {item?.compensation && <button type="button" onClick={() => links.openCompensation?.('calculation', item.compensation!.calculation_id)}>查看核准测算</button>}
                {editable && d.status === 'draft' && (item?.compensation
                  ? <button type="button" onClick={() => setForm({ type: 'compensation-detach', id: person.id })}>解除采用</button>
                  : <>
                    <button type="button" onClick={() => setForm({ type: 'employee', id: person.id })}>人工核对明细</button>
                    {!item?.included && <button type="button" onClick={() => void adopt(person.id)}>采用核准测算</button>}
                  </>)}
              </td>
              <td>{editable && d.status === 'prepared' && item?.included
                ? <button type="button" onClick={() => setForm({ type: 'statement', id: person.id })}>核对独立结算表</button>
                : (d.statements[person.id] ? '已填写' : '—')}</td>
            </tr>
          );
        })}
      </tbody></table>
      <h4>工资条编制与发布</h4>
      {profile.operator && d.status === 'archived' && (
        <table className="business-table"><thead><tr><th>工号</th><th>员工</th><th>编制</th></tr></thead><tbody>
          {src.employees.filter((x) => d.employees[x.id]?.included).map((x) => (
            <tr key={x.id}><td>{x.data.code}</td><td>{x.data.name}</td><td>
              <button type="button" onClick={() => links.openSlips?.({ batchId: row.id, employeeId: x.id })}>编制本员工工资条</button>
              <button type="button" onClick={() => links.openReceipts?.({ batchId: row.id, employee: x })}>登记个人发生与预扣</button>
            </td></tr>
          ))}
        </tbody></table>
      )}
      <table className="business-table"><thead><tr><th>工资条编号</th><th>当前状态</th><th>查看</th></tr></thead><tbody>
        {(batch.salary_slips ?? []).map((x) => (
          <tr key={x.id}><td>{x.code}</td><td>{SLIP_STATES[x.status]}</td><td><button type="button" onClick={() => links.openSlips?.({ id: x.id })}>打开工资条</button></td></tr>
        ))}
      </tbody></table>
      <h4>人事事项参考</h4>
      <table className="business-table"><thead><tr><th>事项</th><th>可参考</th><th>本轮处理</th><th>办理</th></tr></thead><tbody>
        {src.time_items.map((x) => {
          const item = d.time_items[x.record.id];
          return (
            <tr key={x.record.id}><td>{x.record.data.code}</td><td>{x.usable ? '可参考' : '须先核对实际结果'}</td><td>{item ? (item.included ? '纳入参考' : '不纳入') : '未核对'}</td>
              <td>{editable && d.status === 'draft' ? <button type="button" onClick={() => setForm({ type: 'time', id: x.record.id })}>核对参考方式</button> : '—'}</td></tr>
          );
        })}
      </tbody></table>
      <h4>已核准排班计划参考</h4>
      <p>同日有单日调班时，按核准的单日安排核对；实际出勤仍需另行核对。</p>
      <table className="business-table"><thead><tr><th>计划编号</th><th>采用版本</th><th>参考日期</th><th>周排班</th><th>班次</th><th>原计划</th></tr></thead><tbody>
        {(src.roster_items ?? []).map((x, i) => (
          <tr key={x.plan_id + i}><td>{x.code}</td><td className="num">{x.version}</td><td>{x.effective_starts_on} 至 {x.effective_ends_on}</td>
            <td>{x.schedule?.name || '单日调班'}</td><td>{x.shift?.name || '休息安排'}</td>
            <td>{profile.roster_access ? <button type="button" onClick={() => links.openRoster?.(x.kind, x.plan_id)}>查看原计划</button> : '按原计划核对'}</td></tr>
        ))}
      </tbody></table>
      <h4>日考勤核对参考</h4>
      <p>逐项确认纳入或排除。工作分钟、短缺和候选加班作为核对事实，不自动换算工资；未登记日期不会推定出勤。</p>
      <table className="business-table"><thead><tr><th>员工与工作日</th><th>核准版本</th><th>工作分钟</th><th>当前依据</th><th>本轮处理</th><th>办理</th></tr></thead><tbody>
        {(src.attendance_items ?? []).map((x) => {
          const item = d.attendance_inputs?.[x.attendance_id];
          return (
            <tr key={x.attendance_id}><td>{x.code}</td><td className="num">{x.approved_version ?? '尚未核准'}</td><td className="num">{x.metrics?.worked_minutes ?? '不适用'}</td>
              <td>{x.source_error || (x.usable ? '已核准且当前依据一致' : '尚未核准或依据待重核')}</td><td>{item ? (item.included ? '纳入参考' : '不纳入') : '未核对'}</td>
              <td>
                {editable && d.status === 'draft' && <button type="button" onClick={() => setForm({ type: 'attendance', id: x.attendance_id })}>核对参考方式</button>}
                {profile.roster_access && <button type="button" onClick={() => links.openAttendance?.(x.attendance_id)}>查看原日记录</button>}
              </td></tr>
          );
        })}
      </tbody></table>
      <h4>工资与结算原件</h4>
      <ul>{batch.originals.map((x) => ('error' in x
        ? <li key={x.id}>{x.error}</li>
        : <li key={x.id}><a href={payrollOriginalUrl(row.id, x.id)}>{x.filename}</a> · {x.reason}</li>))}</ul>
      <h4>财务汇总记录</h4>
      <table className="business-table"><thead><tr><th>汇总单</th><th>状态</th><th>打开</th></tr></thead><tbody>
        {batch.releases.map((r) => (
          <tr key={r.id}><td>{r.data.code}</td><td>{NAMES[r.data.status]}</td><td><button type="button" onClick={() => onOpen({ kind: 'release', id: r.id })}>查看</button></td></tr>
        ))}
      </tbody></table>
      <h4>办理历史</h4>
      <table className="business-table"><thead><tr><th>日期</th><th>办理事项</th><th>经办人</th><th>说明</th></tr></thead><tbody>
        {d.history.map((x, i) => (
          <tr key={i}><td>{x.at || x.on}</td><td>{HISTORY[x.action] ?? '资料办理'}</td><td>{x.actor_identity?.display_name || x.actor}</td><td>{x.note}</td></tr>
        ))}
      </tbody></table>
      <h4>历史薪资报告</h4>
      {reports === null ? <p>正在读取历史报告…</p> : (
        <table className="business-table"><thead><tr><th>保存时间</th><th>原批次版本</th><th>下载</th></tr></thead><tbody>
          {reports.map((x) => (
            <tr key={x.id}><td>{x.at}</td><td className="num">{x.source_version}</td>
              <td><a href={payrollReportUrl(row.id, x.id, 'xlsx')}>Excel</a> · <a href={payrollReportUrl(row.id, x.id, 'html')}>中文报告</a></td></tr>
          ))}
        </tbody></table>
      )}
    </section>
  );
}

const blankLine = (): PayrollLine => ({ label: '', category: 'earning', amount: '0.00', original_id: '', reference: '' });

function Included({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <label>本轮参考方式<select required value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="yes">纳入工资准备参考</option><option value="no">本轮不纳入参考</option>
    </select></label>
  );
}

function BatchWrite({ form, batch, originals, base, onCancel, onDone, onCreatedRelease }: {
  form: BatchForm; batch: PayrollBatch; originals: { id: string; filename: string }[]; base: string;
  onCancel: () => void; onDone: () => Promise<void>; onCreatedRelease: (id: string) => void;
}) {
  const row = batch.record, d = row.data, source = batch.current_sources.fingerprint;
  const person = 'id' in form ? batch.current_sources.employees.find((x) => x.id === form.id) : undefined;
  const item = 'id' in form ? d.employees[form.id] : undefined;
  const [file, setFile] = useState<File | null>(null);
  const [included, setIncluded] = useState(() => {
    if (form.type === 'employee') return item?.included === false ? 'no' : 'yes';
    if (form.type === 'time') return d.time_items[form.id]?.included ? 'yes' : 'no';
    if (form.type === 'attendance') return d.attendance_inputs?.[form.id]?.included ? 'yes' : 'no';
    return 'yes';
  });
  const [lines, setLines] = useState<PayrollLine[]>(() => (form.type === 'employee' && item?.lines?.length ? item.lines.map((x) => ({ ...x })) : [blankLine()]));
  const old = form.type === 'statement' ? d.statements[form.id] ?? {} : {};
  const [statement, setStatement] = useState({ gross: old.gross ?? '', deductions: old.deductions ?? '', net: old.net ?? '', original_id: old.original_id ?? '', reference: old.reference ?? '' });
  const [calculation, setCalculation] = useState('');
  const [release, setRelease] = useState({ withheld: '', expense_reduction: '', other_deductions: '', other_original_id: '', employer_contribution: '0.00', employer_original_id: '' });

  let label = '', fields: ReactNode = null, submit: (reason: string) => Promise<void>;
  const post = (path: string, f: Record<string, unknown>, version = row.version) => async (reason: string) => { await payrollWrite(base + path, version, reason, f); };
  switch (form.type) {
    case 'upload':
      label = '保存工资原件';
      fields = <label>工资或独立结算原件<input type="file" accept=".pdf,.png,.jpg,.jpeg,.txt,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>;
      submit = async (reason) => { if (!file) throw new ApiError('请选择原件。', 0); await uploadPayrollOriginal(row.id, file, row.version, reason); };
      break;
    case 'report':
      label = '保存薪资核对报告';
      fields = <p className="business-form-wide">按当前工资准备和结算核对资料保存新报告，包含原单、计入依据、排除原因和历史；原报告继续保留。</p>;
      submit = post('/reports', {});
      break;
    case 'native-action':
      label = ACTIONS[form.action];
      fields = <p className="business-form-wide">将保存“{ACTIONS[form.action]}”的本轮结果，原明细和历史继续保留。</p>;
      submit = post('/actions/' + form.action, FINGERPRINT_ACTIONS.includes(form.action) ? { source_fingerprint: source } : {});
      break;
    case 'employee': {
      label = '核对员工收入与扣款';
      const set = (i: number, k: keyof PayrollLine) => (e: { target: { value: string } }) => setLines(lines.map((x, j) => (j === i ? { ...x, [k]: e.target.value } : x)));
      fields = (
        <>
          <p className="business-form-wide">{person?.data.name} · {person?.data.code}</p>
          <label>是否纳入本轮<select value={included} onChange={(e) => setIncluded(e.target.value)}>
            <option value="yes">纳入，填写收入与扣款</option><option value="no">本轮不纳入</option>
          </select></label>
          {included === 'yes' && (
            <div className="business-form-wide">
              {lines.map((x, i) => (
                <fieldset key={i} aria-label={'收入或扣款明细 ' + (i + 1)}><legend>收入或扣款明细</legend><div className="business-form-grid">
                  <label>项目名称<input required minLength={2} maxLength={100} value={x.label} onChange={set(i, 'label')} /></label>
                  <label>类别<select required value={x.category} onChange={set(i, 'category')}><option value="earning">收入</option><option value="deduction">扣款</option></select></label>
                  <label>金额（元）<input type="number" min="0" step="0.01" required value={x.amount} onChange={set(i, 'amount')} /></label>
                  <label>本项原件<select required value={x.original_id} onChange={set(i, 'original_id')}>
                    <option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}
                  </select></label>
                  <label>依据参考<input required minLength={2} maxLength={200} value={x.reference} onChange={set(i, 'reference')} /></label>
                </div>
                <button type="button" onClick={() => setLines(lines.filter((_, j) => j !== i))}>移除此项</button></fieldset>
              ))}
              <button type="button" onClick={() => setLines([...lines, blankLine()])}>增加收入或扣款</button>
            </div>
          )}
        </>
      );
      submit = post('/employees/' + encodeURIComponent(form.id), { included: included === 'yes', source_fingerprint: source, lines: included === 'yes' ? lines : [] });
      break;
    }
    case 'statement': {
      label = '核对独立结算表';
      // A settlement sheet must be a different original from the ones used as income/deduction evidence.
      const used = new Set(Object.values(d.employees).flatMap((x) => x.lines.map((y) => y.original_id)));
      const set = (k: keyof typeof statement) => (e: { target: { value: string } }) => setStatement({ ...statement, [k]: e.target.value });
      fields = (
        <>
          <label>独立结算表收入（元）<input type="number" min="0" step="0.01" required value={statement.gross} onChange={set('gross')} /></label>
          <label>独立结算表扣款（元）<input type="number" min="0" step="0.01" required value={statement.deductions} onChange={set('deductions')} /></label>
          <label>独立结算表净额（元）<input type="number" min="0" step="0.01" required value={statement.net} onChange={set('net')} /></label>
          <label>独立结算表原件<select required value={statement.original_id} onChange={set('original_id')}>
            <option value="">请选择</option>{originals.filter((o) => !used.has(o.id)).map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}
          </select></label>
          <label>结算依据参考<input required minLength={2} maxLength={200} value={statement.reference} onChange={set('reference')} /></label>
        </>
      );
      submit = post('/statements/' + encodeURIComponent(form.id), { ...statement, source_fingerprint: source });
      break;
    }
    case 'time':
      label = '核对人事事项参考';
      fields = <Included value={included} onChange={setIncluded} />;
      submit = post('/time-items/' + encodeURIComponent(form.id), { included: included === 'yes', source_fingerprint: source });
      break;
    case 'attendance':
      label = '核对日考勤参考方式';
      fields = <Included value={included} onChange={setIncluded} />;
      submit = post('/attendance-items/' + encodeURIComponent(form.id), { included: included === 'yes', source_fingerprint: source });
      break;
    case 'compensation-adopt': {
      label = '采用核准工资测算';
      fields = (
        <>
          <label className="business-form-wide">选择已核准的本月测算<select required value={calculation} onChange={(e) => setCalculation(e.target.value)}>
            <option value="">请选择</option>
            {form.options.map((x) => (
              <option key={x.id} value={x.id}>{x.code} · {x.name} · 收入 {money(x.totals.gross)} · 扣款 {money(x.totals.deductions)} · 净额 {money(x.totals.net)} 元</option>
            ))}
          </select></label>
          <p className="business-form-wide">采用收入与员工扣款，并保留分段、个税、单位承担和绩效依据。独立结算表仍需另行核对。</p>
        </>
      );
      submit = async (reason) => {
        const selected = form.options.find((x) => x.id === calculation);
        if (!selected) throw new ApiError('请选择本员工本月的核准测算。', 0);
        await payrollWrite(`${base}/employees/${encodeURIComponent(form.id)}/compensation/adopt`, row.version, reason, {
          calculation_id: selected.id, approved_version: selected.approved_version, approved_sha256: selected.approved_sha256, source_fingerprint: form.source,
        });
      };
      break;
    }
    case 'compensation-detach':
      label = '解除工资测算采用';
      fields = <p className="business-form-wide">解除采用后，本员工本轮暂不计入。原测算、金额、采用依据与更正记录继续保留；重新采用须再次核对当前版本。</p>;
      submit = post(`/employees/${encodeURIComponent(form.id)}/compensation/detach`, { source_fingerprint: source });
      break;
    case 'release':
    default:
      label = '编制财务汇总';
      fields = <ReleaseFields batch={batch} originals={originals} value={release} onChange={setRelease} />;
      submit = async (reason) => {
        const r = await payrollWrite('/releases', 0, reason, releaseBody(row.id, row.version, release));
        onCreatedRelease(r.id);
      };
  }
  return <WriteForm label={label} confirm={CONFIRM} submit={submit} onCancel={onCancel} onDone={onDone}>{fields}</WriteForm>;
}

type ReleaseValue = { withheld: string; expense_reduction: string; other_deductions: string; other_original_id: string; employer_contribution: string; employer_original_id: string };
const releaseBody = (batchId: string, batchVersion: number, v: ReleaseValue) => ({
  batch_id: batchId, batch_version: batchVersion, withheld: v.withheld, expense_reduction: v.expense_reduction, other_deductions: v.other_deductions,
  employer_contribution: v.employer_contribution, employer_original_id: v.employer_original_id || null, other_original_id: v.other_original_id || null,
});

function ReleaseFields({ batch, originals, value, onChange }: {
  batch: PayrollBatch; originals: { id: string; filename: string }[]; value: ReleaseValue; onChange: (v: ReleaseValue) => void;
}) {
  const set = (k: keyof ReleaseValue) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  const b = batch.record.data;
  const pick = (label: string, k: 'other_original_id' | 'employer_original_id') => (
    <label>{label}<select value={value[k]} onChange={set(k)}><option value="">请选择</option>{originals.map((o) => <option key={o.id} value={o.id}>{o.filename}</option>)}</select></label>
  );
  return (
    <>
      <p className="business-form-wide">工资批次：{b.code} · {b.period} · 收入 {money(batch.totals.gross)} 元 · 扣款 {money(batch.totals.deductions)} 元 · 净额 {money(batch.totals.net)} 元</p>
      <label>代扣待缴金额（元）<input type="number" min="0" step="0.01" required value={value.withheld} onChange={set('withheld')} /></label>
      <label>减少费用的扣款（元）<input type="number" min="0" step="0.01" required value={value.expense_reduction} onChange={set('expense_reduction')} /></label>
      <label>其他扣款待结算（元）<input type="number" min="0" step="0.01" required value={value.other_deductions} onChange={set('other_deductions')} /></label>
      {pick('其他扣款分类的原件依据', 'other_original_id')}
      <label>单位承担部分（元）<input type="number" min="0" step="0.01" required value={value.employer_contribution} onChange={set('employer_contribution')} /></label>
      {pick('单位承担部分的原件依据', 'employer_original_id')}
      <p className="business-form-wide">三类扣款合计须等于原批次扣款。借款扣回等先保留为待结算，不直接减少工资费用，也不自动核销借款；财务端仅获得核准汇总。</p>
    </>
  );
}

function ReleaseDetail({ id, profile, actor, links, onSaved, onOpen, onClose }: {
  id: string; profile: PayrollProfile; actor: string; links: PayrollLinks; onSaved: Saved; onOpen: (v: View) => void; onClose: () => void;
}) {
  const [data, setData] = useState<Awaited<ReturnType<typeof getPayrollRelease>> | null>(null);
  const [action, setAction] = useState('');
  const [edit, setEdit] = useState<{ batch: PayrollBatch; value: ReleaseValue } | null>(null);
  const [previous, setPrevious] = useState<number | null>(null);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setError('');
    try { setData(await getPayrollRelease(id)); } catch (err) { setError(message(err, '暂时无法读取财务汇总，请刷新后重试。')); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);

  if (!data) return <section className="panel" aria-label="工资财务汇总">{error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取财务汇总…</p>}</section>;
  const r = data.record, d = r.data, own = d.created_by.username === actor;
  const participants = new Set([d.created_by.username, d.submitted_by?.username, d.revocation_requested_by?.username, ...d.private_contributors]);
  const canReview = profile.reviewer && !participants.has(actor);
  let available: string[] = [];
  if (['draft', 'returned'].includes(d.status) && own && profile.operator) available = ['edit', 'submit', 'cancel'];
  else if (d.status === 'pending') available = [...(own && profile.operator ? ['withdraw'] : []), ...(canReview ? ['approve', 'return'] : [])];
  else if (d.status === 'approved' && profile.operator) available = ['request_revoke'];
  else if (d.status === 'revocation_pending' && canReview) available = ['approve_revoke', 'reject_revoke'];

  const startEdit = async () => {
    setError('');
    try {
      const batch = await getPayrollBatch(d.batch_id);
      setEdit({ batch, value: {
        withheld: d.withheld ?? '', expense_reduction: d.expense_reduction ?? '', other_deductions: d.other_deductions ?? '', other_original_id: d.other_original_id ?? '',
        employer_contribution: d.employer_contribution ?? '0.00', employer_original_id: d.employer_original_id ?? '',
      } });
      setAction('');
    } catch (err) { setError(message(err, '暂时无法读取原工资批次，请刷新后重试。')); }
  };
  const done = async () => { setAction(''); setEdit(null); await onSaved(); await load(); };

  return (
    <section className="panel" aria-label={'工资财务汇总 ' + d.code}>
      <h3>工资财务汇总 · {d.code}</h3>
      <div className="actions">
        {available.map((x) => (
          <button key={x} type="button" onClick={() => (x === 'edit' ? void startEdit() : (setEdit(null), setAction(x)))}>{ACTIONS[x]}</button>
        ))}
        <button type="button" onClick={() => onOpen({ kind: 'batch', id: d.batch_id })}>查看原工资批次</button>
        <button type="button" className="quiet" onClick={onClose}>返回列表</button>
      </div>
      <p>{d.code} · {d.period} · {NAMES[d.status]}</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {action && (
        <WriteForm label={ACTIONS[action]} confirm={CONFIRM} onCancel={() => setAction('')} onDone={done}
          submit={async (reason) => { await payrollWrite(`/releases/${encodeURIComponent(r.id)}/actions/${action}`, r.version, reason, {}); }}>
          <p className="business-form-wide">办理“{ACTIONS[action]}”。经办人和工资准备人不能审批本汇总，原审批和历史继续保留。</p>
        </WriteForm>
      )}
      {edit && (
        <WriteForm label="修改财务汇总" confirm={CONFIRM} onCancel={() => setEdit(null)} onDone={done}
          submit={async (reason) => {
            await payrollWrite(`/releases/${encodeURIComponent(r.id)}/actions/edit`, r.version, reason,
              releaseBody(edit.batch.record.id, edit.batch.record.version, edit.value));
          }}>
          <ReleaseFields batch={edit.batch} value={edit.value} onChange={(value) => setEdit({ ...edit, value })}
            originals={edit.batch.originals.filter((x): x is { id: string; filename: string; reason: string } => !('error' in x))} />
        </WriteForm>
      )}
      <ReleaseAmounts d={d} />
      {data.accounting?.data.active && (
        <p>本汇总已经入账：{data.accounting.data.document_code} <button type="button" onClick={() => links.openDocument?.(data.accounting!.data.document_id)}>查看费用凭证</button></p>
      )}
      {d.other_original_id && <p>其他扣款分类依据：<a href={payrollOriginalUrl(d.batch_id, d.other_original_id)}>下载本批核对原件</a></p>}
      <p>编制人：{d.created_by.display_name} · {d.reason}</p>
      {d.approval && <p>审批人：{d.approval.display_name} · {d.approved_on}</p>}
      <h4>修改与审批历史</h4>
      <table className="business-table"><thead><tr><th>时间</th><th>事项</th><th>办理人</th><th>原因</th><th>修改前汇总</th></tr></thead><tbody>
        {d.history.map((h, i) => (
          <tr key={i}><td>{h.at}</td><td>{ACTIONS[h.action] ?? '汇总变更'}</td><td>{h.actor.display_name}</td><td>{h.reason}</td>
            <td><button type="button" aria-expanded={previous === i} onClick={() => setPrevious(previous === i ? null : i)}>查看修改前内容</button></td></tr>
        ))}
      </tbody></table>
      {previous !== null && d.history[previous] && (
        <section aria-label="修改前财务汇总">
          <h4>修改前财务汇总 · 第 {d.history[previous].previous_version} 版</h4>
          <p>{d.history[previous].previous.code} · {d.history[previous].previous.period} · {NAMES[d.history[previous].previous.status]}</p>
          <ReleaseAmounts d={d.history[previous].previous} short />
        </section>
      )}
    </section>
  );
}

function ReleaseAmounts({ d, short = false }: { d: PayrollReleaseData; short?: boolean }) {
  const rows: [string, string | undefined][] = [
    [short ? '收入' : '收入总额', d.totals.gross], [short ? '扣款' : '原批次扣款', d.totals.deductions], [short ? '净额' : '应付工资净额', d.totals.net],
    ['代扣待缴', d.withheld], [short ? '减少费用' : '减少费用扣款', d.expense_reduction],
    ...('other_deductions' in d ? [['其他扣款待结算', d.other_deductions] as [string, string | undefined]] : []),
    [short ? '单位承担' : '单位承担部分', d.employer_contribution],
  ];
  return (
    <table className="business-table"><thead><tr><th>项目</th><th>金额（元）</th></tr></thead><tbody>
      {rows.map(([n, v]) => <tr key={n}><td>{n}</td><td className="num">{money(v)}</td></tr>)}
    </tbody></table>
  );
}
