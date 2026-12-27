"""Discordの文字数制限に合わせた整形。"""
import difflib
from pathlib import Path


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


def code(text: str, lang: str = "") -> str:
    return f"```{lang}\n{text.replace('```', '`​``')}\n```"


def edit_preview(tool: str, data: dict, root: Path) -> str:
    """編集を許可する前に見せる差分。"""
    path = data.get("file_path", "")
    if tool == "Edit":
        old, new = data.get("old_string", ""), data.get("new_string", "")
    else:
        target, old, new = root / path, "", data.get("content", "")
        try:
            old = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            pass
    lines = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=3)
    return "\n".join(list(lines)[2:]) or "（変更なし）"


def short_path(path: str, root: Path) -> str:
    try:
        return str(Path(path).relative_to(root))
    except ValueError:
        return path
