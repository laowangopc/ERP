# 输出清单

2026-10-05续记：新增[F-15 多月经营指标与趋势只读投影](../../../PRJ-202609-002/deliverables/f15-management-metrics-20261004/REPORT.md)；代码、受限 Agent 工具和网页展示已写入，直接专项 **46 passed / 1 warning**，候选包、包级 smoke 和全量回归待补。其余历史输出保持原时效与限制，不将本增量写成中心或生产验收。

2026-09-10最新状态见[正式项目索引](../../../../../项目/PRJ-202608-006/OUTPUTS.md)及[复核提示修正报告](../../../../../项目/PRJ-202608-006/deliverables/PRJ-202608-006_复核提示修正与验证_20260910.md)：340项相关测试通过、未重启业务服务。下表保留各报告历史时效，其中旧“当前完整回归”不代表2026-09-10全量回归。

| 输出 | 路径 | 当前状态 |
| --- | --- | --- |
| G1 关闭矩阵 | [矩阵](reports/stage0/G1-CLOSURE-MATRIX-20260901.md) | 本机/合成范围的本人票据主链为 `PASS-INTERNAL`；中心主机、正式 A+B/BitLocker、真实票据和财税法务/CEO 门逐项保持 `INCOMPLETE` |
| DataRoot 丢失恢复补充 | [设计](docs/superpowers/specs/2026-09-01-receipt-disaster-recovery-design.md)、[计划](docs/superpowers/plans/2026-09-01-receipt-disaster-recovery-plan.md)、[关闭报告](reports/stage0/DISASTER-RECOVERY-CLOSURE.md)、[命令回执](reports/stage0/DISASTER-RECOVERY-COMMAND-RECEIPTS.md) | `PASS-INTERNAL-WITH-EXPLICIT-INPUTS`：精确 snapshot/配置/仓凭据/固定工具可离机取得时，不依赖原 SQLite 的恢复副本验证已通过本机合成与测试拥有的真实本机 A+B 技术验证；不冒充整机全部输入全损，不授权生产切换 |
| 当前功能闭环记录 | [结果](reports/stage0/FUNCTION-CLOSURE-RESULT.md) | 普通票据逐张云同意、人工复核、归档、私有搜索、月包和手工备份入口已补齐；完整业务旅程为受控合成证据，不等于真实票据总体准确率 |
| 当前全 SiliconFlow 模型迁移 | [报告](reports/stage0/SILICONFLOW-ALL-MODELS-MIGRATION.md) | OCR、分类及 Harness 当前均固定硅基流动；合成票据云测只到 `REVIEW_REQUIRED` 且零确认/台账，空核心 Harness 只实测一次预算工具；两张既有真实票未发送 |
| GLM Flash 初始接入与首次实测 | [配置](docs/GLM-FLASH-SETUP.md)、[接入报告](reports/stage0/GLM-INTEGRATION-REPORT.md)、[首次实测](reports/stage0/GLM-LIVE-REPORT.md) | 首次合成V201为GLM视觉HTTP200、主分类HTTP429，暂停与未知预留保留、重开未重发。该历史结果不由后续其他链路成功改写；不修改Harness全局模型 |
| GLM 分类受控降级 | [降级报告](reports/stage0/GLM-FALLBACK-REPORT.md) | 仅主分类新收到HTTP429/1305时最多调用备用一次；备用独立真实HTTP200，GLM整链实测被视觉1305阻断，全真实自动降级链仍未通过；历史暂停任务不自动补调 |
| SiliconFlow 国际站视觉接入 | [配置](docs/SILICONFLOW-SETUP.md)、[接入报告](reports/stage0/SILICONFLOW-INTEGRATION-REPORT.md) | 两种合成PNG各比较9B/32B一次；新根合成V201的硅基OCR→GLM主分类均HTTP200，待人工复核、未降级、重开未重发、零确认/台账。共6次生成（5硅基＋1GLM），硅基token估费USD0.00049220，非扣款回执或总体准确率 |
| 支付金额候选映射修复 | [修复报告](reports/stage0/PAYMENT-AMOUNT-FIX-REPORT.md) | 明确CNY且无冲突/部分付款/退款等歧义时生成总额候选；110新增＋19既有定向用例通过。仅固定两票、四份已保存OCR离线重放后每模型关键字段6/6，原云端4/6保留；不回填历史、不自动确认。该轮全量3FAIL保留，后续修复见下一行 |
| 当前完整离线回归与Harness请求流/进程测试修复 | [修复报告](reports/stage0/HARNESS-STREAM-PROCESS-FIX-REPORT.md) | `721da63`：2797 PASS / 5 SKIP / 0 FAIL / 0 ERROR，2802唯一用例（含8浏览器）；两项Harness请求流问题与进程测试时序问题已关闭，生产进程身份校验未放宽。5项跳过仍未验证，不代表服务已启动、G1或中心主机部署通过 |
| 正式设计规格 | `docs/superpowers/specs/2026-08-21-finance-receipt-archive-design.md` | 用户已于 2026-08-22 明确通过 |
| 新版离线预览恢复 | [运行验证记录](reports/stage0/PREVIEW-RESUME-REPORT.md) | 2026-08-31本机8765以修复代码启动；原3份合成票据保留，14张表/12文件一致，核心只读页面通过，无新增云调用；不代表后续持续在线或中心主机可用 |
| Stage 0 实施计划 | `docs/superpowers/plans/2026-08-22-finance-receipt-archive-stage0.md` | Task 1-14 已实施并完成内部冻结验收；外部门继续独立 |
| Task14 编号化用例 | `reports/stage0/TEST-CASES.md` | 29 个原 ID 与 RT 内部用例已固定并执行；EXT 用例已定义，外部执行仍未完成 |
| Task14 历史冻结测试报告 | `reports/stage0/TEST-REPORT.md` | 历史r4：1703 PASS/6 SKIP + 浏览器6 PASS，221源unchanged；原证据保留且仅覆盖当时基线。当前完整离线回归以上述721da63修复报告为准 |
| 工作台本地回环真实浏览器 QA | `reports/stage0/QA-REPORT.md` | 保留 r3 人工 QA 历史和 favicon 404 观察项；不宣称旧预览还在运行，也不将旧评分当作新版评分 |
| 工作台可用性补齐 | `reports/stage0/UX-P0-REPORT.md` | 逐项候选问题、重复件关闭与原票导航已实施；聚焦和桌面/窄屏 6 条浏览器流程通过，完整冻结结果另见 TEST-REPORT |
| 私有归档搜索 | `reports/stage0/SEARCH-TEST-CASES.md`、`reports/stage0/SEARCH-REPORT.md` | 搜索页面、分页、当前六字段复核、损坏隔离与桌面/窄屏流程已实施；保留专项证据，后续已纳入721da63完整离线回归，不代表真实部署验收 |
| 既有30输入逐件离线闭环 | `reports/stage0/SAMPLE-LOOP-TEST-CASES.md`、`reports/stage0/SAMPLE-LOOP-REPORT.md`、`fixtures/expectations/receipt-loop-v1.json` | 独立字段期望、服务链/HTTP流程与只读证据校验已完成；26归档、1重复关闭、1拒绝、2待人工，非真实OCR |
| 12件多版式合成补充v2 | `reports/stage0/REPRESENTATIVE-V2-REPORT.md`、`fixtures/representative-v2/`、`output/pdf/representative-v2-sample-book.pdf` | 17页视觉检查、独立真值、实际服务链及证据负例验证；6确认/5待人工/1识别失败。异常后新月包被阻止，非真实OCR或30张代表性验收 |
| Task14 快照/恢复报告 | `reports/stage0/RESTORE-REPORT.md` | 测试拥有根的 checkpoint 完整性已验证；指定 A+B/物理介质仍为外部门 |
| 持久运行时与精确 Start/Stop | `app/src/finance_receipts/runtime/` 与 `scripts/*Stage0*.ps1` | 已实施；只限 `127.0.0.1`、单写者。`siliconflow-synthetic` 只接受固定合成哈希；`siliconflow-receipts --allow-receipt-cloud` 在本人逐张明确同意后接受通过入站校验的普通票据；均不自动切换 |
| 威胁模型与白名单工具实现证据 | `deliverables/THREAT-MODEL-EVIDENCE.md` | r4 内部证据本身未覆盖真实会话；后续空核心单预算工具证据见全模型迁移报告。七工具真实业务验收、目标主机和云条款等外部门仍未完成 |
| 编号化测试用例与 30 个合成输入 | `reports/stage0/TEST-CASES.md`、`fixtures/manifest.json`、`fixtures/generated/` | 登记字节未改，既有输入逐件离线流程已补齐；前25个同模板，代表性业务样本仍不足；只有测试根内合成包，无正式对外交付包 |
| Harness rc.7 升级、回滚与回环验收报告 | `../../技术资产/deepseek-harness/DEEPSEEK_HARNESS_rc7升级验收_20260821.md` | 已通过；服务已停止，未配置密钥或票据 |
| 指定真实 A+B 备份恢复验收 | 外部指定证据 | 未开始；不以测试根演练代替 |
| 30 个合成输入离线验证报告 | `deliverables/SAMPLE-30-REPORT.md` | 已完成证据整理与限制说明；不称 30 张业务票据/真实 OCR 验证通过 |
| G1 申请材料 | `deliverables/G1-APPLICATION-DRAFT.md` | 草案已建立，未提交；代表性验证、真实环境与合规书面结论均未关闭 |
