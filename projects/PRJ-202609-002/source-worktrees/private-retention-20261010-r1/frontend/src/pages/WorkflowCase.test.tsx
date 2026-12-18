import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { WorkflowCase, type CaseStep, type WorkflowCaseProps } from './WorkflowCase';

afterEach(cleanup);

const step = (over: Partial<CaseStep> = {}): CaseStep => ({
  key: 'review', title: '核对原件', status: '待办理', handled: false, instructions: '先核对原件。',
  ledger: null, condition: null, inactive: false, due: '2026-10-20', optional: false, blockers: [],
  result: null, buttons: [{ label: '记录本步完成', wf: 'step', value: 'review', primary: true }, { label: '调整期限', wf: 'deadline', value: 'review' }],
  history: [], stale: null, evidence: null, ...over,
});
const props = (over: Partial<WorkflowCaseProps> = {}): WorkflowCaseProps => ({
  caseId: 'c1',
  intro: { status: '办理中', template: '采购 · 第 2 版', next: '下一步：核对原件', progress: '已处理 0 / 1 步。' },
  closeout: { summary: '尚未满足归档条件，请先处理以下事项。', unresolved: null, blockers: ['流程尚未结案'], footnote: '本检查不会替你结案或执行线下业务。' },
  incidents: { canHandle: true, rows: [] },
  steps: [step()],
  materials: [{ key: 'note', label: '说明', value: '尚未填写' }],
  materialsEmpty: '此流程未预设材料。',
  materialsButton: { label: '补充或修改材料', wf: 'materials' },
  history: [],
  sidebarTop: [], sidebarBottom: [],
  footer: [{ label: '检查并结案', wf: 'case-action', value: 'close', primary: true }, { label: '反馈流程模板', wf: 'feedback-new' }],
  feedback: { state: 'loading' },
  ...over,
});
const wf = (name: string) => [...document.querySelectorAll<HTMLButtonElement>(`button[data-wf="${name}"]`)];

describe('WorkflowCase', () => {
  it('lays out intro, closeout check, steps, materials and footer with host buttons', () => {
    render(<WorkflowCase {...props()} />);
    expect(document.querySelector('.wf-case-intro .status')!.textContent).toBe('办理中');
    expect(document.querySelector('.wf-next')!.textContent).toBe('下一步：核对原件');
    expect(document.querySelector('.wf-blockers')!.textContent).toBe('流程尚未结案');
    const record = wf('step')[0];
    expect(record.dataset.value).toBe('review');
    expect(record.className).toBe('primary');
    expect(wf('case-action')[0].dataset.value).toBe('close');
    expect(document.querySelector('.wf-materials .wf-material')!.textContent).toBe('说明尚未填写');
    expect(screen.getByText('正在读取这条办理的反馈…')).toBeTruthy();
    expect(document.querySelector('.form-footer')!.lastElementChild!.getAttribute('data-wf')).toBe('feedback-new');
  });

  it('never shows unreadable incidents or closeout as empty', () => {
    render(<WorkflowCase {...props({ incidents: null, closeout: null })} />);
    expect(screen.getByText('异常记录未读取')).toBeTruthy();
    expect(screen.queryByText('当前流程尚未登记异常。')).toBeNull();
    expect(screen.getByText('暂时无法读取检查结果，请刷新后再决定是否结案或导出。')).toBeTruthy();
    expect(wf('incident-new')).toHaveLength(0);
  });

  it('renders incident rows with their operation buttons', () => {
    render(<WorkflowCase {...props({ incidents: { canHandle: true, rows: [{
      id: 'i1', status: '待处理', title: '执行失败 · 核对原件', note: '<img src=x>', meta: '2026-10-09 · 甲 · 重试 1/3',
      prior: '这条异常登记后，办理记录已有更新。', result: null,
      buttons: [{ label: '登记重试请求', wf: 'incident-action', value: 'i1', operation: 'retry' }, { label: '标记已解决', wf: 'incident-action', value: 'i1', operation: 'resolve' }],
    }] } })} />);
    expect(wf('incident-action').map((b) => b.dataset.operation)).toEqual(['retry', 'resolve']);
    expect(document.querySelector('img')).toBeNull();
    expect(screen.getByText('<img src=x>')).toBeTruthy();
    expect(wf('incident-new')[0].className).toBe('primary');
  });

  it('marks handled, stale and ledger steps, keeps history and an empty action row', () => {
    render(<WorkflowCase {...props({ steps: [
      step({ key: 'a', handled: true, status: '台账已更新', buttons: [], ledger: '更新台账：核对办理',
        result: { note: '已核对', meta: '甲 · 2026-10-09', evidence: ['凭据 7'] }, evidence: '已更新关联台账 · 已保存。',
        history: [{ reason: '材料变化', at: '2026-10-08', note: '无' }] }),
      step({ key: 'b', status: '结果已变化，待重核', stale: '当前业务结果与此前核对不同。', buttons: null }),
    ] })} />);
    const [a, b] = document.querySelectorAll('.wf-timeline > li');
    expect(a.className).toBe('wf-handled');
    expect(a.querySelector('.detail-actions')!.children).toHaveLength(0);
    expect(a.querySelector('.wf-step-heading .small')!.textContent).toBe('更新台账：核对办理');
    expect(a.querySelector('summary')!.textContent).toBe('查看此前办理记录（1）');
    expect([...a.querySelectorAll('.wf-evidence')].map((n) => n.textContent)).toEqual(['凭据 7', '已更新关联台账 · 已保存。']);
    expect(b.className).toBe('');
    expect(b.querySelector('.detail-actions')).toBeNull();
    expect(b.querySelector('.note-block')!.textContent).toBe('当前业务结果与此前核对不同。');
  });

  it('shows file materials with download, error and upload button', () => {
    render(<WorkflowCase {...props({ materials: [
      { key: 'scan', label: '原件', file: { name: 'a.pdf', size: '1.5 KB', href: '/api/x/attachments/f1' }, button: { label: '替换原件', wf: 'upload', value: 'scan' } },
      { key: 'bad', label: '坏件', file: { error: '原件校验失败' }, button: null },
      { key: 'none', label: '未传', file: null, button: { label: '上传原件', wf: 'upload', value: 'none' } },
    ] })} />);
    expect(document.querySelector('a[download]')!.getAttribute('href')).toBe('/api/x/attachments/f1');
    expect(screen.getByText('原件校验失败').className).toBe('error');
    expect(screen.getByText('尚未上传')).toBeTruthy();
    expect(wf('upload').map((b) => b.dataset.value)).toEqual(['scan', 'none']);
  });

  it('stacks sidebar notes around the materials and renders policy citations', () => {
    render(<WorkflowCase {...props({
      materials: [], materialsEmpty: '原件随关联业务留存，请打开原业务查看与补充。', materialsButton: null,
      sidebarTop: [
        { title: '合同审查与定稿', className: 'note-block', aria: '合同审查核对状态', items: [{ text: '本人定稿：已保存\n线下签署：待登记' }, { lead: '下一步：', text: '核对原件' }, { button: { label: '打开原合同', wf: 'legal-source' } }] },
        { title: '办理对象', items: [{ text: '合同 · C-1' }] },
        { title: '本事项制度依据', className: 'section-gap', policy: null, items: [] },
        { title: '本事项制度依据', className: 'section-gap', items: [], policy: { problems: ['制度已更新'], requirements: ['离职证明 → 原件：待补充'], sources: [{ summary: '离职制度 · 第 2 版', citation: {
          title: '离职制度', revision: 2, clause: 3, heading: '材料', text: '提交证明', materials: ['离职证明'], source_reference: 'HR-1', effective_on: '2026-01-01', approval_reference: 'A-1', policy_id: 'p1',
          source: { original: { id: 'o1', filename: '制度.pdf' }, locator: '第 3 页', method: 'exact-text-and-human', actor: '乙', on: '2026-01-02' } } }] } },
      ],
      sidebarBottom: [{ title: '交接前下载归档包', className: 'note-block section-gap', items: [{ text: '请只交给有权接收的人。' }] }],
      feedback: { state: 'ready', rows: [{ id: 'f1', note: '步骤太多', meta: '待处理 · 第 1 版 · 2026-10-09', button: { label: '处理反馈', wf: 'feedback-manage', value: 'f1' } }] },
    })} />);
    const aside = document.querySelector('.wf-materials')!;
    const headings = [...aside.querySelectorAll(':scope > h3, :scope > section > h3')].map((n) => n.textContent);
    expect(headings).toEqual(['合同审查与定稿', '办理对象', '本事项制度依据', '本事项制度依据', '办理材料', '办理记录', '交接前下载归档包', '流程改版反馈']);
    expect(screen.getByLabelText('合同审查核对状态').querySelectorAll('br')).toHaveLength(1);
    expect(aside.querySelector('strong')!.textContent).toBe('下一步：');
    expect(screen.getByText('原件随关联业务留存，请打开原业务查看与补充。')).toBeTruthy();
    expect(wf('materials')).toHaveLength(0);
    expect(screen.getByText('尚未关联制度；当前只按流程模板检查。不能据此声称符合公司全部制度。')).toBeTruthy();
    expect(document.querySelector('button[data-policy="open"]')!.getAttribute('data-id')).toBe('p1');
    expect(document.querySelector('a[download]')!.getAttribute('href')).toBe('/api/people/policies/p1/originals/o1');
    expect(document.querySelector('#wf-feedback button[data-wf="feedback-manage"]')!.getAttribute('data-value')).toBe('f1');
  });

  it('reports a feedback read failure in place', () => {
    render(<WorkflowCase {...props({ feedback: { state: 'error' } })} />);
    expect(document.querySelector('#wf-feedback')!.textContent).toContain('暂时无法读取反馈');
  });
});
