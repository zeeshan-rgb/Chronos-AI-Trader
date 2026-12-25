"""
Shared, versioned contracts of the trading pipeline.

Every object carries the trade's `trace_id`, so one id leads from the first
scan to the closed trade. Numbers must be finite: NaN never reaches an order.
"""
import time
import uuid
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = 1
Side = Literal["BUY", "SELL"]


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: int = SCHEMA_VERSION
    trace_id: str
    created: float = Field(default_factory=time.time)


def _check_levels(side, entry, stop, target):
    ok = stop < entry < target if side == "BUY" else target < entry < stop
    if not ok:
        raise ValueError(f"{side} needs the stop and target on opposite sides "
                         f"of the entry (stop {stop}, entry {entry}, target {target})")


class TradeCandidate(Contract):
    id: str = Field(default_factory=lambda: new_id("cand"))
    symbol: str
    asset_type: str
    interval: str
    direction: Side
    strategy: str
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    targets: list[float] = Field(min_length=1)
    level: float = Field(gt=0)              # the price the setup hangs on
    detected_at: float
    bar_time: float                         # close time of the bar that made it
    expires_at: float
    data_source: str
    simulated: bool = False
    regime: str = "unknown"
    indicators: dict[str, Any] = {}
    reasons: list[str] = []
    news: dict[str, Any] = {}
    council: dict[str, Any] = {}
    india: dict[str, Any] = {}              # the Indian market when it was found
    setup_score: float = Field(ge=0, le=100)   # a ranking, NOT a probability
    invalidation: float = Field(gt=0)
    status: Literal["potential", "confirmed", "triggered", "expired",
                    "invalidated"] = "potential"

    @model_validator(mode="after")
    def _levels(self):
        _check_levels(self.direction, self.entry, self.stop, self.targets[-1])
        return self


class EntryPlan(Contract):
    candidate_id: str
    state: Literal["potential", "confirmed", "triggered", "expired", "invalidated"]
    checks: list[dict[str, Any]] = []
    confirmed_bar: Optional[float] = None
    price: Optional[float] = None
    reason: str = ""


class ExitPlan(Contract):
    side: Side
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    stop_rule: str
    target: float = Field(gt=0)
    partial_at_r: float = Field(1.0, gt=0)
    partial_fraction: float = Field(0.5, ge=0, lt=1)
    partial2_at_r: float = Field(2.0, gt=0)
    partial2_fraction: float = Field(0.5, ge=0, lt=1)   # of what is left
    breakeven: bool = True
    trail_start_r: float = Field(1.8, gt=0)
    trail_atr: float = Field(1.8, gt=0)
    max_hold_sec: Optional[float] = None
    flat_by: Optional[float] = None         # session close, unix time
    invalidation: Optional[float] = None    # close beyond this = out

    @model_validator(mode="after")
    def _levels(self):
        _check_levels(self.side, self.entry, self.stop, self.target)
        return self

    @property
    def reward_risk(self):
        return abs(self.target - self.entry) / abs(self.entry - self.stop)


class TargetCheck(Contract):
    """Which target the Time Machine would pick for one setup. In R, the
    distance from entry to stop; the stop itself is only read."""
    candidate_id: str
    status: Literal["ok", "insufficient_data", "error"]
    entry: float                    # the setup's numbers it was made for
    stop: float
    target: float
    today: Optional[float] = None
    best: Optional[float] = None
    why: str = ""
    rows: list[dict] = Field(default_factory=list)
    runs: int = 0
    seed: int = 1
    days: int = 0
    candles: int = 0


class SimulationResult(Contract):
    id: str = Field(default_factory=lambda: new_id("sim"))
    kind: str
    status: Literal["ok", "insufficient_data"]
    symbol: str
    seed: Optional[int] = None
    runs: int = 0
    metrics: dict[str, Any] = {}
    assumptions: list[str] = []
    warnings: list[str] = []


class PositionSize(Contract):
    qty: float = Field(ge=0)
    unit: str = "units"
    risk_amount: float = Field(ge=0)        # account currency, costs included
    risk_pct: float = Field(ge=0)
    notional: float = Field(ge=0)
    margin: float = Field(ge=0)
    est_costs: float = Field(ge=0)
    fx: float = Field(gt=0)                 # quote currency -> account currency
    limited_by: str
    problems: list[str] = []


class RiskDecision(Contract):
    verdict: Literal["PASS", "BLOCK"]
    rules: list[dict[str, Any]]
    reasons: list[str] = []


class OrderIntent(Contract):
    id: str = Field(default_factory=lambda: new_id("ord"))
    action: Literal["OPEN", "CLOSE"] = "OPEN"
    symbol: str
    asset_type: str
    side: Side
    qty: float = Field(gt=0)
    price: float = Field(gt=0)
    price_low: float = Field(gt=0)          # approved price band
    price_high: float = Field(gt=0)
    stop: float = Field(gt=0)
    targets: list[float] = Field(min_length=1)
    adapter: str
    source: str
    close_ref: Optional[str] = None         # what a CLOSE closes


class ApprovalRecord(Contract):
    id: str = Field(default_factory=lambda: new_id("appr"))
    order_id: str
    fingerprint: str
    approver: str
    expires: float


class ExecutionResult(Contract):
    order_id: str
    ok: bool
    state: str
    broker_ref: Optional[str] = None
    fill_price: Optional[float] = None
    fill_qty: Optional[float] = None
    error: str = ""


class TradePerformance(Contract):
    order_id: str
    symbol: str
    side: Side
    strategy: str
    regime: str = "unknown"
    source: str
    simulated: bool = False
    pnl: float                              # account currency, after costs
    costs: float
    r_multiple: Optional[float]
    opened_at: float
    closed_at: float
    close_reason: str
    interval: Optional[str] = None          # None: written before this was kept
