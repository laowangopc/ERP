# 采购结束后更正的财务协调

2026-09-21。资金事实仍由财务 operations 持有，采购与资产仍由行政域持有；不替代原生财务票据库、不执行银行交易。

POST `/api/finance-operations/purchases/{id}/reopen-delivery` 接受当前采购版本、命令键、实际日期、说明、采购原件 ID、本人确认与核准依据。协调器与行政共用进程内锁，以财务 SQLite 为主库，通过已有 AttachedStore 在同一回滚日志事务内：

1. 核对采购状态、历史日期与原件；调用行政 `resume_delivery` 生成新采购值。
2. 如已结清，核对对应财务记录身份/状态，将旧结清改为 reopened 并保留原核对数据与重开事件。
3. 新增 `purchase_amendment` 留痕；行政保存旧验收/归档，回到 receiving/pending。

任一写入失败全部回滚。命令重放不重复生成事件，旧版本拒绝；入口仍需已登录身份和 CSRF。普通财务 `/reopen` 只退回财务待核对，不表示允许修改已经结束的验收。

后续实际退货、登记更正、资产重新登记由行政专用动作处理；净验收改变后必须再次核对财务、记录实际退款与来源变化，不自动冲销款项或红冲发票。所有新记录沿已有域导出/冷恢复保存。

联合验证入口：002 `tests/test_purchase_amendments.py`、`deliverables/purchase-amendments-20260921/REPORT.md`。本批没有中心部署、原生票据运行源码重建或新模型调用。
