"""全企画で共有するルールとスキル。"""
import io
import json
import re
import shutil
import stat
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

PLUGIN = "room"           # スキルは room:名前 として読み込まれる
MAX_SKILLS = 25           # Discordの選択肢の上限
MAX_FILES, MAX_BYTES = 100, 5 * 1024 * 1024
KEEP = ("name", "description", "when_to_use", "license")


@dataclass
class Skill:
    name: str
    description: str
    body: str
    extra: dict = field(default_factory=dict)          # 残す見出し項目
    files: dict[str, bytes] = field(default_factory=dict)  # SKILL.md 以外
    notes: list[str] = field(default_factory=list)      # 追加前に見せる注意

    def text(self) -> str:
        head = {"name": self.name, "description": self.description, **self.extra}
        return f"---\n{yaml.safe_dump(head, allow_unicode=True, sort_keys=False)}---\n\n{self.body.strip()}\n"


def skill_name(raw: str) -> str:
    # 日本語の名前は Claude Code 側で「-」に置き換えられ、読み込めなくなる
    name = unicodedata.normalize("NFKC", raw).strip().lower().replace(" ", "-").replace("_", "-")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 50:
        raise ValueError("スキルの名前は、半角の英数字とハイフンで50文字以内にしてください（例: plan-review）。説明と内容は日本語で書けます。")
    return name


def make_skill(name: str, description: str, body: str) -> Skill:
    if not description.strip() or not body.strip():
        raise ValueError("説明と内容の両方が必要です。")
    skill = Skill(skill_name(name), " ".join(description.split())[:1000], body)
    if re.search(r"(^|\s)!`|^```!", body, re.M):
        skill.notes.append("自動で実行されるコマンドが書かれていますが、このボットでは動きません。")
    return skill


def parse_skill(text: str, fallback_name: str = "") -> Skill:
    """SKILL.md を読む。許可を飛ばせる項目（allowed-tools や hooks など）は取り除く。"""
    match = re.match(r"\ufeff?---\r?\n(.*?)\r?\n---\r?\n?(.*)", text, re.S)
    try:
        head = yaml.safe_load(match.group(1)) if match else None
    except yaml.YAMLError:
        raise ValueError("SKILL.md の先頭（--- で囲まれた部分）を読めませんでした。") from None
    if not isinstance(head, dict):
        raise ValueError("SKILL.md の先頭に、--- で囲んだ name と description が必要です。")
    skill = make_skill(str(head.get("name") or fallback_name), str(head.get("description") or ""), match.group(2))
    skill.extra = {k: str(head[k]) for k in KEEP[2:] if head.get(k)}
    dropped = [str(k) for k in head if k not in KEEP]
    if dropped:
        skill.notes.append(f"安全のため、次の項目を取り除きます: {', '.join(dropped)[:300]}")
    return skill


def unzip(data: bytes, max_files: int, max_bytes: int) -> dict[PurePosixPath, bytes]:
    """zipを安全に開く。外を指す名前、リンク、大きすぎるものは断る。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        entries = [e for e in archive.infolist() if not e.is_dir() and "__MACOSX" not in e.filename]
        if len(entries) > max_files or sum(e.file_size for e in entries) > max_bytes:
            raise ValueError(f"ファイルが多すぎるか、大きすぎます（{max_files}個・{max_bytes // 1024 // 1024}MBまで）。")
        files = {}
        for e in entries:
            path = PurePosixPath(e.filename.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts or ".git" in path.parts or ":" in path.parts[0] or stat.S_ISLNK(e.external_attr >> 16):
                raise ValueError("使えない場所を指すファイルが入っています。")
            files[path] = archive.read(e)
        return files
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
        raise ValueError("zipを開けませんでした。") from None


def read_upload(filename: str, data: bytes) -> Skill:
    if filename.lower().endswith(".md"):
        return parse_skill(data.decode("utf-8", errors="replace"), "")
    files = unzip(data, MAX_FILES, MAX_BYTES)
    tops = [p for p in files if p.name == "SKILL.md" and len(p.parts) <= 2]
    if len(tops) != 1:
        raise ValueError("zipの直下か、1つ目のフォルダの中に、SKILL.md を1つだけ入れてください。")
    base = tops[0].parent
    skill = parse_skill(files[tops[0]].decode("utf-8", errors="replace"), base.name)
    skill.files = {str(p.relative_to(base)): d for p, d in files.items() if p != tops[0] and p.is_relative_to(base)}
    if any(p.rsplit(".", 1)[-1] in ("py", "sh", "js", "ts", "rb", "ps1", "bat") for p in skill.files):
        skill.notes.append("プログラムが入っています。信頼できる配布元か確認してください。")
    return skill


class Common:
    def __init__(self, root: Path):
        self.rules_path = root / "ルール.md"
        self.plugin = root / "plugin"
        self.skills_dir = self.plugin / "skills"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        meta = self.plugin / ".claude-plugin/plugin.json"
        meta.parent.mkdir(exist_ok=True)
        meta.write_text(json.dumps({"name": PLUGIN, "version": "1.0.0", "description": "共通スキル"}, ensure_ascii=False),
                        encoding="utf-8")

    @property
    def rules(self) -> str:
        return self.rules_path.read_text(encoding="utf-8") if self.rules_path.exists() else ""

    @rules.setter
    def rules(self, text: str) -> None:
        self.rules_path.write_text(text.strip() + "\n" if text.strip() else "", encoding="utf-8")

    def skills(self) -> dict[str, Skill]:
        found = {}
        for path in sorted(self.skills_dir.glob("*/SKILL.md")):
            try:
                found[path.parent.name] = parse_skill(path.read_text(encoding="utf-8"), path.parent.name)
            except ValueError:
                continue
        return found

    def install(self, skill: Skill, keep_files: bool = False) -> None:
        folder = self.skills_dir / skill.name
        if not folder.exists() and len(self.skills()) >= MAX_SKILLS:
            raise ValueError(f"スキルは{MAX_SKILLS}個までです。")
        if folder.exists() and not keep_files:
            shutil.rmtree(folder)
        folder.mkdir(exist_ok=True)
        for name, data in skill.files.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (folder / "SKILL.md").write_text(skill.text(), encoding="utf-8")

    def remove(self, name: str) -> bool:
        if name not in self.skills():
            return False
        shutil.rmtree(self.skills_dir / name)
        return True

    def documents(self) -> dict[str, str]:
        docs = {"共通ルール": self.rules or "（まだありません）"}
        for name, s in self.skills().items():
            files = "\n\n入っているファイル: " + "、".join(
                str(p.relative_to(self.skills_dir / name)) for p in sorted((self.skills_dir / name).rglob("*"))
                if p.is_file() and p.name != "SKILL.md")
            docs[f"スキル：{name}"] = f"**使う場面:** {s.description}\n\n{s.body.strip()}" + (files if not files.endswith(": ") else "")
        return docs
