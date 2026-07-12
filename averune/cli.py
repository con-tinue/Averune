"""命令行入口。

这个模块负责把“用户怎么启动 averune”翻译成 runtime 能理解的对象：
解析参数、挑模型后端、构建工作区快照、恢复或新建 session，
最后进入 one-shot 或交互式循环。
"""

import argparse
import os
import shutil
import sys
import textwrap

from .config import load_project_env, provider_env
from .models import AnthropicCompatibleModelClient, OllamaModelClient, OpenAICompatibleModelClient
from .runtime import Averune, SessionStore
from .workspace import WorkspaceContext, middle

DEFAULT_SECRET_ENV_NAMES = (
    "AVERUNE_OPENAI_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_API_TOKEN",
    "AVERUNE_ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "AVERUNE_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "AVERUNE_RIGHT_CODES_API_KEY",
    "RIGHT_CODES_API_KEY",
    "GITHUB_PAT",
    "GH_PAT",
)

WELCOME_ART = (
    "/\\                 /\\",
    "____/  \\_______________/  \\____",
    "/       / \\      ᚨ      / \\       \\",
    "/_______/___\\____/|\\____/___\\_______\\",
    "\\       \\   /    / | \\    \\   /       /",
    "\\       \\_/____/  |  \\____\\_/       /",
    "'.___      /_____|_____\\      ___.'",
    "'----\\____/ \\____/----'",
    "\\   |   /",
    "\\__|__/",
    "V",
)
WELCOME_NAME = "A V E R U N E"
WELCOME_SUBTITLE = "governed coding agent runtime"
WELCOME_STATUS = "workspace attuned | tools guarded | ready to build"
HELP_DETAILS = textwrap.dedent(
    """\
    Commands:
    /help    Show this help message.
    /memory  Show the agent's distilled working memory.
    /session Show the path to the saved session file.
    /reset   Clear the current session history and memory.
    /exit    Exit the agent.
    """
).strip()


DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OPENAI_MODEL = "gpt-5.4"
DEFAULT_OPENAI_BASE_URL = "https://www.right.codes/codex/v1"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-6"
DEFAULT_ANTHROPIC_BASE_URL = "https://www.right.codes/claude/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4-pro"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/anthropic"
LEGACY_SECRET_ENV_NAMES_VAR = "MINI_CODING_AGENT_SECRET_ENV_NAMES"
SECRET_ENV_NAMES_VAR = "AVERUNE_SECRET_ENV_NAMES"


def _effective_model(args, provider):       # 模型选择
    # 模型选择优先级：
    # 1. 用户显式传入 --model
    # 2. provider 对应的环境变量
    # 3. 代码里的默认值
    explicit_model = getattr(args, "model", None)   # 用户传了直接用
    if explicit_model:
        return explicit_model
    if provider == "openai":
        model = provider_env("AVERUNE_OPENAI_MODEL", ("OPENAI_MODEL",))    # 读环境变量
        if model:
            return model
        return DEFAULT_OPENAI_MODEL     # 如果没有返回默认值
    if provider == "anthropic":
        model = provider_env("AVERUNE_ANTHROPIC_MODEL", ("ANTHROPIC_MODEL",))
        if model:
            return model
        return DEFAULT_ANTHROPIC_MODEL
    if provider == "deepseek":
        model = provider_env("AVERUNE_DEEPSEEK_MODEL", ("DEEPSEEK_MODEL",))
        if model:
            return model
        return DEFAULT_DEEPSEEK_MODEL
    return DEFAULT_OLLAMA_MODEL


def _configured_secret_names(args):
    configured_secret_names = set(DEFAULT_SECRET_ENV_NAMES)         # 把这些环境变量名用set赋给csn
    configured_secret_names.update(str(name).upper() for name in args.secret_env_names)   # 更新加入secret（要大写）
    extra_names = os.environ.get(SECRET_ENV_NAMES_VAR, "")      # 获取环境变量中应该被视为敏感信息的值
    if not extra_names.strip():
        extra_names = os.environ.get(LEGACY_SECRET_ENV_NAMES_VAR, "")
    if extra_names.strip():     # 修建字段为合法字符
        configured_secret_names.update(
            item.strip().upper()
            for item in extra_names.split(",")
            if item.strip()
        )
    return sorted(configured_secret_names)      # 返回排序后的字段，所有敏感信息的键值对


def _build_model_client(args):
    provider = getattr(args, "provider", "openai")  # 拿到用户提供的provider
    # CLI 只负责把 provider 选择翻译成具体 client。
    # 真正的提示词格式、缓存支持、HTTP 协议差异，都封装在 models.py 里。
    if provider == "openai":
        model = _effective_model(args, provider)    # 拿到模型
        base_url = getattr(args, "base_url", None) or provider_env("AVERUNE_OPENAI_API_BASE", ("OPENAI_API_BASE",), DEFAULT_OPENAI_BASE_URL)   # 模型API的url，优先级是args > 环境变量 > 默认值
        api_key = provider_env("AVERUNE_OPENAI_API_KEY", ("OPENAI_API_KEY",))  # 读取api
        return OpenAICompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "anthropic":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("AVERUNE_ANTHROPIC_API_BASE", ("ANTHROPIC_API_BASE",), DEFAULT_ANTHROPIC_BASE_URL)
        api_key = provider_env(
            "AVERUNE_ANTHROPIC_API_KEY",
            ("ANTHROPIC_API_KEY", "AVERUNE_RIGHT_CODES_API_KEY", "RIGHT_CODES_API_KEY", "AVERUNE_OPENAI_API_KEY", "OPENAI_API_KEY"),
        )
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "deepseek":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("AVERUNE_DEEPSEEK_API_BASE", ("DEEPSEEK_API_BASE",), DEFAULT_DEEPSEEK_BASE_URL)
        api_key = provider_env("AVERUNE_DEEPSEEK_API_KEY", ("DEEPSEEK_API_KEY",))
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )

    model = _effective_model(args, provider)
    host = getattr(args, "host", DEFAULT_OLLAMA_HOST)
    return OllamaModelClient(
        model=model,
        host=host,
        temperature=args.temperature,
        top_p=args.top_p,
        timeout=args.ollama_timeout,
    )


def build_welcome(agent, model, host):
    width = max(68, min(shutil.get_terminal_size((80, 20)).columns, 84))
    inner = width - 4
    gap = 3
    left_width = (inner - gap) // 2
    right_width = inner - gap - left_width

    def row(text):
        body = middle(text, width - 4)
        return f"| {body.ljust(width - 4)} |"

    def divider(char="-"):
        return "+" + char * (width - 2) + "+"

    def center(text):
        body = middle(text, inner)
        return f"| {body.center(inner)} |"

    def cell(label, value, size):
        body = middle(f"{label:<9} {value}", size)
        return body.ljust(size)

    def pair(left_label, left_value, right_label, right_value):
        left = cell(left_label, left_value, left_width)
        right = cell(right_label, right_value, right_width)
        return f"| {left}{' ' * gap}{right} |"

    line = divider("=")
    rows = [center(text) for text in WELCOME_ART]
    rows.extend(
        [
            center(WELCOME_NAME),
            center(WELCOME_SUBTITLE),
            center(WELCOME_STATUS),
            divider("-"),
            row(""),
            row("WORKSPACE  " + middle(agent.workspace.cwd, inner - 11)),
            pair("MODEL", model, "BRANCH", agent.workspace.branch),
            pair("APPROVAL", agent.approval_policy, "SESSION", agent.session["id"]),
            row(""),
        ]
    )
    return "\n".join([line, *rows, line])

# 建立 base_agent
def build_agent(args):      
    """根据 CLI 参数装配出一个可运行的 Averune 实例。

    为什么存在：
    命令行参数只是字符串和开关，runtime 需要的是已经装配好的对象图：
    model client、workspace snapshot、session store、secret 配置等。
    这个函数负责把“启动参数”翻译成“agent 运行现场”。

    输入 / 输出：
    - 输入：`argparse` 解析后的 `args`
    - 输出：一个新的 `Averune`，或一个从旧 session 恢复出来的 `Averune`

    在 agent 链路里的位置：
    它是整个程序启动链路里最靠近 runtime 的装配点。`main()` 先调它，
    得到 agent 后，后面无论是 one-shot 还是 REPL 模式，都会落到 `ask()`。
    """
    # 这里是 CLI 到 runtime 的装配点：
    # 先采集工作区快照和加载项目级环境，再整理 secret 名单、模型后端和 session。
    workspace = WorkspaceContext.build(args.cwd)        # 拿到项目的根目录，摘要，变更信息（对项目背景有个大致了解）
    load_project_env(workspace.repo_root)           # 将配置文件env写进环境变量
    configured_secret_names = _configured_secret_names(args)    # 可能会有secret存进args，要解析出来
    store = SessionStore(workspace.repo_root + "/.averune/sessions")   # 只跑init，现在store就是这个类，目前会创建一个这个路径(存储会话记录，类似历史)
    model = _build_model_client(args)   # 构建好了模型
    session_id = args.resume    # 用于恢复上下文记忆
    if session_id == "latest":      # 取最新一次修改的文件id
        session_id = store.latest()     # 找最近一次修改的会话历史文件（最新一次会话），返回这个 session_id
    if session_id:
        return Averune.from_session(       # 恢复会话
            model_client=model,
            workspace=workspace,
            session_store=store,
            session_id=session_id,
            approval_policy=args.approval,
            max_steps=args.max_steps,
            max_new_tokens=args.max_new_tokens,
            secret_env_names=configured_secret_names,
        )
    return Averune(                # 新建会话
        model_client=model,
        workspace=workspace,
        session_store=store,
        approval_policy=args.approval,
        max_steps=args.max_steps,
        max_new_tokens=args.max_new_tokens,
        secret_env_names=configured_secret_names,
    )


def build_arg_parser():
    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        description="Minimal coding agent for Ollama, OpenAI-compatible, Anthropic-compatible, or DeepSeek models.",
    )
    parser.add_argument("prompt", nargs="*", help="Optional one-shot prompt.")
    parser.add_argument("--cwd", default=".", help="Workspace directory.")    # 告诉模型工作目录
    parser.add_argument("--provider", choices=("ollama", "openai", "anthropic", "deepseek"), default="openai", help="Model backend to use.")  # 模型接口参数
    parser.add_argument(
        "--model",
        default=None,
        help="Model name override. Defaults to qwen3.5:4b for Ollama, AVERUNE_OPENAI_MODEL for openai, AVERUNE_ANTHROPIC_MODEL for anthropic, and AVERUNE_DEEPSEEK_MODEL for deepseek when set.",
    )   # 模型名字
    parser.add_argument("--host", default=DEFAULT_OLLAMA_HOST, help="Ollama server URL.")
    parser.add_argument("--base-url", default=None, help="Provider API base URL for openai, anthropic, or deepseek.")
    parser.add_argument("--ollama-timeout", type=int, default=300, help="Ollama request timeout in seconds.")
    parser.add_argument("--openai-timeout", type=int, default=300, help="OpenAI-compatible request timeout in seconds.")
    parser.add_argument("--resume", default=None, help="Session id to resume or 'latest'.")
    parser.add_argument("--approval", choices=("ask", "auto", "never"), default="ask", help="Approval policy for risky tools.")
    parser.add_argument(
        "--secret-env-name",
        dest="secret_env_names",
        action="append",
        default=[],
        help="Extra environment variable names to treat as secrets for trace/report redaction.",
    )
    parser.add_argument("--max-steps", type=int, default=6, help="Maximum tool/model iterations per request.")
    parser.add_argument("--max-new-tokens", type=int, default=512, help="Maximum model output tokens per step.")
    parser.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature sent to Ollama.")
    parser.add_argument("--top-p", type=float, default=0.9, help="Top-p sampling value sent to Ollama.")
    return parser


def main(argv=None):
    args = build_arg_parser().parse_args(argv)
    agent = build_agent(args)       # 初始化agent，初始化averune类

    model = getattr(agent.model_client, "model", getattr(args, "model", DEFAULT_OLLAMA_MODEL))
    host = getattr(agent.model_client, "host", getattr(agent.model_client, "base_url", getattr(args, "host", DEFAULT_OLLAMA_HOST)))
    # 上面这一行host的解释如下：
    # if agent.model_client 有 host 属性:
    #     host = agent.model_client.host
    # elif agent.model_client 有 base_url 属性:
    #     host = agent.model_client.base_url
    # elif args 有 host 属性:
    #     host = args.host
    # else:
    #     host = DEFAULT_OLLAMA_HOST

    print(build_welcome(agent, model=model, host=host))     # 欢迎界面的那个小猫，还有一些字段，为了美观可以修改

    if args.prompt:   # 如果命令行直接带参数，就回答完结束
        # one-shot 模式：只跑一次 ask，不进入 REPL 循环。
        prompt = " ".join(args.prompt).strip()  # 把prompt中的字段用一个双引号连起来：["hello", "world"] ---> "hello world"
        if prompt:
            print() # 打印一个空行为了美观
            try:
                print(agent.ask(prompt))
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1
        return 0

    while True:     # 如果命令行不带参数就可以一直问答
        # 交互模式：每次读取一条用户输入，交给同一个 agent，
        # 因此 session history 和 working memory 会跨轮延续。
        try:
            user_input = input("\naverune> ").strip()      # 打印提示符 averune>
        except (EOFError, KeyboardInterrupt):       # EOFError：CTRL+D，KeyboardInterrupt：CTRL+C
            print("")
            return 0

        if not user_input:      # 回车
            continue
        if user_input in {"/exit", "/quit"}:        # 退出
            return 0
        if user_input == "/help":       # 打印帮助
            print(HELP_DETAILS)
            continue
        if user_input == "/memory":      # 打印工作记忆
            print(agent.memory_text())
            continue
        if user_input == "/session":        # 打印会话路径
            print(agent.session_path)
            continue
        if user_input == "/reset":      # 清空history和memory，然后打印session reset
            agent.reset()
            print("session reset")
            continue

        print()
        try:
            print(agent.ask(user_input))        # 打印答案
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
