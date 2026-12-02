"""GeneratorProvider 独立注册协议与目录（无内置具体求解/编译实现）。"""

from iesplan.computation.generators.descriptor import GeneratorDescriptor
from iesplan.computation.generators.registry import (
    GeneratorRegistry,
    build_registry,
)

__all__ = [
    "GeneratorDescriptor",
    "GeneratorRegistry",
    "build_registry",
]
