# 部署与运维：Linux + Docker + PostgreSQL（单租户）

适用于一家公司独立部署：PostgreSQL 16、职能工作台（FastAPI，单进程）、Caddy TLS 网关，均为 Docker Compose 服务。原 Windows 内网安装包（`run.py`、`deploy/*.ps1`）保持不变，可并行存在。

## 1. 架构

```
浏览器 ──HTTPS──▶ gateway (Caddy, 与 app 共享网络命名空间)
                    │  校验 Origin；向后端只呈现回环 Host/Origin
                    ▼
               app 127.0.0.1:8000（uvicorn 单进程、64 线程、连接池 80）
                    │  ERP_DATABASE_URL
                    ▼
               postgres:16  ── 每个原 SQLite 业务库 = 一个 schema（main_erp、main_people …）
               /data 卷     ── 上传原件、票据收件箱等文件
```

- 应用仍只监听容器内回环地址，与 Windows 包的信任模型一致；宿主机只暴露网关端口。
- 跨业务域办理（采购、报销、离职结算等）在 PostgreSQL 中是**同一个数据库事务**，不再依赖 SQLite 多文件超级日志。
- 写事务按 schema 取事务级 advisory 锁，保持原有的“串行写”语义；GET 请求在**同一个只读 REPEATABLE READ 快照**中读取所有业务域，不排队、不抢写锁，读到的各库数据属于同一时刻。
- 仍为单进程：跨域一致性另有进程内锁。100 人并发实测由单进程承担（见第 6 节）。

## 2. 首次部署

```bash
cp docker/.env.example docker/.env            # 设置访问地址、模式
mkdir -p docker/secrets
openssl rand -base64 24 > docker/secrets/pg_password
printf '%s' '至少12位的管理员密码' > docker/secrets/owner_password
chmod 700 docker/secrets && chmod 444 docker/secrets/*   # 应用以 uid 10001 运行
docker compose -f docker/compose.yaml --env-file docker/.env up -d --build
docker compose -f docker/compose.yaml --env-file docker/.env ps
```

`.env` 关键项：

| 变量 | 说明 |
| --- | --- |
| `ERP_MODE` | `synthetic-only`（演示/测试）或 `production`（真实资料） |
| `ERP_SITE_ADDRESS` / `ERP_PUBLIC_ORIGIN` | 用户在浏览器中输入的地址，必须完全一致（含端口） |
| `ERP_THREADS` / `ERP_PG_POOL_MAX` | 请求线程数 / 数据库连接池上限，默认 64 / 80 |
| `PG_SHARED_BUFFERS` / `PG_EFFECTIVE_CACHE` | PostgreSQL 内存参数，按主机内存调整 |
| `LIBRARY` | 基础镜像仓库前缀，Docker Hub 受限时可改为镜像站（如 `mirror.gcr.io/library`） |

TLS 默认使用 Caddy 内部 CA（`tls internal`），需要把 Caddy 根证书分发给客户端，或改用公司证书（修改 `docker/Caddyfile` 的 `tls` 行）。

## 3. 从现有 SQLite 数据迁移

```bash
# 1) 停止旧应用，备份原数据目录（含 *.sqlite3）
# 2) 只启动数据库
docker compose -f docker/compose.yaml --env-file docker/.env up -d postgres
# 3) 正式迁移（工具逐表核对行数与 SHA-256；按 2026-11-19 决定不做副本演练，--dry-run 为可选的事前检查）
docker compose -f docker/compose.yaml --env-file docker/.env run --rm \
  -v /旧数据目录:/legacy:ro app python scripts/migrate_sqlite_to_postgres.py --data-root /legacy --dry-run
docker compose -f docker/compose.yaml --env-file docker/.env run --rm \
  -v /旧数据目录:/legacy:ro app python scripts/migrate_sqlite_to_postgres.py --data-root /legacy
# 4) 把原件等文件复制进 appdata 卷，再启动全部服务
```

迁移工具：只迁移业务库（含 `identity` 表的文件）；每个库一个事务；目标非空则拒绝；保留原行序（“最新在前”与审计哈希链不变）；逐表核对行数与 SHA-256。实测：9 个库 3,332 行迁移后，各主要接口（含经营核对汇总）的返回与迁移前逐字段一致。

## 4. 备份与恢复

```bash
# 备份（PostgreSQL 逻辑备份 + /data 原件，带 SHA256SUMS，默认保留 14 天）
docker compose -f docker/compose.yaml --env-file docker/.env --profile backup run --rm backup
```

建议用宿主机 cron/systemd timer 每晚执行，并把 `backups` 卷同步到异地。恢复：新环境启动 postgres 后 `pg_restore -d erp erp.dump`，再解压 `data.tgz` 到 appdata 卷。请定期做恢复演练。

## 5. 升级

```bash
git pull && docker compose -f docker/compose.yaml --env-file docker/.env up -d --build
```

app 重启时 gateway 会随之重启（两者共享网络命名空间）。升级前先执行一次备份。

## 6. 容量实测（4 vCPU / 15 GB，合成数据）

| 场景 | 结果 |
| --- | --- |
| 100 名并发用户，每人每 1–3 秒一次操作（约 46 次/秒），另有 1 人持续跑经营核对汇总，持续 60 秒 | 0 错误；常用读取中位 20–200 ms、p95 ≤ 0.8 s；写入中位 75 ms；汇总中位 0.8 s |
| 同等压力下 SQLite（修复锁冲突后） | 40 人真实节奏 0 错误；更高压力时写入排队明显 |

压测工具：`scripts/load_test.py`（混合读写、可选报表循环、可调操作间隔），每次发布前建议复测。真实办公场景的操作频率通常远低于上述压力。

## 7. 已知限制与上线前须知

1. **多人登录依赖统一身份（OIDC）**。代码中有两道既有门禁：生产模式（`production`）拒绝平台身份配置，且平台身份要求回环工作台地址（“LAN ingress is a separate deployment gate”）。在这两项完成产品与权限验收之前，生产环境只能使用本地管理员账号；容器入口已支持 `ERP_IDENTITY_CONFIG`，门禁由应用自身判断，本次未绕过。
2. 独立的财务票据应用（PRJ-202608-006 冻结发行包）仍使用其自身的 SQLite，不在本次迁移范围；Docker 栈暂未包含该服务。
3. PostgreSQL 后端通过兼容层执行原有 SQL（`core/pgstore.py`）。回归对比（55 个后端相关测试文件，约 1,100 项）：SQLite 947+ 项通过，PostgreSQL 下额外失败 27 项，全部为测试夹具对 SQLite 的直接操作，非产品行为：
   - 23 项直接打开、删除、篡改 `.sqlite3` 文件或断言这些文件存在；
   - 2 项写入非法 JSON 字节以模拟损坏（PostgreSQL 在写入时即拒绝，更严格）；
   - 2 项在 GET 请求内部注入写操作以模拟并发修改（被只读快照拒绝；真实并发修改来自其他请求，快照读取保持一致）。
   这些测试需改写为与数据库无关的夹具，列入后续“测试分层”工作。
4. GET 请求中的写入会被数据库拒绝（只读快照）。目前未发现生产代码在 GET 中写入；如后续新增，需改为 POST。
