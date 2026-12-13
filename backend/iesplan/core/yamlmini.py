"""YAML 1.2 安全子集解析与确定性序列化（薄包装，底层单源复用于 ``contracts/public_format.py``）。

背景:
- 解析规则统一收口于仓库单源 ``contracts/public_format.py``（PyYAML 严格 YAML 1.2 Core SafeLoader），
  禁止锚点、别名、合并键、重复键与多文档，支持合法 YAML 1.2 多行普通标量折行与 0o/0x 整数；
- 保留 ``load`` / ``dump`` / ``YamlParseError`` 公共接口，确保所有既有调用方零改动兼容。
"""

from __future__ import annotations

import importlib.util
import math
from functools import lru_cache
from types import ModuleType

from iesplan.core.schemas import contracts_schemas_dir


class YamlParseError(ValueError):
    """YAML 安全子集解析或序列化错误（携带 1-based 行号）。"""

    def __init__(self, message: str, line: int) -> None:
        self.line = line
        super().__init__(f"第 {line} 行: {message}")


@lru_cache(maxsize=1)
def _public_format_module() -> ModuleType:
    module_path = contracts_schemas_dir().parent / "public_format.py"
    if not module_path.is_file():
        raise FileNotFoundError(
            f"Unable to locate single-source contracts/public_format.py at {module_path}"
        )
    spec = importlib.util.spec_from_file_location("_pies_contracts_public_format", module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Failed to create module spec for {module_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load(text: str) -> object:
    """解析 YAML 1.2 安全子集文本，返回 dict / list / 标量。"""
    fmt = _public_format_module()
    try:
        return fmt.load_safe_yaml(text)
    except fmt.SafeYamlError as exc:
        raise YamlParseError(str(exc), exc.line if exc.line is not None else 1) from exc


# ---------------------------------------------------------------------------
# 序列化(block 风格;与 load 子集互逆, 供项目包/导入导出 YAML 文件使用)
# ---------------------------------------------------------------------------


def _dump_scalar(value: object) -> str:
    """标量序列化: 字符串一律带双引号(保证与 load 解析 round-trip)。"""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise YamlParseError(f"非有限数值禁止进入 YAML: {value!r}", 0)
        return repr(value)
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\t", "\\t")
        )
        return f'"{escaped}"'
    raise YamlParseError(f"不支持的标量类型: {type(value).__name__}", 0)


def dump(value: object) -> str:
    """对象 → block 风格 YAML 文本(与 load 互逆, 稳定键序, 无锚点/别名)。

    支持 dict/list/标量; dict 键按字符串排序输出, 嵌套缩进 2 空格;
    LF 换行; 非 ASCII 字符原样保留。round-trip 保证:
    ``load(dump(x)) == x``。
    """
    lines: list[str] = []

    def _write(item: object, indent: int) -> None:
        pad = " " * indent
        if isinstance(item, dict):
            if not item:
                lines.append(f"{pad}{{}}")
                return
            for key in sorted(item, key=str):
                child = item[key]
                if isinstance(child, dict) and child:
                    lines.append(f"{pad}{_dump_scalar(str(key))}:")
                    _write(child, indent + 2)
                elif isinstance(child, list) and child:
                    lines.append(f"{pad}{_dump_scalar(str(key))}:")
                    _write(child, indent + 2)
                elif isinstance(child, dict) or isinstance(child, list):
                    lines.append(
                        f"{pad}{_dump_scalar(str(key))}: "
                        f"{'{}' if isinstance(child, dict) else '[]'}"
                    )
                else:
                    lines.append(f"{pad}{_dump_scalar(str(key))}: {_dump_scalar(child)}")
        elif isinstance(item, list):
            for child in item:
                if isinstance(child, dict) and child:
                    first = sorted(child, key=str)[0]
                    rest = {k: v for k, v in child.items() if k != first}
                    first_val = child[first]
                    if isinstance(first_val, dict) and first_val:
                        lines.append(f"{pad}- {_dump_scalar(str(first))}:")
                        _write(first_val, indent + 4)
                        _write(rest, indent + 2)
                        continue
                    if isinstance(first_val, list) and first_val:
                        lines.append(f"{pad}- {_dump_scalar(str(first))}:")
                        _write(first_val, indent + 4)
                        _write(rest, indent + 2)
                        continue
                    if isinstance(first_val, (dict, list)):
                        lines.append(
                            f"{pad}- {_dump_scalar(str(first))}: "
                            f"{'{}' if isinstance(first_val, dict) else '[]'}"
                        )
                        _write(rest, indent + 2)
                        continue
                    if isinstance(rest, dict) and not rest:
                        lines.append(
                            f"{pad}- {_dump_scalar(str(first))}: {_dump_scalar(child[first])}"
                        )
                        continue
                    lines.append(
                        f"{pad}- {_dump_scalar(str(first))}: {_dump_scalar(child[first])}"
                    )
                    # 续写键缩进 = list 行缩进 + 2(- 后的映射续写规则)
                    _write(rest, indent + 2)
                elif isinstance(child, dict):
                    lines.append(f"{pad}- {{}}")
                elif isinstance(child, list) and child:
                    lines.append(f"{pad}- ")
                    _write(child, indent + 2)
                elif isinstance(child, list):
                    lines.append(f"{pad}- []")
                else:
                    lines.append(f"{pad}- {_dump_scalar(child)}")
        else:
            lines.append(f"{pad}{_dump_scalar(item)}")

    _write(value, 0)
    return "\n".join(lines) + "\n"
