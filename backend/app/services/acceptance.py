"""阶段验收更正联领域服务。

一张更正联解决「实际验收和进度办理不一致」：它引用原验收号，记录现场复测的
真实深度，决定它是够格继续办理还是必须补耕，并把扣减绑定到对应的田管进度。
"""
from __future__ import annotations

from typing import Any

from app.services import evidence
from app.services.base import BaseModuleService
from app.store import store


class AcceptanceService(BaseModuleService):
    MODULE = "acceptance"
    ENTITY = "阶段验收更正联"
    OPERATION_TERM = "确认更正联"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "田块编号", "作业阶段", "原验收号", "原验收深度", "实际验收深度",
        "最小深度", "扣减完成率", "关联进度", "更正联编号", "复验验收号",
        "复验凭据", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["田块编号", "作业阶段", "原验收号", "实际验收深度"]
    STATUS_ORDER = ["草稿", "待复验", "复验通过", "已撤回"]
    ACTION_RULES = {
        "确认更正联": "待复验",
        "复验通过": "复验通过",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    EXTRA_MODULES = ("progress",)

    # ---- 登记 -------------------------------------------------------------

    def _create_entry(self, values: dict[str, Any]):
        field = evidence.text(values.get("田块编号"))
        stage = evidence.text(values.get("作业阶段"))
        original = evidence.text(values.get("原验收号"))
        missing = [
            name for name in self.REQUIRED_FIELDS
            if not evidence.text(values.get(name))
        ]
        if missing:
            return None, missing
        actual = evidence.measure_cm(values.get("实际验收深度"))
        if actual is None:
            return None, ["实际验收深度"]
        if not evidence.tillage_rows(field):
            return None, [f"田块 {field} 没有耕耘记录，无法开具更正联"]
        original_row = evidence.resolve_tillage(original)
        if original_row is None:
            return None, [f"原验收号「{original}」在耕耘记录中不存在"]
        if evidence.text(original_row.get("田块编号")) != field:
            return None, [
                f"原验收号「{original}」属于 {evidence.text(original_row.get('田块编号'))}，"
                f"不能给 {field} 开更正联"
            ]
        duplicate = next(
            (
                row for row in store.rows(self.MODULE)
                if evidence.text(row.get("田块编号")) == field
                and evidence.text(row.get("作业阶段")) == stage
                and evidence.text(row.get("原验收号")) == original
                and row.get("status") in ("草稿", "待复验", "复验通过")
            ),
            None,
        )
        if duplicate is not None:
            return None, [
                f"同一田 {field} 的 {stage} 已有未撤回的更正联 {evidence.correction_ref(duplicate)}，"
                f"不能重复开联"
            ]

        entry = {"id": store.next_id(store.rows(self.MODULE))}
        entry.update({name: values.get(name) for name in self.LIST_FIELDS})
        entry["田块编号"] = field
        entry["作业阶段"] = stage
        entry["原验收号"] = original
        entry["原验收深度"] = values.get("原验收深度") or original_row.get("耕地深度", "")
        entry["实际验收深度"] = values.get("实际验收深度")
        entry["最小深度"] = values.get("最小深度") or str(
            int(evidence.ROUND_MIN_DEPTH_CM)
        )
        entry["更正联编号"] = (
            evidence.text(values.get("更正联编号"))
            or f"COR-{field}-{stage}-{entry['id']}"
        )
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        store.rows(self.MODULE).append(entry)
        return entry, []

    # ---- 动作 -------------------------------------------------------------

    def _run_action(self, entry_id: int, action: str, remark: str = ""):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "确认更正联":
            if entry.get("status") == "已撤回":
                return None, "更正联已撤回，不能再次确认"
            if entry.get("status") != "草稿":
                return None, f"更正联当前为「{entry.get('status')}」，不能重复确认"
            field = evidence.text(entry.get("田块编号"))
            actual = evidence.measure_cm(entry.get("实际验收深度"))
            if actual is None:
                return None, "更正联缺少可读的实际验收深度"
            entry["复验验收号"] = entry.get("复验验收号") or (
                f"RV-{field}-{entry['id']}"
            )
            if actual < evidence.min_depth(entry):
                entry["status"] = "待复验"
                entry["pending"] = True
                entry["abnormal"] = True
                entry["复验结果"] = "补耕待复验"
                progress = evidence.resolve_progress(entry.get("关联进度"))
                if progress is None:
                    stage_name = evidence.text(entry.get("作业阶段"))
                    candidates = [
                        row for row in store.rows("progress")
                        if evidence.text(row.get("田块编号")) == field
                        and evidence.text(row.get("当前阶段")) == stage_name
                        and row.get("status") != "已撤回"
                    ]
                    progress = (
                        max(candidates, key=lambda row: int(row.get("id", 0)))
                        if candidates
                        else None
                    )
                if progress is not None:
                    entry["关联进度"] = evidence.text(progress.get("登记编号")) or str(progress["id"])
                    applied = evidence.apply_correction_deduction(
                        progress,
                        field,
                        evidence.text(entry.get("作业阶段")),
                        entry,
                    )
                    if applied is not None:
                        entry["扣减状态"] = "已扣减"
                        entry["扣减于进度"] = str(progress["id"])
                        progress["期限状态"] = "待复验"
                elif entry.get("扣减状态") == "已扣减" and entry.get("扣减于进度"):
                    # 找不到进度时不能凭空扣；明确标记未落账，便于接班人补办。
                    entry["扣减状态"] = "待落账"
                    entry["扣减提示"] = "未找到对应田管进度，扣减未落账"
                return entry, (
                    f"更正联已确认：实际 {actual:g} 厘米不足 "
                    f"{evidence.min_depth(entry):g} 厘米，已转待复验并回调完成率"
                )
            entry["status"] = "复验通过"
            entry["pending"] = False
            entry["abnormal"] = False
            entry["复验结果"] = "合格"
            entry["复验深度"] = entry.get("实际验收深度")
            return entry, f"更正联已确认：实际 {actual:g} 厘米满足本轮要求，可继续办理"

        if action == "复验通过":
            if entry.get("status") != "待复验":
                return None, f"更正联当前为「{entry.get('status')}」，只有待复验才能复验通过"
            field = evidence.text(entry.get("田块编号"))
            number = evidence.text(entry.get("复验验收号"))
            proof_ref = entry.get("复验凭据")
            proof, why = evidence.evidence_verdict(
                field,
                proof_ref,
                min_cm=evidence.min_depth(entry),
                require_confirmed=True,
                ignore=evidence.text(entry.get("原验收号")),
                prefer_correction=evidence.correction_ref(entry),
            )
            if proof is None and not evidence.text(proof_ref):
                # 补耕 21 厘米如果不比对原验收号，必须能追到同田新凭据；
                # 没有关联本更正联时，按「同田、够深、已确认、非原号」复核。
                proof, why = evidence.evidence_verdict(
                    field,
                    None,
                    min_cm=evidence.min_depth(entry),
                    require_confirmed=True,
                    ignore=evidence.text(entry.get("原验收号")),
                )
            if proof is None:
                return None, f"复验不能通过：{why}"
            # 补耕凭据必须能追到同田新凭据，并且不能是本次待复验的原 17 号。
            if evidence.text(proof.get("验收编号")) == evidence.text(entry.get("原验收号")):
                return None, (
                    f"复验不能通过：原验收号「{entry.get('原验收号')}」仍是 17 厘米那次现场依据，"
                    f"不能作为补耕后的新凭据"
                )
            if not evidence.text(proof.get("田块编号")) or evidence.text(proof.get("田块编号")) != field:
                return None, "复验不能通过：补耕凭据不属于本田"
            if evidence.text(proof.get("验收编号")) and evidence.text(proof.get("验收编号")) != number:
                entry["复验验收号"] = evidence.text(proof.get("验收编号"))
            entry["status"] = "复验通过"
            entry["pending"] = False
            entry["abnormal"] = False
            entry["复验结果"] = "复验合格"
            # 更正联保留现场复测的真实 17 厘米；复验深度另记一格，
            # 后来的补耕凭据只做追踪，不覆盖已有更正值。
            entry["复验深度"] = proof.get("耕地深度", "")
            entry["复验凭据"] = str(proof["id"])
            progress = evidence.resolve_progress(entry.get("关联进度"))
            if progress is not None:
                progress["期限状态"] = "可继续办理"
            return entry, (
                f"更正联 {evidence.correction_ref(entry)} 复验通过，"
                f"保留原更正 {entry.get('实际验收深度')}，可继续下一道农事"
            )

        if action == "撤回记录":
            if entry.get("status") == "已撤回":
                return None, "更正联已撤回"
            progress = evidence.resolve_progress(entry.get("关联进度"))
            if progress is not None and evidence.is_deducted(progress, entry):
                progress["已扣更正"] = [
                    ref for ref in evidence.applied_corrections(progress)
                    if ref != evidence.correction_ref(entry)
                ]
                before = evidence.percent(progress.get("完成率"))
                if before is not None:
                    progress["完成率"] = evidence.format_percent(
                        min(100.0, before + evidence.deduction_points(entry))
                    )
            entry["status"] = "已撤回"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, f"{self.ENTITY}已撤回，扣减随之释放"

        return None, f"动作「{action}」暂未支持"
