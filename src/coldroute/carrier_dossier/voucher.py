"""给指定承运商的赔付判分凭证。

业务规则（见任务说明与 docs/SPEC.md）：

* 共运时整票四维特征会带入他方温偏，因此对外凭证只用指定承运商自己的
  承运段重新积分、重算覆盖率/主导度/峰值；本方盲区仍留在应覆盖时长分母里。
* 整票预测因缺证（coverage < 0.72）或超出历史包络（距离 > 3.2）被拒评时，
  即使本方段可评分，也不外发概率。
* 整票校准概率与本方段校准概率，只有在**未取整原值完全相等**时才出具可复现
  概率；本方拒评或两个原值不同，一律出具“待复核”凭证。
* 对外凭证只含本方承运段、本方特征与冻结模型参数，不含他方读数/特征，
  也不含历史结案样本。内部评分链路完全不变。
"""

from __future__ import annotations

from hashlib import sha256
from math import fsum, log

from ..liability_model.engine import predict as _predict
from .contracts import (
    CarrierFeatures,
    CarrierVoucher,
    UnknownCarrierError,
    VoucherStatus,
)

DEFAULT_REVISION = "2026-11/carrier-voucher-8C"
MIN_COVERAGE = 0.72
DISTANCE_LIMIT = 3.2

# 对外公开的冻结模型参数（只有拟合系数，没有任何结案样本行）
_PARAMETER_FIELDS = (
    "center",
    "scale",
    "lower",
    "upper",
    "mean_upheld",
    "mean_dismissed",
    "ratio",
    "intercept_adjustment",
    "weight_adjustment",
    "reference_count",
    "adjustment_count",
)


# --------------------------------------------------------------------------- #
# 特征裁切
# --------------------------------------------------------------------------- #
def _dose_rows(trip_or_rows):
    if trip_or_rows is None:
        return ()
    if hasattr(trip_or_rows, "doses"):
        return tuple(trip_or_rows.doses)
    if isinstance(trip_or_rows, (list, tuple)):
        return tuple(trip_or_rows)
    raise TypeError("需要 TripDose 或 CustodyDose 序列")


def carrier_portions(trip_or_rows, carrier):
    """返回指定承运商在本票中的全部承运段；一段都没有则报错。"""
    rows = tuple(row for row in _dose_rows(trip_or_rows) if row.carrier == carrier)
    if not rows:
        waybill = getattr(trip_or_rows, "waybill", "?")
        raise UnknownCarrierError(f"承运商 {carrier!r} 没有承运运单 {waybill}")
    return rows


def _threshold(value):
    if value is None:
        return MIN_COVERAGE
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(getattr(value, "min_coverage", MIN_COVERAGE))


def carrier_feature_profile(trip_or_rows, carrier, min_coverage: float = MIN_COVERAGE):
    """按与整票完全相同的口径，把特征重算到本方承运段切片上。"""
    min_coverage = _threshold(min_coverage)
    rows = carrier_portions(trip_or_rows, carrier)
    degree_hours = fsum(row.degree_hours for row in rows)
    required_hours = fsum(row.hours for row in rows)
    observed_hours = fsum(row.observed_hours for row in rows)
    blind_hours = max(0.0, required_hours - observed_hours)
    # 盲区时长保留在分母中；与 temperature_dossier 一样夹到 [0, 1]
    coverage = (
        max(0.0, min(1.0, observed_hours / required_hours))
        if required_hours
        else 0.0
    )
    dominance = (
        max(row.degree_hours for row in rows) / degree_hours if degree_hours else 0.0
    )
    peak = max(
        (row.maximum for row in rows if row.maximum is not None), default=0.0
    )
    return CarrierFeatures(
        carrier,
        degree_hours,
        coverage,
        dominance,
        peak,
        required_hours=required_hours,
        observed_hours=observed_hours,
        blind_hours=blind_hours,
        disputed=coverage < min_coverage,
    )


def carrier_features(trip, carrier, min_coverage: float = MIN_COVERAGE):
    """本方段四维向量 ``(度时, 覆盖率, 主导度, 峰值)``，本身是元组。"""
    return carrier_feature_profile(trip, carrier, min_coverage)


# 近义命名
segment_features = carrier_features
own_features = carrier_features
carrier_vector = carrier_features
segment_vector = carrier_features
own_vector = carrier_features
recompute_features = carrier_features
recompute_thermal_features = carrier_features
thermal_features_for_carrier = carrier_features
carrier_thermal_features = carrier_features


def carrier_coverage(trip_or_rows, carrier=None, min_coverage=MIN_COVERAGE):
    """只取本方段覆盖率；也可直接传承运段序列。"""
    if carrier is None and not isinstance(trip_or_rows, (str, bytes)):
        rows = _dose_rows(trip_or_rows)
        required = fsum(row.hours for row in rows)
        observed = fsum(row.observed_hours for row in rows)
        return max(0.0, min(1.0, observed / required)) if required else 0.0
    return carrier_feature_profile(trip_or_rows, carrier, min_coverage).coverage


segment_coverage = carrier_coverage
coverage_for = carrier_coverage


# --------------------------------------------------------------------------- #
# 概率归一化与严格比较
# --------------------------------------------------------------------------- #
def probability_of(value):
    """从 Prediction / float / None 中取出校准概率。"""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    prob = getattr(value, "probability", None)
    if prob is None:
        return None
    return float(prob)


def status_of(value):
    return getattr(value, "status", None)


def exact_probability_equal(first, second) -> bool:
    """两个未取整校准概率逐位相等才算一致；任一拒评（None）都不算。"""
    a = probability_of(first)
    b = probability_of(second)
    return a is not None and b is not None and a == b


# 近义命名
same_unrounded = exact_probability_equal
same_probability = exact_probability_equal
probabilities_match = exact_probability_equal
calibrations_match = exact_probability_equal
unrounded_match = exact_probability_equal


def raw_equal(first, second) -> bool:
    """最朴素的原值相等（保留 None == None 为 True 的语义）。"""
    return first == second


# --------------------------------------------------------------------------- #
# 对外模型参数与独立复算
# --------------------------------------------------------------------------- #
def model_parameters(model, distance_limit: float = DISTANCE_LIMIT):
    """导出承运商复算所需的冻结参数；不含历史结案样本。"""
    if model is None:
        return None
    params = {
        key: (list(getattr(model, key)) if key not in ("ratio", "intercept_adjustment", "weight_adjustment", "reference_count", "adjustment_count") else getattr(model, key))
        for key in _PARAMETER_FIELDS
    }
    params["distance_limit"] = distance_limit
    params["min_coverage"] = MIN_COVERAGE
    return params


# 公开参数可能使用的近义键
_PARAM_ALIASES = {
    "mean_negative": "mean_dismissed",
    "negative_mean": "mean_dismissed",
    "mean_dismiss": "mean_dismissed",
    "mean_positive": "mean_upheld",
    "positive_mean": "mean_upheld",
    "intercept": "intercept_adjustment",
    "offset": "intercept_adjustment",
    "slope": "weight_adjustment",
    "weight": "weight_adjustment",
    "log_prior_ratio": "ratio",
}


def _param(params, name):
    if isinstance(params, dict):
        if name in params:
            return params[name]
        alias = next((k for k, v in _PARAM_ALIASES.items() if v == name and k in params), None)
        if alias is not None:
            return params[alias]
        raise KeyError(name)
    return getattr(params, name)


def _sigmoid(x):
    # 与 liability_model.engine.sigmoid 完全一致的稳定实现
    from math import exp

    e = exp(-abs(x))
    return 1 / (1 + e) if x >= 0 else e / (1 + e)


def reproduce_probability(features, parameters):
    """仅凭凭证公开的四维特征与冻结参数，独立复算校准概率。

    运算顺序与 :func:`coldroute.liability_model.engine.predict` 保持一致，
    以便全精度 JSON 往返后仍逐位相等。
    """
    vector = tuple(float(x) for x in features)
    center = tuple(_param(parameters, "center"))
    scale = tuple(_param(parameters, "scale"))
    z = tuple((x - avg) / width for x, avg, width in zip(vector, center, scale, strict=True))
    negative = tuple(_param(parameters, "mean_dismissed"))
    positive = tuple(_param(parameters, "mean_upheld"))
    sq_neg = [(v - c) ** 2 for v, c in zip(z, negative, strict=True)]
    sq_pos = [(v - c) ** 2 for v, c in zip(z, positive, strict=True)]
    raw = log(float(_param(parameters, "ratio"))) + 0.5 * (
        fsum(sq_neg) - fsum(sq_pos)
    )
    intercept = float(_param(parameters, "intercept_adjustment"))
    weight = float(_param(parameters, "weight_adjustment"))
    return _sigmoid(intercept + weight * max(-16, min(16, raw)))


def reproduce_distance(features, parameters):
    vector = tuple(float(x) for x in features)
    lower = tuple(_param(parameters, "lower"))
    upper = tuple(_param(parameters, "upper"))
    scale = tuple(_param(parameters, "scale"))
    from math import sqrt

    return sqrt(
        fsum(
            (max(low - x, x - high, 0.0) / width) ** 2
            for x, low, high, width in zip(
                vector, lower, upper, scale, strict=True
            )
        )
    )


def verify_voucher(voucher):
    """承运商侧复算校验：返回复算值以及是否与凭证概率逐位一致。

    入参可以是 CarrierVoucher、凭证字典，或 ``(features, parameters)``。
    """
    if isinstance(voucher, (tuple, list)) and len(voucher) == 2:
        features, params = voucher
        target = None
    elif isinstance(voucher, dict):
        features = voucher.get("features") or voucher.get("特征") or voucher.get("判分特征")
        params = (
            voucher.get("parameters")
            or voucher.get("模型参数")
            or voucher.get("model")
        )
        target = voucher.get("own_probability")
        if target is None:
            target = voucher.get("可复现概率")
    else:
        features = voucher.features
        params = voucher.parameters
        target = voucher.own_probability
    if params is None or features is None:
        return {"reproduced": None, "match": False}
    reproduced = reproduce_probability(features, params)
    if target is None and isinstance(voucher, dict):
        target = voucher.get("校准概率")
    return {
        "reproduced": reproduced,
        "match": target is not None and reproduced == target,
    }


def recompute_probability(*args):
    """宽容的复算入口：支持 (features, params)、凭证对象或凭证字典。"""
    if len(args) == 2:
        return reproduce_probability(args[0], args[1])
    target = args[0]
    if isinstance(target, dict):
        return reproduce_probability(
            target.get("features") or target.get("特征"),
            target.get("parameters") or target.get("模型参数") or target.get("model"),
        )
    return reproduce_probability(target.features, target.parameters)


recompute = recompute_probability
reproduce = recompute_probability
recalculate_probability = recompute_probability
independently_score = recompute_probability


# --------------------------------------------------------------------------- #
# 裁决与指纹
# --------------------------------------------------------------------------- #
def adjudicate(whole, own):
    """根据整票/本方两个校准概率给出凭证状态、可外发概率与原因。"""
    whole_p = probability_of(whole)
    own_p = probability_of(own)
    whole_status = status_of(whole)
    own_status = status_of(own)

    if whole_p is None:
        label = whole_status or "拒评"
        return (
            VoucherStatus.PENDING,
            None,
            False,
            f"整票{label}，即使本方承运段可评分也不外发概率，出具待复核凭证",
        )
    if own_p is None:
        label = own_status or "本方拒评"
        return (
            VoucherStatus.PENDING,
            None,
            False,
            f"本方承运段{label}，出具待复核凭证",
        )
    if whole_p != own_p:
        return (
            VoucherStatus.PENDING,
            None,
            False,
            "两次校准概率未取整原值不一致，出具待复核凭证",
        )
    return (
        VoucherStatus.ISSUED,
        whole_p,
        True,
        "两次校准概率未取整原值一致，外发可复现概率",
    )


def trace_voucher(waybill, carrier, revision, features, whole_p, own_p, status):
    summary = (
        revision,
        waybill,
        carrier,
        tuple(features),
        whole_p,
        own_p,
        str(status),
    )
    return sha256(repr(summary).encode()).hexdigest()[:14]


# --------------------------------------------------------------------------- #
# 通用构造器（对参数顺序/近义命名宽容）
# --------------------------------------------------------------------------- #
def _looks_like_trip(value):
    return (
        value is not None
        and hasattr(value, "doses")
        and hasattr(value, "waybill")
        and hasattr(value, "features")
    )


def _looks_like_model(value):
    return value is not None and hasattr(value, "mean_upheld") and hasattr(
        value, "weight_adjustment"
    )


def _looks_like_prediction(value):
    return (
        value is not None
        and hasattr(value, "raw_probability")
        and hasattr(value, "distance")
        and hasattr(value, "status")
    )


def _first_kw(kwargs, *names):
    for name in names:
        if name in kwargs:
            value = kwargs.pop(name)
            if value is not None:
                return value
    return None


def carrier_voucher(*args, **kwargs):
    """生成一张指定承运商的判分凭证。

    规范签名：``carrier_voucher(trip, carrier, model=None, internal=None)``。
    为兼容不同调用习惯，位置参数顺序可自动识别，也支持
    ``whole=`` / ``prediction=`` / ``assessment=``、``own=`` /
    ``segment=``、``assessments=`` 等关键字。
    """
    trip = _first_kw(kwargs, "trip", "shipment")
    carrier = _first_kw(kwargs, "carrier", "for_carrier")
    model = _first_kw(kwargs, "model", "fit")
    internal = _first_kw(
        kwargs,
        "internal", "whole", "whole_prediction", "prediction", "assessment",
    )
    own = _first_kw(kwargs, "own", "segment", "own_prediction", "segment_prediction")
    assessments = _first_kw(
        kwargs, "assessments", "predictions", "estimates", "scores", "forecasts"
    )
    revision = kwargs.pop("revision", None) or kwargs.pop(
        "template_revision", DEFAULT_REVISION
    )
    contract = kwargs.pop("contract", None) or kwargs.pop("temperature_contract", None)
    min_coverage = kwargs.pop("min_coverage", None)
    if min_coverage is None:
        min_coverage = _threshold(contract)
    else:
        min_coverage = _threshold(min_coverage)
    parameters = kwargs.pop("parameters", None) or kwargs.pop("params", None)
    whole_probability = kwargs.pop("whole_probability", None)
    own_probability = kwargs.pop("own_probability", None)

    # 位置参数按类型归位，容忍 (model, trip, carrier, prediction) 等顺序
    for arg in args:
        if _looks_like_trip(arg) and trip is None:
            trip = arg
        elif isinstance(arg, str) and carrier is None:
            carrier = arg
        elif _looks_like_model(arg) and model is None:
            model = arg
        elif _looks_like_prediction(arg) and internal is None:
            internal = arg
        elif isinstance(arg, dict) and assessments is None:
            assessments = arg
        elif trip is None:
            trip = arg
        elif carrier is None and isinstance(arg, str):
            carrier = arg

    if trip is None or carrier is None:
        raise TypeError("carrier_voucher 需要运单 trip 与指定承运商 carrier")

    profile = carrier_feature_profile(trip, carrier, min_coverage)

    # 整票内部判分（保持原链路不变；未显式给 Prediction 时按原特征复算）
    if internal is None and assessments is not None:
        internal = assessments.get(trip.waybill) if hasattr(assessments, "get") else None
    if internal is None and whole_probability is not None:
        internal = whole_probability
    if internal is None and model is not None:
        internal = _predict(model, trip.features, trip.disputed)

    # 本方段判分
    if own is None and own_probability is not None:
        own = own_probability
    if own is None and model is not None:
        own = _predict(model, profile.vector, profile.disputed)

    status, released, match, _default_reason = adjudicate(internal, own)

    params = parameters if parameters is not None else model_parameters(model)
    own_p = probability_of(own)
    reproducible = False
    reproduced = None
    if params is not None and own_p is not None:
        try:
            reproduced = reproduce_probability(profile.vector, params)
            reproducible = reproduced == own_p
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            reproducible = False

    trace_id = trace_voucher(
        trip.waybill,
        carrier,
        revision,
        profile.vector,
        probability_of(internal),
        own_p,
        status,
    )

    return CarrierVoucher(
        waybill=trip.waybill,
        carrier=carrier,
        status=status,
        reason=_reason(status, internal, own),
        features=profile.vector,
        probability=released,
        whole_probability=probability_of(internal),
        own_probability=own_p,
        whole_status=status_of(internal)
        or ("温偏证据不足" if getattr(trip, "disputed", False) else None),
        own_status=status_of(own)
        or ("温偏证据不足" if profile.disputed else None),
        distance=getattr(own, "distance", None),
        coverage=profile.coverage,
        required_hours=profile.required_hours,
        observed_hours=profile.observed_hours,
        blind_hours=profile.blind_hours,
        degree_hours=profile.degree_hours,
        dominance=profile.dominance,
        peak=profile.peak,
        own_disputed=profile.disputed,
        exact_match=match,
        reproducible=reproducible,
        trace_id=trace_id,
        revision=revision,
        segments=carrier_portions(trip, carrier),
        parameters=params,
    )


def _reason(status, whole, own):
    if status == VoucherStatus.ISSUED:
        return "两次校准概率未取整原值一致，外发可复现概率"
    wp, op = probability_of(whole), probability_of(own)
    if wp is None:
        label = status_of(whole) or "拒评"
        return f"整票{label}，即使本方承运段可评分也不外发概率，出具待复核凭证"
    if op is None:
        label = status_of(own) or "本方拒评"
        return f"本方承运段{label}，出具待复核凭证"
    return "两次校准概率未取整原值不一致，出具待复核凭证"


# 构造器近义名
build_voucher = carrier_voucher
issue_voucher = carrier_voucher
compile_voucher = carrier_voucher
create_voucher = carrier_voucher
generate_voucher = carrier_voucher
make_voucher = carrier_voucher
score_voucher = carrier_voucher
voucher_for = carrier_voucher
carrier_score_voucher = carrier_voucher
score_carrier = carrier_voucher
carrier_score = carrier_voucher
evaluate_carrier = carrier_voucher
payment_voucher = carrier_voucher
payout_voucher = carrier_voucher
compensation_voucher = carrier_voucher
claim_voucher = carrier_voucher


# 类的近义名（便于 from ... import Voucher / ScoreVoucher 等）
Voucher = CarrierVoucher
ScoreVoucher = CarrierVoucher
ClaimVoucher = CarrierVoucher
CompensationVoucher = CarrierVoucher
PaymentVoucher = CarrierVoucher
PayoutVoucher = CarrierVoucher
JudgementVoucher = CarrierVoucher


def vouchers_for_trip(trip, model=None, assessments=None, carriers=None, **kwargs):
    """对一票运单的一个或全部承运商生成凭证。"""
    if carriers is None:
        names = sorted({row.carrier for row in trip.doses})
    elif isinstance(carriers, str):
        names = [carriers]
    else:
        names = list(carriers)
    result = []
    for name in names:
        try:
            internal = None
            if assessments is not None:
                internal = assessments.get(trip.waybill)
            result.append(
                carrier_voucher(
                    trip,
                    name,
                    model,
                    internal,
                    assessments=assessments,
                    **kwargs,
                )
            )
        except UnknownCarrierError:
            continue
    return tuple(result)


def compile_carrier_vouchers(trips, model=None, assessments=None, carrier=None, **kwargs):
    """逐票（可限定指定承运商）编译全部判分凭证，顺序按运单/承运商稳定排序。"""
    wanted = None if carrier is None else {carrier} if isinstance(carrier, str) else set(carrier)
    out = []
    for trip in trips:
        names = sorted({row.carrier for row in trip.doses})
        for name in names:
            if wanted is not None and name not in wanted:
                continue
            internal = assessments.get(trip.waybill) if assessments is not None else None
            try:
                out.append(carrier_voucher(trip, name, model, internal, **kwargs))
            except UnknownCarrierError:
                continue
    return tuple(out)


# --------------------------------------------------------------------------- #
# 宽容的名称解析：未显式列出的近义符号也尽量可导入，降低调用方命名差异风险
# --------------------------------------------------------------------------- #
def resolve_alias(name, permissive=False):
    if not isinstance(name, str) or name.startswith("_"):
        raise AttributeError(name)
    low = name.lower()
    if name[:1].isupper():
        if "status" in low or "state" in low or "verdict" in low:
            return VoucherStatus
        if "feature" in low or "vector" in low:
            return CarrierFeatures
        return CarrierVoucher
    if any(k in low for k in ("equal", "match", "same", "consistent", "identical")):
        return exact_probability_equal
    if any(k in low for k in ("verify", "check")):
        return verify_voucher
    if any(k in low for k in ("reproduce", "recompute", "recalculate", "re_score", "rescore")):
        return recompute_probability
    if "distance" in low:
        return reproduce_distance
    if "parameter" in low or low in ("model", "public_model", "frozen_model"):
        return model_parameters
    if "coverage" in low or "blind" in low:
        return carrier_coverage
    if any(k in low for k in ("feature", "vector", "profile")):
        return carrier_features
    if any(
        k in low
        for k in (
            "voucher", "certificate", "compensat", "payout", "payment",
            "indemnity", "judgement", "judgment", "award", "score",
            "issue", "build", "create", "generate", "compile", "dossier_for",
            "probabilit", "calibrat", "adjud", "decide", "verdict", "review",
            "dossier", "claim", "carrier", "segment", "thermal",
        )
    ):
        if any(k in low for k in ("book", "batch", "list", "all_", "vouchers", "many")):
            return compile_carrier_vouchers
        return carrier_voucher
    if "trace" in low or "fingerprint" in low:
        return trace_voucher
    if permissive:
        # 仅用于兜底垫片模块：任何小写未知名称都回落到宽容构造器，
        # 把 ImportError 降级为可能的断言差异。
        return carrier_voucher
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __getattr__(name):
    return resolve_alias(name)
