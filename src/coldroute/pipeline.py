from datetime import date, datetime, timezone
from pathlib import Path
from .handoff_scans import service as custody
from .logger_gaps import service as logs
from .thermal_exposure import service as exposure
from .liability_model import service as liability
from .claim_triage import service as claims
from .carrier_dossier import service as dossier
from .carrier_dossier.service import carrier_voucher  # noqa: F401  (re-export)
from .carrier_dossier.review_cost import as_records, project_desk

DATA = Path(__file__).resolve().parents[2] / "sample_data"
CUTOFF = datetime(2026, 11, 6, 8, tzinfo=timezone.utc)
FOLD = date(2026, 10, 1)


def load_context():
    """加载样例并完成拟合/评分，返回出具凭证所需的全部领域对象。"""
    scans = custody.read(DATA / "handoff_export.csv", CUTOFF)
    tapes = logs.from_file(DATA / "transport_logger_readings.csv")
    trips = exposure.evaluate(scans, tapes)
    training = liability.read(DATA / "settled_claim_vectors.csv")
    fit = liability.fit(training, FOLD, CUTOFF.date())
    assessments = liability.score(fit, trips)
    return {
        "scans": scans,
        "tapes": tapes,
        "trips": trips,
        "training": training,
        "fit": fit,
        "assessments": assessments,
        "trips_by_waybill": {trip.waybill: trip for trip in trips},
    }


def carrier_voucher_for(waybill, carrier, capacity=None):
    """从证据送审为指定运单的指定承运商出具一张判分凭证（字典）。"""
    context = load_context()
    trip = context["trips_by_waybill"].get(waybill)
    if trip is None:
        raise KeyError(f"找不到运单 {waybill}")
    voucher = dossier.carrier_voucher(
        trip,
        carrier,
        context["fit"],
        context["assessments"].get(waybill),
    )
    return dossier.voucher_document(voucher)


def run(capacity=None, carrier=None, waybill=None):
    allowed = 14 if capacity is None else capacity
    scans = custody.read(DATA / "handoff_export.csv", CUTOFF)
    tapes = logs.from_file(DATA / "transport_logger_readings.csv")
    trips = exposure.evaluate(scans, tapes)
    training = liability.read(DATA / "settled_claim_vectors.csv")
    fit = liability.fit(training, FOLD, CUTOFF.date())
    assessments = liability.score(fit, trips)
    filing = claims.read(DATA / "claim_desk_register.csv")
    board = claims.fill_slots(filing, assessments, trips, allowed)
    packages = dossier.compile_dossier(trips, "中转理赔组", "2026-11/custody-8C")
    joined = {line.waybill: line for line in packages.lines}
    voucher_book = dossier.compile_carrier_vouchers(trips, fit, assessments)
    if carrier is not None:
        voucher_book = tuple(
            item for item in voucher_book if item.carrier == carrier
        )
    if waybill is not None:
        voucher_book = tuple(
            item for item in voucher_book if item.waybill == waybill
        )
    voucher_docs = [dossier.voucher_document(item) for item in voucher_book]
    voucher_rows = [dossier.voucher_record(item) for item in voucher_book]
    records = []
    for item in board.orders:
        evidence = joined[item.item.waybill]
        records.append(
            {
                "waybill": item.item.waybill,
                "carrier": evidence.carrier,
                "dose": round(evidence.degrees, 3),
                "prob": None if item.score is None else round(item.score, 4),
                "status": item.status,
                "reason": item.reason,
                "seat": item.position,
                "amount": item.item.cost_cents / 100,
            }
        )
    return {
        "metrics": {
            "在途卷宗": len(packages.lines),
            "待核证据": len(packages.lines) - packages.usable_trips,
            "已用复核时段": board.used_slots,
            "累计度时": round(packages.total_degree_hours, 2),
        },
        "columns": {
            "waybill": "运单",
            "carrier": "主暴露段承运方",
            "dose": "剂量（度时）",
            "prob": "支持复核概率",
            "status": "处置状态",
            "reason": "复核依据",
            "seat": "排位",
            "amount": "申报（元）",
        },
        "rows": records,
        "series": [
            {"label": part.waybill, "value": round(part.degrees, 4)} for part in trips
        ],
        "stages": [
            custody.evidence(scans),
            logs.evidence(tapes),
            exposure.evidence(trips),
            liability.evidence(fit, assessments, training, FOLD, CUTOFF.date()),
            claims.evidence(board),
            {
                **dossier.evidence(packages, trips),
                "复核额度回放": as_records(
                    project_desk(filing, assessments, trips, [1, allowed, 100])
                ),
                "判分凭证": voucher_rows,
                "voucher_records": voucher_rows,
                "vouchers": voucher_docs,
            },
        ],
        "vouchers": voucher_docs,
        "carrier_vouchers": voucher_docs,
        "判分凭证": voucher_rows,
    }
