# 中心主机安装与使用

版本：0.1.0-rc.1-lan。支持真实资料录入；这是发布候选，需完成下述中心主机验收，不能仅凭文件解压就认为已经上线。

## 安装（在 192.168.1.10 上操作）

1. 将整个压缩包解压到一个新目录，不覆盖旧版本。网盘只是分发位置，程序和数据库安装在中心主机本地 D 盘。
2. 右键 `Install-Center.cmd`，选择“以管理员身份运行”。不要只输入脚本文件名，也不要在其他电脑上执行安装。
3. 设置新的 admin 密码（至少 12 位），再次输入确认；然后在隐藏输入框中输入硅基流动 API Key。密钥不写进交付包，使用这台主机的 DPAPI 加密保存，文件限制为管理员与运行服务访问。
4. 安装需要 D 盘为 NTFS、可用空间至少 2 GB，192.168.1.10 所属网络已设为“专用”。安装器不会更改网络类型，不覆盖已有安装，不停止其他程序。
5. 安装后自动启动并检查服务。如果失败，保留窗口和目录，不删除数据。日志位于 `D:\CodexRuntime\function-agents-integration\lan-production-01\state`。开机自动运行，不需要 Codex 在线。

不需要安装 Python 或 PowerShell 7；使用系统自带 Windows PowerShell 5.1 和包内 Python。

## 浏览器访问

- 职能工作台：`https://192.168.1.10:8443`
- 财务票据：`https://192.168.1.10:8444`，独立登录。
- 初始账户均为 admin，密码是安装时设置的值；不沿用旧版本的 123456。
- 工作台右上角可修改登录密码，修改后所有工作台会话失效，重启仍使用新密码；这不会修改票据工作台的独立密码。

HTTPS 使用内部证书。首次访问前，由管理员从中心主机复制下列**公开根证书**到客户端，并核对 SHA256 指纹，然后导入当前用户的“受信任的根证书颁发机构”：

`D:\CodexRuntime\function-agents-integration\lan-production-01\state\tls\pki\authorities\local\root.crt`

只复制 root.crt，不复制该目录的私钥或整个 tls 文件夹。不要直接绕过浏览器证书警告。安装脚本不会自动扩大客户端的证书信任。

## 真实资料范围

- 合同：粘贴正文或导入 TXT、普通 DOCX、可复制文字 PDF（300 KB 以内），保存原件，人工核对字段，确认、履约、归档及新版本关联。带图片/扫描页/修订等复杂文档会拒收；尚未实现任意合同的自动法律审查。
- 人力：员工基本资料、入职清单、试用期提醒、离职交接。离职前有未归还物品会拦截办结。不包含工资、社保计算或证件采集。
- 行政：申请、批准、办理、资产领用与归还及记录归档。付款、实际用印仍在线下办理。
- 财务：接通原有票据运行时，使用硅基流动识别、结构化与分类。上传真实票据时仍需按页面确认云端识别；不会自动把合同或人员资料发送云端。
- 智能体中心：合同、人力、行政目前根据台账整理本地办理清单，不是自由问答模型，也不自动执行业务动作。

## 停止、备份和恢复

安装时创建每天本地时间 03:00 的备份任务，会短暂停止服务、生成一致备份，再请求恢复服务。主动维护停机时跳过，不擅自重新启用。任务运行结果在 backups/cycle-*.json，全部备份保留、不自动删除；需定期检查磁盘空间。自动任务的中心主机执行结果仍需安装后验收。

以管理员打开 Windows PowerShell，在解压目录运行 `& '.\Stop-Lan.ps1'`，完成后再运行 `& '.\Backup-Lan.ps1'`。成功备份在安装目录的 backups 中；恢复运行使用 `& '.\Start-Lan.ps1'`，检查使用 `& '.\Check-Lan.ps1'`。

备份含真实业务原件、账号哈希和审计记录，必须限制访问；不含 API Key、DPAPI 或 HTTPS 私钥。默认同盘备份只能防误改，不能防硬盘损坏，需将已停止时生成的备份加密复制到独立介质。

恢复使用包内 `deploy/recovery.py restore`，目标必须为全新的本地运行目录，不覆盖现有数据。正式与测试备份不能互换。恢复到另一台机器时需要重新配置主机凭据、证书及服务；不要直接复制 DPAPI 文件。

## 从共享盘升级现有中心

如果中心已经安装旧版，不要再次运行 `Install-Center.cmd`。在中心主机上右键包根目录的 `Upgrade-Center.cmd`，先以管理员身份运行只读预检；脚本会把候选包复制到 `D:\CodexRuntime\function-agents-integration\upgrade-candidate-<时间>`，再调用包内 `Upgrade-Lan.ps1`。候选目录必须保留，确认当前版本、候选版本和 SHA-256 后，再在管理员 PowerShell 中运行同一目录的 `Upgrade-Center.ps1 -Apply`。该入口专门处理从 UNC/映射盘启动导致的“local path outside the dedicated runtime refused”，不会覆盖 `state`、`data`、`secrets` 或现有回滚版本。

## 整包升级与回退

升级只在中心主机本地 D 盘执行。先把候选 ZIP 解压到 `D:\CodexRuntime\function-agents-integration\upgrade-candidate-01` 等新目录，再以管理员打开 Windows PowerShell，在候选包的 `deploy` 目录运行预检：

```powershell
& '.\Upgrade-Lan.ps1' -Package 'D:\CodexRuntime\function-agents-integration\upgrade-candidate-01' -Root 'D:\CodexRuntime\function-agents-integration\lan-production-01'
```

只有核对当前版本、候选版本和 manifest SHA-256 后，才追加 `-Apply`。脚本会再次逐文件验证候选包，保留 `state/data/secrets`，停机后把旧 `release` 和 `install.json` 保存到 `backups\releases\release-时间-旧哈希前缀`，切换整包并执行 HTTPS 健康检查；失败会自动恢复旧版，失败包也会保留，不能删除备份或强制杀进程。升级和回退事件写入 `state\release-operations.jsonl`，工作台“运行监控 → 当前版本”只显示脱敏的最近记录。

查看某个保留版本并预检回退（不改变文件）：

```powershell
& '.\Rollback-Lan.ps1' -BackupId 'release-20261002-030000-0123456789ab' -Root 'D:\CodexRuntime\function-agents-integration\lan-production-01'
```

确认哈希后再追加 `-Apply`。回退同样先停机、切换整包、恢复对应安装记录并健康检查；回退失败会尝试恢复回退前版本并留下记录。不要在客户端、网络共享路径或源码目录直接执行，也不要把 `-Apply` 当作普通启动命令。

同一主机恢复演练示例（管理员 PowerShell，先停止服务；恢复到新目录不会自动替换现有服务）：

```powershell
$installation = 'D:\CodexRuntime\function-agents-integration\lan-production-01'
& "$installation\release\finance\python\python.exe" -I -B "$installation\release\projects\PRJ-202609-002\integration\deploy\recovery.py" restore 'D:\填写备份文件完整路径.zip' 'D:\CodexRuntime\function-agents-integration\restore-new-01'
```

## 上线验收

必须在中心主机确认：安装服务正常、另一台电脑可信 HTTPS 登录、非测试命名资料的完整办理、至少一张真实票据识别核对归档、备份恢复后原件一致、中心主机重启后自动恢复。服务健康检查不代表 API Key 的余额、云端识别质量或这些业务验收已通过。
