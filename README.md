# 企画ルーム（kikaku-room）

**Discordに集まって企画を練り、そのままClaudeと開発まで進めるためのボット**です。企画ごとに専用の部屋ができます。
自分のDiscordボットとClaudeのAPIキーを用意すれば、誰でも自分のサーバーに導入できます。

部屋はDiscordのカテゴリ1つ分で、許可・質問・変更点の確認をDiscordのボタンで行えます。

| チャンネル | 使い方 |
|---|---|
| #企画 | 人同士の相談。ボットを@で呼ぶとClaudeが会話を読んで参加する |
| #作業 | 1つの投稿が1つのスレッドになり、Claudeが作業する（開発ロールの人だけ） |
| #資料 | 企画書・決定事項・Claudeのメモ。閲覧専用で、自動で更新される |
| #出力 | 完成物と変更のまとめ。閲覧専用 |

| コマンド | 内容 |
|---|---|
| `/project new` | 企画を作る（「チャンネルの管理」権限が必要） |
| `/project list`・`archive` | 一覧と今月の費用・保管 |
| `/invite` | メンバーを追加。`dev` を True にすると作業の依頼と許可もできる |
| `/decide` | 決定事項に記録する |
| `/mode` | 進め方の変更（確認しながら／編集は自動／計画だけ） |
| `/undo` | このスレッドの直前の変更を戻す |

作業中にスレッドへ書いた指示には ⏳ が付き、今の作業のあとに続けて対応します。すぐ止めたいときは「停止」を押します。

## 準備

必要なもの: 付けっぱなしにできるPC、Discordのサーバー（管理権限）、ClaudeのAPIキー

> **トークンとAPIキーは、パスワードと同じです。** 自分のPCの `.env` にだけ書き、GitHubやDiscordには貼らないでください（`.env` はGitの対象外です）。

1. **[Docker Desktop](https://www.docker.com/products/docker-desktop/) を入れる**
2. **Discordのボットを作る**
   1. [Developer Portal](https://discord.com/developers/applications) で New Application を押し、名前を付ける
   2. Installation ページで Install Link を **None** にする
   3. Bot ページで **Public Bot をオフ**、**Message Content Intent をオン**にする
   4. 同じページで Reset Token を押し、トークンを控える
3. **ClaudeのAPIキーを作る**
   [Claude Console](https://platform.claude.com) でクレジットを購入し、APIキーを発行する。使った分だけかかり、ProやMaxなどの月額プランとは別の支払いです。Console側でも利用上限を設定してください。

## 導入

1. このページの Code → Download ZIP で保存して展開する（または `git clone`）
2. `.env.example` をコピーして `.env` という名前にし、`DISCORD_TOKEN` と `ANTHROPIC_API_KEY` を書く
3. 展開したフォルダでターミナル（WindowsはPowerShell）を開き、設定を確認する

   ```
   docker compose build
   docker compose run --rm bot python -m app.check
   ```

4. 表示された招待URLを開き、自分のサーバーにボットを入れる
5. 起動する

   ```
   docker compose up -d
   ```

Discordで `/project new` を実行すると、最初の企画ができます。うまく動かないときは `docker compose logs` を見てください。

付けっぱなしにするPCでは、スリープを切り、Docker Desktopの「Start Docker Desktop when you sign in」をオンにします。

**更新するとき:** 新しいファイルに置き換えて（または `git pull`）、`docker compose up -d --build` を実行します。企画のデータは残ります。

## 別のPCへ移す

このリポジトリにあるのはボットのプログラムだけです。企画のファイルと会話の記録は、次の方法で運びます。

**元のPC**（同じトークンのボットを2台で同時に動かさないよう、必ず先に止める）

```
docker compose down
docker run --rm -u root -v kikaku-room-data:/data -v "${PWD}:/backup" kikaku-room tar czf /backup/data.tgz -C /data .
```

**新しいPC**（Docker Desktop と `.env` の用意まで済ませ、`data.tgz` を同じフォルダに置く）

```
docker compose build
docker compose create
docker run --rm -u root -v kikaku-room-data:/data -v "${PWD}:/backup" kikaku-room tar xzf /backup/data.tgz -C /data
docker compose up -d
```

Windowsでは PowerShell で実行してください。`data.tgz` には会話や企画の中身が入っているので、公開の場所に置かないでください。元のPCのコマンドは、普段のバックアップにも使えます。

## 安全のために

- Claudeはコンテナの中だけで動き、PC本体のファイルには触れません。ただしネットワークには接続できます。
- コンテナの中のコマンドからは、APIキーや他の企画のファイルが読める場合があります。許可ボタンを押す前に中身を確認し、開発ロールは信頼できる人だけに渡してください。
- 会話と添付ファイルはClaudeのAPIに送られます。メンバーに伝えておいてください。
- 費用の上限は `.env` で変えられます。1回の上限は目安で、少し超えることがあります。

## テスト

```
pip install -r requirements.txt
python -m unittest tests.test_discord tests.test_agent tests.test_setup
```

不具合や提案は Issues へどうぞ。ログを貼るときは、トークンや会話の内容が入っていないか確認してください。

## ライセンス

[MIT License](LICENSE)

Claudeを利用した非公式のプロジェクトです。AnthropicおよびDiscordとは提携していません。
