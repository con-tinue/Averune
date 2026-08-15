"""Agent runtime state and composition.

Averune owns session state, workspace context, memory, checkpoints, and persistence.
The turn control loop lives in core.engine; tool execution and model-output
parsing live in focused helper modules.
"""

import json
import os
import textwrap
import uuid
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..features import memory as memorylib, skills as skillslib
from ..features.sandbox import SandboxConfig, SandboxRunner
from .compact import CompactManager
from .context_manager import ContextManager
from .context_orchestrator import ContextOrchestrator
from .engine import Engine
from . import model_output, tool_executor
from .model_router import ModelClientRouter
from .plan_mode import PlanModeController
from .permissions import PermissionChecker
from .run_store import RunStore
from .runtime_consumers import default_runtime_consumers
from .runtime_checkpoints import RuntimeCheckpointsMixin
from .runtime_events import build_runtime_event
from .runtime_secrets import REDACTED_VALUE, RuntimeSecretsMixin
from .session_events import SessionEventBus
from .session_lifecycle import clear_runtime_session, resume_runtime_session
from .session_store import SessionStore as SessionStore  # noqa: F401
from .tool_repetition import is_repeated_tool_call
from .tool_profiles import build_tool_profiles
from .todo_ledger import TodoLedger
from .turn_history import TurnHistoryBuilder
from .worker_manager import WorkerManager
from ..tools import registry as toolkit
from .workspace import MAX_HISTORY, WorkspaceContext, clip, now

DEFAULT_SHELL_ENV_ALLOWLIST = (
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LOGNAME",
    "PATH",
    "PWD",
    "SHELL",
    "TERM",
    "TMPDIR",
    "TMP",
    "TEMP",
    "USER",
)
DEFAULT_FEATURE_FLAGS = dict(memory=True, relevant_memory=True, context_reduction=True, prompt_cache=True)
CHECKPOINT_SCHEMA_VERSION = "phase1-v1"
CHECKPOINT_NONE_STATUS = "no-checkpoint"
CHECKPOINT_FULL_VALID_STATUS = "full-valid"
CHECKPOINT_PARTIAL_STALE_STATUS = "partial-stale"
CHECKPOINT_WORKSPACE_MISMATCH_STATUS = "workspace-mismatch"
CHECKPOINT_SCHEMA_MISMATCH_STATUS = "schema-mismatch"

@dataclass
class PromptPrefix:
    # prefix 除了文本本身，还带一小份元数据，
    # 这样 runtime 才能明确判断 prefix 是否可以复用。
    text: str
    hash: str
    workspace_fingerprint: str
    tool_signature: str
    built_at: str


class Averune(RuntimeSecretsMixin, RuntimeCheckpointsMixin):  # Averune 的主运行时对象，统一管理模型、工具、状态和持久化。
    def __init__(  # 创建并装配一个可以立即执行任务的 Agent Runtime。
        self,  # 当前正在初始化的 Averune 实例。
        model_client,  # 负责向大模型发送请求并接收回复的客户端。
        workspace,  # 当前代码仓库的目录、分支、状态和项目文档快照。
        session_store,  # 负责保存和加载会话 JSON 的存储对象。
        session=None,  # 已有会话数据；为空时创建一个新会话。
        run_store=None,  # 单次任务运行证据的存储对象；为空时使用默认目录。
        approval_policy="ask",  # 危险工具的审批方式：询问、自动允许或永不允许。
        max_steps=50,  # 一次任务最多允许进行多少轮模型与工具交互。
        max_new_tokens=8192,  # 模型每次回复最多可以生成多少 Token。
        depth=0,  # 当前 Agent 的嵌套层级，主 Agent 为 0。
        max_depth=1,  # 允许创建子 Agent 的最大嵌套层级。
        read_only=False,  # 是否进入只读模式，禁止修改工作区。
        shell_env_allowlist=None,  # Shell 命令可以继承的环境变量白名单。
        secret_env_names=None,  # 需要从日志和报告中隐藏值的敏感变量名。
        feature_flags=None,  # 用来开启或关闭记忆、上下文压缩等功能的开关。
        write_scope=None,  # Agent 被允许写入的目录范围。
        memory_dir=None,  # 长期记忆文件的保存目录。
        auto_dream=True,  # 是否自动整理并沉淀长期记忆。
        dream_interval_hours=24.0,  # 两次自动记忆整理之间的时间间隔。
        dream_min_sessions=5,  # 触发自动记忆整理前需要积累的会话数量。
        model_client_factory=None,  # 创建新模型客户端的工厂，主要供子 Agent 使用。
        model_client_router=None,  # 根据任务或 Skill 选择模型客户端的路由器。
        sandbox_config=None,  # Shell 沙箱的模式、后端和文件访问配置。
        ask_user_callback=None,  # Agent 需要澄清问题时调用的用户输入函数。
        allowed_tools=None,  # 当前 Runtime 允许注册给模型使用的工具名单。
        final_readiness_mode="warn",  # 输出最终回答前采用的完成度检查方式。
        before_final_hooks=None,  # 最终回答输出前需要依次执行的扩展钩子。
    ):
        self.model_client = model_client  # 保存主模型客户端，Engine 会通过它调用模型。
        self.model_client_factory = model_client_factory  # 保存客户端工厂，便于为子 Agent 创建独立客户端。
        self.model_client_router = model_client_router or ModelClientRouter(model_client)  # 保存模型路由器，未传入时为主模型创建默认路由器。
        self.abort_requested = False  # 标记用户是否请求终止当前任务，初始状态为未终止。
        self.ask_user_callback = ask_user_callback  # 保存向用户提问并获取回答的交互入口。
        self.sandbox_config = sandbox_config or SandboxConfig()  # 保存沙箱配置，未传入时使用默认配置。
        self.sandbox_runner = SandboxRunner(  # 创建真正负责执行 Shell 命令的沙箱运行器。
            self.sandbox_config,  # 把上面确定的沙箱配置交给运行器。
            emit_event=lambda event, payload: self.session_event_bus.emit(  # 将沙箱事件转发到当前 Session 的事件流。
                event, payload  # event 是事件名，payload 是事件携带的详细信息。
            ),
        )
        self.workspace = workspace  # 保存工作区快照，供 Prompt、工具和报告读取仓库信息。
        self.root = Path(workspace.repo_root)  # 把仓库根目录转成 Path，方便后续安全拼接文件路径。
        self.session_store = session_store  # 保存会话存储器，负责会话的读写和查找。
        self.approval_policy = approval_policy  # 保存危险操作的审批策略。
        self.max_steps = max_steps  # 保存一次任务允许执行的最大步骤数。
        self.max_new_tokens = max_new_tokens  # 保存单次模型输出的 Token 上限。
        self.depth = depth  # 保存当前 Agent 所处的嵌套层级。
        self.max_depth = max_depth  # 保存子 Agent 可以继续嵌套的最大层级。
        self.read_only = read_only  # 保存只读状态，权限检查器会据此禁止写操作。
        self.shell_env_allowlist = tuple(  # 把 Shell 环境变量白名单统一保存成不可变元组。
            shell_env_allowlist or DEFAULT_SHELL_ENV_ALLOWLIST  # 未传入白名单时使用系统预设的安全名单。
        )
        self.secret_env_names = {str(name).upper() for name in (secret_env_names or ())}  # 统一将敏感变量名转成大写集合，便于稳定匹配和脱敏。
        if isinstance(write_scope, str):  # 如果调用方只传入一个目录字符串，先转换成列表。
            write_scope = [write_scope]  # 统一写入范围的数据结构，方便下面批量清洗。
        self.write_scope = tuple(  # 保存清洗后的可写目录范围。
            str(path) for path in (write_scope or ()) if str(path).strip()  # 去掉空路径，并把所有路径统一转成字符串。
        )
        self.feature_flags = dict(DEFAULT_FEATURE_FLAGS)  # 复制默认功能开关，避免不同实例共享同一个字典。
        if feature_flags:  # 如果调用方提供了功能开关，就用它覆盖默认值。
            self.feature_flags.update(  # 把用户指定的开关合并到当前实例配置中。
                {str(key): bool(value) for key, value in feature_flags.items()}  # 统一开关名称为字符串、开关值为布尔值。
            )
        self.memory_dir = self._resolve_memory_dir(memory_dir)  # 确定长期记忆最终应该保存到哪个目录。
        memorylib.ensure_memory_dir(self.memory_dir)  # 确保记忆目录及基础文件已经存在。
        self.auto_dream = bool(auto_dream)  # 保存是否启用自动长期记忆整理。
        self.dream_interval_hours = float(dream_interval_hours)  # 保存自动整理记忆的时间间隔。
        self.dream_min_sessions = int(dream_min_sessions)  # 保存触发自动整理前需要积累的会话数。
        self.allowed_tools = self._normalize_allowed_tools(allowed_tools)  # 清洗并保存允许提供给模型的工具名单。
        self.final_readiness_mode = str(final_readiness_mode or "warn")  # 保存最终回答完成度检查模式。
        self.before_final_hooks = tuple(before_final_hooks or ())  # 保存最终回答前需要执行的钩子列表。
        self.run_store = run_store or RunStore(  # 保存 Run 存储器，未传入时创建默认存储器。
            Path(workspace.repo_root) / ".averune" / "runs"  # 默认把每次任务的 Trace 和 Report 存在仓库内。
        )
        self.session = session or {  # 使用传入的旧会话，或者创建一个结构完整的新会话。
            "id": datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],  # 生成由时间和随机字符组成的唯一会话 ID。
            "created_at": now(),  # 记录当前会话的创建时间。
            "workspace_root": workspace.repo_root,  # 记录这个会话属于哪个代码仓库。
            "history": [],  # 保存用户、模型和工具产生的历史消息。
            "memory": memorylib.default_memory_state(),  # 创建当前会话的初始工作记忆。
        }
        self._ensure_session_shape()  # 补齐旧 Session 可能缺少的新字段，保证后续代码可以安全读取。
        self.session_event_bus = SessionEventBus(  # 创建会话事件总线，把运行过程持续写入 JSONL。
            self.session["id"],  # 指定事件所属的会话 ID。
            self.session_store.event_path(self.session["id"]),  # 指定当前会话事件文件的保存路径。
            redact=self.redact_artifact,  # 写事件前调用脱敏函数，避免密钥进入日志。
        )
        if (  # 判断事件文件是不是刚创建或仍为空。
            not self.session_event_bus.path.exists()  # 事件文件尚不存在，说明这是第一次启动该会话。
            or self.session_event_bus.path.stat().st_size == 0  # 事件文件为空，也需要写入初始事件。
        ):
            self.session_event_bus.emit(  # 记录当前会话已经开始。
                "session_started", {"workspace_root": workspace.repo_root}  # 事件中写入会话对应的工作区。
            )
        self.plan_mode = PlanModeController(self)  # 创建 Plan Mode 控制器，管理计划文件和模式切换。
        self.engine = Engine(self)  # 创建任务主循环，负责模型调用、工具执行和最终回答。
        self.memory = memorylib.LayeredMemory(  # 创建分层记忆对象，统一管理会话记忆和长期记忆。
            self.session.setdefault("memory", memorylib.default_memory_state()),  # 读取 Session 中的记忆，缺失时补上默认结构。
            workspace_root=self.root,  # 告诉记忆系统当前仓库根目录。
        )
        self.session["memory"] = self.memory.to_dict()  # 把规范化后的记忆结构同步回 Session 字典。
        self.self_authored_file_freshness = {}  # 记录 Agent 自己写入文件后的新鲜度，避免不必要的重复读取限制。
        self.todo_ledger = TodoLedger(self)  # 创建当前会话的待办事项账本。
        self.worker_manager = WorkerManager(self)  # 创建子 Agent 管理器，负责 Worker 生命周期和通知。
        self.skills = skillslib.discover_skills(self.root)  # 查找内置、用户级和项目级 Skills。
        self.tools = self._apply_tool_allowlist(self.build_tools())  # 构建工具注册表，并按允许名单进行过滤。
        self.tool_profiles = build_tool_profiles(self.tools)  # 根据工具注册表生成 Default、Plan、Readonly 等工具配置。
        self._active_tool_profile_name = (  # 根据当前运行状态确定初始工具配置名称。
            "plan"  # Plan Mode 只开放计划阶段允许使用的工具。
            if self.runtime_mode == "plan"  # 当前 Session 已经处于 Plan Mode 时选择 plan。
            else "readonly"  # 不在 Plan Mode 但处于只读状态时选择 readonly。
            if self.read_only  # 根据只读开关判断是否禁止修改类工具。
            else "default"  # 其他普通情况使用默认工具配置。
        )
        self.permission_checker = PermissionChecker(self)  # 创建权限检查器，统一判断工具是否允许执行。
        self.prefix_state = self.build_prefix()  # 构建稳定 Prompt 前缀及其缓存元数据。
        self.prefix = self.prefix_state.text  # 保存真正会发送给模型的 Prompt 前缀文本。
        self.current_turn_id = ""  # 保存当前对话轮次 ID，尚未开始任务时为空。
        self.current_run_id = ""  # 保存当前运行 ID，尚未开始任务时为空。
        self._trace_seq = 0  # 保存 Trace 事件递增序号，保证事件顺序可追踪。
        self._last_trace_span_id = {}  # 保存每类 Trace 最近使用的 Span ID。
        self.turn_history = TurnHistoryBuilder(self)  # 创建历史构建器，负责裁剪和渲染多轮对话。
        self.compact_manager = CompactManager(self)  # 创建上下文压缩管理器，负责把旧历史整理成摘要。
        self.runtime_consumers = default_runtime_consumers()  # 加载默认运行事件消费者。
        self.context_manager = ContextManager(  # 创建 Prompt 上下文管理器，负责预算、分区和裁剪。
            self,  # 将当前 Runtime 交给上下文管理器读取 Session、Memory 和 Skills。
            context_window=int(getattr(self.model_client, "context_window", 0) or 0),  # 从模型客户端读取可用上下文窗口大小。
        )
        self.context_orchestrator = ContextOrchestrator(self)  # 创建上下文编排器，协调压缩、替换和 Handoff。
        self.resume_state = self.evaluate_resume_state()  # 检查旧 Session、Checkpoint 和工作区是否仍可安全恢复。
        self.session_path = self.session_store.save(self.session)  # 立即保存初始 Session，并记录正式文件路径。
        self.current_task_state = None  # 当前任务状态；没有运行任务时为空。
        self.current_run_dir = None  # 当前 Run 的证据目录；没有运行任务时为空。
        self.last_prompt_metadata = {}  # 保存最近一次 Prompt 构建产生的预算和上下文元数据。
        self.last_completion_metadata = {}  # 保存最近一次模型请求的 Token、缓存和重试元数据。
        self.last_durable_promotions = []  # 保存最近被提升为长期记忆的内容。
        self.last_durable_rejections = []  # 保存最近被拒绝写入长期记忆的内容及原因。
        self.last_durable_superseded = []  # 保存最近被新记忆替代的旧内容。
        self.last_memory_maintenance = memorylib.default_memory_maintenance_audit(  # 创建最近一次记忆维护的初始审计记录。
            auto_dream=self.auto_dream  # 在审计记录中写入 Auto-Dream 是否开启。
        )
        self.last_dream_changed_files = []  # 保存最近一次 Dream 修改过的记忆文件。
        self._memory_maintenance_thread = None  # 保存后台记忆整理线程，尚未启动时为空。
        self._last_tool_result_metadata = {}  # 保存最近一次已完成工具调用的附加元数据。
        self._pending_tool_result_metadata = {}  # 暂存正在处理、尚未正式提交的工具结果元数据。
        self._last_prefix_refresh = {  # 记录最近一次刷新 Prompt 前缀时发生了哪些变化。
            "workspace_changed": False,  # 表示工作区指纹是否发生变化。
            "prefix_changed": False,  # 表示最终 Prompt 前缀文本是否发生变化。
        }

    @classmethod
    def from_session(cls, model_client, workspace, session_store, session_id, **kwargs):
        return cls(
            model_client=model_client,
            workspace=workspace,
            session_store=session_store,
            session=session_store.load(session_id),
            **kwargs,
        )

    def _resolve_memory_dir(self, memory_dir):
        if memory_dir:
            path = Path(memory_dir).expanduser()
            path = path if path.is_absolute() else self.root / path
        else:
            path = self.root / ".averune" / "memory"
        resolved = path.resolve()
        if os.path.commonpath([str(self.root), str(resolved)]) != str(self.root):
            raise ValueError(f"memory_dir must stay inside workspace: {memory_dir}")
        return resolved

    def _ensure_session_shape(self):
        self.session.setdefault("history", [])
        self.session.setdefault("memory", memorylib.default_memory_state())
        checkpoints = self.session.setdefault("checkpoints", {})
        if not isinstance(checkpoints, dict):
            checkpoints = {}
            self.session["checkpoints"] = checkpoints
        checkpoints.setdefault("current_id", "")
        checkpoints.setdefault("items", {})
        runtime_identity = self.session.setdefault("runtime_identity", {})
        if not isinstance(runtime_identity, dict):
            self.session["runtime_identity"] = {}
        resume_state = self.session.setdefault("resume_state", {})
        if not isinstance(resume_state, dict):
            self.session["resume_state"] = {}
        runtime_mode = self.session.setdefault("runtime_mode", {"mode": "default"})
        if not isinstance(runtime_mode, dict):
            self.session["runtime_mode"] = {"mode": "default"}

    def current_runtime_identity(self):
        return {
            "session_id": self.session.get("id", ""),
            "cwd": str(self.root),
            "model": str(getattr(self.model_client, "model", "")),
            "model_client": self.model_client.__class__.__name__,
            "approval_policy": self.approval_policy,
            "read_only": bool(self.read_only),
            "max_steps": int(self.max_steps),
            "max_new_tokens": int(self.max_new_tokens),
            "feature_flags": dict(self.feature_flags),
            "shell_env_allowlist": list(self.shell_env_allowlist),
            "workspace_fingerprint": getattr(
                getattr(self, "prefix_state", None),
                "workspace_fingerprint",
                self.workspace.fingerprint(),
            ),
            "tool_signature": self.tool_signature(),
        }

    def checkpoint_state(self):
        self._ensure_session_shape()
        return self.session["checkpoints"]

    def current_checkpoint(self):
        state = self.checkpoint_state()
        checkpoint_id = str(state.get("current_id", "")).strip()
        if not checkpoint_id:
            return None
        return state.get("items", {}).get(checkpoint_id)

    def invalidate_stale_memory(self):
        invalidated = self.memory.invalidate_stale_file_summaries()
        self.session["memory"] = self.memory.to_dict()
        return invalidated

    def evaluate_resume_state(self):
        previous_resume_state = dict(self.session.get("resume_state", {}) or {})
        invalidated = self.invalidate_stale_memory()
        checkpoint = self.current_checkpoint()
        status = CHECKPOINT_NONE_STATUS
        stale_paths = list(invalidated)
        mismatch_fields = []
        if checkpoint:
            if checkpoint.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
                status = CHECKPOINT_SCHEMA_MISMATCH_STATUS
            else:
                for item in checkpoint.get("key_files", []):
                    path = str(item.get("path", "")).strip()
                    if not path:
                        continue
                    expected = item.get("freshness")
                    current = memorylib.file_freshness(path, self.root)
                    if expected != current and path not in stale_paths:
                        stale_paths.append(path)
                saved_identity = dict(
                    checkpoint.get("runtime_identity", {})
                    or self.session.get("runtime_identity", {})
                    or {}
                )
                current_identity = self.current_runtime_identity()
                identity_keys = (
                    "cwd",
                    "model",
                    "model_client",
                    "approval_policy",
                    "read_only",
                    "max_steps",
                    "max_new_tokens",
                    "feature_flags",
                    "shell_env_allowlist",
                    "workspace_fingerprint",
                    "tool_signature",
                )
                for key in identity_keys:
                    if key not in saved_identity:
                        continue
                    if saved_identity.get(key) != current_identity.get(key):
                        mismatch_fields.append(key)
                mismatch_fields.sort()
                if stale_paths:
                    status = CHECKPOINT_PARTIAL_STALE_STATUS
                elif mismatch_fields:
                    status = CHECKPOINT_WORKSPACE_MISMATCH_STATUS
                else:
                    status = CHECKPOINT_FULL_VALID_STATUS

        resume_state = {
            "status": status,
            "stale_paths": stale_paths,
            "runtime_identity_mismatch_fields": mismatch_fields,
            "stale_summary_invalidations": max(
                len(invalidated),
                int(previous_resume_state.get("stale_summary_invalidations", 0))
                if status == CHECKPOINT_PARTIAL_STALE_STATUS
                else 0,
            ),
        }
        self.session["resume_state"] = resume_state
        self.session["runtime_identity"] = self.current_runtime_identity()
        return resume_state

    def render_checkpoint_text(self):
        checkpoint = self.current_checkpoint()
        if not checkpoint:
            return ""
        lines = [
            "Task checkpoint:",
            f"- Resume status: {self.resume_state.get('status', CHECKPOINT_NONE_STATUS)}",
            f"- Current goal: {checkpoint.get('current_goal', '-') or '-'}",
            f"- Current blocker: {checkpoint.get('current_blocker', '-') or '-'}",
            f"- Next step: {checkpoint.get('next_step', '-') or '-'}",
        ]
        key_files = [
            str(item.get("path", "")).strip()
            for item in checkpoint.get("key_files", [])
            if str(item.get("path", "")).strip()
        ]
        lines.append(f"- Key files: {', '.join(key_files) or '-'}")
        if checkpoint.get("completed"):
            lines.append(
                "- Completed: "
                + " | ".join(str(item) for item in checkpoint.get("completed", []))
            )
        if checkpoint.get("excluded"):
            lines.append(
                "- Excluded: "
                + " | ".join(str(item) for item in checkpoint.get("excluded", []))
            )
        if self.resume_state.get("stale_paths"):
            lines.append(
                "- Stale paths: " + ", ".join(self.resume_state["stale_paths"])
            )
        summary = str(checkpoint.get("summary", "")).strip()
        if summary:
            lines.append(f"- Summary: {summary}")
        return "\n".join(lines)

    @staticmethod
    def remember(bucket, item, limit):
        if not item:
            return
        if item in bucket:
            bucket.remove(item)
        bucket.append(item)
        del bucket[:-limit]

    def build_tools(self):
        return toolkit.build_tool_registry(self)

    @staticmethod
    def _normalize_allowed_tools(allowed_tools):
        if allowed_tools is None:
            return None
        normalized = tuple(str(name).strip() for name in allowed_tools)
        if not normalized or any(not name for name in normalized):
            raise ValueError("allowed_tools must be a non-empty sequence of tool names")
        return normalized

    def _apply_tool_allowlist(self, tools):
        if self.allowed_tools is None:
            return tools
        unknown = [name for name in self.allowed_tools if name not in tools]
        if unknown:
            raise ValueError(f"unknown allowed tool: {', '.join(unknown)}")
        allowed = set(self.allowed_tools)
        return {name: tool for name, tool in tools.items() if name in allowed}

    @property
    def active_tool_profile(self):
        return self.tool_profiles[self._active_tool_profile_name]

    def set_tool_profile(self, name):
        if name not in self.tool_profiles:
            raise ValueError(f"unknown tool profile: {name}")
        self._active_tool_profile_name = name

    def available_tools(self):
        profile = self.active_tool_profile
        return {name: tool for name, tool in self.tools.items() if profile.allows(name)}

    def tool_signature(self):
        payload = []
        for name in sorted(self.available_tools()):
            tool = self.available_tools()[name]
            payload.append(
                {
                    "name": name,
                    "schema": tool["schema"],
                    "risky": tool["risky"],
                    "description": tool["description"],
                }
            )
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def build_prefix(self):
        tool_lines = []
        for name, tool in self.available_tools().items():
            fields = ", ".join(
                f"{key}: {value}" for key, value in tool["schema"].items()
            )
            risk = "approval required" if tool["risky"] else "safe"
            tool_lines.append(f"- {name}({fields}) [{risk}] {tool['description']}")
        tool_text = "\n".join(tool_lines)
        examples = "\n".join(
            [
                '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
                '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":80}}</tool>',
                '<tool name="write_file" path="binary_search.py"><content>def binary_search(nums, target):\n    return -1\n</content></tool>',
                '<tool name="patch_file" path="binary_search.py"><old_text>return -1</old_text><new_text>return mid</new_text></tool>',
                '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest python -m pytest -q","timeout":20}}</tool>',
                '<tool>{"name":"agent","args":{"description":"Inspect auth","prompt":"Find auth entry points","subagent_type":"Explore"}}</tool>',
                "<final>Done.</final>",
            ]
        )
        # prefix 可以理解成 agent 的“工作手册”：
        # 它是谁、工具怎么调用、当前仓库是什么状态，都写在这里。
        text = textwrap.dedent(
            f"""\
            You are averune, a small local coding agent working inside a local repository.

            Rules:
            - Use tools instead of guessing about the workspace.
            - Return one or more <tool>...</tool> calls, or one <final>...</final>.
            - Tool calls must look like:
              <tool>{{"name":"tool_name","args":{{...}}}}</tool>
            - For write_file and patch_file with multi-line text, prefer XML style:
              <tool name="write_file" path="file.py"><content>...</content></tool>
            - Final answers must look like:
              <final>your answer</final>
            - Never invent tool results.
            - Keep answers concise and concrete.
            - If the path is clear, write or patch directly; for multi-file deliverables, batch related writes in one response or one shell script and do not read back files you just wrote.
            - Before writing tests for existing code, read the implementation first.
            - When writing tests, match the current implementation unless the user explicitly asked you to change the code.
            - New files should be complete and runnable, including obvious imports.
            - Do not repeat the same tool call with the same arguments if it did not help. Choose a different tool or return a final answer.
            - Required tool arguments must not be empty. Do not call read_file, write_file, patch_file, run_shell, or agent with args={{}}.
            - Use agent for bounded subagents. Explore is read-only; worker writes must stay inside write_scope.
            - Use send_message to continue an existing worker instead of spawning a fresh worker with missing context.
            - {skillslib.SKILL_FILE_CREATION_GUIDE}

            {self.runtime_mode_text()}

            Tools:
            {tool_text}

            Valid response examples:
            {examples}

            {self.workspace.text()}
            """
        ).strip()
        return PromptPrefix(
            text=text,
            hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            workspace_fingerprint=self.workspace.fingerprint(),
            tool_signature=self.tool_signature(),
            built_at=now(),
        )

    def _apply_prefix_state(self, prefix_state):
        self.prefix_state = prefix_state
        self.prefix = prefix_state.text

    def refresh_prefix(self, force=False):
        previous_hash = getattr(getattr(self, "prefix_state", None), "hash", None)
        previous_workspace_fingerprint = getattr(
            getattr(self, "prefix_state", None), "workspace_fingerprint", None
        )

        # 工作区事实相对稳定，所以这里按整体刷新；
        # 只有这些事实真的变化了，才重建完整 prefix。
        refreshed_workspace = WorkspaceContext.build(self.root)
        refreshed_workspace_fingerprint = refreshed_workspace.fingerprint()
        workspace_changed = (
            force or refreshed_workspace_fingerprint != previous_workspace_fingerprint
        )
        if workspace_changed:
            self.workspace = refreshed_workspace

        prefix_state = (
            self.build_prefix()
            if workspace_changed or force or previous_hash is None
            else self.prefix_state
        )
        prefix_changed = force or previous_hash != prefix_state.hash
        if prefix_changed:
            self._apply_prefix_state(prefix_state)

        self._last_prefix_refresh = {
            "workspace_changed": workspace_changed,
            "prefix_changed": prefix_changed,
        }
        return dict(self._last_prefix_refresh)

    def memory_text(self):
        return self.memory.render_memory_text()

    @property
    def runtime_mode(self):
        return str(
            self.session.get("runtime_mode", {}).get("mode", "default") or "default"
        )

    def runtime_mode_text(self):
        return self.plan_mode.prompt_text()

    def enter_plan_mode(self, topic, path=None):
        return self.plan_mode.enter(topic, path=path)

    def exit_plan_mode(self):
        return self.plan_mode.exit()

    def history_text(self):
        history = self.session["history"]
        if not history:
            return "- empty"

        lines = []
        seen_reads = set()
        recent_start = max(0, len(history) - 6)
        for index, item in enumerate(history):
            recent = index >= recent_start
            if item["role"] == "tool" and item["name"] == "read_file" and not recent:
                path = str(item["args"].get("path", ""))
                if path in seen_reads:
                    continue
                seen_reads.add(path)

            if item["role"] == "tool":
                limit = 900 if recent else 180
                lines.append(
                    f"[tool:{item['name']}] {json.dumps(item['args'], sort_keys=True)}"
                )
                lines.append(clip(item["content"], limit))
            else:
                limit = 900 if recent else 220
                lines.append(f"[{item['role']}] {clip(item['content'], limit)}")

        return clip("\n".join(lines), MAX_HISTORY)

    def feature_enabled(self, name):
        return bool(self.feature_flags.get(str(name), False))

    def prompt(self, user_message):
        prompt, _ = self._build_prompt_and_metadata(user_message)
        return prompt

    def record(self, item):
        self.session["history"].append(self.turn_history.enrich(item))
        self.session_path = self.session_store.save(self.session)

    def prompt_metadata(self, user_message, prompt):
        _, metadata = self._build_prompt_and_metadata(user_message)
        return metadata

    def _build_prompt_and_metadata(self, user_message):
        refresh = self.refresh_prefix()
        self.resume_state = self.evaluate_resume_state()
        snapshot = self.context_orchestrator.snapshot(user_message, prefix_refresh=refresh)
        result = self.context_orchestrator.build(snapshot)
        return result.prompt, result.metadata

    def compact_history(self, trigger="manual", keep_recent_turns=2, summary_mode="deterministic"):
        return self.compact_manager.compact(
            trigger=trigger, keep_recent_turns=keep_recent_turns, summary_mode=summary_mode
        )

    def durable_memory_index_text(self):
        return memorylib.load_memory_index_text(self.memory_dir)

    def remember_durable_note(self, text):
        path = memorylib.append_to_daily_log(self.memory_dir, text)
        if path:
            self.session_event_bus.emit(
                "memory_note_appended",
                {
                    "source": "slash_command",
                    "path": memorylib._agent_relative_path(self, path),
                    "chars": len(str(text).strip()),
                },
            )
        return path

    def memory_command_text(self):
        index = self.durable_memory_index_text()
        if index:
            return index
        return "No durable memories yet. Use /remember <text> and /dream to consolidate daily logs."

    def run_dream(self, quiet=False, session_ids=None):
        return memorylib.run_dream(self, quiet=quiet, session_ids=session_ids)

    def maintain_memory_after_turn(self, final_answer):
        return memorylib.maintain_memory_after_turn(self, final_answer)

    def wait_for_memory_maintenance(self, timeout=None):
        thread = self._memory_maintenance_thread
        if thread is None:
            return True
        thread.join(timeout=timeout)
        return not thread.is_alive()

    def emit_trace(self, task_state, event, payload=None):
        payload = self.redact_artifact(payload or {})
        for path in payload.get("affected_paths", []) or []:
            if path not in task_state.changed_paths:
                task_state.changed_paths.append(path)
        payload = build_runtime_event(self, task_state, event, payload)
        self.run_store.append_trace(task_state, payload)
        for consumer in self.runtime_consumers:
            try:
                consumer.handle(self, task_state, payload)
            except Exception as exc:
                error = {
                    "consumer": consumer.__class__.__name__,
                    "event": str(event),
                    "span_id": str(payload.get("span_id", "")),
                    "message": clip(str(exc), 200),
                    "critical": bool(getattr(consumer, "critical", False)),
                }
                task_state.evidence_summaries.setdefault("runtime_consumer_errors", []).append(error)
                if error["critical"]:
                    task_state.evidence_summaries.setdefault("consumer_errors", []).append(error)
        self.run_store.write_task_state(task_state)
        return payload
    def infer_next_step(self, task_state):
        if task_state.status == "completed":
            return "No next step recorded."
        if task_state.stop_reason == "step_limit_reached":
            return "Resume from the latest checkpoint and continue the task."
        if task_state.last_tool:
            return f"Decide the next action after {task_state.last_tool}."
        return "Continue the task from the latest checkpoint."

    def update_memory_after_tool(self, name, args, result):
        """把少量高价值工具结果沉淀到 working memory。

        为什么存在：
        并不是每个工具结果都值得长期带进下一轮 prompt。完整结果已经进了
        `history`，这里只挑少量“下一轮大概率还会用到”的事实做提纯，
        例如最近读写过哪些文件、某个文件读出来的短摘要。

        输入 / 输出：
        - 输入：工具名 `name`、参数 `args`、执行结果 `result`
        - 输出：无显式返回值，副作用是更新 `self.memory`

        在 agent 链路里的位置：
        它发生在 `run_tool()` 真正执行完工具之后、下一轮 prompt 组装之前。
        也就是说：工具结果先进入完整历史，再由这个函数择优沉淀成轻量记忆。
        """
        path = args.get("path")
        if not path:
            return

        canonical_path = self.memory.canonical_path(path)
        if name in {"write_file", "patch_file"}:
            freshness = memorylib.file_freshness(canonical_path, self.root)
            if freshness:
                self.self_authored_file_freshness[canonical_path] = freshness
        # file_summaries 既是 prompt 上下文，也是 tool policy 的 prior-read 凭证。
        # 即使 memory feature flag 关掉（如 dream agent），也必须维护 freshness，
        # 否则 patch_file/write_file 会被 prior_read_required 误拒。
        if name == "read_file":
            summary = memorylib.summarize_read_result(result)
            self.memory.set_file_summary(canonical_path, summary)
        if not self.feature_enabled("memory"):
            return
        if name in {"read_file", "write_file", "patch_file"}:
            self.memory.remember_file(canonical_path)
        if name == "read_file":
            self.memory.append_note(
                summary, tags=(canonical_path,), source=canonical_path
            )
        elif name in {"write_file", "patch_file"}:
            self.memory.invalidate_file_summary(canonical_path)

    def note_tool(self, name, args, result):
        self.update_memory_after_tool(name, args, result)

    def record_process_note_for_tool(self, name, metadata):
        status = str(metadata.get("tool_status", "")).strip()
        if status not in {"partial_success", "error", "rejected"}:
            return
        affected_paths = [
            str(path).strip()
            for path in metadata.get("affected_paths", [])
            if str(path).strip()
        ]
        path_text = ", ".join(affected_paths) or "workspace"
        if status == "partial_success":
            text = f"{name} partial_success on {path_text}; inspect diff before retry"
        elif status == "error":
            text = f"{name} error on {path_text}; check the failure before retry"
        else:
            text = f"{name} rejected; choose a different action before retry"
        tags = ["process", status, *affected_paths]
        self.memory.append_note(text, tags=tuple(tags), source=name, kind="process")
        self.session["memory"] = self.memory.to_dict()

    def reject_durable_reason(self, note_text):
        return memorylib.reject_durable_reason(note_text, redacted_value=REDACTED_VALUE)

    def extract_durable_promotions(self, user_message, final_answer):
        return memorylib.extract_durable_promotions(
            user_message, final_answer, redacted_value=REDACTED_VALUE
        )

    def promote_durable_memory(self, user_message, final_answer):
        return memorylib.promote_durable_memory(self, user_message, final_answer)

    def ask(self, user_message):
        return self.engine.ask(user_message)

    def abort_current_turn(self):
        self.abort_requested = True
        abort = getattr(self.model_client, "abort", None)
        if callable(abort):
            try:
                abort()
            except Exception:
                pass

    def ask_user(self, question, choices=None):
        if self.ask_user_callback is None:
            return "error: ask_user requires interactive mode"
        choices = [str(choice) for choice in (choices or [])]
        return str(self.ask_user_callback(str(question), choices))

    def resume_session(self, session_id):
        return resume_runtime_session(self, session_id)

    def clear_session(self):
        return clear_runtime_session(self)

    def run_tool(self, name, args):
        return tool_executor.run_tool(self, name, args)

    def repeated_tool_call(self, name, args):
        return is_repeated_tool_call(self.session["history"], name, args)

    @staticmethod
    def new_task_id():
        return (
            "task_"
            + datetime.now().strftime("%Y%m%d-%H%M%S")
            + "-"
            + uuid.uuid4().hex[:6]
        )

    @staticmethod
    def new_run_id():
        return (
            "run_"
            + datetime.now().strftime("%Y%m%d-%H%M%S")
            + "-"
            + uuid.uuid4().hex[:6]
        )

    def build_report(self, task_state):
        # report 是一次运行的最终摘要；
        return {
            "run_id": task_state.run_id,
            "task_id": task_state.task_id,
            "status": task_state.status,
            "stop_reason": task_state.stop_reason,
            "final_answer": task_state.final_answer,
            "tool_steps": task_state.tool_steps,
            "attempts": task_state.attempts,
            "checkpoint_id": task_state.checkpoint_id,
            "resume_status": task_state.resume_status,
            "task_state": task_state.to_dict(),
            "prompt_metadata": self.last_prompt_metadata,
            "durable_promotions": list(self.last_durable_promotions),
            "durable_rejections": list(self.last_durable_rejections),
            "durable_superseded": list(self.last_durable_superseded),
            "memory_maintenance": dict(self.last_memory_maintenance),
            "redacted_env": self.detected_secret_env_summary(),
            "compactions": list(self.session.get("compactions", [])),
            "artifact_graph": dict(task_state.artifact_graph),
            "verifier_suggestions": list(task_state.verifier_suggestions),
            "runtime_reminders": list(task_state.runtime_reminders),
            "todos": self.todo_ledger.to_dict(),
            "todo_changes": list(task_state.todo_changes),
            "evidence_summaries": dict(task_state.evidence_summaries),
            "workers": self.worker_manager.to_dict(),
        }

    def tool_example(self, name):
        return toolkit.tool_example(name)

    def validate_tool(self, name, args):
        """把通用工具校验和 runtime 级额外约束串起来。"""
        toolkit.validate_tool(self, name, args)

    def tool_run_shell(self, args):
        return toolkit.tool_run_shell(self, args)

    def approve(self, name, args):
        if self.read_only:
            return False
        if self.approval_policy == "auto":
            return True
        if self.approval_policy == "never":
            return False
        try:
            answer = input(
                f"approve {name} {json.dumps(args, ensure_ascii=True)}? [y/N] "
            )
        except EOFError:
            return False
        return answer.strip().lower() in {"y", "yes"}

    parse = staticmethod(model_output.parse)
    retry_notice = staticmethod(model_output.retry_notice)
    parse_xml_tool = staticmethod(model_output.parse_xml_tool)
    parse_attrs = staticmethod(model_output.parse_attrs)
    extract = staticmethod(model_output.extract)
    extract_raw = staticmethod(model_output.extract_raw)

    def reset(self):
        self.session["history"] = []
        self.session["memory"].clear()
        self.session["memory"].update(memorylib.default_memory_state())
        self.memory = memorylib.LayeredMemory(
            self.session["memory"], workspace_root=self.root
        )
        self.self_authored_file_freshness.clear()
        self.session_store.save(self.session)

    def path(self, raw_path):
        path = Path(raw_path)
        path = path if path.is_absolute() else self.root / path
        resolved = path.resolve()
        # 所有文件类工具都被锚定在 workspace root 之下。
        # 这样既能防住 "../" 逃逸，也能防住符号链接解析后跳出仓库。
        if os.path.commonpath([str(self.root), str(resolved)]) != str(self.root):
            raise ValueError(f"path escapes workspace: {raw_path}")
        return resolved
