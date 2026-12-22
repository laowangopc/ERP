# 经典页面迁移到 React：总计划

目标：`web/*.js` 中仍直接拼 HTML 的页面全部改由 React 页面（`frontend/src/pages`）绘制。
接口、业务规则和权限不变。

## 做法（每个模块相同）

- 宿主模块（`web/*.js`）保留：读取、过期结果拦截、全部文字与判断、写入及重试。
  页面只负责排版。
- 按钮保留原有 `data-*` 属性，表单保留原有 id 和字段名，原来的委托点击/提交监听不变。
- 通过 `window.ErpReact.mount(page, host, props)` 挂载。列表挂到 `#content`，弹窗页挂到
  `#dialog-body`；弹窗关闭或换内容时卸载。
- 每个模块：Vitest 页面测试 + 原有 Python/Node 测试（测试替身用
  `tests/workflow_case_view.js` 里的序列化函数）+ 本地浏览器实测。
- 只剩“正在读取 / 读取失败”这类一行状态提示时可保留 HTML。

## 进度

已完成：流程审批全部（`workflows.js`、`workflow_recurring.js`、`people_policy_workflow.js`），
以及早先已迁移的业务工作台、人力工作台等页面。

| 批次 | 模块 | 状态 |
| --- | --- | --- |
| A 提醒与办公流程 | reminders（471ddac）, office_workflows（aa40be6） | 已完成 |
| B 法务与行政台账 | legal、legal_library、legal_resolution、labor_contracts、seals、documents、renewals、meetings | 已完成 |
| C 财务 | **finance_accounts、cashbook、obligations、bank、reimbursements（已完成）**, finance_planning, finance_forecast, finance_forecast_agent, payroll, payroll_agent, **subscription_billing（已完成，随 renewals 一起）**, purchases, office_money, office_receipts, office_procurement | 进行中 |
| D 人力 | recruitment, recruitment_agent, private_candidates, private_people, employment, employee_materials, offboarding_settlement, offboarding_expenses, leave_balances, time_policy, time_requests, people_policies | 待办 |
| E 行政与办公 | assets, stock, service_requests, office, office_work_items, office_attribution, office_review, office_agents, office_contracts, office_sheets, office_inventory, office_business, office_people | 待办 |
| F 平台外壳（最后） | agent_context, agent_request, harness, erp, erp_attribution, shell, app | 待办 |

每完成一个模块，在此表更新状态并注明提交。

## 注意事项（迁移中发现）

- React 在 `mount` 返回后才渲染，挂载后不能立刻 `$('#表单')` 并在表单元素上挂属性；
  改为在模块里按表单 id 保存上下文（见 `office_workflows.js` 的 `contexts`）。
- 流程中心需要“公司统一账号”模式，本地 synthetic 服务无法实测，改用模拟接口做浏览器检查。
- 合同履约（`legal.js`）的清单“再添加一项”改由 React 在表单内自行加行，并向表单派发 `input` 事件，
  让宿主照旧作废旧的命令 key；vm 测试的页面序列化放在 `tests/legal_view.js`。
- 解除 / 争议记录（`legal_resolution.js`）原用 `#dialog-body` 的 innerHTML 快照判断弹窗是否已换，
  改为比对挂载时的页面元素（bridge 同步创建）。两个固定哈希的 runner 随之更新，并同步改了
  `tests/resolution_test_inputs.py` 里的大小与摘要。
- 文件档案（`documents.js`）的表单上下文按表单 id 保存，提交时再带上被提交的表单元素，
  原来“表单仍在页面且是当前表单”的检查不变；页面文件命名为 `DocumentArchive.tsx`，
  避免与已有的 `Documents.test.tsx`（制度与模板）混淆。
- 续期与订阅（`renewals.js`）和订阅账单（`subscription_billing.js`）一起迁移：账单区原本是事后插入续期详情的
  HTML，现在由详情页接收一个 `load` Promise，账单核对完再补上，不重绘整页。账单表单里的核对结果
  是单独挂载在 `[data-billing-preview]` 空节点上的页面，字段仍属于外层表单。
- 会议决议（`meetings.js`）：填写中途去上传原件再返回时，草稿与已选原件改为作为默认值传给表单，
  不再在表单出现后逐个回填。
- 财务账户选择器：React 表单用 `FinanceAccountsUI.choices()` 取数据、由 `AccountPicker` 绘制
  （原 HTML 版 `picker()` 已随银行模块迁移删除）。
- 应收应付（`obligations.js`）的分期增减、来源查找、员工归属联动和可结算资金查找都放在 React 状态里；
  改变提交内容时向表单派发 `input` 事件，让宿主作废旧的命令 key。
- 文本框带默认内容时，外层 label 的文字会包含该内容，原有 `aria-label` 必须保留。
- `tests/browser-cashbook.js` 可在本地复用：用 `tests/seed_cashbook.py` 造数据，改端口与上传文件即可。
- 银行流水（`bank.js`）用弹窗内页面元素判断候选结果是否过期（不再比对 innerHTML）；选中的候选只存在
  `s.selection`，换页即清空。`bank.js` 或其 runner 改动后要同步 `tests/bank_pagination_test_inputs.py` 的大小与摘要。
- 费用报销（`reimbursements.js`）：表单打开期间宿主才得到的内容（增减明细、发票和收付款查找结果）
  通过页面的 `attach` 交回的更新函数推入，不重绘表单，已填内容保留。
- 银行和报销的 vm 测试页面序列化放在 `tests/finance_view.js`。银行控制器测试在 Linux 上可运行：
  设 `PRJ002_TEST_RUNTIME_BASE=/`、`PRJ002_BANK_INTEGRATION_ROOT`、`PRJ002_BANK_RUN_ROOT`（含 observations 目录），
  并在本地替换固定的 node 摘要。
