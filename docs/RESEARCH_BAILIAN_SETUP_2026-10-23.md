# 百炼 Embedding 与 Rerank 配置

2026-10-23 已在当前团队部署接入阿里云百炼北京业务空间，并安装、登录官方 Bailian CLI 2.5.1。随后根据用户“效果优先、费用不是问题”的要求升级到 Qwen3.7 文本向量和重排序模型。使用用户提供的 CSV 中的 API Key；凭据未写入本说明或模型 YAML。

## 当前配置

| 用途 | 模型 | 平台 ID | 默认行为 |
| --- | --- | --- | --- |
| Embedding | `qwen3.7-text-embedding`，完整 2560 维 | `builtin-bailian-qwen37-embedding` | 新知识库使用的共享默认模型 |
| Rerank | `qwen3.7-text-rerank` | `builtin-bailian-qwen37-rerank` | 内置助手在没有明确指定重排序模型时自动使用 |

模型声明在 [config/builtin_models.yaml](../config/builtin_models.yaml)，沿用原生模型适配和 YAML 初始化流程。旧的 `embeddinggemma:300m`、`text-embedding-v4` 和 `qwen3-rerank` 配置保留，均不再作为默认 Embedding/Rerank。用户随后授权迁移已有知识库，现有 7 份资料、223 条索引已完成迁移，见[迁移验收记录](RESEARCH_BAILIAN_MIGRATION_2026-10-23.md)。

阿里云的 [Qwen3.7 Embedding 说明](https://help.aliyun.com/zh/model-studio/qwen3-7-text-embedding)报告其在公开评测中优于 `text-embedding-v4`；[Qwen3.7 Rerank 说明](https://help.aliyun.com/zh/model-studio/qwen3-7-text-rerank)报告其优于 `qwen3-rerank`。这些是供应商评测结果，不能直接推断本项目真实资料上的提升幅度。

选择未压缩的 2560 维向量，保留该模型完整输出宽度。Qwen3.7 Embedding 每批最多 20 条输入，当前平台适配会自动分批。接口参考阿里云的[文本向量文档](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api)和[文本排序文档](https://help.aliyun.com/zh/model-studio/text-rerank-api)。

## 持久化与运行

被 Git 忽略的 `.env` 已设置：

- `RESEARCH_BUILTIN_MODELS_FILE=./config/builtin_models.yaml`
- `BAILIAN_BASE_URL`：当前北京业务空间的 HTTPS 地址。
- `BAILIAN_API_KEY`：用户提供的密钥。

Compose 将选定模型声明只读挂载到应用容器。未选择声明文件的独立部署使用空的示例清单，无需百炼密钥。配置只重建应用容器即可生效：

```sh
docker compose -f compose.research.yaml up -d --no-deps --no-build app
```

当前本机代理会把百炼业务空间域名解析到 `198.18.0.0/15`。为此，仅把实际验证过的 `llm-t020q84xg8knt5j0.cn-beijing.maas.aliyuncs.com` 加入已有 `SSRF_WHITELIST_EXTRA`；其余出站检查继续生效。

CLI 使用 `default` 配置，登录信息保存在 `~/.bailian/config.json`。该文件与项目 `.env` 权限均为 `0600`。可检查登录状态：

```sh
bl --version
bl auth status --config default
```

普通成员能选择共享模型，列表接口不会返回共享模型的密钥或完整接入地址。聊天与视觉模型继续使用已有 DeepSeek 配置。

平台的普通界面和配置 API 禁止在已有文档时直接切换 Embedding，原有重建接口也只支持重建已绑定的模型。用户授权后，已通过一次性受控维护流程迁移演示知识库：先用平台现有模型构造器生成全部新向量，再检查快照并在单个事务中发布向量及新模型绑定。原件、资料 ID、分块、历史和索引行 ID 均已核对保留。

不同模型的向量即使维度相同也不能混用。当前新旧知识资料都使用 Qwen3.7 Embedding；演示资料所属空间的检索配置也已明确指定 Qwen3.7 Rerank。

## 实测结果

- 百炼接口真实调用：Qwen3.7 Embedding 返回 2560 维；Qwen3.7 Rerank 将直接回答问题的文本排在主题相关和无关文本之前。
- 平台 `/models/:id/debug` 使用生产构造器真实调用成功：Embedding 约 2.32 秒，Rerank 约 1.50 秒。
- 四个内置助手均读取到了新的默认重排序模型。
- 首次配置前后 22 张非模型业务表的数量与内容指纹一致，213 个原件及导出文件的数量与内容指纹一致；原有运行镜像保持一致。首次模型记录由 5 条增加到 7 条，Qwen3.7 升级另增加 2 条模型记录。
- 额外用 16 条合成文本、8 个中英混合问题进行小样本对比：原 Embedding 的目标文档首位命中为 6/8，Qwen3.7 完整维度为 8/8；新旧 Rerank 均为 8/8。小样本用于验证难负例和跨语言调用，不是代表性业务质量评测，也不能证明所有问题上都更好。
- 首次升级验证覆盖连通性、实际模型调用、默认绑定、小样本对比与资料保全。随后按用户授权完成现有资料索引迁移，三组真实资料检索回归通过；没有基于合成题目随意改变检索阈值。

首次配置证据在被 Git 忽略的 `artifacts/research/bailian-setup/`；效果升级证据在 `artifacts/research/bailian-quality/`，包括模型探测、平台调用、小样本题目与评测结果。

## 收尾运行恢复

升级收尾期间 Docker 虚拟机数据盘耗尽，PostgreSQL 与 Redis 写入报错，应用进入重启循环。仅清理未使用的 Docker 构建缓存后，数据盘恢复约 7 GB 可用空间；未删除镜像、数据卷、原件或模型文件。PostgreSQL 恢复连接，Redis AOF 写入状态恢复为 `ok`，应用恢复健康；公网后端的未登录模型请求正常返回 401。

恢复后重新验证，两个 Qwen3.7 默认模型仍生效，22 张非模型业务表和 213 个原件及导出文件与升级前指纹一致。证据见 `artifacts/research/bailian-quality/final-recovery-checks.json`。之后的模型迁移单独记录在迁移验收文档中。
