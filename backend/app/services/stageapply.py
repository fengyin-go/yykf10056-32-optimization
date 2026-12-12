"""阶段作业申请领域服务：受理、现场开工、时段占用与让位。

一块田进入下一道农事之前，申请必须引用同田、够深、已确认的耕耘凭据；
已受理的申请占住本班唯一一块可作区域，后来者要么等它让出时段，
要么改排；未复验的更正联不能靠「开工」跨过去。
"""
from __future__ import annotations

from typing import Any

from app.services import evidence
from app.services.base import BaseModuleService
from app.store import store

ACTIVE = ("已受理", "已开工")


def _unverified_original(field: str, stage: str) -> str:
    """同田该阶段还在待复验的原验收号，不能再被当成新凭据。"""
    rows = evidence.corrections_for(field, stage, statuses=("待复验",))
    return evidence.text(rows[0].get("原验收号")) if rows else ""


class StageApplyService(BaseModuleService):
    MODULE = "stageapply"
    ENTITY = "阶段作业申请"
    OPERATION_TERM = "受理申请"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "申请编号", "田块编号", "作业阶段", "时段", "班次", "地块区域",
        "关联进度", "引用验收号", "原申请", "登记编号", "负责人",
        "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["田块编号", "作业阶段", "时段"]
    STATUS_ORDER = ["草稿", "已受理", "已开工", "已完工", "已让位", "已撤回"]
    ACTION_RULES = {
        "受理申请": "已受理",
        "现场开工": "已开工",
        "完工": "已完工",
        "让出时段": "已让位",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["让出时段", "撤回记录"]
    EXTRA_MODULES = ("acceptance",)

    # ---- 登记 -------------------------------------------------------------

    def _create_entry(self, values: dict[str, Any]):
        field = evidence.text(values.get("田块编号"))
        stage = evidence.text(values.get("作业阶段"))
        missing = [
            name for name in self.REQUIRED_FIELDS if not evidence.text(values.get(name))
        ]
        if missing:
            return None, missing
        progress = evidence.find_progress(field)
        entry = {"id": store.next_id(store.rows(self.MODULE))}
        entry.update({name: values.get(name) for name in self.LIST_FIELDS})
        entry["田块编号"] = field
        entry["作业阶段"] = stage
        entry["申请编号"] = (
            evidence.text(values.get("申请编号")) or f"APP-{field}-{entry['id']}"
        )
        entry["时段"] = evidence.text(values.get("时段"))
        entry["班次"] = evidence.text(values.get("班次"))
        entry["地块区域"] = evidence.text(values.get("地块区域"))
        entry["引用验收号"] = evidence.text(values.get("引用验收号"))
        entry["原申请"] = evidence.text(values.get("原申请"))
        entry["关联进度"] = evidence.text(values.get("关联进度")) or (
            evidence.text(progress.get("登记编号")) if progress else ""
        )
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        store.rows(self.MODULE).append(entry)
        return entry, []

    # ---- 受理 ---------------------------------------------------------

    def _accept(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        field = evidence.text(entry.get("田块编号"))
        stage = evidence.text(entry.get("作业阶段"))
        if entry.get("status") != "草稿":
            return None, f"申请当前为「{entry.get('status')}」，只有草稿才能受理"

        blocking = self._blocking_correction(entry, field, stage)
        if blocking is not None:
            return None, (
                f"更正联 {evidence.correction_ref(blocking)} 尚未复验，"
                f"不能确认新作业并受理下一阶段"
            )

        cited = evidence.text(entry.get("引用验收号"))
        if cited:
            proof, why = evidence.evidence_verdict(
                field,
                cited,
                min_cm=evidence.min_depth(entry),
                require_confirmed=True,
            )
            if proof is None:
                return None, f"不能受理：{why}"

        holder = evidence.slot_holder(
            entry.get("时段"), entry.get("班次"),
            zone=evidence.text(entry.get("地块区域")), exclude=entry.get("id"),
        )
        if holder is not None:
            return None, (
                f"时段「{evidence.text(entry.get('时段'))}」"
                f"{'班次 ' + evidence.text(entry.get('班次')) if evidence.text(entry.get('班次')) else ''}"
                f" 已被申请 {evidence.text(holder.get('申请编号'))} 占了本班唯一可作区域，"
                f"需先等它让出时段或重排"
            )

        entry["status"] = "已受理"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["受理记录"] = f"受理于 {entry.get('时段')} / {entry.get('班次') or '未分班'}"
        return entry, f"申请已受理，占住 {evidence.text(entry.get('时段'))} 的本班可作区域"

    def _blocking_correction(self, entry, field: str, stage: str):
        """找到与这次申请直接相关、且尚未复验的更正联。

        更正联按田块作用：同一块田还有待复验的现场更正，说明这块田
        正处在待补耕，不能受理新的下一阶段；别的田不受影响。
        申请引用的是已复验的新凭据（如补耕 21 厘米）时也不受此拦。
        """
        open_rows = [
            row for row in evidence.open_corrections(field)
            if row.get("status") == "待复验"
            and evidence.measure_cm(row.get("实际验收深度")) is not None
        ]
        if not open_rows:
            return None
        cited = evidence.text(entry.get("引用验收号"))
        if cited:
            for row in open_rows:
                if cited == evidence.text(row.get("复验验收号")):
                    # 引用的仍是待复验的原依据本身，不能绕过。
                    return row
        return open_rows[0]

    # ---- 开工与完工 -----------------------------------------------------

    def _start(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("已受理", "已让位"):
            return None, (
                f"申请当前为「{entry.get('status')}」，只有已受理或已让位"
                f"（在原时段被接走后要求从原入口继续）才能现场开工"
            )
        field = evidence.text(entry.get("田块编号"))
        stage = evidence.text(entry.get("作业阶段"))
        previously_released = entry.get("status") == "已让位"

        # 按现场请求的开工凭据核对；没有引用号时，才回落到该田该阶段
        # 已复验的更正联或最新合格凭据。
        submitted = evidence.text(entry.get("引用验收号"))
        proof, why = evidence.evidence_verdict(
            field,
            submitted or None,
            min_cm=evidence.min_depth(entry),
            require_confirmed=True,
            ignore=_unverified_original(field, stage),
        )
        if proof is None and not submitted:
            passed = evidence.corrections_for(field, stage, statuses=("复验通过",))
            proof, why = evidence.evidence_verdict(
                field,
                None,
                min_cm=evidence.min_depth(entry),
                require_confirmed=True,
                prefer_correction=(
                    evidence.correction_ref(passed[0]) if passed else ""
                ),
                ignore=_unverified_original(field, stage),
            )
        if proof is None:
            return None, f"不能确认开工：{why}"

        # 同田还有未复验的现场更正，不论它挂在哪个阶段，都不能确认新作业
        # 已经开始；否则 17 厘米会被下一阶段直接沿用。
        pending = evidence.corrections_for(field, statuses=("待复验",))
        if pending:
            row = pending[0]
            actual = evidence.measure_cm(row.get("实际验收深度"))
            depth_text = f"{actual:g} 厘米" if actual is not None else "现场复测"
            return None, (
                f"更正联 {evidence.correction_ref(row)} {depth_text}尚未复验，"
                f"不能确认新作业已经开始"
            )

        holder = evidence.slot_holder(
            entry.get("时段"), entry.get("班次"),
            zone=evidence.text(entry.get("地块区域")), exclude=entry.get("id"),
        )
        if holder is not None:
            return None, (
                f"原时段已被申请 {evidence.text(holder.get('申请编号'))} 实际接走，"
                f"应在重排后开工"
            )
        if previously_released:
            # 已经从原入口让出、相邻请求也接走后又归还：只有时段重新空出来
            # 才允许从原入口继续，避免两个申请同时认为自己能开工。
            entry["恢复说明"] = "原时段已重新空出，从原入口继续"

        entry["引用验收号"] = evidence.text(proof.get("验收编号"))
        entry["开工凭据"] = str(proof["id"])
        entry["status"] = "已开工"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, (
            f"现场开工已确认，引用验收号 "
            f"{evidence.text(proof.get('验收编号')) or proof['id']}"
        )

    def _finish(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "已开工":
            return None, f"申请当前为「{entry.get('status')}」，只有已开工才能完工"
        entry["status"] = "已完工"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, "阶段作业已完工，保留开工时引用的验收号"

    # ---- 让位 ---------------------------------------------------------

    def _release(self, entry: dict[str, Any], remark: str = "") -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("已受理", "已开工"):
            return None, f"申请当前为「{entry.get('status')}」，没有可让出的时段"
        entry["status"] = "已让位"
        entry["pending"] = False
        entry["abnormal"] = True
        entry["让位原因"] = remark or "相邻请求实际接原时段"
        entry["已让时段"] = evidence.text(entry.get("时段"))
        return entry, (
            f"申请已让出时段「{evidence.text(entry.get('时段'))}」，"
            f"相邻请求可实际领取该时段"
        )

    def _run_action(self, entry_id: int, action: str, remark: str = ""):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if action == "受理申请":
            return self._accept(entry)
        if action == "现场开工":
            return self._start(entry)
        if action == "完工":
            return self._finish(entry)
        if action == "让出时段":
            return self._release(entry, remark)
        if action == "撤回记录":
            if entry.get("status") == "已撤回":
                return None, "申请已撤回"
            if entry.get("status") in ("已开工", "已完工"):
                return None, "已开工或已完工的作业不能撤回，请走完工或更正联"
            entry["status"] = "已撤回"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, "申请已撤回"
        return None, f"动作「{action}」暂未支持"

    # ---- 查询 ---------------------------------------------------------

    def slot_plan(self, entry_id: int) -> dict[str, Any]:
        """回查下一次是从原时段继续，还是需要重排。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "error": f"申请 {entry_id} 不存在"}
        field = evidence.text(entry.get("田块编号"))
        slot = evidence.text(entry.get("时段"))
        shift = evidence.text(entry.get("班次"))
        holder = evidence.slot_holder(
            slot, shift, zone=evidence.text(entry.get("地块区域")), exclude=entry_id
        )
        if entry.get("status") in ("已受理", "已开工") and holder is None:
            mode = "continue"
            advice = f"从原时段 {slot} 继续办理，无需重排"
        elif holder is not None and holder.get("id") != entry_id:
            mode = "reschedule"
            advice = (
                f"需重排：原时段已被 {evidence.text(holder.get('申请编号'))} 实际接走"
            )
        elif entry.get("status") == "已让位":
            mode = "reschedule"
            advice = (
                f"需重排：原申请已让出时段 {evidence.text(entry.get('已让时段')) or slot}，"
                f"原时段不再由本田持有"
            )
        elif entry.get("status") == "已撤回":
            mode = "reschedule"
            advice = "需重排：原申请已撤回"
        elif entry.get("status") == "已完工":
            mode = "completed"
            advice = "原作业已完工，保留开工时引用的验收号，无需再排"
        else:
            mode = "reschedule"
            advice = (
                f"需重排：当前申请状态为「{entry.get('status')}」，"
                f"尚未取得该时段的开工凭据"
            )
        trace = self._trace(field, evidence.text(entry.get("申请编号")))
        return {
            "ok": True,
            "entry_id": entry_id,
            "field_code": field,
            "stage": evidence.text(entry.get("作业阶段")),
            "slot": slot,
            "shift": shift,
            "mode": mode,
            "advice": advice,
            "slot_holder": (
                evidence.text(holder.get("申请编号")) if holder is not None else None
            ),
            "has_slot_credential": (
                entry.get("status") in ACTIVE and holder is None
            ),
            "trace": trace,
        }

    def _trace(self, field: str, application_no: str) -> list[dict[str, Any]]:
        """已确实做过的工作按验收编号回追，申请仍在办理时给出下一步。

        「实际做过」只按已确认的耕耘记录和已开联的更正联回追；
        草稿、待确认的耕耘记录不算做过，避免把计划值当既成事实。
        """
        items: list[dict[str, Any]] = []
        for row in evidence.tillage_rows(field):
            if row.get("status") != "已确认":
                continue
            items.append({
                "kind": "tillage",
                "验收编号": evidence.text(row.get("验收编号")),
                "耕地深度": row.get("耕地深度"),
                "关联更正联": evidence.text(row.get("关联更正联")),
                "id": row["id"],
            })
        for row in evidence.corrections_for(
            field, "", statuses=("待复验", "复验通过")
        ):
            items.append({
                "kind": "acceptance",
                "更正联编号": evidence.correction_ref(row),
                "原验收号": evidence.text(row.get("原验收号")),
                "实际验收深度": row.get("实际验收深度"),
                "复验验收号": evidence.text(row.get("复验验收号")),
                "复验深度": row.get("复验深度", ""),
                "status": row.get("status"),
                "id": row["id"],
            })
        for row in store.rows(self.MODULE):
            if evidence.text(row.get("田块编号")) != field:
                continue
            if application_no and evidence.text(row.get("申请编号")) != application_no:
                if evidence.text(row.get("原申请")) != application_no:
                    continue
            items.append({
                "kind": "application",
                "申请编号": evidence.text(row.get("申请编号")),
                "status": row.get("status"),
                "时段": evidence.text(row.get("时段")),
                "班次": evidence.text(row.get("班次")),
                "引用验收号": evidence.text(row.get("引用验收号")),
                "开工凭据": evidence.text(row.get("开工凭据")),
                "id": row["id"],
            })
        return items
