# 配置、命令与接口

## 本地配置

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `TRACERCA_DB` | `.tracerca/tracerca.db` | SQLite 文件路径 |
| `TRACERCA_RELYQUERY_PATH` | 未设置 | 可选 RelyQuery 仓库根目录，由服务端配置 |
| `TRACERCA_ALLOW_LIVE` | `false` | 内部 Service 允许真实执行；HTTP 仍不提供真实模型入口 |
| `TRACERCA_ADVISOR_ENABLED` | `false` | 是否开放可选 LLM 假设建议 |
| `TRACERCA_ADVISOR_ENDPOINT` | 空 | OpenAI-compatible base URL，自动追加 `/chat/completions` |
| `TRACERCA_ADVISOR_MODEL` | 空 | 顾问使用的模型标识 |
| `TRACERCA_ADVISOR_KEY` | 空 | 顾问密钥，仅保存在服务端环境 |

命令行 `--db` 覆盖默认数据库路径。`capture --live` 明确授权当次真实调用，并启用对应 Service 开关。界面普通采集只运行离线模型，顾问按钮则是单独的可选网络功能。

仓库不会自动载入用户 Shell 里的未知脚本或执行器，也不会把传入的历史 SQL 当作可执行命令。单用户本地服务不具有多租户访问隔离，默认保持本机回环绑定。

## 不联网的完整演示

```powershell
uv run tracerca demo --db .tracerca/demo.db --report .local/demo.json
uv run tracerca serve --db .tracerca/demo.db
```

`demo` 默认比较故意退化的候选版本，演示命令自身退出 0。`gate-demo` 根据门禁结果返回 0 / 1 / 2，适合 CI。`self-check` 在临时目录中核验基线和退化两种结果。

```powershell
uv run tracerca gate-demo --variant baseline --report .local/pass.json
uv run tracerca gate-demo --variant regressed --report .local/fail.json
```

预期分别退出 0、1。退出 1 是这条故障注入演示的正确结果，不应为了“全绿”而放宽断言。

## 接入 RelyQuery 的两种方式

### 历史记录导入

```powershell
uv run tracerca import C:\path\to\experiment.json --format relyquery
```

导入不会执行 Agent。适配器保留原记录，统一标记 `historical`，并列出历史上未记录的模型输入、原始时间和 span 等缺口。界面显示的是导入／规范化时间，缺失的历史时刻不会伪装成原始执行时间。

### 当前执行采集

RelyQuery 有自己的较大依赖集。本项目独立演示的依赖不等于原项目所有依赖。

方案一：在原项目已配置的环境中安装 TraceRCA，再调用 CLI：

```powershell
C:\path\to\relyquery-agent\.venv\Scripts\python.exe -m pip install -e C:\path\to\tracerca
$env:TRACERCA_RELYQUERY_PATH = "C:\path\to\relyquery-agent"
C:\path\to\relyquery-agent\.venv\Scripts\python.exe -m tracerca.cli capture --runner relyquery --scenario success
```

如果原环境没有 pip，使用其环境管理工具安装本地包；不要为了演示全量升级原项目依赖。

方案二：只设置源码搜索路径，复用已配置的原环境，不修改依赖：

```powershell
$env:PYTHONPATH = "C:\path\to\tracerca\src"
$env:TRACERCA_RELYQUERY_PATH = "C:\path\to\relyquery-agent"
C:\path\to\relyquery-agent\.venv\Scripts\python.exe -m tracerca.cli capture --runner relyquery --scenario success
```

PowerShell 环境变量仅影响当前会话。适配器检查导入的 `data_agent` 是否来自指定仓库；若进程已载入别的同名包，需要重新启动解释器。

默认脚本模型不联网，SQL 子图与数据库真实运行。`scenario=failure` 对缺失库存做受控处理；它可以是业务验收通过的正确拒绝。

## 显式真实模型与顾问

RelyQuery 真实调用使用它自己的 `LiveSettings` 与凭据配置：

```powershell
tracerca capture --runner relyquery --live --provider deepseek --scenario success
```

这是产生 API 费用的入口。真实提供商的模型可用性、余额和计费以当时提供商为准；本项目不会在启动、单测或 CI 中自动执行该命令。

顾问另外使用 `TRACERCA_ADVISOR_*` 配置。endpoint 示例形状是 `https://provider.example/v1`，完整请求地址也可以填写到 `/chat/completions`。不要把密钥输入页面、提交 Git 或写入导出的示例。

顾问只发出有限的一次请求，失败时保留规则结果。它生成的内容仍是待验证假设；证据路径存在性检查不是因果校验。以模拟 HTTP 传输验证该代码不等于真实提供商验收。

## 从记录到审核用例

先 `capture` 或在页面选中运行，保存返回的运行 ID。自己编写 `assertions.json`：

```json
[
  {"kind": "protocol"},
  {"kind": "json_equals", "path": "/assessment/passed", "expected": true}
]
```

此处是格式例子；业务验收仍应选择独立、有效的预期。需要金额时，从源数据计算 expected，再写 `number` 断言。不能复制当前可能错误的回答作为 oracle。

```powershell
tracerca case-create RUN_ID --name "已交付销售额正确性" --assertions assertions.json
tracerca case-approve CASE_ID --reviewer "reviewer-name" --expected-revision 1
tracerca evaluate --case CASE_ID --label baseline --variant baseline
tracerca evaluate --case CASE_ID --label candidate --variant regressed
tracerca compare --baseline BASELINE_EVAL_ID --candidate CANDIDATE_EVAL_ID --report .local/comparison.json
```

所有命令需要使用同一个数据库。上面的 ID 为上一步实际返回值，不是固定样例。

规范 JSON 的 `source` 是来源声明，不能由上传内容自行证明。`POST /api/runs` 与 CLI 的规范格式导入统一存为 `imported`，原声明放进 `metadata.claimed_source`。只有本机执行器采集才直接标记 offline／fault_injection／live。历史 RelyQuery 导入保持 historical。

评测结果保存已审核用例的完整快照。后续编辑不会改变旧评测中的断言、容差或执行器配置。API 审核必须带当时看到的 `expected_revision`；陈旧页面会收到 409。

| 断言类型 | 语义 |
|---|---|
| `protocol` | 工具请求与响应的名称、ID 对应；无重复、无缺失 |
| `number` | `path` 指向的文本或数值包含 expected 数值，按 Decimal 和 tolerance 比较 |
| `json_equals` | JSON pointer 指向值与 expected 严格类型和值相同 |
| `json_exists` | 对应路径存在，不代表其值一定正确 |
| `text_contains` / `text_not_contains` | 指定文本包含／不包含非空字符串 |
| `refusal` | 拒绝措辞的启发式检查；单独使用不能证明拒绝正确 |
| `no_tool_success` | 不允许指定工具（或全部工具）报告成功 |
| `route` | 工具调用顺序等于 expected 列表；它是可选效率约束 |

不应强迫端到端库存题必须产生某个错误码；直接正确拒绝也可能成立。需要固定错误码时，将其明确限定为组件契约用例。

## API 与状态

完整字段以运行服务的 `/docs` 为准，模型见 [models.py](../src/tracerca/models.py)。

| 接口 | 行为 |
|---|---|
| `GET /api/health` / `/api/stats` | 配置状态与工作空间统计 |
| `POST /api/capture` | 真正执行离线 demo 或已配置的 RelyQuery |
| `POST /api/runs` / `/api/imports/relyquery` | 导入规范／历史记录并诊断 |
| `GET /api/runs` / `/api/runs/{id}` | 过滤、分页与完整记录 |
| `GET /api/runs/{id}/diagnosis` | 当前诊断 |
| `POST /api/runs/{id}/diagnose` | 用当前规则重新诊断；可选 use_llm |
| `GET /api/runs/{id}/export` | JSON 下载 |
| `GET /api/runs/{id}/replay` | 历史时间线 |
| `POST /api/runs/{id}/replay` | recorded 固定响应／rerun 当前逻辑重跑 |
| `GET /api/runs/{id}/events?after=N` | 按 sequence 回放持久 SSE 事件；支持 Last-Event-ID |
| `POST /api/runs/{id}/cases` | 由运行创建草稿，用户显式提供断言 |
| `GET /api/cases` / `/api/cases/{id}` | 用例列表和详情 |
| `PUT /api/cases/{id}` | 编辑，增加 revision 并撤销审核；可附 expected_revision |
| `POST /api/cases/{id}/approve` | reviewer 与必填 expected_revision 确认审核；旧修订不能被误审核 |
| `POST /api/evaluations` | 真正执行已审核用例 |
| `GET /api/evaluations` / `/api/evaluations/{id}` | 执行结果 |
| `GET /api/comparisons?baseline=ID&candidate=ID` | 可比性与逐项门禁 |
| `POST /api/demo/seed` | 建立离线演示，不代表真实模型实验 |

400 表示无效业务操作，404 表示找不到记录，409 表示冲突或版本变化，422 表示输入形状错误。`status=error` 的运行可以正常通过 HTTP 返回，因为运行事实与 HTTP 处理错误属于不同层次。

SSE 在这版里读取持久化事件，不承诺每条事件实时写库，不代表模型 token 流，也不提供 Agent checkpoint 续跑。

## 冻结用例与真实源码版本比较

```powershell
tracerca list-cases
tracerca suite-export --case CASE_ID --name "业务验收v1" --output reviewed-suite.json
tracerca suite-run reviewed-suite.json --label base --report .local/base-evaluation.json
# 切换源码版本后，使用新 Python 进程运行。
tracerca suite-run reviewed-suite.json --label candidate --report .local/candidate-evaluation.json
tracerca compare-reports .local/base-evaluation.json .local/candidate-evaluation.json --report .local/comparison.json
```

导出仅接受有固定数据版本、稳定 ID/revision、审核人和审核时刻的用例。套件保存的是预期定义，不是某次 Agent 答案。重复安装相同定义幂等，冲突定义拒绝覆盖。两个版本必须使用同一份经过审核的套件；Prompt 或代码是待比较变量，不是通过改 expected 来放行。

`scripts/verify_revision_gate.py` 在独立源码副本中执行可复现的本地对照，不改项目本身或原 RelyQuery。新 PR 工作流将 base/head 检出到不同目录，使用 base 提交的冻结用例。首次基线没有该功能时只检查候选的明确预期，并声明无法比较。GitHub 远端运行与分支必过设置仍需外部验收。

## 备份与清理

SQLite 文件默认保存在项目工作目录 `.tracerca`。本地演示数据可以重复生成。备份时停止写入服务后复制数据库及需要的报告；运行中数据库处于 WAL 模式，不能只复制主文件并假定一致性。

命名卷中的记录不会随容器重启丢失。删除数据库或卷是显式清理行为，不能当作普通重启步骤。项目没有后台上传服务，导出的文件由你自行检查后分享。
