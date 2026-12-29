"""Discordから変えられる設定。企画の設定 → 共通の設定 → .env の順に探す。"""
import re
from dataclasses import dataclass

COMMON = 0  # 共通の設定を表す番号（企画はカテゴリIDを使う）
MODELS = {"claude-haiku-5-5": "Haiku 5.5（とても安い）", "claude-sonnet-5-6": "Sonnet 5.6（標準）",
          "claude-opus-5-6": "Opus 5.6（高性能・高め）", "claude-fable-5-2": "Fable 5.2（最上位・とても高い）"}

# リポジトリの最初の形。(表示, GitHubの.gitignoreのひな形, 素材を置くフォルダ)
KINDS = {"none": ("決めない", None, None), "unity": ("Unity", "Unity", "Assets/Art"), "godot": ("Godot", "Godot", "assets"),
         "web": ("Web・Node.js", "Node", "public/assets"), "python": ("Python", "Python", "assets")}
VISIBILITY = {"private": "非公開", "public": "公開（誰でも見られる）"}
LFS = {"off": "使わない", "on": "使う（大きな素材が多い場合）"}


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
    "model_light": Spec("ふだんのモデル", "相談、要約、Issueの下書き、進み具合のまとめ", choices=MODELS),
    "model_deep": Spec("じっくり考えるモデル", "「もっと深く考える」とPRの説明", choices=MODELS),
    "model_plan": Spec("企画を読み込むモデル", "引き継いだ文書を読んで、企画書や決定事項にまとめるとき", choices=MODELS, default="claude-opus-5-6"),
    "web": Spec("Web検索", "相談のときに、ClaudeがWebを調べてよいか", default="on", choices={"on": "使う", "off": "使わない"}),
    "wip": Spec("同時に担当できる件数", "1人が同時に持てるIssueの数", number=(1, 20), default="2"),
    "stale_days": Spec("動きがないとみなす日数", "担当者に「続けますか？」と聞くまでの日数", number=(1, 60), default="3"),
    "digest_hour": Spec("1日のまとめの時刻", "コミットのまとめを出す時刻（日本時間、0〜23時）", number=(0, 23), default="21"),
    "release_view": Spec("公開予定の見せ方", "#進捗 の一覧に、公開予定をどこまで出すか", default="all",
                         choices={"all": "まとめて", "next": "最も近いものだけ"}),
    "repo_visibility": Spec("新しいリポジトリの公開範囲", "/project new で選ばなかったときの初期値", default="private", choices=VISIBILITY,
                            admin=True, common_only=True),
    "repo_kind": Spec("新しいリポジトリの種類", "不要なファイルの除外と、素材のフォルダが決まる", default="none",
                      choices={k: v[0] for k, v in KINDS.items()}, admin=True, common_only=True),
    "repo_lfs": Spec("新しいリポジトリのGit LFS", "絵・音・3Dを専用の保管場所に置く。全員の手元にGit LFSが必要", default="off", choices=LFS,
                     admin=True, common_only=True),
    "quiet_from": Spec("静かな時間の始まり", "この時刻から、ボットの通知を鳴らさない（日本時間）。終わりと同じ数字にすると使わない", number=(0, 23), default="0"),
    "quiet_to": Spec("静かな時間の終わり", "この時刻に、夜の間の連絡をまとめて知らせる", number=(0, 23), default="7"),
    "idea_likes": Spec("アイデアを企画に進める反応の数", "#アイデア箱 で、投稿した人以外の何人が反応したら声をかけるか", number=(1, 50), default="3", common_only=True),
    "backup_hour": Spec("自動バックアップの時刻", "毎日この時刻を過ぎたら保存する（日本時間）", number=(0, 23), default="4", admin=True, common_only=True),
    "suggest": Spec("ボットからの議題の提案", "止まった作業や近い公開予定があり、会議の予定がないときに声をかけるか", default="on", choices={"on": "する", "off": "しない"}),
    "asset_root": Spec("素材を置くフォルダ", "リポジトリの中の場所。例: Assets/Art", default="assets"),
    "wait_minutes": Spec("返事を待つ時間（分）", "Claudeの質問に返事がないとき、締め切るまでの時間", number=(1, 1440)),
    "join": Spec("メンバーになる方法", "共通のチャンネルが見える「メンバー」のロールの付け方", default="approve", common_only=True,
                 choices={"approve": "管理者が承認する（厳しめ）", "button": "ボタンを押せばすぐ参加（ゆるめ）"}),
    "turn_limit": Spec("1回の上限（ドル）", "1回の呼びかけで使う費用の目安の上限", number=(0.05, 100), admin=True),
    "monthly_limit": Spec("企画の月の上限（ドル）", "1つの企画が1か月に使える費用", number=(0, 10000), admin=True),
    "total_limit": Spec("全体の月の上限（ドル）", "すべての企画を合わせて1か月に使える費用", number=(0, 10000),
                        admin=True, common_only=True),
}
WHOLE = {"wip", "stale_days", "digest_hour", "wait_minutes", "quiet_from", "quiet_to", "idea_likes", "backup_hour"}


def clean(key: str, value: str) -> str:
    """入力を確かめて保存する形にする。だめなら ValueError。"""
    spec, value = SPECS[key], value.strip()
    if spec.choices:
        if value not in spec.choices:
            raise ValueError("選べない値です。")
        return value
    if not spec.number:
        value = value.strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_-][\w.\- ]*(/[A-Za-z0-9_-][\w.\- ]*)*", value) or len(value) > 100:
            raise ValueError("フォルダの場所を、半角で書いてください（例: Assets/Art）。")
        return value
    low, high = spec.number
    try:
        n = float(value)
    except ValueError:
        raise ValueError("数字で入力してください。") from None
    if not low <= n <= high:
        raise ValueError(f"{low:g}〜{high:g} の範囲で入力してください。")
    return str(int(n)) if key in WHOLE else f"{n:g}"


class Settings:
    def __init__(self, store, cfg):
        self.store = store
        self.base = {"model_light": cfg.model_light, "model_deep": cfg.model_deep, "wait_minutes": str(cfg.wait_minutes),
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
