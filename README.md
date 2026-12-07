# TraceRCA

**面向 Agent 开发者的执行轨迹观测、证据诊断与回归验证工具。**

[![CI](https://github.com/777num/TraceRCA/actions/workflows/ci.yml/badge.svg)](https://github.com/777num/TraceRCA/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

把模型输入输出、工具调用和业务断言放在同一条检查链路中：查看一次执行发生了什么，沿证据定位异常，再用经过审核的用例验证后续改动。

[快速开始](#quick-start) · [工作流程](#workflow) · [回归门禁](#regression) · [接入项目](#integration) · [验证记录](#validation) · [文档](#documentation)

## 什么时候用它

Agent 返回了一个格式正确的金额，SQL 也执行成功，但它统计的是全部订单，而用户问的是**已交付订单销售额**。

TraceRCA 的内置演示围绕这个问题，提供三种检查视角：

| 你想知道什么 | 在 TraceRCA 中查看什么 |
|---|---|
| 哪一步发生了偏差？ | 模型收到的上下文、生成的 SQL、工具返回值与最终回答 |
| 判断异常的依据是什么？ | 规则诊断、命中的证据路径，以及数据口径和执行协议检查 |
| 修改后是否仍然正确？ | 独立定义预期，审核用例，真实重跑基线与候选版本，比较通过与失败的变化 |

输入可以是内置场景的新执行、适配器采集的运行，或导入的历史记录；输出包括可浏览的执行轨迹、带证据的诊断、回归用例和 JSON / Markdown 比较报告。

## 核心能力

| 能力 | 实现方式 |
|---|---|
| **执行观测** | 采集模型与工具事件、父子 span 和时间信息，保存到 SQLite；支持检索、分页、时间线与 JSON 导出 |
| **证据诊断** | 从模型、上下文、工具、编排、数据五个维度检查异常，以 JSON Pointer 关联原始证据，区分观察事实与待验证假设 |
| **审核用例** | 从运行创建草稿，显式填写独立预期；人工审核后才能评测，编辑用例会撤销审核状态 |
| **回归比较** | 重新执行当前逻辑，固定用例与数据版本，逐项比较基线和候选；可比的离线结果支持 CI 门禁 |
| **本地工作台** | FastAPI + 无构建步骤的 Web 界面，支持 CLI、HTTP API 与 Docker；可选 LLM 顾问默认关闭 |

<a id="quick-start"></a>
## 快速开始

需要 **Python 3.12+** 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。

```bash
git clone https://github.com/777num/TraceRCA.git
cd TraceRCA
uv sync --frozen --extra dev
uv run --frozen tracerca serve
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**，点击 **「建立完整演示」**。

演示默认使用**脚本模型 + 真实只读 SQLite 查询**，无需 API Key。它会执行场景、建立示例用例并比较基线与故意退化的候选版本，便于完整体验观测到回归验证的过程。

建议依次查看：

1. **执行记录**：选择一条失败运行，查看工具调用、SQL 与最终回答。
2. **诊断证据**：展开命中的证据路径，确认业务口径或调用协议哪里不一致。
3. **回归用例**：检查示例断言、预期值、数据版本及审核状态。
4. **版本评测**：比较基线与退化候选，查看哪些用例从通过变成失败。

数据默认保存在 `.tracerca/tracerca.db`，重启后仍可查看。API 文档位于 [http://127.0.0.1:8765/docs](http://127.0.0.1:8765/docs)。

### Docker

在仓库根目录运行：

```bash
docker compose up --build
```

访问同一个本地地址。Compose 使用非 root 用户、只读根文件系统和命名数据卷；默认仅绑定本机，镜像内包含独立演示，不包含 RelyQuery 的依赖环境。

<a id="workflow"></a>
## 工作流程

```mermaid
flowchart LR
    A[执行采集或历史导入] --> B[结构化轨迹]
    B --> C[规则诊断与证据]
    B --> D[创建用例草稿]
    E[业务定义与源数据] --> F[独立填写预期断言]
    D --> F
    F --> G[人工审核]
    G --> H[真实重跑当前逻辑]
    H --> I[基线比较与门禁]
```

运行记录说明“实际发生了什么”，用例断言定义“应该发生什么”。预期值需要从业务规则或源数据独立确认，不能直接把当前 Agent 的回答当作标准答案。

内置金额场景从源数据计算已交付销售额，再检查 Agent 的实际结果；退化版故意去掉订单状态过滤。用户创建的用例只有通过审核才能进入评测，评测保留当时的用例快照，后续编辑不会改写历史结果。

实现细节见 [架构说明](docs/ARCHITECTURE.md)，创建、审核和导出用例见 [操作文档](docs/OPERATIONS.md#从记录到审核用例)。

<a id="regression"></a>
## 运行回归门禁

下面两条命令分别检查正常候选和故意退化的候选：

```bash
uv run --frozen tracerca gate-demo --variant baseline --report .local/baseline.json
uv run --frozen tracerca gate-demo --variant regressed --report .local/regressed.json
```

| 命令 | 报告中的 `comparison.gate` | 用例变化 | 退出码 |
|---|---|---|---|
| `--variant baseline` | `pass` | 2 项保持通过 | `0` |
| `--variant regressed` | `fail` | 2 项由通过变为失败 | `1` |

**第二条命令退出 `1` 是预期结果**：它表示门禁检出了注入的退化。无法进行有效比较时退出 `2`。

每次运行同时生成 JSON 和同名 Markdown 报告，例如 `.local/regressed.json` 与 `.local/regressed.md`。后者包含逐用例的 `Baseline`、`Candidate` 和 `Change` 表格，报告开头为：

```markdown
# TraceRCA regression gate

Gate: **fail**
```

未指定 `--db` 时，`gate-demo` 使用隔离的临时数据库，不影响工作台里的运行记录。

### 比较真实代码版本

故障注入用于快速体验；比较实际代码改动时，使用同一份已审核套件，在基线和候选代码环境中分别执行 `suite-run`，再用 `compare-reports` 比较报告。

仓库提供 [订单示例套件](examples/suites/orders.json) 和 [PR 回归工作流](.github/workflows/pr-regression.yml)。工作流分别检出 base/head，用基线提交的冻结套件执行检查；操作步骤见 [冻结用例与源码版本比较](docs/OPERATIONS.md#冻结用例与真实源码版本比较)。要把结果设为合并条件，还需在 GitHub 分支规则中配置必过检查。

<a id="integration"></a>
## 接入自己的项目

### 通用采集与 LangChain callback

[TraceCollector](src/tracerca/capture.py) 支持用 `emit()` 手动记录业务事件，也可作为 LangChain callback 采集模型、工具与链路事件。接入已有 LangChain / LangGraph 执行器时，安装可选依赖：

```bash
uv sync --frozen --extra dev --extra langchain
```

把 callback 传给你已有的 `agent`，其中 `inputs` 为该执行器接受的输入：

```python
from tracerca.capture import TraceCollector

collector = TraceCollector()
result = agent.invoke(inputs, config={"callbacks": [collector]})
events = collector.snapshot()
```

采集器返回内存中的事件；将其填入 [TraceRun](src/tracerca/models.py) 的 `events` 字段后，可通过 JSON 导入或 `POST /api/runs` 保存到工作台。规范导入标记为 `imported`，诊断范围取决于实际提供的上下文、消息和业务验收信息，字段说明见 [API 文档](docs/OPERATIONS.md#api-与状态)。

### RelyQuery 适配器

可选的 [RelyQuery](https://github.com/777num/relyquery-agent) 适配器支持历史 JSON 导入，以及在配置好 RelyQuery 依赖的环境中采集当前执行：

```bash
uv run --frozen tracerca import path/to/experiment.json --format relyquery
```

当前执行适配器依赖 RelyQuery 的 `src/data_agent/main_graph/graph.py` 及相关运行接口，接入前需确认源码与依赖兼容；安装和配置见 [接入说明](docs/OPERATIONS.md#接入-relyquery-的两种方式)。

相关项目中，[RelyAssist](https://github.com/777num/relyassist) 面向版本感知知识问答，RelyQuery 面向数据查询与可靠工具调用，TraceRCA 负责执行观测和回归验证。各仓库独立安装，集成方式以对应文档和接口版本为准。

<a id="validation"></a>
## 验证与开发

仓库已保存以下验证记录，完整范围与证据见 [验证说明](docs/VALIDATION.md) 和 [2026-11-30 验证记录](docs/EXTERNAL_ACCEPTANCE_2026-11-30.md)。

| 验证范围 | 已有结果 |
|---|---|
| Ubuntu / Windows CI | 各 **142 passed、5 skipped**；5 项为可选 RelyQuery 集成测试，独立环境不执行 |
| 离线业务回归 | 基线通过，故意退化返回失败；检查实际 SQLite 执行、业务断言和报告生成 |
| Linux Docker | 构建、健康检查、非 root 运行、只读根文件系统、数据持久化及门禁退出码通过 |
| PR base/head 比较 | 文档改动 PR 已走通两版本独立执行与报告比较链路 |
| 真实模型采集 | 保存了 1 条 DeepSeek 执行记录，包含 5 次模型请求，验证采集、持久化与回读链路 |

本地开发检查：

```bash
uv run --frozen python -m pytest
uv run --frozen ruff check src tests scripts
uv run --frozen tracerca self-check
```

`self-check` 在临时目录中验证正常与退化两种门禁结果；默认测试和演示不会调用付费模型 API。

## 使用边界

- **诊断提供可检查的线索**：规则命中和可选 LLM 建议不等于证明唯一因果根因；单条真实模型记录也不代表模型准确率或归因准确率。
- **比较需要一致的条件**：用例定义、数据版本或执行模式不兼容时，报告会标记不可比；真实模型结果只作为建议，不作为确定性离线门禁。
- **重跑从当前逻辑开始**：支持固定记录重新诊断和当前执行器重跑，不提供 Agent checkpoint 续跑。
- **面向单用户本地开发**：默认绑定本机，不提供多租户权限、生产高可用或通用代码沙箱。

<a id="documentation"></a>
## 文档

| 文档 | 内容 |
|---|---|
| [项目说明](docs/WHAT_WE_BUILT.md) | 适用问题、概念和完整使用示例 |
| [架构设计](docs/ARCHITECTURE.md) | 采集、诊断、存储与回归模块 |
| [配置与操作](docs/OPERATIONS.md) | 环境变量、CLI、API、适配器与备份 |
| [验证记录](docs/VALIDATION.md) | 测试范围、可复现步骤与历史证据 |
| [源码阅读](docs/READING.md) | 从入口到核心模块的阅读顺序 |

## 许可证与致谢

本项目采用 [MIT License](LICENSE)。RelyQuery 适配器接入的数据查询链路源自 [eosho/langchain_data_agent](https://github.com/eosho/langchain_data_agent) 及 RelyQuery 的后续实现；上游代码与依赖遵循各自的许可证。
