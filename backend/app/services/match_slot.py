"""场次编排领域服务：发布赛程时校验场地和裁判可用性，防止同一时段重复编排。

时段冲突按区间重叠判定：日期级预留（如 2026-09-01）在明确收窄前覆盖
整个自然日，同日具体时分（如 2026-09-01 10:00）与之重叠；隔日的同名
场地申请互不影响。已确认的整日占用可由原批准人通过「收窄占用」动作
缩小到具体时段，释放其余空位，旧占用范围保留在「占用历史」中可回查。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app.timerange import parse_time_range, resolve_narrow_target


class MatchSlotService(BaseModuleService):
    MODULE = "match_slot"
    ENTITY = "场次"
    OPERATION_TERM = "发布赛程"
    ACTION_HOLD = None
    LIST_FIELDS = ["所属赛项", "比赛时间", "对阵双方", "裁判安排", "场地名称", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["所属赛项", "比赛时间", "对阵双方"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布赛程": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    # 收窄占用：把已确认的占用缩小到更短时段，目标时段经 remark 传入
    NARROW_ACTIONS = ("收窄占用", "收窄时段", "收窄")

    def run_action(self, entry_id: int, action: str,
                   remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        verb, inline_target = self._split_narrow_action(action)
        if verb is not None:
            target = remark if (remark or "").strip() else inline_target
            with store.edit(self.MODULE):
                return self._narrow_occupation(entry_id, target)
        return super().run_action(entry_id, action, remark=remark)

    @classmethod
    def _split_narrow_action(cls, action: str) -> tuple[str | None, str]:
        """识别收窄动作；动作文本中可附带目标时段。"""
        text = (action or "").strip()
        for verb in cls.NARROW_ACTIONS:
            if text == verb:
                return verb, ""
            if text.startswith(verb):
                rest = text[len(verb):].lstrip("：:，, ")
                return verb, rest
        return None, ""

    def _narrow_occupation(self, entry_id: int, remark: str | None):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "已确认":
            return None, f"仅已确认的{self.ENTITY}占用可办理收窄"
        old_text = (entry.get("比赛时间") or "").strip()
        old_range = parse_time_range(old_text)
        if old_range is None:
            return None, f"原占用时段「{old_text}」无法解析，无法收窄"
        resolved = resolve_narrow_target(remark, old_range)
        if resolved is None:
            return None, (
                f"收窄时段「{(remark or '').strip()}」格式不正确"
                "（建议格式：YYYY-MM-DD HH:MM-HH:MM 或 HH:MM-HH:MM）"
            )
        new_text, new_range = resolved
        if not (old_range[0] <= new_range[0] and new_range[1] <= old_range[1]):
            return None, f"收窄时段「{new_text}」超出原占用时段「{old_text}」"
        if new_range == old_range:
            # 重复提交同一收窄（旧单重送）：返回原记录，不重复登记沿革
            return entry, f"{self.ENTITY}占用已收窄至「{old_text}」"
        history = entry.setdefault("占用历史", [])
        history.append({
            "比赛时间": old_text,
            "处理方式": self.NARROW_ACTIONS[0],
            "收窄至": new_text,
        })
        entry["原占用时段"] = old_text
        entry["比赛时间"] = new_text
        return entry, f"{self.ENTITY}占用已收窄至「{new_text}」"

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        event_name = (values.get("所属赛项") or "").strip()
        if event_name:
            events = store.cross_read("sport_event")
            event = next((e for e in events if e.get("项目名称") == event_name), None)
            if event is None:
                return f"所属赛项「{event_name}」不在比赛项目列表中"
            if event.get("status") != "已确认":
                return f"所属赛项「{event_name}」尚未确认，无法编排场次"

        # 校验时间段格式
        time_str = (values.get("比赛时间") or "").strip()
        if time_str and not self._validate_time_format(time_str):
            return f"比赛时间「{time_str}」格式不正确（建议格式：YYYY-MM-DD 或 YYYY-MM-DD HH:MM）"

        # 校验场地与时间是否已有冲突
        venue_name = (values.get("场地名称") or "").strip()
        if venue_name and time_str:
            conflicts = store.find_slots_by_time(None, time_str)
            for c in conflicts:
                c_venue = (c.get("场地名称") or "").strip()
                if c_venue == venue_name and c.get("status") == "已确认":
                    return f"场地「{venue_name}」在时段「{time_str}」已被场次 {c['id']} 占用"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "发布赛程":
            # 1. Check sport_event confirmed
            event_name = (entry.get("所属赛项") or "").strip()
            if event_name:
                events = store.cross_read("sport_event")
                event = next((e for e in events if e.get("项目名称") == event_name), None)
                if event is None:
                    return f"所属赛项「{event_name}」不在比赛项目列表中"
                if event.get("status") != "已确认":
                    return f"所属赛项「{event_name}」尚未确认，无法发布赛程"

            # 2. Check venue availability via store method
            venue_name = (entry.get("场地名称") or "").strip()
            time_slot = (entry.get("比赛时间") or "").strip()
            if venue_name and time_slot:
                ok, msg = store.check_venue_availability(venue_name, time_slot, entry_id)
                if not ok:
                    return f"场地冲突：{msg}"

            # 3. Check referee availability
            referee_name = (entry.get("裁判安排") or "").strip()
            if referee_name and time_slot and event_name:
                ok, msg = store.check_referee_availability(
                    referee_name, time_slot, event_name, entry_id
                )
                if not ok:
                    return f"裁判冲突：{msg}"

            # 4. Check equipment readiness for the venue
            if venue_name:
                equipments = store.cross_read("equipment")
                related_equipment = [
                    e for e in equipments
                    if (event_name in str(e.get("负责人员", "") or "")
                        or event_name in str(e.get("器材名称", "") or "")
                        or venue_name in str(e.get("负责人员", "") or ""))
                ]
                if related_equipment:
                    ok, not_ready = store.check_equipment_ready(
                        [e["器材名称"] for e in related_equipment]
                    )
                    if not ok:
                        return f"器材未就绪：{'; '.join(not_ready)}"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        if action == "发布赛程":
            # Trigger timeline snapshot update
            timeline_nodes = list(store.rows("timeline"))
            event_name = (entry.get("所属赛项") or "").strip()
            for node in timeline_nodes:
                if (node.get("关联场次") or "").strip() == event_name:
                    if node.get("status") == "草稿":
                        node["status"] = "待确认"
                        node["pending"] = True

    @staticmethod
    def _validate_time_format(time_str: str) -> bool:
        """校验时间段格式：日期级、具体时分或起止时段均可。"""
        return parse_time_range(time_str) is not None
