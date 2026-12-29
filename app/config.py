"""設定。すべて .env から読み込む。"""
import os
import re
from dataclasses import dataclass
from pathlib import Path


def _number(name: str, default, kind):
    value = os.environ.get(name, "").strip()
    try:
        return kind(value) if value else default
    except ValueError:
        raise SystemExit(f"設定 {name} は数字で書いてください（今の値: {value}）。") from None


def _url(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value and not value.startswith("https://"):
        raise SystemExit(f"設定 {name} は https:// から始まるURLで書いてください。")
    return value


@dataclass(frozen=True)
class Config:
    discord_token: str
    data_dir: Path
    guild_id: int | None = None      # 空なら、参加しているサーバーを自動で使う
    github_token: str = ""           # 空なら、GitHub連携なしで動く
    github_org: str = ""             # 書いてあれば、このOrganizationにだけリポジトリを作れる
    model_light: str = "claude-haiku-5-5"
    model_deep: str = "claude-sonnet-5-6"
    total_limit: float = 30.0        # 全企画を合わせた月の上限（ドル）
    monthly_limit: float = 10.0      # 企画ごとの月の上限（ドル）
    turn_limit: float = 0.5          # 1回の上限（ドル）
    wait_minutes: int = 60           # 質問の返事を待つ時間
    backup_dir: Path | None = None   # 自動バックアップの保存先。なければ保存しない
    heartbeat_url: str = ""          # 止まったことを外から知らせるサービスのURL（任意）
    voice_dir: Path | None = None    # 録音と文字起こし。使わないなら None
    github_personal: str = ""        # Organizationの外（個人アカウントなど）のリポジトリ用の鍵
    ai: bool = True                  # APIキーがなければ False。Claude以外の機能だけで動く


def load() -> Config:
    if not os.environ.get("DISCORD_TOKEN", "").strip():
        raise SystemExit(".env の DISCORD_TOKEN が空です。README の「準備」を見て設定してください。")
    for name in ("DISCORD_TOKEN", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GITHUB_TOKEN_PERSONAL"):
        if not re.fullmatch(r"[!-~]*", os.environ.get(name, "").strip()):
            raise SystemExit(f".env の {name} に、見えない文字か全角の文字が混ざっています。`room config` で貼り直してください（右クリックか Ctrl+Shift+V）。")
    config = Config(
        discord_token=os.environ["DISCORD_TOKEN"].strip(),
        github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
        github_org=os.environ.get("GITHUB_ORG", "").strip().strip("/").removeprefix("https://github.com/"),
        github_personal=os.environ.get("GITHUB_TOKEN_PERSONAL", "").strip(),
        guild_id=_number("GUILD_ID", None, int),
        data_dir=Path(os.environ.get("DATA_DIR", "/data")),
        model_light=os.environ.get("MODEL_LIGHT") or Config.model_light,
        model_deep=os.environ.get("MODEL_DEEP") or Config.model_deep,
        total_limit=_number("TOTAL_LIMIT_USD", Config.total_limit, float),
        monthly_limit=_number("MONTHLY_LIMIT_USD", Config.monthly_limit, float),
        turn_limit=_number("TURN_LIMIT_USD", Config.turn_limit, float),
        wait_minutes=_number("WAIT_MINUTES", Config.wait_minutes, int),
        backup_dir=Path(os.environ["BACKUP_DIR"]) if os.environ.get("BACKUP_DIR", "").strip() else None,
        heartbeat_url=_url("HEARTBEAT_URL"),
        voice_dir=Path(os.environ.get("VOICE_DIR") or "/voice") if os.environ.get("VOICE", "").strip().lower() == "on" else None,
        ai=bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()),
    )
    # Claudeを動かすプログラムに、DiscordとGitHubの鍵を引き継がせない
    os.environ.pop("DISCORD_TOKEN", None)
    os.environ.pop("GITHUB_TOKEN", None)
    os.environ.pop("GITHUB_TOKEN_PERSONAL", None)
    os.environ.pop("HEARTBEAT_URL", None)
    return config
