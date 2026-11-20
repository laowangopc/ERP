# 部署与运维：Linux + Docker + PostgreSQL（单租户）

适用于一家公司独立部署：PostgreSQL 16、职能工作台（FastAPI，单进程）、Caddy TLS 网关、统一身份（Keycloak + 身份核对适配器），均为 Docker Compose 服务。原 Windows 内网安装包（`run.py`、`deploy/*.ps1`）保持不变，可并行存在。

## 1. 架构

```
浏览器 ──HTTPS──▶ gateway (Caddy, 以 uid 10001 运行, 与 app 共享网络命名空间)
                    │  校验 Origin；/auth/* → keycloak；其余 → app（回环 Host/Origin）
                    ├──────────────▶ keycloak:8080（统一账号登录页、账号与角色）
                    ▼
               app 127.0.0.1:8000（uvicorn 单进程、64 线程、连接池 80）
                    │  每个请求 → identity 127.0.0.1:8081 /api/me（15 秒缓存）
                    │              └─▶ keycloak UserInfo：账号是否有效、当前角色
                    │  ERP_DATABASE_URL
                    ▼
               postgres:16  ── 每个原 SQLite 业务库 = 一个 schema（main_erp、main_people …）
                               keycloak schema（账号、角色、登录会话）
               /data 卷     ── 上传原件、票据收件箱等文件
```

- 应用仍只监听容器内回环地址，与 Windows 包的信任模型一致；宿主机只暴露网关端口。
- 跨业务域办理（采购、报销、离职结算等）在 PostgreSQL 中是**同一个数据库事务**，不再依赖 SQLite 多文件超级日志。
- 写事务按 schema 取事务级 advisory 锁，保持原有的“串行写”语义；GET 请求在**同一个只读 REPEATABLE READ 快照**中读取所有业务域，不排队、不抢写锁，读到的各库数据属于同一时刻。
- 仍为单进程：跨域一致性另有进程内锁。100 人并发实测由单进程承担（见第 8 节）。

## 2. 首次部署

```bash
cp docker/.env.example docker/.env            # 设置访问地址、模式
mkdir -p docker/secrets
openssl rand -base64 24 > docker/secrets/pg_password
printf '%s' '至少12位的管理员密码' > docker/secrets/owner_password
openssl rand -base64 18 > docker/secrets/kc_admin_password     # Keycloak 管理控制台（kcadmin）
chmod 700 docker/secrets && chmod 444 docker/secrets/*   # 应用以 uid 10001 运行
docker compose -f docker/compose.yaml --env-file docker/.env up -d --build
docker compose -f docker/compose.yaml --env-file docker/.env ps
```

`.env` 关键项：

| 变量 | 说明 |
| --- | --- |
| `ERP_MODE` | `synthetic-only`（演示/测试）或 `production`（真实资料） |
| `ERP_SITE_ADDRESS` / `ERP_PUBLIC_ORIGIN` | 用户在浏览器中输入的地址，必须完全一致（含端口）；可以是局域网主机名或公司域名 |
| `ERP_PUBLIC_HOST` / `ERP_PUBLIC_PORT` | 上述地址的主机名与端口（端口须与地址一致，未写端口即 443） |
| `ERP_SIGN_IN` | `unified`（默认，统一账号多人登录）或 `local`（仅单一管理员账号） |
| `ERP_ROLE_CACHE_SECONDS` | 在 Keycloak 停用账号或调整角色后，最长多少秒对已登录会话生效，默认 15 |
| `ERP_ADMIN_NETWORKS` | 允许打开 Keycloak 管理控制台的网段，默认内网地址段（`private_ranges`） |
| `ERP_THREADS` / `ERP_PG_POOL_MAX` | 请求线程数 / 数据库连接池上限，默认 64 / 80 |
| `PG_SHARED_BUFFERS` / `PG_EFFECTIVE_CACHE` | PostgreSQL 内存参数，按主机内存调整 |
| `LIBRARY` | 基础镜像仓库前缀，Docker Hub 受限时可改为镜像站（如 `mirror.gcr.io/library`） |

TLS 默认使用 Caddy 内部 CA（`tls internal`），需要把 Caddy 根证书分发给客户端，或改用公司证书（修改 `docker/Caddyfile` 的 `tls` 行）。

## 3. 统一身份（多人登录）

默认启用。用户打开工作台 → “使用统一账号登录” → Keycloak 登录页（中文）→ 回到工作台。工作台不保存密码，也不信任会话里缓存的角色：**每个请求**都经身份核对适配器向 Keycloak 确认账号仍有效、读取当前角色（15 秒缓存）。

### 角色

| 角色 | 含义（与工作台权限一致） |
| --- | --- |
| `ADMIN` | 系统管理员：全部办理、原有管理功能、系统设置 |
| `OPERATOR` | 经办人员：业务办理页面（行政、采购、库存等） |
| `REVIEWER` | 审核人员：业务办理页面中的审批与复核 |
| `BUSINESS_USER` | 普通员工：业务办理页面中本人可办理的事项 |
| `READER` / `BUILDER` | 只读 / 开发维护（只能读取开发配置），不进入业务办理 |

业务页面内部还会按单据归属、办理动作、来源版本逐项核对，角色只是第一道门。

### 开账号

```bash
# 新账号：打印一次性密码，首次登录时须修改
docker/identity-user.sh zhang.san "张三" BUSINESS_USER
docker/identity-user.sh wang.wu  "王五" OPERATOR REVIEWER
# 再次执行同一账号 = 调整角色（密码不变）
```

也可以在 Keycloak 管理控制台（`https://<地址>/auth/admin/`，账号 `kcadmin`，密码见 `docker/secrets/kc_admin_password`，仅内网可打开）中管理：Realm `erp` → Users。停用账号、移除角色在 `ERP_ROLE_CACHE_SECONDS` 内对已登录会话生效。首次登录后建议在控制台另建一个永久管理员并删除引导账号 `kcadmin`。

### 行为与安全要点

- 登录会话 8 小时（与工作台会话一致）；退出登录同时结束 Keycloak 会话，下次登录需重新输入密码（公用电脑安全）。
- 连续 10 次密码错误临时锁定；密码至少 10 位，不能与用户名相同，不能与最近 3 次相同。
- 访问令牌只保存在服务端；浏览器只持有 `HttpOnly`、`Secure`、`SameSite=Strict` 的会话 Cookie。
- 网关只对来自回环、且与 `ERP_PUBLIC_ORIGIN` 完全一致的 `X-Forwarded-Host` 采信公开地址（登录回调校验用）。
- 账号与角色保存在同一 PostgreSQL 的 `keycloak` schema，夜间备份一并覆盖。
- 网站改用公司证书（公网 CA 签发）时，在 `.env` 写 `ERP_OIDC_CA_BUNDLE=`（留空）；公司内部 CA 则写其根证书路径并挂载进 app。
- 若暂不需要多人登录：`.env` 写 `ERP_SIGN_IN=local`。注意：数据目录一旦启用过统一身份即被绑定，不能再退回单一管理员登录（防止权限降级）。

### 从旧版本升级

网关改为以 uid 10001 运行。已有部署升级时先执行一次：

```bash
docker compose -f docker/compose.yaml --env-file docker/.env stop gateway
docker run --rm -v erp_caddydata:/data --entrypoint chown caddy:2-alpine -R 10001:10001 /data
openssl rand -base64 18 > docker/secrets/kc_admin_password && chmod 444 docker/secrets/kc_admin_password
docker compose -f docker/compose.yaml --env-file docker/.env up -d --build
```

## 4. 从现有 SQLite 数据迁移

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

## 5. 备份与恢复

```bash
# 备份（PostgreSQL 逻辑备份 + /data 原件，带 SHA256SUMS，默认保留 14 天）
docker compose -f docker/compose.yaml --env-file docker/.env --profile backup run --rm backup
```

每晚自动执行（systemd 定时器，随仓库提供）：

```bash
sudo cp docker/systemd/erp-backup.{service,timer} /etc/systemd/system/
sudo sed -i 's#WorkingDirectory=/opt/erp#WorkingDirectory=/实际/仓库路径#' /etc/systemd/system/erp-backup.service
sudo systemctl daemon-reload && sudo systemctl enable --now erp-backup.timer
systemctl list-timers erp-backup.timer        # 下次执行时间（默认每晚 02:30 左右）
journalctl -u erp-backup.service -n 20        # 最近一次结果（成功时末行为 backup ok）
```

备份同时包含 Keycloak 账号与角色（同库 `keycloak` schema）。请把 `backups` 卷同步到异地。恢复：新环境启动 postgres 后 `pg_restore -d erp erp.dump`，再解压 `data.tgz` 到 appdata 卷。请定期做恢复演练。

## 6. 运行监控

| 项目 | 说明 |
| --- | --- |
| `GET /health` | 存活检查（进程在运行） |
| `GET /health/ready` | 就绪检查：数据库可用返回 200，否则 503（容器健康检查使用此项） |
| 访问日志 | 每个请求一行 JSON：时间、方法、路径（不含查询参数，登录回调中的授权码不会落盘）、状态码、耗时、请求编号；`docker compose logs app` 查看 |
| 请求编号 | 每个响应带 `X-Request-Id`，与日志中的 `rid` 对应，用户报错时可凭此定位 |
| 慢请求 / 错误 | 超过 `ERP_SLOW_MS`（默认 2000 ms）记为 `warning`，5xx 记为 `error`；可用 `docker compose logs app \| grep '"level": "error"'` 筛选 |
| 日志轮转 | 所有容器日志单文件 20 MB、保留 5 个（`LOG_MAX_SIZE` / `LOG_MAX_FILES`），不会占满磁盘 |

数据库重启（升级、维护）后，连接池会在取用时校验并替换失效连接，用户请求不会因此报错（实测：重启后 30 个并发请求全部成功）。

## 7. 升级

```bash
git pull && docker compose -f docker/compose.yaml --env-file docker/.env up -d --build
```

app 重启时 gateway 会随之重启（两者共享网络命名空间）。升级前先执行一次备份。

## 8. 容量实测（4 vCPU / 15 GB，合成数据）

| 场景 | 结果 |
| --- | --- |
| 100 名并发用户，每人每 1–3 秒一次操作（约 46 次/秒），另有 1 人持续跑经营核对汇总，持续 60 秒 | 0 错误；常用读取中位 20–200 ms、p95 ≤ 0.8 s；写入中位 75 ms；汇总中位 0.8 s |
| 同等压力下 SQLite（修复锁冲突后） | 40 人真实节奏 0 错误；更高压力时写入排队明显 |

压测工具：`scripts/load_test.py`（混合读写、可选报表循环、可调操作间隔），每次发布前建议复测。真实办公场景的操作频率通常远低于上述压力。

## 9. 已知限制与上线前须知

1. **统一身份已上线**（2026-11-20）：生产模式可使用统一账号；工作台地址可为局域网/公司域名的 HTTPS 地址。端到端实测（真实浏览器 → 网关 → Keycloak → 工作台）：管理员/员工/审核人登录、首次登录强制改密、错误密码提示、退出后需重新输入密码、在线移除角色与停用账号后会话被拒绝，均通过。
2. 独立的财务票据应用（PRJ-202608-006 冻结发行包）仍使用其自身的 SQLite，不在本次迁移范围；Docker 栈暂未包含该服务。
3. PostgreSQL 后端通过兼容层执行原有 SQL（`core/pgstore.py`）。回归对比（55 个后端相关测试文件，约 1,100 项）：SQLite 947+ 项通过，PostgreSQL 下额外失败 27 项，全部为测试夹具对 SQLite 的直接操作，非产品行为：
   - 23 项直接打开、删除、篡改 `.sqlite3` 文件或断言这些文件存在；
   - 2 项写入非法 JSON 字节以模拟损坏（PostgreSQL 在写入时即拒绝，更严格）；
   - 2 项在 GET 请求内部注入写操作以模拟并发修改（被只读快照拒绝；真实并发修改来自其他请求，快照读取保持一致）。
   这些测试需改写为与数据库无关的夹具，列入后续“测试分层”工作。
4. GET 请求中的写入会被数据库拒绝（只读快照）。目前未发现生产代码在 GET 中写入；如后续新增，需改为 POST。
