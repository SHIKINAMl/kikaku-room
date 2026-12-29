"""企画・役割・Issue・費用などの記録（SQLite）。"""
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

# AUTOINCREMENT は、消した番号を使い回さないため。古いボタンが別のものを指さないようにする
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  category_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  roles_ch INTEGER, plan_ch INTEGER, docs_ch INTEGER, bug_ch INTEGER, talk_ch INTEGER, asset_ch INTEGER, progress_ch INTEGER,
  lead_role INTEGER, member_role INTEGER, viewer_role INTEGER,
  lead_id INTEGER, deputy_id INTEGER, sheet TEXT DEFAULT '', contact TEXT DEFAULT '', no_reply TEXT DEFAULT '',
  roles_msg INTEGER, confirmed INTEGER DEFAULT 0,
  repo TEXT, base TEXT, public INTEGER DEFAULT 0, push_docs INTEGER DEFAULT 0, polled_at INTEGER,
  board_msg INTEGER, board_hash TEXT, digest_day TEXT, archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(channel_id INTEGER PRIMARY KEY, session_id TEXT, last_msg INTEGER);
CREATE TABLE IF NOT EXISTS topics(thread_id INTEGER PRIMARY KEY, category_id INTEGER, kind TEXT, author_id INTEGER);
CREATE TABLE IF NOT EXISTS members(
  category_id INTEGER, user_id INTEGER, name TEXT, want TEXT DEFAULT '', can TEXT DEFAULT '', hours TEXT DEFAULT '',
  avoid TEXT DEFAULT '', agreed INTEGER DEFAULT 0, PRIMARY KEY(category_id, user_id));
CREATE TABLE IF NOT EXISTS accounts(user_id INTEGER PRIMARY KEY, login TEXT UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS issues(
  category_id INTEGER, number INTEGER, title TEXT, url TEXT, state TEXT DEFAULT 'open', status TEXT DEFAULT '募集中',
  thread_id INTEGER, reporter_id INTEGER, assignee_id INTEGER, assignee_login TEXT, checker_id INTEGER,
  areas TEXT DEFAULT '', release TEXT, active_at INTEGER, nudged_at INTEGER, PRIMARY KEY(category_id, number));
CREATE TABLE IF NOT EXISTS bugs(category_id INTEGER, number INTEGER, PRIMARY KEY(category_id, number));
CREATE TABLE IF NOT EXISTS releases(
  category_id INTEGER, name TEXT, day TEXT, number INTEGER, done INTEGER DEFAULT 0, PRIMARY KEY(category_id, name));
CREATE TABLE IF NOT EXISTS prs(
  category_id INTEGER, number INTEGER, title TEXT, url TEXT, state TEXT, issue INTEGER, author TEXT, branch TEXT,
  head TEXT, ci TEXT, PRIMARY KEY(category_id, number));
CREATE TABLE IF NOT EXISTS branches(
  category_id INTEGER, name TEXT, sha TEXT, base_sha TEXT, author TEXT, ahead INTEGER, behind INTEGER, files TEXT,
  commit_at INTEGER, PRIMARY KEY(category_id, name));
CREATE TABLE IF NOT EXISTS commits(category_id INTEGER, sha TEXT, author TEXT, title TEXT, at INTEGER, PRIMARY KEY(category_id, sha));
CREATE TABLE IF NOT EXISTS notices(category_id INTEGER, key TEXT, PRIMARY KEY(category_id, key));
CREATE TABLE IF NOT EXISTS uses(category_id INTEGER, path TEXT, user_id INTEGER, name TEXT, at INTEGER, PRIMARY KEY(category_id, path));
CREATE TABLE IF NOT EXISTS assets(
  thread_id INTEGER PRIMARY KEY, category_id INTEGER, title TEXT, kind TEXT, name TEXT, origin TEXT, author TEXT, license TEXT,
  url TEXT, status TEXT DEFAULT '制作中', version_id INTEGER, pr INTEGER, paths TEXT);
CREATE TABLE IF NOT EXISTS asset_versions(
  id INTEGER PRIMARY KEY, category_id INTEGER, thread_id INTEGER, no INTEGER, message_id INTEGER UNIQUE, user_id INTEGER, link TEXT);
CREATE TABLE IF NOT EXISTS places(category_id INTEGER, key TEXT, channel_id INTEGER, panel_msg INTEGER, PRIMARY KEY(category_id, key));
CREATE TABLE IF NOT EXISTS rooms(
  thread_id INTEGER PRIMARY KEY, category_id INTEGER, kind TEXT, title TEXT, at INTEGER, status TEXT DEFAULT 'open', host_id INTEGER,
  card_id INTEGER, head_id INTEGER, stage INTEGER DEFAULT 0, link TEXT DEFAULT '', transcript TEXT DEFAULT '', made_at INTEGER);
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER, thread_id INTEGER, kind TEXT, text TEXT, user_id INTEGER, name TEXT DEFAULT '',
  due TEXT, done INTEGER DEFAULT 0, message_id INTEGER, UNIQUE(message_id, kind));
CREATE TABLE IF NOT EXISTS rsvps(thread_id INTEGER, user_id INTEGER, answer TEXT, PRIMARY KEY(thread_id, user_id));
CREATE TABLE IF NOT EXISTS regular(category_id INTEGER PRIMARY KEY, title TEXT, next_at INTEGER, weeks INTEGER);
CREATE TABLE IF NOT EXISTS polls(
  id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER, channel_id INTEGER, message_id INTEGER, kind TEXT, question TEXT, options TEXT,
  author_id INTEGER, closes_at INTEGER, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS votes(poll_id INTEGER, user_id INTEGER, picks TEXT, PRIMARY KEY(poll_id, user_id));
CREATE TABLE IF NOT EXISTS ideas(message_id INTEGER PRIMARY KEY, thread_id INTEGER, user_id INTEGER, text TEXT, offered INTEGER DEFAULT 0, category_id INTEGER);
CREATE TABLE IF NOT EXISTS likes(message_id INTEGER, user_id INTEGER, PRIMARY KEY(message_id, user_id));
CREATE TABLE IF NOT EXISTS shelf(message_id INTEGER PRIMARY KEY, text TEXT, tags TEXT, user_id INTEGER);
CREATE TABLE IF NOT EXISTS ads(message_id INTEGER PRIMARY KEY, thread_id INTEGER, user_id INTEGER, text TEXT, until TEXT, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS deadlines(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, day TEXT, note TEXT, user_id INTEGER, told INTEGER DEFAULT 99);
CREATE TABLE IF NOT EXISTS away(user_id INTEGER PRIMARY KEY, name TEXT, until TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS night(category_id INTEGER, user_id INTEGER, url TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS recs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER, thread_id INTEGER, voice_id INTEGER, message_id INTEGER, status TEXT DEFAULT 'consent', people TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS sticks(thread_id INTEGER PRIMARY KEY, category_id INTEGER, message_id INTEGER, sig TEXT);
CREATE TABLE IF NOT EXISTS cards(message_id INTEGER PRIMARY KEY, category_id INTEGER, kind TEXT, number INTEGER, channel_id INTEGER);
CREATE TABLE IF NOT EXISTS joins(user_id INTEGER PRIMARY KEY, name TEXT, status TEXT DEFAULT '承認待ち', note TEXT DEFAULT '', msg_id INTEGER);
CREATE TABLE IF NOT EXISTS docs(
  category_id INTEGER, path TEXT, hash TEXT, head_msg INTEGER, thread_id INTEGER,
  msg_ids TEXT, PRIMARY KEY(category_id, path));
CREATE TABLE IF NOT EXISTS settings(scope INTEGER, key TEXT, value TEXT, PRIMARY KEY(scope, key));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS usage(month TEXT, category_id INTEGER, usd REAL);
"""


def now() -> int:
    return int(time.time())


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def run(self, sql, *args):
        return self.db.execute(sql, args)

    # 企画
    def project(self, category_id):
        return self.one("SELECT * FROM projects WHERE category_id=?", category_id)

    def projects(self):
        return self.all("SELECT * FROM projects ORDER BY archived, name")

    def update(self, table: str, where: dict, **values) -> None:
        """列名はプログラムの中で決めたものだけを渡すこと。"""
        if values:
            self.run(f"UPDATE {table} SET {', '.join(f'{k}=?' for k in values)} WHERE {' AND '.join(f'{k}=?' for k in where)}",
                     *values.values(), *where.values())

    def set_project(self, category_id, **values):
        self.update("projects", {"category_id": category_id}, **values)

    def issue(self, category_id, number):
        return self.one("SELECT * FROM issues WHERE category_id=? AND number=?", category_id, number)

    def set_issue(self, category_id, number, **values):
        self.update("issues", {"category_id": category_id, "number": number}, **values)

    def once(self, category_id, key: str) -> bool:
        """同じお知らせを2回出さないための印。初めてなら True。"""
        return self.run("INSERT OR IGNORE INTO notices VALUES(?,?)", category_id, key).rowcount == 1

    def user_of(self, login: str | None) -> int | None:
        row = self.one("SELECT user_id FROM accounts WHERE login=?", login or "")
        return row["user_id"] if row else None

    def login_of(self, user_id: int | None) -> str | None:
        row = self.one("SELECT login FROM accounts WHERE user_id=?", user_id or 0)
        return row["login"] if row else None

    def meta(self, key, value=None):
        """管理用チャンネルのIDなど。値を渡すと保存する。"""
        if value is not None:
            self.run("REPLACE INTO meta VALUES(?,?)", key, str(value))
        row = self.one("SELECT value FROM meta WHERE key=?", key)
        return row["value"] if row else None

    def place(self, category_id, key: str) -> int:
        """あとから増えたチャンネルのID。企画なしは category_id=0。"""
        row = self.one("SELECT channel_id FROM places WHERE category_id=? AND key=?", category_id, key)
        return row["channel_id"] or 0 if row else 0

    def set_place(self, category_id, key: str, channel_id: int) -> None:
        self.run("REPLACE INTO places(category_id, key, channel_id) VALUES(?,?,?)", category_id, key, channel_id)

    def insert(self, table: str, **values) -> int | None:
        """追加した行の番号。もうあれば None。列名はプログラムの中で決めたものだけを渡すこと。"""
        made = self.run(f"INSERT OR IGNORE INTO {table}({', '.join(values)}) VALUES({', '.join('?' * len(values))})", *values.values())
        return made.lastrowid if made.rowcount == 1 else None

    # 費用
    @staticmethod
    def month():
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def add_usage(self, category_id, usd):
        self.run("INSERT INTO usage VALUES(?,?,?)", self.month(), category_id, usd)

    def used(self, category_id) -> float:
        return self.one("SELECT COALESCE(SUM(usd),0) AS s FROM usage WHERE month=? AND category_id=?",
                        self.month(), category_id)["s"]

    def used_total(self) -> float:
        return self.one("SELECT COALESCE(SUM(usd),0) AS s FROM usage WHERE month=?", self.month())["s"]
