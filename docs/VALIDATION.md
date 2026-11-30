# 验证方式与结果边界

本文记录已实际执行的本地验收，并将需要外部条件的验证单列。不能根据测试名称推断真实模型效果。

## 外部验收追加（2026-11-30）

- **真实 DeepSeek 接入：单样本端到端采集通过。** 通过 RelyQuery 适配器调用 `deepseek-flash`，5 次模型请求均完成，输入／输出 Token 为 4167／558。本次已交付销售额的实际 SQLite 结果为 **31377.76**，确定性任务检查与路径检查通过，记录写入后成功回读。
- 运行 ID 为 `316135caaf1f49e4a6ab9a183c63a65f`，单次端到端耗时 7.953 秒。此数字不是人工定位耗时、分位延迟或改进收益。
- 这是 **1 条真实模型执行接入验证**，不构成业务准确率、模型稳定性、20+ 真实失败归因或独立因果准确率实验。`manual_review_required: true` 保留；真实 LLM 顾问与人工定位收益仍未验收。
- **Docker：GitHub Ubuntu 托管运行通过。** Docker Engine 29.4.2／Compose 5.1.3，Linux amd64；实际构建、HTTP health、UID 10001、只读根目录写入 EROFS、基线／退化门禁退出 0／1。重启前后均为 7 条运行、2 个用例、2 次评测，记录回读通过，验收自有容器和卷清理后均为 0。Windows 主机 Docker 仍不支持，不能称为本机容器部署通过。[运行记录](https://github.com/777num/TraceRCA/actions/runs/46376555343) · [白名单摘要](evidence/hosted-docker-20261130.json)
- **GitHub 基础 CI：双平台通过。** 托管提交 `1c53d49e405b071a8f3fbaf5815abffd8d835cda`，Ubuntu／Windows 各为 142 passed、5 skipped、1 条保留的第三方提示；Ruff、格式、Node 语法、自检、基线和预期退化门禁均通过。[运行记录](https://github.com/777num/TraceRCA/actions/runs/46376555265) · [白名单摘要](evidence/github-actions-20261130.json)
- **严格 PR base/head 托管比较：实际链路通过。** [验收 PR #1](https://github.com/777num/TraceRCA/pull/1) 仅改文档，验收后已关闭且未合并；base 为 `1c53d49e405b071a8f3fbaf5815abffd8d835cda`，head 为 `7616f456f36759b01369d127ce512c3de2b473d0`。两侧独立执行同一冻结套件，各 2 例通过，comparison 可比、gate pass、unchanged 2、无退化；首次缺基线的降级步骤跳过。[托管比较运行](https://github.com/777num/TraceRCA/actions/runs/46377291581) 实测的是比较链路，源码错误检出仍以本地隔离 SQL 编辑为据，不属于模型质量实验。分支合并必过设置仍需单独确认。仓库当前私有，链接需要相应权限。
- 发布摘要仅含白名单运行字段、模型标识、计数、检查与版本指纹，不发布密钥、完整私有运行日志或环境文件。[脱敏摘要](evidence/live-capture-20261130.json) · [详细外部状态](EXTERNAL_ACCEPTANCE_2026-11-30.md)

## 最新自查（2026-11-29）

- 修复前重跑独立环境，得到 93 passed／4 skipped；继续审计发现原测试遗漏的边界，并补充实际修复与验证。
- 修复后最终重跑独立锁定环境：**142 passed／5 skipped**；原 RelyQuery 环境：**147 passed**。五项可选集成测试仅在原项目依赖环境执行。第三方 Starlette/httpx 弃用提示保留。
- Ruff、格式和前端 JavaScript 语法检查通过。
- 不使用退化开关：将源码复制为两个目录，只在候选副本去掉已交付过滤；两个新进程使用相同套件、相同 `variant=baseline`，实际检出金额回归。基线退出 0、候选退出 1、比较退出 1；库存正确拒绝仍通过。[执行摘要](evidence/revision-comparison-20261129.json)
- 新增已审核套件导入／导出与跨报告比较；PR base/head 工作流文件已提供，GitHub 托管运行和分支保护仍未验收。
- 当前服务保留原数据库重启；浏览器确认新版数据 hash 回填。首页与静态资源禁止缓存，修复旧脚本导致新增字段失效的问题。HTTP 实采确认未知问题仍为未知、已知口径错误失败。
- 逐项承诺核对、十一项问题修复与未完成目标见 [本轮自查](SELF_AUDIT_2026-11-29.md)。[机器可读摘要](evidence/self-audit-20261129.json) 单独存放。这轮结果不证明真实模型准确率或通用因果归因效果。

## 初次已执行验收（2026-11-27，历史记录）

- Windows / Python 3.12.15，独立 `uv.lock` 环境：**93 passed，4 skipped**。四项跳过仅为需要原 RelyQuery 大依赖环境的集成测试。Starlette 的测试客户端产生一条关于 httpx 未来迁移的第三方弃用提示，测试未屏蔽此提示。
- 复用原 RelyQuery 已锁定环境：**97 passed**，包括真实原项目离线成功、错误口径、正确拒绝与未知问题的采集。仅模型预设，工具与 SQLite 实际执行；原项目代码未修改。
- Ruff 检查、格式检查、Node 语法检查通过。
- 独立环境中，基线门禁退出 **0**；故意退化候选退出 **1**。报告由实际重新执行生成。
- 浏览器实际走通：空状态 → 建立演示 → 点击诊断证据 → 保存手工填写断言的草稿 → 审核 → 基线三用例全部通过 → 退化三用例全部失败 → 逐项比较显示三条“通过→失败”。服务重启后记录仍在。
- 已修复并验证：旧评测结果残留、陈旧 revision 审核、旧评测缺少用例快照、畸形导入留下半完成记录、上传来源声明冒充本机采集等边界。
- 已生成 Python wheel 并在独立目标目录安装：确认导入路径来自安装包，首页与静态 JS 可加载，实际 SQLite 演示与退化门禁通过。可重放报告见 [离线基准](evidence/benchmark-offline.json) 与 [验收摘要](evidence/acceptance.json)。
- Windows 后台启动脚本已执行，重启后 health 与统计查询成功；默认只监听本机，启动时不调用真实模型。

以上 2026-11-27／29 的历史本地结果本身不代表 Docker、GitHub 远端、付费模型或独立人工诊断收益已验收。2026-11-30 的真实提供商单样本接入记录另列于本文顶部，历史记录不覆盖。

## 本地检查

```powershell
uv run python -m pytest
uv run ruff check src tests scripts
uv run tracerca self-check
uv run tracerca benchmark-demo --report .local/benchmark.json
uv run tracerca gate-demo --variant baseline --report .local/baseline.json
uv run tracerca gate-demo --variant regressed --report .local/regressed.json
```

- `self-check` 需要同时观察基线通过、故意退化被发现。
- 基线 gate 命令预期退出 0；退化 gate 命令预期退出 1。
- JSON / Markdown 报告列出逐用例结果、差异及不可比原因。
- 测试中应包含正确拒绝、错误恢复、静默业务错误、非法证据引用、未审核用例、编辑撤销审核、数据与用例版本变化。

前端不需要打包，脚本可静态检查：

```powershell
node --check src/tracerca/static/app.js
```

## 界面验收步骤

1. 新数据库启动，空状态和统计可见。
2. 点击「建立完整演示」，等待真正执行完成。
3. 打开静默口径错误：执行完成与业务验收失败分别显示。
4. 点击一个诊断证据，展示 JSON pointer 对应的真实值。
5. 查看正确拒绝和恢复成功，不将它们计为最终验收失败。
6. 切换时间线、答案与验收、原始 JSON，导出记录。
7. 固定响应回放产生新记录且明确“没有模型 / 工具执行”。重新执行入口另行产生真实运行。
8. 从原始运行创建用例，编辑预期断言，保存为草稿；审核后执行评测。
9. 比较同一用例基线与退化候选，显示“通过→失败”。编辑用例后与旧评测比较应不可比。
10. 刷新页面、重启服务，历史记录和审核状态仍在。

可选 RelyQuery 集成验收需要原项目环境，不能用独立 demo 结果代替。默认只用其离线模型脚本验证采集和业务工具，不调用付费模型。

## 诊断基准的含义

[benchmark.py](../src/tracerca/benchmark.py) 提供错误码基线、规则与可选规则＋LLM 的对照，按来源、场景家族和 split 展示计数、任务判断、层标签、弃权与误报。

`tracerca benchmark-demo --report .local/benchmark.json` 会实际执行当前的 9 个 SQLite 演示场景，再从一次新的成功执行中移除验收信息，构造第 10 个“证据不足”受控样本。脚本模型和故障安排是开发者编写的，SQL 与工具结果实际计算；报告中的标签描述期望观察到的诊断信号，不是独立证明的因果根因。

底层 `benchmark()` 不传入样本时仍可使用 `synthetic_items()` 的 30 条静态诊断 fixture，供规则边界与分组计算测试。这些 fixture 不执行 Agent，不能与 CLI 的实际重跑样本混称。

默认诊断样本不能作为独立盲测根因准确率。证据引用有效率只检查路径存在，不能冒充证据支持正确率。计算耗时也不是人工定位耗时或 MTTR。人工诊断收益与真实提供商表现都需要后续独立实验。

## 外部验证状态与条件

| 项目 | 所需条件与报告方式 |
|---|---|
| Docker 镜像实际运行 | GitHub Ubuntu 实测通过；当前 Windows 主机 Docker 不支持，不表述为本机部署 |
| GitHub 托管基础 CI | Ubuntu／Windows 双平台通过；对应提交与运行链接已保留 |
| 严格 PR base/head 比较 | 文档改动 PR 的实际比较链路通过；两个源码版本各重跑同一套件，未走降级分支。源码缺陷检出另见本地受控编辑对照；分支必过检查需另外配置 |
| 真实 DeepSeek 采集 | 2026-11-30 单样本接入通过，5 次模型请求均完成；不替代多样本稳定性与归因效果验证 |
| 真实 LLM 顾问 | 显式配置后验证提供商结构、延迟和失败处理；模拟 HTTP 测试不等于服务商验收 |
| 独立人工效果评估 | 独立样本／标签、对照与公平计时；不以开发者记住答案后的定位速度替代 |

没有完成的外部验证，应在交付说明和简历里保留该边界。
