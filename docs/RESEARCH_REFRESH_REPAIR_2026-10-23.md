# 2026-10-23 页面刷新恢复

公网出现空白、资料列表请求超时，以及 `ERR_SSL_UNRECOGNIZED_NAME_ALERT`。本机 `127.0.0.1:8090` 和后端服务正常。ChmlFrp 日志显示反复重连；Clash 的连接记录确认平台域名和隧道节点都经过全局美国代理。

## 已部署修复

- 按用户明确授权，仅将 `team-aiorigin.owo.lat`、`vip.xg.frp.one` 从 Fake-IP DNS 中排除，并将它们当前共同解析到的香港节点 `43.161.223.16/32` 排除出 TUN 路由。
- 保留 Clash 的 global 模式和原代理选择。持久设置写入 Clash Verge 的全局 `profiles/Script.js`，当前运行配置同步更新。原文件备份保存在 `.research-private/network-refresh-backup/`，包含私密配置，不得提交。
- 重启 ChmlFrp，确认域名解析到真实节点 IP，路由走本机物理网卡，HTTPS 证书验证正常。
- 将文件预览、笔记编辑器、上传确认、设置窗口和研究稿编辑器改为首次使用时加载。保留首次打开初始化、全局事件入口和后续组件状态。
- 修正 Vite 手动分包，防止 Vue 等共享依赖被并入 Mermaid、代码高亮大包，导致首屏必须加载整个可选模块。首屏预加载资源 gzip 总量约 1.30 MB，修复中调整前约 2.45 MB。
- 图标脚本延后执行并缓存版本化资源；首屏提供加载状态、慢连接说明和失败重试按钮。

若服务商将域名迁移到新的节点 IP，需要相应更新 Clash 全局脚本中的节点路由例外。DNS 例外使用精确域名，不包含其他网站。

## 验证

- 前端类型检查和生产构建通过；相关测试 40 项通过。
- Nginx 配置检查通过。部署镜像：`context-workspace/frontend:refresh-fix-20261023`。
- 公网浏览器整页刷新后恢复工作台，演示资料集显示 7 份资料，网络错误提示消失。
- 本机整页刷新、设置首次打开、研究稿首次打开通过。
- 代理持久脚本验证：保留 global 模式、原代理和已有 DNS / TUN 设置，重复执行不重复追加。
- 证据：`artifacts/research/ui-simplification-20261023/refresh-verification.json`、`refresh-public-restored.png`、`refresh-tests.tap`。

本次修复未修改知识库资料或账户权限。公网首次下载较大资源仍受服务商链路速度影响；后续刷新使用缓存。
