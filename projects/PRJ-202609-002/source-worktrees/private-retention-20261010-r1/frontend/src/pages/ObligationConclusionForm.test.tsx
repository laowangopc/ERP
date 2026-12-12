import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConclusionBody, ObligationConclusionForm } from './ObligationConclusionForm';
import type { BusinessRecord } from '../lib/api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function mockApi(reply: (url: string, body: unknown) => unknown) {
  const calls: { url: string; body: { key: string; [k: string]: unknown } | null }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null;
    calls.push({ url, body });
    const out = reply(url, body);
    return out instanceof Response ? out : new Response(JSON.stringify(out ?? { items: [] }));
  }));
  return calls;
}
const change = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });
const term = (key: string, title: string, cancellable: string) => ({
  term_key: key, title, original: '1000.00', performance_and_reserved: '400.00', cash_net: '300.00', non_cash: '0.00', refund_waived: '0.00',
  already_cancelled: '0.00', pending_cancellation: '0.00', cancellable,
});
const position = {
  source_id: 'ob1', source_version: 7, basis: '按原约定、实际履约、资金和待办核对。', financial_ready: false,
  terms: [term('t1', '第一期', '600.00'), term('t2', '第二期', '250.50')],
  problems: ['第一期仍有 100.00 元资金待登记。'], document_ids: ['doc1'], document_codes: ['OC-1'],
};
const sources = { items: [{ id: 'ob1', code: 'OB-1', party: '对方甲', title: '年度服务', can_select: true }, { id: 'ob2', code: 'OB-2', party: '乙', title: '已结束', can_select: false }] };
const saved = { id: 'n1', version: 1, kind: 'erp_business_obligation_conclusion', data: {} };

describe('ObligationConclusionForm', () => {
  it('reads the seeded obligation, fills the cancellable room and saves', async () => {
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/obligation-conclusion-basis/ob1')) return position;
      return sources;
    });
    const onSaved = vi.fn();
    const onOpenRecord = vi.fn();
    render(<ObligationConclusionForm base="/b" sourceId="ob1" onSaved={onSaved} onOpenRecord={onOpenRecord} />);
    const form = await screen.findByRole('form', { name: '往来余量取消与最终结清' });
    expect(await within(form).findByText('按原约定、实际履约、资金和待办核对。')).toBeTruthy();
    expect([...(within(form).getByLabelText('原公司往来') as HTMLSelectElement).options].map((o) => o.value)).toEqual(['', 'ob1']);
    expect(within(form).getByText('最终结清前还需处理以下事项。')).toBeTruthy();
    expect(within(form).getByText('第一期仍有 100.00 元资金待登记。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '查看 OC-1' }));
    expect(onOpenRecord).toHaveBeenCalledWith('doc1');
    const first = within(form).getByRole('group', { name: '第一期' });
    expect((within(first).getByLabelText('本次取消尚未履行金额（元）') as HTMLInputElement).value).toBe('0.00');
    fireEvent.click(within(form).getByRole('button', { name: '填入全部可取消余量' }));
    await waitFor(() => expect((within(within(form).getByRole('group', { name: '第二期' })).getByLabelText('本次取消尚未履行金额（元）') as HTMLInputElement).value).toBe('250.50'));
    change(within(form).getByLabelText('办理类型'), 'final_settlement');
    change(within(form).getByLabelText('协议或确认编号'), 'AGR-9');
    change(within(form).getByLabelText('本次办理原因'), '双方协议终止');
    fireEvent.click(within(form).getByRole('button', { name: '保存终结草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/create/obligation_conclusion');
    expect(post.body).toMatchObject({ version: 0, reason: '双方协议终止', fields: {
      source_id: 'ob1', source_version: 7, decision: 'final_settlement', reference: 'AGR-9',
      lines: [
        { id: 't1', term_key: 't1', amount: '600.00', description: '按本次协议核对原分期的未履行余量' },
        { id: 't2', term_key: 't2', amount: '250.50' },
      ],
    } });
  });

  it('changing the content gives the command a new key', async () => {
    const calls = mockApi((url, body) => {
      if (body) return new Response(JSON.stringify({ detail: '协议编号已被使用。' }), { status: 409 });
      if (url.includes('/obligation-conclusion-basis/ob1')) return position;
      return sources;
    });
    render(<ObligationConclusionForm base="/b" sourceId="ob1" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '往来余量取消与最终结清' });
    await within(form).findByRole('group', { name: '第一期' });
    change(within(form).getByLabelText('协议或确认编号'), 'AGR-1');
    change(within(form).getByLabelText('本次办理原因'), '双方协议终止');
    fireEvent.click(within(form).getByRole('button', { name: '保存终结草稿' }));
    expect(await within(form).findByText('协议编号已被使用。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '保存终结草稿' }));
    await waitFor(() => expect(calls.filter((c) => c.body)).toHaveLength(2));
    change(within(form).getByLabelText('协议或确认编号'), 'AGR-2');
    fireEvent.click(within(form).getByRole('button', { name: '保存终结草稿' }));
    await waitFor(() => expect(calls.filter((c) => c.body)).toHaveLength(3));
    const keys = calls.filter((c) => c.body).map((c) => c.body!.key);
    // A plain retry keeps the key; an edited form does not.
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
  });

  it('asks to read again after the source changes and after a search', async () => {
    mockApi((url) => {
      if (url.includes('q=OB')) return { ...sources, next: 'more' };
      if (url.includes('/obligation-conclusion-basis/ob1')) return position;
      return sources;
    });
    render(<ObligationConclusionForm base="/b" onSaved={vi.fn()} />);
    const form = await screen.findByRole('form', { name: '往来余量取消与最终结清' });
    expect(within(form).getByText('请先读取原往来。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '读取并核对原单' }));
    expect(await within(form).findByText('请先选择原公司往来。')).toBeTruthy();
    fireEvent.click(within(form).getByRole('button', { name: '填入全部可取消余量' }));
    expect(await within(form).findByText('请先读取当前原单。')).toBeTruthy();
    change(within(form).getByLabelText('原公司往来'), 'ob1');
    fireEvent.click(within(form).getByRole('button', { name: '读取并核对原单' }));
    await within(form).findByRole('group', { name: '第一期' });
    change(within(form).getByLabelText('原公司往来'), '');
    expect(within(form).getByText('原单已更换，请重新读取。')).toBeTruthy();
    expect(within(form).queryByRole('group', { name: '第一期' })).toBeNull();
    change(within(form).getByLabelText('按编号或对方查找'), 'OB');
    fireEvent.click(within(form).getByRole('button', { name: '查询原往来' }));
    expect(await within(form).findByText('选择原单后重新读取。还有更多结果，可用完整编号缩小范围。')).toBeTruthy();
    fireEvent.submit(form);
    expect(await within(form).findByText('请先读取当前选择的原往来。')).toBeTruthy();
  });

  it('edits a draft, keeping its lines and excluding itself from the pending amounts', async () => {
    const draft = { id: 'd1', version: 4, kind: 'erp_business_obligation_conclusion', data: {
      native_obligation_id: 'ob9', native_obligation_code: 'OB-9', decision: 'cancel_unperformed', reference: 'R-1', reason: '原因说明文字', posting_date: '2026-11-30',
      lines: [{ id: 'x1', term_key: 't1', amount: '10.00', description: '原依据' }],
    } } as unknown as BusinessRecord;
    const calls = mockApi((url, body) => {
      if (body) return saved;
      if (url.includes('/obligation-conclusion-basis/ob9')) return { ...position, source_id: 'ob9' };
      return sources;
    });
    const onSaved = vi.fn();
    render(<ObligationConclusionForm base="/b" row={draft} onSaved={onSaved} />);
    const form = await screen.findByRole('form', { name: '往来余量取消与最终结清' });
    const first = await within(form).findByRole('group', { name: '第一期' });
    expect(calls.some((c) => c.url === '/b/obligation-conclusion-basis/ob9?exclude=d1')).toBe(true);
    expect(within(form).getByRole('option', { name: 'OB-9' })).toBeTruthy();
    expect((within(first).getByLabelText('本分期终结依据') as HTMLInputElement).value).toBe('原依据');
    expect((within(form).getByLabelText('本次办理原因') as HTMLTextAreaElement).value).toBe('原因说明文字');
    fireEvent.click(within(form).getByRole('button', { name: '保存终结草稿' }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const post = calls.find((c) => c.body)!;
    expect(post.url).toBe('/b/record/obligation_conclusion/d1/actions/edit');
    expect(post.body).toMatchObject({ version: 4, fields: { lines: [{ id: 'x1', term_key: 't1', amount: '10.00' }, { id: 't2', amount: '0.00' }] } });
  });
});

describe('ConclusionBody', () => {
  it('shows the decision, the stored position and the cancelled lines', () => {
    const onOpenRecord = vi.fn();
    render(<ConclusionBody onOpenRecord={onOpenRecord} data={{ decision: 'final_settlement', reference: 'AGR-9', position: { ...position, financial_ready: true, problems: [] },
      lines: [{ term_key: 't1', amount: '600', description: '协议取消' }] }} />);
    expect(screen.getByText('最终结清：批准后结束原往来，实际业务、资金和协议原件继续保留。')).toBeTruthy();
    expect(screen.getByText('终结依据 AGR-9')).toBeTruthy();
    expect(screen.getByText('实际履约和资金已完整入账，当前无财务待结余额。')).toBeTruthy();
    expect(screen.getByRole('row', { name: /t1 600.00 协议取消/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '查看 OC-1' }));
    expect(onOpenRecord).toHaveBeenCalledWith('doc1');
  });
});
