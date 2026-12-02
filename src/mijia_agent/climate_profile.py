import hashlib
import json
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CompactEvidence(StrictModel):
    count: Annotated[int, Field(ge=1, le=80)]
    dates: Annotated[list[date], Field(min_length=1, max_length=90)]
    from_: datetime = Field(alias="from")
    to: datetime
    targets: Annotated[list[tuple[float, float]], Field(min_length=1, max_length=80)]
    modes: Annotated[list[tuple[str, float]], Field(max_length=40)] = Field(default_factory=list)
    modeCounts: Annotated[list[tuple[str, int]], Field(max_length=40)] = Field(default_factory=list)

    @field_validator("dates", mode="before")
    @classmethod
    def parse_dates(cls, values: list[date | str]) -> list[date]:
        return [date.fromisoformat(value) if isinstance(value, str) else value for value in values]

    @field_validator("targets", "modes", "modeCounts", mode="before")
    @classmethod
    def parse_pairs(cls, values: list[list[object] | tuple[object, object]]) -> list[tuple[object, object]]:
        return [tuple(value) for value in values]

    @field_validator("from_", "to", mode="before")
    @classmethod
    def require_timezone(cls, value: datetime | str) -> datetime:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.tzinfo is None:
            raise ValueError("evidence timestamps must be timezone-aware")
        return value


class CompactClimateCell(StrictModel):
    roomRef: Annotated[str, Field(pattern=r"^room_[a-f0-9]{24}$")]
    actuatorRef: Annotated[str, Field(pattern=r"^actuator_[a-f0-9]{24}$")]
    timeWindow: Literal["00-06", "06-12", "12-18", "18-24"]
    ambientBand: Literal["below-16", "16-20", "20-24", "24-28", "28-plus"]
    manual: CompactEvidence | None = None
    history: CompactEvidence | None = None


class ClimateProfileRequest(StrictModel):
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    cells: Annotated[list[CompactClimateCell], Field(max_length=80)] = Field(default_factory=list)


class ClimateProfileCell(StrictModel):
    timeWindow: Literal["00-06", "06-12", "12-18", "18-24"]
    ambientBand: Literal["below-16", "16-20", "20-24", "24-28", "28-plus"]
    ambientRange: tuple[float | None, float | None]
    status: Literal["learned", "suggested", "insufficient_evidence"]
    derivedTargetTemperature: float | None
    derivedMode: str | None
    confidence: Annotated[float, Field(ge=0, le=1)]
    supportCount: Annotated[int, Field(ge=0)]
    distinctDates: Annotated[int, Field(ge=0)]
    contributingFrom: datetime | None
    contributingTo: datetime | None
    explanation: Annotated[str, Field(min_length=1, max_length=240)]


class ClimateRoomProfile(StrictModel):
    roomRef: Annotated[str, Field(pattern=r"^room_[a-f0-9]{24}$")]
    actuatorRef: Annotated[str, Field(pattern=r"^actuator_[a-f0-9]{24}$")]
    cells: list[ClimateProfileCell]


class ClimateProfileResponse(StrictModel):
    version: Literal["1"] = "1"
    revision: Annotated[str, Field(pattern=r"^climate_[a-f0-9]{24}$")]
    generatedAt: datetime
    rooms: list[ClimateRoomProfile]


TIME_WINDOWS = ("00-06", "06-12", "12-18", "18-24")
AMBIENT_BANDS = (
    ("below-16", None, 16.0),
    ("16-20", 16.0, 20.0),
    ("20-24", 20.0, 24.0),
    ("24-28", 24.0, 28.0),
    ("28-plus", 28.0, None),
)


def _window(hour: int) -> str:
    return TIME_WINDOWS[min(3, hour // 6)]


def _band(value: float) -> tuple[str, float | None, float | None]:
    for name, low, high in AMBIENT_BANDS:
        if (low is None or value >= low) and (high is None or value < high):
            return name, low, high
    raise AssertionError("unreachable ambient band")


def _weighted_median(values: list[tuple[float, float]]) -> float:
    ordered = sorted(values)
    midpoint = sum(weight for _, weight in ordered) / 2
    cumulative = 0.0
    for value, weight in ordered:
        cumulative += weight
        if cumulative >= midpoint:
            return value
    return ordered[-1][0]


def derive_climate_profile(
    request: ClimateProfileRequest, *, now: datetime | None = None
) -> ClimateProfileResponse:
    generated_at = now or datetime.now(timezone.utc)
    room_actuators = sorted({(item.roomRef, item.actuatorRef) for item in request.cells})
    rooms: list[ClimateRoomProfile] = []
    for room_ref, actuator_ref in room_actuators:
        cells: list[ClimateProfileCell] = []
        room_cells = {
            (item.timeWindow, item.ambientBand): item
            for item in request.cells
            if item.roomRef == room_ref and item.actuatorRef == actuator_ref
        }
        for time_window in TIME_WINDOWS:
            for band_name, low, high in AMBIENT_BANDS:
                compact = room_cells.get((time_window, band_name))
                manual, history = (compact.manual, compact.history) if compact else (None, None)
                manual_dates = set(manual.dates) if manual else set()
                evidence_dates = manual_dates | (set(history.dates) if history else set())
                manual_count, history_count = manual.count if manual else 0, history.count if history else 0
                learned = manual_count >= 6 and len(manual_dates) >= 3
                if learned:
                    assert manual is not None
                    target = round(_weighted_median(manual.targets), 2)
                    counts = sorted(manual.modeCounts, key=lambda item: (-item[1], item[0]))
                    if counts:
                        top_mode, top_count = counts[0]
                        mode = top_mode if top_count >= 3 and (len(counts) == 1 or top_count > counts[1][1]) else None
                    else:
                        mode = None
                    confidence = min(1.0, (manual_count / 10) * min(1.0, len(manual_dates) / 3))
                    first, last = manual.from_, manual.to
                    status = "learned"
                    support_count = manual_count
                    dates = manual_dates
                    explanation = f"基于 {manual_count} 次手动设置、{len(manual_dates)} 个日期计算。"
                elif manual or history:
                    summaries = [item for item in (manual, history) if item]
                    weighted_targets = [item for summary in summaries for item in summary.targets]
                    weighted_modes: dict[str, float] = {}
                    for summary in summaries:
                        for value, weight in summary.modes:
                            weighted_modes[value] = weighted_modes.get(value, 0.0) + weight
                    target = round(_weighted_median(weighted_targets), 2)
                    if weighted_modes:
                        ranked_modes = sorted(weighted_modes.items(), key=lambda item: (-item[1], item[0]))
                        mode = (
                            ranked_modes[0][0]
                            if len(ranked_modes) == 1 or ranked_modes[0][1] > ranked_modes[1][1]
                            else None
                        )
                    else:
                        mode = None
                    confidence = min(
                        0.65,
                        0.15
                        + min(0.35, (manual_count + history_count) * 0.025)
                        + min(0.15, len(evidence_dates) * 0.03),
                    )
                    first, last = min(item.from_ for item in summaries), max(item.to for item in summaries)
                    status = "suggested"
                    support_count = manual_count + history_count
                    dates = evidence_dates
                    explanation = (
                        f"临时建议：基于 {history_count} 个周期状态点和 "
                        f"{manual_count} 次手动设置；更多手动证据可提升为已学习。"
                    )
                else:
                    target = mode = first = last = None
                    confidence = 0.0
                    status = "insufficient_evidence"
                    support_count = 0
                    dates = set()
                    explanation = "证据不足：尚无该时段和温度区间的历史状态或手动设置。"
                cells.append(
                    ClimateProfileCell(
                        timeWindow=time_window,
                        ambientBand=band_name,
                        ambientRange=(low, high),
                        status=status,
                        derivedTargetTemperature=target,
                        derivedMode=mode,
                        confidence=round(confidence, 3),
                        supportCount=support_count,
                        distinctDates=len(dates),
                        contributingFrom=first,
                        contributingTo=last,
                        explanation=explanation,
                    )
                )
        rooms.append(ClimateRoomProfile(roomRef=room_ref, actuatorRef=actuator_ref, cells=cells))
    canonical = json.dumps(
        [room.model_dump(mode="json") for room in rooms],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    revision = "climate_" + hashlib.sha256(canonical.encode()).hexdigest()[:24]
    return ClimateProfileResponse(revision=revision, generatedAt=generated_at, rooms=rooms)
