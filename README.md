# TraceRCA

**Agent 执行证据、规则诊断与经过审核的回归门禁。**

把一次失败连接成一条可检查的链路：

```text
执行 / 导入 → 结构化轨迹 → 诊断与证据 → SQLite
                                 ↓
                 预期断言 → 人工审核 → 重新执行 → 基线差异 → CI
```

内置演示使用**脚本模型 + 真实只读 SQLite 查询**，无需 API Key。RelyQuery 通过可选适配器接入，两个项目各自保留职责。项目不把执行成功当作业务成功，也不把一个错误码包装成唯一根因。

## 从这里开始

Python 3.12+，推荐使用 uv。在仓库根目录执行：

```powershell
uv sync --frozen --extra dev
uv run --frozen tracerca serve
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**，点击「建立完整演示」。页面包含运行记录、诊断依据、时间线、回归用例和版本评测。API 文档位于 `/docs`。

完整演示会重新执行多个场景，建立显式标记的示例用例，再比较基线和故意退化的候选版本。基线按已交付口径查询，退化版改用全部订单金额；金额由源数据独立计算的 oracle 检查。它演示门禁能发现确定性退化，**不代表真实模型准确率**。

没有 uv 时：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m tracerca.cli serve
```

Linux/macOS 的解释器路径对应 `.venv/bin/python`。安装依赖需要可用的包源或本地缓存。服务默认仅监听本机，数据保存到 `.tracerca/tracerca.db`；重启后历史记录仍可查询。

Windows 也可在安装后执行 `./scripts/start_local.ps1`，在后台启动本地服务；日志和 PID 写入 `.local`。`uv.lock` 固定开发环境，`requirements.lock` 从同一锁文件导出并用于 Docker 的带 hash 依赖安装。

## 先理解一条主线

第一次接触请先读 **[我们究竟做了什么](docs/WHAT_WE_BUILT.md)**，用一条金额查询理解使用者、输入、输出和当前边界。

[2026-11-29 自查](docs/SELF_AUDIT_2026-11-29.md) 逐项核对提案与实现：本地工程闭环已形成；真实模型效果、独立归因准确率和人工定位收益尚未完成验收。

2026-11-30 新增 **1 条真实 DeepSeek 端到端采集验证**：`deepseek-flash` 完成 5 次模型请求，真实 SQLite 查询与任务检查通过，记录入库后可回读。它验证接入链路，不构成模型准确率或归因效果基准。另已通过 GitHub Ubuntu 上的 Docker 构建／运行／重启持久化、Ubuntu／Windows 双平台基础 CI，以及文档改动 PR 的严格 base/head 托管比较链路。[本次外部验收状态](docs/EXTERNAL_ACCEPTANCE_2026-11-30.md)

用户第一次阅读只需要沿着**一笔查询从正确到退化、再被门禁发现**走一遍：

**[必须理解的主线](docs/MAINLINE.md)** → [分层阅读与调试](docs/READING.md) → [简历追问与回答边界](docs/INTERVIEW.md)。

它们链接实际源码函数，并给出可亲手修改的练习。无需先读完整仓库。

## 已实现的模块

| 模块 | 行为 |
|---|---|
| 采集与导入 | 采集模型、工具、节点和 SQL 事件；保存父子 span、时间戳和消息；导入 RelyQuery 历史记录时保留采集缺口 |
| 持久化 | SQLite 原子保存运行及事件索引，支持检索、分页、导出和重启后查询 |
| 规则诊断 | 模型 / 上下文 / 工具 / 编排 / 数据五个检查维度；区分观察与假设，保留验证需求；提供可解析 JSON pointer 证据；尚无通用因果验证流程 |
| 可选 LLM 顾问 | 生成待验证假设，检查引用是否合法，不能改写规则验收结论；默认关闭 |
| 回放 | 查看历史时间线、复制已记录响应并重新诊断、重新执行当前内置执行器；未实现 checkpoint 续跑或固定响应驱动的整图重执行 |
| 回归用例 | 从源记录创建草稿，独立编辑预期断言，审核后才能执行；编辑会撤销审核 |
| 回归门禁 | 真正重跑当前逻辑，比较用例、数据与执行方式；不可比结果不做硬判断，真实模型结果仅作提示 |
| 本地面板与 CLI | 无 CDN / npm 运行依赖的中文页面、FastAPI 接口、JSON / Markdown 门禁报告 |

内置场景包括：正确查询、正确拒绝、静默口径错误、工具异常、预算终止、调用 ID 不匹配、上下文缺字段、Schema 快照不一致、失败后恢复。故障注入与普通离线执行分开标记。

## 用命令行验证门禁

```powershell
uv run tracerca self-check
uv run tracerca benchmark-demo --report .local/benchmark.json
uv run tracerca gate-demo --variant baseline --report .local/baseline.json
uv run tracerca gate-demo --variant regressed --report .local/regressed.json
```

两条 `gate-demo` 命令预期退出码分别为 **0**、**1**，后者故意引入退化。`gate-demo` 未指定 `--db` 时使用独立临时数据库，不依赖页面里已有的结果。门禁报告同时输出 JSON 和 Markdown。`benchmark-demo` 实际重跑 9 个 SQLite 场景并加入一个受控缺证样本，诊断标签与来源在报告中明确标记。

```powershell
uv run python -m pytest
uv run ruff check src tests scripts
```

GitHub Actions 包含离线测试、静态检查、基线门禁和预期失败门禁验证；它不会调用付费模型。[验证方式与限制](docs/VALIDATION.md)

`gate-demo` 是门禁机制演示。实际改版可用版本化的审核用例文件分别执行旧版和新版，再比较报告：

```powershell
uv run tracerca suite-run examples/suites/orders.json --label baseline --report .local/baseline-evaluation.json
# 修改代码后使用新进程运行；长驻服务需要重启，避免旧模块缓存。
uv run tracerca suite-run examples/suites/orders.json --label candidate --report .local/candidate-evaluation.json
uv run tracerca compare-reports .local/baseline-evaluation.json .local/candidate-evaluation.json --report .local/code-comparison.json
```

新增的 PR 工作流将基线和候选检出到不同目录，用基线提交中已审核的同一份用例分别执行两个版本。GitHub 基础 CI 已在 Ubuntu 和 Windows 各通过 **142 项测试、跳过 5 项可选集成测试**，并通过基线／预期退化门禁、自检及静态检查。严格 base/head 工作流也已在只改文档的验收 PR 中实际执行：两侧各重跑 2 个用例，结果可比、门禁通过，未使用首次基线缺失的降级分支。这验证托管比较链路；实际源码错误检出另有本地隔离 SQL 编辑对照，不把该文档 PR 说成模型质量实验。要强制阻止合并，还需将相应工作流设为分支必过检查。跨仓库观察其他项目的 PR 仍需为目标项目配置执行环境与工作流。[基础 CI](https://github.com/777num/TraceRCA/actions/runs/46376555265) · [严格 PR 比较](https://github.com/777num/TraceRCA/actions/runs/46377291581) · [详细验收](docs/EXTERNAL_ACCEPTANCE_2026-11-30.md)

## 接入原始 RelyQuery

RelyQuery 原项目无需修改；适配器通过回调和现有模型 / 数据库接口接入。**本项目不依赖、不计入 `relyquery-agent-p0` 的成果。**

先准备包含原项目依赖的 Python 环境，再在该环境安装 TraceRCA，或按[集成说明](docs/OPERATIONS.md)设置源码路径：

```powershell
$env:TRACERCA_RELYQUERY_PATH = "C:\path\to\relyquery-agent"
tracerca capture --runner relyquery --scenario success
tracerca capture --runner relyquery --scenario failure
```

两条命令默认离线，使用原项目的模型脚本，业务工具、SQL 子图和 SQLite 仍真实执行。页面的采集窗口也可选择 RelyQuery 执行器。

历史记录可以导入，导入不会补造历史上没有采集的模型输入或 span：

```powershell
tracerca import path\to\experiment.json --format relyquery
```

真实模型仅通过显式授权的 CLI 使用：

```powershell
tracerca capture --runner relyquery --live --provider deepseek --scenario success
```

此命令会调用提供商并产生费用，需按 RelyQuery 自身方式配置凭据。HTTP 采集入口始终离线。2026-11-30 已单独完成一次真实 `deepseek-flash` 采集：已交付销售额查询结果 **31377.76**，任务及路径检查通过，`manual_review_required` 标记仍保留。真实 LLM 顾问尚未运行，也没有据此推导真实模型稳定性或归因准确率。[脱敏单样本摘要](docs/evidence/live-capture-20261130.json) · [配置、CLI 与 API](docs/OPERATIONS.md)

## Docker

```sh
docker compose up --build
```

打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。命名卷保存数据库，容器内以非 root 用户运行。镜像默认提供独立离线演示；原项目依赖不打入镜像。2026-11-30 已在 **GitHub Ubuntu／Linux amd64** 实际完成镜像构建、HTTP 健康、UID 10001、只读根目录写入拒绝、门禁退出 0／1 和卷重启持久化检查，独立验收资源清理后无残留。当前 Windows 主机的 Docker 环境仍不支持运行，因此这不是本机 Docker 部署验收。[Docker 托管运行](https://github.com/777num/TraceRCA/actions/runs/46376555343) · [详细结果](docs/EXTERNAL_ACCEPTANCE_2026-11-30.md)

项目源码与验收工作流已公开：[777num/TraceRCA](https://github.com/777num/TraceRCA)。随源码提供的脱敏摘要可在本地核对。

## 设计边界与来源

- 规则命中表示可观测事实或验收异常，不自动证明唯一因果根因。Schema 不一致和注入名称都不能直接当作因果 ground truth。
- 正确拒绝可以通过业务验收；一次工具失败后恢复，不应被当作最终任务失败。
- 固定响应回放不调用模型 / 工具 / SQL，也不等于 LangGraph checkpoint 续跑。验证新 Prompt 的效果需要独立真实模型实验。
- 样例断言是项目演示的预置审核标准；真实失败不能直接把错误答案复制成期望答案。
- 默认是单用户本地开发交付，不包含多租户身份隔离、生产运维、通用沙箱或高可用方案。
- 本项目不宣称“5 分钟定位”、真实归因准确率、生产流量或无法验证的性能收益。

TraceRCA 是独立实现的采集适配、诊断与回归工具。可选被观测对象 RelyQuery 基于 [eosho/langchain_data_agent](https://github.com/eosho/langchain_data_agent) 二次开发；其上游 SQL 子图保留原项目署名，不能作为 TraceRCA 的原创成果。[架构与边界](docs/ARCHITECTURE.md)
