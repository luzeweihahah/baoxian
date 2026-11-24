"""确定性保险计算：规则文件 + 查表 + 受限表达式求值。

不依赖数据库、不调用模型，所有金额用 Fraction 精确计算。
"""

from .service import Calculator, RulesError

__all__ = ["Calculator", "RulesError"]
