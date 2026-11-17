# 工作记录

## 2026-10-04：F-15 多月经营指标与趋势只读投影

- 财务规划服务新增受限 `GET /api/finance-operations/analysis/metrics?start_period=YYYY-MM&end_period=YYYY-MM`，固定最多 24 个月、只读、按月输出经营/非经营/未分类现金流、计划偏差、问题数、预算预警与类别排行；明确不代表权责发生制利润、税额、银行余额或税务结论。
- 公共底座新增 `finance.spending_metrics` 有界工具和趋势问题路由，禁止模型传入任意期间或路径；网页财务工作台新增近六个月趋势卡片。输出去除内部 ID、路径、原件和供应商字段。
- 已完成相关 Python AST 与 `git diff --check` 静态校验；F-15 直接专项 **46 passed / 1 warning**。候选包重建、包冒烟和全量回归仍待，当前 D 盘约0.31GB，不启动大规模回归。没有连接中心、读取真实票据或发起云请求。

## 2026-10-01：F-03.7 Harness 受控步骤提案浏览器集成

- 构建器 `release/Build-ReceiptAdjustmentF03.py` 在 F-03.6 基线上加入包内 `browser-harness.js`，只新增合成浏览器测试入口和 provenance 记录，不改变财务运行时依赖、凭据、schema 或业务数据。
- 候选 ZIP `5937bba8e85a3505c133a21e68db0ef1a839cec8862e896bcaee9ce378a77516` 通过 `Verify-Package.ps1` 8435 文件校验；包内 HTTP/LAN 合成烟测 PASS，9库完整性、零付费用量、进程/端口收尾通过。
- 包内 Harness 浏览器旅程 PASS：选中事项、只读提问、步骤提案、本人核对依据、批准但不执行、单独执行、回执保留；外部 HTTP 请求0。测试控制器仅存在于 D/Z 证据，不随生产运行时启用。
- 当前运行时缺少 pytest，本批没有重新执行 Python pytest；既有后端 Harness 专项基线保留。没有连接中心、读取真实票据或发起云请求；整体功能分级与14条专业SOP门禁不变。正式证据见 `PRJ-202609-002/deliverables/f03-harness-20261001-r4/`。

## 2026-10-01：F-03.6 候选包与浏览器集成通过

- 构建器 `release/Build-ReceiptAdjustmentF03.py` 继续从已核验金额修复基线生成 F-03.6 候选包；新增浏览器脚本与当前页面实际标签的可追溯修补（合同入口、人力入口和字段标签），未改变依赖、凭据、数据库 schema 或业务数据。
- 候选 ZIP `66ccae912a45e3b2afd041393f1d4aff28541a53db0ce5d17a11ddcff5d4146a` 通过 `Verify-Package.ps1` 8434 文件校验；包内 HTTP/LAN 合成烟测同步 PASS（9库完整性、零付费用量和端口收尾）。最终合成浏览器实例仅监听 `127.0.0.1:8898`，不启动财务子服务；合同/法务/人力/行政/移动端/财务不可用保护全程 PASS，外部请求0，实例停止且端口释放。
- 失败漂移证据保留在 `PRJ-202609-002/deliverables/f03-field-evidence-20261001-r3/browser-evidence/diagnostics/`；正式报告见同目录 `REPORT.md`。本批不连接中心、未读取真实票据、合同或员工资料、未发起云请求；功能分级和14条专业SOP门禁不变。

## 2026-09-30：F-03 候选包 r2 与包内合成烟测

- 首轮使用候选包自带 `Smoke-Integration.py` 时在最终收尾断言失败，定位为旧测试把数据库数量硬编码为4；运行实际生成财务主账、财务工作流和三域工作流共9个受管 SQLite 数据库，业务流程本身已走完。
- `release/Build-ReceiptAdjustmentF03.py` 增加可复现的 smoke patch，更新集成清单和 provenance；新的 rc.5 ZIP `e40159cc…d82099` 通过 PowerShell 7 `Verify-Package.ps1` 的8434文件校验。
- 从新候选包本身运行合成 HTTP/LAN 烟测，结果 **PASS**：法务归档、人力离职与返还阻断、行政资产归还、财务离线上传/人工补全/归档/搜索/月包下载、9库完整性、零付费 provider usage、进程和端口收尾均通过。证据归档到 `PRJ-202609-002/deliverables/f03-field-evidence-20260930-r2/smoke-evidence/`。
- 仍未连接中心、未读取真实资料、未发起新云请求；候选未安装，功能分级和专业SOP门禁不变。

## 2026-09-30：F-03 字段证据护栏与全量回归

- 新增 `providers/field_evidence.py` 并接入 SiliconFlow OCR 结构化结果：销售方/购买方段、发票号、开票日期、CNY 和强票据类型标签只做有界证据校正；多个值或不可解析值置空，费用分类不自动推断。模型字段被校正时置信度降为0并转人工，不修改原始 OCR/Provider 响应。
- F-03 提供方/标准化/云识别专项245项、工作台/代表性链路103项通过；当前源码收集2,999项。D盘镜像全量选集2,980通过/17跳过/0失败/0错误/11子测试，用时1,404.54秒；正式 UNC Git专项2项通过，合并2,982通过/17跳过/0失败/0错误。
- 源码哈希：`field_evidence.py` `abff8637…a6fda998c8`，`siliconflow_ocr.py` `9a350f71…1017b547f8`，测试 `test_field_evidence.py` `03220a43…e6cfe3eab`。使用合成/回环环境，未连接中心、未读取真实资料、未发起云请求；F-03候选 ZIP `b29a1df0…3a36b1c` 已通过8434文件完整性校验，仍未安装中心。

## 2026-09-30：源码回补后完整工程回归与根因关闭

- 财务源码回补后先以 D 盘本地镜像全量试跑，结果 2,972 passed/17 skipped/6 failed；调查确认失败来自已安装 editable 包解析到正式 UNC Restic、本地镜像没有 `.git`、以及未显式绑定本地 `PYTHONPATH`，不是业务规则回归。完整调查见 `PRJ-202609-002/deliverables/finance-runtime-source-restoration-20260930/INVESTIGATION-20260930.md`。
- 使用镜像 `app/src` 导入根、镜像内同 hash Restic 0.19.1 和 rc.7 Harness 回环环境重跑，完整选集 **2,977 passed / 17 skipped / 0 failed / 0 errors / 11 subtests passed**，退出码0，用时1,292.81秒；正式 UNC Git 工作树两个 checkout 专项各1 passed。当前源码 **2,996 项收集，2,979 passed / 17 skipped / 0 failed / 0 errors**。
- 没有放宽路径、哈希、安全或 Git 字节断言；没有读取凭据、真实票据、合同或员工资料，没有连接中心，没有发起云请求。候选包仍需重新构建、manifest/许可复核和中心主机验收；功能分级保持32/51/1、14条专业 SOP 未签收。

## 2026-09-30：运行时源码基线恢复与直接回归

- `app/src/finance_receipts/runtime/` 已被 CLI、扫描器和端到端测试引用，但此前被 `.gitignore` 排除；从已验证 LAN 候选包 r3 逐文件回补9个运行时模块，并解除该目录的忽略规则。候选包对应文本哈希逐个一致，无新依赖、密钥或业务数据。
- 补回 `app/tests/runtime/test_siliconflow_runtime.py`，明确使用 D 盘本地合成 fixture（manifest SHA256 `6f18b71d…cca372`），不把 UNC 源路径作为 RuntimeRoot。
- `pytest --collect-only -q tests` 收集2,996项/0错误；运行时、云识别、支付金额直接关联集合244项全部通过。HTTP仅由 `respx` 合成拦截，无真实云调用；全量2,996项和中心部署仍待。

## 2026-09-20：识别原文与金额候选一致性修复

- 用户明确要求修复金额不一致。原文 240.59/2.41/243.00、字段 2377.80/24.10/2401.90 的回归先红后绿；不将模型自评分视为准确率。
- 新候选增加明确标签、大小写和三项合计证据核对；旧候选显示冲突并支持显式保存，不自动重写历史。确认冲突须先保存和人工声明，原因入审计。
- 1233 项相关测试通过、2 跳过；8 项更新器测试通过，完整新包原生 Windows 隔离 smoke 及浏览器保存/确认/归档通过。全量及部署边界详见正式报告，不能把相关测试冒充全量或生产验收。
- 全量发现明细表头被误当作缺失金额，r2 已补纯表头规则和回归；99% 旧展示断言一并更新。第一测试版撤回并禁用入口，不覆盖或删除过程证据。
- `release/Build-AmountHotfix.py` 从冻结 hotfix1 构建可追溯小范围覆盖；最终 r2 包 SHA256 2e847c6e8e2bc59b3653d9e567ba3ccd6708c2832e9311c813556643de6f8409。原包保留，无依赖变更。
- r2 在已运行的虚构安装上完成实际升级/登录/双服务健康检查/停机/回退/再次登录。两次切换均验证数据、凭据、证书字节未改，最后正常停机。
- 正式记录：`../../deliverables/receipt-amount-fix-20260920/REPORT.md`；用户入口：`Z:\deploy\receipt-amount-fix-20260920-r2\Apply-Amount-Fix.cmd`。本次没有中心主机终端，因此线上尚待用户执行更新后确认。

## 2026-08-31：沿用原密钥与首次真实合成联通

- 用户明确“不轮换，就用这个”。使用已有隐藏TTY双次录入命令将原密钥存入原生Windows Vault，配置状态通过；不轮换、不改其他账户凭据、不将Key写入项目文件或命令行参数。
- 先固定TC-GLM-LIVE-001至003，仅V201单页合成原件，实际RuntimeService/GlmSyntheticRegistry、PAID预算/检查点，内存测试登录凭据、无HTTP监听；真实外部POST共2次。
- 视觉glm-4.6v-flash HTTP200、1501+110=1611 tokens并APPLIED；推理glm-4.7-flash HTTP429，被限流且费用未知，保留1分预留并PAUSED_RECONCILE。同根重开无重发、候选1/ReviewVersion0/台账0，完整联通probe_passed=false如实保留。
- 实际候选仍多数为空，发票号误含相邻金额文字；不以接口成功冒充字段准确或完整闭环。数据及脱敏summary保留于C:/Temp/finance-glm-live-20260831-01，详见reports/stage0/GLM-LIVE-REPORT.md。业务源码未改，不处理旧Harness问题或扩大真实数据/部署范围。

## 2026-08-31：GLM Flash 视觉与推理接入

- 用户指定 GLM-4.6V-Flash / GLM-4.7-Flash，并单项授权 Provider/凭据接入。先登记 TC-GLM-001至008，通过 agent-reach 核对官方接口/定价；不更改已批准人工确认、Stage 0 数据边界或 Harness 全局模型。
- 新增固定端点视觉转录、思考模式 JSON 分类、显式仅 V201-V212 哈希注册的合成云入口；默认仍离线。正式 serve 使用 PAID 恢复语义，即使当前指定 Flash 免费也不将未知结果按合成回放重试。
- 新增 Windows 原生凭据库双次隐藏录入及状态命令，不接受 Key 命令参数、不写 .env。聊天中的 Key 未复制/保存/调用，建议本人轮换后本机录入。当前真实鉴权与效果尚未完成。
- 独立复核并关闭并发录入覆盖、反向切换 profile 改写未完任务两个边界；专项228 PASS，旧Provider266 PASS。扩展认证/Harness回归52 PASS/2 FAIL/2 SKIP，两项ASGI消息边界在fb4a3b3基线复现，保留为待修复，不称整体通过。
- 旧runtime完整回归229 PASS；最终相关回归不重复合计775 PASS/2 FAIL/0 ERROR/2 SKIP，两个FAIL均为前述既有ASGI问题。末端绑定274源，旧267仅3项变化、新增7源/测试，274末端均未再变；详情见 `reports/stage0/GLM-INTEGRATION-REPORT.md`。本轮不是全量canonical、真实云验收或中心主机部署。

## 2026-08-31：12件多版式合成补充v2

- 在已批准Stage 0范围内先固定TC-V2-001至008及独立期望，新增12件/17页中文横竖表格、多页、窄幅/倾斜PNG、缺字段/冲突/完整注入/第二页失败。原231个源文件hash保持不变，不接真实数据/云/凭据/LAN。
- 按PDF技能完成生成和17页逐页视觉检查，V211完整中英文指令及结尾可见；保留旧S30截断原件。PDF实际文本层与PNG人工脚本记录分列，不宣称OCR识别准确率。
- 测试专用Registry显式注入实际RuntimeService，通过扫描/渲染/worker/HTTP得到6确认归档、5待人工、1OCR失败，无自动确认。正常6件仅模拟本人补录类别；23usage/11候选/12复核/6台账/0费用，重新打开后不增。
- 实际月包防遗漏规则纠正新测试时序：先生成6件快照，再摄取异常；当前月份出现8项阻断，新构建409且包数仍1，旧包成员hash可核验。没有放宽规则让异常后的已确认子集出包。
- 独立限定复核对4种报告投影与2种资产声明遗漏先RED4+2 FAIL，再修正测试校验器。d最终真实链52、资产/期望52、旧e2e91、runtime39，加1项Windows检出测试，共235PASS/0SKIP/0FAIL/0ERROR；a/b测试错误和c试跑保留，不累计也不称产品缺陷。
- 提交预检复现Git core.autocrlf导致新期望文件检出hash变化（1FAIL），仅为新fixture目录增加字节保留属性；实际checkout-index的30个文件hash均一致（1PASS）。不改全局Git设置或旧文件。
- 末端绑定267源（旧231未改、新增36），锁检查通过，敏感模式扫描76/93/8文件无命中。详情、JUnit/hash、合成ZIP及边界见 `reports/stage0/REPRESENTATIVE-V2-REPORT.md`，机器证据在 `C:/Temp/finance-v2-runtime-green-20260831-d/representative-v2-runtime0`。
- 本轮不新增业务功能、不重跑全量canonical/浏览器、不启动持久预览；12件补充不关闭代表性业务样本/真实OCR/指定中心主机/备份/合规/G1。新查看册为 `output/pdf/representative-v2-sample-book.pdf`。

## 2026-08-31：既有30输入逐件离线闭环

- 用户继续授权范围内，先登记TC-LOOP-001至008，新增独立静态字段期望；旧manifest和30件字节未改，不引入真实票据、云、凭据、LAN或业务功能变更。
- 真实RuntimeService/扫描/渲染/worker/合成回放，HTTP模拟本人编辑确认、关闭重复、搜索及下载月包：26归档、1重复来源关闭、1拒绝、2待人工。11件发票缺失信息单列模拟补录，不伪称原件/OCR已提供。
- 新增只读SQLite/原件/渲染/Provider产物/ZIP/CSV/审计链交叉校验；审查发现测试报告验证遗漏，保留9 FAIL和追加5+2 FAIL后修复，最终36项checker全过。没有因此修改业务源码。
- PDF技能只读核对确认S30长行越界，实际仅48字符截断片段；原件不改，明确不代表完整恶意命令图像识别验证。S28仍只是小型字符图，同模板/代表性问题未关闭。
- 最终c矩阵36 PASS、相关e2e 91 PASS、runtime39 PASS，共166 PASS/0SKIP/0FAIL/0ERROR；重开前后usage56/候选28/复核52/台账26/费用0均不增。225既有源未改，新增6测试/期望源，末端绑定231源，非新一轮全量canonical。
- 结果、逐件ID、三份JUnit/hash、合成月包hash和剩余门禁见 `reports/stage0/SAMPLE-LOOP-REPORT.md`；机器原证据保留在 `C:/Temp/finance-sample-loop-green-20260831-c/sample-loop-runtime0`。真实OCR、多版式、中心主机/备份/合规/G1继续未完成。

## 2026-08-31：私有归档搜索入口

- 根据用户“继续”，在已批准 Stage 0 六字段私有索引范围内补齐普通用户搜索入口；先登记 `reports/stage0/SEARCH-TEST-CASES.md` 的 TC-SEARCH-001 至 008，再分核心、HTTP、真实浏览器实施。
- 新增只读分页、最新确认台账六字段复核、字面关键词、异常/更新/空态区分、隐私响应头与窄屏导航。未接模型、公共知识库、真实数据或 LAN。
- 独立审查复现倒排索引损坏错误命中，已用有预算只读完整性检查关闭；同时纠正构造路径异常的提示归类并明示索引刷新延迟。
- 新增核心55例、HTTP47例及桌面/390px浏览器2例；最终冻结相关回归及准确证据以 `reports/stage0/SEARCH-REPORT.md` 为准。r4 保留为最近一次全量基线，不外推到本次新增代码。
- 最终六个独立回归进程共 447 PASS/1 SKIP（既有 symlink 权限跳过），浏览器8条全部通过，225源末端unchanged、锁检查和三组扫描通过。证据根 `C:/Temp/finance-search-final-20260831`；独立复审0未关闭Critical/Important/Minor。首次多目录pytest的4个conftest收集错误保留，不计为最终结果，未因此放宽测试。

## 2026-08-31：可用性缺口与交付证据复核

- 对照已批准 Stage 0 规格发现三处日常操作缺口：复核问题只显示泛化文案、重复来源缺少本人关闭动作、私有归档索引缺少搜索入口。按 TDD 实施前两项，搜索入口保留为明确待办，不扩大到 Stage 1 或内网部署。
- 新建 `deliverables/`，整理 10 类威胁/7 工具的实现证据、30 个合成输入报告和 G1 未提交草案。所有证据绑定 r3 代码基线，后续代码变化不得沿用旧冻结 PASS。
- 重新核对 manifest：30/30 文件存在且 SHA-256 匹配，全部 synthetic。发现前 25 个共用同一文本 PDF 模板、S28 仅为旋转“S28”图，不能称为代表性业务票据或真实 OCR 准确率验证；代表性、多版式和逐件闭环证据仍未完成。
- 纠正测试文档四处输入映射：TC-ING-001 实际为 S01/S28，TC-ING-004 为伪装格式/超限字节，TC-CLS-002 是构造冲突/低置信响应而非 S28 闭环，RT-02 scanner 实际使用 S01/手写损坏 PDF；有效输入全覆盖另有 test_sample_inputs 总循环，S29 直接断言在 TC-OCR-003。
- 真实云、已安装 finance 会话、整机重启、指定真实 A/B、物理独立性、BitLocker 和合规/CEO G1 继续独立阻断，未自行执行或签字。
- 可用性代码提交 `400b777abc528798de6277820241c21e4ac76c1d`：已持久化候选的逐项问题提示、重复来源本人关闭、原票据活动导航。聚焦 ingest/workbench 173 PASS/1 SKIP、后续活动 17 PASS、文案 31 PASS、两个浏览器文件最终 6 PASS；本轮发现的文案与领域规则矛盾均已只修文案并独立复查。
- 搜索入口的只读续接定位已完成：只用批准的六字段私有索引，需有界分页、回查当前确认台账、损坏/缺失提示、reparse/URI 检查和中文分词能力如实说明；本轮不修改该代码，也不接入通用知识库。
- 新的唯一 final canonical 为 `C:/Temp/finance-stage0-final-canonical-r4-400b777a`：1703 PASS/6 SKIP（JUnit 1642.197s）、浏览器 6 PASS（57.258s）、29/29 TC 全过、221 源 unchanged、迁移无漂移、三组扫描全净，runner `CANONICAL_EXIT=0`。16 个分项证据哈希独立复算全部匹配。r3 退为历史，未删除任何旧证据；总验收仍 INCOMPLETE。
- 收尾检查：13 个本轮文档 UTF-8 可读、42 个本地 Markdown 链接均存在、`git diff --check` 通过；未发现命令行引用 r4 证据根的残留测试进程（排除检查自身）。源码、样本、脚本与 Harness 冻结范围没有后续修改。

## 2026-08-30：全分支修复、关机中断归因与最终 canonical

- 全分支审查后统一了工作台缺失字段与严格确认口径；普通/专用发票要求发票号和税额，`tax_fen=0` 保持有效。月度台账的独立/会话内重分类共用完整关联快照栅栏，阻止同 revision 下的丢失更新。
- 首次 final 重跑在第 226 项暴露 installer 后代测试的 500ms readiness 竞态，随后于第 1412 项被 Windows 关机中断。系统 `User32` 事件 1074 明确记录 `2026-08-28 12:11:46` 由 `StartMenuExperienceHost.exe` 代表当前用户发起关闭电源；无 summary/JUnit 不是 pytest 或迁移代码崩溃。
- 原测试在 16 路并发下仅 6/16 PASS，10 个失败根均无 PID；修复为“可解析正 PID readiness -> 输出超限触发清理 -> 有界确认后代退出”，提交 `2bf85ddaa74cab2df501239b1f80eec837a3d3b8`。修复后同强度 16/16 PASS，installer 子集 55/55 PASS，两个独立审查均为 0 Critical / 0 Important。
- 真实浏览器 QA 发现操作记录把每次自动识别的 8 个技术检查点平铺成重复行。修复为按 `correlation_id` 展示业务操作摘要、可展开中文明细和按操作分页；摘要/票据链接读取完整组，内存投影仍严格限制为每页 25 组、每组最多 50 条明细，未知动作或结果不误报成功。提交 `81ddde4a6b90d80ffce9654618e59306494a6d79`，独立审查为 0 Critical / 0 Important / 0 Minor。
- 当前 final canonical 证据根为 `C:/Temp/finance-stage0-final-canonical-r3-c6c0c9aa`：离线 1625 PASS/6 SKIP，浏览器 4 PASS，29/29 编号用例全部 PASS-OFFLINE，216 个冻结源末端哈希一致；Alembic 到 `0003_checkpoint_invariants` 且无漂移，三组敏感扫描全净。该证据取代 r2 作为当前结论，旧证据继续保留。
- 总验收继续为 `INCOMPLETE`：真实云、已安装 Harness rc.7、Windows 整机重启、指定 A+B、物理介质独立性和 BitLocker 均未执行，内部冻结通过不替代这些回执。

## 2026-08-28：Task14 持久运行时、checkpoint 与精确进程恢复

- 在原正式设计与 Stage 0 计划上先实施 additive `0002_runtime_checkpoints` 迁移，后续再以 `0003_checkpoint_invariants` 关闭 checkpoint 真源约束；`0001_stage0_schema.py` 与 `app/alembic.ini` 字节保持不变。
- 实施单写者 RuntimeService、有界 inbox scanner、持久 provider checkpoint、唯一 claim token fencing、已登记 PDF 哈希回放、旧状态对账暂停和派生索引合并修复。
- 已用实际 worker 子进程在 OCR/CLASSIFY `PREPARED`/`DISPATCHED`/`RESULT_KNOWN`、candidate applied 切点强制终止并恢复；无 DB rewind、无自动确认、已知结果无二次 provider 调用，未知 PAID 费用保留。
- 实施 Windows Hidden Start、动态 `127.0.0.1` 端口、物理 Python 映射/哈希二次校验、exact-owned forced Stop 与 stop receipt。冲突端口/陈旧 owner/篡改身份一律拒绝且不碰占用者。
- 补齐 RT-01/03/09/12/14 直接证据：根/junction/reparse 拒绝、名称与字节哈希分离、checkpoint 快照空根恢复与篡改拒绝、人工操作不抢活跃租约、一次性凭据不出现于命令/owner/日志/报告。
- 当日 Task14 canonical 为离线 1444 PASS/6 SKIP 与浏览器 4 PASS；后续全分支修复使该结果被 2026-08-30 的当前 final canonical 取代。真实云、已安装 Harness、OS 重启、指定 A+B、物理介质与 BitLocker 始终为外部门。

## 2026-08-22：规格通过与 Stage 0 实施计划

- 用户明确确认正式设计规格通过，并要求编制实施计划。
- 使用 Superpowers `writing-plans` 将 Stage 0 拆分为 14 个可独立验证任务、89 个跟踪步骤，覆盖固定收件箱、内容寻址存证、状态机、12 张业务表、OCR/分类候选、人工确认、台账与月度包、Harness rc.7 白名单、预算、审计、双仓恢复和 Windows 回环验收。
- 计划显式绑定 S01-S30 合成/不可逆脱敏样本与全部 29 个编号化测试用例；真实云调用、真实双仓和 BitLocker 分别保留为独立外部门，不以离线测试代替。
- 只读核实 rc.7 的 profile/工具扩展接口；顶层 Harness 继续固定 `@deepseek-ai/dsh@0.1.0-rc.7`，计划禁止进一步升级。
- 通过官方资料核实 Qwen OCR、DeepSeek JSON mode/现行模型价格和 restic 0.19.1；restic Windows amd64 官方 SHA-256 已固定进计划。
- 实施计划：`docs/superpowers/plans/2026-08-22-finance-receipt-archive-stage0.md`。

## 2026-08-21：DeepSeek Harness rc.7 单项升级

- 用户直接要求并确认执行 `@deepseek-ai/dsh@0.1.0-rc.6 -> 0.1.0-rc.7`；该指令构成对原“不升级”门禁的一次单项范围变更，不扩大真实票据、生产写入或网络开放权限。
- 升级前确认 CLI `rc.6`、Node.js `22.19.0`、npm `10.9.3`、0 个已知依赖漏洞、3080/3081 空闲且无 Harness Web 进程。
- 建立 `rc.6` 回滚包，保存原包/锁/启动器/README、官方 tarball、SHA-256 和回滚说明；未删除或移动原状态目录。
- 精确安装顶层 `dsh@rc.7`。npm 日志最终为 `exit 0`；锁文件与 Registry SHA-512 一致。官方 caret 范围解析出 185 个 `rc.8` 子包，已由锁文件固定。
- 升级后 CLI、help、`npm ls`、0 漏洞审计、回环根页面、主客户端资源和仅回环监听通过；未发现凭据文件。
- 冒烟后正常停止服务，3080 端口关闭，Harness Web 进程不存在。
- 详细证据：`../../技术资产/deepseek-harness/DEEPSEEK_HARNESS_rc7升级验收_20260821.md`。

## 2026-08-21：立项接收与正式设计

- 确认 CEO 条件立项，正式编号为 `PRJ-202608-006`，研发与技术负责人 Agent 为唯一项目负责人。
- 对话绑定本项目，写入边界保持在 `01-研发与技术负责人/`。
- 读取 CEO 单项目登记、项目状态看板、跨 Agent 任务总线、研发角色档案、公司知识导航和现有 Harness 安装验收文件。
- 只读核对现有 Harness 为 `@deepseek-ai/dsh@0.1.0-rc.6`；2026-08-21 npm 查询的 `latest` 为 `0.1.0-rc.7`、`next` 为 `0.1.1-rc.1`。未执行安装、升级或启动。
- 根据用户逐段批准的架构、数据边界、异常恢复和测试门槛，形成正式设计规格并完成研发自审。
- 下一步：等待用户复核正式规格；通过后使用 Superpowers `writing-plans` 编制实施计划。
