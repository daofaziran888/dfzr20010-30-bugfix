"""场地规划领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

场地详情/列表会以关联的场地占用回执（已确认场次）核对真实占用：
``占用回执`` 列出每场确认场次实际锁住的时段，``剩余空位`` 给出
``可用时段`` 扣除占用后的空档，供编排时确认哪些时段还有位置。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.timerange import format_time_range, parse_time_range, subtract_ranges


class VenuePlanService(BaseModuleService):
    MODULE = "venue_plan"
    ENTITY = "场地"
    OPERATION_TERM = "确认场地"
    ACTION_HOLD = None
    LIST_FIELDS = ["场地名称", "容纳人数", "设施配置", "可用时段", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["场地名称", "容纳人数", "设施配置"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认场地": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is None:
            return None
        return self._with_occupation(entry, store.cross_read("match_slot"))

    def list_entries(self, **kwargs) -> tuple[list[dict[str, Any]], int]:
        rows, total = super().list_entries(**kwargs)
        match_slots = store.cross_read("match_slot")
        return [self._with_occupation(row, match_slots) for row in rows], total

    @staticmethod
    def _with_occupation(entry: dict[str, Any],
                         match_slots: list[dict[str, Any]]) -> dict[str, Any]:
        """按已确认场次的占用回执核对场地真实占用与剩余空位。"""
        detail = dict(entry)
        venue_name = (entry.get("场地名称") or "").strip()
        receipts = []
        used_ranges = []
        for slot in match_slots:
            if slot.get("status") != "已确认":
                continue
            if (slot.get("场地名称") or "").strip() != venue_name:
                continue
            rng = parse_time_range(slot.get("比赛时间"))
            receipts.append({
                "场次ID": slot.get("id"),
                "所属赛项": slot.get("所属赛项", ""),
                "比赛时间": slot.get("比赛时间", ""),
                "占用开始": rng[0].strftime("%Y-%m-%d %H:%M") if rng else "",
                "占用结束": rng[1].strftime("%Y-%m-%d %H:%M") if rng else "",
            })
            if rng is not None:
                used_ranges.append(rng)
        receipts.sort(key=lambda r: (r["占用开始"], r["占用结束"]))
        detail["占用回执"] = receipts

        free_slots: list[str] = []
        available = parse_time_range(entry.get("可用时段"))
        if available is not None:
            for start, end in subtract_ranges(available, used_ranges):
                free_slots.append(format_time_range(start, end))
        detail["剩余空位"] = free_slots
        return detail
