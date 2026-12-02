import { useEffect, useMemo, useState } from 'react';
import { ApiError, getApplicable, listArchives, listStandards, type Applicable, type ArchiveListItem } from '../lib/api';
import { describeStandard } from './Travel';

/** Expense categories that may relate to travel allowance standards. */
export const TRAVEL_CATEGORY = /差|旅|出差|住宿|酒店|交通|补贴|餐/;
const MAX_DAYS = 10;

export interface ReferenceLine { category: string; expense_on: string; amount: string }

/** Days to look up: travel-like expense dates (reimbursement), or the first and last day of a payroll month. */
export function referenceDays(lines?: ReferenceLine[], month?: string): string[] {
  if (month && /^\d{4}-\d{2}$/.test(month)) {
    const [y, m] = month.split('-').map(Number);
    const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
    return [`${month}-01`, `${month}-${String(last).padStart(2, '0')}`];
  }
  const days = [...new Set((lines ?? []).filter((l) => TRAVEL_CATEGORY.test(l.category)).map((l) => l.expense_on))].sort();
  return days.slice(0, MAX_DAYS);
}

/** Read-only 差补标准参考 mounted inside classic pages (报销审核、工资资料核对). Follows the viewer's TRAVEL grant. */
export function TravelReference({ employeeId, claimant, lines, month }: {
  employeeId?: string | null; claimant?: string; lines?: ReferenceLine[]; month?: string;
}) {
  const days = useMemo(() => referenceDays(lines, month), [lines, month]);
  const [employee, setEmployee] = useState(employeeId ?? '');
  const [people, setPeople] = useState<ArchiveListItem[] | null>(null);
  const [results, setResults] = useState<Applicable[] | null>(null);
  const [labels, setLabels] = useState<{ types: Record<string, string>; units: Record<string, string> }>({ types: {}, units: {} });
  const [error, setError] = useState('');

  useEffect(() => {
    if (!employeeId && days.length) listArchives('').then((r) => setPeople(r.items)).catch(() => setPeople([]));
  }, [employeeId, days.length]);
  useEffect(() => {
    if (!employee || !days.length) return;
    let live = true;
    setError(''); setResults(null);
    Promise.all([listStandards().catch(() => ({ types: {}, units: {} })), ...days.map((day) => getApplicable(employee, day, ''))])
      .then(([standards, ...found]) => { if (live) { setLabels({ types: standards.types, units: standards.units }); setResults(found as Applicable[]); } })
      .catch((err) => { if (live) setError(err instanceof ApiError ? err.message : '差补标准暂不可读取。'); });
    return () => { live = false; };
  }, [employee, days]);

  if (!days.length) return null;
  const claimedOn = (day: string) => (lines ?? []).filter((l) => l.expense_on === day && TRAVEL_CATEGORY.test(l.category));
  return (
    <section className="note-block travel-reference" aria-label="差补标准参考">
      <h3>差补标准参考</h3>
      <p className="small muted">{month ? '本月首末日适用的差补标准与调整，供核对收入项参考；系统不计算差补金额。'
        : '按费用日期查询报销人适用的标准与当天调整，供审核参考；出差地按员工常驻地匹配，系统不自动判定是否超标。'}</p>
      {!employeeId && (
        people === null ? <p className="small muted">正在读取员工…</p>
          : people.length === 0 ? <p className="small muted">{claimant ? `报销人“${claimant}”未关联员工，且当前账号无法查询员工档案。` : '未关联员工。'}</p>
            : <label>报销人对应员工
              <select value={employee} onChange={(e) => setEmployee(e.target.value)}>
                <option value="">选择员工…</option>
                {people.map((p) => <option key={p.id} value={p.id}>{p.values.name} · {p.values.employeeNo}</option>)}
              </select>
            </label>
      )}
      {error && <p className="small muted" role="status">{error}</p>}
      {employee && !error && !results && <p className="small muted">正在查询…</p>}
      {results && (
        <table className="business-table">
          <thead><tr><th>日期</th>{lines && <th>申请费用</th>}<th>适用标准</th><th>当天调整</th></tr></thead>
          <tbody>
            {results.map((r, i) => (
              <tr key={days[i]}>
                <td>{days[i]}</td>
                {lines && <td>{claimedOn(days[i]).map((l) => `${l.category} ${l.amount} 元`).join('；')}</td>}
                <td>{r.standards.length ? r.standards.map((s) => `${labels.types[s.allowance_type] ?? s.allowance_type}${s.region ? '·' + s.region : ''} ${describeStandard(s, labels.units)}`).join('；') : '无适用标准'}
                  <div className="small muted">{r.basis}</div></td>
                <td>{r.adjustments.length ? r.adjustments.map((a) => [a.label, a.non_payment_area, a.details, ...Object.values(a.adjustments)].filter(Boolean).join('：')).join('；') : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
