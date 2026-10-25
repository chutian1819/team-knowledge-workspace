# 上线前后端与 WeKnora v0.8.3 对照审计

审计日期：2026-10-24（北京时间）。基线为本地 `v0.8.3`，指向 `3e22822`；审计对象包含当前已提交和未提交改动，以及运行容器的只读快照。没有把旧验收报告当成本次实测，也没有为验收新增线上测试资料。

## 判断

当前实现是“原生 WeKnora + 研究写作工作流”，没有发现两套 Langfuse/OTel SDK 互相覆盖全局 provider 的架构冲突。原生知识库、检索、模型、权限、队列、Wiki 存储仍是主干；研究稿、写作经验和分享包是业务扩展，Langfuse 只观察这些业务，不负责保存业务状态或训练模型。

本轮发现并修复四项可定位问题：采集任务缺少 HTTP→队列追踪关联、SQLite 迁移回归仍停留在旧版本，以及清理复核中实测的“已删除团队成员仍可读取”和“批量文档接口仍返回已删除库的子记录”。另有几项应在上线运营中明确的差异：来源核验会推迟答案首字；研究语义建稿没有调用所有原生检索阶段；研究稿与自动 Wiki 有意隔离；多个原生扩展能力没有配置实例。

## 与上游的关键差异

| 修改 | 现有逻辑与原生功能关系 | 证据 |
| --- | --- | --- |
| 资料采集、书签导入、原件版本 | 通过原生 KnowledgeService 解析、分块、入库；额外保存原件/网页/图片的不可变版本。替换原件前先归档，失败不删除现有原件。会增加实际磁盘占用。 | `internal/application/service/research_capture.go`、`research_capture_sources.go:28`、`knowledge_process.go:4089` |
| 人工研究稿与审阅 | 存储在原生 WikiPage/WikiRevision，另加提案、来源快照、人工接受和写作事件。每次读取/生成/接受重新校验来源权限、版本及接收范围。 | `research_draft.go:89`、`research_source_access.go`、`research_writing_events.go` |
| 自动 Wiki 与研究稿 | `ResearchOnly` 库主动令 `IsWikiEnabled()` 返回 false；通用 Wiki 创建/编辑/删除也拒绝修改研究稿。这是避免自动整理覆盖人工稿件的保护，不是 Wiki 故障。 | `internal/types/knowledgebase.go:871`、`internal/application/service/research_draft_guard.go:14`、`wiki_page.go:79` |
| 写作经验与分享包 | 候选→人工确认→显式选用；自动提炼从实际保存事件触发。分享包是经过审阅、独立复制的经验，不携带原稿授权。它与原生个人长期记忆是不同功能。 | `research_writing.go`、`research_writing_learning.go:112`、`research_writing_package.go` |
| 普通知识问答 | 在原生混合检索基础上，增加最多六个子问题、覆盖保留、严格来源核验、截断续写、写作经验提示。明确选中文档时权限交集收窄，不扩大检索范围。 | `chat_pipeline/retrieval_plan.go:12`、`rerank.go:190`、`chat_completion_stream.go:145` |
| 研究语义建稿 | 调用原生 HybridSearch，但显式 `DisableKeywordsMatch=true`，只接收向量命中，最多八段；不使用普通知识问答的 query rewrite、BM25/rerank 全链。没有命中时不伪装成语义检索成功。 | `research_retrieval.go:18`、`research_retrieval.go:114`、`research_retrieval.go:163` |
| 图片仅归档 | 主动跳过 OCR、描述、摘要、图谱及向量；返回 archived，不能作为已识别文字用于写作。配置 VLM 后需要重新解析。 | `knowledge_process_config.go:114`、`knowledge_image_archive.go:14` |
| 模型身份 | 在模型工厂外层加入当前路由的模型/供应商身份提示；不带 API 密钥。所有内部改写、提炼、最终生成都会经过该包装器。 | `internal/models/chat/chat.go:144`、`identity_wrapper.go:34` |
| 并发与模型隔离 | Ollama 后台 embedding 可指向单独 runner；远程模型不经过这一 Ollama 分流。数据库连接池、后台模型并发和各队列并发分别受限。 | `internal/models/utils/ollama/ollama.go:95`、`internal/container/database_pool.go`、`internal/router/task.go` |

表中省略目录的服务文件均位于 `internal/application/service/`。

## Langfuse：已工作的部分、缺口及本次修复

1. **没有第二个竞争的全局 provider。** v0.8.3 原生已有独立 `sdktrace.TracerProvider`；当前 `internal/tracing/langfuse/manager.go:88` 继续使用自己的 provider/propagator，不调用 `otel.SetTracerProvider` 或 `otel.SetTextMapPropagator`。模型包装器、HTTP middleware 与 Asynq middleware 共用同一个 Manager。
2. **传输与 v4 数据格式已接好。** `exporter.go:22` 用 OTLP/HTTP `/api/public/otel/v1/traces`，Basic Auth 和 ingestion version 4；`tracer.go:101` 给根 observation 设置 input/output，`observation_context.go` 传播身份与 metadata，完整 span 结束后导出一次。`x-langfuse-sdk-name=python` 是既有兼容标记，实际客户端仍是 Go OTel SDK，并没有额外运行一套 Python 追踪器。官方规则见 [Langfuse v4 自定义接入迁移](https://langfuse.com/integrations/native/opentelemetry/migration-to-v4)。
3. **不会因等待 Langfuse 成功才提交文稿。** `delivery.go:97` 非阻塞接纳、有界内存队列，导出失败会记录 unconfirmed/dropped 指标。进程崩溃或长时间中断仍可能丢遥测；这不等于业务数据库丢稿，也不能把 OTLP accepted 当成永久落盘证明。
4. **运行快照：** 15:51 的 app 为 `LANGFUSE_ENABLED=true`；累计 admitted/OTLP accepted 均 1021、pending/in-flight/dropped/unconfirmed/failed 均 0。真实只读 observations API 探测为 `api_ready`、读取到 observation；此次没有重新制造完整写作闭环，不能宣称对新补丁完成了线上端到端验收。证据为 `artifacts/prelaunch/backend/runtime-inventory.json`、`langfuse-read-probe.json`。
5. **本次已补齐采集断链（P2）。** 原先 `research:capture` 的初次排队、幂等重试和手工重试只携带 id/tenant_id，HTTP 采集路由也未被 middleware 选中；模型可能有独立 trace，但无法从导入请求追溯到后台处理。本次在 `research_capture.go:28` 增加兼容旧 JSON 的 TracingContext；`middleware.go` 纳入导入、共享、重试、替换原件和分享包发布/撤回路由，排除轮询和预览；`asynq.go` 对所有 research 任务采用安全错误描述。回归通过真实本地 OTLP 接收器验证 HTTP→worker→模型父子关系、用户身份、关闭时旧 payload 不变、错误不泄露原始查询或供应商错误。
6. **仍未覆盖的用途：** 文稿/资料 ZIP 导出不是 LLM 工作流，HTTP 导出端点仍有意排除、任务没有 HTTP parent；需要全链业务运维追踪时可另补。当前集成没有把 Langfuse Prompt Management、Datasets、Scores/Evals 接入平台业务；它们不是开启 `LANGFUSE_ENABLED` 后自动生效的功能。

当前 ClickHouse 快照 healthy，但累计重启 7 次、当前 OOMKilled=false；应结合存储审计处理，不能单凭重启次数推断每次原因。Langfuse 与业务虽然逻辑解耦，仍共享同一主机 CPU、内存和 Docker 虚拟磁盘，会竞争资源。

## 需要明确的上线风险和产品取舍

| 级别 | 发现 | 建议 |
| --- | --- | --- |
| P1 运维边界 | 本机 8090 的 `/api/v1/auth/config` 返回 `self_serve`、密码复杂度 false。当前公网 gateway 禁止 register/auto-setup 并把前端注册模式改成邀请注册，因此公网安全边界依赖 gateway。 | 任何备用隧道必须继续转到同一 public-gateway/TLS 入口；不能直接切到 8090。后续把服务端注册模式统一为邀请制，避免只靠代理层与字符串改写。审计未擅自变更账号策略。 |
| P1 可靠性前置 | 业务和观测数据库均落同一台 Mac/Docker；关机、休眠、磁盘耗尽不能仅靠更换隧道解决。 | 以宿主机与 Docker 双层容量监测、备份恢复、隧道公网健康检查共同覆盖。 |
| P2 交互性能 | 有来源证据的普通知识问答会缓存首轮答案，再高推理强度做第二次核验后一次发布；首字延迟显著高于上游实时流。复合问题还可增加最多六次向量查询及六次 rerank；截断可再续写两轮。 | 在运维指标中拆开检索耗时、模型首轮、核验、队列等待；后续开发“快速/严格核验”档位及阶段反馈。不能将所有等待归因磁盘，也不应上线前直接移除质量保护。 |
| P2 检索能力差异 | 研究语义建稿固定向量模式与八段预算，关键词精确匹配、跨文档对比、rerank 在此入口不发挥作用。 | 可开发显式可选的混合检索/多问题规划，继续冻结证据快照与引用白名单；不能直接套用会随时变化的普通问答结果。 |
| P2 存储增长 | 归档保存独立原件、图片和 Markdown；原件去重按版本内容 hash，不代表整个文件库全局去重。研究导出记录/文件没有定期过期回收。 | 后续增加保留期限、过期导出清理、原件版本策略和存储统计；保留仍被稿件/版本引用的文件。 |
| P2 已修复 | SQLite 新迁移为 41，回归仍期待 40，三个迁移测试失败，且未断言经验包 schema。 | 已改为 41，并校验 research_writing_packages 与 rules.package_id；新建/旧库升级回归通过。线上 PostgreSQL 当前 version=127、dirty=false。 |

代理边界证据：`deploy/research-public/nginx.conf:22`；服务端权威注册策略：`internal/handler/auth.go:184`；第二轮核验：`chat_pipeline/chat_completion_stream.go:145`、`:286`、`answer_grounding.go:50`。

## 保留但未使用/未启用的能力

以下是代码、配置及数据库的组合清单；“路由保留”不等于已经配置好或已经完成该能力的真实验收。15:51 在本轮清理后的数据库快照只剩一个普通资料库。

| 能力 | 当前状态与原因 | 可扩展开发 |
| --- | --- | --- |
| 自动 Wiki | 初审时唯一库未开启；后续已按用户确认在同库启用，并完成一篇资料的只读协同验收，详见 [实施记录](RAG_WIKI_COEXISTENCE_2026-10-24.md)。研究专用库仍主动屏蔽自动 Wiki。 | 在保持原文索引、来源范围与新鲜度校验的前提下逐步扩展覆盖；不覆盖人工研究稿。 |
| 知识图谱 | `NEO4J_ENABLE=false`，研究 Compose 没有 Neo4j；唯一库 graph_enabled=false。 | 引入实体/关系治理后再部署图数据库，按业务需要启用。 |
| FAQ | FAQ API 保留，当前 FAQ 库为 0。 | 团队制度/标准问答、问法归并、优先命中。 |
| 数据源同步 | data_sources=0；原生数据源 API/定时同步保留。 | 飞书、Seafile 等资料源增量同步，结合冲突与删除策略。 |
| IM、嵌入式聊天 | im_channels=0、embed_channels=0。 | 企业聊天机器人、网站嵌入助手；各自配置身份与知识授权。 |
| MCP 客户端/服务器 | mcp_services=0、mcp_endpoints=0；相关 API 保留。 | 调用内部工具，或对外提供带作用域的知识检索 MCP。 |
| 沙箱与技能 | Docker backend 明确关闭、sandbox_configs=0；远程沙箱配置入口是否可见取决于 capability/角色。 | 配置受控远程沙箱后使用代码执行、文件处理及 Skills；不是打开工具箱就可运行。 |
| 原生个人长期记忆 | memory_items=0，API 与设置保留。 | 用户偏好与跨会话记忆；与“从改稿提炼写作经验”分别呈现和授权。 |
| ASR 音频转写 | 未发现 active ASR 模型配置，当前资料库未配置 ASR。 | 接入转写模型，补充音频来源和时间定位引用。 |
| 其他向量/对象存储 | 当前 RETRIEVE_DRIVER=postgres、STORAGE_TYPE/ALLOW_LIST=local；其他 provider 代码保留。 | 需要扩容时选择外部对象存储/向量库，先验证迁移、备份和访问授权。 |
| 内置评测 | Evaluation API 保留；研究首页没有直接提供完整评测工作台。 | 用保留示例库建立检索召回/引用准确率/答案质量基准，运行到隔离测试租户。 |
| Web Search/浏览器 | 原生配置和路由保留；主研究建稿要求已归档资料，网络搜索不是自动加入的证据。 | 显式“搜索→归档→检索→引用”工作流，保留来源与时间。 |
| SDK/CLI/小程序/扩展 | 原仓库客户端目录仍保留，主平台没有同时部署全部客户端。 | 为移动采集、浏览器保存、自动化接入选择具体入口；每个入口单独验收权限和 API 兼容。 |
| Langfuse 评测/提示管理 | 当前只接入 observation 遥测。 | 关联 Prompt 版本、人工反馈 Score、回归 Dataset；需要新增业务映射。 |

后端入口总览：`internal/router/router.go:305`–`:337`；能力探测按“路由是否注册”生成，见 `internal/router/deployment_capabilities.go:8`，并不对某个租户的凭据、远端连通或实际实例数量作背书。

## 单一保留资料库的 Workflow 边界

保留的 `5f053b86-ee3e-54b0-bcc8-e389cf8080af` 为普通文档库：向量和关键词均开启，配置了 Embedding、summary、VLM，`wiki_config=null`。可用于说明资料采集/解析、检索问答、来源引用。研究写作 API 需要独立 `research_only` 库，不能将该库简单改标记后仍期待出现在资料列表：`frontend/src/views/research/workspaceNavigation.ts:19` 会排除 research_only 库。

因此本次不创建第二个示例库或写作案例。实际用户首次新建研究稿时，产品按现有设计创建独立写作库；这是正式使用数据，不是自动恢复测试案例。打开研究首页本身只读 `getInbox()`；只有显式点击“开始添加资料”才调用 `ensureInbox()`（`ResearchWorkspace.vue:117`、`:184`）。

## 本次验证记录与限制

- 初轮核心包：Langfuse、chat、container、chat_pipeline 通过；SQLite 三项旧版本断言失败，修复后 embedding/database 两包均通过。
- embedding 首轮另有一个测试因本机 DNS 将 `weknora.weixin.qq.com` 解析为 `198.18/15` fake-IP，提前触发 SSRF 拦截；仅测试进程设置 `SSRF_WHITELIST=weknora.weixin.qq.com` 后通过，没有更改线上 SSRF。
- 业务筛选回归：repository、handler、handler/session、router、access 通过。宽泛 `Share` 正则额外命中一个原生沙箱测试，其 `api.e2b.app` 同样遇到 fake-IP SSRF；收窄为此次 Research/Writing/Download/IndexRebuild 范围后 service 通过。没有把这个环境相关失败改写成全仓所有测试通过。
- 新采集追踪及现有 Research/Asynq/InjectTracing 回归：Langfuse、service 两包通过。本地 HTTP→队列→OTLP 断言只使用隔离模型和数据库。
- 已保存日志：`artifacts/prelaunch/backend/core-tests.log`、`core-tests-rerun.log`、`business-tests.log`、`business-tests-rerun.log`、`capture-tracing-tests.log`。
- 未对线上资料重新入库、重建索引、调用付费模型或制造新分享包。没有执行全仓所有集成测试；依赖专用测试 PostgreSQL 的用例仍不能等同于生产迁移验收。
- 本文记录源码补丁及审计时的运行态；补丁是否进入运行镜像，以主任务最终构建/部署记录为准。

## 清理后的独立权限复核

主任务在用户明确“只保留一个资料库”的范围下，先备份、归档父记录，再清理父项已经删除的成员、分享和收件箱绑定。本节没有把 `remaining_fixture_counts=0` 等同于“所有历史子记录都已物理删除”。原件和历史内容仍保留用于恢复；以下确认的是它们是否继续通过产品接口可见。

| 级别 | 实测与原因 | 修复和验证 |
| --- | --- | --- |
| P1 已修复并部署验收 | 第一轮软删除组织后，旧 `/organizations/:id/members` 返回 200、total=2。`internal/handler/organization.go:392` 只检查成员关系；成员表没有随组织软删除，因而仍授权旧团队成员。 | `internal/application/repository/organization.go:195` 为单条成员授权、列表、批量权限映射、计数统一加活跃组织子查询。即使孤儿成员仍存在也不再授权。回归覆盖已软删除、物理缺失、正常组织和错误租户。主任务先备份清理 35 条成员、41 条分享后，旧接口为 403；新版本部署后再次实测 403。 |
| P1 已修复并部署验收 | 同一个旧文档，单条 `/knowledge/:id` 为 404，`/knowledge/batch?ids=...` 却返回 200、1 条。无 kb_id 的批量分支检查了子记录/分享权限，但没有核对真实父库仍存活。 | `internal/handler/knowledge.go:2184` 返回前一次批量查询真实父库，剔除已删除、缺失或父子租户不一致的文档。回归用真实 SQLite 软删除覆盖本人及共享 Agent 路径；旧代码先失败，修复后通过。部署后同一旧 ID 的批量接口为 200 且 data 为空，单条仍为 404。批量下载已有 `resolveHandlerKBDownload` 真实父库检查；新增测试确认父库缺失时 404 且不打开任何文件。 |
| P2 已由主任务清理 | 有 1 条 `research_inboxes` 绑定指向已删库。`research_capture.go:71` 的读取和创建均依赖绑定，残留会使对应用户无法正常读/新建收件箱。 | 仅删除已删库的绑定；最后只读确认孤儿绑定 0、指向保留库的绑定 1。没有因验收重新创建资料库。 |

本轮直接请求还确认：旧研究稿、旧写作经验、旧单文档和旧会话均 404；总写作经验库返回空；旧团队分享列表为空。原始证据在 `artifacts/research/prelaunch-20261024/cleanup-independent-review.json`、`cleanup-access-recheck.json`，这些是部署前快照，后者保留批量读取漏洞的 200 证据。新版本部署验收单独保存在 `postdeploy-access-checks.json`：旧文档 404、批量文档 200/0 条、旧成员 403、写作经验库 200/0 条，四项均通过。

关联清理按父级精确选择：组织的 `organization_tenant_members` / `organization_join_requests` / 历史 `organization_members_pre_plan3`；KB 或组织的 `kb_shares`；Agent 或组织的 `agent_shares`；已删库的 `research_inboxes` / `user_kb_pins`；按资源类型关联的收藏，以及已删 Agent 的 `tenant_disabled_shared_agents`。后面几类在快照中为 0。`tenant_members`、`tenant_invitations` 是工作空间账号关系，不应当作团队测试数据删除。

文稿、版本、经验、导出、消息等历史子记录仍在备份保留范围，数量见 `cleanup-dependency-inventory.json`。资源绑定同时包含保留资料的 95 个资源和已删库的 152 个资源，不宜整表清理或触发文件回收；当前 `resource_access_grants` 总数和有效数均为 0，没有这一路临时下载令牌残留。`task_pending_ops=0`。唯一历史 `research:capture` dead-letter 已通过验收脚本与本地状态核对，确属 example.com 合成书签任务，原任务及原收件箱均不存在；已按精确任务 ID、租户和 payload 备份后删除，未按租户扩大删除。清理及逐行恢复回滚验证见 `cleanup-dead-letter-result.json`、`cleanup-dead-letter-provenance.json`、`cleanup-dead-letter-restore-check.json`。

组织修复的 repository/service/handler/access 筛选回归通过；随后 repository/access 全包通过。handler 全包第一次仅原有 `TestPutTenantParserConfigAdminPreservesRedactedSecrets` 失败：本机 `example.com` 实际解析为 `198.18.0.239`，其合法端点测试被 SSRF 提前阻挡。只在测试进程加 `SSRF_WHITELIST=example.com` 后 handler 全包通过，没有放宽运行配置。日志：`artifacts/prelaunch/backend/organization-parent-red-test.log`、`organization-parent-tests.log`、`knowledge-parent-red-test.log`、`parent-guards-tests.log`、`parent-guards-handler-rerun.log`。

## 部署后文件与模型指纹差异的精确核对

部署后的原始指纹出现文件数 241→239、models 表摘要变化，因此不能直接宣称原始摘要完全不变。本轮只读核对找到了以下原因，没有盲目恢复文件或改模型记录。

**两份文件是已经过期的合成会话附件。** 它们来自已归档测试会话 `e3ab7639-31c1-4455-8c57-2fa35c73a66d` 的 `synthetic-colors.png`：一份临时原附件、一份提取图片，各 1,556 字节。`temporary_documents` 的到期时间为 2026-10-23；资源记录显示本地时间 10 月 24 日 15:55:12 删除，早于新 app 16:03:22 启动。常规清理逻辑每十分钟回收过期且不再被有效会话引用的附件，见 `internal/container/container.go:1988`、`internal/application/service/temporary_document.go:269`、`internal/application/repository/temporary_document.go:80`。文件虽然存放在 `exports/` 下，其归属是会话附件，并非研究稿导出或保留知识库原件。

从既有文件备份读取这两份文件的路径和 SHA-256，加入当前 239 份清单后重算得到 241 份的摘要 `22beb71844bcbf786cf3a79ac81a619adf1de7618d3c395cc148dc48ca49cb1a`，与 `before-cleanup.json` **完全相等**。这证明除这两份过期合成附件外，其余上线前文件路径及内容全部保留。具体路径、hash、时间和重建验证见 `artifacts/research/prelaunch-20261024/postdeploy-file-diff.json`；没有向运行文件库写回任何文件。

**模型实际配置和凭据没有变化。** 从清理前 `database.dump` 仅提取 models 数据到内存，与现有 9 条模型逐字段比较，没有模型增删；只有 4 条 `managed_by=yaml` 的内置模型改变了 `updated_at` 及 `parameters.api_key` 的存储密文。启动日志明确记录 4 次 upsert、0 次 prune；`internal/types/builtin_models_config.go:171` 每次启动执行 upsert，`internal/types/model.go:258` 写入参数时经 `internal/utils/crypto.go:46` 使用新的随机 nonce 做 AES-GCM 加密，因此相同密钥也会得到不同密文。

本轮在内存中以运行加密密钥解密新旧值进行等值比较，未打印或保存密钥明文：所有新旧凭据相同，4 条内置模型的当前凭据均与运行环境的百炼凭据一致；全部非凭据参数、模型名称、类型、默认状态和其他业务字段也相同。证据为 `postdeploy-model-diff.json`、`postdeploy-model-parameter-diff.json`，仅包含字段名、时间和比较结果。这里应表述为“模型有效配置不变”，不应把含随机密文和时间戳的数据库摘要变化误判为配置丢失。
