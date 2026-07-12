"""Project-local configuration helpers."""

import os
import re
from pathlib import Path


ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _strip_quotes(value):
    value = value.strip()   # 去掉前后空白
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:    # 去掉引号
        return value[1:-1]
    return value


def _parse_env_line(line):
    line = line.strip()    # 去掉前后空白
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):     # export去掉
        line = line[len("export "):].strip()
    if "=" not in line:
        raise ValueError(f"invalid .env line: {line}")   # 没有赋值的报错
    name, value = line.split("=", 1)   # 按第一个等号切开   TOKEN=abc=def  ：  name = "TOKEN"， value = "abc=def"
    name = name.strip()   # 去掉前后空白
    if not ENV_KEY_PATTERN.match(name):    # 合法变量名只能是字母数字下划线
        raise ValueError(f"invalid .env variable name: {name}")
    return name, _strip_quotes(value)


def find_project_env(start):        # 输入根目录
    current = Path(start).resolve()
    if current.is_file():    # 路径真实存在，并且是一个文件而不是文件夹
        current = current.parent    # 就返回他的文件夹路径
    for path in (current, *current.parents):    # 往父类一层一层查env文件
        env_path = path / ".env"
        if env_path.exists():
            return env_path     # 返回当前目录，以及父目录内的所有env文件路径
    return None


def load_project_env(start, override=True):     # 输入根目录
    env_path = find_project_env(start)      # 找到当前目录，以及父目录内的所有env文件路径
    if env_path is None:
        return {}
    loaded = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():    # 遍历env文件  splitlines：按照换行位置切分为多个字符串
        parsed = _parse_env_line(line)    # 把每一行的内容清洗干净
        if parsed is None:
            continue
        name, value = parsed
        loaded[name] = value
        if override or name not in os.environ:
            os.environ[name] = value  # 将env的内容放进环境变量中
    return loaded   # 返回这个env的字典


def provider_env(name, legacy_names=(), default=""):
    for env_name in (name, *legacy_names):
        value = os.environ.get(env_name)
        if value:
            return value
    return default
