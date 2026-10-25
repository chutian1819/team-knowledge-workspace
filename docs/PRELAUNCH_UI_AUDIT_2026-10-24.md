# 上线前界面梳理与精简 · 2026-10-24

本轮围绕生产界面的冗余说明与演示内容完成清理，保留已有业务逻辑和未提交修改。共调整 55 个前端路径；按路由、设置导航及组件模板检查了 147 个 `views` 下的 Vue 组件。这里的“检查”指源码、模板与相关回归验证，不能等同于每个角色和配置组合都完成真人流程验收。

## 已完成

| 范围 | 调整 | 保留的必要信息 |
|---|---|---|
| 研究工作台 | 将大幅宣传区、四张流程介绍卡改为紧凑操作栏；删除完整演示按钮、弹窗及合成案例源文件 | 写作与复盘、经验库、候选审阅、新对话复用、团队分享入口 |
| 写作经验库（用户截图） | 删除宣传标题、介绍段和大面积背景卡；保留一行数量；分享提示及复用边界移到列表下方小字 | 状态筛选、版本、来源查看、审阅、撤销、最多 5 条限制、分享权限说明 |
| 写作经验管理、对话选经验、分享包 | 去掉重复介绍，缩短提示；分享包边界说明移到底部 | 审阅与脱敏确认、原稿权限隔离、撤回影响、错误和加载状态 |
| 登录 | 去掉重复宣传文案、移动端宣传块及演示案例入口；保留平台名和简短功能名 | 登录、邀请注册、OIDC 等既有认证流程 |
| 知识库、智能体、成果列表 | 删除重复页头副标题 | 用户填写的资源说明、空状态、业务标签和操作 |
| 组织、智能体和知识库编辑；上传设置 | 说明移至对应配置区末尾 | 选项用途、权限边界、错误、校验、变更后果 |
| 设置与系统管理 | 57 处页头/配置区说明降为末尾小字，移除 10 处仅重复标题的说明（统计涵盖上一行） | 需要重启的配置标记、密钥说明、角色要求、系统设置优先级帮助 |
| 工具箱与集成入口 | 消除工具箱与子面板重复说明；集成简介移到底部 | 帮助按钮、接入步骤、连接状态和配置说明 |

统一脚注样式位于 `frontend/src/assets/theme/theme.css:447`，使用现有字号、颜色令牌，没有引入新的设计系统。对于紧邻危险操作或决定选项含义的信息，保留在操作附近，例如共享范围确认、内存开关的持久化含义、权限不足原因、文件处理失败与重试。

关键文件：

- `frontend/src/views/research/WritingLibraryBrowser.vue:119`：截图对应页面。
- `frontend/src/views/research/WritingJourneyHero.vue:6`：紧凑操作栏，所有原业务入口保留。
- `frontend/src/views/research/ResearchWorkspace.vue:410`：工作台接线。
- `frontend/src/views/auth/Login.vue:31`：登录页。
- `frontend/src/views/system/SystemSettings.vue:220`：系统设置说明与优先级帮助移至底部。
- 已删除 `frontend/src/views/research/WritingJourneyDemo.vue`；`writingJourney.ts` 只保留业务动作类型。单元测试与运维验收脚本没有因“去除测试案例”被删除。

## 隐藏功能与入口核查

本轮没有把原有能力当作冗余内容删除。以下情况会使功能在界面中不可见，需要结合后端能力与权限判断：

| 能力 | 前端约束及证据 |
|---|---|
| 团队组织 | Lite 版本隐藏；普通部署依赖 `organizations` 能力。`config/deploymentCapabilities.ts` |
| 智能体 | 路由受 `agents` 能力控制。`router/index.ts` |
| 成果库、技能和技能变量 | 依赖沙箱支持；技能设置还需要远程或 Lite 主机沙箱。`config/deploymentCapabilities.ts` |
| Docker、主机、远程沙箱 | 能力接口必须明确返回支持，缺失时隐藏。不是一次普通接口失败就随意开放。 |
| 模型、MCP、联网搜索、存储、索引、解析器、历史检索 | 页面对不同工作空间角色开放程度不同；部分页面要求管理员。`config/settingsAccess.ts` |
| 平台 API Key、全局模型目录、运行队列、系统审计 | 仅系统管理员入口。`config/settingsAccess.ts` 的 `SYSTEM_ADMIN_SETTINGS_SECTIONS` |
| 智能体中的检索/历史配置 | 智能推理模式与 KnowledgeQA 模式有不同有效配置，不适用的设置原本就被隐藏；相关回归测试通过。 |
| Markdown 渲染测试页 | 仅 `import.meta.env.DEV` 下注册，生产包不提供此路由。`router/index.ts:230` |
| 旧设置和集成路径 | 保留兼容重定向至统一设置面板；属于兼容层，不是失效功能。 |

“菜单没显示”不代表后端功能失效。正式开发时应先核对部署能力接口、工作空间角色、系统管理员身份及相关运行依赖，再考虑新增入口。

## 验证

- `npm run type-check`：通过。
- 研究写作、分享、设置、智能体编辑、焦点行为、样式守卫等 170 项测试：全部通过。
- 系统设置、组织状态、集成与知识库共享等追加 86 项测试：全部通过。
- 最终样式守卫 10 项单独复验：全部通过（包含在上述主测试集合中，不重复计入 256 项）。
- 已修复涉及写作界面的旧字号硬编码，使样式守卫恢复到已有基线以内；没有放宽基线。
- 生产构建：通过（24.90 秒），参数 `VITE_IS_DOCKER=true VITE_FRONTEND_COMMIT=prelaunch-20261024`。
- 产物扫描确认演示组件、合成项目与示例联系人均未进入生产 JavaScript；Markdown 测试页面也未打包。多语言字典中尚有旧演示按钮译文，已无任何生产入口引用。
- 本地登录页实际截图核查通过，截图：`artifacts/prelaunch-ui-20261024/login.png`。预览只绑定回环地址并已停止。该预览未连接正式后端，因此没有声称完成登录或业务写入测试；部署后的经验库、研究页、设置视觉复核由主任务完成。

## 尚需区分的事项

本报告不把数据库中的测试资料清理混入前端内容清理；数据库中的测试知识库、会话、团队和分享包由主任务识别、备份与清理。真实业务资料不会被前端按“测试/验收”等词自动隐藏。

构建仍会提示部分包超过 500 kB，尤其是图标集合、Mermaid 和语法高亮资源。它们是后续首屏加载优化的候选，不属于本轮界面文案导致的错误。可按实际使用率拆分图标或收窄导入，并验证文档、聊天与图表预览的按需加载。

## 本轮修改路径

- `frontend/src/views/agent/AgentEditorModal.vue`
- `frontend/src/views/integrations/IntegrationSettingsSection.vue`
- `frontend/src/views/knowledge/KnowledgeBaseEditorModal.vue`
- `frontend/src/views/knowledge/components/UploadConfirmDialog.vue`
- `frontend/src/views/knowledge/settings/DataSourceSettings.vue`
- `frontend/src/views/knowledge/settings/GraphSettings.vue`
- `frontend/src/views/knowledge/settings/KBAdvancedSettings.vue`
- `frontend/src/views/knowledge/settings/KBChunkingSettings.vue`
- `frontend/src/views/knowledge/settings/KBModelConfig.vue`
- `frontend/src/views/knowledge/settings/KBParserSettings.vue`
- `frontend/src/views/knowledge/settings/KBStorageSettings.vue`
- `frontend/src/views/knowledge/settings/KBVectorStoreSettings.vue`
- `frontend/src/views/knowledge/settings/KnowledgeBaseActivitySettings.vue`
- `frontend/src/views/organization/OrganizationSettingsModal.vue`
- `frontend/src/views/settings/BrowserConnectionSettings.vue`
- `frontend/src/views/settings/ChatHistorySettings.vue`
- `frontend/src/views/settings/EnvVarSettings.vue`
- `frontend/src/views/settings/GeneralSettings.vue`
- `frontend/src/views/settings/McpSettings.vue`
- `frontend/src/views/settings/MemorySettings.vue`
- `frontend/src/views/settings/MemoryWorkspaceSettings.vue`
- `frontend/src/views/settings/ModelSettings.vue`
- `frontend/src/views/settings/OllamaSettings.vue`
- `frontend/src/views/settings/ParserEngineSettings.vue`
- `frontend/src/views/settings/RetrievalSettings.vue`
- `frontend/src/views/settings/SandboxSettings.vue`
- `frontend/src/views/settings/SkillSettings.vue`
- `frontend/src/views/settings/StorageBackendSettings.vue`
- `frontend/src/views/settings/SystemInfo.vue`
- `frontend/src/views/settings/TenantInfo.vue`
- `frontend/src/views/settings/TenantMembers.vue`
- `frontend/src/views/settings/UserProfile.vue`
- `frontend/src/views/settings/VectorStoreSettings.vue`
- `frontend/src/views/settings/WeKnoraCloudSettings.vue`
- `frontend/src/views/settings/WebSearchSettings.vue`
- `frontend/src/views/system/ModelCatalog.vue`
- `frontend/src/views/system/PlatformAPIKeys.vue`
- `frontend/src/views/system/RuntimeQueues.vue`
- `frontend/src/views/system/SystemAuditLog.vue`
- `frontend/src/views/research/WritingJourneyHero.vue`
- `frontend/src/views/research/ResearchWorkspace.vue`
- `frontend/src/views/auth/Login.vue`
- `frontend/src/views/research/WritingLibraryBrowser.vue`
- `frontend/src/views/research/WritingExperiencePanel.vue`
- `frontend/src/views/research/WritingPackagePublisher.vue`
- `frontend/src/views/agent/AgentList.vue`
- `frontend/src/views/knowledge/KnowledgeBaseList.vue`
- `frontend/src/views/artifacts/ArtifactLibrary.vue`
- `frontend/src/views/integrations/IntegrationLandingLayout.vue`
- `frontend/src/views/toolbox/Toolbox.vue`
- `frontend/src/assets/theme/theme.css`
- `frontend/src/views/research/WritingJourneyDemo.vue`
- `frontend/src/views/research/writingJourney.ts`
- `frontend/src/components/WritingChatControl.vue`
- `frontend/src/views/system/SystemSettings.vue`
