import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  ApiError, contractCatalog, getObligation, legacyObligations, listObligations, obligationCashOptions, obligationOriginalUrl, obligationProfile,
  obligationReports, obligationReportUrl, obligationWrite, uploadObligationOriginal,
  type CashOption, type ContractOption, type LegacyObligation, type ObligationDetail, type ObligationHeader, type ObligationProfile, type ObligationTerm,
} from '../lib/api';
import { money } from './BusinessDocuments';
import { message, WriteForm } from './PeopleTime';

/** 业务办理 · 公司往来与履约 (replaces web/office_obligations.js). Hosted by office_business.js in #business-body. */
export const STATES: Record<string, string> = { draft: '待核对', active: '办理中', closed: '已结清', cancelled: '已取消' };
export const ACTIONS: Record<string, string> = {
  confirm: '审批确认', amend: '核对或更正约定', settle: '关联实际收付款', release: '解除原资金归属', followup: '记录跟进', close: '确认结清', reopen: '审批重开',
  cancel: '取消错误登记',
};
const CASH_DIRECTIONS: Record<string, string> = { payment: '付款', receipt: '收款', refund_in: '付款收回', refund_out: '退回收款' };
const ACCOUNTING_KINDS: Record<string, string> = { erp_service_accrual: '履约', erp_obligation_posting: '资金', erp_obligation_noncash: '非现金差额' };
const CONFIRM = '我已核对本次原单、金额与办理内容';
const SAVED = '本次往来办理已保存，原单与历史继续保留。';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const newKey = () => crypto.randomUUID().replaceAll('-', '');
const direction = (d: string) => (d === 'payable' ? '应付' : '应收');

/** Links that leave this tab: accounting documents and the classic business forms. */
export interface ObligationLinks {
  openDocument?: (id: string) => void;
  /** Opens a classic business form: obligation_conclusion, service_accrual or obligation_cash. */
  openForm?: (kind: string, options: { sourceId: string; allocationId?: string }) => void;
}

const isOperator = (p: ObligationProfile) => p.roles.some((x) => ['ADMIN', 'OPERATOR'].includes(x));
const isAdmin = (p: ObligationProfile) => p.roles.includes('ADMIN');

function Table({ head, children, empty }: { head: string[]; children: ReactNode[]; empty?: boolean }) {
  return (
    <>
      <table className="business-table"><thead><tr>{head.map((h) => <th key={h}>{h}</th>)}</tr></thead><tbody>{children}</tbody></table>
      {empty && <p className="muted">没有记录。</p>}
    </>
  );
}

export function BusinessObligations({ openId, onProfile, onDenied, links = {} }: {
  openId?: string; onProfile?: (profile: ObligationProfile) => void; onDenied?: () => void; links?: ObligationLinks;
}) {
  const [profile, setProfile] = useState<ObligationProfile | null>(null);
  const [filters, setFilters] = useState({ q: '', status: '' });
  const [draft, setDraft] = useState(filters);
  const [cursor, setCursor] = useState('');
  const [list, setList] = useState<{ items: ObligationHeader[]; next?: string | null } | null>(null);
  const [view, setView] = useState<string | null>(openId ?? null);
  const [form, setForm] = useState<'create' | { legacy: LegacyObligation[] } | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setError('');
    try {
      const p = await obligationProfile();
      setProfile(p); onProfile?.(p);
      setList(await listObligations(filters.q, filters.status, cursor));
    } catch (err) {
      if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied?.();
      setError(message(err, '暂时无法读取公司往来，请刷新后重试。'));
    }
  }, [filters, cursor]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, [load]);

  const saved = async (id?: string) => { setNotice(SAVED); await load(); if (id) setView(id); };
  const openLegacy = async () => {
    setError('');
    try { setForm({ legacy: (await legacyObligations(filters.q)).items }); } catch (err) { setError(message(err)); }
  };

  return (
    <div className="business-obligations">
      {profile && (isOperator(profile) || isAdmin(profile)) && (
        <div className="actions">
          {isOperator(profile) && <button type="button" onClick={() => { setForm('create'); setNotice(''); }}>登记公司往来</button>}
          {isAdmin(profile) && <button type="button" onClick={() => void openLegacy()}>分配旧往来</button>}
        </div>
      )}
      <form className="business-search" aria-label="查询公司往来" onSubmit={(e) => { e.preventDefault(); setCursor(''); setFilters({ q: draft.q.trim(), status: draft.status }); }}>
        <label>编号、对方或事项<input maxLength={160} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} /></label>
        <label>状态<select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
          <option value="">全部</option>{Object.entries(STATES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select></label>
        <button type="submit">查询</button>
      </form>
      <p>这里核对合同或本地依据的约定分期、实际收付款和跟进。收入、费用及相应应收应付须在实际履约后另行核准入账。</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {notice && <p className="note-block" role="status">{notice}</p>}
      {form === 'create' && profile && (
        <EditForm profile={profile} onCancel={() => setForm(null)} onDone={async (id) => { setForm(null); await saved(id); }} />
      )}
      {form && form !== 'create' && <AdoptForm legacy={form.legacy} onCancel={() => setForm(null)} onDone={async (id) => { setForm(null); await saved(id); }} />}
      {view && profile && (
        <Detail key={view} id={view} profile={profile} links={links} onSaved={saved} onClose={() => setView(null)} />
      )}
      {list === null ? <p>正在读取…</p> : (
        <section className="panel">
          <h2>公司往来与履约</h2>
          <Table head={['编号', '事项', '对方', '方向', '约定总额', '状态', '经办人', '办理']} empty={!list.items.length}>
            {list.items.map((x) => (
              <tr key={x.id}><td>{x.code}</td><td>{x.title}</td><td>{x.party}</td><td>{direction(x.direction)}</td><td className="num">{money(x.amount)}</td>
                <td>{STATES[x.status]}</td><td>{x.owner.display_name}</td>
                <td><button type="button" onClick={() => { setView(x.id); setNotice(''); }}>查看与办理</button></td></tr>
            ))}
          </Table>
          {list.next && <button type="button" onClick={() => setCursor(list.next!)}>下一页</button>}
        </section>
      )}
    </div>
  );
}

function AdoptForm({ legacy, onCancel, onDone }: { legacy: LegacyObligation[]; onCancel: () => void; onDone: (id: string) => Promise<void> }) {
  const [choice, setChoice] = useState('');
  const [share, setShare] = useState(false);
  return (
    <WriteForm label="分配旧公司往来" confirm={CONFIRM} onCancel={onCancel} onDone={() => onDone(choice)}
      submit={async (reason) => {
        const row = legacy.find((x) => x.id === choice);
        if (!row) throw new ApiError('请选择已核对的旧记录。', 0);
        await obligationWrite(`/${encodeURIComponent(row.id)}/adopt`, row.version, reason, { share_contract_summary: share });
      }}>
      <label className="business-form-wide">核对后分配给当前公司办理的旧记录<select required value={choice} onChange={(e) => setChoice(e.target.value)}>
        <option value="">请选择</option>{legacy.map((x) => <option key={x.id} value={x.id}>{x.code} · {x.party} · {money(x.amount)} 元</option>)}
      </select></label>
      <label className="check-row business-form-wide"><input type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} />涉及合同时，我已核对原合同，向本单财务办理人员提供必要摘要</label>
    </WriteForm>
  );
}

type FormKind = { kind: 'amend' } | { kind: 'action'; action: string; allocationId?: string } | { kind: 'upload' } | { kind: 'report' };

function Detail({ id, profile, links, onSaved, onClose }: {
  id: string; profile: ObligationProfile; links: ObligationLinks; onSaved: (id?: string) => Promise<void>; onClose: () => void;
}) {
  const [result, setResult] = useState<ObligationDetail | null>(null);
  const [reports, setReports] = useState<{ id: string; at: string; source_version: number }[] | null>(null);
  const [form, setForm] = useState<FormKind | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    setError('');
    try {
      const r = await getObligation(id); setResult(r);
      setReports((await obligationReports(id)).items);
    } catch (err) { setError(message(err, '暂时无法读取公司往来，请刷新后重试。')); }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  if (!result) return <section className="panel">{error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取…</p>}</section>;

  const r = result.obligation, d = r.data, f = d.facts, operator = isOperator(profile);
  const own = result.owner.actor === profile.username, review = profile.roles.includes('REVIEWER') && !own;
  const done = async (next?: string) => { setForm(null); await onSaved(next); await load(); };
  const act = (action: string, allocationId?: string) => setForm({ kind: 'action', action, allocationId });
  const buttons: ReactNode[] = [];
  const add = (label: string, onClick: () => void) => buttons.push(<button key={label} type="button" onClick={onClick}>{label}</button>);
  if (operator && d.status !== 'cancelled') add('补充原件', () => setForm({ kind: 'upload' }));
  if (d.status === 'draft' && operator && own) { add('修改约定', () => setForm({ kind: 'amend' })); add('取消错误登记', () => act('cancel')); }
  if (d.status === 'draft' && review) add('审批确认', () => act('confirm'));
  if (d.status === 'active') {
    if (review && !result.accounting_locked) { add('重新核对或更正约定', () => setForm({ kind: 'amend' })); add('取消错误登记', () => act('cancel')); }
    if (operator) {
      const actions = result.final_conclusion_id ? ['followup', 'close'] : f.basis_kind === 'purchase' ? ['settle', 'followup', 'close'] : ['settle', 'followup'];
      actions.forEach((x) => add(ACTIONS[x], () => act(x)));
    }
    if (operator && f.basis_kind !== 'purchase' && !result.final_conclusion_id) {
      add('登记本次实际履约', () => links.openForm?.('service_accrual', { sourceId: r.id }));
      add('取消未履行余量或最终结清', () => links.openForm?.('obligation_conclusion', { sourceId: r.id }));
    }
  }
  if (d.status === 'closed' && review) add('审批重开', () => act('reopen'));
  add('保存Excel与中文报告', () => setForm({ kind: 'report' }));
  const differences = result.noncash_documents ?? [];
  const docButton = (documentId: string, label: string) => <button type="button" onClick={() => links.openDocument?.(documentId)}>{label}</button>;

  return (
    <section className="panel" aria-label={'公司往来 · ' + f.code}>
      <div className="actions">{buttons}<button type="button" className="quiet" onClick={onClose}>返回列表</button></div>
      <h3>{f.code} · {f.title}</h3>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {form?.kind === 'amend' && <EditForm profile={profile} detail={result} onCancel={() => setForm(null)} onDone={done} />}
      {form?.kind === 'action' && <ActionForm profile={profile} detail={result} action={form.action} allocationId={form.allocationId} onCancel={() => setForm(null)} onDone={done} />}
      {form?.kind === 'upload' && <UploadForm detail={result} onCancel={() => setForm(null)} onDone={() => done()} />}
      {form?.kind === 'report' && (
        <WriteForm label="保存公司往来报告" confirm={CONFIRM} onCancel={() => setForm(null)} onDone={() => done(r.id)}
          submit={async (reason) => { await obligationWrite(`/${encodeURIComponent(r.id)}/reports`, r.version, reason, {}); }}>
          <p className="business-form-wide">保存当前约定分期、资金归属、原单版本和历史处理记录，保留旧报告。</p>
        </WriteForm>
      )}
      <p>{f.party} · {direction(f.direction)} · {STATES[d.status]}</p>
      <p>约定总额 {money(f.amount)} 元 · 实际收付净额 {money(result.net)} 元 · 约定尚未结清 {money(result.remaining)} 元</p>
      <p>依据：{result.basis.label} · {f.purpose}</p>
      <p>已核准未结款减免 {money(result.non_cash)} 元 · 原退款余额减免 {money(result.refund_waived)} 元（单列） · 原约定与实际资金差额 {money(result.cash_remaining)} 元。</p>
      <p>尚未结清金额已扣除未结款减免。退款余额减免只核销对应履约退款，原约定总额和现金流水继续保留。</p>
      <p>已批准取消未履行余量 {money(result.unperformed_cancelled || '0.00')} 元。最终结清按实际财务核对及独立终结审批办理，原约定继续保留。</p>
      {d.status === 'active' && result.final_conclusion_id && <p>原最终结清仍有效。调整业务前，请在下方原终结单申请撤销；保留原办理结果再次结清时，可选择确认结清。</p>}
      {d.status === 'closed' && !result.closed_current && <p>上次结清依据已有变化，请审批重开后重新核对；此前结清记录继续保留。</p>}
      {result.accounting_locked && <p>本往来已有会计入账。更正原约定前，须先处理相关非现金差额、资金及履约凭证；已结清往来先审批重开，原单和历史继续保留。</p>}
      {result.problems.length > 0 && <><h3>待核对事项</h3><ul>{result.problems.map((x) => <li key={x}>{x}</li>)}</ul></>}
      <h3>约定分期</h3>
      <Table head={['分期', '名称', '到期日', '约定金额', '实际收付净额', '未结款减免', '原退款余额减免', '尚未结清']}>
        {result.terms.map((x) => (
          <tr key={x.key}><td>{x.key}</td><td>{x.title}</td><td>{x.due}</td><td className="num">{money(x.amount)}</td><td className="num">{money(x.net)}</td>
            <td className="num">{money(x.non_cash)}</td><td className="num">{money(x.refund_waived)}</td><td className="num">{money(x.remaining)}</td></tr>
        ))}
      </Table>
      {operator && ['active', 'closed'].includes(d.status) && (
        <p><button type="button" onClick={() => links.openForm?.('obligation_cash', { sourceId: r.id })}>登记本往来资金凭证</button></p>
      )}
      <h3>实际资金归属</h3>
      <Table head={['资金凭据', '方向', '分期', '金额', '状态', '办理']}>
        {result.settlements.map((x) => (
          <tr key={x.id}><td>{x.data.reference}</td><td>{CASH_DIRECTIONS[x.data.direction]}</td><td>{x.data.term_key}</td><td className="num">{money(x.data.amount)}</td>
            <td>{x.data.status === 'active' ? '有效' : '已解除'}</td>
            <td>{x.data.status === 'active' && d.status === 'active' && operator ? <button type="button" onClick={() => act('release', x.id)}>{ACTIONS.release}</button> : '—'}</td></tr>
        ))}
      </Table>
      <h3>会计入账关联</h3>
      <Table head={['单据', '类型', '状态', '记账日期', '冲销日期', '查看']}>
        {(result.accounting_documents ?? []).map((x, i) => (
          <tr key={x.document_id + i}><td>{x.document_code}</td><td>{ACCOUNTING_KINDS[x.kind] ?? '会计单据'}</td><td>{x.active ? '有效' : '已冲销'}</td>
            <td>{x.posting_date}</td><td>{x.reversed_on || '—'}</td><td>{docButton(x.document_id, '查看入账与历史')}</td></tr>
        ))}
      </Table>
      <h3>非现金结算依据</h3>
      <p>有效未结款减免按原分期计入一次；已冲销差额仅保留原依据。</p>
      <Table head={['差额单', '原履约', '核对编号', '办理方向', '原核准金额', '状态', '记账日期', '冲销日期', '审批人', '查看']}>
        {differences.map(({ data: v }) => (
          <tr key={v.document_id}><td>{v.document_code}</td><td>{v.accrual_code}</td><td>{v.reference}</td>
            <td>{v.direction === 'reduce_due' ? (v.domain === 'payable' ? '对方减免应付款' : '本方减免应收款') : (v.domain === 'payable' ? '本方放弃待收退款' : '对方减免待退客户款')}</td>
            <td className="num">{money(v.total)}</td><td>{v.active ? '有效' : '已冲销'}</td><td>{v.posting_date}</td><td>{v.reversed_on || '—'}</td>
            <td>{v.approval.display_name || v.approval.username}</td><td>{docButton(v.document_id, '查看差额、原件与审批')}</td></tr>
        ))}
      </Table>
      <h3>非现金处理记录</h3>
      <Table head={['差额单', '日期', '事项', '办理人', '说明']}>
        {differences.flatMap(({ data: v }) => v.history.map((h, i) => (
          <tr key={v.document_id + i}><td>{v.document_code}</td><td>{h.posting_date}</td>
            <td>{({ 'erp.service.noncash': '差额入账', 'erp.service.noncash.reverse': '差额冲销' } as Record<string, string>)[h.action] ?? '差额办理'}</td>
            <td>{h.actor.display_name || h.actor.username}</td><td>{h.reason}</td></tr>
        )))}
      </Table>
      <h3>余量取消与最终结清</h3>
      <Table head={['终结单', '类型', '日期', '取消余量', '状态', '查看']}>
        {(result.conclusion_documents ?? []).map(({ data: x }) => (
          <tr key={x.document_id}><td>{x.document_code}</td><td>{x.decision === 'final_settlement' ? '最终结清' : '取消未履行余量'}</td><td>{x.posting_date}</td>
            <td className="num">{money(x.total)}</td><td>{x.active ? '有效' : '已撤销，历史保留'}</td><td>{docButton(x.document_id, '查看原协议、审批与轨迹')}</td></tr>
        ))}
      </Table>
      <h3>结清与重开记录</h3>
      <Table head={['事项', '办理日期', '原结清日期', '当时实际资金净额', '当时未结款减免', '办理人', '说明']}>
        {d.history.filter((h) => ['close', 'reopen'].includes(h.action)).map((h, i) => {
          const previous = (h.action === 'close' ? h.settlement_summary : h.previous_closing) ?? {};
          const closedOn = h.action === 'close' ? h.occurred_on : (previous as { occurred_on?: string }).occurred_on || '—';
          return (
            <tr key={i}><td>{h.action === 'close' ? '确认结清' : '重开时保留的上次结清'}</td><td>{h.occurred_on}</td><td>{closedOn}</td>
              <td className="num">{previous.net === undefined ? '原记录未分列' : money(previous.net)}</td>
              <td className="num">{previous.non_cash === undefined ? '原记录未分列' : money(previous.non_cash)}</td>
              <td>{h.actor_identity?.display_name || h.actor}</td><td>{h.note}</td></tr>
          );
        })}
      </Table>
      <h3>本单原件</h3>
      <ul>{result.originals.map((x, i) => (x.error
        ? <li key={i}>{x.error}</li>
        : <li key={x.id}><a href={obligationOriginalUrl(r.id, x.id!)}>{x.filename}</a> · {x.reason}</li>))}</ul>
      <h3>修改、审批与处理历史</h3>
      <Table head={['日期', '事项', '办理人', '说明']}>
        {d.history.map((x, i) => <tr key={i}><td>{x.occurred_on}</td><td>{ACTIONS[x.action] ?? '往来办理'}</td><td>{x.actor_identity?.display_name || x.actor}</td><td>{x.note}</td></tr>)}
      </Table>
      <h3>历史报告</h3>
      {reports === null ? <p>正在读取…</p> : (
        <Table head={['保存时间', '原单版本', '下载']}>
          {reports.map((x) => (
            <tr key={x.id}><td>{x.at}</td><td>{x.source_version}</td>
              <td><a href={obligationReportUrl(r.id, x.id, 'xlsx')}>Excel</a> · <a href={obligationReportUrl(r.id, x.id, 'html')}>中文报告</a></td></tr>
          ))}
        </Table>
      )}
    </section>
  );
}

function Evidence({ detail, value, onChange }: { detail: ObligationDetail; value: string[]; onChange: (v: string[]) => void }) {
  const files = detail.originals.filter((x) => !x.error && x.id);
  return (
    <fieldset className="business-form-wide"><legend>本次办理原件</legend>
      {files.map((x) => (
        <label key={x.id} className="check-row"><input type="checkbox" checked={value.includes(x.id!)}
          onChange={(e) => onChange(e.target.checked ? [...value, x.id!] : value.filter((v) => v !== x.id))} />{x.filename}</label>
      ))}
      {!files.length && <p className="muted">本单尚无原件。</p>}
    </fieldset>
  );
}

type TermRow = ObligationTerm;
const blankTerm = (): TermRow => ({ key: 't_' + newKey().slice(0, 12), title: '', due: today(), amount: '' });

function EditForm({ profile, detail, onCancel, onDone }: {
  profile: ObligationProfile; detail?: ObligationDetail; onCancel: () => void; onDone: (id?: string) => Promise<void>;
}) {
  const row = detail?.obligation, f = row?.data.facts, admin = isAdmin(profile);
  const [value, setValue] = useState({
    code: f?.code ?? 'OBL-' + newKey().slice(0, 8), title: f?.title ?? '', direction: f?.direction ?? 'payable', party: f?.party ?? '', amount: f?.amount ?? '',
    booked_on: f?.booked_on ?? today(), basis_kind: f?.basis_kind ?? 'manual', basis_reference: f?.basis_reference ?? '',
    basis_id: f?.basis_kind === 'contract' ? f.basis_id ?? '' : '', party_exception: f?.party_exception ?? '', purpose: f?.purpose ?? '', occurred_on: today(),
  });
  const [terms, setTerms] = useState<TermRow[]>(f?.terms?.length ? f.terms.map((x) => ({ ...x })) : [blankTerm()]);
  const [contracts, setContracts] = useState<ContractOption[]>([]);
  const [contractQuery, setContractQuery] = useState('');
  const [share, setShare] = useState(false);
  const [evidence, setEvidence] = useState<string[]>([]);
  const [error, setError] = useState('');
  const created = useRef('');
  const merge = (items: ContractOption[]) => setContracts((old) => {
    const next = [...old];
    for (const x of items.filter((c) => c.can_select)) { const i = next.findIndex((c) => c.id === x.id); if (i < 0) next.push(x); else next[i] = x; }
    return next;
  });
  useEffect(() => {
    const current = detail && f?.basis_kind === 'contract' ? (detail.admin_current_basis || detail.basis) : null;
    if (current) setContracts([current]);
    if (admin) contractCatalog().then((r) => merge(r.items)).catch((err) => setError(message(err)));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: keyof typeof value) => (e: { target: { value: string } }) => setValue({ ...value, [k]: e.target.value });
  const setTerm = (i: number, k: keyof TermRow, v: string) => setTerms(terms.map((t, j) => (j === i ? { ...t, [k]: v } : t)));
  const find = async () => {
    setError('');
    if (!contractQuery.trim()) { setError('请先填写合同名称或对方。'); return; }
    try { merge((await contractCatalog(contractQuery.trim())).items); } catch (err) { setError(message(err)); }
  };
  const kinds = [{ id: 'manual', label: '本地原件依据' }, ...(admin || f?.basis_kind === 'contract' ? [{ id: 'contract', label: '已核准合同摘要' }] : []),
    ...(f?.basis_kind === 'purchase' ? [{ id: 'purchase', label: '原采购订单（保留原关联）' }] : [])];
  const label = row ? '核对或更正公司往来' : '登记公司往来';
  return (
    <WriteForm label={label} confirm={CONFIRM} onCancel={onCancel} onDone={() => onDone(row ? row.id : created.current || undefined)}
      submit={async (reason) => {
        const { occurred_on, ...rest } = value;
        const facts = {
          ...rest, currency: 'CNY',
          basis_id: rest.basis_kind === 'manual' ? null : rest.basis_kind === 'purchase' ? f!.basis_id : rest.basis_id || f?.basis_id || null,
          terms: terms.map(({ key, title, due, amount }) => ({ key, title, due, amount })),
        };
        if (!row) { const result = await obligationWrite('', 0, reason, { facts, share_contract_summary: share }); created.current = result.id; return; }
        const selected = share ? contracts.find((x) => x.id === facts.basis_id) : null;
        await obligationWrite(`/${encodeURIComponent(row.id)}/actions/amend`, row.version, reason, {
          facts, share_contract_summary: share, occurred_on, evidence_ids: evidence, confirmed: true,
          source_fingerprint: selected?.fingerprint || detail!.admin_current_basis?.fingerprint || detail!.basis.fingerprint,
        });
      }}>
      {error && <div className="react-error business-form-wide" role="alert"><p>{error}</p></div>}
      <label>往来编号<input required maxLength={79} readOnly={!!row} value={value.code} onChange={set('code')} /></label>
      <label>事项名称<input required minLength={2} maxLength={160} value={value.title} onChange={set('title')} /></label>
      <label>方向<select required value={value.direction} onChange={set('direction')}><option value="payable">应付往来</option><option value="receivable">应收往来</option></select></label>
      <label>往来对方<input required minLength={2} maxLength={160} value={value.party} onChange={set('party')} /></label>
      <label>约定总额（元）<input required type="number" min="0.01" step="0.01" value={value.amount} onChange={set('amount')} /></label>
      <label>往来发生日期<input required type="date" value={value.booked_on} onChange={set('booked_on')} /></label>
      <label>原依据类型<select required value={value.basis_kind} onChange={set('basis_kind')}>{kinds.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
      <label>本地依据编号<input maxLength={200} value={value.basis_reference} onChange={set('basis_reference')} /></label>
      <label>本单合同摘要<select value={value.basis_id} onChange={set('basis_id')}>
        <option value="">请选择</option>{contracts.map((x) => <option key={x.id} value={x.id}>{x.label} · {x.party} · {money(x.total)} 元</option>)}
      </select></label>
      <label>主体关系说明（不一致时填写）<input maxLength={1000} value={value.party_exception} onChange={set('party_exception')} /></label>
      <label className="business-form-wide">业务用途<input required minLength={2} maxLength={1000} value={value.purpose} onChange={set('purpose')} /></label>
      {terms.map((t, i) => (
        <fieldset key={t.key} className="business-form-wide" aria-label="约定分期"><legend>约定分期</legend>
          <div className="business-form-grid">
            <label>分期名称<input required minLength={2} maxLength={100} value={t.title} onChange={(e) => setTerm(i, 'title', e.target.value)} /></label>
            <label>到期日<input required type="date" value={t.due} onChange={(e) => setTerm(i, 'due', e.target.value)} /></label>
            <label>本期金额（元）<input required type="number" min="0.01" step="0.01" value={t.amount} onChange={(e) => setTerm(i, 'amount', e.target.value)} /></label>
          </div>
          <button type="button" onClick={() => setTerms(terms.filter((_, j) => j !== i))}>移除此分期</button>
        </fieldset>
      ))}
      <p className="business-form-wide"><button type="button" onClick={() => setTerms([...terms, blankTerm()])}>增加约定分期</button></p>
      {admin && (
        <>
          <label className="check-row business-form-wide"><input type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} />我已核对原合同，向本单财务办理人员提供所选合同的必要摘要</label>
          <label>按合同名称或对方查找<input maxLength={160} value={contractQuery} onChange={(e) => setContractQuery(e.target.value)} /></label>
          <p><button type="button" onClick={() => void find()}>查找并加入合同摘要</button></p>
        </>
      )}
      {detail && (
        <>
          <Evidence detail={detail} value={evidence} onChange={setEvidence} />
          <label>更正实际日期<input required type="date" value={value.occurred_on} onChange={set('occurred_on')} /></label>
        </>
      )}
    </WriteForm>
  );
}

function ActionForm({ profile, detail, action, allocationId, onCancel, onDone }: {
  profile: ObligationProfile; detail: ObligationDetail; action: string; allocationId?: string; onCancel: () => void; onDone: (id?: string) => Promise<void>;
}) {
  const row = detail.obligation;
  const [value, setValue] = useState({ occurred_on: today(), cash_choice: '', term_key: '', amount: '', party_exception: '', contact: '', outcome: '', next_followup: '' });
  const [evidence, setEvidence] = useState<string[]>([]);
  const [cash, setCash] = useState<CashOption[]>([]);
  const [cashQuery, setCashQuery] = useState('');
  const [share, setShare] = useState(false);
  const [error, setError] = useState('');
  const merge = (items: CashOption[]) => setCash((old) => {
    const next = [...old];
    for (const x of items) {
      const i = next.findIndex((c) => c.entry.id === x.entry.id && c.purchase_allocation_id === x.purchase_allocation_id);
      if (i < 0) next.push(x); else next[i] = x;
    }
    return next;
  });
  useEffect(() => {
    if (action === 'settle') obligationCashOptions(row.id).then((r) => setCash(r.items)).catch((err) => setError(message(err)));
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: keyof typeof value) => (e: { target: { value: string } }) => setValue({ ...value, [k]: e.target.value });
  const find = async () => {
    setError('');
    if (!cashQuery.trim()) { setError('请先填写资金凭据或对方。'); return; }
    try { merge((await obligationCashOptions(row.id, cashQuery.trim())).items); } catch (err) { setError(message(err)); }
  };
  return (
    <WriteForm label={ACTIONS[action]} confirm={CONFIRM} onCancel={onCancel} onDone={() => onDone()}
      submit={async (reason) => {
        const fields: Record<string, unknown> = { occurred_on: value.occurred_on, evidence_ids: evidence, confirmed: true };
        if (action === 'confirm') Object.assign(fields, { source_fingerprint: detail.admin_current_basis?.fingerprint || detail.basis.fingerprint, share_contract_summary: share });
        if (action === 'settle') {
          const chosen = value.cash_choice === '' ? undefined : cash[Number(value.cash_choice)];
          if (!chosen) throw new ApiError('请选择已确认的实际收付款。', 0);
          Object.assign(fields, { entry_id: chosen.entry.id, entry_version: chosen.entry.version, amount: value.amount, term_key: value.term_key,
            purchase_allocation_id: chosen.purchase_allocation_id, party_exception: value.party_exception });
        }
        if (action === 'release') fields.allocation_id = allocationId;
        if (action === 'close') fields.check_fingerprint = detail.fingerprint;
        if (action === 'followup') Object.assign(fields, { contact: value.contact, outcome: value.outcome, next_followup: value.next_followup || null });
        await obligationWrite(`/${encodeURIComponent(row.id)}/actions/${action}`, row.version, reason, fields);
      }}>
      {error && <div className="react-error business-form-wide" role="alert"><p>{error}</p></div>}
      <label>实际办理日期<input required type="date" value={value.occurred_on} onChange={set('occurred_on')} /></label>
      <Evidence detail={detail} value={evidence} onChange={setEvidence} />
      {action === 'settle' && (
        <>
          <label>已确认的实际收付款<select required value={value.cash_choice} onChange={set('cash_choice')}>
            <option value="">请选择</option>{cash.map((x, i) => <option key={i} value={String(i)}>{x.entry.data.facts.reference} · {x.entry.data.facts.party} · 可用 {money(x.available)} 元</option>)}
          </select></label>
          <label>关联分期<select required value={value.term_key} onChange={set('term_key')}>
            <option value="">请选择</option>{detail.terms.map((x) => <option key={x.key} value={x.key}>{x.title} · 未结 {money(x.remaining)} 元</option>)}
          </select></label>
          <label>本次关联金额（元）<input required type="number" min="0.01" step="0.01" value={value.amount} onChange={set('amount')} /></label>
          <label>资金主体关系说明（不一致时填写）<input maxLength={1000} value={value.party_exception} onChange={set('party_exception')} /></label>
          <label>按实际资金凭据或对方查找<input maxLength={160} value={cashQuery} onChange={(e) => setCashQuery(e.target.value)} /></label>
          <p><button type="button" onClick={() => void find()}>查找并加入实际资金</button></p>
        </>
      )}
      {action === 'followup' && (
        <>
          <label>联系人<input required minLength={2} maxLength={160} value={value.contact} onChange={set('contact')} /></label>
          <label>跟进结果<input required minLength={2} maxLength={1000} value={value.outcome} onChange={set('outcome')} /></label>
          <label>下次跟进日期（可选）<input type="date" value={value.next_followup} onChange={set('next_followup')} /></label>
        </>
      )}
      {isAdmin(profile) && action === 'confirm' && (
        <label className="check-row business-form-wide"><input type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} />我已重新核对原合同，明确提供当前必要财务摘要</label>
      )}
    </WriteForm>
  );
}

function UploadForm({ detail, onCancel, onDone }: { detail: ObligationDetail; onCancel: () => void; onDone: () => Promise<void> }) {
  const [file, setFile] = useState<File | null>(null);
  const row = detail.obligation;
  return (
    <WriteForm label="保存往来原件" confirm={CONFIRM} onCancel={onCancel} onDone={onDone}
      submit={async (reason) => {
        if (!file) throw new ApiError('请选择原件。', 0);
        await uploadObligationOriginal(row.id, file, row.version, reason);
      }}>
      <label className="business-form-wide">本单原件<input type="file" accept=".pdf,.png,.jpg,.jpeg,.xlsx,.docx" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
    </WriteForm>
  );
}
