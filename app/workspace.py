"""企画ごとの文書フォルダ（Gitリポジトリ）を扱う。コードはここには置かない。"""
import asyncio
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
DOCS_BRANCH = "kikaku-room"      # GitHubでは、このブランチにだけ文書を送る

CLAUDE_MD = """# この企画のルール

- 決まったことは必ず守る: @docs/決定事項.md
- 企画の全体像: @docs/企画書.md
- 役割分担: @docs/役割分担.md
- この企画のルール: @docs/ルール.md
- 今の状況: @docs/今の状況.md
- 今の作業の状況: @status/作業状況.md
- 作業の引き継ぎメモは docs/メモ.md に短く残す
"""
README = "# {name}\n\nまだ企画の段階です。内容が固まったら、概要と使い方をここにまとめます。\n"
PLAN = "# 企画書: {name}\n\n## ひとことで言うと\n\n（未定）\n\n## 目的\n\n（未定）\n\n## 主な内容\n\n（未定）\n\n## 未決定のこと\n\n（未定）\n"


class GitError(RuntimeError):
    pass


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        self._git_lock = asyncio.Lock()

    async def _git(self, *args: str, env: dict | None = None) -> str:
        import os
        proc = await asyncio.create_subprocess_exec(
            "git", "-c", "core.quotepath=false", "-c", "core.hooksPath=/dev/null",
            "-c", "user.name=kikaku-room", "-c", "user.email=bot@localhost",
            "-c", "commit.gpgsign=false", *args, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
            cwd=self.root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        if proc.returncode:
            raise GitError(err.decode(errors="replace").strip())
        return out.decode(errors="replace")

    async def create(self, name: str) -> None:
        for path, text in {
            "CLAUDE.md": CLAUDE_MD, "README.md": README.format(name=name), "docs/企画書.md": PLAN.format(name=name),
            "docs/役割分担.md": "# 役割分担\n\n（まだ決まっていません）\n", "docs/決定事項.md": "# 決定事項\n",
            "docs/ルール.md": "", "docs/メモ.md": "# Claudeのメモ\n", "status/作業状況.md": "# 作業の状況\n",
        }.items():
            self._put(path, text)
        await self._git("init", "-q", "-b", "main")
        await self.commit("企画を作成")

    def _put(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def read(self, path: str) -> str:
        target = self.root / path
        return target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""

    async def write(self, path: str, text: str, message: str) -> bool:
        if self.read(path) == text:
            return False
        self._put(path, text)
        return await self.commit(message)

    async def commit(self, message: str) -> bool:
        """変更があれば記録して True を返す。"""
        async with self._git_lock:
            await self._git("add", "-A")
            if not (await self._git("diff", "--cached", "--name-only")).strip():
                return False
            await self._git("commit", "-q", "-m", message[:200] or "更新")
            return True

    async def push(self, repo: str, token: str) -> None:
        """文書だけのブランチへ送る。鍵はファイルやコマンドの引数に残さない。"""
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        async with self._git_lock:
            await self._git("push", "-q", f"https://github.com/{repo}.git", f"HEAD:refs/heads/{DOCS_BRANCH}", env={
                "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {auth}"})

    async def decide(self, text: str, who: str) -> None:
        old = self.read("docs/決定事項.md") or "# 決定事項\n"
        day = datetime.now(JST).strftime("%Y-%m-%d")
        await self.write("docs/決定事項.md", f"{old.rstrip()}\n- {day} {' '.join(text.split())}（{who}）\n", f"決定事項: {text}")

    def rules(self) -> str:
        return self.read("docs/ルール.md")

    async def set_rules(self, text: str) -> None:
        await self.write("docs/ルール.md", text.strip() + "\n" if text.strip() else "", "企画のルールを変更")

    def documents(self) -> dict[str, str]:
        """#資料に出すファイル。README が先頭。"""
        root = self.root.resolve()
        paths = [self.root / "README.md", *sorted((self.root / "docs").rglob("*.md"))]
        return {str(p.relative_to(self.root)): p.read_text(encoding="utf-8", errors="replace")
                for p in paths if p.is_file() and p.resolve().is_relative_to(root)}
