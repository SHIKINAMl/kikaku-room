"""GitHubとのやり取り。AIは使わない。"""
import base64
import hashlib
import json
import logging
import re
from datetime import datetime
from fnmatch import fnmatch
from urllib.parse import quote

import aiohttp

log = logging.getLogger(__name__)
API = "https://api.github.com"
WEB = "https://github.com"


class GitHubError(Exception):
    def __init__(self, status: int, message: str = ""):
        self.status = status
        super().__init__({
            401: "GitHubの鍵（GITHUB_TOKEN）が使えません。期限切れかもしれません。",
            403: "GitHubの鍵の権限が足りないか、回数の上限に達しました。",
            404: "GitHubで見つかりません。リポジトリ名と、鍵の対象になっているかを確認してください。",
            409: "リポジトリが空です。先にREADMEなどのファイルを1つ作ってください。",
            422: f"GitHubに受け付けてもらえませんでした。{message[:200]}",
            0: "GitHubにつながりませんでした。",
        }.get(status, f"GitHubのエラー（{status}）。{message[:200]}"))


def epoch(value: str | None) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()) if value else 0


def linked_issue(pr: dict) -> int | None:
    """PRがどのIssueのものか。本文の「Closes #12」か、ブランチ名「12-内容」で見分ける。"""
    text = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
    match = re.search(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|refs?)\s*:?\s+#(\d+)", text, re.I)
    return int(match.group(1)) if match else branch_issue(pr["head"]["ref"])


def branch_issue(name: str) -> int | None:
    match = re.match(r"(?:[\w.-]+/)?(?:issue-?)?(\d+)(?:[-_/]|$)", name, re.I)
    return int(match.group(1)) if match else None


class GitHub:
    def __init__(self, token: str, org: str = "", personal: str = ""):
        self.token, self.org, self.personal = token, org, personal
        self.session: aiohttp.ClientSession | None = None
        self.cache: dict[str, tuple[str, object]] = {}

    def key(self, repo: str) -> str:
        """「持ち主/名前」に合う鍵。Organizationの外には、個人用の鍵を使う。"""
        outside = repo.split("/")[0].lower() != self.org.lower()
        return self.personal if self.personal and (not self.token or self.org and outside) else self.token

    async def request(self, method: str, path: str, *, params=None, body=None, raw: bool = False):
        token = self.key(path.removeprefix("/repos/")) if path.startswith("/repos/") else self.token
        if not token:
            raise GitHubError(401)
        if not self.session:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
        headers = {"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "kikaku-room",
                   "Accept": "application/vnd.github.diff" if raw else "application/vnd.github+json"}
        key = f"{path}?{sorted((params or {}).items())}"
        # 前回から変わっていなければ、GitHubの回数制限を使わずに済む
        if method == "GET" and not raw and key in self.cache:
            headers["If-None-Match"] = self.cache[key][0]
        try:
            async with self.session.request(method, API + path, params=params, json=body, headers=headers) as r:
                if r.status == 304:
                    return self.cache[key][1]
                if raw and r.status == 200:
                    return await r.text(errors="replace")
                data = await r.json(content_type=None) if r.status != 204 else None
                if r.status >= 400:
                    raise GitHubError(r.status, str((data or {}).get("message", "")))
                if method == "GET" and r.headers.get("ETag"):
                    if len(self.cache) > 2000:
                        self.cache.clear()
                    self.cache[key] = (r.headers["ETag"], data)
                return data
        except (aiohttp.ClientError, TimeoutError):
            raise GitHubError(0) from None

    async def pages(self, path: str, params: dict, limit: int = 5) -> list:
        found = []
        for page in range(1, limit + 1):
            data = await self.request("GET", path, params={**params, "per_page": 100, "page": page})
            found += data
            if len(data) < 100:
                break
        return found

    # リポジトリ
    async def repo(self, repo):
        return await self.request("GET", f"/repos/{repo}")

    async def texts(self, repo, base, wanted, limit=8, most=40000) -> dict[str, str]:
        """文書を読む。wanted(パス) が並び順（小さいほど先）を返したものだけ。"""
        tree = (await self.request("GET", f"/repos/{repo}/git/trees/{quote(base, safe='')}", params={"recursive": "1"}))["tree"]
        found = sorted((order, x["path"], x["sha"]) for x in tree if x["type"] == "blob" and x.get("size", 0) <= most and (order := wanted(x["path"])) is not None)
        out = {}
        for _, path, sha in found[:limit]:
            blob = await self.request("GET", f"/repos/{repo}/git/blobs/{sha}")
            out[path] = base64.b64decode(blob["content"]).decode("utf-8", errors="replace")
        return out

    async def branch(self, repo, name):
        return await self.request("GET", f"/repos/{repo}/branches/{quote(name, safe='')}")

    async def branches(self, repo):
        return await self.pages(f"/repos/{repo}/branches", {})

    async def compare(self, repo, base, head):
        return await self.request("GET", f"/repos/{repo}/compare/{quote(base, safe='')}...{quote(head, safe='')}")

    async def commits(self, repo, since: str):
        return await self.pages(f"/repos/{repo}/commits", {"since": since}, 1)

    async def create_repo(self, org, name, description, private=True, gitignore=None):
        """Organizationにリポジトリを作る。消したり、既存のものの設定を変えたりはしない。"""
        try:
            return await self.request("POST", f"/orgs/{org}/repos", body={
                "name": name, "description": description, "private": private, "auto_init": True, "delete_branch_on_merge": True,
                **({"gitignore_template": gitignore} if gitignore else {})})
        except GitHubError as e:
            if e.status in (403, 404):
                raise GitHubError(422, f"{org} にリポジトリを作れません。鍵の「Administration」が Read and write か、Resource owner が {org} かを確認してください。") from None
            raise

    async def rename_repo(self, repo, name):
        try:
            return await self.request("PATCH", f"/repos/{repo}", body={"name": name})
        except GitHubError as e:
            if e.status == 403:
                raise GitHubError(422, "名前を変えられません。鍵の「Administration」が Read and write か確認してください。") from None
            raise

    async def start_repo(self, repo, base, files, title) -> bool:
        """作ったばかりのリポジトリに最初のファイルを入れ、mainを保護する。保護できたら True。"""
        await self.request("PATCH", f"/repos/{repo}/git/refs/heads/{quote(base)}", body={"sha": await self._commit(repo, base, files, title)})
        try:
            await self.request("POST", f"/repos/{repo}/rulesets", body={
                "name": "mainはPRで変更する", "target": "branch", "enforcement": "active",
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "pull_request", "parameters": {
                    "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False, "require_code_owner_review": False,
                    "require_last_push_approval": False, "required_review_thread_resolution": False}}]})
            return True
        except GitHubError as e:
            log.info("mainを保護できませんでした（無料プランの非公開リポジトリでは使えません）: %s", e)
            return False

    # Issue
    async def issues(self, repo, since: str | None):
        params = {"state": "all" if since else "open", "sort": "updated", "direction": "asc"}
        return await self.pages(f"/repos/{repo}/issues", {**params, "since": since} if since else params)

    async def issue(self, repo, number):
        return await self.request("GET", f"/repos/{repo}/issues/{number}")

    async def create_issue(self, repo, title, body, labels, milestone=None):
        data = {"title": title, "body": body, "labels": labels}
        return await self.request("POST", f"/repos/{repo}/issues", body={**data, "milestone": milestone} if milestone else data)

    async def edit_issue(self, repo, number, **values):
        return await self.request("PATCH", f"/repos/{repo}/issues/{number}", body=values)

    async def comment(self, repo, number, text):
        return await self.request("POST", f"/repos/{repo}/issues/{number}/comments", body={"body": text})

    async def comments(self, repo, since: str):
        return await self.pages(f"/repos/{repo}/issues/comments", {"since": since, "sort": "updated"}, 2)

    async def issue_comments(self, repo, number):
        return await self.pages(f"/repos/{repo}/issues/{number}/comments", {}, 3)

    async def merge_pull(self, repo, number, sha, method):
        """確かめたときの sha から変わっていれば、GitHubが断る。"""
        try:
            return await self.request("PUT", f"/repos/{repo}/pulls/{number}/merge", body={"sha": sha, "merge_method": method})
        except GitHubError as e:
            if e.status in (405, 409):
                raise GitHubError(422, "マージできない状態です。確かめたあとに変更が足されたか、リポジトリの決まり（レビューの承認など）を満たしていません。") from None
            raise

    async def milestones(self, repo):
        return await self.pages(f"/repos/{repo}/milestones", {"state": "open"}, 1)

    async def save_milestone(self, repo, title, day, number=None):
        """GitHubのマイルストーンを作るか、日付を直す。日付だけが使われるので、時刻は日がずれない正午にする。"""
        body = {"title": title, "due_on": f"{day}T12:00:00Z", "state": "open"}
        if not number:
            found = await self.pages(f"/repos/{repo}/milestones", {"state": "all"}, 2)
            number = next((m["number"] for m in found if m["title"] == title), None)
        if number:
            return await self.request("PATCH", f"/repos/{repo}/milestones/{number}", body=body)
        return await self.request("POST", f"/repos/{repo}/milestones", body=body)

    async def close_milestone(self, repo, number):
        return await self.request("PATCH", f"/repos/{repo}/milestones/{number}", body={"state": "closed"})

    async def releases(self, repo):
        return await self.request("GET", f"/repos/{repo}/releases", params={"per_page": 10})

    async def release_file(self, repo, asset_id) -> bytes:
        """リリースに付いているファイルを受け取る。"""
        headers = {"Authorization": f"Bearer {self.key(repo)}", "Accept": "application/octet-stream", "User-Agent": "kikaku-room"}
        try:
            async with self.session.get(f"{API}/repos/{repo}/releases/assets/{asset_id}", headers=headers, timeout=aiohttp.ClientTimeout(total=300)) as r:
                if r.status != 200:
                    raise GitHubError(r.status)
                return await r.read()
        except (aiohttp.ClientError, TimeoutError):
            raise GitHubError(0) from None

    # PR
    async def pulls(self, repo):
        return await self.request("GET", f"/repos/{repo}/pulls",
                                  params={"state": "all", "sort": "updated", "direction": "desc", "per_page": 50})

    async def pull(self, repo, number):
        return await self.request("GET", f"/repos/{repo}/pulls/{number}")

    async def diff(self, repo, number) -> str:
        return await self.request("GET", f"/repos/{repo}/pulls/{number}", raw=True)

    async def ci(self, repo, sha) -> str | None:
        """テストの結果。success / failure / running。使っていなければ None。"""
        runs = (await self.request("GET", f"/repos/{repo}/actions/runs", params={"head_sha": sha, "per_page": 30}))["workflow_runs"]
        latest = {}
        for r in runs:  # 新しい順に返るので、種類ごとに最初の1つを見る
            latest.setdefault(r["workflow_id"], r)
        if not latest:
            return None
        if any(r["conclusion"] in ("failure", "timed_out", "startup_failure") for r in latest.values()):
            return "failure"
        return "success" if all(r["status"] == "completed" for r in latest.values()) else "running"

    async def lfs_patterns(self, repo, base) -> list[str]:
        """Git LFSで管理する決まりになっているファイルの種類。"""
        try:
            data = await self.request("GET", f"/repos/{repo}/contents/.gitattributes", params={"ref": base})
        except GitHubError as e:
            if e.status == 404:
                return []
            raise
        lines = base64.b64decode(data.get("content") or "").decode(errors="replace").splitlines()
        return [x.split()[0] for x in lines if "filter=lfs" in x.split() and not x.startswith("#")]

    async def lfs_upload(self, repo, data: bytes) -> str:
        """LFSの保管場所に送り、代わりにリポジトリへ置く目印を返す。"""
        oid = hashlib.sha256(data).hexdigest()
        auth = {"Authorization": "Basic " + base64.b64encode(f"x-access-token:{self.key(repo)}".encode()).decode()}
        kind = {"Accept": "application/vnd.git-lfs+json", "Content-Type": "application/vnd.git-lfs+json"}
        slow = aiohttp.ClientTimeout(total=600)
        try:
            async with self.session.post(f"{WEB}/{repo}.git/info/lfs/objects/batch", headers={**auth, **kind}, data=json.dumps(
                    {"operation": "upload", "transfers": ["basic"], "objects": [{"oid": oid, "size": len(data)}]})) as r:
                if r.status != 200:
                    raise GitHubError(r.status, "Git LFSに送れませんでした。容量の上限も確認してください。")
                found = (await r.json(content_type=None))["objects"][0]
            if "error" in found:
                raise GitHubError(422, f"Git LFS: {found['error'].get('message', '')}")
            actions = found.get("actions") or {}   # もう保管されていれば空
            if up := actions.get("upload"):
                async with self.session.put(up["href"], headers=up.get("header") or {}, data=data, timeout=slow) as r:
                    if r.status >= 300:
                        raise GitHubError(r.status, "Git LFSに送れませんでした。")
            if check := actions.get("verify"):
                async with self.session.post(check["href"], headers={**kind, **(check.get("header") or {})},
                                             data=json.dumps({"oid": oid, "size": len(data)})) as r:
                    if r.status >= 300:
                        raise GitHubError(r.status, "Git LFSで確認できませんでした。")
        except (aiohttp.ClientError, TimeoutError):
            raise GitHubError(0) from None
        return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(data)}\n"

    async def _commit(self, repo, base, files: dict[str, str | bytes], title) -> str:
        """ファイルを追加したコミットを作る。まだどのブランチにも入らない。"""
        root = f"/repos/{repo}/git"
        head = (await self.request("GET", f"{root}/ref/heads/{quote(base)}"))["object"]["sha"]
        tree = (await self.request("GET", f"{root}/commits/{head}"))["tree"]["sha"]
        lfs = await self.lfs_patterns(repo, base) if any(isinstance(c, bytes) for c in files.values()) else []
        entries = []
        for path, content in files.items():
            entry = {"path": path, "mode": "100644", "type": "blob"}
            if isinstance(content, bytes) and any(fnmatch(path, x) or fnmatch(path.rsplit("/", 1)[-1], x) for x in lfs):
                content = await self.lfs_upload(repo, content)
            if isinstance(content, bytes):
                blob = await self.request("POST", f"{root}/blobs", body={"content": base64.b64encode(content).decode(), "encoding": "base64"})
                entries.append({**entry, "sha": blob["sha"]})
            else:
                entries.append({**entry, "content": content})
        new = await self.request("POST", f"{root}/trees", body={"base_tree": tree, "tree": entries})
        commit = await self.request("POST", f"{root}/commits", body={"message": title, "tree": new["sha"], "parents": [head]})
        return commit["sha"]

    async def propose_files(self, repo, base, branch, files, title, body):
        """ファイルを追加するPRを作る（mainには直接書き込まない）。"""
        root, sha = f"/repos/{repo}/git", await self._commit(repo, base, files, title)
        try:
            await self.request("POST", f"{root}/refs", body={"ref": f"refs/heads/{branch}", "sha": sha})
        except GitHubError as e:
            if e.status != 422:
                raise
            await self.request("PATCH", f"{root}/refs/heads/{branch}", body={"sha": sha, "force": True})
        owner = repo.split("/")[0]
        opened = await self.request("GET", f"/repos/{repo}/pulls", params={"state": "open", "head": f"{owner}:{branch}"})
        if opened:
            return await self.request("PATCH", f"/repos/{repo}/pulls/{opened[0]['number']}", body={"title": title, "body": body})
        return await self.request("POST", f"/repos/{repo}/pulls", body={
            "title": title, "body": body, "head": branch, "base": base})
