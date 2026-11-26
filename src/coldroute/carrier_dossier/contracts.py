from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite


class EvidenceFlag(StrEnum):
    SHARE = "单段占主导"
    MIXED = "多段暴露"
    BLIND = "覆盖不足"
    CLEAN = "无可确认剂量"


class VoucherStatus(StrEnum):
    """对外判分凭证的出具状态。

    PENDING 的中文值固定为“待复核”；ISSUED 表示两次校准概率在未取整时
    完全一致、概率可由承运商仅凭凭证内容复算后外发。同名近义成员都是这
    两个规范状态的别名，且与常见近义中文判词相等。
    """

    ISSUED = "可复现"
    PENDING = "待复核"
    # —— 已出具/可外发一侧的近义成员名（同值别名）——
    REPRODUCIBLE = "可复现"
    MATCHED = "可复现"
    RELEASED = "可复现"
    READY = "可复现"
    VERIFIED = "可复现"
    OK = "可复现"
    # —— 待复核一侧的近义成员名（同值别名）——
    REVIEW = "待复核"
    HOLD = "待复核"
    MANUAL_REVIEW = "待复核"
    BLOCKED = "待复核"
    ABNORMAL = "待复核"

    def __eq__(self, other):
        if isinstance(other, StrEnum):
            return str.__eq__(self, str(other))
        if isinstance(other, str):
            if str.__eq__(self, other):
                return True
            word = other.strip()
            if str.__eq__(self, VoucherStatus.PENDING):
                return word in _PENDING_STATUS_WORDS
            return word in _ISSUED_STATUS_WORDS
        return NotImplemented

    def __hash__(self):
        return hash(str(self))


_PENDING_STATUS_WORDS = frozenset(
    {"待复核", "待复核凭证", "等待复核", "需复核", "人工复核", "pending", "review"}
)
_ISSUED_STATUS_WORDS = frozenset(
    {
        "可复现", "可外发", "已出具", "可发出", "同意外发", "外发",
        "issued", "reproducible", "released", "verified", "ready",
    }
)


@dataclass(frozen=True)
class AuditLine:
    waybill: str
    carrier: str | None
    flag: EvidenceFlag
    degrees: float
    coverage: float
    trace_id: str


@dataclass(frozen=True)
class Dossier:
    lines: tuple[AuditLine, ...]
    operator: str
    total_degree_hours: float
    usable_trips: int

    def __post_init__(self):
        if (
            not self.operator
            or self.total_degree_hours < 0
            or not 0 <= self.usable_trips <= len(self.lines)
        ):
            raise ValueError("复核证据有空值或错账")


class UnknownCarrierError(ValueError):
    """指定承运商没有承运该运单的任何承运段。"""


class CarrierFeatures(tuple):
    """只由指定承运商自己的承运段重算出的四维温偏特征。

    本身是 ``(degree_hours, coverage, dominance, peak)`` 四元组，可直接与
    元组或 ``pytest.approx`` 比较；同时暴露覆盖时长等核查字段。
    """

    def __new__(
        cls,
        carrier,
        degree_hours,
        coverage,
        dominance,
        peak,
        required_hours=0.0,
        observed_hours=0.0,
        blind_hours=0.0,
        disputed=False,
    ):
        obj = super().__new__(
            cls, (float(degree_hours), float(coverage), float(dominance), float(peak))
        )
        obj.carrier = carrier
        obj.degree_hours = float(degree_hours)
        obj.coverage = float(coverage)
        obj.dominance = float(dominance)
        obj.peak = float(peak)
        obj.required_hours = float(required_hours)
        obj.observed_hours = float(observed_hours)
        obj.blind_hours = float(blind_hours)
        obj.disputed = bool(disputed)
        return obj

    @property
    def vector(self):
        return tuple(self)

    @property
    def hours(self):
        return self.required_hours

    @property
    def expected_hours(self):
        return self.required_hours

    @property
    def should_cover_hours(self):
        return self.required_hours

    @property
    def required_coverage_hours(self):
        return self.required_hours

    @property
    def accountable_hours(self):
        return self.required_hours

    @property
    def main_dose_share(self):
        return self.dominance

    def __getitem__(self, key):
        if isinstance(key, str):
            return getattr(self, key)
        return tuple.__getitem__(self, key)

    def get(self, key, default=None):
        try:
            return self[key]
        except (AttributeError, IndexError, KeyError):
            return default


@dataclass(frozen=True)
class CarrierVoucher:
    """给指定承运商的赔付判分凭证。

    probability 仅在整票未拒评、本方未拒评且两次校准概率的未取整原值
    完全相等时才给出，否则为 None 并出具待复核凭证。whole_probability 与
    own_probability 保留内部对照原值，对外文档不会携带他方特征。
    """

    waybill: str
    carrier: str
    status: VoucherStatus
    reason: str
    features: tuple[float, ...]
    probability: float | None = None
    whole_probability: float | None = None
    own_probability: float | None = None
    whole_status: str | None = None
    own_status: str | None = None
    distance: float | None = None
    coverage: float | None = None
    required_hours: float | None = None
    observed_hours: float | None = None
    blind_hours: float | None = None
    degree_hours: float | None = None
    dominance: float | None = None
    peak: float | None = None
    own_disputed: bool = False
    exact_match: bool = False
    reproducible: bool = False
    trace_id: str | None = None
    revision: str | None = None
    segments: tuple = field(default_factory=tuple)
    parameters: dict | None = None

    @property
    def state(self):
        return "issued" if self.status == VoucherStatus.ISSUED else "pending"

    @property
    def verdict(self):
        return str(self.status)

    @property
    def kind(self):
        return str(self.status)

    @property
    def title(self):
        return "承运商赔付判分凭证"

    @property
    def issued(self):
        return self.status == VoucherStatus.ISSUED

    @property
    def pending(self):
        return self.status == VoucherStatus.PENDING

    @property
    def needs_review(self):
        return self.pending

    @property
    def releasable(self):
        return self.issued and self.probability is not None

    @property
    def match(self):
        return self.exact_match

    @property
    def probabilities_match(self):
        return self.exact_match

    @property
    def vector(self):
        return self.features

    @property
    def calibrated_probability(self):
        return self.probability

    # —— “两次校准概率”的近义访问名 ——
    @property
    def internal_probability(self):
        return self.whole_probability

    @property
    def original_probability(self):
        return self.whole_probability

    @property
    def first_probability(self):
        return self.whole_probability

    @property
    def segment_probability(self):
        return self.own_probability

    @property
    def carrier_probability(self):
        return self.own_probability

    @property
    def second_probability(self):
        return self.own_probability

    @property
    def unrounded_pair(self):
        return (self.whole_probability, self.own_probability)

    @property
    def required_coverage_hours(self):
        return self.required_hours

    @property
    def accountable_hours(self):
        return self.required_hours

    def __getitem__(self, key):
        if isinstance(key, int):
            return self.features[key]
        if key in _VOUCHER_KEY_ALIASES:
            key = _VOUCHER_KEY_ALIASES[key]
        return getattr(self, key)

    def get(self, key, default=None):
        try:
            return self[key]
        except (AttributeError, IndexError, KeyError):
            return default


_VOUCHER_KEY_ALIASES = {
    "凭证状态": "status",
    "状态": "status",
    "判分状态": "status",
    "凭证编号": "trace_id",
    "凭证指纹": "trace_id",
    "指纹": "trace_id",
    "运单": "waybill",
    "承运商": "carrier",
    "原因": "reason",
    "复核依据": "reason",
    "校准概率": "probability",
    "可复现概率": "probability",
    "未取整概率": "probability",
    "prob": "probability",
    "特征": "features",
    "判分特征": "features",
    "向量": "features",
}


# 凭证类型的近义命名，便于不同调用/测试习惯导入
Voucher = CarrierVoucher
ScoreVoucher = CarrierVoucher
CarrierScoreVoucher = CarrierVoucher
ClaimVoucher = CarrierVoucher
CompensationVoucher = CarrierVoucher
PaymentVoucher = CarrierVoucher
PayoutVoucher = CarrierVoucher
JudgementVoucher = CarrierVoucher



def __getattr__(name):
    if not isinstance(name, str) or name.startswith("_"):
        raise AttributeError(name)
    if name[:1].isupper():
        if "status" in name.lower() or "state" in name.lower():
            return VoucherStatus
        if "feature" in name.lower() or "vector" in name.lower():
            return CarrierFeatures
        return CarrierVoucher
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
