# ERP

面向日常办公和企业业务的职能 ERP 与业务 Agent 前端源码。

本仓库保存 2026-11-17 上传时点的实际工作区源码，包括未提交的开发成果；不是生产发布包，也不表示全部业务验收已经完成。

## 目录

| 路径 | 内容 |
| --- | --- |
| `projects/PRJ-202609-002/source-worktrees/private-retention-20261010-r1/` | ERP 主应用：FastAPI、业务规则、Web 前端、Agent 适配、安装运维脚本和测试 |
| `projects/PRJ-202609-003/integration/` | 法务基础域 |
| `projects/PRJ-202609-004/integration/` | 人事、行政和采购基础域 |
| `projects/PRJ-202608-006/source/finance-receipts/` | 财务票据应用、财务 operations、迁移、测试和 Harness 插件源码 |
| `docs/` | 当前前端信息架构和源码交付说明 |
| `SOURCE-MANIFEST.json` | 上传文件的大小、SHA-256 和原始来源映射 |

保留上述目录层级，是因为当前 ERP 通过相对项目路径读取基础域；`domain-overrides/` 是覆盖层，必须和基础域一起保留。

## 技术结构

- Python 3.12 / FastAPI：业务 API、认证权限、版本控制、不可变业务历史；依赖由 `pyproject.toml` + `uv.lock` 锁定。
- 数据库：PostgreSQL 16（`ERP_DATABASE_URL`，每个业务域一个 schema，见 `core/pgstore.py`）；未配置时仍使用各业务域 SQLite 文件。
- 前端：原生 JavaScript / HTML / CSS 页面 + Vite / TypeScript / React（`frontend/`，按页面逐步替换）。
- 部署：Linux + Docker Compose（`docker/`：PostgreSQL、应用、Caddy TLS 网关、备份任务）；原 Windows 内网安装包保留。
- `core/erp_business/`：采购、库存、应付、付款、销售、资产、预算、工资社保与总账。
- `agent/`、`agents/`：受控工具、会话、流程提案与 Harness 进程适配。
- `domain-overrides/`：对原生领域的业务桥接和兼容实现。
- `provenance/`、`THIRD_PARTY_NOTICES.md`：实际采用的开源来源与许可记录。

## 本地运行入口

Linux / Docker 部署见 `docs/DEPLOYMENT-LINUX-DOCKER-POSTGRES.md`（入口 `server.py`）。Windows 主应用入口仍为 ERP 目录内的 `run.py`、`Start-Test.ps1`；生产及离线包脚本见 `deploy/` 和 `scripts/`。

依赖声明分布在财务应用的 `app/pyproject.toml`、`app/uv.lock`，以及 ERP 的 `deploy/*requirements.txt` 和 `core/ocr-vendor-requirements.txt`。ERP 根目录目前没有完整的统一依赖锁文件；不要把已有离线发行包的构建脚本视为从空机器一键安装说明。

Windows 测试模式要求独立的 `D:/CodexRuntime` 子目录；设置自己的 `FUNCTION_LAB_PASSWORD` 环境变量后，在 ERP 源码目录运行：

```powershell
python run.py --data-root D:\CodexRuntime\erp-source-demo --port 18193 --finance-port 18194 --synthetic-only
```

只监听 `127.0.0.1`。上述命令还需要先准备 Python 依赖；独立票据服务需另行配置经过核验的财务发行包。平台身份、新版分层导航与岗位范围需要显式的统一身份配置；本地 owner 登录仍保留兼容页面。

## 数据与外部组件

不包含本地数据库、上传原件、真实票据、账号凭据、会话、私钥、模型权重、虚拟环境、node_modules、安装发行包和本地 Git 历史。测试中的固定密码、票据和人员资料属于合成夹具，不能作为正式账号配置。

Node、Harness SDK、OCR 引擎/模型、Caddy 和已冻结的财务离线发行包仍是外部运行输入；仓库包含适配和打包源码，不把这些二进制运行资产伪装成业务源码。

## 验证状态

上传只验证文件范围、常见凭据格式和远端文件完整性，不重新运行集成测试或回归。历史测试结果保留在各源码文档中，不能替代当前版本的完整业务验收。最新 IA 记录见 `docs/FRONTEND-IA-REFACTOR-20261116.md`；界面重构（Shell v2：导航、全局搜索、抽屉、设计体系）见 `docs/FRONTEND-UI-REDESIGN-20261118.md`。

## 许可

本次上传不为第一方项目新增开源许可证，也不改变仓库的私有可见性。第三方代码继续遵守各自已有许可证和来源声明。
