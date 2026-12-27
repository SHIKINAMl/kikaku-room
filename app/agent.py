"""Claude（Agent SDK）を1ターン動かす。Discordには依存しない。"""
import asyncio
import dataclasses
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from claude_agent_sdk import (
    AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage,
    TextBlock, ToolUseBlock, create_sdk_mcp_server, tool,
)
from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny

from .common import PLUGIN
from .workspace import Workspace

log = logging.getLogger(__name__)
SHARE = "mcp__discord__share_file"
# Discordでは役に立たない、または作業フォルダが変わって変更を見失う道具
UNUSED = ["EnterWorktree", "ExitWorktree", "CronCreate", "CronDelete", "CronList", "ListConnectors", "SearchMcpRegistry",
          "SuggestConnectors", "ListPlugins", "SearchPlugins", "SuggestPluginInstall", "ListSkills", "SearchSkills", "SuggestSkills"]
DOC_RULES = ["Edit(/docs/**)", "Edit(/README.md)"]

COMMON = """あなたはDiscord上で、複数人のチームの企画と開発を手伝っています。
- 日本語で、短く読みやすく答える。Discordでは表が崩れるので、箇条書きを使う。
- 発言は「[名前] 内容」の形で届く。誰の意見かを区別する。
- 判断に迷うことは AskUserQuestion で聞く。
- docs/ と README.md は #資料 チャンネルに自動で公開され、人はそこでは編集できない。
  README.md=概要、docs/企画書.md=企画の本体、docs/決定事項.md=決まったこと、docs/メモ.md=あなたの引き継ぎメモ。
  人が決めていないことを決定事項に書かない。docs/ルール.md（企画のルール）は、人に頼まれたときだけ直す。
- パスワードやAPIキーなどの秘密の値を、文書や返答に書かない。
"""
PLAN = COMMON + """今いるのは #企画 チャンネル。相談、整理、要約、文書の更新だけを行う。
プログラムの作成や編集を頼まれたら、#作業 に書いてもらうよう伝える。"""
WORK = COMMON + f"""今いるのは #作業 のスレッド。実装などの作業を行う。
- gitのコミットはボットが自動で行うので、自分ではしない。
- 途中成果物や完成した画像・ファイルは {SHARE} で見せる。完成物は final を true にする。
- 終わったら、変えた点と確認方法を短くまとめる。"""


class UI(Protocol):
    async def text(self, text: str) -> None: ...
    async def status(self, text: str) -> None: ...
    async def approve(self, tool: str, data: dict, reason: str | None) -> "Decision": ...
    async def ask(self, questions: list[dict]) -> dict[str, Any] | None: ...
    async def share(self, path, caption: str, final: bool) -> None: ...
    share_limit: int


@dataclass
class Setup:
    """設定・共通ルール・スキルのうち、1ターンに必要なもの。"""
    model: str
    effort: str = "auto"
    web: bool = True
    commands: tuple[str, ...] = ()       # 確認なしで使えるコマンド
    rules: str = ""
    skills: tuple[str, ...] = ()
    plugin: Path | None = None


@dataclass
class Decision:
    kind: str            # once / always / deny / timeout
    message: str = ""


@dataclass
class Result:
    session_id: str | None
    cost: float
    text: str
    error: str | None
    mode: str


class Turn:
    """1ターン分の実行。stop() で途中停止できる。"""

    def __init__(self, ws: Workspace, ui: UI, setup: Setup, *, planning: bool,
                 mode: str = "default", session_id: str | None = None, budget: float = 1.0):
        self.ws, self.ui, self.planning, self.mode = ws, ui, planning, mode
        self.stopped = asyncio.Event()
        self.client: ClaudeSDKClient | None = None
        self.session_id = session_id
        read = ["Read", "Glob", "Grep", *(["WebSearch"] if setup.web else [])]
        rules = [SHARE, *DOC_RULES]
        for command in () if planning else setup.commands:
            rules += [f"Bash({command})", f"Bash({command} *)"]
        if setup.plugin:
            rules.append(f"Read(/{setup.plugin}/**)")
        prompt = PLAN if planning else WORK
        if setup.rules.strip():
            prompt += f"\n\n# 全企画に共通のルール（管理者が決めたもの。必ず守る）\n{setup.rules.strip()}"
        self.options = ClaudeAgentOptions(
            cwd=ws.root,
            model=setup.model,
            effort=None if planning or setup.effort == "auto" else setup.effort,
            system_prompt={"type": "preset", "preset": "claude_code", "append": prompt},
            tools=[*read, "Edit", "Write", "AskUserQuestion", "Skill"] if planning else {"type": "preset", "preset": "claude_code"},
            allowed_tools=[*read[1:], *rules],
            disallowed_tools=[*UNUSED, *([] if setup.web else ["WebSearch", "WebFetch"])],
            permission_mode="default" if planning else mode,
            setting_sources=["project"],
            strict_mcp_config=True,
            plugins=[{"type": "local", "path": str(setup.plugin)}] if setup.plugin else [],
            skills=[f"{PLUGIN}:{name}" for name in setup.skills],
            # スキルに埋め込まれたコマンドが、確認なしで動くのを防ぐ
            settings=json.dumps({"disableSkillShellExecution": True}),
            mcp_servers={"discord": create_sdk_mcp_server("discord", tools=[self._share_tool()])},
            can_use_tool=self._can_use_tool,
            resume=session_id,
            max_turns=80,
            max_budget_usd=max(budget, 0.01),
        )

    async def stop(self) -> None:
        self.stopped.set()
        if self.client:
            try:
                await self.client.interrupt()
            except Exception:
                log.exception("停止に失敗")

    def _share_tool(self):
        @tool("share_file", "企画フォルダ内のファイルをDiscordに投稿して見せる。完成物なら final を true。", {
            "type": "object",
            "properties": {"path": {"type": "string"}, "caption": {"type": "string"},
                           "final": {"type": "boolean"}},
            "required": ["path"]})
        async def share_file(args):
            try:
                path = self.ws.resolve_share(args["path"], self.ui.share_limit)
                await self.ui.share(path, args.get("caption", ""), bool(args.get("final")))
                return {"content": [{"type": "text", "text": "共有しました。"}]}
            except Exception as e:
                return {"content": [{"type": "text", "text": f"共有できませんでした: {e}"}], "is_error": True}
        return share_file

    async def _can_use_tool(self, name, data, context):
        try:
            return await self._decide(name, data, context)
        except Exception:
            log.exception("許可の確認に失敗")
            return PermissionResultDeny(message="許可の確認画面を出せませんでした。", interrupt=True)

    async def _decide(self, name, data, context):
        if self.stopped.is_set():
            return PermissionResultDeny(message="停止されました。", interrupt=True)
        if name == "AskUserQuestion":
            answers = await self.ui.ask(data.get("questions", []))
            if answers is None:
                return PermissionResultDeny(message="返事がありませんでした。", interrupt=True)
            return PermissionResultAllow(updated_input={"questions": data.get("questions", []), "answers": answers})
        if self.planning:
            return PermissionResultDeny(message="#企画 では文書（docs/ と README.md）しか編集できません。")
        decision = await self.ui.approve(name, data, context.decision_reason)
        if decision.kind == "timeout":
            return PermissionResultDeny(message="返事がなかったため中断しました。", interrupt=True)
        if decision.kind == "deny":
            return PermissionResultDeny(message=decision.message or "ユーザーが拒否しました。")
        if name == "ExitPlanMode":
            self.mode = "default"
        updates = None
        if decision.kind == "always":
            # 許可の記憶はこの実行の間だけ。ファイルには残さない
            updates = [dataclasses.replace(s, destination="session") for s in context.suggestions]
            if any(s.type == "setMode" and s.mode == "acceptEdits" for s in updates):
                self.mode = "acceptEdits"
        return PermissionResultAllow(updated_input=data, updated_permissions=updates)

    async def run(self, prompt: str) -> Result:
        cost, error, last = 0.0, None, ""
        try:
            async with ClaudeSDKClient(self.options) as client:
                self.client = client
                await client.query(prompt)
                async for msg in client.receive_response():
                    if isinstance(msg, AssistantMessage) and not msg.parent_tool_use_id:
                        for block in msg.content:
                            if isinstance(block, TextBlock) and block.text.strip():
                                last = block.text
                                await self.ui.text(block.text)
                            elif isinstance(block, ToolUseBlock):
                                await self.ui.status(describe(block.name, block.input))
                    elif isinstance(msg, ResultMessage):
                        self.session_id = msg.session_id or self.session_id
                        cost = msg.total_cost_usd or 0.0
                        if not self.stopped.is_set():
                            error = explain(msg)
        except Exception as e:
            log.exception("実行に失敗")
            if not self.stopped.is_set():
                error = f"実行に失敗しました（{type(e).__name__}）。ボットのログを確認してください。"
        finally:
            self.client = None
        return Result(self.session_id, cost, last, error, self.mode)


def explain(msg: ResultMessage) -> str | None:
    if msg.subtype == "error_max_budget_usd":
        return "1回の費用の上限に達したので止めました。続けるには、このスレッドに書いてください。"
    if msg.subtype == "error_max_turns":
        return "手順の回数の上限に達したので止めました。続けるには、このスレッドに書いてください。"
    if msg.api_error_status:
        hint = {401: "APIキーを確認してください。", 429: "混雑か利用制限です。少し待ってください。",
                529: "Claudeが混雑しています。少し待ってください。"}.get(msg.api_error_status, "")
        return f"Claude APIのエラー（{msg.api_error_status}）。{hint}"
    if msg.is_error:
        return "途中で中断しました。続けるには、もう一度書いてください。"
    return None


LABELS = {"Read": "読んでいます", "Edit": "編集しています", "Write": "書いています", "Bash": "コマンドを実行しています",
          "Glob": "ファイルを探しています", "Grep": "中身を検索しています", "WebSearch": "Webを検索しています",
          "WebFetch": "Webページを読んでいます", "AskUserQuestion": "質問しています", "Skill": "スキルを使っています", SHARE: "ファイルを共有しています"}


def describe(name: str, data: dict) -> str:
    detail = data.get("description") or data.get("file_path") or data.get("pattern") or data.get("query") or data.get("skill") or ""
    detail = str(detail).rsplit("/", 1)[-1] if "file_path" in data else str(detail)
    return f"{LABELS.get(name, name)}{'：' + detail[:80] if detail else ''}"
