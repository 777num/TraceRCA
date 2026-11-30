# 2026-11-30 外部运行验收

本页记录三项外部验收的实际状态，与 2026-11-27／29 的历史本地结果分开保存。没有取得运行证据的项保留待确认，不把配置文件或计划当作成功执行。

## 当前状态

| 验收项 | 状态 | 已取得的证据 |
|---|---|---|
| 真实 DeepSeek 端到端采集 | **单样本通过** | `deepseek-flash` 的 5 次模型请求、真实 SQLite 结果、确定性任务检查与入库回读 |
| Docker 镜像与容器运行 | **GitHub Ubuntu 上通过** | 实际构建、健康、非 root／只读检查、门禁与重启持久化，独立资源清理通过 |
| GitHub 托管基础 CI | **Ubuntu／Windows 双平台通过** | 各 142 passed、5 skipped；静态检查、自检、基线与预期退化门禁通过 |
| 严格 PR base/head 托管比较 | **文档改动 PR 链路通过** | 两个提交独立执行同一冻结套件，各 2 例通过，结果可比；未走首次缺基线的降级分支 |

真实 LLM 顾问、独立根因准确率、人工定位耗时收益不在此次已通过范围内。

## 真实 DeepSeek 单样本

本次通过原始 RelyQuery 的真实模型适配器调用提供商；业务工具、SQL 子图和 SQLite 真实执行，结果进入 TraceRCA 采集、诊断与持久化流程。它与内置脚本模型演示分开标记。

| 字段 | 本次记录 |
|---|---|
| 运行 ID | `316135caaf1f49e4a6ab9a183c63a65f` |
| 来源／模型模式 | `live`／`live` |
| planner／SQL 模型 | `deepseek-flash`／`deepseek-flash` |
| 模型请求／完成 | 5／5 |
| 输入／输出 Token | 4167／558 |
| 已交付销售额实际查询值 | 31377.76 |
| 执行状态／任务检查 | `completed`／`passed` |
| 严格路径检查 | 通过，`get_metric_definition → query_sales_data` |
| 单次端到端耗时 | 7.953 秒 |
| SQLite 写入回读 | 通过 |
| 人工复核标记 | `manual_review_required: true`，保留 |

采集包含 5 个模型开始／结束事件、2 次工具调用开始／结束、SQL 与预算等事件。脱敏摘要保留模型实现与源码指纹，用于识别这次执行的版本；RelyQuery commit 未取得，记录为 null，没有补造提交 ID。

**本次能说明**：真实提供商调用可以贯通 RelyQuery 执行、TraceRCA 采集、确定性任务检查与数据库回读。

**本次尚不能说明**：模型长期稳定性、跨任务准确率、真实失败根因识别能力、LLM 顾问有效性、人工诊断收益或生产容量。一次通过也不能改写为“准确率 100%”。Token 计数来自执行记录，实际金额需提供商账单确认，本次不估算费用。

[机器可读脱敏摘要](evidence/live-capture-20261130.json)

## Docker 托管运行

状态：**在 GitHub Ubuntu／Linux amd64 上实际通过**。当前 Windows 主机 Docker 仍不支持运行，本节不代表本机部署。

实际记录来自 [Docker 工作流](https://github.com/777num/TraceRCA/actions/runs/46376555343)，job `141705325469`，提交 `1c53d49e405b071a8f3fbaf5815abffd8d835cda`。验收使用独立 Compose 项目，未调用真实模型。

| 检查 | 实际结果 |
|---|---|
| 环境 | Docker Engine 29.4.2、Compose 5.1.3、Linux amd64 |
| 镜像构建与启动 | 通过，容器 running／healthy，HTTP health 返回 ok |
| 容器身份与文件系统 | UID 10001，非 root；根文件系统只读；实际写入探测被拒绝，errno 30（EROFS） |
| 容器内门禁 | 基线退出 0；明确退化候选退出 1 |
| HTTP 演示 | 真正执行离线用例，比较发现退化 |
| 重启持久化 | 重启前后均为 7 runs、2 cases、2 evaluations，统计与对应记录一致 |
| 自有资源清理 | 通过，验收项目残留容器 0、卷 0 |

下载的 artifact ID 为 `15356996204`，**artifact 摘要**为 `sha256:18d8fa5f4ca0c5bf8cf0b3f0a3cfb58288971fa10abd75482827c062a29be7c0`；这是 Actions 产物摘要，不作为镜像 digest 表述。

[Docker 白名单摘要](evidence/hosted-docker-20261130.json)

## GitHub 托管基础 CI

状态：**双平台通过**。仓库为私有的 [777num/TraceRCA](https://github.com/777num/TraceRCA)，Actions 链接需要相应访问权限。

[基础 CI 运行](https://github.com/777num/TraceRCA/actions/runs/46376555265) 对应提交 `1c53d49e405b071a8f3fbaf5815abffd8d835cda`。该提交对应的 Git tree（SHA-1）为 `482ab9975aba3b3b86e023c7cfddcd8c49bb8d2d`，与本地源树一致；它不是另一个提交 ID，也不是源码 SHA-256。验收结果绑定该版本，后续文档更新不回写为当时已执行的内容。

| 平台 | 测试 | 其他检查 |
|---|---|---|
| Ubuntu | 142 passed、5 skipped、1 条第三方提示保留 | Ruff、格式、Node 语法、自检、基线门禁、预期退化门禁均通过 |
| Windows | 142 passed、5 skipped、1 条第三方提示保留 | 同上 |

五项跳过是需要原始 RelyQuery 依赖的可选集成测试。托管核心环境的通过不能冒充托管环境已执行原项目集成，也不代表真实模型效果。

### 严格 PR base/head 比较

[验收 PR #1](https://github.com/777num/TraceRCA/pull/1) 的 [托管比较运行](https://github.com/777num/TraceRCA/actions/runs/46377291581) 已成功，job `141707700143`。本次 candidate 只增加文档，Python 源码、数据和断言未改变；验收时为草稿，验收后已关闭且未合并。

| 字段 | 结果 |
|---|---|
| base 提交 | `1c53d49e405b071a8f3fbaf5815abffd8d835cda` |
| head 提交 | `7616f456f36759b01369d127ce512c3de2b473d0` |
| 两侧执行 | base 与 candidate 步骤均实际执行成功，独立 Python 进程和锁定环境 |
| 用例 | 同一份 base 冻结套件，稳定 ID／审核版本一致，两侧均 2 例通过 |
| 比较 | comparable=true，gate=pass，unchanged=2，regressions=[]，reasons=[] |
| 首次基线降级步骤 | skipped，本次没有借助降级分支绕过比较 |

artifact ID 为 `15357510008`，artifact 摘要为 `sha256:ed81bffcdd2a59aef91cf6eeec11f3f56c0d6461f808cfdcf491ed68a91d9847`。

此 PR 验证**真实托管的两版本执行与报告比较链路**。两侧 Python 源码 hash 相同是预期现象，不能将它描述为“托管发现了源码缺陷”或真实模型效果实验。实际代码遗漏口径过滤而被检出的证据来自 [2026-11-29 本地隔离源码编辑对照](evidence/revision-comparison-20261129.json)。工作流通过也不自动建立分支保护，强制合并必过检查仍需在仓库设置中确认。

[基础 CI 白名单摘要](evidence/github-actions-20261130.json)

## 发布范围

发布文件只包含本次运行的白名单摘要：来源、模型标识、次数、Token、事件计数、任务检查、版本指纹及回读结果。环境文件、真实密钥、完整私有运行日志不进入公开材料。摘要中的业务数值来自样例订单，不能表述为生产用户流量或线上业务收益。

历史验收保留原日期与原结论，后续结果追加到本页与 [VALIDATION.md](VALIDATION.md)，不回写成过去已经完成的能力。
