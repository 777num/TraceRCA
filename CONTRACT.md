# 实现协作约定（v0.1）

共享数据模型以 `src/tracerca/models.py` 为准。所有 JSON 返回使用 model_dump(mode="json")。

## 模块接口

- `diagnosis.py`: `diagnose(run: TraceRun) -> Diagnosis`，`resolve_pointer(document: dict, path: str) -> Any`；业务验收与执行状态分开，观察事实不等于唯一根因，证据必须是有效 JSON pointer。
- `advisor.py`: `async advise(run: TraceRun, diagnosis: Diagnosis, *, settings: ...) -> Diagnosis`，可选 OpenAI-compatible HTTP，默认关闭，引用校验，不能修改确定性 task_status。
- `capture.py`: `TraceCollector` 可选继承 LangChain BaseCallbackHandler，支持线程安全事件、parent span、模型输入输出、节点/工具/SQL/错误；不依赖 FastAPI。定义 `sanitize(value)` 供全项目复用。事件数据必须 JSON-safe，脱敏。
- `demo.py`: `SCENARIOS`（dict 或常量）；`async run_demo(scenario='success', variant='baseline', *, question=None, on_event=None) -> TraceRun`。standalone 离线模型 + 真实 SQLite，只读工具；实际执行，不从旧 trace 伪造新评测。元数据必须有 `runner`, `scenario`, `variant`, `dataset_sha256`, `model_mode`, `versions`。on_event 接收 Event，可为空。
- `adapters/relyquery.py`: `import_relyquery(record: dict) -> TraceRun`（历史导入，标明缺失字段）；`async capture_relyquery(repo_path: str, *, question=None, scenario='success', variant='baseline', live=False, provider='deepseek', on_event=None) -> TraceRun`。lazy imports，不修改原项目，禁止默认联网；live 仅显式 opt-in。
- `runners.py`: `async execute(config: dict, *, question=None, variant='baseline', relyquery_path=None, allow_live=False, on_event=None) -> TraceRun`。只允许固定内置 runner/demo/relyquery，不执行请求提供的任意代码或路径。重跑时必须执行当前逻辑。
- root 实现 `storage.py` / `regression.py` / `service.py` / `api.py` / `cli.py`。

## HTTP（前缀 /api）

- GET `/health`: `{status, version, live_enabled, advisor_enabled}`
- GET `/stats`: `{runs, failures, passed, unknown, cases, approved_cases, evaluations, layers}`
- GET `/runs?limit=50&offset=0&project=&status=&source=&q=`: `{items: [TraceRun summary incl diagnosis.task_status], total}`
- POST `/runs`: TraceRun 导入；返回完整 TraceRun（自动执行诊断）。
- POST `/imports/relyquery`: 原始 record dict，返回 TraceRun。
- POST `/capture`: `{runner:'demo'|'relyquery', scenario, variant:'baseline'|'regressed', question?: str}`，返回 TraceRun。只跑 offline；live 另由 CLI 明确授权。
- GET `/runs/{id}`: TraceRun；GET `/runs/{id}/diagnosis`: Diagnosis。
- POST `/runs/{id}/diagnose`: `{use_llm: false}` 返回 Diagnosis。
- GET `/runs/{id}/replay`: `{mode:'timeline', events:[Event], note}`。
- POST `/runs/{id}/replay`: `{mode:'recorded'|'rerun', variant:'baseline'|'regressed'}` 返回新的 TraceRun。
- GET `/runs/{id}/events`: SSE 事件（id/事件类型/data），支持 after sequence。
- POST `/runs/{id}/cases`: `{name, assertions:[Assertion], runner_config?:dict}` 创建 draft RegressionCase；期望不能自动取错误输出。
- GET `/cases`: `{items:[RegressionCase],total}`；GET `/cases/{id}`；PUT `/cases/{id}`（编辑后回到 draft）。
- POST `/cases/{id}/approve`: `{reviewer:'name',expected_revision:1}`，返回 approved case，陈旧修订返回409。
- POST `/evaluations`: `{label,case_ids:[str],variant:'baseline'|'regressed'}` 真正重跑已审核用例，返回 EvaluationRun。
- GET `/evaluations`: `{items:[EvaluationRun],total}`；GET `/evaluations/{id}`。
- GET `/comparisons?baseline=ID&candidate=ID`: Comparison（数据、case revision、执行方式不可比时拒绝硬比较）。
- POST `/demo/seed`: 运行演示场景 + 创建/审核示例用例 + baseline/candidate。返回 `{run_ids,case_ids,baseline_id,candidate_id,comparison}`，可重复运行，不伪造真实模型准确率。
- GET `/scenarios`: `{items:[{id,name,description}]}`；GET `/runs/{id}/export`: JSON download。

错误 HTTP 400/404/409/422 使用 `{detail:...}`。首页 `/` 静态面板，默认服务 127.0.0.1:8765。设置 TRACERCA_DB、TRACERCA_RELYQUERY_PATH、TRACERCA_ALLOW_LIVE（默认 false）等。SSE 为持久事件的游标回放，避免宣称 checkpoint 续跑。仅单用户本地/开发交付，不做多租户。

## 边界

原始构思与评审均为待审材料，不能编造5分钟定位/准确率/真实线上流量。真实 DeepSeek 接口实现并文档化，但本次不调用付费服务。Docker若本机没有引擎须如实标明未运行镜像验证。所有示例分 offline/fault injection/historical/live 来源。
