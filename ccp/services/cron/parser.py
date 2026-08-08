"""Cron 表达式解析与人类可读化。对应原版 src/utils/cron.ts。

5 字段 cron(本地时区):minute hour day-of-month month day-of-week。
支持 */N 步进、逗号列表、连字符范围、L/W 暂不支持(P2 子集)。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

FIELD_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]  # min hour dom mon dow
FIELD_NAMES = ["minute", "hour", "day-of-month", "month", "day-of-week"]


@dataclass
class CronFields:
    minute: list[int]
    hour: list[int]
    day_of_month: list[int]
    month: list[int]
    day_of_week: list[int]


def _expand_field(field: str, lo: int, hi: int) -> list[int] | None:
    """展开单个 cron 字段为数值列表。支持 * / N / a-b / a,b / a-b/N。"""
    if not field:
        return None
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, _, s = part.partition("/")
            try:
                step = int(s)
            except ValueError:
                return None
            if step <= 0:
                return None
        else:
            base = part
        # 范围
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            try:
                start, end = int(a), int(b)
            except ValueError:
                return None
        else:
            try:
                start = end = int(base)
            except ValueError:
                # 周几名称(sun/mon/...)
                names = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
                         "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                         "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
                key = base.lower()
                if key in names:
                    start = end = names[key]
                else:
                    return None
        if start < lo or end > hi or start > end:
            return None
        values.update(range(start, end + 1, step))
    return sorted(values) if values else None


def parse_cron_expression(expr: str) -> CronFields | None:
    """解析 5 字段 cron。返回 None 表示非法。对应原版 parseCronExpression。"""
    if not isinstance(expr, str):
        return None
    parts = expr.strip().split()
    if len(parts) != 5:
        return None
    expanded: list[list[int]] = []
    for i, p in enumerate(parts):
        lo, hi = FIELD_RANGES[i]
        result = _expand_field(p, lo, hi)
        if result is None:
            return None
        expanded.append(result)
    return CronFields(
        minute=expanded[0], hour=expanded[1], day_of_month=expanded[2],
        month=expanded[3], day_of_week=expanded[4],
    )


def compute_next_cron_run(fields: CronFields, from_dt) -> "datetime | None":
    """从 from_dt 起向后逐分钟查找下一次匹配时刻(本地时区)。对应原版 computeNextCronRun。"""
    from datetime import datetime, timedelta

    minute_set = set(fields.minute)
    hour_set = set(fields.hour)
    dom_set = set(fields.day_of_month)
    mon_set = set(fields.month)
    dow_set = set(fields.day_of_week)

    # 从下一分钟开始
    t = from_dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = from_dt + timedelta(days=366)
    while t < limit:
        if t.month in mon_set:
            dow = t.weekday()  # Monday=0 .. Sunday=6 -> cron Sunday=0
            cron_dow = (dow + 1) % 7
            dom_constrained = dom_set != set(range(1, 32))
            dow_constrained = dow_set != set(range(0, 7))
            dom_match = t.day in dom_set
            dow_match = cron_dow in dow_set
            # 标准 cron:dom 与 dow 都约束时,任一匹配即可
            date_match = (dom_match or dow_match) if (dom_constrained and dow_constrained) else (dom_match and dow_match)
            if date_match and t.hour in hour_set and t.minute in minute_set:
                return t
        t += timedelta(minutes=1)
    return None


def cron_to_human(cron: str) -> str:
    """cron 转人类可读描述。对应原版 cronToHuman(子集)。"""
    if not isinstance(cron, str):
        return str(cron)
    parts = cron.strip().split()
    if len(parts) != 5:
        return cron
    minute, hour, dom, month, dow = parts

    all_star = lambda *fs: all(f == "*" for f in fs)  # noqa: E731
    is_num = lambda f: bool(re.fullmatch(r"\d+", f))  # noqa: E731

    # 每 N 分钟
    m = re.fullmatch(r"\*/(\d+)", minute)
    if m and all_star(hour, dom, month, dow):
        n = int(m.group(1))
        return "Every minute" if n == 1 else f"Every {n} minutes"

    # 每小时(0 * * * *)
    if is_num(minute) and all_star(hour, dom, month, dow):
        mm = int(minute)
        return "Every hour" if mm == 0 else f"Every hour at :{mm:02d}"

    # 每 N 小时
    h = re.fullmatch(r"\*/(\d+)", hour)
    if is_num(minute) and h and all_star(dom, month, dow):
        n = int(h.group(1))
        mm = int(minute)
        suffix = "" if mm == 0 else f" at :{mm:02d}"
        return f"Every hour{suffix}" if n == 1 else f"Every {n} hours{suffix}"

    # 特定时刻
    if is_num(minute) and is_num(hour) and all_star(dom, month, dow):
        hh, mm = int(hour), int(minute)
        return f"At {hh:02d}:{mm:02d} every day"

    if is_num(minute) and is_num(hour) and all_star(dom, month) and dow != "*":
        hh, mm = int(hour), int(minute)
        return f"At {hh:02d}:{mm:02d} on {dow}"

    # 兜底:原样返回
    return cron
