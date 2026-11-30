# 简历追问：先有实现依据，再练表达

下面是围绕本项目实现的**研究者推演问题**，不是声称某家公司真实问过的题目。先完成必读主线，再逐项定位代码与运行证据。

| 追问 | 必须讲清 | 源码与证据入口 |
|---|---|---|
| 为什么做第二项目？ | RelyQuery 的执行可靠性与开发者的诊断 / 回归需求不同；先有具体失败，再设计闭环 | [主线](MAINLINE.md)、`Service.seed_demo()` |
| 你本人新增了什么？ | 采集适配、统一记录、诊断、审核用例、重新执行和门禁；区分原项目及其开源 SQL 子图 | [架构](ARCHITECTURE.md)、[adapter](../src/tracerca/adapters/relyquery.py) |
| 为何不直接接 LangSmith / Langfuse？ | 现成平台覆盖相近能力；这里是场景有限、可复现的独立工程实践，不声称市场空档 | README 边界、实际本地流程 |
| Callback 能采集全部信息吗？ | 模型 / 工具事件来自回调；Schema / 数据版本来自适配；历史缺失不补造 | [capture.py](../src/tracerca/capture.py)、adapter |
| 自动归因可靠吗？ | 区分事实、假设与验证；五层不是互斥真因；不足时保留未知 | [diagnosis.py](../src/tracerca/diagnosis.py)、诊断输出 |
| SQL 成功为什么会验收失败？ | 执行状态只能证明 SQL 能运行；还要检查业务来源、口径和数值 oracle | `demo.run_demo()` 的 wrong_total / unsupported |
| 错误码为什么不够？ | 正确拒绝、恢复成功、静默错误的语义不同；缺失上下文与工具错误也可能同症状 | recovered、context_missing 等演示 |
| LLM 的作用是什么？ | 生成候选原因和整理证据；不能改写规则验收；引用合法性不等于因果正确 | [advisor.py](../src/tracerca/advisor.py) |
| 如何防止错引用？ | 验证结构与原始 JSON pointer，保留原始索引；非法返回降级 | advisor 测试与 `resolve_pointer()` |
| 回放是不是 checkpoint 续跑？ | 历史查看、固定响应回放、当前逻辑重跑三种不同语义 | `Service.replay()`、[阅读指南](READING.md) |
| 失败样本怎样成为测试？ | 轨迹只提供事实；用例需要独立预期、数据版本和审核 | `create_case()` → `approve_case()` |
| 为什么有人工审核？ | 避免错误答案成为 oracle，避免新增断言绕过原审核；编辑增加 revision | Service 与 Store 用例逻辑 |
| 门禁怎样发现退化？ | 同用例同数据重跑，逐项检查，比较基线与候选，不只看平均分 | `evaluate_case()`、`compare_evaluations()` |
| 固定 Mock 能测 Prompt 吗？ | 它测试预设响应下的工程契约；真实模型效果必须另跑，波动单列 | README 验证边界 |
| 如何避免不公平比较？ | 检查用例定义指纹、revision、数据 hash、runner 语义；不同就不可比 | `case_fingerprint()`、比较报告 |
| SQLite 为什么够用？ | 当前是单用户本地交付；事务与 WAL 能满足演示持久化；没有宣称大规模生产能力 | [storage.py](../src/tracerca/storage.py) |
| 如何证明 CI 真能拦截？ | baseline 退出 0；故意退化版退出 1；不是用旧 trace 假造失败 | [CI](../.github/workflows/ci.yml)、gate 报告 |
| 准确率 / 定位耗时是多少？ | 只报告已执行实验，区分 synthetic 与真实样本；没有实验就明确未知 | [验证说明](VALIDATION.md)、benchmark 输出 |

## 简历表述模板

仅在对应验收完成后使用，并按实际状态填写链接和数字：

**TraceRCA — Agent 执行诊断与回归门禁工具**

- 实现 LangChain 回调采集与 RelyQuery 适配，将模型 / 工具 / SQL 轨迹、业务验收及版本信息持久化到 SQLite，并提供 FastAPI 查询与证据面板。
- 设计基于可观测证据的规则诊断，分开呈现事实、候选原因与证据缺口；处理执行成功但业务验收失败、正确拒绝与错误恢复等不同情况。
- 将运行记录转为待审核的回归用例，固定数据及断言版本，重新执行当前逻辑并输出逐用例基线差异，通过 CI 验证确定性退化阻断。

可选 LLM 顾问的网络功能未实际验收时，表述为“实现可选接口并以模拟传输验证异常边界”，不要写真实模型归因准确率。Docker 未运行过引擎验收时，不写“生产部署完成”。

## 每个模块都做一次的小练习

1. 自己写清输入、输出和失败方式。
2. 运行正常与异常例子，保存对应记录 ID。
3. 独立修改一处关键逻辑或断言。
4. 跑相关测试，解释为什么通过或失败。

面试准备的验收是能用代码和运行记录说明取舍，不是背熟文档。
