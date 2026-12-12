import type { ReactNode } from 'react';

/** The classic business table: headers, rows, numeric columns right-aligned, empty-state row. */
export function Table({ headers, rows, numeric = [], empty = '暂无符合条件的记录。' }: { headers: string[]; rows: unknown[][]; numeric?: number[]; empty?: string }) {
  return (
    <div className="business-table-wrap">
      <table className="business-table">
        <thead><tr>{headers.map((h) => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan={headers.length}>{empty}</td></tr>}
          {rows.map((row, i) => (
            <tr key={i}>{row.map((v, j) => <td key={j} className={numeric.includes(j) ? 'business-number' : undefined}>{v as ReactNode}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
