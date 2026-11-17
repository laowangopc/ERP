---
文档类型: 灾难恢复补充实施计划
项目编号: PRJ-202608-006
状态: COMPLETE-INTERNAL-WITH-EXPLICIT-INPUTS / 生产执行继续受 G1 阻断
日期: 2026-09-01
---

# 票据 DataRoot 全损恢复补充实施计划

依据：[补充设计](../specs/2026-09-01-receipt-disaster-recovery-design.md)。

## 边界

只实现不依赖原数据库的恢复副本验证，以及核心恢复与月包 canary 解耦。测试使用 fake runner、测试拥有目录、测试拥有的本地 restic 仓或合成数据；不读取生产 Vault、不访问正式 A/B、不停止当前 8765、不切换 DataRoot。该阶段要求操作员已有精确 snapshot ID 和离机恢复输入，不把它写成整机、凭据与工具同时丢失也可恢复。

## 精确文件

| 文件 | 动作 |
| --- | --- |
| `app/src/finance_receipts/backup/disaster.py` | 新增无 live DB 依赖的恢复服务及 `DisasterRestoreResult` |
| `app/src/finance_receipts/backup/config.py` | 新增不触碰未选仓的灾难配置构造入口 |
| `scripts/Disaster-Restore-ReceiptBackup.py` | 新增严格 Windows CLI |
| `app/tests/backup/test_disaster_restore.py` | 新增服务、A/B、失败短路、篡改和空核心测试 |
| `app/tests/backup/test_disaster_restore_cli.py` | 新增参数、脱敏与可选月包测试 |
| `app/tests/backup/test_rehearsal.py` | 只在需要时补空核心/月包解耦回归 |

普通 `BackupService.restore` 和 `scripts/Restore-ReceiptBackup.py` 的原台账门不得放宽。

配置继续使用 `finance-backup-config/v1` 的 `A/B/staging` 严格形状，但灾难入口只访问选中仓；未选仓或旧 staging 不存在不得阻断恢复。

## Task 1：先固定失败测试

- 在 `app/tests/backup/` 新增 DR-001 至 DR-012 对应测试。
- 先证明现有入口在原 SQLite 不存在时失败，并固定普通恢复门不可放宽。
- 固定 check 必须先于 restore、失败短路、精确快照 ID、目标路径和输出脱敏。

验收：新增用例先因独立灾难入口不存在而失败，既有备份测试不改期望。

## Task 2：实现独立恢复服务

- 在 `app/src/finance_receipts/backup/` 增加独立灾难恢复组件。
- 复用现有仓库白名单、Credential Manager、受控 runner、路径锁和 `verify_restored_truth`。
- 不初始化仓、不查询原 engine、不复用会触发 `BackupRun` 查询的普通 `restore`。

验收：fake runner 的 A/B、check 失败、restore 失败、篡改和路径异常全部按设计返回。

## Task 3：实现严格 Windows CLI

- 新增 `scripts/Disaster-Restore-ReceiptBackup.py`。
- 只从严格配置读取 A/B；参数中没有任意仓 URL 和凭据。
- 退出码、中文安全文案和参数成对规则按设计冻结。

验收：CLI 单元测试覆盖所有预检和错误边界，不回显输入值。

## Task 4：月包 canary 解耦

- 核心恢复和 `verify_restored_business` 先独立出结论。
- 月包仅在同时提供输出目录与月份时运行。
- 普通恢复的已有必填调用保持兼容；新增入口默认不要求月包。

验收：空核心可在不请求月包时通过；请求月包的异常仍 fail closed。

## Task 5：回归与证据

在项目根依次运行：

```powershell
Set-Location app
uv run pytest tests/backup/test_disaster_restore.py tests/backup/test_disaster_restore_cli.py tests/backup/test_rehearsal.py -q
uv run pytest tests/backup -q
uv run pytest tests/runtime/test_backup_coordination.py tests/workbench/test_backup_config.py tests/workbench/test_operations.py -q
```

另用两个测试拥有的本地 restic 仓执行 A、B 各一次精确快照恢复；输出只能进入新的空测试目录。证据写入 `reports/stage0/DISASTER-RECOVERY-CLOSURE.md`，至少记录命令、退出码、用例数、耗时、JUnit 路径与 SHA-256、A/B 是否独立调用、未读取 Vault/未触碰 8765 的声明，并分列 `repository_check/core_restore/truth_verification/business_verification/monthly_canary/overall/cutover`。最后运行 `git diff --check` 和敏感模式扫描，不记录仓库口令、endpoint 或真实票据内容。

最终只可写成“DataRoot 全损且精确恢复输入仍可取得时，软件路径通过本机合成验证”。离机 snapshot 目录/回执、配置 hash、密码托管、恢复账户、固定工具包，以及正式 A+B、物理独立、BitLocker、中心主机、整机重启和生产切换继续标记 `INCOMPLETE`。

## 实施结果

Task 1 至 Task 5 已按上述边界完成。最终状态、分阶段结论、JUnit、SHA-256、真实本机 A/B 技术用例及未关闭外部门见 [DataRoot 灾难恢复内部关闭报告](../../../reports/stage0/DISASTER-RECOVERY-CLOSURE.md)，每次精确命令、退出码和控制台摘要见[命令回执](../../../reports/stage0/DISASTER-RECOVERY-COMMAND-RECEIPTS.md)。开发中曾保留一次既有 installer timing 失败及其独立复跑；完成最后两项 P1 修复后，最终稳定代码已另行完整重跑并取得 `305 PASS / 2 DESELECTED / 0 FAIL`。
