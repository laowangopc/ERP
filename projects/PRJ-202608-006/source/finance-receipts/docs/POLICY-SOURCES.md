# 财务工具的受控制度／技术说明检索

本功能不是会计、税务或法务意见，也不是向公司通用知识库导入发票。

## 当前登记源

注册真源为 `app/src/finance_receipts/policies/service.py` 中有限的 `SOURCES`；只按精确路径、SHA-256读取这两份文件，不扫描目录，不接受调用方路径或URL。

| 来源ID | 文档 | 版本／日期 | 类型 |
| --- | --- | --- | --- |
| FIN-DESIGN | [票据归档设计规格](superpowers/specs/2026-08-21-finance-receipt-archive-design.md) | v1.1，2026-08-21 | design_specification，技术设计参考；不是生效财税制度 |
| FIN-HARNESS-GUIDE | [Harness操作说明](../harness-profile/README.md) | sha256:6301e679fc59，文档未注明生效日期 | technical_reference，技术操作说明 |

这两份源均在 `technical_guidance` 域；返回的片段 `status=candidate`、`effective_date=null`，来源本身的类型/版本/日期独立返回。`approved_policy` 域尚无登记源，查询返回 `candidates=[]` 和 `status=no_registered_sources`，不补编规则。登记新正式制度需要明确来源、审批状态、适用域、版本和生效日期，再经审查更新注册表。

## 调用与失败语义

- `finance.search_policies({query:"人工确认",domain:"technical_guidance"})`：对登记文档做字面关键词匹配；不是语义向量检索。查询1—120字符，不接收控制字符；多个空白分词均需命中同片段。
- 旧 `topic` 四值继续支持，映射为登记文档关键词；不得同时给 `topic` 和 `query`。旧响应字段仍保留，候选现在来自真实源片段，不能再假定固定的候选ID或固定文案。
- 每源最多64KiB，每次最多10条，每条最多480字符；返回来源ID、标题、版本、状态、日期、源哈希和章节。来源丢失、字节改变或链接异常返回503，不伪装成无匹配。
- 源文件变化后必须审阅变化并更新精确哈希；不会自动接受新内容。部署需保留登记文档。

## 其他七工具增量

无候选票据也可查待办和摘要，不猜测月份；月份筛选不包含未知日期。摘要只给既有公开日期、币种和金额所对应的完整OCR行，最多256字符；其余原文不传给Harness。`ocr_excerpt_status` 区分 `redacted`、`no_safe_excerpt` 与 `unavailable`，不能把空摘录当作原件不存在。证据引用只用票据／OCR尝试业务UUID，不含文件路径或税号。预算 `used_fen` 与 `reserved_fen` 在同一SELECT计算，合计沿用 `total_fen`；不是账户实际扣款凭证。

插件 `coreBaseURL` 缺省 `http://127.0.0.1:8765`。受控测试若使用另一空闲端口，插件配置及核心 `app.state.harness_core_base_url` 必须显式同值；只接受精确 `http://127.0.0.1:<1..65535>`，不接受路径、用户信息、查询串、片段、localhost、其他IP或HTTPS，也不自动发现。请求禁止重定向。该配置不授予内网开放或真实业务授权。
