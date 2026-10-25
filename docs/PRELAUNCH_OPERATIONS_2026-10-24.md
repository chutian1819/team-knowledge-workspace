# 上线前运维审计（2026-10-24）

## 结论

当前容量问题同时发生在 **Mac 实体盘和 Colima 虚拟数据盘**。运行环境不是 Docker Desktop；给 Docker 扩容不能凭空增加本机可用空间。最先应管理历史构建镜像、限制日志，并保留业务数据与可用回退版本。隧道现有固定域名健康，但原守护只记录故障、不主动修复“进程仍活着但公网不通”的情况；本次补上主动自愈和可配置备用切换。

本报告前半保留初审快照，末尾列出主任务最终部署与容量治理结果；不能把初审数字当作当前余量。

## 现场容量与资源证据

2026-10-24 下午只读采集：`df -h`、`colima status --json`、`colima ssh -- df -h /var/lib/docker`、`docker system df`、`docker inspect`、`docker stats --no-stream`。

| 对象 | 实测 | 判断 |
| --- | --- | --- |
| Mac Data 分区 | 228 GiB 总量，178 GiB 已用，约 20 GiB 可用，`df` 显示 91% | 空间压力真实存在，APFS 共享空间/快照等使各数字不能简单相减 |
| Colima 版本/配置 | 0.10.3，4 CPU，8 GiB RAM，60 GiB 数据盘，VZ + virtiofs | 当前 Docker context 为 `colima` |
| Docker 数据分区 | 59 GiB 可见容量，50 GiB 已用，6.2 GiB 可用，90% | 一次大构建就可能耗尽；虚拟盘配置是独立上限 |
| Docker 镜像 | 81 个，47.49 GB，Docker 标示可回收 11.67 GB | 历史 QA/回退镜像占用显著；共享层大小不能直接求和 |
| 容器可写层 | 1.318 GB，标示可回收 1.292 GB | 主要可回收部分属于停止的容器，仍须核对用途 |
| 持久卷 | 22 个，5.241 GB，21 个被引用 | 业务原件/数据库/证书/观测数据应保留，不能以清卷解决容量 |
| Build Cache | `docker system df` 显示 0 B | 不能承诺执行 builder prune 会释放大量空间 |
| 项目备份与验收产物 | `.research-backups` 约 2.0 GB；`artifacts` 约 128 MB | 不是首要空间来源；保留至少一份可恢复备份 |
| 内存 | Mac 16 GiB，Colima 8 GiB；当前 14 个容器配置上限合计 13.06 GiB | 同时索引、推理、ClickHouse 合并可能争抢内存，卡顿不能一概归因于磁盘 |

内存采样时 Colima 可用约 4.4 GiB，不属于持续满内存。Postgres 累计重启 11 次、ClickHouse 7 次、Langfuse Web 1 次；当前 `OOMKilled=false` 不能证明历史重启从未由 OOM 引起，也不能反推这些次数都是故障。

完整脱敏清单：`artifacts/research/prelaunch/storage-audit-2026-10-24.json`。其中 `unused_project_image_review_candidates` 只收录所有标签都属于 `context-workspace/`、没有任何运行或停止容器引用的镜像，排除了 `latest`、`0.1.0` 和无归属标签。以下是已经确认“不被现存容器引用”的示例，**仍须按回退保留策略筛选后再删**：

| 镜像 ID 前缀 | 标签示例 | 用途判断 |
| --- | --- | --- |
| `74ee03258253` | `context-workspace/qa-compiler:20261024` | 可重新构建的 QA 编译环境 |
| `d9d30673e9b8` | `context-workspace/model-identity-check:20261023` | 模型身份检查构建 |
| `2247bfe84770` | `app:qa-base-r3-20261024`、`app:qa-fixes-r2-20261024` | 旧 QA 构建，有多个标签，移除单个标签不一定释放层 |
| `69bddbcb24c9` | `frontend:ui-round3-before-20261021-091724` | 早期界面回退版本 |
| `5c665fe49970` | `frontend:ui-round3-before-20261021-091532` | 早期界面回退版本 |

清单是采样时快照。执行清理前需重新生成，再保护当前运行镜像及最近两次已验收可用版本；不能把 `docker system prune -a --volumes` 加入无人值守任务。

## 存储治理方案

1. **立即执行层：**先删除经确认不再需要的本项目历史构建与停止的验收容器，保留现用服务及至少两次可用回退。当前无需新增磁盘挂载，也不应随意删持久卷。清理后重新检查宿主与 VM 空间。
2. **日志限制：**本次在 `compose.research.yaml:5` 为五个业务服务统一设置 `json-file`、`10m × 3`；同时给 `compose.research.public.yaml` 和 `compose.research.chmlfrp.yaml` 的两个网关补齐同样设置。七个原有容器采样时均无轮转；观测 Compose 已有轮转。配置要在对应容器重建后才生效，不能把源码变更等同于现存容器已限额。[Docker 官方日志配置说明](https://docs.docker.com/engine/logging/configure/)
3. **释放 VM 空闲块回宿主：**已真正删掉不需要的镜像之后，可在运维窗口执行 `colima ssh -- sudo fstrim -a`。它回收已空闲块，不是删除文件或扩大容量；最终由主任务完成一次，详见文末。Colima 官方支持启动时回收或手动 trim。[Colima 官方 FAQ](https://github.com/abiosoft/colima/blob/main/docs/FAQ.md)
4. **扩盘时机：**只有宿主有足够余量后，再在维护窗口停止 Colima，将 `~/.colima/default/colima.yaml` 的 `disk` 从 60 调整到审定容量并启动。现有盘只能增大、不能直接缩小；不可在 Mac 只剩约 20 GiB 时盲目改成 150/200 GiB。[Colima 官方 FAQ](https://github.com/abiosoft/colima/blob/main/docs/FAQ.md)
5. **长期利用本机：**大体积原件、备份、模型权重可以迁往容量足够且长期在线的外接 SSD；数据库/ClickHouse 优先保留在 Linux 原生卷中。切换存储前必须停写、备份、复制校验、试恢复，保留原卷直至验收。单纯把 Docker 卷改成同一块已接近满载的 Mac 目录不会创造空间，还可能引入文件共享性能与权限差异。
6. **保留策略建议：**构建镜像只保留当前版本和最近两次验收版本；验收文件按批次清理；日志滚动；备份保留 7 次日备份 + 4 次周备份并至少一份离机；Langfuse 原始追踪先制定 30 天业务保留规则，再使用产品支持的保留/删除机制。不要直接删除 ClickHouse 数据目录或 MinIO 对象。
7. **资源隔离：**若高峰仍卡顿，优先限制后台索引并发、给业务查询保留 CPU/内存，必要时把 Langfuse 迁到另一台设备/云服务。两套嵌入队列已共享模型卷，避免再复制一份权重。负载验收要同时观察磁盘、内存、CPU、数据库连接，不只观察硬盘剩余量。

## 隧道现状与自愈实现

现用固定入口：`https://team-aiorigin.owo.lat`。本地 `frpc.toml` 与已保存的面板配置均只包含中国香港节点 `vip.xg.frp.one` 上的 `research_platform_https` / `research_platform_http`，分别转发到本机 8092 / 8093。

主审计在服务商面板只读核对：平台 HTTPS #365528 / HTTP #365529 在线；其他条目是 SSH、Ollama、Ragflow、clawdbot、PPT_workflow 等不同用途，不能挪作平台备用。因此**当前没有已配置且验证可用的平台备用节点**。已保存旧 API token 的只读 `/tunnel` 查询返回 401，不会作为创建或修改资源的凭据继续尝试。

原脚本仅每 30 秒做健康请求、更新 `status.json`；只有 Frpc 退出时 launchd 才重启。进程存活但服务中断时，状态会长期停留在 reconnecting。

本次 `scripts/research-chmlfrp-tunnel.py` 改为：

- 每轮验证本机 `http://127.0.0.1:8091/api/v1/auth/config`，随后验证公网相同路径；要求 HTTP 200 且邀请注册限制仍开启。2026-10-24 两端现场均返回 `invite_register`。
- 默认 15 秒间隔、单次请求 5 秒超时、连续 3 次失败才采取动作；一般约 45–75 秒开始自愈，避免瞬时抖动反复重启。退出的子进程不等三次失败，但仍遵守启动宽限和恢复间隔。
- 本机接口正常、公网异常时先重启当前 Frpc；修复仍失败才轮换已验证的备用配置。默认 60 秒恢复间隔，连续失败指数退避，最多 300 秒；恢复稳定 5 分钟后重置退避。
- 本机应用/网关也不可用时记录 `backend_unavailable`，不误把业务停机当作节点问题。此守护不负责自动重启数据库或购买/创建服务商资源。
- 单实例锁；捕获停止信号，等待子进程退出，必要时强制回收；由 launchd 保持守护存活；`caffeinate` 绑定守护父进程，替换 Frpc 时不中断防空闲睡眠。
- `frpc.log`、`watchdog.log` 各 5 MiB × 3 滚动；启动前检查并截断超过 5 MiB 的 launch 日志，避免坏配置的重启日志无限增长。运行目录 0700，私密配置/状态/日志默认 0600，不在状态或报告中输出 Token。
- 原子写入状态，包括当前配置、备用数量、连续失败次数、恢复次数、下次恢复间隔、本机剩余空间，可供后续告警读取。

探针覆盖 DNS/TLS/公网中转/Caddy/Nginx/应用 HTTP 路径和注册配置，**不代表数据库、检索或模型推理成功**。Mac 关机、合盖睡眠、退出登录、本机断网时，运行在同一台 Mac 的守护也无法消除这类单点故障。

### 安装和日常操作

先备份原运行目录及 LaunchAgent（其中有私密配置，备份目录也须 0700），在仓库根目录执行：

```bash
python3 scripts/research-chmlfrp-tunnel.py check
python3 scripts/research-chmlfrp-tunnel.py restart
python3 scripts/research-chmlfrp-tunnel.py status
```

`restart` 只更新本项目隧道守护和 Frpc，不重启 Docker/数据库/模型。运行目录仍为 `~/Library/Application Support/ResearchChmlFrp/`，标签仍为 `local.research.chmlfrp`。关闭使用原有 `stop` 命令或“停止公网试用.command”。恢复旧版时停掉新守护，把已备份的运行目录及 plist 放回，再 bootstrap 原 LaunchAgent。

### 固定地址自动切换的剩余条件

代码支持 `.research-private/chmlfrp/watchdog.json`，示例见 `deploy/research-operations/watchdog.example.json`。单节点无需额外文件。

备用示例为 `deploy/research-operations/watchdog-standby.example.json`。它**不是现成可用的备用隧道**；使用前必须准备第二份平台专用 `frpc-standby.toml`，逐节点验证固定域名仍然能访问相同平台，再声明 `same_public_url_verified=true`。仅改变 Frpc 的 `serverAddr` 不会同步改变用户浏览器连接的 DNS 目的地。[ChmlFrp 官方 CNAME 教程](https://docs.chmlfrp.net/docs/dns/cname)

若域名仍直接 CNAME 到单一香港节点，跨节点切换还需要可控 DNS/API 或一个稳定的负载均衡入口；DNS TTL 与客户端缓存意味着不能承诺即时无缝。当前守护不擅自修改 DNS，也不悄悄换成另一条网址。若要达到无人值守正式运营级别，还需准备不同节点/不同提供商的备用入口以及从另一台设备发起的外部探测。

## 定期容量检查与告警接入

新增 `scripts/research-storage-audit.py`：一次只读检查，输出宿主/VM 容量、Docker 占用、项目日志轮转情况和历史镜像候选；不删数据。

新增 `scripts/research-operations-monitor.py`：macOS 登录会话 LaunchAgent，每 15 分钟收集上述信息，并检查隧道状态是否超过 2 分钟没更新。安装命令：

```bash
python3 scripts/research-operations-monitor.py install
python3 scripts/research-operations-monitor.py status
```

- 定时标签：`local.research.operations`；`StartInterval=900`，低优先级后台 I/O，不使用需要 root 的系统守护。
- 状态：`~/Library/Application Support/ResearchOperations/status.json`，适合 Codex 定时任务读取；包含 `warnings`、`errors`、`checked_at`、`docker_disk`、`tunnel`。
- 只在告警集合改变时写 `events.jsonl`，保留当前/上一份约 1 MiB 文件；launch 日志在检查启动时限制为 1 MiB。状态文件原子替换且为 0600。
- 宿主余量不足 20 GiB 或占用 ≥85%、Docker 数据盘占用 ≥80%、未轮转日志、隧道异常/状态陈旧均会出现在告警中。
- 本服务只生成本机结果。若希望无人值守时收到消息，需要外部/Codex 告警层读取状态并只在新增、恶化、恢复或需要操作时通知；不要把小时级 Codex 任务当作秒级隧道自愈器。

## 验证结果与范围

- `python3 -m unittest discover -s scripts -p 'test_research_chmlfrp_tunnel.py' -v`：13 项通过。包括瞬时失败、防抖、死进程恢复、后端故障不误切、备用轮换、冷却上限、路径与配置校验；另启动真实隔离子进程，模拟三次公网故障，验证替换及退出回收。没有干扰真实隧道。
- `python3 -m unittest discover -s scripts -p 'test_research_storage_audit.py' -v`：2 项通过，保证候选排除被容器引用、当前别名、他项目、多归属和未知镜像。
- `python3 -m unittest discover -s scripts -p 'test_research_operations_monitor.py' -v`：3 项通过，覆盖陈旧状态、异常返回、原子私密 JSON、告警去重和 LaunchAgent 配置。
- 三份脚本 `py_compile` 通过；官方 Frpc `verify` 通过；Compose 合并解析确认七个业务/网关服务的日志选项均为 `10m × 3`，解析过程未输出凭据。
- 已实际生成容量清单，已验证本机/公网探针。没有真实断网/断电演练，没有备用节点跨区切换演练，没有宣称磁盘空间已经释放，也没有把静态内存限额当作负载测试结论。

## 补充核查：仅使用 ChmlFrp 的同域名切换可行性

用户明确只使用 ChmlFrp 面板，没有其他域名或外部入口。2026-10-24 的进一步只读核查说明：**无需因此购买新域名；ChmlFrp 提供了修改现有免费子域名目标的接口，但尚未完成可靠自动故障转移所需的全部验证。**

### 已确认的官方能力

- 官方 `POST /update_free_subdomain` 接受 `domain`、`record`、`target`、`ttl` 等字段，说明允许修改目标和 TTL。因此可以保留 `team-aiorigin.owo.lat`，在条件满足时把其 CNAME 目标从当前节点改为备用节点。[官方域名更新 API](https://docs.chmlfrp.net/API/v2/Domain_name_operations/update_free_subdomain)
- 官方公开 `/list_available_domains` 现场仍返回 `owo.lat`；没有发现该主域名已退出服务或迁移的证据。实际 DNS 查询返回 `team-aiorigin.owo.lat CNAME vip.xg.frp.one`，TTL 约 600 秒。面板卡片 TTL 文本空白不能用于推断没有 TTL。
- 官方面板 v3 源码中，免费域名卡片整体包在点击触发的下拉菜单里，点击卡片可出现“修改解析”；不存在独立可见按钮不等于不支持编辑。编辑表单的 TTL 下拉包含 1 分钟，实际 API 是否接受当前账户该值仍需写入后读回验证，本轮没有修改。[官方面板域名接口](https://github.com/TechCat-Team/ChmlFrp-Panel-v3/blob/9a0d1f8d7510522769f22e36079f2f1266be7c6a/src/api/v2/domain/domain.ts)、[官方面板 TTL 与传播提示](https://github.com/TechCat-Team/ChmlFrp-Panel-v3/blob/9a0d1f8d7510522769f22e36079f2f1266be7c6a/src/pages/Expand/DomainName/constants.ts)
- 官方节点列表现场将主节点 #9 中国香港标记为支持 Web，但备注负载较大；候选 #119 中国香港-2、#120 美国洛杉矶-3 均支持 Web，采样时在线，近 7 日上报在线率均为 100%。这只属于服务商报告和瞬时状态，不是本机到各节点的真实延迟/丢包或网页验收结果。#127 香港-plus 某日上报在线率约 1.0204%，且备注未来会替换，不作为优先备用。[官方节点列表 API](https://docs.chmlfrp.net/API/v2/Node_operations/node.html)

### 最小实现机制（待验证，尚未执行）

1. 在同一 ChmlFrp 账户预先准备第二节点的 HTTP/HTTPS 平台隧道，绑定现有 `team-aiorigin.owo.lat`，继续转发本机 8093/8092；不要再创建同名 DNS 记录。必须先确认服务端允许同一账户在不同节点同时绑定同一域名，官方文档没有给出足够明确的保证。
2. 同时维持主、备用 Frpc；使用固定域名的 Host/SNI 和正常 TLS 校验，分别直连各节点验证完整平台路径。这能在改变用户 DNS 前确认备用可接管。
3. 连续探测证明主节点故障、本机正常、备用正常后，控制器才调用免费域名更新 API 改目标，随后读回记录并复测公网；控制器保留前值、失败回滚和足够长的冷却时间。
4. DNS 切换期间两个客户端保持在线，避免仍缓存旧目标的用户被主动断开。只对新连接逐步恢复，既有 SSE/下载连接可能中断；不可承诺零停机或所有客户端在 TTL 内刷新。

仅切换当前守护的 Frpc `profiles` **不等于**已经实现 DNS 切换；当前源码不会修改域名。也没有找到 ChmlFrp 面板提供原生自动主备开关或专门的故障转移 API。

### 仍未核实的限制

- 同域名跨节点两对 HTTP/HTTPS 隧道的并存是否被服务端接受，需要实际预备验证或服务商确认；若不支持，以上并行备用机制不能直接成立。
- 官方旧文档仍描述账户 `token` 参数，而新版面板使用 Bearer 登录态及刷新流程；保存的旧 Token 只读调用曾返回 401。无人值守控制器需要有效、可持续的认证方式，不能依赖一次浏览器登录恰好尚未过期，也不能把旧文档的参数当作当前 API 已验收。
- 官方旧 `update_tunnel` 文档写明暂不支持 HTTP/HTTPS，新版面板接口却包含相应字段，存在文档与前端实现差异。因此不把“故障时自动修改原隧道节点”作为已经证实的方案。[官方隧道修改 API](https://docs.chmlfrp.net/API/v2/Tunnel_operations/update_tunnel.html)
- 免费域名是服务商控制的子域名；DNS 与中转、控制 API 同属 ChmlFrp，共同故障时不存在跨服务商独立性。只使用该平台能减少节点故障造成的停机，不能消除整个平台或本机的单点故障。

以上核查没有创建或删除资源、没有修改域名/TTL/隧道、没有导出或写入账户凭据。当前已启用的 15 秒自愈守护、15 分钟本机检查与小时级 Codex 巡检继续有效；跨节点 DNS 自动切换需另行实现并验收。

### 管理认证最终核对与本轮状态

在用户当前面板合法显示的账户 Token 下，重新只读验证了官方文档的 GET `/tunnel`、GET `/get_user_free_subdomains`、POST JSON `/get_user_free_subdomains`，以及当前面板使用的 Bearer 头读取 `/tunnel`；四次均返回业务码 401、`无效的登录状态`。因此不能再简单归因于先前保存的旧 Token 过期。脱敏结果见 `artifacts/research/prelaunch/chmlfrp-management-auth-check.json`。

已审查的官方 v2 认证文档只有账户登录、用户信息、令牌重置等入口；当前面板公开源码通过 `/sso/authorize`、`/sso/refresh` 维护登录态。**在这些公开资料中没有找到经确认可用的长期机器管理凭据或 Frpc 账户 Token 兑换管理 Token 的接口**，这不等于断言服务商内部不存在此能力。需要服务商给出当前支持的自动化认证方式才能继续验证。没有调用令牌重置、没有尝试账户密码登录，也没有从浏览器隐藏状态取凭据。[官方登录文档](https://docs.chmlfrp.net/API/v2/User_Actions/login.html)、[官方面板认证实现](https://github.com/TechCat-Team/ChmlFrp-Panel-v3/blob/9a0d1f8d7510522769f22e36079f2f1266be7c6a/src/api/v2/axios/axiosInstance.ts)

本轮最终不创建尚不能运维的备用隧道、不启用依赖浏览器登录态的无人值守 DNS 修改。守护状态新增 `dns_failover_configured=false` 与 `dns_failover_blocked_reason`，CLI 也明确显示跨节点 DNS 自动切换未启用，避免把 Frpc 自愈或配置轮换误认为完整切换。该小版本重新部署只需 `python3 scripts/research-chmlfrp-tunnel.py restart`；15 分钟监控不需重装，会读取新状态字段。新增状态契约测试后隧道测试总数为 **14 项通过**，其他 5 项容量/监控测试不变。

## 最终部署与容量治理结果

主任务在2026-10-24完成以下操作并复核：

- 守护已重新安装运行最新源码，`status.json`为`connected`，本地网关与公网HTTPS验证通过；`dns_failover_configured=false`。每15分钟LaunchAgent和每小时Codex巡检均已启用。
- 七个业务/网关容器已实际重建，`docker inspect`确认日志均为`json-file`、`max-size=10m`、`max-file=3`。带健康检查的app/Postgres/docreader为healthy，其他四个容器为running。环境变量与数据挂载保持一致。
- 应用从固定上游运行镜像打包，`docker image ls`显示2.77GB，上一运行镜像为5.51GB。保留当前、上线前以及更早可用回退；不再逐版叠加旧二进制层。镜像inspect与image-ls在当前containerd存储下口径不同，比较采用相同的image-ls口径。
- 精确核对26个历史镜像，逐项复查没有运行/停止容器的直接或ancestor引用后，以不带force的image rm删除；未运行全局prune，未删除容器、持久卷或其他项目镜像。随后执行一次`colima ssh -- sudo fstrim -a`归还空闲块。
- 发布后清理前Docker数据盘约93%已用、可用4.4GiB；清理后约84%已用、可用9.3GiB。宿主Mac可用约28.5GiB；fstrim也可能回收更早已空闲的块，不能将宿主增量全归因于本轮镜像删除。
- 最终Docker显示57个镜像约43.95GB，Build Cache约2.296GB（约944MB独占）；缓存未清。持久卷22个约5.34GB，仍完整保留。容量告警仍有效，长期保留策略仍需落实。

证据：`artifacts/research/prelaunch-20261024/release-after.json`、`storage-candidates-reviewed.json`、`storage-cleanup-result.json`、`storage-after.json`。删除前候选清单保留原始只读时间和决定，不改写成删除后状态；最终动作以cleanup结果为准。
