# 必须理解的唯一主线：一笔查询如何成为回归门禁

目标：先讲清这一条完整故事，再补充其他模块。界面是入口，**真正需要理解的是数据和判断怎样流动**。

如果还不清楚项目用途，先读 [我们究竟做了什么](WHAT_WE_BUILT.md)。这份主线讲代码流转，不要求先把所有框架名词都学完。

> 用户要“已交付订单销售额” → 脚本模型给出 SQL → 工具查询真实 SQLite → 源 JSON 独立计算预期 → 保存轨迹与诊断 → 把正确行为写成断言并审核 → 新版本错误地查询所有订单 → 同样用例真正重跑 → 金额断言失败 → CI 阻断。

## 第一次运行

```powershell
uv run tracerca serve
```

打开首页，点击「建立完整演示」，然后切换到「版本评测」。先亲眼找到基线通过、退化候选失败的那一条用例，再开始读代码。

## 只沿这一条调用链读

### 1. 入口接收“做什么”，不决定“什么算正确”

读 [api.py](../src/tracerca/api.py) 的 `create_app()` → `seed()`，再跳到 [service.py](../src/tracerca/service.py) 的 `Service.seed_demo()`。

API 负责 JSON 校验、路由和错误映射。Service 负责组织采集、保存、审核和评测。规则和 SQL 没有塞进路由函数里。

**必须回答**：请求从哪里进来？为什么不在路由里直接查询数据库并拼一段诊断文字？

### 2. 当前逻辑实际执行，模型脚本与数据库结果分开

读 [demo.py](../src/tracerca/demo.py) 的 `run_demo()`、`expected_total()`。

`baseline` 使用已交付条件；`regressed` 故意使用全部订单口径。两种版本都执行真实 SQLite，只读限制由数据库连接启用。模型输出是预设脚本，工具和查询结果不是固定答案。

独立 oracle 从源 JSON 计算正确口径，不把预期金额放进模型输入。数据文件的 SHA-256 进入运行元数据，用来判断后续结果是否可比。

**必须回答**：Mock 的是哪一层？SQL 是否真执行？为什么不能直接把工具刚返回的金额当作正确答案？

### 3. 把执行变成统一记录

读 [models.py](../src/tracerca/models.py) 的 `Event`、`TraceRun`，再读 [capture.py](../src/tracerca/capture.py) 的 `TraceCollector.emit()`。

一条运行有问题、来源、执行状态、消息、事件、版本和业务验收。事件有顺序、时间、span 与父 span。采集器把数据转成可序列化的结构，并对敏感字段脱敏。故障注入和普通离线执行有不同来源标记。

**必须回答**：运行 ID 与工具调用 ID 有什么区别？为什么错误码之外还需要原始输入、输出和版本？

### 4. 先生成诊断，分开判断执行状态与业务验收

读 [service.py](../src/tracerca/service.py) 的 `Service.ingest()`，跳到 [diagnosis.py](../src/tracerca/diagnosis.py) 的 `diagnose()`。先规范化与校验记录，再计算诊断；诊断失败时不会先保存一条不完整记录。

SQL 无异常不等于业务口径正确。查询不存在的库存后明确拒绝，可以是正确处理；工具第一次失败、随后恢复，也不等于最终任务失败。诊断返回观察事实、证据引用、原因假设和证据缺口。

每个引用是指向原始 `TraceRun` 的 JSON pointer。页面点开证据时展示对应值。**路径可解析只证明证据存在，不能证明因果关系已经成立。**

**必须回答**：`completed` 与 `task_status=passed` 有什么区别？高置信观察能否直接叫“唯一根因”？

### 5. 把原始证据、事件索引和诊断一起保存

回到 `Service.ingest()`，读 [storage.py](../src/tracerca/storage.py) 的 `Store.save_run()`。

完整记录、按顺序查询的事件索引和刚生成的诊断，在一个事务里提交。重复导入不能悄悄覆盖已有证据。读取和分页由 Store 提供，页面不用直接访问 SQLite。

**必须回答**：为什么要事务？如果只保存自然语言诊断，日后怎样核对证据？

### 6. 从运行创建的是草稿，正确答案仍需确认

读 [service.py](../src/tracerca/service.py) 的 `Service.create_case()`、`Service.approve_case()`、`Service.edit_case()`。

用户填写预期断言，审核后才进入评测。用例记录数据版本、断言和执行器配置。编辑后的用例会撤销审核并增加修订版本。

**必须回答**：为什么不自动复制失败答案为 expected？为什么编辑一个断言后不能保留原审核？

### 7. 重新执行，再检查断言

读 [service.py](../src/tracerca/service.py) 的 `Service.evaluate()` → [runners.py](../src/tracerca/runners.py) 的 `execute()` → 再回到 `run_demo()`。

读 [regression.py](../src/tracerca/regression.py) 的 `evaluate_case()`、`check_assertion()`。

评测会执行当前版本逻辑，并保存新运行 ID。数值比较使用 Decimal 与明确容差；协议检查核对工具请求和响应；数据版本检查保证预期适用。固定模型脚本可以验证工程契约，不能证明新 Prompt 的模型效果。

**必须回答**：这次评测是否只在重新评分旧 trace？如何证明候选版本真的执行过？

### 8. 先检查可比性，再决定门禁

读 [regression.py](../src/tracerca/regression.py) 的 `compare_evaluations()`，再读 [cli.py](../src/tracerca/cli.py) 的 `dispatch()`、`comparison_markdown()`。

比较用例 ID、审核版本、定义指纹、数据版本和执行方式。只有可比结果才判断通过或失败。逐用例列出“对→错”和“错→对”，避免平均分掩盖单项退化。真实模型结果只给提示。

`gate-demo --variant baseline` 退出 0；故意退化的 `regressed` 退出 1。GitHub Actions 根据退出码阻断，并保留报告。

**必须回答**：同一问题换了数据库还能直接比较吗？总通过率提高，但一个旧用例退化怎么办？

## 理解到什么程度，可以开始补细节

不需要背源码。请完成三个实际练习：

1. 在页面找到静默口径错误的证据，指出 SQL 执行成功但验收失败的位置。
2. 亲手增加一条 `text_contains` 或数值断言，保存草稿、审核、运行并解释失败原因。
3. 沿基线与退化版本各跟一次断点，说明退出码为什么不同。

能独立完成这三件事，再进入 [分层阅读与调试](READING.md)。如果某步只能复述文字，先回到对应函数跑一个具体输入。

## 演示通过之后：比较真实代码改版

`gate-demo` 使用故意设置的退化开关，适合先看懂门禁。实际使用时，把已审核 case 导出为版本化 suite，在两个代码版本的新进程中分别执行 `suite-run`，再用 `compare-reports` 比较。服务进程检测到磁盘代码改变时会要求重启，避免“执行旧模块、却记录新版本 hash”。

[本轮源码改版验收](SELF_AUDIT_2026-11-29.md) 已实际采用两份源码：只在候选副本移除已交付过滤，两个进程都使用 `variant=baseline`。因此检出的金额退化来自真实源码差异，而不是选择了演示开关。
