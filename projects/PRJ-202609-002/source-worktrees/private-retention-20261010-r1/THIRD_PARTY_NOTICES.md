# 第三方组件与引用说明 — integration 0.1.0-rc.1-lan

## 2026-11-03 源码整合增量：采购、库存、应付、付款与总账（开发中）

本轮已实际引入并移植 `YunaiV/ruoyi-vue-pro` 固定提交 `4e0818dcd0db060a14427b96b939404a7f259451` 的采购金额与占用量校验、库存余额/流水插入、凭证借贷平衡和付款上限规则。原Java文件、MIT许可证、原文件摘要及本地函数映射保留于 `provenance/erp-business/`。`core/erp_business/upstream_rules.py`及相关调用是实际使用的Python/Decimal移植，不是仅引用架构。

Java/Spring/MyBatis持久化与权限适配器由现有Store/FastAPI/账号权限替换；收货暂估、三单匹配、应付、付款/退款、冲销、历史快照及前端桥接是本项目新增实现，不能称为完整芋道FMS已嵌入。没有采用Frappe/ERPNext的GPL业务代码，没有启动独立ERP服务或新增运行依赖。后续若增加其他开源代码，继续逐项记录来源和许可。

当前只完成源码编写和静态语法检查；原运行实例与业务数据未改，集成和回归测试按用户要求留到开发完成后。本节是采用事实，不能替代后续整体运行验收。

日期：2026-09-16。范围：中心主机内网真实/合成数据显式分离的发布候选包，不是完整产品 SBOM 或许可法律结论。

## 依赖调用与原程序集成

新增公共/合同/HR/行政代码调用既有运行时的 FastAPI 0.141.1（MIT）、Starlette 1.6.0（BSD-3-Clause）、Uvicorn 0.52.4（BSD-3-Clause）、Pydantic / itsdangerous / httpx，以及 CPython SQLite 标准库。精确版本来自原 rc.2 包的分发元数据；全部 43 项 Python 第三方分发版本、依赖性质和许可文件见 `provenance/finance-rc2-third-party-inventory.json`，原声明保留在 finance/ 中。

财务 rc.2 以独立子进程集成，不替换其业务实现，payload 原文件保持不变。原 ZIP SHA-256：`d3574531896190e726a2ae99e31d2b7bf8b8a562842cdc2dc1a8fda3996dfb55`。清单 SHA-256：`ea0b5b8dac9aad194a1a5675b2e09a6c91dc342373076dae5921601298e80cef`。

restic 0.19.1（BSD-2-Clause）附加完整根许可证于 `licenses/restic-LICENSE.txt`。来源：[固定提交 LICENSE](https://github.com/restic/restic/blob/6aa3a516ce654808a1f28f9fa21e9b7c8e6e90bf/LICENSE)。只补随附声明，不改原 finance payload；Go 传递依赖声明仍需核验。

Caddy v2.11.4（Apache-2.0）作为 Windows x64 内网 HTTPS 反向代理二进制打包，来源为 GitHub release `v2.11.4`，压缩包 SHA-256：`1708333f79e274c7697285afe6d592ab39314e0b131e9ec6bea08ad27df62ebf`。该固定发行包的 LICENSE 原文随附于 `licenses/caddy-LICENSE.txt`，其他声明以上游发行包及[上游许可证](https://github.com/caddyserver/caddy/blob/v2.11.4/LICENSE.txt)为准。Caddy 只作边缘代理，不复制或修改业务代码；本候选包不宣称完成完整 Go 传递依赖 SBOM。

PyMuPDF 1.28.2 现用于本地可复制文字 PDF 检查/提取；其 AGPL-3.0 / Artifex 商业许可适用性尚待结合实际使用方式专业复核。未购买许可或默认豁免。CPython、Pillow 等原生组件及所有 Go/npm/模型权重的完整许可链尚未审计。

## 业务模式参考，不是复制源码

上游固定提交和原文件路径保存在 `provenance/upstream-reference-pins.json`：

- HRMS（GPL-3.0）：入职/离职任务结构，映射到 `people_domain/service.py` 的自写测试清单。
- ERPNext（GPL-3.0）：申请批准、物品领用归还模式，映射到自写行政状态转移。
- OpenContracts（MIT）：原文证据与候选人工确认模式，映射到 `legal_domain/service.py` 的自写标签跨度/版本记录。
- Docling（MIT）、Paperless-ngx（GPL-3.0）：候选研究，未安装或复制业务源码。

本轮没有把这些上游业务实现放入产品，没有安装其完整服务或镜像。不能因“借鉴”改写成“已接入”。本轮自写代码不构成对历史全部代码来源的审计结论。

## 开发与测试工具

Playwright CLI 0.1.19 及既有隔离 Chromium 仅用于本轮无头浏览器测试，不打入产品运行时。pytest 使用既有锁定开发解释器，不在生产包中临时安装。前端使用本机系统字体，无下载字体、图标、CDN 脚本或第三方 UI 模板源码。

## 凭据与模型

不随包包含真实 API key、真实数据库、会话 Cookie、个人文件或 Harness 凭据。硅基流动属于外部 API 服务，不是开源源码引入。本轮不发送合同/HR/行政数据到云端。DeepSeek Harness rc.7 是既有独立资产，不在该 ZIP 中。

rc.1 新增自有 `deploy/finance_live.py` 适配器，调用原财务运行时的认证和 SiliconFlow profile；未复制新第三方业务代码，未改变已冻结财务 payload。测试使用虚构凭据验证启动链路，不等于已验证真实 API 余额或模型识别质量。

## 2026-09-28 本地合同 OCR 开发增量（尚未进入中心发布包）

`core/local_pdf_ocr.py` 为本项目自写的离线调用与完整性校验适配器，调用 RapidOCR 3.9.2（Apache-2.0 声明）、ONNX Runtime 1.23.2（MIT 声明）及随 RapidOCR 发行包提供的 PP-OCRv6 small 检测/识别和方向分类模型。PyMuPDF 1.28.2 负责 PDF 检查与页渲染，未复制第三方业务源码。适配器按三个 ONNX 文件的固定 SHA-256 核对，再传入绝对本地模型路径；不允许运行期下载模型，也不发送合同原件到云端。开发环境的实际调用、页级核对和合成用例证据见 `core/DOCUMENT-INTAKE.md` 与本轮报告。

[RapidOCR 官方 README](https://github.com/RapidAI/RapidOCR/blob/main/README.md) 明确模型权利归百度；工程代码的 Apache-2.0 声明不自动覆盖模型权重的再分发许可。权重、ONNX Runtime、OpenCV、NumPy 等新增组件的完整许可证/NOTICE 与二进制来源审查、以及既有 PyMuPDF AGPL/商业许可适用性仍是发布门槛。当前文件仅记录采用事实，不构成法律许可意见，不表示旧 `0.1.0-rc.1-lan` 包已包含 OCR。

## R27 销售与收款例程增量

固定来源仍为 YunaiV/ruoyi-vue-pro@4e0818dcd0db060a14427b96b939404a7f259451（MIT，Copyright (c) 2021 ruoyi-vue-pro）。新增保留 ErpSaleOutServiceImpl.java、ErpSaleOrderServiceImpl.java、ErpFinanceReceiptServiceImpl.java，逐文件匹配固定Git树blob并记录SHA256。实际移植净额/税额汇总、订单交付数量上限和收款分配汇总，见provenance/erp-business/SOURCE-MAP.json。优惠和其他费用取零，不宣称整个上游销售/财务模块或Spring/MyBatis运行时嵌入。

客户、服务验收、批次成本、发票原件登记、抵减与退款归属、跨期冲销、当前权限/事务/GL/页面/报告连接为本项目新增适配代码。未复制新的GPL业务实现，未新增独立ERP部署或运行依赖。本批仅静态语法检查，所有业务/页面/集成/回归验证均未运行。


## R27 损益结转金额例程增量

固定来源 YunaiV/ruoyi-vue-pro@4e0818dcd0db060a14427b96b939404a7f259451，MIT，Copyright (c) 2021 ruoyi-vue-pro。新增保留 FmsClosingVoucherServiceImpl.java 与 FmsClosingPeriodServiceImpl.java，两者均对照该提交的 Git 文件对象核对原文并记录 SHA256。

实际移植 buildProfitLossEntries 中按借贷净额生成反向源分录及目标汇总的金额例程到 core/erp_business/upstream_rules.py:profit_transfer_amounts，采用 reverseBalance=true，保留归属组合并使用公司显式配置的一个权益用途；前置未结转余额由现有完整凭证/总账计算。未采用上游删除原结转后重新生成的业务行为，使用保留原审批/凭证/报告的新冲销及重新审批。

FmsClosingPeriodServiceImpl 仅为参考原文，不计为整服务移植。来源指纹、账号角色/禁止自批、零金额月份核对、月份锁与逆序纠错、经营收支和结转分列、页面/报告/事务桥接为本项目适配。未引入独立ERP或Spring/MyBatis依赖，不宣称法定报表/纳税或完整上游FMS运行时已实现。业务及集成回归继续等待全部源码完成后统一执行。


## Cwork roster rule subset (Apache-2.0)

Copyright 2026 Suruch Chakrapeesirisuk.

Pinned repository: https://github.com/SuruchBoss/Cwork at 16bf189249ec926373ef2bcd4db072dfc7ce84d3.

The inclusive date-range overlap and per-day override/weekly schedule resolution in core/roster_rules.py are a modified Python port of backend/src/modules/attendance/domain/roster.ts. The port carries the original copyright/SPDX and modification notice. Original source, complete Apache 2.0 LICENSE and NOTICE are retained in provenance/hr-workforce; UPSTREAM.json records Git blob/SHA256 integrity and the precise adoption. Selected attendance-calculator.ts rules are now a modified port in core/attendance_rules.py, called by the daily attendance service. See the separate adoption and modifications below. No Cwork NestJS/Prisma runtime, statutory Thai payroll rates, fonts, telemetry or enterprise modules are included. Original NOTICE is retained in full; its other bundled-asset statements describe upstream, not added assets here.


## Cwork daily attendance rule subset (Apache-2.0)

Copyright 2026 Suruch Chakrapeesirisuk. The pinned repository/commit and retained complete LICENSE/NOTICE are unchanged. Selected empty-day, work/break, lateness/early and candidate overtime rules from attendance-calculator.ts are a modified Python port in core/attendance_rules.py. The port carries the original copyright/SPDX and modification notice. Changes pair separate work sessions, flag incomplete/duplicate/break anomalies, omit the upstream missing-shift 480-minute default, floor total elapsed seconds, and require explicit break/actual-leave bases. date.util.ts is preserved as reference only; its Math.round behavior and date-fns/date-fns-tz runtime are not adopted.

Immutable raw punch/evidence records, company/employee authority, retained daily proposals/independent approval/corrections, global raw-punch/leave-share reservations, scoped pages and reports, and minimum payroll reference selection are project adapters. No GPS, biometric identity, clock-device authenticity, Thai statutory rates, automatic wage entitlement or whole Cwork runtime is claimed. Business/UI/download/integration/regression execution remains deferred until the accepted source scope is complete.


## Cwork performance scoring subset (Apache-2.0)

Copyright 2026 Suruch Chakrapeesirisuk. Same pinned commit 16bf189249ec926373ef2bcd4db072dfc7ce84d3, complete LICENSE/NOTICE, and Git blob/SHA256 manifest under provenance/hr-workforce. core/performance_rules.py is a modified Python/Decimal port of selected kpi-scoring.ts achievement, weighted KPI, competency, blend and grade functions, with original copyright/SPDX and modification notice. Changes require explicit nonnegative data, cap/scale/weights and positive baseline gaps, directly cap a zero lower-is-better actual, preserve missing scores as null, require all configured inputs for final scores, and omit missing-component reweighting/all-zero equal-weight fallback.

performance.service.ts, performance.dto.ts and money.util.ts are preserved as reference only. The existing-platform cycle/employee-case assignments, immutable progress/evidence, independent retained plan/manager/final review, controlled calibration, acknowledgement/dispute/correction/cancellation, current per-case permissions and reports are project adapters. No NestJS/Prisma/decimal.js runtime, upstream overwrite/deleteMany workflow or Thai statutory/currency behavior is imported. No business, browser, report-download, integration or regression execution is claimed by this source increment.


## Cwork salary arithmetic subset (Apache-2.0)

Copyright 2026 Suruch Chakrapeesirisuk. Same pinned commit 16bf189249ec926373ef2bcd4db072dfc7ce84d3 with complete LICENSE/NOTICE and exact originals retained under provenance/hr-workforce. core/compensation_rules.py ports selected payroll-calculator.ts sumLines/gross/deduction/employer/net aggregation and thai-tax.ts generic applyBrackets only, with original copyright/SPDX and modification notice. Changes require explicit nonnegative cents, supplied category/tax purposes and ordered bands. No Thai tax tables, annual projection, social-security or whole-baht rules are imported into runtime; the preserved full originals are source references. compensation.service.ts is reference only: the project uses retained date-window replacement approvals rather than overwriting original effectiveTo dates.

CN cumulative-withholding inputs and explicit approved rule versions, private structures/effective assignments, retained segmented provisional/final calculation sources, independent approval/inactivation and scoped Excel/Chinese reports are project adapters. No automated filing, bank payment or statutory compliance acceptance is claimed. Business/UI/download/integration/regression and assembly remain unexecuted. The future assembler source now includes a narrow fixed-file LICENSE/NOTICE/TS provenance exception and integrity gate; it has not been run.

## Personal actual-income and opening partition port

SuruchBoss/Cwork@16bf189249ec926373ef2bcd4db072dfc7ce84d3, Apache-2.0, Copyright 2026 Suruch Chakrapeesirisuk. `year-to-date.ts` add/sum partition arithmetic is modified in `core/payroll_receipt_rules.py` and called by the actual receipt ledger and cumulative snapshots. Changes use explicit current-employer CNY gross/exempt/withheld opening and confirmed records, reject missing opening data and preserve reviewed coverage. Original NONE/default-zero, previous-employer merge, Thai tax/SSO/projected withholding and filing behavior are not adopted. The exact original, LICENSE, NOTICE and hashes remain in `provenance/hr-workforce`. No upstream runtime is deployed.

The first-party `core/compensation_receipt_basis.py` connects those confirmed totals to explicitly dated retained salary calculations. It freezes original approved receipt references for historical calculations and checks current ledger versions for new adoption/accounting release. Three prior-income facts may come from that ledger; deduction/relief evidence remains explicit. Expected dates are calculation inputs, not actual-payment or filing proof. This adapter adds no upstream statutory parameters or automatic bank/tax authority; runtime and consolidated acceptance remain unexecuted.

The first-party `core/payroll_zero_net.py` adds evidence-backed zero-net personal salary facts through the existing archived batch, approved accounting release and posted accrual. It creates no substitute bank receipt. These confirmed income/exempt/withheld facts reuse the same partition arithmetic; active source reservations also guard native batch changes and accrual reversal. Noncash positive-net settlements and actual tax refunds remain separate source work; no additional statutory, banking or filing implementation is adopted.

The first-party `core/payroll_deduction_clearing.py` adds explicit other-deduction classification, private original-evidence hashes, retained public release summaries and separate payroll control-account balances. It reuses the existing Decimal/CNY helpers and retained salary release/GL workflow. Employee-advance documentation from Frappe HR was reviewed as a functional reference only; no Frappe code, DocType or dependency is included in this increment. Employee-loan request/disbursement/expense-offset/repayment source integration remains open; this transit liability does not itself clear a loan or authorize a deduction.

The first-party employee-advance application adapters (`core/employee_advance_*`, `core/erp_office_employee_advances.py`, its report adapter and matching web module) reuse existing platform identity, employee bindings, function assignments, finance Store, typed original evidence and immutable report generation. Applications, retained approval/revocation and corrections are distinct from actual cash and native employee receivables. Frappe HR remains functional reference only in this increment; no new upstream code, dependency or standalone deployment is adopted. Actual disbursement, expense clearance, repayments and salary offsets remain open source-development scope.

The first-party `core/employee_advance_funding.py` now connects approved private requests to the existing native cash classification/reservation and GL workflow. Actual funded amounts create typed native employee-loan receivables using the existing finance model, normalization, original-evidence and claim checks in the same verified participant transaction; no separate receivable engine or bank command is introduced. Original request/cash proofs, exact source bindings, independent reversal and ledger/source-difference reports are retained. Expense clearance, cash returns, salary offsets and explicit legacy-loan adoption remain open; Frappe remains reference only and all runtime acceptance is deferred.
