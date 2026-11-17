---
文档类型: 灾难恢复补充设计
项目编号: PRJ-202608-006
状态: 本机合成与测试拥有 A/B 实现已内部验收；不构成 G1 或生产切换授权
日期: 2026-09-01
---

# 票据 DataRoot 全损恢复补充设计

## 1. 为什么要补

当前普通恢复入口能够从已验证的 restic 快照恢复到新空目录，但它先查询原数据根中的 `BackupRun` 台账。若业务 DataRoot、SQLite 和台账同时丢失，备份仓仍在也无法启动恢复。这是票据灾备的软件 P0，不是中心主机部署或正式 A+B 介质验收。

受影响者只有系统所有者本人。目标是：即使原数据根完全不存在，也能从明确选择的 A 或 B 仓及明确快照恢复一份独立副本，仅供只读验收用途；程序不发布、不启动该副本，也不改变其 NTFS ACL。系统不得自动替换生产目录。

### 1.1 本次覆盖的故障域

本次准确覆盖“业务 DataRoot 与其中 SQLite/`BackupRun` 一起丢失”，前提是下列恢复输入仍可从故障主机之外取得：

- 严格 A/B 配置副本及其 SHA-256；
- 选定仓的精确 snapshot ID 或独立快照目录；
- 选定仓口令的独立托管副本，并能注入恢复账户的 Windows Credential Manager；
- 固定版本且有 SHA-256 的 Python 应用包、restic 和恢复脚本；
- 一台满足路径锁要求的 Windows 恢复机与专用恢复账户。

它不声称覆盖“整台主机、OS、配置、凭据、snapshot 记录和恢复工具同时全部丢失”。正式灾备必须把上述五项做成离机恢复套件并分别验收；在此之前结论只能是 `PASS-INTERNAL-WITH-EXPLICIT-INPUTS`。

## 2. 已核实的现状

| 部件 | 当前正确能力 | 缺口 |
| --- | --- | --- |
| `BackupService.restore` | 要求新空目录，恢复后校验数据库、审计链、manifest 和证据哈希 | `app/src/finance_receipts/backup/restic.py:638-665` 依赖原库中的已验证 `BackupRun` |
| 普通恢复 CLI | 锁定原数据根，拒绝 sidecar，恢复后做业务与月包检查 | `scripts/Restore-ReceiptBackup.py:1-6,183-191` 明确不支持原盘全损 |
| 快照真源 | `manifest.json`、`manifest.sha256`、SQLite、审计头和证据字节自包含 | 当前选择快照仍依赖操作员提供 ID，尚无离机快照目录/回执 |
| A/B 技术流程 | 本机合成数据已分别执行真实 restic 备份、检查、空目录恢复 | 正式介质、物理独立、BitLocker 和异地保管仍未验收 |
| 月包 canary | 可从恢复副本重建指定月份并逐字节校验 | 现有 CLI 把核心恢复成功与“至少一个非空月包”错误绑定 |

## 3. 根因

普通恢复把两件不同的信任判断合并了：

1. “这个 snapshot 过去是否由在线系统记录为 VERIFIED”依赖原 SQLite。
2. “这个 snapshot 现在是否完整、是否属于票据系统、恢复内容是否自洽”可以由 restic 仓、manifest、数据库和审计链独立验证。

原盘全损时第 1 条天然不可用。因此灾难入口必须建立独立验证链，不能放宽普通恢复入口，也不能伪造原 `BackupRun`。

## 4. 目标流程

```text
选定 A/B + 精确 snapshot ID
        -> 读取该仓专用凭据
        -> restic 全仓 check
        -> 恢复到事先创建的新空目录
        -> verify_restored_truth
        -> 只读业务校验
        -> 可选月包 canary
        -> 输出“副本已验证，未切换生产”
```

任一步失败都保留恢复副本供人工取证，但返回失败；不得清空目标、不得改线上数据、不得自动换根。

## 5. 接口冻结

### 5.1 服务接口

新增独立的灾难恢复服务或等价函数，输入固定为：

```python
restore_disaster_copy(
    repository_id: Literal["A", "B"],
    snapshot_id: str,
    target: Path,
) -> DisasterRestoreResult
```

`DisasterRestoreResult` 固定包含 `root`、`repository_check_ok`、`restic_ok`、`report`；`ok` 只有前三阶段和 `report.ok` 全部为真时才为真。调用方必须在 `finally` 或上下文清理中关闭 `result.report`。

约束：

- 不构造或读取原数据根数据库，不查询 `BackupRun`。
- `snapshot_id` 必须是 64 位小写十六进制，不接受 `latest`、前缀或模糊匹配。
- 只使用配置中 A/B 的一个明确仓，不接受命令行任意仓库 URL。
- 凭据仍从 Windows Credential Manager 读取，不进入参数、日志或报告。
- 在恢复前执行 `restic check --read-data-subset=100%`。
- 目标必须已存在、为空、本地直挂卷、非 reparse/symlink，且不与仓库重叠。
- 恢复后必须通过 `verify_restored_truth`；普通 `BackupService.restore` 的原台账门保持不变。

### 5.2 Windows CLI

新增 `scripts/Disaster-Restore-ReceiptBackup.py`：

```text
--config <绝对路径>
--repository A|B
--snapshot <64位小写十六进制>
--target <已存在的新空目录>
[--monthly-output <已存在的新空目录> --period YYYY-MM ...]
```

`--config` 继续采用 `finance-backup-config/v1`，且 JSON 必须同时含 `A`、`B`、`staging`。灾难模式只对明确选中的仓执行物理访问；未选仓离线或原 `staging` 已不存在，不得阻断选中仓恢复，但三者的字符串仍须通过严格词法校验。

`--monthly-output` 与 `--period` 必须同时出现或同时省略。省略时只完成核心恢复和只读业务校验；月包 canary 失败不得否定已经通过的核心字节恢复，但整条“含月包验收”命令仍返回失败。

### 5.3 返回语义

| 情况 | 退出码 | 对外文案 |
| --- | --- | --- |
| 参数或路径预检失败，尚未启动 restic | 2 | 仅提示恢复参数/目录条件不满足 |
| 已启动后 check、restore、真源或业务校验失败 | 1 | 明确“未验收、未替换原系统” |
| 核心恢复通过；可选 canary 也通过或未请求 | 0 | 明确“恢复副本已校验、未替换原系统” |

错误消息不得回显凭据、仓库 URL、原始路径、restic stderr 或任意恢复数据。

恢复证据必须分项记录 `repository_check`、`core_restore`、`truth_verification`、`business_verification`、`monthly_canary`、`overall` 和 `cutover=false`。若月包 canary 失败，应写成 `core_restore=PASS / monthly_canary=FAIL / overall=FAIL`，不得倒写核心字节恢复失败。

## 6. 验收标准

1. DR-001：原数据根和原 SQLite 不存在时，给定合成仓 A 的精确快照可恢复并通过完整真源校验。
2. DR-002：同一流程对仓 B 独立通过，不读取 A。
3. DR-003：代码路径不查询 `BackupRun`，普通恢复原有查询门仍保留。
4. DR-004：`latest`、短 ID、大写 ID、重复参数、任意仓库参数均在 restic 前拒绝。
5. DR-005：仓库 check 失败时不执行 restore。
6. DR-006：目标非空、与仓重叠、reparse/symlink、网络映射或身份中途变化时拒绝。
7. DR-007：恢复后 manifest、数据库、审计链或任一证据字节被篡改时失败。
8. DR-008：不请求月包时，空业务库也可完成核心恢复。
9. DR-009：请求月包时，参数必须成对；月包只写独立空目录，不发布。
10. DR-010：任何失败都不覆盖、不切换、不删除线上目录或既有目标内容。
11. DR-011：输出和测试证据中无凭据、仓库 URL 和真实票据内容。
12. DR-012：现有备份、普通恢复、工作台和云识别定向回归无退化。

## 7. 测试层次

| 层级 | 内容 | 最低新增 |
| --- | --- | --- |
| 单元 | 快照 ID、参数组合、check/restore 顺序、失败短路、输出脱敏 | 12 |
| 集成 | fake runner + 合成完整快照；A/B 各自恢复、篡改拒绝、空核心恢复 | 6 |
| Windows 路径安全 | 空目录、卷/身份、reparse、重叠与 TOCTOU | 6 |
| 真实本机 restic | 两个测试拥有仓，各恢复到不同新空目录 | 2 |

真实本机 restic 仍是技术验证，不代表正式物理 A+B。

## 8. 不要改坏的部分

- 不放宽现有 `BackupService.restore` 的 `BackupRun VERIFIED` 门。
- 不接受 `latest` 或自动选择“最新”快照。
- 不初始化、修复、清理、forget 或 prune 任何仓库。
- 不自动停止服务、替换 DataRoot、发布月包或执行生产切换。
- 不把原票、OCR 全文、付款信息或税号同步到公司通用知识库。

## 9. 明确不在本次

- Windows Service、开机自启、内网 HTTPS、证书和防火墙。
- 正式 A+B 介质、RPO/RTO、保留、异地、销毁和自动计划任务。
- BitLocker、整机重启、真实票据准确率和财税书面验收。
- 正式生产 cutover/rollback。该动作仍需单独书面灾难恢复授权。
- 自动选择快照或把 snapshot ID、配置、仓库口令、恢复工具包留在同一故障盘上。离机恢复套件是正式 A+B 验收的前置工作。
- 人力智能体、合同法务智能体或完整财务 ERP。

## 10. 回滚

本补充只增加独立入口和测试，不修改数据库 schema、不迁移业务数据。代码回滚范围是 `app/src/finance_receipts/backup/disaster.py`、`app/src/finance_receipts/backup/config.py` 中新增的灾难 factory/import、`scripts/Disaster-Restore-ReceiptBackup.py` 及两份对应测试；回滚后重跑普通备份/恢复定向测试。不得因回滚删除恢复目标、restic 仓、DataRoot、Vault 或任何票据字节。现有普通恢复和已生成 restic 快照保持不变。
