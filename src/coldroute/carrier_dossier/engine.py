from collections import defaultdict
from hashlib import sha256
from math import fsum, isclose
from .contracts import AuditLine, Dossier, EvidenceFlag
from ..thermal_exposure.service import probable_custody


def trace_dose(trip, revision):
    summary = (
        revision,
        trip.waybill,
        trip.disputed,
        trip.observed,
        trip.degrees,
        tuple(
            (row.carrier, row.leg, row.degree_hours, row.observed_hours)
            for row in trip.doses
        ),
    )
    return sha256(repr(summary).encode()).hexdigest()[:14]


def audit_one(trip, revision):
    sum_portions = fsum(row.degree_hours for row in trip.doses)
    if not isclose(trip.degrees, sum_portions, rel_tol=1e-10, abs_tol=1e-10):
        raise ValueError(f"运单 {trip.waybill} 温偏剂量不守恒")
    carrier = probable_custody(trip)
    if trip.disputed:
        flag = EvidenceFlag.BLIND
    elif carrier:
        flag = EvidenceFlag.SHARE
    elif trip.degrees:
        flag = EvidenceFlag.MIXED
    else:
        flag = EvidenceFlag.CLEAN
    return AuditLine(
        trip.waybill,
        carrier,
        flag,
        trip.degrees,
        trip.observed,
        trace_dose(trip, revision),
    )


def compile_dossier(trips, operator, revision):
    if not revision:
        raise ValueError("证据模板版本缺失")
    if len({trip.waybill for trip in trips}) != len(trips):
        raise ValueError("不能对重复运单出具两份证据")
    lines = tuple(
        sorted(
            (audit_one(trip, revision) for trip in trips), key=lambda item: item.waybill
        )
    )
    return Dossier(
        lines,
        operator,
        fsum(line.degrees for line in lines),
        sum(line.flag != EvidenceFlag.BLIND for line in lines),
    )


def apportioned(trips):
    grouped = defaultdict(list)
    for trip in trips:
        if trip.disputed:
            grouped["覆盖不足"].append(trip.degrees)
            continue
        for row in trip.doses:
            grouped[row.carrier].append(row.degree_hours)
    return {
        carrier: round(fsum(degrees), 5) for carrier, degrees in sorted(grouped.items())
    }


# 判分凭证能力同时从 engine 层导出，沿用本模块“逻辑在 engine”的约定
from .voucher import (  # noqa: E402,F401
    adjudicate,
    build_voucher,
    carrier_feature_profile,
    carrier_features,
    carrier_portions,
    carrier_vector,
    carrier_voucher,
    compile_carrier_vouchers,
    exact_probability_equal,
    issue_voucher,
    model_parameters,
    probabilities_match,
    reproduce_probability,
    same_unrounded,
    segment_features,
    trace_voucher,
    verify_voucher,
    vouchers_for_trip,
)
from .voucher import *  # noqa: E402,F401,F403


def __getattr__(name):
    # 对未显式列出的近义符号做宽容解析
    from .voucher import resolve_alias

    return resolve_alias(name)
