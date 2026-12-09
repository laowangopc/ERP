import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  listPrivateSubjects, privateDetail, privateDownload, privateLock, privateStatus, privateUnlock, privateWrite, uploadPrivateOriginal,
  type PrivateDetail, type PrivateDomain, type PrivateOriginal, type PrivatePurpose, type PrivateRetention, type PrivateStatus, type PrivateSubject,
} from '../lib/api';
import { message } from './PeopleTime';

/** 人员与薪资 · 私密资料 (replaces the classic dialog of office_private.js). */
export const PURPOSES: Record<PrivatePurpose, string> = { review: '查看与核对', upload: '上传与保管', export: '导出私密原件' };
export const STATES: Record<string, string> = { active: '可使用', expired: '保管期限已到', stopped: '已停止使用', review_required: '待核对保管依据' };
export const CATEGORIES: Record<PrivateDomain, Record<string, string>> = {
  employee: { identity: '身份材料', payroll: '薪资材料', health: '健康材料', contact: '联系方式', other: '其他材料' },
  candidate: { resume: '简历', interview: '面试材料', offer: '录用材料', contact: '联系方式' },
};
export const EVENTS: Record<string, string> = {
  reauth_confirmed: '本人身份验证完成', upload: '上传原件', download: '下载原件', package: '导出原件包', retention: '调整保管依据',
  stop_use: '停止使用', visibility: '调整本人可见范围', lock: '锁定资料', unlock: '打开资料',
};
const DOMAINS: Record<PrivateDomain, string> = { employee: '员工', candidate: '候选人' };
const SAVED = '本次办理已保存，原件和修改记录继续保留。';
const PROBE_MS = 15000;

export interface PrivateTarget { domain: PrivateDomain; id: string; purpose?: PrivatePurpose }

function save(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename; document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function PeoplePrivate({ open }: { open?: PrivateTarget }) {
  const [domain, setDomain] = useState<PrivateDomain>(open?.domain ?? 'employee');
  const [q, setQ] = useState('');
  const [items, setItems] = useState<PrivateSubject[] | null>(null);
  const [error, setError] = useState('');
  const [current, setCurrent] = useState<Required<PrivateTarget> | null>(open ? { purpose: 'review', ...open } : null);
  const listed = useRef<PrivateDomain>(domain);

  const search = useCallback(async (which: PrivateDomain, text: string) => {
    setError(''); setItems(null);
    try { const r = await listPrivateSubjects(which, text); listed.current = which; setItems(r.items); } catch (err) { setError(message(err, '暂时无法读取私密资料，请刷新后重试。')); setItems([]); }
  }, []);
  useEffect(() => { void search(domain, ''); }, [search]); // eslint-disable-line react-hooks/exhaustive-deps
  // A later deep link (another 核对私密资料 button, or the return from the fresh sign-in) replaces the open case.
  useEffect(() => { if (open) setCurrent({ purpose: 'review', ...open }); }, [open?.domain, open?.id, open?.purpose]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <section className="react-page" aria-label="私密资料">
      <p>资料按当前岗位和本人账号关联提供。上传后保留原件和历次更换记录。</p>
      <form className="business-form-grid" aria-label="查询私密资料" onSubmit={(e) => { e.preventDefault(); void search(domain, q.trim()); }}>
        <label>人员类别<select value={domain} onChange={(e) => setDomain(e.target.value as PrivateDomain)}>
          {Object.entries(DOMAINS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select></label>
        <label>工号、编号或姓名<input type="search" maxLength={160} value={q} onChange={(e) => setQ(e.target.value)} /></label>
        <button type="submit">查询私密资料</button>
      </form>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {items === null ? <p>正在读取可查看的人员…</p> : items.length ? (
        <table className="business-table"><thead><tr><th>工号或编号</th><th>姓名</th><th>资料</th></tr></thead><tbody>
          {items.map((r) => (
            <tr key={r.id}><td>{r.code}</td><td>{r.name}</td><td>
              <button type="button" onClick={() => setCurrent({ domain: listed.current, id: r.id, purpose: 'review' })}>核对私密资料</button>
            </td></tr>
          ))}
        </tbody></table>
      ) : <p>未找到当前账号可查看的人员。请核对查询条件，或请管理员核对人员与账号关联、私密资料岗位。</p>}
      {current && (
        <PrivateCase key={current.domain + current.id + current.purpose} {...current}
          onPurpose={(purpose) => setCurrent({ ...current, purpose })} onClose={() => setCurrent(null)} />
      )}
    </section>
  );
}

type FormType = 'upload' | 'replace' | 'retention' | 'visibility' | 'stop';

export function PrivateCase({ domain, id, purpose, onPurpose, onClose }: Required<PrivateTarget> & { onPurpose: (p: PrivatePurpose) => void; onClose: () => void }) {
  const [status, setStatus] = useState<PrivateStatus | null>(null);
  const [detail, setDetail] = useState<PrivateDetail | null>(null);
  const [deadline, setDeadline] = useState(0);
  const [now, setNow] = useState(Date.now());
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [form, setForm] = useState<{ type: FormType; original?: PrivateOriginal } | null>(null);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);

  const load = useCallback(async () => {
    const pin = ++generation.current;
    setError('');
    try {
      const s = await privateStatus(domain, id, purpose);
      if (pin !== generation.current) return;
      setStatus(s); setDeadline(Date.now() + s.expires_in * 1000); setNow(Date.now());
      if (!s.unlocked) { setDetail(null); setForm(null); return; }
      const d = await privateDetail(domain, id, purpose);
      if (pin === generation.current) setDetail(d);
    } catch (err) {
      if (pin === generation.current) setError(message(err, '暂时无法打开私密资料，请重新打开。'));
    }
  }, [domain, id, purpose]);
  useEffect(() => { void load(); return () => { generation.current++; }; }, [load]);

  const unlocked = Boolean(status?.unlocked && detail);
  // Countdown every second; re-check the server every 15 seconds; lock locally at the deadline.
  useEffect(() => {
    if (!unlocked) return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    const expire = setTimeout(() => { setDetail(null); setForm(null); setStatus((s) => (s ? { ...s, unlocked: false } : s)); }, Math.max(0, deadline - Date.now()));
    const probe = setInterval(async () => {
      const pin = generation.current;
      try {
        const s = await privateStatus(domain, id, purpose);
        if (pin === generation.current && !s.unlocked) { setDetail(null); setForm(null); setStatus(s); }
      } catch {
        if (pin === generation.current) { setDetail(null); setForm(null); setStatus((s) => (s ? { ...s, unlocked: false } : s)); }
      }
    }, PROBE_MS);
    return () => { clearInterval(tick); clearTimeout(expire); clearInterval(probe); };
  }, [unlocked, deadline, domain, id, purpose]);

  const run = async (work: () => Promise<void>) => {
    setBusy(true); setError(''); setNotice('');
    try { await work(); } catch (err) { setError(message(err, '办理未完成，请重新打开资料。')); } finally { setBusy(false); }
  };
  const title = '私密资料 · ' + (status?.subject.name ?? '');

  if (!status) {
    return (
      <section className="panel" aria-label="私密资料详情">
        {error ? <div className="react-error" role="alert"><p>{error}</p></div> : <p>正在读取私密资料…</p>}
        <div className="actions"><button type="button" className="quiet" onClick={onClose}>返回人员列表</button></div>
      </section>
    );
  }
  if (!unlocked) {
    return (
      <section className="panel" aria-label={title}>
        <h3>{title}</h3>
        {error && <div className="react-error" role="alert"><p>{error}</p></div>}
        <Unlock status={status} purpose={purpose} domain={domain} id={id} />
        <div className="actions"><button type="button" className="quiet" onClick={onClose}>返回人员列表</button></div>
      </section>
    );
  }
  const d = detail!;
  const staff = status.staff;
  const seconds = Math.max(0, Math.ceil((deadline - now) / 1000));
  return (
    <section className="panel" aria-label={title}>
      <h3>{title}</h3>
      <p>{status.subject.code} · {status.subject.name} · {PURPOSES[purpose]} · <span>约 {seconds} 秒后锁定</span></p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      {notice && <p className="note-block" role="status">{notice}</p>}
      <div className="actions">
        <button type="button" disabled={busy} onClick={() => run(async () => {
          await privateLock(domain, id); generation.current++; setDetail(null); setForm(null); setStatus({ ...status, unlocked: false });
        })}>锁定资料</button>
        {purpose === 'upload' && status.can_upload && <button type="button" onClick={() => setForm({ type: 'upload' })}>上传新原件</button>}
        {purpose === 'export' && status.can_export && (
          <button type="button" disabled={busy} onClick={() => run(async () => {
            save(await privateDownload(domain, id, '/package'), '私密资料-' + status.subject.code + '.zip'); await load();
          })}>下载私密原件包</button>
        )}
        {status.can_upload && purpose !== 'upload' && <button type="button" onClick={() => onPurpose('upload')}>切换至上传与保管</button>}
        {status.can_export && purpose !== 'export' && <button type="button" onClick={() => onPurpose('export')}>切换至导出</button>}
        {purpose !== 'review' && <button type="button" onClick={() => onPurpose('review')}>切换至查看与核对</button>}
        <button type="button" className="quiet" onClick={onClose}>返回人员列表</button>
      </div>
      {form && (
        <PrivateForm key={form.type + (form.original?.id ?? '')} type={form.type} original={form.original} domain={domain} id={id} staff={staff} subject={status.subject}
          onCancel={() => setForm(null)} onDone={async () => { setForm(null); setNotice(SAVED); await load(); }} />
      )}
      <table className="business-table"><thead><tr><th>原件</th><th>分类</th><th>版本</th><th>使用情况</th><th>可见范围</th><th>办理</th></tr></thead><tbody>
        {d.originals.map((r) => (
          <tr key={r.id}>
            <td>{r.filename}</td><td>{CATEGORIES[domain][r.category] ?? '原分类'}</td><td className="num">{r.version}</td>
            <td>{STATES[r.retention_state ?? ''] ?? '待核对'}</td>
            <td>{staff ? (r.office_employee_visible ? '本人及私密岗位可见' : '仅私密岗位可见') : '本人可见'}</td>
            <td>
              {r.retention_state === 'active' && (
                <button type="button" disabled={busy} onClick={() => run(async () => {
                  save(await privateDownload(domain, id, `/originals/${encodeURIComponent(r.id)}/download?` + new URLSearchParams({ purpose })), r.filename); await load();
                })}>下载原件</button>
              )}
              {purpose === 'upload' && r.status === 'retained' && (staff || r.office_personal_submission) && (
                <button type="button" onClick={() => setForm({ type: 'replace', original: r })}>更换并保留原件</button>
              )}
              {purpose === 'upload' && staff && (
                <>
                  <button type="button" onClick={() => setForm({ type: 'retention', original: r })}>核对保管依据</button>
                  <button type="button" onClick={() => setForm({ type: 'visibility', original: r })}>调整本人可见范围</button>
                  <button type="button" onClick={() => setForm({ type: 'stop', original: r })}>停止使用</button>
                </>
              )}
            </td>
          </tr>
        ))}
      </tbody></table>
      <h3>资料处理记录</h3>
      <table className="business-table"><thead><tr><th>时间</th><th>处理事项</th>{staff && <th>办理人</th>}</tr></thead><tbody>
        {d.audit.map((r, i) => (
          <tr key={i}><td>{r.at}</td><td>{EVENTS[r.action] ?? '原处理记录'}</td>{staff && <td>{r.actor_identity?.display_name || '原记录账号'}</td>}</tr>
        ))}
      </tbody></table>
    </section>
  );
}

function Unlock({ status, purpose, domain, id }: { status: PrivateStatus; purpose: PrivatePurpose; domain: PrivateDomain; id: string }) {
  const choices = (Object.keys(PURPOSES) as PrivatePurpose[]).filter((p) => p === 'review' || (p === 'upload' && status.can_upload) || (p === 'export' && status.can_export));
  const [choice, setChoice] = useState<PrivatePurpose>(choices.includes(purpose) ? purpose : 'review');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <form aria-label="验证身份并打开资料" onSubmit={async (e: FormEvent) => {
      e.preventDefault(); setBusy(true); setError('');
      try {
        const result = await privateUnlock(domain, id, choice);
        // The fresh sign-in returns to `/#office_private=…`, which the shell resumes into this tab.
        if (result?.redirect === '/api/identity/fresh') window.location.assign(result.redirect);
        else setBusy(false);
      } catch (err) { setError(message(err, '暂时无法验证身份，请稍后重试。')); setBusy(false); }
    }}>
      <p>{status.subject.code} · 当前可核对 {status.count} 份原件。资料已锁定，请先验证本人身份。</p>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <label>本次用途<select value={choice} onChange={(e) => setChoice(e.target.value as PrivatePurpose)}>
        {choices.map((p) => <option key={p} value={p}>{PURPOSES[p]}</option>)}
      </select></label>
      <label className="check-row"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />我确认本次资料用途</label>
      <button type="submit" className="primary" disabled={busy || !confirmed}>验证身份并打开资料</button>
    </form>
  );
}

function RetentionFields({ value, onChange, personal }: { value: PrivateRetention; onChange: (v: PrivateRetention) => void; personal: boolean }) {
  const bases: [string, string][] = personal ? [['consent', '本人同意']] : [['consent', '已核对本人同意'], ['verified_other', '已核对的其他依据']];
  return (
    <>
      <label>资料使用用途<input required minLength={2} maxLength={500} value={value.purpose ?? ''} onChange={(e) => onChange({ ...value, purpose: e.target.value })} /></label>
      <label>保管依据<select value={value.basis ?? 'consent'} onChange={(e) => onChange({ ...value, basis: e.target.value })}>
        {bases.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select></label>
      <label>同意材料或其他依据编号<input required minLength={2} maxLength={1000} value={value.basis_reference ?? ''} onChange={(e) => onChange({ ...value, basis_reference: e.target.value })} /></label>
      <label>保管至<input type="date" required value={value.retain_until ?? ''} onChange={(e) => onChange({ ...value, retain_until: e.target.value })} /></label>
      <label className="check-row"><input type="checkbox" checked={Boolean(value.consent_confirmed)} onChange={(e) => onChange({ ...value, consent_confirmed: e.target.checked })} />已核对资料本人的同意范围</label>
    </>
  );
}

const FORM_TITLES: Record<FormType, string> = {
  upload: '提交私密原件', replace: '提交私密原件', retention: '核对私密原件保管依据', visibility: '调整原件本人可见范围', stop: '停止使用私密原件',
};

function PrivateForm({ type, original, domain, id, staff, subject, onCancel, onDone }: {
  type: FormType; original?: PrivateOriginal; domain: PrivateDomain; id: string; staff: boolean; subject: PrivateSubject;
  onCancel: () => void; onDone: () => Promise<void>;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [category, setCategory] = useState(original?.category ?? Object.keys(CATEGORIES[domain])[0]);
  const [visibleNew, setVisibleNew] = useState(false);
  const [visible, setVisible] = useState(original?.office_employee_visible ? 'yes' : 'no');
  const [retention, setRetention] = useState<PrivateRetention>(type === 'retention' ? { basis: 'consent', ...(original?.retention ?? {}) } : { basis: 'consent' });
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const label = FORM_TITLES[type];
  const retentionBody = () => ({
    purpose: retention.purpose ?? '', basis: retention.basis ?? 'consent', basis_reference: retention.basis_reference ?? '',
    retain_until: retention.retain_until ?? '', consent_confirmed: Boolean(retention.consent_confirmed), confirmed: true,
  });
  return (
    <form className="archive-contact-form" aria-label={label} onSubmit={async (e: FormEvent) => {
      e.preventDefault(); setError('');
      if ((type === 'upload' || type === 'replace') && !file) { setError('请选择本次私密原件。'); return; }
      setBusy(true);
      try {
        const text = reason.trim();
        if (type === 'upload' || type === 'replace') {
          await uploadPrivateOriginal(domain, id, file!, {
            version: subject.version, reason: text, category, retention: retentionBody(), employee_visible: staff ? visibleNew : false,
            replace_id: original?.id ?? null, replace_version: original?.version ?? null,
          });
        } else if (type === 'visibility') {
          await privateWrite(domain, id, `/originals/${encodeURIComponent(original!.id)}/visibility`, { version: original!.version, reason: text, visible: visible === 'yes', confirmed: true });
        } else if (type === 'stop') {
          await privateWrite(domain, id, `/originals/${encodeURIComponent(original!.id)}/retention/stop`, { version: original!.version, reason: text, confirmed: true });
        } else {
          await privateWrite(domain, id, `/originals/${encodeURIComponent(original!.id)}/retention`, { version: original!.version, reason: text, retention: retentionBody() });
        }
        await onDone();
      } catch (err) { setError(message(err, '资料未保存，请重新打开后核对。')); } finally { setBusy(false); }
    }}>
      <h4>{label}</h4>
      {error && <div className="react-error" role="alert"><p>{error}</p></div>}
      <div className="business-form-grid">
        {(type === 'upload' || type === 'replace') && (
          <>
            <label>私密原件<input type="file" accept=".pdf,.png,.jpg,.jpeg,.docx,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
            <label>材料分类<select value={category} onChange={(e) => setCategory(e.target.value)}>
              {Object.entries(CATEGORIES[domain]).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select></label>
            {staff
              ? <label className="check-row"><input type="checkbox" checked={visibleNew} onChange={(e) => setVisibleNew(e.target.checked)} />向资料本人提供此原件</label>
              : <p className="business-form-wide">本人提交的资料可由本人和获授权的私密资料岗位核对。</p>}
            {original && <p className="business-form-wide">本次更换保留原件“{original.filename}”及原版本。</p>}
            <RetentionFields value={retention} onChange={setRetention} personal={!staff} />
          </>
        )}
        {type === 'retention' && <RetentionFields value={retention} onChange={setRetention} personal={false} />}
        {type === 'visibility' && (
          <>
            <p className="business-form-wide">{original?.filename}。调整只影响本人能否查看，原件、保管依据和历史继续保留。</p>
            <label>本人可见范围<select value={visible} onChange={(e) => setVisible(e.target.value)}>
              <option value="yes">向资料本人提供</option><option value="no">仅私密资料岗位可见</option>
            </select></label>
          </>
        )}
        {type === 'stop' && <p className="business-form-wide">停止使用后原件继续保留，暂不能下载。恢复使用需重新核对保管依据与期限。</p>}
        <label className="business-form-wide">办理说明<textarea required minLength={2} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <label className="check-row business-form-wide"><input type="checkbox" required checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />我已核对人员、资料和本次保管信息</label>
      </div>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || reason.trim().length < 2 || !confirmed}>保存本次办理</button>
        <button type="button" className="quiet" onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}
