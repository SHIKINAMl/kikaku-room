"""設定。すべて .env から読み込む。"""
import os
from dataclasses import dataclass
from pathlib import Path


def _number(name: str, default, kind):
    value = os.environ.get(name, "").strip()
    try:
        return kind(value) if value else default
    except ValueError:
        raise SystemExit(f"設定 {name} は数字で書いてください（今の値: {value}）。") from None


@dataclass(frozen=True)
class Config:
    discord_token: str
    guild_id: int | None   # 空なら、参加しているサーバーを自動で使う
    data_dir: Path
    model_plan: str
    model_work: str
    monthly_limit: float   # 企画ごとの月の上限（ドル）
    total_limit: float     # 全企画を合わせた月の上限（ドル）
    turn_limit: float      # 1回の依頼の上限（ドル）
    wait_minutes: int      # 許可・質問の返事を待つ時間


def load() -> Config:
    missing = [n for n in ("DISCORD_TOKEN", "ANTHROPIC_API_KEY") if not os.environ.get(n, "").strip()]
    if missing:
        raise SystemExit(f".env の {' と '.join(missing)} が空です。README の「準備」を見て設定してください。")
    config = Config(
        discord_token=os.environ["DISCORD_TOKEN"].strip(),
        guild_id=_number("GUILD_ID", None, int),
        data_dir=Path(os.environ.get("DATA_DIR", "/data")),
        model_plan=os.environ.get("MODEL_PLAN") or "claude-haiku-5-5",
        model_work=os.environ.get("MODEL_WORK") or "claude-sonnet-5-6",
        monthly_limit=_number("MONTHLY_LIMIT_USD", 10.0, float),
        total_limit=_number("TOTAL_LIMIT_USD", 30.0, float),
        turn_limit=_number("TURN_LIMIT_USD", 2.0, float),
        wait_minutes=_number("WAIT_MINUTES", 60, int),
    )
    # Claudeが実行するコマンドに、Discordのトークンを引き継がせない
    os.environ.pop("DISCORD_TOKEN", None)
    return config
