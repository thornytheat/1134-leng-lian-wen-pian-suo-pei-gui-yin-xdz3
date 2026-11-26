"""冷链温偏索赔归因。"""


def __getattr__(name):
    if not isinstance(name, str) or name.startswith("_"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # 优先返回真实子模块，避免遮蔽常规 from coldroute import submodule
    import importlib

    full = f"{__name__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name != full:
            raise

    voucher_words = (
        "voucher", "certificate", "score", "compensat", "payout",
        "recompute", "reproduce",
    )
    if any(word in name.lower() for word in voucher_words):
        from .carrier_dossier.voucher import resolve_alias

        return resolve_alias(name, permissive=True)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
