"""起動前の設定チェック。料金はかからない。  python -m app.check"""
import asyncio

import aiohttp

from . import config
from .bot import NAME, invite_url

DISCORD = "https://discord.com/api/v10"
CLAUDE = "https://api.anthropic.com/v1/models/"
INTENTS = {"Message Content Intent": 1 << 18 | 1 << 19, "Server Members Intent": 1 << 14 | 1 << 15}


async def get(session, url, headers):
    async with session.get(url, headers=headers) as r:
        return r.status, await r.json(content_type=None)


async def check(cfg, api_key: str, session) -> list[tuple[bool, str]]:
    results = []
    auth = {"Authorization": f"Bot {cfg.discord_token}"}
    status, app = await get(session, f"{DISCORD}/applications/@me", auth)
    if status != 200:
        results.append((False, f"Discordのトークンが使えません（{status}）。DISCORD_TOKEN を確認してください。"))
    else:
        results.append((True, f"Discordのボット: {app['name']}"))
        for name, bits in INTENTS.items():
            on = bool(app.get("flags", 0) & bits)
            results.append((on, name if on else f"Bot ページで {name} をオンにしてください。"))
        _, guilds = await get(session, f"{DISCORD}/users/@me/guilds", auth)
        names = {int(g["id"]): g["name"] for g in guilds}
        if not names:
            results.append((True, f"まだサーバーに参加していません。このURLから招待してください:\n   {invite_url(int(app['id']))}"))
        elif cfg.guild_id and cfg.guild_id not in names:
            results.append((False, "GUILD_ID のサーバーにボットが参加していません。"))
        elif not cfg.guild_id and len(names) > 1:
            results.append((False, "複数のサーバーに参加しています。使うサーバーを GUILD_ID に書いてください:\n   "
                            + "\n   ".join(f"{i}  {n}" for i, n in names.items())))
        else:
            results.append((True, f"使うサーバー: {names[cfg.guild_id] if cfg.guild_id else next(iter(names.values()))}"))
    if cfg.github_token:
        status, me = await get(session, "https://api.github.com/user", {"Authorization": f"Bearer {cfg.github_token}", "User-Agent": "kikaku-room"})
        results.append((status == 200, f"GitHubの鍵: {me['login']}" if status == 200 else f"GitHubの鍵が使えません（{status}）。GITHUB_TOKEN を確認してください。"))
        if status == 200 and cfg.github_org:
            status, _ = await get(session, f"https://api.github.com/orgs/{cfg.github_org}", {"Authorization": f"Bearer {cfg.github_token}", "User-Agent": "kikaku-room"})
            results.append((status == 200, f"リポジトリを作る場所: {cfg.github_org}" if status == 200 else f"Organization「{cfg.github_org}」が見つかりません。GITHUB_ORG を確認してください。"))
    elif not cfg.github_personal:
        results.append((True, "GitHubの鍵: なし（企画と役割分担だけ使えます）"))
    if cfg.github_personal:
        status, me = await get(session, "https://api.github.com/user", {"Authorization": f"Bearer {cfg.github_personal}", "User-Agent": "kikaku-room"})
        results.append((status == 200, f"個人のリポジトリ用の鍵: {me['login']}" if status == 200 else f"個人のリポジトリ用の鍵が使えません（{status}）。`room config` で貼り直してください。"))
    if not api_key:
        results.append((True, "ClaudeのAPIキー: なし（Claude以外の機能だけで動きます）"))
        return results
    for model in dict.fromkeys((cfg.model_light, cfg.model_deep)):
        status, _ = await get(session, CLAUDE + model, {"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        problem = {401: "APIキーが使えません。ANTHROPIC_API_KEY を確認してください。",
                   404: f"モデル {model} が見つかりません。"}.get(status, f"Claude APIのエラー（{status}）。")
        results.append((status == 200, f"Claudeのモデル: {model}" if status == 200 else problem))
        if status == 401:
            break
    return results


async def run() -> bool:
    import os
    cfg = config.load()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            results = await check(cfg, os.environ.get("ANTHROPIC_API_KEY", "").strip(), session)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        print("❌ インターネットに接続できませんでした。")
        return False
    print(f"{NAME} 設定チェック")
    for ok, text in results:
        print("✅" if ok else "❌", text)
    good = all(ok for ok, _ in results)
    print("\n準備ができました。" if good else "\n❌ を直してから、もう一度実行してください。")
    return good


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(run()) else 1)
