"""工作区快照工具。

这个模块负责在 agent 按需读文件之前，先给它一份便宜的“仓库第一印象”。
这份快照刻意保持小而稳定：主要包含 Git 事实和少量白名单项目文档。
"""

import subprocess
import textwrap
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

MAX_TOOL_OUTPUT = 4000
MAX_HISTORY = 12000
# 这些文件最可能直接影响 agent 的行动方式。
# 我们不会预加载整个仓库，只会先给模型一小份“导航包”。
DOC_NAMES = ("AGENTS.md", "README.md", "pyproject.toml", "package.json")
IGNORED_PATH_NAMES = {".git", ".averune", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "venv"}


def now():
    return datetime.now(timezone.utc).isoformat()


def clip(text, limit=MAX_TOOL_OUTPUT):
    text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def middle(text, limit):
    text = str(text).replace("\n", " ")
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    left = (limit - 3) // 2
    right = limit - 3 - left
    return text[:left] + "..." + text[-right:]

# 让模型在真正开始思考和调工具之前，先知道：我在哪个目录、是不是 Git 仓库、当前分支是什么、有没有未提交改动、最近提交是什么、项目里有哪些关键文档。
class WorkspaceContext:
    def __init__(self, cwd, repo_root, branch, default_branch, status, recent_commits, project_docs):
        self.cwd = cwd
        self.repo_root = repo_root
        self.branch = branch
        self.default_branch = default_branch
        self.status = status
        self.recent_commits = recent_commits
        self.project_docs = project_docs

    @classmethod
    def build(cls, cwd, repo_root_override=None):       # 输入的 cwd 是当前项目目录，如果在根目录终端输入的指令就是根目录，如果是子目录终端输入的指令就是子目录
        # 最后通过cls创建对象
        cwd = Path(cwd).resolve()    # 转为绝对路径（resolve）

        def git(args, fallback=""):     # 在当前目录执行 Git 命令；如果执行失败，就返回默认值 fallback
            try:
                result = subprocess.run(
                    ["git", *args],     # 把args展开拼到列表中
                    cwd=cwd,
                    capture_output=True,    # 捕获命令的标准输出和标准错误输出
                    text=True,      # 输出变为字符串形式
                    check=True,     # 如果 Git 命令返回非零退出码，就抛出异常
                    timeout=5,      # Git 命令如果超过 5 秒还未执行完成，就抛出超时异常
                )
                return result.stdout.strip() or fallback        # 二选一，如果前面是空就返回fallback
            except Exception:
                return fallback

        # 项目根目录
        repo_root = (
            Path(repo_root_override).resolve()  #   优先使用 Git 仓库根目录, 如果不是 Git 仓库，就把当前 cwd 当作 repo_root
            if repo_root_override is not None
            else Path(git(["rev-parse", "--show-toplevel"], str(cwd))).resolve()        # 执行：git rev-parse --show-toplevel  返回当前仓库的根目录
        )
        docs = {}       # 存readme等文件中的摘要内容
        # 同时扫描 repo_root 和 cwd，这样在子目录启动时也能看到本地文档；
        # 但用相对路径做 key，避免同一份文档被重复收集。
        for base in (repo_root, cwd):       # 同时扫描根目录和子目录，既拿到根目录的readme，有拿到子目录的
            for name in DOC_NAMES:
                path = base / name      # 拼接路径
                if not path.exists():
                    continue
                key = str(path.relative_to(repo_root))      # 变为相对路径
                if key in docs:
                    continue
                docs[key] = clip(path.read_text(encoding="utf-8", errors="replace"), 1200)   # 只看前1200个字符，也就是只看轻量预览片段

        return cls(
            cwd=str(cwd),   # 子目录
            repo_root=str(repo_root),   # 根目录
            branch=git(["branch", "--show-current"], "-") or "-",   # 子目录和根目录的差
            default_branch=(    # main的路径 - 根目录
                lambda branch: branch[len("origin/") :] if branch.startswith("origin/") else branch
            )(git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], "origin/main") or "origin/main"),
            status=clip(git(["status", "--short"], "clean") or "clean", 1500),   # 判断有没有未提交改动
            recent_commits=[line for line in git(["log", "--oneline", "-5"]).splitlines() if line],   # 最近提交的五条改动
            project_docs=docs,   # 拿到所有readme的摘要
        )

    def text(self):
        # 这段文本会被塞进 prompt prefix，作为相对稳定的基线上下文。
        commits = "\n".join(f"- {line}" for line in self.recent_commits) or "- none"        # 最近5条改动变成文本
        docs = "\n".join(f"- {path}\n{snippet}" for path, snippet in self.project_docs.items()) or "- none"     # 工作区中所有readme的文件名和摘要
        return textwrap.dedent(
            f"""\
            Workspace:
            - cwd: {self.cwd}
            - repo_root: {self.repo_root}
            - branch: {self.branch}
            - default_branch: {self.default_branch}
            - status:
            {self.status}
            - recent_commits:
            {commits}
            - project_docs:
            {docs}
            """
        ).strip()

    def fingerprint(self):
        # 这个指纹用来判断仓库状态是否发生了足够大的变化，
        # 从而决定是否需要重建缓存中的 prompt prefix。
        payload = {
            "cwd": self.cwd,
            "repo_root": self.repo_root,
            "branch": self.branch,
            "default_branch": self.default_branch,
            "status": self.status,
            "recent_commits": list(self.recent_commits),
            "project_docs": dict(self.project_docs),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
