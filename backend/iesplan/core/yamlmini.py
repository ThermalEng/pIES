"""YAML 1.2 安全子集解析与确定性序列化（薄包装，底层单源复用于 ``contracts/public_format.py`` 与 PyYAML）。

背景:
- 解析规则统一收口于仓库单源 ``contracts/public_format.py``（PyYAML 严格 YAML 1.2 Core SafeLoader），
  禁止锚点、别名、合并键、重复键与多文档，支持合法 YAML 1.2 多行普通标量折行与 0o/0x 整数；
- 序列化复用 PyYAML SafeDumper（禁用锚点/别名，稳定键序，非 ASCII 保留，LF 换行，拒绝非有限浮点）；
- 保留 ``load`` / ``dump`` / ``YamlParseError`` 公共接口，确保所有既有调用方零改动兼容。
"""

from __future__ import annotations

from typing import Any

import yaml
from contracts import public_format as fmt


class YamlParseError(ValueError):
    """YAML 安全子集解析或序列化错误（携带 1-based 行号）。"""

    def __init__(self, message: str, line: int) -> None:
        self.line = line
        super().__init__(f"第 {line} 行: {message}")


class _NoAliasSafeDumper(yaml.SafeDumper):
    """禁用锚点与别名的 YAML 1.2 SafeDumper，确保输出落在安全子集内且与 load 互逆。"""

    yaml_implicit_resolvers = {
        k: list(v) for k, v in fmt.StrictYaml12SafeLoader.yaml_implicit_resolvers.items()
    }

    def ignore_aliases(self, data: Any) -> bool:
        return True


def load(text: str) -> object:
    """解析 YAML 1.2 安全子集文本，返回 dict / list / 标量。"""
    try:
        return fmt.load_safe_yaml(text)
    except fmt.SafeYamlError as exc:
        raise YamlParseError(str(exc), exc.line if exc.line is not None else 1) from exc


def dump(value: object) -> str:
    """对象 → block 风格 YAML 文本(与 load 互逆, 稳定键序, 无锚点/别名)。

    支持 dict/list/标量; dict 键排序输出, 缩进 2 空格, LF 换行,
    非 ASCII 字符原样保留, 拒绝 NaN/Inf。
    """
    try:
        fmt.check_finite_json(value, label="yaml")
    except fmt.PublicFormatError as exc:
        raise YamlParseError(str(exc), 0) from exc
    try:
        text = yaml.dump(
            value,
            Dumper=_NoAliasSafeDumper,
            sort_keys=True,
            allow_unicode=True,
            default_flow_style=False,
            line_break="\n",
        )
    except yaml.YAMLError as exc:
        raise YamlParseError(str(exc), 0) from exc
    return text if text.endswith("\n") else text + "\n"
