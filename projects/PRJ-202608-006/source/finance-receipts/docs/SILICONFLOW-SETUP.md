# SiliconFlow 全链路模型接入

2026-08-31，PRJ-202608-006。只作用于本项目；不改变Harness全局模型或其他项目。

## 配置

| 项目 | 当前选择 |
| --- | --- |
| 官方端点 | `https://api.siliconflow.com/v1/chat/completions` |
| 票据视觉转写 | `Qwen/Qwen3.5-9B`，显式 `enable_thinking=false`，只抄录票面可见文字 |
| 独立结构化语义推理 | `Qwen/Qwen3.5-9B`，JSON object，显式 `enable_thinking=false`、`max_tokens=1536`、`temperature=0`，不发送`thinking_budget`；依据视觉转写保留的版式线索、发票规则以及金额与跨字段一致性形成字段候选 |
| 视觉对照 | `Qwen/Qwen3-VL-32B-Instruct`；仅受控对比脚本显式选择，不自动调用 |
| 票据分类 | `Qwen/Qwen3.5-9B`，JSON object，零自动降级 |
| Harness推理 | `Qwen/Qwen3.5-9B`，Function Calling，零自动重试 |
| 显式profile | `siliconflow-synthetic` / `siliconflow-receipts` |
| 凭据 | Windows Credential Manager：service `WeizhiFinanceReceipts`，account `siliconflow-api-key` |

默认仍为offline。当前可启动的云profile全部使用SiliconFlow；旧GLM provider代码和历史报告保留审计，但`glm-flash-synthetic`已从CLI、服务组合和新启动脚本移除，两个旧GLM实测脚本的命令行入口也已停用。旧暂停任务不会自动重跑。

## 凭据与启动

用户本次提供的密钥已按授权保存；无需重复录入。以后仅在本机交互PowerShell隐藏输入，不使用命令行密钥、环境变量或明文配置：

```powershell
uv run --locked python -m finance_receipts.cli secrets siliconflow-status
uv run --locked python -m finance_receipts.cli secrets set-siliconflow-key
```

已有密钥默认不覆盖；仅明确要替换时加 `--replace`。状态命令只查条目，不证明API可用。运行服务的Windows用户必须有该条目；跨主机需在目标主机独立配置，不复制本机Vault文件。

另需沿用原admin-password-hash、session-signing-key和harness-api-token。旧zhipu-api-key按用户要求留在Vault，但当前profile不读取。新profile不会绕过登录或新建身份凭据：

```powershell
uv run --locked python -m finance_receipts.cli serve `
  --data-root 'C:\FinanceSiliconFlowSyntheticData' `
  --host 127.0.0.1 --port 8765 `
  --provider-profile siliconflow-synthetic
```

目录须预先存在、独立且不含真实票据或冲突的未完成任务；保留前台终端，用Ctrl+C停止。不得同时使用 `--offline-preview`。旧PowerShell Start/Stop脚本不自动开启新profile；仍未授权部署到内网中心主机或开放远程访问。

## 费用与可靠性

国际站按美元计价，不能套用国内站人民币或免费模型价格。2026-08-31官方报价：9B输入$0.10/输出$0.15每百万tokens；32B为$0.20/$0.60。图像也计入输入token，实际估费取响应usage，不假定每张固定token数。

原系统预算单位为分，当前用USD×10×100、每次派发分别向上取整后再汇总，作为保守内部预算占用；不是实时外汇换算、扣款回执或人民币发票金额。原始provider记录同时保留美元估费、费率日期与换算说明。结构化语义推理关闭thinking，最大completion只按最终JSON上限1536计算，不另加thinking预算。整个模型上下文每次派发预留27/55预算分；单页OCR包含视觉转写和一次文档级结构化语义推理，因此预留54/110分，9B分类另预留8分。受控compare四组识别的计划预留为328、固定上限330；单页runtime链计划预留62、固定上限65。准确型号和每次有效usage后才逐次计费并按阶段汇总结算；费用未知时保留预留，不能按0记成功。

每页5MiB、请求7MiB、响应1MiB、最多16页；视觉转写与分类输出上限4096tokens，独立结构化语义推理的最终JSON上限为1536。线上隔离实测中，启用长CoT曾命中token上限并返回无效JSON，因此结构化阶段显式关闭thinking且不发送thinking预算；这不取消语义推理，模型仍须结合版式线索、发票规则、金额关系和跨字段一致性形成候选。视觉转写与分类的网络各阶段及外层总截止均为60秒；结构化阶段只把响应读取和外层总截止放宽至120秒，连接、写入和连接池仍为60秒。关闭环境代理和重定向，三类请求均不得自动重试。SF失败暂停转人工，不触发其他供应商或模型；模型置信度不代替人工复核，没有自动确认、付款、报税权限。

## 验证

历史阶段曾完成9B/32B视觉对比和“硅基OCR→GLM分类”；该混合链只作为历史结果。2026-09-01后续隔离实测证明启用长CoT会命中token上限并产生无效JSON；这是失败原因证据。关闭thinking后的新链路为“视觉转写→独立结构化语义推理→独立分类→待人工复核”：单页共三次HTTP派发，但持久化仍是OCR、CLASSIFY两个检查点，前两次共享同一个OCR预留和correlation并按各次已知费用汇总结算。隔离合成票据验收根`.runtime/receipt-cloud-semantic-inference-synthetic-r2`已取得`structured_envelope_valid=true`、六个验收字段精确匹配、费用全部结算、重开零重发和`probe_passed=true`；这证明该固定合成链可运行，不代表真实票据总体准确率、历史票据已迁移、中心主机部署完成或G1/生产就绪。Harness在空核心完成的模型工具调用属于另一条链路。

2026-08-31后续修复：明确CNY的“支付金额”现可按元精确换算为total_fen候选；已有总金额、跨页金额必须一致，部分付款、退款/退票或无效值不猜测。四份已保存OCR离线重放后0.01/0.50元分别为1/50分，未重发云端或回写旧票据；原云端比较的4/6指标保留为历史结果。金额仍须人工复核，不自动记账。见[支付金额修复报告](../reports/stage0/PAYMENT-AMOUNT-FIX-REPORT.md)。

选型依据、编号用例、真实API结果、费用和未完成项见[接入报告](../reports/stage0/SILICONFLOW-INTEGRATION-REPORT.md)。API接通、票据准确率、整条业务链、中心主机部署和G1分别验收。
