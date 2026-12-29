"""日付と時刻の読み書き。すべて日本時間。"""
import re
import unicodedata
from datetime import date, datetime, timedelta

from .workspace import JST

DAYS = "月火水木金土日"


def today() -> date:
    return datetime.now(JST).date()


def _day(text: str) -> date | None:
    if found := re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", text):
        year, month, day = map(int, found.groups())
    elif found := re.search(r"(?<!\d)(\d{1,2})[-/月.](\d{1,2})(?!\d)", text):
        year, (month, day) = 0, map(int, found.groups())
    else:
        return next((today() + timedelta(days=n) for n, w in enumerate(("今日", "明日", "明後日")) if text.startswith(w)), None)
    try:
        if year:
            return date(year, month, day)
        found = date(today().year, month, day)   # 年を省いたら、次に来るその日
        return found if found >= today() else date(today().year + 1, month, day)
    except ValueError:
        return None


def _time(text: str) -> tuple[int, int] | None:
    found = re.search(r"(\d{1,2}):(\d{2})", text) or re.search(r"(\d{1,2})時(半|\d{1,2})?", text)
    if not found:
        return None
    hour, minute = int(found[1]), 30 if found[2] == "半" else int(found[2] or 0)
    return (hour, minute) if hour < 24 and minute < 60 else None


def parse_day(text: str) -> date:
    if day := _day(unicodedata.normalize("NFKC", text).strip()):
        return day
    raise ValueError("日付は「1/10」か「2027-01-10」の形で書いてください。")


def parse(text: str) -> int:
    """「1/10 21:00」などを読む。過ぎた日時は断る。"""
    plain = unicodedata.normalize("NFKC", text).strip()
    day, time = _day(plain), _time(plain)
    if not day or not time:
        raise ValueError(f"「{text.strip()[:30]}」を読めませんでした。「1/10 21:00」の形で書いてください。")
    at = datetime(day.year, day.month, day.day, *time, tzinfo=JST)
    if at < datetime.now(JST):
        raise ValueError(f"「{text.strip()[:30]}」はもう過ぎています。")
    return int(at.timestamp())


def next_weekly(text: str) -> int:
    """「日 21:00」の、次に来る日時。"""
    plain = unicodedata.normalize("NFKC", text).strip()
    time = _time(plain)
    if not plain or plain[0] not in DAYS or not time:
        raise ValueError("曜日と時刻は「日 21:00」の形で書いてください。")
    now = datetime.now(JST)
    at = datetime(now.year, now.month, now.day, *time, tzinfo=JST) + timedelta(days=(DAYS.index(plain[0]) - now.weekday()) % 7)
    return int((at if at > now else at + timedelta(days=7)).timestamp())


def show(at: int) -> str:
    t = datetime.fromtimestamp(at, JST)
    return f"{t.month}/{t.day}（{DAYS[t.weekday()]}）{t:%H:%M}"


def show_day(day: str | date) -> str:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    left = (d - today()).days
    return f"{d.month}/{d.day}（{DAYS[d.weekday()]}）" + ("　今日" if left == 0 else f"　あと{left}日" if left > 0 else "")


def day_of(at: int) -> date:
    return datetime.fromtimestamp(at, JST).date()


def hour() -> int:
    return datetime.now(JST).hour
