# Averune 项目结构说明

本文档从目录职责和运行链路两个角度介绍 Averune 的代码结构，方便第一次阅读源码时快速建立整体认识。

Averune 是一个使用 Python 实现的本地 Coding Agent。它不仅调用大模型，还负责上下文治理、工具执行、权限控制、Shell 沙箱、会话持久化、长期记忆、子 Agent 和运行评测。

## 一、整体运行链路

一条用户请求的主要执行过程如下：

```text
CLI / TUI / Slash Command
          |
          v
     Averune Runtime
          |
          v
   Engine.run_turn()
          |
          +--> ContextManager 组装 Prompt
          |
          +--> Provider Client 调用模型
          |
          +--> model_output 解析模型回复
          |
          +--> tool_executor 执行工具
          |       +--> 参数校验
          |       +--> 权限与策略检查
          |       +--> Shell 沙箱
          |
          +--> 保存 Session / Run / Memory / Evidence
```

其中有两个关键分工：

- `Averune Runtime` 持有工作区、模型、工具、记忆、会话、权限和 Worker 等运行状态。
- `Engine` 负责推进一次请求，包括调用模型、执行工具、处理重试和生成最终回答。

## 二、根目录结构

```text
averune-v3/
|-- assets/                 # README 和文档使用的图片
|-- benchmarks/             # 标准化 Agent 基准任务
|-- docs/                   # 面向使用者的功能文档
|-- averune/                   # Averune 的核心 Python 源码
|-- release/                # v3 发布、评审、测试和学习材料
|-- scripts/                # 实验、指标收集和发布验收脚本
|-- tests/                  # 单元测试、验收测试和测试夹具
|-- .env.example            # 环境变量配置示例
|-- .averune.toml.example      # 项目级 Averune 配置示例
|-- install.sh              # 安装脚本
|-- pyproject.toml          # Python 包、依赖和测试配置
|-- README.md               # 项目主说明文档
`-- PROJECT_STRUCTURE.md    # 本文档
```

### `assets/`

存放项目文档使用的静态资源。目前主要是 TUI、REPL、帮助页面和工具调用界面的截图，不参与程序运行。

### `benchmarks/`

存放标准化评测任务：

- `coding_tasks.json`：常规编码任务。
- `long_session_tasks.json`：长会话、多步骤和恢复类任务。

这些任务会被评测模块和实验脚本加载，用于比较任务完成率、上下文成本和运行证据质量。

### `docs/`

面向 Averune 使用者的专题文档：

- [`configuration.md`](docs/configuration.md)：Provider、环境变量、项目配置和沙箱配置。
- [`memory.md`](docs/memory.md)：工作记忆、长期记忆和自动 Dream。
- [`skills.md`](docs/skills.md)：Skill 的目录格式、发现方式和调用流程。
- [`sandbox.md`](docs/sandbox.md)：Shell 隔离模式和文件系统边界。

### `averune/`

项目的核心 Python 包，包含运行时、主循环、模型适配、工具、记忆、TUI 和评测代码。详细结构见下一节。

### `release/`

存放 v3 版本的发布材料，不直接参与 Averune 的运行。

`release/v3/` 中主要包括：

- `CHANGELOG.md`：v3 版本变更记录。
- `README.md`：发布材料入口。
- `REVIEW.md`：架构评审和项目介绍材料。
- `TESTING.md`：发布测试范围。
- `learning/`：按模块组织的源码学习教程和架构图。
- `testing/`：测试设计、执行记录和人工场景清单。

如果要系统学习源码，可以从 [`release/v3/learning/00-reading-map.md`](release/v3/learning/00-reading-map.md) 开始。

### `scripts/`

存放测试之外的实验和验收脚本，主要包括：

- 真实业务场景自测。
- 上下文成本实验。
- 大规模任务实验。
- Provider 对比实验。
- 长会话恢复指标收集。
- LLM Handoff 验证。
- v3 人工场景发布门禁。

可以把这个目录理解为 Averune 的“实验室和发布流水线”。

### `tests/`

包含单元测试、集成测试、架构约束测试和验收测试，覆盖：

- Runtime 和 Engine 主循环。
- Context、Compact 和 Handoff。
- Memory 和 Dream。
- 工具参数、权限和安全策略。
- Shell 沙箱。
- Worker、Plan Mode 和 Todo Ledger。
- Session、Run 和 Evidence。
- Provider 错误处理。
- TUI 和 Slash Command。
- Benchmark、Metrics 和发布烟雾测试。

`tests/fixtures/` 中是专门给测试使用的模拟仓库和输入数据，例如多文件重构、依赖升级、配置迁移、Debug 场景以及 Dream 记忆样例。这些文件不是 Averune 的核心业务代码。

## 三、`averune/` 源码结构

```text
averune/
|-- commands/       # Slash Command 注册、解析和分发
|-- config/         # 配置与 Provider Profile 加载
|-- core/           # Runtime、Engine、上下文、状态和治理
|-- evaluation/     # Benchmark、指标和运行证据评测
|-- features/       # Memory、Skills、Sandbox 等高级能力
|-- providers/      # 大模型 API 协议适配
|-- tools/          # 模型可以申请调用的工具
|-- tui/            # Textual 终端图形界面
|-- cli.py          # CLI、REPL 和 Runtime 装配入口
|-- testing.py      # 测试用模型 Client
|-- __main__.py     # `python -m averune` 入口
`-- __init__.py     # Python 包导出
```

### `averune/core/`：控制和状态中枢

这是项目最核心的目录，可以按下面几组理解。

#### Runtime 和 Agent 主循环

- `runtime.py`：定义 `Averune` 主对象，装配模型、工具、记忆、Session、权限、ContextManager、WorkerManager 等组件。
- `engine.py`：一次用户请求的主循环，负责构建 Prompt、调用模型、执行工具、处理停止条件并写入报告。
- `engine_helpers.py`：工具执行后处理、Provider 重试、受限运行收口等辅助逻辑。
- `model_output.py`：把模型文本解析为工具调用、最终回答或重试指令。
- `model_router.py`：管理当前使用的模型 Client。
- `model_errors.py`：处理 Provider 或模型错误时的运行收口。

#### 上下文治理

- `context_manager.py`：组装发给模型的 Prompt，并处理预算和裁剪顺序。
- `context_sections.py`：定义 Prompt 中不同 Section 的结构。
- `context_usage.py`：估算 Token 和上下文用量。
- `context_pressure.py`：判断当前上下文压力。
- `context_retention.py`：决定哪些内容应该继续保留。
- `context_replacements.py`：处理上下文内容替换。
- `context_handoff.py`：长任务或模型切换时的信息交接。
- `context_orchestrator.py`：协调上下文预算、压缩、替换和交接策略。
- `context_report.py`：生成上下文使用报告。
- `context_budget_summary.py`：生成上下文预算摘要。
- `compact.py`、`compact_summary.py`：把早期对话压缩为摘要。
- `turn_history.py`：渲染历史消息、裁剪尾部并折叠重复文件读取。
- `content_blocks.py`：统一不同类型的消息内容块。

这一组模块解决的是：任务运行很多轮之后，哪些信息应该继续交给模型，哪些可以摘要、替换或丢弃。

#### 工具、权限和安全边界

- `tool_executor.py`：所有工具执行的统一入口。
- `tool_policy.py`：例如写入前必须读取、搜索优先使用专用工具等行为策略。
- `tool_profiles.py`：定义 Default、Plan、Readonly、Worker 等模式允许使用的工具。
- `tool_repetition.py`：防止模型重复调用同一个工具形成死循环。
- `tool_result_artifacts.py`：把较大的工具结果保存为 Artifact。
- `permissions.py`：处理审批策略、Plan Mode 限制和 Worker 写入范围。
- `workspace.py`：管理仓库根目录、路径安全、忽略目录和工作区信息。
- `runtime_secrets.py`：识别并脱敏 Trace 或 Report 中的敏感信息。

工具执行通常会经过以下流程：

```text
工具查找
  -> 参数和路径校验
  -> 权限判断
  -> 行为策略检查
  -> 重复调用检查
  -> 执行工具
  -> 记录结果、影响路径和 Trace
```

#### Session、任务状态和运行证据

- `session_store.py`：保存、加载和列出 Session。
- `session_events.py`：Session 事件总线和 JSONL 事件写入。
- `session_lifecycle.py`：创建、清理和恢复 Session。
- `run_store.py`：保存每次请求对应的 Run 目录、Trace、Report 和 Artifact。
- `task_state.py`：保存单次请求的状态机快照、步骤和停止原因。
- `runtime_checkpoints.py`：创建和验证断点恢复状态。
- `runtime_events.py`：构造统一的运行事件。
- `runtime_consumers.py`：配置运行事件消费者。
- `artifacts.py`：运行产物的数据结构和辅助逻辑。
- `evidence_summaries.py`：生成运行证据摘要。

Averune 会把这些数据写入工作区下的 `.averune/`，使任务不仅有最终回答，还可以复盘模型调用、工具动作和停止原因。

#### 完成度治理和结果验证

- `final_readiness.py` 及 `final_readiness_*.py`：最终回答前检查任务是否真正完成。
- `completion_governance.py`：决定任务应以成功、受限、停止或阻断方式结束。
- `before_final_hooks.py`：执行最终回答前的 Hook。
- `verification.py`：验证任务执行结果。
- `governance.py`：治理相关的公共结构和规则。
- `turn_transitions.py`：记录 Turn 内部的状态迁移。

这组模块主要避免 Agent 在测试未运行、工具仍有错误或任务尚未完成时过早输出最终答案。

#### Worker、Plan 和 Todo

- `worker_manager.py`：管理子 Agent 的创建、继续、停止和通知。
- `worker_runtime.py`：为子 Agent 构造带边界的 Runtime。
- `worker_execution.py`：在线程中执行 Worker 任务并写回结果。
- `worker_notifications.py`：把 Worker 状态渲染成主 Agent 可消费的通知。
- `worker_artifacts.py`：收集 Worker 的 Run、Report 和 Artifact。
- `plan_mode.py`：管理 Plan Mode 及其写入边界。
- `todo_ledger.py`：维护当前 Session 的 Todo 账本。

#### 多模态能力

- `media.py`、`media_history.py`：管理媒体输入及其历史。
- `vision.py`：处理图片内容和视觉模型输入。

### `averune/tools/`：模型能够申请执行的动作

这个目录可以理解为 Agent 的“手”。

- `registry.py`：注册内置工具，是模型能力的显式白名单。
- `schemas.py`：使用 Pydantic 定义工具参数并生成校验错误。
- `base.py`：定义注册工具和工具结果的基础类型。
- `agents.py`：启动子 Agent、发送消息和停止 Worker。
- `ask_user.py`：让 Agent 向用户反向提问。
- `plan.py`：进入或退出 Plan Mode。
- `todos.py`：新增、查询和更新 Todo。
- `media.py`：图片检查等媒体工具。

基础工具包括文件列表、文件读取、搜索、Shell、写文件、Patch 和图片检查等。

`tools/` 定义“有哪些动作”，`core/tool_executor.py` 则决定“动作是否允许执行、怎样执行以及怎样记录”。

### `averune/providers/`：模型协议适配层

- `base.py`：统一模型返回结果和调用接口。
- `clients.py`：实现 OpenAI-compatible 和 Anthropic-compatible 请求协议。
- `errors.py`：统一 Provider 错误、错误元数据和 URL 脱敏。
- `runtime.py`：Provider 运行时辅助逻辑。

这一层让 Engine 不必关心底层使用的是 OpenAI、Anthropic、DeepSeek 还是其他兼容服务。

### `averune/features/`：可插拔高级能力

#### Memory

- `memory.py`：工作记忆、Daily Log、Durable Topic、检索、提升和 Auto-Dream。
- `memory_lint.py`：检查长期记忆内容质量。
- `memory_quarantine.py`：隔离包含风险或质量不合格的记忆。

记忆的主要生命周期是：

```text
当前 Session 工作记忆
        |
        v
     Daily Log
        |
        v
    Dream 整理
        |
        v
长期 Durable Topics
```

#### Skills

- `skills.py`：发现并解析 `SKILL.md`。
- `skills_bundled.py`：定义内置 Skill。
- `skills_runtime.py`：执行 Skill 调用流程。

#### Sandbox

`features/sandbox/` 负责 Shell 隔离：

- `config.py`：Sandbox 模式、后端和文件系统配置。
- `runner.py`：通过隔离后端或普通 Shell 执行命令。
- `checker.py`：检查 Sandbox 后端是否可用。
- `command_matcher.py`：匹配需要排除或特殊处理的命令。

### `averune/config/`：配置加载

负责统一读取 `.env`、`.averune.toml`、全局配置、环境变量和 CLI Override，并解析 Provider Profile、API Key、Endpoint、模型名和 Sandbox 设置。

配置优先级从低到高通常是：

```text
代码默认值
  < 全局配置
  < 项目 .averune.toml
  < 环境变量
  < CLI 参数
```

### `averune/commands/`：Slash Command

`slash.py` 负责注册、解析和分发 `/help`、`/skills`、`/memory`、`/plan`、`/compact`、`/resume` 等命令。

Slash Command 和模型工具的区别是：

- Slash Command 是用户直接发出的运行时控制命令。
- Tool 是模型在处理任务时申请执行的外部动作。

### `averune/tui/`：终端图形界面

该目录基于 Textual 实现：

- `main.py`：TUI 命令入口。
- `app.py`：主 Textual 应用，调用 Runtime 并渲染运行事件。
- `widgets.py`：聊天记录、工具卡片、输入框、状态栏和确认弹窗等组件。

TUI、REPL 和 One-shot 模式最终使用同一套 Averune Runtime。

### `averune/evaluation/`：评测和运行证据

- `evaluator.py`：运行固定 Benchmark、Fixture 和 Verifier。
- `metrics.py`：聚合并输出评测指标。
- `context_cost.py`：评估上下文使用成本。
- `dream_quality.py`：评估 Dream 长期记忆整理质量。
- `memory_agent_eval.py`：执行 Memory Agent 评测。
- `harnessbench.py`：Agent Harness 基准评测。
- `run_evidence.py`：检查 Run 证据是否完整。

这里评估的不只是最终答案，还会检查工具使用、权限边界、运行状态、Artifact 和上下文成本。

### `averune/` 直属文件

- `cli.py`：解析 CLI 参数，选择 TUI、REPL 或 One-shot 模式，并完成 Runtime 装配。
- `testing.py`：提供 `ScriptedModelClient` 等测试辅助能力，使测试不依赖真实模型 API。
- `__main__.py`：支持通过 `python -m averune` 启动。
- `__init__.py`：定义 Python 包的公开导出。

## 四、根目录配置文件

- [`README.md`](README.md)：项目定位、安装、配置和日常使用方式。
- [`pyproject.toml`](pyproject.toml)：包名、版本、Python 依赖、命令行入口和 Pytest 配置。
- [`.averune.toml.example`](.averune.toml.example)：项目级 Provider 配置模板。
- [`.env.example`](.env.example)：环境变量模板。
- [`.gitignore`](.gitignore)：Git 忽略规则。
- [`install.sh`](install.sh)：一键安装脚本。

## 五、快速记忆

只需要记住下面这张目录地图：

```text
core        控制、状态、上下文和治理
tools       模型能够申请执行的动作
features    Memory、Skills、Sandbox 等高级能力
providers   对接不同大模型协议
config      加载和合并配置
commands    用户输入的 Slash Command
tui         终端图形界面
evaluation  Benchmark、指标和运行证据
tests       自动化测试和场景夹具
scripts     实验、指标收集和发布门禁
docs        面向使用者的专题文档
release     v3 发布、评审和源码学习资料
assets      文档图片资源
```

推荐的源码阅读顺序是：

1. `averune/cli.py`
2. `averune/core/runtime.py`
3. `averune/core/engine.py`
4. `averune/core/context_manager.py`
5. `averune/core/model_output.py`
6. `averune/core/tool_executor.py`
7. `averune/tools/registry.py`
8. `averune/providers/clients.py`
9. `averune/features/memory.py`
10. 对照相应的 `tests/test_*.py` 阅读行为约束
