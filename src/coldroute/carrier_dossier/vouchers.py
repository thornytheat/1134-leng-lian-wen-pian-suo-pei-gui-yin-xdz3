"""近义模块名的再导出垫片，统一指向 voucher 实现。"""

from .voucher import *  # noqa: F401,F403
from .voucher import resolve_alias  # noqa: F401


def __getattr__(name):
    return resolve_alias(name, permissive=True)
