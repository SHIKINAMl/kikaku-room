"""企画・スレッド・費用の記録（SQLite）。"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  category_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  plan_ch INTEGER, work_ch INTEGER, docs_ch INTEGER, out_ch INTEGER,
  member_role INTEGER, dev_role INTEGER,
  plan_session TEXT, plan_last_msg INTEGER, archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS threads(
  thread_id INTEGER PRIMARY KEY, category_id INTEGER NOT NULL,
  session_id TEXT, mode TEXT DEFAULT 'default', running INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS commits(
  id INTEGER PRIMARY KEY, thread_id INTEGER, sha TEXT, undone INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS docs(
  category_id INTEGER, path TEXT, hash TEXT, head_msg INTEGER, thread_id INTEGER,
  msg_ids TEXT, PRIMARY KEY(category_id, path));
CREATE TABLE IF NOT EXISTS settings(scope INTEGER, key TEXT, value TEXT, PRIMARY KEY(scope, key));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS usage(month TEXT, category_id INTEGER, usd REAL);
"""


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
        self.db.execute(sql, args)

    # 企画
    def project(self, category_id):
        return self.one("SELECT * FROM projects WHERE category_id=?", category_id)

    def projects(self):
        return self.all("SELECT * FROM projects ORDER BY archived, name")

    def meta(self, key, value=None):
        """管理用チャンネルのIDなど。値を渡すと保存する。"""
        if value is not None:
            self.run("REPLACE INTO meta VALUES(?,?)", key, str(value))
        row = self.one("SELECT value FROM meta WHERE key=?", key)
        return row["value"] if row else None

    # 費用
    @staticmethod
    def month():
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def add_usage(self, category_id, usd):
        self.run("INSERT INTO usage VALUES(?,?,?)", self.month(), category_id, usd)

    def used(self, category_id) -> float:
        row = self.one("SELECT COALESCE(SUM(usd),0) AS s FROM usage WHERE month=? AND category_id=?",
                       self.month(), category_id)
        return row["s"]

    def used_total(self) -> float:
        return self.one("SELECT COALESCE(SUM(usd),0) AS s FROM usage WHERE month=?", self.month())["s"]
