# 生产安全边界（尚未启用真实业务模式）

这里是受单元测试验证的基础模块，不是已上线的生产智能体。当前 Web 主程序仍只接受 `SYNTHETIC_ONLY` 数据目录；设置环境变量或创建就绪标记不能绕过该限制。

## 模型网关

`ModelGateway` 尚未接到工作台按钮或业务写入链路。默认 `FUNCTION_MODEL_PROVIDER=disabled`，不读取业务原件、不发网络请求。部署运行器应使用 `ModelGateway.from_env()`；启用 SiliconFlow 时该入口强制要求调用台账路径和预算环境变量。测试全部使用 `httpx.MockTransport`；本轮没有使用真实 API 密钥、调用付费接口或发送真实资料。

启用时由受控运行器提供以下运行时变量，不应写进源码、发布包或命令行参数：

- `FUNCTION_MODEL_PROVIDER`：`disabled` 或 `siliconflow`。
- `FUNCTION_SILICONFLOW_API_KEY`：运行时注入的密钥，配置对象 repr 与错误信息不输出它。
- `FUNCTION_SILICONFLOW_BASE_URL`：仅支持 `https://api.siliconflow.com/v1` 或 `https://api.siliconflow.cn/v1`，默认跟随既有财务 rc.2 的 `.com` 地址。
- `FUNCTION_VISION_MODEL`、`FUNCTION_REASONING_MODEL`：默认沿用既有财务代码的 `Qwen/Qwen3.5-9B`，不代表本轮已验证远端模型可用性。
- `FUNCTION_FALLBACK_MODEL`：默认 `Qwen/Qwen3-VL-32B-Instruct`。只有调用方在单次财务请求中显式设置 `allow_fallback=True` 时，才允许在主模型发生可重试的提供方错误后最多再请求一次该模型；策略拒绝、禁用状态和相同模型不会触发降级。响应会返回 `attempted_models` 与 `fallback_used`，便于调用台账审计。
- `FUNCTION_MODEL_TIMEOUT_SECONDS`：5–60 秒，默认 30。
- `FUNCTION_MODEL_MAX_RESPONSE_BYTES`：16 KiB–16 MiB，默认 2 MiB；读取响应时限制大小。

请求仅允许财务域且 `allow_cloud=True`，法务、人力、行政域默认拒绝。视觉请求只接受 PNG/JPEG/WebP 字节，不接受文件 URL；PDF 必须经本地受控渲染。识别字段必须附带页码、证据原文、置信度，模型输出只作为待核对资料。没有业务执行权限，也不会自动保存或确认记录。

调用台账可通过 `ModelGateway(..., usage_ledger=UsageLedger(绝对路径))` 注入。`UsageLedger` 使用追加式 JSONL 和 SHA-256 链，只保存模型路由、请求哈希、fallback 和整数 usage；台账损坏、超限或写入失败时网关 fail-closed。预算可显式注入 `UsageBudget(ledger, max_total_tokens=..., max_calls=..., reserve_tokens=...)`；网关在请求前按主模型及最多一次 fallback 预留额度，超限不发请求。工作台 `/api/system/monitoring` 现在只读展示已用调用数、token、剩余额度和 80%/100% 告警，不返回台账路径、提示词、原件、响应或密钥。预算守卫是 all-time 单写者设计，不替代上线前的周期预算、告警和人工确认。

后续接入前仍需：运行器凭据注入、真实样本验收、原件证据回指、预算执行与告警、人工确认、备份恢复演练。不能仅凭 `configuration_ready` 标记生产就绪。

## 生产就绪报告

`GET /api/production/readiness` 需登录，返回本地检查结果，不返回密钥或目录路径。生产就绪检查现在还会把 `production-config.json` 的提供方与运行时 `ProviderConfig` 做白名单、端点、凭据、超时和响应上限解析比对；这一步不发网络请求。生产配置就绪与产品生产可用是不同状态；完整上线门禁见项目根目录 `PRODUCTION-RELEASE-GATES.md`。
