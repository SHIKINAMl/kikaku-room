"""Discordの文字数制限に合わせた整形と、文字の比べ方。"""
import difflib
import re
import unicodedata


def split(text: str, limit: int = 1900) -> list[str]:
    """行の切れ目で分ける。コードブロックの途中なら閉じて開き直す。"""
    chunks, cur, fence = [], "", None
    room = limit - 8
    for line in text.strip().splitlines():
        while len(line) > room - 80:
            head, line = line[:room - 80], line[room - 80:]
            cur, chunks = _push(cur, head, chunks, fence, room)
        cur, chunks = _push(cur, line, chunks, fence, room)
        mark = line.strip()
        if mark.startswith("```"):
            fence = None if fence else mark[:40]
    if cur.strip():
        chunks.append(cur)
    return chunks


def _push(cur, line, chunks, fence, room):
    if cur and len(cur) + len(line) + 1 > room:
        chunks.append(cur + ("\n```" if fence else ""))
        cur = fence or ""
    return (f"{cur}\n{line}" if cur else line), chunks


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).lower())


def similarity(a: str, b: str) -> float:
    """題名の近さ（0〜1）。2文字ずつの重なりと、並びの近さの大きいほう。"""
    a, b = _plain(a), _plain(b)
    if not a or not b:
        return 0.0
    pa, pb = ({s[i:i + 2] for i in range(max(len(s) - 1, 1))} for s in (a, b))
    return max(2 * len(pa & pb) / (len(pa) + len(pb)), difflib.SequenceMatcher(None, a, b).ratio())


def areas_of(text: str) -> list[str]:
    """「触る場所」を1つずつに分ける。"""
    return list(dict.fromkeys(p.strip().strip("`").strip("/") for p in re.split(r"[\n,、，]", text) if p.strip(" `/")))[:30]


def same_place(a: str, b: str) -> bool:
    """同じ場所か、片方がもう片方のフォルダの中か。"""
    a, b = a.lower(), b.lower()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/") or a.endswith("/" + b) or b.endswith("/" + a)
