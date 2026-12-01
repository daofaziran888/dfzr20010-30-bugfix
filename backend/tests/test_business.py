"""业务逻辑测试：赛项→场次→成绩→排名链、场地/裁判冲突检测、申诉→成绩变更、运动员校验。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    """为每个测试创建独立的临时数据库。"""
    db_path = str(tmp_path / "test.sqlite3")

    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()

        import app.services.base
        import app.services

        names = [
            "athlete", "award", "certificate", "contingency", "equipment",
            "legacy", "match_slot", "media_broadcast", "protest", "ranking",
            "referee", "score_entry", "sport_event", "summary", "team_roster",
            "timeline", "venue_plan", "volunteer",
        ]
        for n in names:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))

        yield mod_store.store


class TestSportEventChain:

    def test_01_create_event_with_venue_check(self, fresh_store):
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "不存在的场地",
        })
        assert entry is None
        assert "不存在的场地" in missing[0]

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
        })
        assert entry is not None
        assert missing == []
        assert entry["项目名称"] == "女子100米"

    def test_02_register_event_invalid_referee_count(self, fresh_store):
        """测试 2：登记赛项时裁判人数格式无效。"""
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "零",
        })
        assert entry is None
        assert "不是有效数字" in missing[0]

        entry2, missing2 = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "3",
        })
        assert entry2 is not None
        assert missing2 == []

    def test_03_match_slot_venue_conflict(self, fresh_store):
        """测试 3：场次编排 - 同场地同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        from app.store import store

        # 先确认裁判：创建新裁判确保可执裁时段匹配
        with store.edit("referee"):
            referees = store.rows("referee")
            new_id = max((int(r.get("id", 0)) for r in referees), default=0) + 1
            referees.append({
                "id": new_id, "status": "已确认", "pending": False, "abnormal": False,
                "裁判姓名": "何裁判", "执裁项目": "男子100米",
                "资格等级": "国家级", "可执裁时段": "2026-09-05",
                "登记编号": f"REFE-{new_id:04d}", "负责人": "测试",
                "生效版本": "v1.0", "备注说明": "测试裁判",
            })

        svc = MatchSlotService()
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "E组 vs F组",
            "场地名称": "主体育场",
            "裁判安排": "何裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        # 同一时段同一场地重复编排 - 应失败
        entry2, missing = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "G组 vs H组",
            "场地名称": "主体育场",
        })
        assert entry2 is None
        assert "已被场次" in missing[0]

    def test_04_match_slot_referee_conflict(self, fresh_store):
        """测试 4：场次编排 - 裁判同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        svc = MatchSlotService()

        # 孙裁判可执裁时段 2026-09-02
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "A组 vs B组",
            "场地名称": "主体育场",
            "裁判安排": "孙裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        entry2, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "C组 vs D组",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert entry2 is not None
        result2, msg2 = svc.run_action(entry2["id"], "发布赛程")
        assert result2 is None
        assert "裁判冲突" in msg2

    def test_05_score_entry_triggers_ranking(self, fresh_store):
        """测试 5：成绩录入后自动触发排名重算。"""
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        match_svc = MatchSlotService()
        match, _ = match_svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "排名测试",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert match is not None
        mr, msg = match_svc.run_action(match["id"], "发布赛程")
        assert mr is not None, msg

        # 检查种子成绩
        rankings_before = store.cross_read("ranking")
        before_count = len([r for r in rankings_before
                            if (r.get("计算依据") or "").strip() == "男子100米"
                            and r.get("status") == "已确认"])

        score_svc = ScoreEntryService()
        s1, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "王飞人",
            "得分": "9.85",
        })
        assert s1 is not None
        r1, m1 = score_svc.run_action(s1["id"], "录入成绩")
        assert r1 is not None, m1

        s2, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "李快跑",
            "得分": "10.05",
        })
        assert s2 is not None
        r2, m2 = score_svc.run_action(s2["id"], "录入成绩")
        assert r2 is not None, m2

        # 验证排名已生成（新录入的两条有排名值）
        rankings = store.cross_read("ranking")
        rfe = [r for r in rankings
               if (r.get("计算依据") or "").strip() == "男子100米"
               and r.get("status") == "已确认"]
        assert len(rfe) >= 2, f"期望至少 2 条排名，实际 {len(rfe)} 条"
        # 验证每个排名记录有当前排名值
        for r in rfe:
            assert (r.get("当前排名") or "").strip() != ""
        # 验证 seed 排名和 new 排名存在
        assert any((rr.get("排名规则") or "").strip() == "王飞人" for rr in rfe)
        assert any((rr.get("排名规则") or "").strip() == "李快跑" for rr in rfe)
        # 新录入的两条应该有连续排名

    def test_06_athlete_team_roster_check(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "广州队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "名册尚未审核" in missing[0]

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "北京队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is not None
        assert missing == []

    def test_07_athlete_duplicate_bib(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "李四",
            "所属队伍": "北京队",
            "参赛号码": "ATH-101",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "已被运动员" in missing[0]

    def test_08_athlete_event_not_confirmed(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "王五",
            "所属队伍": "北京队",
            "参赛号码": "ATH-500",
            "报名项目": "男子铅球",
        })
        assert entry is None
        assert "尚未确认" in missing[0]

    def test_09_protest_freeze_scores(self, fresh_store):
        """测试 9：申诉成立后冻结成绩。创建时传入仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "申诉测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()
        # 创建时直接传入仲裁结果，因为 LIST_FIELDS 包含"仲裁结果"
        entry, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "对手违例",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen = [s for s in scores if s.get("frozen_by_protest") == str(entry["id"])]
        assert len(frozen) > 0
        for s in frozen:
            assert s["status"] == "已撤回"
            assert s["abnormal"] is True

    def test_10_protest_dismiss_unfreeze(self, fresh_store):
        """测试 10：申诉驳回后解冻成绩。创建时设置仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "解冻测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()

        e1, _ = svc.create_entry({
            "申诉方": "上海队",
            "争议场次": "男子100米",
            "申诉理由": "计时器误差",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert e1 is not None
        svc.run_action(e1["id"], "仲裁申诉")

        e2, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "申诉复核",
            "仲裁结果": "申诉驳回，维持原判",
        })
        assert e2 is not None
        result, msg = svc.run_action(e2["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen_by_2 = [s for s in scores if s.get("frozen_by_protest") == str(e2["id"])]
        assert len(frozen_by_2) == 0

    def test_11_referee_event_qualification_check(self, fresh_store):
        from app.services.referee import RefereeService
        svc = RefereeService()

        entry, missing = svc.create_entry({
            "裁判姓名": "刘裁判",
            "执裁项目": "男子100米",
            "资格等级": "国家级",
            "可执裁时段": "2026-09-01",
        })
        assert entry is not None
        assert missing == []

        entry2, missing2 = svc.create_entry({
            "裁判姓名": "马裁判",
            "执裁项目": "不存在的赛项",
            "资格等级": "一级",
        })
        assert entry2 is None
        assert "不存在" in missing2[0]

    def test_12_ranking_calculation_integration(self, fresh_store):
        from app.store import store
        result = store.recalculate_ranking(1)
        assert result["ok"] is True
        stats = result["data"]
        assert stats["event_name"] == "男子100米"
        rankings = stats["rankings"]
        if len(rankings) >= 2:
            assert rankings[0]["rank"] == 1
            assert rankings[1]["rank"] == 2

    def test_13_store_count_athletes_by_team(self, fresh_store):
        from app.store import store
        assert store.count_athletes_by_team(1) >= 2
        assert store.count_athletes_by_team(999) == 0

    def test_14_store_find_slots_by_time(self, fresh_store):
        from app.store import store
        assert len(store.find_slots_by_time(None, "2026-09-01")) >= 1
        assert store.find_slots_by_time(None, "") == []

    def test_15_store_get_scores_for_match(self, fresh_store):
        from app.store import store
        scores = store.get_scores_for_match(1)
        assert len(scores) >= 2
        for s in scores:
            assert s["status"] == "已确认"
            assert (s.get("对应场次") or "").strip() == "男子100米"

    def test_16_protest_affects_match_slot_status(self, fresh_store):
        """测试 16：申诉成立后对应场次状态废档。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        match, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "决赛组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert match is not None
        mr, msg = ms.run_action(match["id"], "发布赛程")
        assert mr is not None, msg
        assert mr["status"] == "已确认"

        ps = ProtestService()
        protest, _ = ps.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "裁判判罚争议",
            "仲裁结果": "申诉成立，改判重赛",
        })
        assert protest is not None
        ps.run_action(protest["id"], "仲裁申诉")

        # 从数据库重新读取场次状态
        slot = store.find("match_slot", match["id"])
        assert slot is not None
        assert slot.get("status") == "已撤回"
        assert slot.get("abnormal") is True


class TestTimeRangeUtils:
    """时段解析与重叠判定：日期级覆盖整个自然日，具体时分按区间比较。"""

    def test_parse_date_level_covers_whole_day(self):
        from app.timerange import parse_time_range
        start, end = parse_time_range("2026-09-01")
        assert (start.hour, start.minute) == (0, 0)
        assert (end - start).days == 1
        # 旧回执的日期格式可还原它保留的范围
        assert parse_time_range("2026/09/01") == (start, end)

    def test_overlap_date_with_specific_time(self):
        from app.timerange import time_ranges_overlap
        assert time_ranges_overlap("2026-09-01", "2026-09-01 10:00")
        assert time_ranges_overlap("2026-09-01 10:00", "2026-09-01")
        assert not time_ranges_overlap("2026-09-01", "2026-09-02 10:00")
        assert time_ranges_overlap("2026-09-01 10:00", "2026-09-01 10:00")

    def test_overlap_ranges_and_boundaries(self):
        from app.timerange import time_ranges_overlap
        assert time_ranges_overlap("2026-09-01 08:00-09:00", "2026-09-01 08:30")
        assert not time_ranges_overlap("2026-09-01 08:00-09:00", "2026-09-01 09:00")
        assert not time_ranges_overlap("2026-09-01 08:00-09:00", "2026-09-01 09:00-10:00")
        assert time_ranges_overlap("2026-09-01 08:00-09:00", "2026-09-01")

    def test_unparseable_falls_back_to_equality(self):
        from app.timerange import time_ranges_overlap
        assert time_ranges_overlap("待定", "待定")
        assert not time_ranges_overlap("待定", "2026-09-01")

    def test_contains_and_format(self):
        from app.timerange import format_time_range, parse_time_range, time_range_contains
        assert time_range_contains("2026-09-01", "2026-09-01 08:00-09:00")
        assert not time_range_contains("2026-09-01 08:00-09:00", "2026-09-01")
        day = parse_time_range("2026-09-01")
        assert format_time_range(*day) == "2026-09-01"

    def test_subtract_ranges(self):
        from app.timerange import format_time_range, parse_time_range, subtract_ranges
        day = parse_time_range("2026-09-01")
        used = [parse_time_range("2026-09-01 08:00-09:00"),
                parse_time_range("2026-09-01 10:00")]
        free = [format_time_range(s, e) for s, e in subtract_ranges(day, used)]
        assert free == ["2026-09-01 00:00-08:00",
                        "2026-09-01 09:00-10:00",
                        "2026-09-01 10:01-24:00"]


class TestVenueOccupationConflict:
    """场地时段冲突：日期级预留覆盖整日，收窄后按剩余空位办理。"""

    def test_17_simultaneous_whole_day_and_specific_publish(self, fresh_store):
        """测试 17：整日与同日 10:00 两笔发布不能同时生效。"""
        from app.services.match_slot import MatchSlotService
        ms = MatchSlotService()

        day, _ = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01",
            "对阵双方": "甲 vs 乙", "场地名称": "主体育场",
        })
        ten, _ = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "丙 vs 丁", "场地名称": "主体育场",
        })
        assert day is not None and ten is not None  # 登记时均未确认，可暂存

        rd, _ = ms.run_action(day["id"], "发布赛程")
        assert rd is not None
        rt, msgt = ms.run_action(ten["id"], "发布赛程")
        assert rt is None
        assert "场地冲突" in msgt

        # 反向也成立：10:00 先生效则整日不得重复占用（换一块场地验证）
        ten2, _ = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "戊 vs 己", "场地名称": "田径场沙坑",
        })
        day2, _ = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01",
            "对阵双方": "庚 vs 辛", "场地名称": "田径场沙坑",
        })
        rt2, _ = ms.run_action(ten2["id"], "发布赛程")
        assert rt2 is not None
        rd2, msgd2 = ms.run_action(day2["id"], "发布赛程")
        assert rd2 is None
        assert "场地冲突" in msgd2

    def test_18_narrow_releases_remaining_slots(self, fresh_store):
        """测试 18：整日占用收窄到 08:00-09:00 后，10:00 可排、08:30 仍占用。"""
        from app.services.match_slot import MatchSlotService
        from app.store import store
        ms = MatchSlotService()

        # 整日预留生效（种子场次 1：主体育场 2026-09-01）
        r, msg = ms.run_action(1, "发布赛程")
        assert r is not None, msg

        # 同日 10:00 被整日覆盖，创建即拦截
        e, missing = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "X vs Y", "场地名称": "主体育场",
        })
        assert e is None
        assert "已被场次" in missing[0]

        # 原批准人单独办理收窄：整日 → 08:00-09:00
        r, msg = ms.run_action(1, "收窄占用", remark="2026-09-01 08:00-09:00")
        assert r is not None, msg
        assert r["比赛时间"] == "2026-09-01 08:00-09:00"
        assert r["status"] == "已确认"
        # 旧占用仍可回查
        assert r["原占用时段"] == "2026-09-01"
        assert r["占用历史"][0]["比赛时间"] == "2026-09-01"
        assert r["占用历史"][0]["收窄至"] == "2026-09-01 08:00-09:00"

        # 再用原申请尝试 10:00：已腾出，可登记并发布
        e, missing = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "X vs Y", "场地名称": "主体育场",
        })
        assert e is not None, missing
        r2, msg2 = ms.run_action(e["id"], "发布赛程")
        assert r2 is not None, msg2

        # 没有被腾出的 08:30 时段仍不可用
        e2, missing2 = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 08:30",
            "对阵双方": "Z vs W", "场地名称": "主体育场",
        })
        assert e2 is None
        assert "已被场次" in missing2[0]

        # 整日旧单重送：与收窄后的 08:00-09:00 重叠，仍被拦截
        e3, missing3 = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01",
            "对阵双方": "P vs Q", "场地名称": "主体育场",
        })
        assert e3 is None
        assert "已被场次" in missing3[0]

        # 既有日期格式可继续查询：日期级查询能命中同日具体时分
        hits = store.find_slots_by_time(None, "2026-09-01 10:00")
        assert any(h["id"] == e["id"] for h in hits)
        hits_day = store.find_slots_by_time(None, "2026-09-01")
        assert any(h["id"] == 1 for h in hits_day)

    def test_19_narrow_guards(self, fresh_store):
        """测试 19：收窄动作的边界——未确认不可收窄、不得超出原占用、重送幂等。"""
        from app.services.match_slot import MatchSlotService
        ms = MatchSlotService()

        # 未确认的场次不能收窄
        r, msg = ms.run_action(2, "收窄占用", remark="2026-09-01 08:00-09:00")
        assert r is None
        assert "仅已确认" in msg

        r, msg = ms.run_action(1, "发布赛程")
        assert r is not None, msg

        # 收窄目标超出原占用 → 拒绝
        r, msg = ms.run_action(1, "收窄占用", remark="2026-09-02 08:00-09:00")
        assert r is None
        assert "超出原占用时段" in msg

        # 目标格式不正确 → 拒绝
        r, msg = ms.run_action(1, "收窄占用", remark="随便什么时候")
        assert r is None
        assert "格式不正确" in msg

        # 缺少目标 → 拒绝
        r, msg = ms.run_action(1, "收窄占用")
        assert r is None
        assert "格式不正确" in msg

        # 只写时分也可办理（沿用原占用日期）
        r, msg = ms.run_action(1, "收窄占用", remark="08:00 至 09:00")
        assert r is not None, msg
        assert r["比赛时间"] == "2026-09-01 08:00-09:00"
        assert len(r["占用历史"]) == 1

        # 同一收窄重送：返回原记录，不重复登记沿革
        r, msg = ms.run_action(1, "收窄占用", remark="2026-09-01 08:00-09:00")
        assert r is not None
        assert len(r["占用历史"]) == 1

        # 收窄后不能反向扩大
        r, msg = ms.run_action(1, "收窄占用", remark="2026-09-01 08:00-10:00")
        assert r is None
        assert "超出原占用时段" in msg

    def test_20_venue_detail_reconciles_occupation(self, fresh_store):
        """测试 20：场地详情以占用回执核对真实占用并给出剩余空位。"""
        from app.services.match_slot import MatchSlotService
        from app.services.venue_plan import VenuePlanService
        ms = MatchSlotService()

        r, _ = ms.run_action(1, "发布赛程")
        assert r is not None
        r, _ = ms.run_action(1, "收窄占用", remark="2026-09-01 08:00-09:00")
        assert r is not None
        e, _ = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "X vs Y", "场地名称": "主体育场",
        })
        r, _ = ms.run_action(e["id"], "发布赛程")
        assert r is not None

        detail = VenuePlanService().get_entry(1)
        assert detail["可用时段"] == "2026-09-01"  # 旧回执保留原范围
        receipts = detail["占用回执"]
        assert [x["场次ID"] for x in receipts] == [1, e["id"]]
        assert receipts[0]["占用开始"] == "2026-09-01 08:00"
        assert receipts[0]["占用结束"] == "2026-09-01 09:00"
        assert detail["剩余空位"] == [
            "2026-09-01 00:00-08:00",
            "2026-09-01 09:00-10:00",
            "2026-09-01 10:01-24:00",
        ]

        # 列表视图同样附带核对结果
        items, total = VenuePlanService().list_entries(filters={"场地名称": "主体育场"})
        assert total == 1
        assert items[0]["占用回执"][0]["场次ID"] == 1

    def test_21_other_day_and_other_venue_independent(self, fresh_store):
        """测试 21：隔日同名场地、同日其他场地的申请互不影响。"""
        from app.services.match_slot import MatchSlotService
        ms = MatchSlotService()

        r, _ = ms.run_action(1, "发布赛程")
        assert r is not None

        # 隔日同名场地保持独立
        e, missing = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-02 10:00",
            "对阵双方": "M vs N", "场地名称": "主体育场",
        })
        assert e is not None, missing
        r, msg = ms.run_action(e["id"], "发布赛程")
        assert r is not None, msg

        # 同日其他场地互不影响
        e2, missing2 = ms.create_entry({
            "所属赛项": "男子100米", "比赛时间": "2026-09-01 10:00",
            "对阵双方": "G vs H", "场地名称": "田径场沙坑",
        })
        assert e2 is not None, missing2
        r2, msg2 = ms.run_action(e2["id"], "发布赛程")
        assert r2 is not None, msg2