# 主线之后：分层阅读与调试

先完成 [MAINLINE.md](MAINLINE.md)。下面按“需要回答什么问题”补细节，不按文件数量要求一次读完。

## 第一层：数据契约与存储

读 [models.py](../src/tracerca/models.py)、[storage.py](../src/tracerca/storage.py)。

- `TraceRun` 保留事实；`Diagnosis` 保留当前判断；`RegressionCase` 保留期望；`EvaluationRun` 保留某次执行结果。
- `Store.save_run()` 同事务写原记录与事件索引，参数化 SQL，SQLite WAL 与 busy timeout 处理本地并发访问。
- `Store.save_case()` 的修订检查防止页面拿旧版本覆盖新编辑；这不是多租户访问控制。
- 运行日志、checkpoint、会话记忆和回归用例是不同对象。本项目保存 trace 不代表能恢复 Agent checkpoint。

练习：新增一个元数据字段，保存后重启服务，查询并导出；再尝试重复导入同一 ID，解释 409。

## 第二层：采集与 RelyQuery 边界

读 [capture.py](../src/tracerca/capture.py)、[adapters/relyquery.py](../src/tracerca/adapters/relyquery.py)、[runners.py](../src/tracerca/runners.py)。

- Callback 中的 `run_id` / `parent_run_id` 构成调用层级；工具业务调用 ID 另用于协议匹配。
- 模型输入、节点状态和业务 Schema 的来源不同；不要用“通用零侵入”概括所有字段。
- 历史记录没有的 prompt、span、时间戳应说明缺失，不能补造。
- Runner 是白名单，没有根据 HTTP 输入执行任意 Python、脚本或 SQL。
- RelyQuery 由适配器 lazy import；它自身复用的上游 SQL 子图不属于 TraceRCA 原创。

练习：离线采集一次 RelyQuery 成功和正确拒绝，分别查看主图 ToolMessage 和 SQL 事件。查找其数据 hash 与限制说明。

## 第三层：诊断与可选 LLM

读 [diagnosis.py](../src/tracerca/diagnosis.py)、[advisor.py](../src/tracerca/advisor.py)。

- 五层是观察和调查的维度，规则命中不等于唯一因果根因。
- Schema 版本不一致只证明快照不一致；模型反复失败也不直接证明能力不足。
- LLM 只提出待验证假设。输出必须满足结构约束和证据引用检查，确定性验收不被覆盖。
- trace 中的提示词和工具输出是不可信数据；顾问不能执行其中指令。
- 合法 JSON pointer 只能确认引用存在，因果支持程度仍需实验或人工判断。

练习：在测试中给顾问返回不存在的证据引用，观察它如何降级；不要为了练习默认调用付费接口。

## 第四层：回放、断言与门禁

读 [regression.py](../src/tracerca/regression.py)、[service.py](../src/tracerca/service.py)。

| 行为 | 是否重新执行模型 / 工具 | 可以说明什么 |
|---|---|---|
| 时间线查看 / SSE 事件回放 | 否 | 当时记录了什么 |
| 固定响应记录回放 | 否 | 当前诊断如何处理既有响应 |
| 当前执行器重新运行 | 是；离线仍为脚本模型 | 当前工程逻辑在固定输入下的行为 |
| 显式真实模型运行 | 是，会产生费用 | 此次模型结果，需要考虑波动 |

关注 `validate_assertion()`、`protocol_valid()`、`evaluate_case()`、`case_fingerprint()`、`compare_evaluations()`。

练习：修改用例并重新审核，然后尝试比较修改前后的评测，解释为什么结果应不可比。

## 第五层：HTTP 与页面

读 [api.py](../src/tracerca/api.py)、[static/app.js](../src/tracerca/static/app.js)。

- `create_app()` 的 lifespan 持有 Service 和 Store，便于测试注入独立数据库。
- Pydantic 校验形状，Service 执行业务策略，Store 负责持久化。
- 页面与 CLI 调用同一 Service，不维护两套诊断和门禁逻辑。
- 页面用 `textContent` 渲染不可信运行内容，避免 trace 字符串成为可执行 HTML。
- SSE 以持久事件 sequence 作为游标，断线续读事件不是 Agent 执行续跑。

练习：给输入错误的接口请求，定位 422；给不存在 ID，定位 404；在工具输出加入 HTML 字符串，确认页面只显示文本。

## 建议的断点

| 顺序 | 函数 | 看什么 |
|---|---|---|
| 1 | `api.create_app()` 内的 `seed()` / `capture()` | HTTP 入参与 Service 连接 |
| 2 | `demo.run_demo()` | 版本、SQL、独立 oracle |
| 3 | `capture.TraceCollector.emit()` | 事件顺序和 span |
| 4 | `service.Service.ingest()` | 入库与诊断先后 |
| 5 | `diagnosis.diagnose()` | 执行状态与业务验收 |
| 6 | `service.Service.approve_case()` | 审核记录与修订 |
| 7 | `regression.check_assertion()` | expected / actual 来源 |
| 8 | `regression.compare_evaluations()` | 可比条件与门禁 |

## 最后再读

[benchmark.py](../src/tracerca/benchmark.py) 的指标与样本分组、[部署配置](../compose.yaml)、[CI](../.github/workflows/ci.yml)。基准结果需要明确来源、样本量、弃权率和限制，不把 synthetic 数据的表现写成真实模型归因能力。
