"""テスト用の偽のDiscord・GitHub・Claude。"""
import itertools
import json
import threading
import types
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, MagicMock

import discord

from app.github import GitHubError

IDS = itertools.count(1000)


def missing():
    return discord.NotFound(MagicMock(status=404), "x")


class Msg:
    def __init__(self, box, content="", author=None, **kw):
        assert len(content or "") <= 2000, len(content)
        self.id, self.box, self.content, self.kw = next(IDS), box, content or "", kw
        self.author, self.attachments, self.mentions, self.role_mentions = author, [], [], []
        self.type, self.clean_content, self.guild, self.channel = discord.MessageType.default, self.content, box.guild, box
        self.pin, self.reactions, self.jump_url = AsyncMock(), [], f"https://discord.com/channels/1/{box.id}/{self.id}"

    @property
    def components(self):
        view = self.kw.get("view")
        return [types.SimpleNamespace(children=[types.SimpleNamespace(custom_id=x.item.custom_id) for x in view.children if hasattr(x, "act")])] if view else []

    async def add_reaction(self, emoji): self.reactions.append(emoji)

    async def edit(self, **kw):
        self.content = kw.get("content", self.content)
        assert len(self.content) <= 2000
        self.kw.update(kw)

    async def delete(self):
        self.box.messages.remove(self)

    async def create_thread(self, name="t", **kw):
        return self.box.guild.add(Thread(self.box, name))


class File:
    def __init__(self, filename, data=b"x", width=None):
        self.id, self.filename, self.data, self.size, self.width, self.height = next(IDS), filename, data, len(data), width, width

    async def read(self): return self.data


class Chan:
    def __init__(self, guild, name="", topic=None, overwrites=None, category=None, available_tags=None):
        self.id, self.guild, self.name, self.messages, self.archived = next(IDS), guild, name, [], False
        self.overwrites, self.category_id = overwrites, getattr(category, "id", None)
        self.mention = f"<#{self.id}>"

    @property
    def last_message_id(self): return self.messages[-1].id if self.messages else None

    @property
    def threads(self): return [c for c in self.guild.channels.values() if getattr(c, "parent_id", None) == self.id]

    async def send(self, content="", **kw):
        m = Msg(self, content, types.SimpleNamespace(bot=True, id=1, display_name="bot"), **kw)
        self.messages.append(m)
        return m

    def get_partial_message(self, i):
        for m in self.messages:
            if m.id == i:
                return m
        return MagicMock(edit=AsyncMock(side_effect=missing()), delete=AsyncMock(side_effect=missing()))

    async def fetch_message(self, i):
        for m in self.messages:
            if m.id == i:
                return m
        raise missing()

    async def edit(self, **kw):
        self.__dict__.update(kw)

    async def create_text_channel(self, name, **kw):
        return self.guild.add(Chan(self.guild, name, category=self, **kw))

    create_voice_channel = create_text_channel

    async def history(self, limit=100, before=None, after=None, oldest_first=False):
        for m in self.messages if oldest_first else reversed(self.messages):
            if (not before or m.id < before.id) and (not after or m.id > after.id):
                yield m

    def typing(self):
        return MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))

    def text(self):
        return "\n".join(m.content for m in self.messages)


class Forum(Chan):
    type = discord.ChannelType.forum
    default_reaction_emoji = None

    async def create_thread(self, name, content, **kw):
        t = self.guild.add(Thread(self, name))
        t.owner_id = 1
        m = await t.send(content)
        m.id = t.id
        return types.SimpleNamespace(thread=t, message=m)


class Thread(Chan):
    def __init__(self, parent, name=""):
        super().__init__(parent.guild, name)
        self.parent, self.parent_id = parent, parent.id

    async def delete(self): self.guild.channels.pop(self.id)


class Role:
    def __init__(self, name, permissions=None):
        self.id, self.name, self.mention = next(IDS), name, "@" + name
        self.permissions = permissions or discord.Permissions.none()

    async def edit(self, reason=None, **kw): self.__dict__.update(kw)
    async def delete(self): pass


class User:
    bot = False
    created_at = joined_at = datetime(2020, 1, 1, tzinfo=timezone.utc)

    def __init__(self, name, admin=False):
        self.id, self.display_name, self.roles, self.mention = next(IDS), name, [], "@" + name
        self.guild_permissions = types.SimpleNamespace(manage_guild=admin)

    async def add_roles(self, *roles):
        self.roles += roles


class Guild:
    def __init__(self, forum=True):
        self.id, self.channels, self.roles, self.users, self.forum, self.name = 1, {}, {}, {}, forum, "企画開発室"
        self.owner_id = None
        self.default_role, self.me, self.filesize_limit = Role("everyone", discord.Permissions(view_channel=True, send_messages=True, create_instant_invite=True, mention_everyone=True, connect=True)), Role("bot"), 10 ** 7
        self.me.guild_permissions = discord.Permissions.all()
        self.self_role = Role("bot-role", discord.Permissions.all())

    @property
    def members(self): return list(self.users.values())

    def add(self, c):
        self.channels[c.id] = c
        return c

    async def create_role(self, name, permissions=None):
        r = Role(name, permissions)
        self.roles[r.id] = r
        return r

    async def create_category(self, name, overwrites):
        return self.add(Chan(self, name, overwrites=overwrites))

    async def create_forum(self, name, category, topic, overwrites, available_tags, default_reaction_emoji=None):
        if not self.forum:
            raise discord.HTTPException(MagicMock(status=400), "no forum")
        f = self.add(Forum(self, name, topic, overwrites, category))
        f.topic, f.available_tags, f.default_reaction_emoji = topic, available_tags, default_reaction_emoji
        return f

    async def create_text_channel(self, name, topic=None, position=None, overwrites=None):
        return self.add(Chan(self, name, topic, overwrites))

    def get_role(self, i): return self.roles.get(i)
    def get_member(self, i): return self.users.get(i)
    async def fetch_member(self, i): return self.users[i]

    async def fetch_channel(self, i):
        if i not in self.channels:
            raise missing()
        return self.channels[i]


class Press:
    """ボタンを押した、またはコマンドを打ったときの情報。"""

    def __init__(self, user, guild, channel=None, client=None):
        self.user, self.guild, self.channel, self.client = user, guild, channel, client
        self.out, self.modal, self.view, self.used = [], None, None, False
        self.message = Msg(channel or Chan(guild), "元の文")
        self.response = types.SimpleNamespace(
            is_done=lambda: self.used, defer=self._defer, send_message=self._send, edit_message=self._send, send_modal=self._modal)
        self.followup = types.SimpleNamespace(send=self._send)

    async def _defer(self, **kw): self.used = True

    async def _send(self, content="", **kw):
        assert len(content or "") <= 2000
        self.used = True
        self.out.append(content or "")
        self.view = kw.get("view") or self.view
        self.embed = kw.get("embed")

    async def edit_original_response(self, content="", **kw):
        await self._send(content, **kw)

    async def _modal(self, modal): self.modal = modal

    @property
    def said(self): return "\n".join(self.out)

    async def fill(self, *values, user=None):
        """開いた入力画面に書いて送信する。"""
        for f, v in zip(self.modal.fields, values):
            f._value = v
        p = Press(user or self.user, self.guild, self.channel, self.client)
        try:
            await self.modal.on_submit(p)
        except Exception as e:
            await self.modal.on_error(p, e)
        return p

    async def click(self, label):
        """返事に付いているボタンを押す。"""
        item = next(b for b in self.view.children if getattr(b, "label", "").startswith(label))
        p = Press(self.user, self.guild, self.channel, self.client)
        try:
            await item.callback(p)
        except Exception as e:
            await self.view.on_error(p, e, item)
        return p


def stamp(at=None):
    return (at or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGitHub:
    token = "t"
    session = None

    def __init__(self):
        self.items, self.prs, self.notes, self.tree, self.files = {}, {}, [], {}, None
        self.goals, self.made, self.repo_error, self.renamed = {}, [], None, None
        self.published, self.papers, self.base_sha = [], {}, "b1"
        self.private, self.count, self.ci_result = True, itertools.count(1), "success"

    def new_issue(self, title, body="", labels=(), milestone=None):
        n = next(self.count)
        self.items[n] = {"number": n, "title": title, "body": body, "html_url": f"https://github.com/o/r/issues/{n}", "state": "open",
                         "assignees": [], "labels": list(labels), "milestone": self.goals.get(milestone)}
        return self.items[n]

    def new_pull(self, title, author, branch, body="", draft=False):
        n = next(self.count)
        self.prs[n] = {"number": n, "title": title, "body": body, "html_url": f"https://github.com/o/r/pull/{n}", "state": "open", "draft": draft,
                       "merged_at": None, "user": {"login": author}, "head": {"ref": branch, "sha": f"sha{n}"}, "base": {"ref": "main"}, "mergeable": True}
        return self.prs[n]

    def merge(self, pr, closes=None):
        pr.update(state="closed", merged_at=stamp())
        if closes:
            self.items[closes]["state"] = "closed"

    def push(self, branch, author, *files, behind=0, at=None):
        self.tree[branch] = {"sha": f"{branch}{next(self.count)}", "behind": behind, "files": files,
                             "commit": {"sha": f"c{next(self.count)}", "author": {"login": author},
                                        "commit": {"message": f"{branch} の作業", "author": {"name": author}, "committer": {"date": stamp(at)}}}}

    async def create_repo(self, org, name, description, private=True, gitignore=None):
        if self.repo_error:
            raise self.repo_error
        self.made.append(f"{org}/{name}")
        self.private, self.gitignore = private, gitignore
        return {"full_name": f"{org}/{name}", "default_branch": "main", "private": private, "html_url": f"https://github.com/{org}/{name}"}

    async def rename_repo(self, repo, name):
        self.renamed = f"{repo.split('/')[0]}/{name}"
        return {"full_name": self.renamed}

    async def start_repo(self, repo, base, files, title):
        self.files = files
        return False

    async def repo(self, repo):
        if repo.startswith("team/") and repo not in self.made:
            raise GitHubError(404)
        return {"full_name": self.renamed or repo, "default_branch": "main", "private": self.private, "html_url": "https://github.com/" + repo}
    async def branch(self, repo, name): return {"protected": False, "commit": {"sha": self.base_sha}}
    async def issues(self, repo, since): return json.loads(json.dumps(list(self.items.values())))
    async def issue(self, repo, n): return {**self.items[n], "comments": 1} if n in self.items else {**self.prs[n], "pull_request": {}}
    async def create_issue(self, repo, title, body, labels, milestone=None): return self.new_issue(title, body, labels, milestone)

    async def edit_issue(self, repo, n, **v):
        if "assignees" in v:
            v["assignees"] = [{"login": x} for x in v["assignees"]]
        if "milestone" in v:
            v["milestone"] = self.goals.get(v["milestone"])
        v.pop("state_reason", None)
        self.items.get(n, self.prs.get(n)).update(v)

    async def comment(self, repo, n, text):
        self.notes.append({"id": next(self.count), "body": text, "updated_at": stamp(), "issue_url": f"https://x/issues/{n}"})
    async def comments(self, repo, since): return self.notes
    async def issue_comments(self, repo, n): return [{"user": {"login": "x"}, "body": c["body"]} for c in self.notes if c["issue_url"].endswith(f"/{n}")]

    async def merge_pull(self, repo, n, sha, method):
        assert self.prs[n]["head"]["sha"] == sha
        self.prs[n].update(state="closed", merged_at=stamp(), method=method)

    async def milestones(self, repo): return [m for m in self.goals.values() if m["state"] == "open"]

    async def save_milestone(self, repo, title, day, number=None):
        n = number or next(self.count)
        self.goals[n] = {"number": n, "title": title, "due_on": f"{day}T08:00:00Z", "state": "open"}
        return self.goals[n]

    async def close_milestone(self, repo, number): self.goals[number]["state"] = "closed"
    async def pulls(self, repo): return list(reversed(self.prs.values()))
    def key(self, repo): return self.token

    async def texts(self, repo, base, wanted, limit=8, most=40000):
        return {p: t for p, t in self.papers.items() if wanted(p) is not None}

    async def releases(self, repo): return self.published
    async def release_file(self, repo, asset_id): return b"game"
    async def pull(self, repo, n): return self.prs[n]
    async def diff(self, repo, n): return "+x"
    async def ci(self, repo, sha): return self.ci_result
    async def commits(self, repo, since): return []
    async def branches(self, repo): return [{"name": "main", "commit": {"sha": "m1"}}, *({"name": k, "commit": {"sha": v["sha"]}} for k, v in self.tree.items())]

    async def compare(self, repo, base, head):
        if head not in self.tree:
            raise GitHubError(404)
        t = self.tree[head]
        return {"ahead_by": 1, "behind_by": t["behind"], "files": [{"filename": f} for f in t["files"]], "commits": [t["commit"]]}

    async def propose_files(self, repo, base, branch, files, title, body):
        self.files = files
        if branch.startswith("kikaku-room"):
            return {"html_url": "https://github.com/o/r/pull/99", "number": 99}
        old = next((p for p in self.prs.values() if p["head"]["ref"] == branch and p["state"] == "open"), None)
        if old:
            old.update(title=title, body=body)
        return old or self.new_pull(title, "owner", branch, body)


# ---- 偽のClaude API ----
SCRIPT, SEEN = [], []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        if "count_tokens" in self.path:
            return self.reply(b'{"input_tokens":10}', "application/json")
        SEEN.append(body)
        block = SCRIPT.pop(0) if SCRIPT else {"type": "text", "text": "終わりました"}
        tool = block["type"] == "tool_use"
        start = {**block, "input": {}} if tool else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])} if tool else {"type": "text_delta", "text": block["text"]}
        events = [
            {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": body["model"],
             "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 50}},
            {"type": "message_stop"}]
        self.reply("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode(), "text/event-stream")

    def reply(self, data, kind):
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_claude(home) -> dict:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return dict(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}", ANTHROPIC_API_KEY="test", HOME=home,
                CLAUDE_CONFIG_DIR=home + "/.claude", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")


def use(name, **data):
    return {"type": "tool_use", "id": f"toolu_{next(IDS)}", "name": name, "input": data}
