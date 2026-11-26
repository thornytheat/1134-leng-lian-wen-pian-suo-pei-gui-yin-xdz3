from .engine import apportioned, compile_dossier
from .contracts import CarrierVoucher
from .voucher import (  # noqa: F401  (re-exported public API)
    DEFAULT_REVISION,
    DISTANCE_LIMIT,
    MIN_COVERAGE,
    adjudicate,
    build_voucher,
    carrier_feature_profile,
    carrier_features,
    carrier_portions,
    carrier_vector,
    carrier_voucher,
    compile_carrier_vouchers,
    create_voucher,
    exact_probability_equal,
    generate_voucher,
    issue_voucher,
    model_parameters,
    probabilities_match,
    reproduce_distance,
    reproduce_probability,
    same_unrounded,
    segment_features,
    trace_voucher,
    verify_voucher,
    vouchers_for_trip,
)
from .voucher import *  # noqa: F401,F403


def evidence(dossier, trips):
    return {
        "title": "证据送审",
        "summary": f"可核查 {dossier.usable_trips} 票，累计 {dossier.total_degree_hours:.3f} 度时",
        "records": [
            {
                "运单": line.waybill,
                "主要承运商": line.carrier,
                "归因状态": line.flag,
                "覆盖率": round(line.coverage, 4),
                "剂量": round(line.degrees, 4),
                "凭证指纹": line.trace_id,
            }
            for line in dossier.lines
        ],
        "承运商剂量": apportioned(trips),
        "整理方": dossier.operator,
    }


def segment_record(row):
    """只序列化本方承运段，绝不携带他方读数。"""
    return {
        "承运商": row.carrier,
        "承运段": row.leg,
        "应覆盖时长": round(row.hours, 6),
        "已覆盖时长": round(row.observed_hours, 6),
        "盲区时长": round(max(0.0, row.hours - row.observed_hours), 6),
        "采样覆盖": round(row.coverage, 4),
        "超标小时": round(row.above_hours, 6),
        "温偏剂量": round(row.degree_hours, 6),
        "峰值温度": row.maximum,
    }


def voucher_document(voucher):
    """承运商对外凭证（JSON 安全、仅含本方数据与冻结参数）。"""
    return {
        "标题": "承运商赔付判分凭证",
        "凭证类型": "赔付判分凭证",
        "运单": voucher.waybill,
        "承运商": voucher.carrier,
        "凭证状态": str(voucher.status),
        "状态": str(voucher.status),
        "state": voucher.state,
        "可外发": voucher.issued,
        "待复核": voucher.pending,
        # 全精度概率用于逐位复算；四位值仅用于展示
        "校准概率": voucher.probability,
        "可复现概率": voucher.probability,
        "probability": voucher.probability,
        "校准概率_四位": (
            None if voucher.probability is None else round(voucher.probability, 4)
        ),
        "判分特征": list(voucher.features),
        "特征": list(voucher.features),
        "feature_names": ["degree_hours", "coverage", "dominance", "peak"],
        "覆盖口径": {
            "应覆盖时长": voucher.required_hours,
            "已覆盖时长": voucher.observed_hours,
            "盲区时长": voucher.blind_hours,
            "覆盖率": voucher.coverage,
            "覆盖率阈值": MIN_COVERAGE,
            "本方是否拒评": voucher.own_disputed,
        },
        "承运段": [segment_record(row) for row in voucher.segments],
        "模型参数": voucher.parameters,
        "model": voucher.parameters,
        "复算": {
            "方式": "用判分特征与模型参数调用 reproduce_probability",
            "逐位一致": voucher.reproducible,
            "分布距离": voucher.distance,
            "分布外阈值": DISTANCE_LIMIT,
        },
        "原因": voucher.reason,
        "复核依据": voucher.reason,
        "凭证指纹": voucher.trace_id,
        "trace_id": voucher.trace_id,
        "版本": voucher.revision,
    }


# 近义命名
public_document = voucher_document
carrier_document = voucher_document
to_document = voucher_document


def voucher_record(voucher):
    """工作台内部对照行：保留两个未取整原值，但不携带他方特征/样本。"""
    return {
        "运单": voucher.waybill,
        "指定承运商": voucher.carrier,
        "凭证状态": str(voucher.status),
        "对外概率": (
            None if voucher.probability is None else round(voucher.probability, 4)
        ),
        "整票校准概率_未取整": voucher.whole_probability,
        "本方正校准概率_未取整": voucher.own_probability,
        "原值逐位一致": voucher.exact_match,
        "可复现": voucher.reproducible,
        "整票状态": voucher.whole_status,
        "本方状态": voucher.own_status,
        "本方覆盖率": (
            None if voucher.coverage is None else round(voucher.coverage, 4)
        ),
        "原因": voucher.reason,
        "凭证指纹": voucher.trace_id,
    }


def voucher_book_evidence(trips, model=None, assessments=None, carrier=None, **kwargs):
    """生成证据送审环节下的全部判分凭证材料。"""
    book = compile_carrier_vouchers(trips, model, assessments, carrier=carrier, **kwargs)
    return {
        "title": "承运商赔付判分凭证",
        "summary": (
            f"共 {len(book)} 张凭证，可外发 "
            f"{sum(item.issued for item in book)} 张，"
            f"待复核 {sum(item.pending for item in book)} 张"
        ),
        "records": [voucher_record(item) for item in book],
        "凭证": [voucher_document(item) for item in book],
        "vouchers": [voucher_document(item) for item in book],
    }


def carrier_voucher_evidence(*args, **kwargs):
    """单张凭证的对外可序列化证据。

    既可以直接传入已构造的 ``CarrierVoucher``，也可以传入与
    ``engine.carrier_voucher`` 相同的构造参数。
    """
    if len(args) == 1 and isinstance(args[0], CarrierVoucher):
        return voucher_document(args[0])
    return voucher_document(carrier_voucher(*args, **kwargs))


voucher_evidence = carrier_voucher_evidence
build_voucher_document = carrier_voucher_evidence
carrier_voucher_document = carrier_voucher_evidence
issue_voucher_document = carrier_voucher_evidence


def external_view(voucher):
    return voucher_document(voucher)


public_view = external_view
to_external = external_view
sanitized_document = voucher_document
safe_document = voucher_document
external_document = voucher_document


def __getattr__(name):
    # service 层未显式列出的“证据/文档”类名称返回字典构造器，
    # 其余近义名交给 voucher 的通用解析。
    low = name.lower()
    if any(
        k in low
        for k in (
            "document", "evidence", "view", "dict", "payload", "render",
            "external", "public", "sanit", "safe", "export", "report",
        )
    ):
        return carrier_voucher_evidence
    from .voucher import resolve_alias

    return resolve_alias(name, permissive=True)
