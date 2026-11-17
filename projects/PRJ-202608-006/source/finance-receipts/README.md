---
文档类型: 研发参与项目说明
项目编号: PRJ-202608-006
项目名称: 公司财务票据归档闭环
状态: 本人票据云识别与归档主链已接通 / 中心主机与正式备份未验收
最后更新: 2026-10-04
---

# PRJ-202608-006 研发侧工作区

## 2026-10-04 F-15 续记

已加入财务近六个月经营指标与趋势只读投影：服务端按月汇总经营、非经营和未分类现金流，附带计划偏差、问题数、预算预警及类别排行；公共底座仅暴露固定近期范围，网页工作台展示趋势卡片。该增量已经过静态校验，但专项测试、候选包和全量回归需在 D 盘空间恢复后补做；不替代会计利润、税务或银行余额。

本项目建设仅供公司内部、仅由用户本人使用的财务运营智能体。第一阶段只覆盖票据归档闭环，不做 SaaS，不替代法定记账报税、持证专业判断或第三方代账责任。

## 2026-09-10 状态入口

[正式项目入口](../../../../../项目/PRJ-202608-006/README.md)与[本轮复核提示修正报告](../../../../../项目/PRJ-202608-006/deliverables/PRJ-202608-006_复核提示修正与验证_20260910.md)已同步。未评分改为核对提醒、缺失字段重复问题去重；340项相关测试及11个子测试通过，含6项原生Windows浏览器测试。现有业务服务未重启，真实票据质量、正式中心主机与备份验收仍待完成。下文8765及旧完整回归均为对应日期的历史记录，不代表当前在线或本轮全量回归。当前源码含HEAD之外的既有增量，最新源文件绑定见本轮报告的346文件快照，不用旧提交号替代。

## 当前授权

- 可以完成隔离设计、只读预检、脱敏样本、编号化测试、失败恢复和备份恢复演练。
- 2026-08-31 的模型接入与合成测试是历史授权边界。2026-09-01 用户在实际上传票据后明确要求“继续闭环功能”；本轮据此增加普通票据云识别及本人逐张授权入口。模型密钥仍只在 Windows 凭据库中；开发实测只发送合成输入，两张既有真实上传票据未自动发云、未改写或确认。
- 用户已于 2026-08-21 单项授权并完成 DeepSeek Harness `rc.6 -> rc.7` 隔离升级；该授权不包含后续版本升级、生产写入、开放公网或其他设备访问。
- 本轮本人受控功能试用不冒充 G1、长期生产部署或代账/税务验收。中心主机地址、正式 A/B 仓、跨设备访问及整机重启门仍未完成。

## 当前入口

- [2026-09-01 G1 关闭矩阵](reports/stage0/G1-CLOSURE-MATRIX-20260901.md)：明确区分本机/合成范围 `PASS-INTERNAL` 的本人票据主链、`PASS-INTERNAL-WITH-EXPLICIT-INPUTS` 的 DataRoot 丢失恢复软件路径，以及必须在真实中心主机/正式介质/真实票据上关闭的外部门。
- [DataRoot 丢失恢复补充设计](docs/superpowers/specs/2026-09-01-receipt-disaster-recovery-design.md)、[实施计划](docs/superpowers/plans/2026-09-01-receipt-disaster-recovery-plan.md)与[关闭报告](reports/stage0/DISASTER-RECOVERY-CLOSURE.md)：在精确 snapshot、配置、仓凭据和固定工具仍可离机取得时，不依赖原 SQLite 的独立恢复副本路径已通过本机合成和测试拥有的真实本机 A/B restic 技术验证；不冒充整机/凭据/工具同时全损，也不授权生产切换、内网开放或自动清理。
- [2026-09-01 功能补齐与当前运行记录](reports/stage0/FUNCTION-CLOSURE-RESULT.md)：当前 `8765` 已改为显式普通票据云模式，原14张表与5张原件不变。当前全 SiliconFlow 合成云测只证明 OCR、分类进入 `REVIEW_REQUIRED`，零确认、零台账；人工复核归档、搜索和月包是此前另一条受控合成业务旅程的证据，两者不得拼成真实业务全链验收。下列旧离线/合成专项报告保留为历史证据。
- [票据云识别、归档和备份使用说明](docs/RECEIPT-CLOUD-OPERATIONS.md)：新旧票据入口、启动保护、备份配置、离线恢复限制与待部署项。
- [独立Harness财务会话入口](reports/stage0/HARNESS-FINANCE-SESSION-ENTRY.md)：复用rc.7，当前固定硅基流动 `Qwen/Qwen3.5-9B`；最终 relay 53项和Python/真实内核23项通过，隔离空核心的真实云会话完成一次工具调用和最终答复。旧GLM 429记录保留为历史，不代表当前链路。
- 正式设计：`docs/superpowers/specs/2026-08-21-finance-receipt-archive-design.md`
- Stage 0 实施计划：`docs/superpowers/plans/2026-08-22-finance-receipt-archive-stage0.md`
- Harness rc.7 升级证据：`../../技术资产/deepseek-harness/DEEPSEEK_HARNESS_rc7升级验收_20260821.md`
- 输出索引：`OUTPUTS.md`
- 风险与门禁：`RISKS.md`
- 工作记录：`WORKLOG.md`
- [GLM Flash 接入与安全配置](docs/GLM-FLASH-SETUP.md)：视觉 `glm-4.6v-flash`、主分类 `glm-4.7-flash`；仅主分类新收到 HTTP429/1305 时降级至 `glm-4.1v-thinking-flash` 一次。首次合成 V201 为视觉200、主分类429；后续备用独立HTTP200，但GLM整链探测被视觉1305阻断，全真实自动降级链仍未通过。见[首次实测](reports/stage0/GLM-LIVE-REPORT.md)、[降级验证](reports/stage0/GLM-FALLBACK-REPORT.md)及[初始接入](reports/stage0/GLM-INTEGRATION-REPORT.md)。
- [SiliconFlow 全链路接入](docs/SILICONFLOW-SETUP.md)：当前可启动的票据OCR、分类与Harness推理均固定使用 `Qwen/Qwen3.5-9B`。普通票据无自动跨供应商降级；错误保留现场并转人工。历史GLM代码和报告仍可审计，但新的GLM运行入口已停用。
- [全模型迁移报告](reports/stage0/SILICONFLOW-ALL-MODELS-MIGRATION.md)：记录当前模型、账户端点、真实合成云测、回归、旧入口停用和8765无损切换证据。
- [支付金额候选修复](reports/stage0/PAYMENT-AMOUNT-FIX-REPORT.md)：明确且唯一CNY、金额有效一致且无部分付款/退款等歧义时，“支付金额”可参与总额候选；四份已保存OCR仅作离线重放，原云端4/6指标保留，不回填旧票据、不自动确认。
- [当前完整离线回归与Harness修复](reports/stage0/HARNESS-STREAM-PROCESS-FIX-REPORT.md)：代码基线 `721da63`，2797 PASS / 5 SKIP / 0 FAIL / 0 ERROR，共2802个唯一用例，含8项浏览器测试；Harness请求流问题与进程测试时序问题已修复。跳过项、真实业务和部署门禁未关闭；该报告不证明当前有服务正在运行。
- 实际运行时：`python -m finance_receipts.cli serve --data-root <absolute-existing-root> --host 127.0.0.1 --port <port>`
- [新版离线预览恢复记录](reports/stage0/PREVIEW-RESUME-REPORT.md)：2026-08-31已用上述修复代码恢复 `127.0.0.1:8765` 原合成预览，登录、详情、搜索及月度页面检查通过，14张表和12个受控文件不变；该时点运行结果不是云模式或中心主机验收。
- Windows 精确所有权脚本：`scripts/Start-Stage0.ps1` / `scripts/Stop-Stage0.ps1` / `scripts/Test-LoopbackOnly.ps1`
- Task14 编号用例与报告：`reports/stage0/TEST-CASES.md` / `reports/stage0/TEST-REPORT.md` / `reports/stage0/RESTORE-REPORT.md`
- [Stage 0 研发交付材料](deliverables/README.md)：威胁/七工具证据、30 个合成输入报告、12件多版式补充验证和G1阻断草案。既有输入逐件离线流程及新增合成版式已验证；代表性业务样本和真实OCR能力仍未验收。

## Stage 0 运行时边界

- 默认常驻运行时只重放仓库已登记的合成 PDF 字节；未登记文件转人工，不伪造 OCR 字段或费用。
- `--provider-profile siliconflow-synthetic` 只允许哈希固定的 V201-V212 合成原件，不读取测试答案，并与 `--offline-preview` 互斥。`glm-flash-synthetic` 已从CLI、服务组合和新启动脚本移除；旧GLM provider实现只作为历史兼容与离线回归材料保留。
- `--provider-profile siliconflow-receipts --allow-receipt-cloud` 为本人受控普通票据入口，接受通过入站校验的未登记原件；网页逐张确认、固定收件箱新入站授权、旧任务启动拒绝和worker领取后复核均保留。当前运行使用此显式模式，默认参数仍为离线。
- 不自动切换云模式或接管其他profile未完成任务；历史暂停和费用未知记录保留，不因加载新代码而重试、释放预留或回填候选。
- 扫描器、任务 worker、provider checkpoint、租约 fencing、派生私有索引修复在同一个单写者进程中。强制终止依赖持久化恢复，不声称 graceful drain。
- 仅绑定 `127.0.0.1`。普通 serve 仍使用原 CredentialReader；`-OfflinePreview` 的一次性登录密码只通过子进程环境传入并立即移除。
- 离线与测试子进程 PASS 不替代云端实测；已有少量合成云端结果和空核心单工具 Harness 会话也不等于真实票据准确率、七工具结合真实业务数据的逐项验收、Windows 整机重启、指定 A+B 恢复、物理介质独立或 BitLocker 验收。G1 继续 `INCOMPLETE`。

## 工作台本轮补齐

- 复核与确认页：逐项说明已保存候选的识别疑点，包括字段、问题和下一步；不把原始错误或供应商内容直接显示给用户。
- 重复文件：本人确认后关闭该来源待办，不删除文件、不改原票据或月度台账；在“全部”和操作记录中仍可追溯原票。
- [可用性补齐与验证记录](reports/stage0/UX-P0-REPORT.md)：包含故障边界、桌面/窄屏浏览器流程和未完成项。
- 归档搜索：新增 `/search`，支持完整开票方名称、日期或月份关键词，每页 25 条并直达原票；只返回与当前确认版本及台账一致的六字段，损坏或旧索引不冒充有效结果。关键词跨字段匹配，不是独立月份筛选，也不承诺任意中文子串搜索。
- [搜索实施与验证记录](reports/stage0/SEARCH-REPORT.md)：保留搜索实施时的专项证据；当前完整离线回归见上述 `721da63` 修复报告。Task14 的 r4 冻结结果保留为历史基线，不作为后续代码的当前验收结论。
- [30份样本逐件闭环记录](reports/stage0/SAMPLE-LOOP-REPORT.md)：真实核心服务与 HTTP 表单运行得到26件确认归档、1条重复来源关闭、1件损坏拒绝、2件待人工；原件、候选、模拟补录、搜索、月包和审计独立对照。本轮只增加测试与证据，不新增生产功能，也不等同于30张真实票据识别成功。
- [12件多版式补充验证](reports/stage0/REPRESENTATIVE-V2-REPORT.md)：新增17页合成材料，6件模拟本人确认归档、5件待人工、1件识别失败复核；异常入箱后阻止新月包，保留此前6件包快照。采用测试专用脚本响应，不改变默认工作台识别能力。可查看[完整样本册](output/pdf/representative-v2-sample-book.pdf)。

## 本人离线合成预览（PowerShell 7）

在本项目根目录执行。`DataRoot` 必须是本机普通磁盘上已存在的绝对目录，不能是 junction/符号链接/共享/盘符根。下例只启动已登记合成回放，不读取真实 Key 或真实票据。

```powershell
$DataRoot = 'C:\FinanceStage0Data'
if (-not (Test-Path -LiteralPath $DataRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $DataRoot -ErrorAction Stop | Out-Null
}

$PreviewPassword = Read-Host 'One-time offline preview password (12+ characters)' -AsSecureString
$Runtime = & .\scripts\Start-Stage0.ps1 `
    -DataRoot $DataRoot `
    -Port 0 `
    -OfflinePreview `
    -OfflinePreviewPassword $PreviewPassword
$PreviewPassword = $null

$InstanceFile = $Runtime.InstanceFile
$Url = $Runtime.Url
& .\scripts\Test-LoopbackOnly.ps1 -InstanceFile $InstanceFile
$Url
```

浏览器登录用户名为 `admin`，密码是刚才在 `Read-Host -AsSecureString` 中输入的一次性值。把已登记的合成 PDF 副本放入固定收件箱 `$DataRoot\inbox`；原文件不会被扫描器移动或删除。保留本次返回的 `$InstanceFile`，测试和停止都只使用这一个精确所有权记录：

```powershell
& .\scripts\Test-LoopbackOnly.ps1 -InstanceFile $InstanceFile
& .\scripts\Stop-Stage0.ps1 -InstanceFile $InstanceFile
```

端口已被占用时 Start 会拒绝并且不杀占用者。停止是 exact-owned 强制中断，不是 graceful drain；使用同一个 `$DataRoot` 重新 Start 会从持久 SQLite/checkpoint 继续，不会重置数据库。不要将一次性密码改成明文参数、示例环境变量或报告内容。

## 权威边界

1. 公司治理决定以 `00-CEO决策/项目台账/PRJ-202608-006_公司财务票据归档闭环.md` 为准。
2. 票据分类、会计/税务复核、代账交付、数据保留与删除边界由财税法务与合规监督 Agent 书面确认。
3. 本目录只保存研发设计、工程、测试和恢复证据，不保存生产密钥或未经授权的真实票据。
