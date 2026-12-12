"""验收依据的共用读数与归属核对。

田管进度、阶段验收更正联和阶段作业申请都要用同一把尺子：
- 深度按厘米读，兼容「20」「20 厘米」「20cm」等写法；
- 完成率按百分数读；
- 一份耕耘证据只属于一个田块，一个验收号也只能支撑同一田块。
"""
from __future__ import annotations

import re
from typing import Any

from app.store import store

ROUND_MIN_DEPTH_CM = 20.0
DEFAULT_DEDUCTION = 10.0


def text(value: Any) -> str:
    return str(value or "").strip()


def measure_cm(value: Any) -> float | None:
    """从「17」「17 厘米」「17.5cm」里取出数值；读不出就返回 None。"""
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"[0-9]+(?:\.[0-9]+)?", str(value or ""))
    return float(match.group()) if match else None


def percent(value: Any) -> float | None:
    """从「80%」「80」里取出完成率，统一裁剪到 0~100。"""
    number = measure_cm(value)
    if number is None:
        return None
    return max(0.0, min(100.0, number))


def format_percent(value: float) -> str:
    text_value = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text_value}%"


def min_depth(row: dict[str, Any]) -> float:
    return measure_cm(row.get("最小深度")) or ROUND_MIN_DEPTH_CM


def applied_corrections(row: dict[str, Any]) -> list[str]:
    """已扣更正兼容 JSON 数组、逗号分隔文本和空值三种存法。"""
    raw = row.get("已扣更正")
    if isinstance(raw, list):
        return [text(item) for item in raw if text(item)]
    if not raw:
        return []
    return [part.strip() for part in re.split(r"[,，;；]", str(raw)) if part.strip()]


def correction_ref(entry: dict[str, Any]) -> str:
    return text(entry.get("更正联编号")) or f"acceptance:{entry.get('id')}"


def resolve_tillage(ref: Any) -> dict[str, Any] | None:
    """按记录 id 或验收编号找耕耘证据。"""
    raw = text(ref)
    if not raw:
        return None
    if raw.isdigit():
        found = store.find("tillage", int(raw))
        if found is not None:
            return found
    return next(
        (row for row in store.rows("tillage") if text(row.get("验收编号")) == raw),
        None,
    )


def tillage_rows(field_code: str) -> list[dict[str, Any]]:
    code = text(field_code)
    return [row for row in store.rows("tillage") if text(row.get("田块编号")) == code]


def acceptance_owners(acceptance_no: str) -> set[str]:
    """收集某个验收号已经出现过的田块，用来拦「别田验收值」。"""
    number = text(acceptance_no)
    owners: set[str] = set()
    if not number:
        return owners
    for row in store.rows("tillage"):
        if text(row.get("验收编号")) == number and text(row.get("田块编号")):
            owners.add(text(row.get("田块编号")))
    for row in store.rows("acceptance"):
        if text(row.get("原验收号")) == number and text(row.get("田块编号")):
            owners.add(text(row.get("田块编号")))
        if text(row.get("复验验收号")) == number and text(row.get("田块编号")):
            owners.add(text(row.get("田块编号")))
    return owners


def evidence_verdict(
    field_code: str,
    ref: Any = None,
    *,
    min_cm: float = ROUND_MIN_DEPTH_CM,
    require_confirmed: bool = True,
    prefer_correction: str = "",
    ignore: str = "",
) -> tuple[dict[str, Any] | None, str]:
    """核对一份耕耘证据：同田、可用、深度够、且已确认。

    ``ignore`` 用来排除已知不合格的原验收号，避免重新核对时又把它选回来。
    """
    field = text(field_code)
    if not field:
        return None, "缺少田块编号，无法核对耕耘证据归属"
    ignored = text(ignore)
    if ref:
        row = resolve_tillage(ref)
        if row is None:
            return None, f"耕耘证据「{text(ref)}」不存在，不能作为本田依据"
        row_field = text(row.get("田块编号"))
        number = text(row.get("验收编号"))
        if not row_field:
            return None, f"耕耘证据「{text(ref)}」未登记田块编号，无法核验归属"
        if row_field != field:
            return None, (
                f"别田的验收值不能支撑本田进入下一道农事："
                f"证据「{text(ref)}」属于 {row_field}，不是 {field}"
            )
        if ignored and number and number == ignored:
            return None, f"验收号「{ignored}」是本次待复验的原依据，不能再次作为新凭据"
        if row.get("status") == "已撤回":
            return None, f"耕耘证据「{text(ref)}」已撤回，不能作为本田依据"
        if require_confirmed and row.get("status") != "已确认":
            return None, f"耕耘证据「{text(ref)}」尚未确认，不能作为本田依据"
        depth = measure_cm(row.get("耕地深度"))
        if depth is None:
            return None, f"耕耘证据「{text(ref)}」缺少可读的耕地深度"
        if depth < min_cm:
            return None, (
                f"耕耘证据「{text(ref)}」耕地深度 {depth:g} 厘米，"
                f"不足本轮 {min_cm:g} 厘米最小要求"
            )
        owners = acceptance_owners(number)
        if owners and field not in owners:
            return None, (
                f"验收号「{number}」属于 {'、'.join(sorted(owners))}，"
                f"不能支撑 {field} 进入下一道农事"
            )
        return row, ""

    candidates = [
        row for row in tillage_rows(field)
        if row.get("status") != "已撤回"
        and (not require_confirmed or row.get("status") == "已确认")
        and (text(row.get("验收编号")) != ignored or not ignored)
        and (measure_cm(row.get("耕地深度")) or 0) >= min_cm
        and (not prefer_correction or text(row.get("关联更正联")) == prefer_correction)
    ]
    if not candidates:
        return None, f"{field} 没有可核对的耕耘证据（同田、深度不少于 {min_cm:g} 厘米）"
    return max(candidates, key=lambda row: int(row.get("id", 0))), ""


def find_progress(field_code: str, stage: str = "", *, exclude: int | None = None):
    rows = [
        row for row in store.rows("progress")
        if text(row.get("田块编号")) == text(field_code)
        and (not stage or text(row.get("当前阶段")) == text(stage))
        and row.get("status") != "已撤回"
        and row.get("id") != exclude
    ]
    return max(rows, key=lambda row: int(row.get("id", 0))) if rows else None


def resolve_progress(ref: Any) -> dict[str, Any] | None:
    raw = text(ref)
    if not raw:
        return None
    if raw.isdigit():
        row = store.find("progress", int(raw))
        if row is not None:
            return row
    return next(
        (row for row in store.rows("progress") if text(row.get("登记编号")) == raw),
        None,
    )


def corrections_for(
    field_code: str,
    stage: str = "",
    *,
    statuses: tuple[str, ...] = ("待复验",),
    exclude: int | None = None,
) -> list[dict[str, Any]]:
    # 空阶段表示「该田所有阶段」；绝不能当成阶段名去比较，
    # 否则待复验的更正联会被静默放过。
    code = text(field_code)
    rows = []
    for row in store.rows("acceptance"):
        if text(row.get("田块编号")) != code:
            continue
        if stage and text(row.get("作业阶段")) != text(stage):
            continue
        if row.get("status") not in statuses:
            continue
        if exclude is not None and row.get("id") == exclude:
            continue
        rows.append(row)
    return rows


def open_corrections(field_code: str, stage: str = "") -> list[dict[str, Any]]:
    return corrections_for(field_code, stage, statuses=("草稿", "待复验"))


def is_deducted(progress: dict[str, Any], correction: dict[str, Any]) -> bool:
    return correction_ref(correction) in applied_corrections(progress)


def mark_deducted(progress: dict[str, Any], correction: dict[str, Any]) -> None:
    refs = applied_corrections(progress)
    refs.append(correction_ref(correction))
    progress["已扣更正"] = refs


def deduction_points(correction: dict[str, Any]) -> float:
    value = measure_cm(correction.get("扣减完成率"))
    if value is None:
        return DEFAULT_DEDUCTION
    return max(0.0, min(100.0, value))


def apply_correction_deduction(
    progress: dict[str, Any],
    field_code: str,
    stage: str,
    correction: dict[str, Any],
) -> dict[str, Any] | None:
    """把一张确认时判定为不足的更正联扣到指定进度上，每张只扣一次。

    只扣这一张，不顺手把同田同阶段其他更正也扣上，避免一次更新把多次
    现场更正重复记到同一条进度；只有现场复测深度低于本轮最小要求的才扣。
    """
    if progress is None or correction is None:
        return None
    if is_deducted(progress, correction):
        return None
    if correction.get("扣减于进度") not in (None, "", str(progress["id"])):
        return None
    actual = measure_cm(correction.get("实际验收深度"))
    if actual is None or correction.get("status") not in ("待复验", "复验通过"):
        return None
    if actual >= min_depth(correction):
        return None
    mark_deducted(progress, correction)
    correction["扣减于进度"] = str(progress["id"])
    correction["扣减状态"] = "已扣减"
    before = percent(progress.get("完成率"))
    if before is not None:
        progress["完成率"] = format_percent(
            max(0.0, before - deduction_points(correction))
        )
    return correction


def accepted_application(ref: Any) -> dict[str, Any] | None:
    raw = text(ref)
    if not raw:
        return None
    if raw.isdigit():
        found = store.find("stageapply", int(raw))
        if found is not None:
            return found
    return next(
        (row for row in store.rows("stageapply") if text(row.get("申请编号")) == raw),
        None,
    )


def slot_holder(slot: str, shift: str, *, zone: str = "", exclude: int | None = None):
    """同一时段同一班次（同一可用地块）当前真正占用的申请。"""
    if not text(slot):
        return None
    active = ("已受理", "已开工")
    holders = [
        row for row in store.rows("stageapply")
        if text(row.get("时段")) == text(slot)
        and (not shift or text(row.get("班次")) == text(shift))
        and (not zone or text(row.get("地块区域")) == text(zone))
        and row.get("status") in active
        and row.get("id") != exclude
    ]
    return max(holders, key=lambda row: int(row.get("id", 0))) if holders else None
