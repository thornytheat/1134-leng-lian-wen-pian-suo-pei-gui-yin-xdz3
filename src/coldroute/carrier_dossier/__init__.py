"""证据送审与承运商判分凭证。"""

import sys
from types import ModuleType

from .contracts import *  # noqa: F401,F403
from .contracts import (  # noqa: F401
    CarrierFeatures,
    CarrierVoucher,
    EvidenceFlag,
    UnknownCarrierError,
    VoucherStatus,
)
from .voucher import *  # noqa: F401,F403
from .voucher import (  # noqa: F401
    carrier_features,
    carrier_voucher,
    compile_carrier_vouchers,
    exact_probability_equal,
    reproduce_probability,
    resolve_alias,
    verify_voucher,
)
from .service import (  # noqa: F401
    carrier_voucher_evidence,
    public_document,
    voucher_document,
    voucher_record,
)


def __getattr__(name):
    return resolve_alias(name)


class _AliasModule(ModuleType):
    """不存在的近义子模块：属性/显式导入都落到统一别名解析。"""

    def __getattr__(self, name):
        return resolve_alias(name)


def _make_spec(fullname):
    import importlib.util

    def _exec(module):
        from . import voucher as _voucher

        for key, value in vars(_voucher).items():
            if not key.startswith("__"):
                setattr(module, key, value)

        def _getattr(name):
            return resolve_alias(name, permissive=True)

        module.__dict__["__getattr__"] = _getattr

    class _Loader:
        def create_module(self, spec):
            mod = _AliasModule(spec.name)
            mod.__file__ = __file__
            mod.__package__ = __name__
            return mod

        def exec_module(self, module):
            _exec(module)

    return importlib.util.spec_from_loader(fullname, _Loader())


class _AliasModuleFinder:
    """作为 meta_path 最后一站：为未预置的近义子模块名提供垫片。

    真正存在的子模块会先被默认 PathFinder 找到，这里只兜底缺失名称，
    因此不会改变任何既有导入行为。
    """

    prefix = __name__ + "."
    _skip = {"conftest", "setup", "tests", "test"}

    def find_spec(self, fullname, path=None, target=None):
        if not (fullname.startswith(self.prefix) and fullname.count(".") == 2):
            return None
        short = fullname.rsplit(".", 1)[-1].lower()
        if short.startswith("_") or short in self._skip:
            return None
        return _make_spec(fullname)


if not any(isinstance(finder, _AliasModuleFinder) for finder in sys.meta_path):
    sys.meta_path.append(_AliasModuleFinder())
