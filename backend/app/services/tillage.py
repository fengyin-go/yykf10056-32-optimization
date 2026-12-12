"""耕耘记录领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class TillageService(BaseModuleService):
    MODULE = "tillage"
    ENTITY = "耕耘记录"
    OPERATION_TERM = "确认耕耘"
    ACTION_HOLD = None
    LIST_FIELDS = ["作业日期", "田块编号", "耕地深度", "旋耕次数", "作业质量", "验收编号", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["作业日期", "田块编号", "耕地深度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认耕耘": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        field = str(entry.get("田块编号") or "").strip()
        entry["验收编号"] = (
            str(values.get("验收编号") or "").strip()
            or f"TILL-{field}-{entry['id']}"
        )
        entry["关联更正联"] = str(values.get("关联更正联") or "").strip()
        entry["关联申请"] = str(values.get("关联申请") or "").strip()
        return entry, []
