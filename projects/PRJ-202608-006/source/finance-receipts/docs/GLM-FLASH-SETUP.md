# GLM Flash 主模型与受控降级接入（2026-08-31）

用户指定视觉 GLM-4.6V-Flash、推理 GLM-4.7-Flash，并新增 GLM-4.1V-Thinking-Flash 降级方案。本次降级限定于分类主模型的新请求返回平台过载1305；不包含视觉备用。该变更仅作用于 PRJ-202608-006 票据链路，不改 Harness 安装、全局模型、已批准人工确认或 Stage 0 数据范围。

## 已实施与未实施

| 环节 | 配置 | 当前范围 |
| --- | --- | --- |
| 视觉转录 | `glm-4.6v-flash`，思考关闭 | 已有 PDF 渲染页/PNG 逐页发送；原始转录再进入保守字段解析 |
| 推理分类 | `glm-4.7-flash`，思考开启、JSON 输出 | 仅返回允许的票据类别和置信度；不使用 reasoning_content 作业务答案 |
| 分类备用 | `glm-4.1v-thinking-flash`，模型内置思考 | 只接收 OCR 文本；严格解析最终 JSON；主分类新收到 HTTP429/1305 时最多一次 |
| 传输 | 智谱官方 `/api/paas/v4/chat/completions` | HTTPS、Bearer、不走环境代理、不跟重定向、适配器无内部重试；降级由持久化运行时控制 |
| 运行模式 | `--provider-profile glm-flash-synthetic` | 仅登记 V201-V212 的原件哈希，不读期望答案/回放文本 |
| 凭据 | Windows Credential Manager | service `WeizhiFinanceReceipts`，account `zhipu-api-key`，无文件或环境变量回退 |

已实施代码和离线模拟验证。2026-08-31首次合成样本实测为视觉HTTP200、主分类HTTP429，见[首次实测报告](../reports/stage0/GLM-LIVE-REPORT.md)。同日新增降级后的真实整链探测在视觉阶段即遇HTTP429/1305，未进入主/备分类；独立备用分类探测则实际HTTP200、精确模型和usage有效、分类成功。**备用模型已单独联通，但整条真实降级链尚未通过**，见[降级验证报告](../reports/stage0/GLM-FALLBACK-REPORT.md)。字段提取仍有缺失/相邻文本误拼，未测出准确率。默认 `offline` 及旧启动脚本继续离线。新模式不能与 `--offline-preview` 同时使用，也未加入旧 PowerShell Start/Stop 所有权协议；不要假定旧启动脚本会启用 GLM。

视觉转录不保证所有字段被解析出来；推理端不是通用财务问答/自主办事 Agent。两者都没有付款、报税、自动确认或任意工具调用权限。缺字段/低置信/冲突仍由本人处理。

## 密钥录入（本机隐藏输入）

用户已明确沿用原密钥，本轮已按该授权录入，不将轮换作为前置条件。密钥不写命令行参数、`.env`、截图或报告。下列命令保留作后续本机状态检查/明确授权替换的操作说明；已有条目无需重复设置。

在本项目 `app` 目录、真实交互式 PowerShell 中执行：

```powershell
uv run --locked python -m finance_receipts.cli secrets set-zhipu-key
uv run --locked python -m finance_receipts.cli secrets glm-status
```

第一个命令两次隐藏输入，保存到当前 Windows 用户的原生凭据库并回读核对。非交互终端或回显 fallback 均拒绝；同一设置命令跨进程/会话互斥，另一个窗口会立即拒绝，不等待。已有 Key 默认不覆盖；只有明确替换时使用 `set-zhipu-key --replace`。状态命令只显示 configured/unavailable，**不发 API 请求，因此 configured 不表示密钥有效或账户有调用资格**。

运行服务的 Windows 用户必须能读取该条目。旧服务要求的 `admin-password-hash`、`session-signing-key`、`harness-api-token` 仍需按原部署流程配置；只录入 API Key 不会绕过登录门禁。本轮不创建或替换这些账户凭据。

## 后续受控联通入口

先选独立、已有、普通本机磁盘目录作为测试 DataRoot，确认无真实票据、无其他 profile 的未完成任务。以下仅示意入口，**本轮未执行**，只有完成凭据和原登录准备后才运行：

```powershell
uv run --locked python -m finance_receipts.cli serve `
  --data-root 'C:\FinanceGlmSyntheticData' `
  --host 127.0.0.1 --port 8765 `
  --provider-profile glm-flash-synthetic
```

保持前台终端，用该终端 Ctrl+C 结束，不对其他进程使用宽泛 kill。端口须空闲。健康检查的 `processing` 应为 `glm-flash-synthetic`；仍只监听回环，不对局域网其他设备开放。

后续真实联通只复制 `fixtures/representative-v2/generated/` 中已登记样本到该 DataRoot 的 `inbox`；不直接移动原件、不添加真实票据。同名不同字节不获授权，未知哈希不进入 Provider。运行时不会加载测试期望文件或脚本响应来冒充 GLM 输出。

切回 offline 或切入 GLM 前若有冲突的未完成 checkpoint，启动会拒绝。保留该数据根按原模式对账/恢复，不要删库或重置任务来绕过。未知外部结果不自动重发。

分类备用仅在同一次执行中新捕获主分类 HTTP429、业务码1305时准备，不对其他429、超时、鉴权、解析错误或历史已暂停任务自动补调。主调用保留未知费用和暂停检查点；备用单独预留、单独记录实际模型和请求ID。备用成功可以产生待人工复核候选，但主调用未知费用仍需对账，不能把整项任务标为费用已结清。备用也失败时暂停，不调用第三次。未发送的备用准备记录可恢复；已发送且结果未知的备用不重发。

## 成本和输入上限

- 官方在 2026-08-31 将这三个精确 Flash SKU 列为免费；使用前仍需核对最新定价，代码不自动回退付费 FlashX。现有总预算 100 元/80 元提醒保持不变。
- 成功且返回精确型号和有效 usage 时记录当前费率 0；仍按外部调用 `PAID` 检查点执行，OCR 每页预留 1 分、主分类预留 1 分，备用另预留 1 分。主调用未结清的预留仍计入预算上限；异常结果无法确认时保留预留，不能当作零成本成功。
- 本地保守上限为 16 页、每页图片 5 MiB、单请求 7 MiB、响应 1 MiB；视觉输出最多 8192 tokens，主分类输入 64 KiB、备用输入 32 KiB，主/备输出各4096 tokens（含思考）。超限/截断/工具调用/错误型号拒绝。

## 官方依据与验收

接口核对使用 agent-reach 的官方资料检索流程，不采用第三方转发端点：

- [GLM-4.6V-Flash](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.6v-flash)
- [GLM-4.7-Flash](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.7-flash)
- [GLM-4.1V-Thinking-Flash](https://docs.bigmodel.cn/cn/guide/models/free/glm-4.1v-thinking-flash)
- [对话补全 API](https://docs.bigmodel.cn/api-reference/模型-api/对话补全)
- [官方价格](https://bigmodel.cn/pricing)

编号用例、JUnit 和未完成项见 [GLM 接入报告](../reports/stage0/GLM-INTEGRATION-REPORT.md)。真实 API、识别效果、云条款、Windows 中心主机、已安装 Harness 会话与 G1 不能由这些 mock 测试替代。
