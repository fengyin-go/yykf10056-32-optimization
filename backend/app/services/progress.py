"""田管进度领域服务。

进度不再接受「字段看起来对」的更新：进入下一阶段时要用服务端提交的耕耘证据
核对同田归属、深度和确认状态；现场更正联未复验前不得推进；同一个更正联
只扣一次完成率。交班前已在现场完成的作业保留当时的 20 厘米验收号。
"""
from __future__ import annotations

from app.services import evidence
from app.services.base import BaseModuleService
from app.store import store


class ProgressService(BaseModuleService):
    MODULE = "progress"
    ENTITY = "田管进度"
    OPERATION_TERM = "更新进度"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "田块编号", "当前阶段", "完成率", "延误天数", "引用验收号", "最小深度",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["田块编号", "当前阶段", "完成率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"更新进度": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    EXTRA_MODULES = ("acceptance", "tillage", "stageapply")

    # ---- 登记 -------------------------------------------------------------

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        entry["最小深度"] = values.get("最小深度") or "20"
        entry.setdefault("引用验收号", "")
        entry.setdefault("期限状态", "可继续办理")
        return entry, []

    # ---- 行动 -------------------------------------------------------------

    def _run_action(self, entry_id: int, action: str, remark: str = ""):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if action == "撤回记录":
            entry["status"] = "已撤回"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, "田管进度已撤回"
        if action == "提交确认":
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = False
            return entry, "田管进度已提交确认"
        return self._advance(entry, remark)

    def _advance(self, entry, remark: str = ""):
        field = evidence.text(entry.get("田块编号"))
        stage = evidence.text(entry.get("当前阶段"))
        if entry.get("status") == "已撤回":
            return None, "进度已撤回，不能继续更新"

        # 同田任何阶段还有现场更正未复验，都不能确认新作业已经开始；
        # 先把 17 厘米复验清楚，再谈推进。被扣减的进度即使换成第二份
        # 20 厘米凭据，也要等那张更正联复验通过。
        pending = evidence.corrections_for(field, statuses=("待复验",))
        if pending:
            row = pending[0]
            actual = evidence.measure_cm(row.get("实际验收深度"))
            depth_text = f"{actual:g} 厘米" if actual is not None else "现场复测"
            return None, (
                f"更正联 {evidence.correction_ref(row)} {depth_text}未复验，"
                f"不能确认 {field} 的新作业已经开始"
            )

        submitted = evidence.text(entry.get("引用验收号"))
        submitted_row = evidence.resolve_tillage(submitted) if submitted else None
        # 引用号已被撤回或查不到时，如果本进度已经核对过另一份同田合格
        # 凭据（例如复验后的补耕凭据），沿用那份核对结果；引用号仍存在但
        # 属于别田或深度不足时直接拒绝，绝不静默换号。
        submitted_usable = (
            submitted_row is not None
            and submitted_row.get("status") != "已撤回"
            and evidence.text(submitted_row.get("田块编号")) == field
        )
        if not submitted_usable and evidence.text(entry.get("核对凭据")):
            proof, why = evidence.evidence_verdict(
                field,
                entry.get("核对凭据"),
                min_cm=evidence.min_depth(entry),
                require_confirmed=True,
            )
        else:
            proof, why = evidence.evidence_verdict(
                field,
                submitted or None,
                min_cm=evidence.min_depth(entry),
                require_confirmed=True,
            )
        if proof is None:
            return None, f"更新进度被拒绝：{why}"
        if not evidence.text(proof.get("田块编号")):
            return None, "耕耘证据缺少田块编号，无法核验本田归属"

        # 交班前已在现场完成的 20 厘米作业，保留当时引用的验收号；
        # 没有引用号时才写入本次核对到的 20 厘米号，绝不会拿补耕号替换它。
        # 校验先行：拒绝时不能留下半写的引用号或核对凭据。
        if submitted and evidence.measure_cm(proof.get("耕地深度")) is not None:
            if evidence.measure_cm(proof.get("耕地深度")) < evidence.min_depth(entry):
                return None, (
                    f"更新进度被拒绝：引用验收号「{submitted}」的耕地深度 "
                    f"{evidence.measure_cm(proof.get('耕地深度')):g} 厘米不足 "
                    f"{evidence.min_depth(entry):g} 厘米"
                )
        kept = submitted or evidence.text(proof.get("验收编号"))
        entry["验收号保留"] = "是" if submitted else "自动采用"
        entry["引用验收号"] = kept
        entry["核对凭据"] = str(proof["id"])
        entry["核对深度"] = proof.get("耕地深度", "")

        # 只扣这条进度上已经绑定、但还没落账的那张更正联；
        # 同田别的更正联不会因为这次推进被重复扣。
        correction = next(
            (
                row for row in evidence.corrections_for(
                    field, stage, statuses=("待复验", "复验通过")
                )
                if not evidence.is_deducted(entry, row)
                and row.get("扣减于进度") in (None, "", str(entry["id"]))
                and evidence.measure_cm(row.get("实际验收深度")) is not None
                and evidence.measure_cm(row.get("实际验收深度")) < evidence.min_depth(row)
            ),
            None,
        )
        applied = evidence.apply_correction_deduction(entry, field, stage, correction)
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        if applied is not None:
            entry["更正依据"] = evidence.correction_ref(applied)
        message = f"{self.ENTITY}已更新进度，验收号 {kept or proof['id']} 核对通过"
        if applied is not None:
            message += f"；更正联 {evidence.correction_ref(applied)} 扣减一次完成率"
        return entry, message

    # ---- 查询 -------------------------------------------------------------

    def consistency(self, entry_id: int) -> dict:
        """回查当前依据：进度、更正联和申请在原时段是否还一致。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "error": f"田管进度 {entry_id} 不存在"}
        field = evidence.text(entry.get("田块编号"))
        stage = evidence.text(entry.get("当前阶段"))
        corrections = evidence.corrections_for(
            field, "", statuses=("待复验", "复验通过")
        )
        pending = [row for row in corrections if row.get("status") == "待复验"]
        code = evidence.text(entry.get("田块编号"))
        applications = [
            row for row in store.rows("stageapply")
            if evidence.text(row.get("田块编号")) == code
            and row.get("status") in ("已受理", "已开工")
        ]
        application = (
            max(applications, key=lambda row: int(row.get("id", 0)))
            if applications
            else None
        )
        holder = (
            evidence.slot_holder(
                application.get("时段"), application.get("班次"),
                zone=evidence.text(application.get("地块区域")),
                exclude=application.get("id"),
            )
            if application is not None
            else None
        )
        if pending:
            basis = "待补耕"
        elif application is not None and holder is not None:
            basis = "需重排"
        elif corrections:
            basis = "可继续办理"
        else:
            basis = evidence.text(entry.get("期限状态")) or "可继续办理"
        return {
            "ok": True,
            "progress_id": entry_id,
            "field_code": field,
            "stage": stage,
            "completion": entry.get("完成率"),
            "basis_status": basis,
            "evidence_no": evidence.text(entry.get("引用验收号")),
            "corrections": [
                {
                    "更正联编号": evidence.correction_ref(row),
                    "原验收号": evidence.text(row.get("原验收号")),
                    "实际验收深度": row.get("实际验收深度"),
                    "复验验收号": evidence.text(row.get("复验验收号")),
                    "status": row.get("status"),
                    "扣减于进度": row.get("扣减于进度"),
                }
                for row in corrections
            ],
            "application": (
                {
                    "申请编号": evidence.text(application.get("申请编号")),
                    "status": application.get("status"),
                    "时段": evidence.text(application.get("时段")),
                    "班次": evidence.text(application.get("班次")),
                    "引用验收号": evidence.text(application.get("引用验收号")),
                }
                if application is not None
                else None
            ),
            "slot_holder": (
                evidence.text(holder.get("申请编号")) if holder is not None else None
            ),
            "next_from_original_slot": holder is None and application is not None,
        }

    def linked_corrections(self, entry_id: int) -> dict:
        """田管进度关联阶段验收更正联：给接班人一张可核对的更正联清单。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "error": f"田管进度 {entry_id} 不存在"}
        field = evidence.text(entry.get("田块编号"))
        stage = evidence.text(entry.get("当前阶段"))
        rows = evidence.corrections_for(field, "", statuses=("草稿", "待复验", "复验通过"))
        return {
            "ok": True,
            "progress_id": entry_id,
            "field_code": field,
            "stage": stage,
            "evidence_no": evidence.text(entry.get("引用验收号")),
            "deducted": evidence.applied_corrections(entry),
            "corrections": [
                {
                    "id": row.get("id"),
                    "更正联编号": evidence.correction_ref(row),
                    "作业阶段": evidence.text(row.get("作业阶段")),
                    "原验收号": evidence.text(row.get("原验收号")),
                    "实际验收深度": row.get("实际验收深度"),
                    "复验验收号": evidence.text(row.get("复验验收号")),
                    "复验深度": row.get("复验深度", ""),
                    "status": row.get("status"),
                    "扣减完成率": row.get("扣减完成率", ""),
                    "扣减于进度": row.get("扣减于进度"),
                    "扣减状态": row.get("扣减状态"),
                }
                for row in rows
            ],
        }

    def aggregate_all_modules(self) -> dict:
        """进度看板 → 汇总所有模块状态：产出全模块农事看板快照。"""
        module_names = store.module_names()
        summary = {}
        total_pending = 0
        total_abnormal = 0
        for name in module_names:
            rows = store.rows(name)
            pending = sum(1 for r in rows if r.get("pending"))
            abnormal = sum(1 for r in rows if r.get("abnormal"))
            total = len(rows)
            summary[name] = {"total": total, "pending": pending, "abnormal": abnormal}
            total_pending += pending
            total_abnormal += abnormal
        return {
            "ok": True,
            "modules": summary,
            "total_modules": len(module_names),
            "total_pending": total_pending,
            "total_abnormal": total_abnormal,
            "health": "良好" if total_abnormal == 0 else "需要关注" if total_abnormal < 5 else "风险警告",
        }
