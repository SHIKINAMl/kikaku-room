"""Discordから変えられる設定。企画の設定 → 共通の設定 → .env の順に探す。"""
import re
from dataclasses import dataclass

COMMON = 0  # 共通の設定を表す番号（企画はカテゴリIDを使う）
MODELS = {"claude-haiku-5-5": "Haiku 5.5（とても安い）", "claude-sonnet-5-6": "Sonnet 5.6（標準）",
          "claude-opus-5-6": "Opus 5.6（高性能・高め）"}
MODES = {"default": "確認しながら進める", "acceptEdits": "ファイル編集は自動で許可", "plan": "計画だけ立てる"}


@dataclass(frozen=True)
class Spec:
    label: str
    help: str
    choices: dict[str, str] | None = None
    number: tuple[float, float] | None = None  # 最小・最大
    default: str = ""
    admin: bool = False        # 企画の中でも、変えられるのは管理者だけ
    common_only: bool = False


SPECS = {
    "model_plan": Spec("#企画 のモデル", "相談や文書の更新に使うモデル", choices=MODELS),
    "model_work": Spec("#作業 のモデル", "実装などの作業に使うモデル", choices=MODELS),
    "effort": Spec("#作業 の考える深さ", "深いほど丁寧だが、費用と時間が増える", default="auto",
                   choices={"auto": "おまかせ", "low": "浅い", "medium": "普通", "high": "深い"}),
    "mode": Spec("最初の進め方", "新しいスレッドの進め方。あとから /mode で変えられる", default="default", choices=MODES),
    "web": Spec("Web検索", "ClaudeがWebを調べてよいか", default="on", choices={"on": "使う", "off": "使わない"}),
    "wait_minutes": Spec("返事を待つ時間（分）", "許可や質問の返事がないとき、中断するまでの時間", number=(1, 1440)),
    "turn_limit": Spec("1回の上限（ドル）", "1つの依頼で使う費用の目安の上限", number=(0.05, 100), admin=True),
    "monthly_limit": Spec("企画の月の上限（ドル）", "1つの企画が1か月に使える費用", number=(0, 10000), admin=True),
    "total_limit": Spec("全体の月の上限（ドル）", "すべての企画を合わせて1か月に使える費用", number=(0, 10000),
                        admin=True, common_only=True),
    "commands": Spec("確認なしで使えるコマンド", "1行に1つ（例: npm test）。信頼できるものだけにする", admin=True),
}

# これらは何でも実行できてしまうので、確認なしにはしない
NEVER = {"rm", "sudo", "su", "eval", "exec", "xargs", "env", "find", "ssh", "docker", "curl", "wget", "npx"}
SHELLS = {"bash", "sh", "zsh", "python", "python3", "node", "perl", "ruby", "php", "deno", "bun"}


def clean(key: str, value: str) -> str:
    """入力を確かめて保存する形にする。だめなら ValueError。"""
    spec, value = SPECS[key], value.strip()
    if spec.choices:
        if value not in spec.choices:
            raise ValueError("選べない値です。")
        return value
    if spec.number:
        low, high = spec.number
        try:
            n = float(value)
        except ValueError:
            raise ValueError("数字で入力してください。") from None
        if not low <= n <= high:
            raise ValueError(f"{low:g}〜{high:g} の範囲で入力してください。")
        return f"{n:g}" if key != "wait_minutes" else str(int(n))
    lines = [" ".join(line.split()) for line in value.splitlines() if line.strip()]
    for line in lines:
        words = line.split()
        if not re.fullmatch(r"[\w./:@= -]+", line):
            raise ValueError(f"「{line}」に使えない記号があります。")
        name = words[0].rsplit("/", 1)[-1]
        if name in NEVER or name in SHELLS and (len(words) < 2 or words[1].startswith("-") and words[1:2] != ["-m"]
                                                or words[1:] == ["-m"]):
            raise ValueError(f"「{line}」は何でも実行できてしまうので、確認なしにはできません。")
    return "\n".join(dict.fromkeys(lines))


class Settings:
    def __init__(self, store, cfg):
        self.store = store
        self.base = {"model_plan": cfg.model_plan, "model_work": cfg.model_work, "wait_minutes": str(cfg.wait_minutes),
                     "turn_limit": f"{cfg.turn_limit:g}", "monthly_limit": f"{cfg.monthly_limit:g}",
                     "total_limit": f"{cfg.total_limit:g}"}

    def own(self, scope: int, key: str) -> str | None:
        row = self.store.one("SELECT value FROM settings WHERE scope=? AND key=?", scope, key)
        return row["value"] if row else None

    def get(self, scope: int, key: str) -> str:
        for s in dict.fromkeys((scope, COMMON)):
            if (value := self.own(s, key)) is not None:
                return value
        return self.base.get(key, SPECS[key].default if key in SPECS else "")

    def number(self, scope, key) -> float:
        return float(self.get(scope, key))

    def set(self, scope: int, key: str, value: str | None) -> None:
        """None なら、共通の設定（共通では .env）に戻す。"""
        if value is None:
            self.store.run("DELETE FROM settings WHERE scope=? AND key=?", scope, key)
        else:
            self.store.run("REPLACE INTO settings VALUES(?,?,?)", scope, key, value)

    def show(self, scope: int, key: str) -> str:
        value, spec = self.get(scope, key), SPECS[key]
        return (spec.choices or {}).get(value, value).replace("\n", "、") or "なし"

    def keys(self, scope: int) -> list[str]:
        return [k for k, s in SPECS.items() if scope == COMMON or not s.common_only]
