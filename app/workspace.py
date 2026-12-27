"""企画ごとの作業フォルダ（Gitリポジトリ）を扱う。"""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
DOCS = ["README.md", "docs"]

CLAUDE_MD = """# この企画のルール

- 決まったことは必ず守る: @docs/決定事項.md
- 企画の全体像: @docs/企画書.md
- この企画のルール: @docs/ルール.md
- 作業の引き継ぎメモは docs/メモ.md に短く残す
"""
README = "# {name}\n\nまだ企画の段階です。内容が固まったら、概要と使い方をここにまとめます。\n"
PLAN = "# 企画書: {name}\n\n## ひとことで言うと\n\n（未定）\n\n## 目的\n\n（未定）\n\n## 主な内容\n\n（未定）\n\n## 未決定のこと\n\n（未定）\n"
IGNORE = "uploads/\n.env\n.env.*\nnode_modules/\n__pycache__/\n.venv/\n.claude/settings.local.json\n"


class GitError(RuntimeError):
    pass


@dataclass
class Change:
    sha: str
    files: list[tuple[str, str, str]]  # (追加行, 削除行, パス)
    diff: str


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        self._git_lock = asyncio.Lock()

    async def _git(self, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "git", "-c", "core.quotepath=false", "-c", "core.hooksPath=/dev/null",
            "-c", "user.name=kikaku-room", "-c", "user.email=bot@localhost",
            "-c", "commit.gpgsign=false", *args,
            cwd=self.root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        if proc.returncode:
            raise GitError(err.decode(errors="replace").strip())
        return out.decode(errors="replace")

    async def create(self, name: str) -> None:
        (self.root / "docs").mkdir(parents=True)
        for path, text in {
            "CLAUDE.md": CLAUDE_MD, "README.md": README.format(name=name), ".gitignore": IGNORE,
            "docs/企画書.md": PLAN.format(name=name),
            "docs/決定事項.md": "# 決定事項\n", "docs/ルール.md": "",
            "docs/メモ.md": "# Claudeのメモ\n",
        }.items():
            (self.root / path).write_text(text, encoding="utf-8")
        await self._git("init", "-q", "-b", "main")
        await self.commit("企画を作成")

    async def commit(self, message: str, only_docs: bool = False) -> Change | None:
        """変更があれば記録して内容を返す。なければ None。"""
        async with self._git_lock:
            paths = [p for p in DOCS if (self.root / p).exists()] if only_docs else ["."]
            if not paths:
                return None
            await self._git("add", "-A", "--", *paths)
            if not (await self._git("diff", "--cached", "--name-only")).strip():
                return None
            await self._git("commit", "-q", "-m", message[:200] or "更新")
            return await self._show((await self._git("rev-parse", "HEAD")).strip())

    async def _show(self, sha: str) -> Change:
        stat = await self._git("show", "--format=", "--numstat", "--no-renames", sha)
        files = [tuple(line.split("\t", 2)) for line in stat.splitlines() if line.strip()]
        return Change(sha, files, (await self._git("show", "--format=", "--no-renames", sha)).strip())

    async def undo(self, sha: str) -> Change:
        async with self._git_lock:
            try:
                await self._git("revert", "--no-edit", sha)
            except GitError:
                try:
                    await self._git("revert", "--abort")
                except GitError:
                    pass
                raise
            return await self._show((await self._git("rev-parse", "HEAD")).strip())

    async def decide(self, text: str, who: str) -> None:
        path = self.root / "docs/決定事項.md"
        path.parent.mkdir(exist_ok=True)
        old = path.read_text(encoding="utf-8") if path.exists() else "# 決定事項\n"
        day = datetime.now(JST).strftime("%Y-%m-%d")
        path.write_text(f"{old.rstrip()}\n- {day} {' '.join(text.split())}（{who}）\n", encoding="utf-8")
        await self.commit(f"決定事項: {text}", only_docs=True)

    def rules(self) -> str:
        path = self.root / "docs/ルール.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    async def set_rules(self, text: str) -> None:
        (self.root / "docs/ルール.md").write_text(text.strip() + "\n" if text.strip() else "", encoding="utf-8")
        await self.commit("企画のルールを変更", only_docs=True)

    def documents(self) -> dict[str, str]:
        """#資料に出すファイル。README が先頭。"""
        root = self.root.resolve()
        paths = [self.root / "README.md", *sorted((self.root / "docs").rglob("*.md"))]
        return {str(p.relative_to(self.root)): p.read_text(encoding="utf-8", errors="replace")
                for p in paths if p.is_file() and p.resolve().is_relative_to(root)}

    def resolve_share(self, path: str, max_bytes: int) -> Path:
        """Discordに送ってよいファイルか確かめる。だめなら ValueError。"""
        root = self.root.resolve()
        target = (root / path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError("企画フォルダの中にあるファイルだけ共有できます。")
        parts = target.relative_to(root).parts
        if ".git" in parts or target.name.startswith(".env"):
            raise ValueError("このファイルは共有できません。")
        if target.stat().st_size > max_bytes:
            raise ValueError(f"ファイルが大きすぎます（上限 {max_bytes // 1024 // 1024} MB）。")
        return target
