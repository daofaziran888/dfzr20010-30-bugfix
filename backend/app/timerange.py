"""时段解析与重叠判定。

场地/场次的时段字符串统一解释为半开区间 [start, end)：

- ``YYYY-MM-DD``（或 ``YYYY/MM/DD``）：日期级时段，覆盖整个自然日；
- ``YYYY-MM-DD HH:MM``：该分钟起的一分钟时段（``HH:MM:SS`` 为一秒）；
- ``YYYY-MM-DD HH:MM-HH:MM``：当日起止时段，分隔符支持 ``-``、``~``、``至``。

无法解析的字符串退化为精确相等比较，保持旧数据行为不变。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re

_DATE = r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})"
_CLOCK = r"(\d{1,2}):(\d{2})(?::(\d{2}))?"
_SEP = r"[-~—–至]"

_RANGE_RE = re.compile(rf"^{_DATE}\s+{_CLOCK}\s*{_SEP}\s*{_CLOCK}$")
_POINT_RE = re.compile(rf"^{_DATE}\s+{_CLOCK}$")
_DAY_RE = re.compile(rf"^{_DATE}$")
_TIME_ONLY_RANGE_RE = re.compile(rf"^{_CLOCK}\s*{_SEP}\s*{_CLOCK}$")
_TIME_ONLY_POINT_RE = re.compile(rf"^{_CLOCK}$")
# 从自由文本中提取时段（容许“收窄到 08:00 至 09:00”这类写法）
_SEARCH_RE = re.compile(
    rf"(?:{_DATE}\s+)?{_CLOCK}(?:\s*{_SEP}\s*{_CLOCK})?"
)

TimeRange = tuple[datetime, datetime]


def _build(date_groups, clock_groups) -> datetime | None:
    try:
        year, month, day = (int(part) for part in date_groups)
        if clock_groups:
            hour = int(clock_groups[0])
            minute = int(clock_groups[1])
            second = int(clock_groups[2] or 0)
        else:
            hour = minute = second = 0
        return datetime(year, month, day, hour, minute, second)
    except (TypeError, ValueError):
        return None


def parse_time_range(text) -> TimeRange | None:
    """把时段字符串解析为半开区间 [start, end)；无法解析时返回 None。"""
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    m = _RANGE_RE.match(s)
    if m:
        g = m.groups()
        start = _build(g[0:3], g[3:6])
        end = _build(g[0:3], g[6:9])
        if start is None or end is None or end <= start:
            return None
        return (start, end)
    m = _POINT_RE.match(s)
    if m:
        g = m.groups()
        start = _build(g[0:3], g[3:6])
        if start is None:
            return None
        step = timedelta(seconds=1) if g[5] else timedelta(minutes=1)
        return (start, start + step)
    m = _DAY_RE.match(s)
    if m:
        start = _build(m.groups()[0:3], None)
        if start is None:
            return None
        return (start, start + timedelta(days=1))
    return None


def time_ranges_overlap(a, b) -> bool:
    """判断两个时段是否重叠；任一无法解析时退化为字符串精确相等。"""
    ra = parse_time_range(a)
    rb = parse_time_range(b)
    if ra is not None and rb is not None:
        return ra[0] < rb[1] and rb[0] < ra[1]
    sa = str(a or "").strip()
    sb = str(b or "").strip()
    return bool(sa) and sa == sb


def time_range_contains(outer, inner) -> bool:
    """判断 outer 时段是否完整覆盖 inner 时段。"""
    ro = parse_time_range(outer)
    ri = parse_time_range(inner)
    if ro is not None and ri is not None:
        return ro[0] <= ri[0] and ri[1] <= ro[1]
    so = str(outer or "").strip()
    si = str(inner or "").strip()
    return bool(so) and so == si


def _fmt_clock(moment: datetime) -> str:
    if moment.second:
        return moment.strftime("%H:%M:%S")
    return moment.strftime("%H:%M")


def format_time_range(start: datetime, end: datetime) -> str:
    """把半开区间格式化为时段字符串；整日返回日期级写法。"""
    if (start.hour, start.minute, start.second) == (0, 0, 0) \
            and end - start == timedelta(days=1):
        return start.strftime("%Y-%m-%d")
    end_date, end_clock = end.date(), _fmt_clock(end)
    if (end.hour, end.minute, end.second) == (0, 0, 0) \
            and start.date() == (end - timedelta(days=1)).date():
        # 结束于次日 00:00 的时段记为当日 24:00，便于阅读
        end_date, end_clock = start.date(), "24:00"
    if start.date() == end_date:
        return f"{start:%Y-%m-%d} {_fmt_clock(start)}-{end_clock}"
    return f"{start:%Y-%m-%d %H:%M} - {end:%Y-%m-%d %H:%M}"


def _normalize_text(s: str) -> str:
    """统一分隔符与空白：``08:00 至 09:00`` → ``08:00-09:00``。"""
    s = re.sub(r"\s*[-~—–至]\s*", "-", str(s).strip())
    return re.sub(r"\s+", " ", s)


def resolve_narrow_target(remark, base: TimeRange) -> tuple[str, TimeRange] | None:
    """把收窄目标解析为规范时段字符串与区间。

    目标可以带日期（``2026-09-01 08:00-09:00``），也可以只写时分
    （``08:00-09:00``，沿用原占用所在日期）；容许夹杂说明文字。
    """
    if remark is None:
        return None
    s = str(remark).strip()
    if not s:
        return None
    base_date = base[0].strftime("%Y-%m-%d")

    def _compose(candidate: str) -> tuple[str, TimeRange] | None:
        candidate = _normalize_text(candidate)
        rng = parse_time_range(candidate)
        if rng is not None:
            return candidate, rng
        if _TIME_ONLY_RANGE_RE.match(candidate) or _TIME_ONLY_POINT_RE.match(candidate):
            full = f"{base_date} {candidate}"
            rng = parse_time_range(full)
            if rng is not None:
                return full, rng
        return None

    direct = _compose(s)
    if direct is not None:
        return direct
    for found in _SEARCH_RE.finditer(s):
        composed = _compose(found.group(0))
        if composed is not None:
            return composed
    return None


def subtract_ranges(base: TimeRange, used: list[TimeRange]) -> list[TimeRange]:
    """从 base 区间中扣除已占用区间，返回剩余空位（半开区间列表）。"""
    free = [base]
    for u_start, u_end in used:
        remaining = []
        for f_start, f_end in free:
            if u_end <= f_start or u_start >= f_end:
                remaining.append((f_start, f_end))
                continue
            if f_start < u_start:
                remaining.append((f_start, min(u_start, f_end)))
            if u_end < f_end:
                remaining.append((max(u_end, f_start), f_end))
        free = remaining
    return free
