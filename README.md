# 企画ルーム（kikaku-room）

**Discordで企画を練り、GitHubでの開発の進み具合を共有するためのボット**です。開発は、メンバーそれぞれの手元で行います。
自分のDiscordボットとClaudeのAPIキーを用意すれば、誰でも自分のサーバーに導入できます。

```
Discordで話す → Issueになる → 手元で開発 → 結果が元の話し合いに返る
```

## できること

**1. 最初に役割を決める**

`/project new` で企画を作ると、#役割分担 から始まります。GitHubのリポジトリも一緒に作れます（`.env` の `GITHUB_ORG` にOrganizationの名前を書いた場合）。公開範囲、種類（Unityなど）、Git LFSを選べ、選ばないときの初期値は #設定 で決められます。あとからGitHubで名前や公開範囲を変えても、そのまま使えます。自己申告を集め、Claudeのたたき台をもとに話し合って決めます。確定すると、開発用のチャンネルが開きます。

| チャンネル | 使い方 |
|---|---|
| #役割分担 | 自己申告、分担、まとめ役の決定。あとから見直せる |
| #企画 | ふだんの相談。ボットを@で呼ぶとClaudeが参加する |
| #資料 | 企画書、決定事項、役割分担（閲覧専用。変更はClaudeに頼む） |
| #バグ報告 | 1件につき1つ。足りない情報はClaudeが質問する |
| #議論 | 新機能、仕様変更、公開の準備など。1つの話題につき1つ |
| #素材 | 絵、音、3Dの依頼と提出。素材1つにつき1つ |
| #進捗 | Issue、PR、ブランチの状況（自動） |

**2. 話し合いからIssueを作る**

スレッドの「Issueにする」を押すと、Claudeが下書きを作ります。人が確認してから登録します。似たIssueがあれば知らせます。

**3. 同じ作業や競合を防ぐ**

- 「自分がやる」で担当が決まり、ほかの人には「対応中」と出ます。同時に持てるのは2件までです（変更できます）。
- 触る場所や、変えているファイルがほかの人と重なると知らせます。
- 3日動きがないと「続けますか？」と聞き、返事がなければ募集中に戻します。
- 絵、音、Unityのシーンなど、同時に編集できないファイルは `/use` で「使用中」にします。

重なりが分かるのは、GitHubに送られた変更だけです。**1日1回は途中の状態を送る**ことをルールにしてください。

**4. 結果を返す**

PRがマージされると、変更点と確認方法が元のスレッドに届きます。報告した人が「直った」「まだ」を押し、「まだ」ならIssueが開き直されます。

**5. 公開予定を管理する**

仮公開、展示会、マスターアップなど、公開予定をいくつでも登録できます（20件まで）。#進捗 に、近い順で残り日数と残りのIssue数が出ます。「まとめて」出すか「最も近いものだけ」にするかは、`/settings` の「公開予定の見せ方」で選べます。

GitHubのマイルストーンとして保存され、GitHubの画面で直した内容も取り込みます。1つのIssueにひも付けられる予定は1つなので、最初に必要になる公開を選んでください。

軽量版を作るときは、コードを別に分けず、設定で機能を切り替える形がおすすめです。

**6. 素材を共有する**

絵、音、3Dの担当者は、**GitHubを使わず、Discordに投稿するだけ**で参加できます。

1. #素材 にスレッドを立てる。作ってほしいときは「依頼にする」で、大きさや期限を書いてIssueにする
2. ファイルを投稿して「提出する」を押す。直したものは第2版、第3版として並ぶ
3. 作った人とは別の人が「採用する」か「直してほしい」を押す
4. 採用すると、ボットが名前と置き場所をそろえてGitHubにPRを出す。開発の人がマージすると取り込み完了

- **使える形式:** 絵（PNG、JPGなど）、音（WAV、MP3、OGGなど）、3D（FBX、OBJ、GLB、VRMなど）。3Dとテクスチャは、まとめて投稿するかzipにします。1ファイル50MBまでです（Discordで送れる大きさは、サーバーによってそれより小さくなります）。
- **元データや大きいファイル:** PSD、BLENDなどはGoogle Driveなどに置き、リンクを貼ります。リンクで提出した素材は、開発の人が手で取り込みます。
- **利用条件:** 採用するときに、出どころ（自作・外部・AI生成）、作者、利用条件を必ず書きます。#資料 の「素材一覧」に、クレジットの候補と一緒にまとまります。
- **公開の前に:** `/asset check` で、利用条件の書き忘れや取り込みの漏れを確かめられます。
- **置き場所:** `/settings` の「素材を置くフォルダ」で決めます。Unityなら `Assets/Art` のように変えてください。
- リポジトリがGit LFSを使っている場合は、その決まりに合わせて保存します。

## コマンド

| コマンド | 内容 |
|---|---|
| `/decide` | 決定事項に記録する |
| `/github` | 自分のGitHubの名前を登録する（最初に1回） |
| `/use`・`/done` | ファイルを「使用中」にする・外す |
| `/status` | 今の状況を見る |
| `/report` | 1週間の進み具合をClaudeがまとめる |
| `/release set`・`mark`・`done`・`list` | 公開予定の登録・Issueのひも付け・片付け・一覧 |
| `/asset check` | 素材の利用条件や取り込みの漏れを確かめる |
| `/roles` | 役割分担を見直す |
| `/invite` | 人を追加する（見るだけにもできる） |
| `/project new`・`link`・`rename`・`list`・`archive` | 企画を作る・GitHubとつなぐ・企画やリポジトリの名前を変える・一覧と費用・保管 |
| `/settings`・`/rules` | 設定・ルール（企画の中ではその企画、ほかでは共通） |
| `/welcome` | 「はじめに」の案内文を変える（管理者用） |
| `/setup` | 共通のチャンネルとロールを確かめ、足りないものを作り直す |
| `/skill new`・`add`・`edit`・`remove` | 相談相手のClaudeに渡す、共通の手順書 |

企画ごとの権限は「まとめ役」「メンバー」「見るだけ」の3つです。サーバー全体には「メンバー」「企画ルーム管理者」があり、#共通資料 はメンバー全員に見えます。

## 参加と権限

権限は厳しめが標準です。

- **新しく入った人は、管理者が承認するまで #はじめに しか見えません。** 入ると #参加申請 に通知が届き、管理者が「承認する」を押すと「メンバー」のロールが付きます。
- 作られて30日たっていないアカウントや、追加されたボットには注意を出します。
- 退出した人が入り直したときは、もう一度承認が必要です。
- 企画の中身は、`/invite` で追加された人だけに見えます。追加できるのは、承認済みの人だけです。
- 招待リンクを作れるのは管理者とサーバーの持ち主だけ、@everyone で全員に通知できるのは持ち主だけになります。

サーバー全体の権限（@everyone）は、持ち主しかいない新しいサーバーでは自動で絞ります。すでに人がいるサーバーでは、急に締め出さないように、#参加申請 のボタンを押したときだけ絞ります。どちらも「元に戻す」で戻せます。

承認なしで参加できるようにする場合は、#設定 の「メンバーになる方法」を変えてください。

## 手元で使うスキル

GitHubとつないだあと「スキルを入れるPRを作る」を押してマージすると、各自の [Claude Code](https://code.claude.com/docs) で使えます。使わない人は、ふつうにブランチとPRで作業できます。[GitHub CLI](https://cli.github.com/)（`gh`）が必要です。

| スキル | 内容 |
|---|---|
| `/start-task 番号` | 担当と重なりを確かめ、宣言して、最新のmainからブランチを作る |
| `/share-progress` | 途中の状態を送り、mainを取り込み、下書きPRを更新する |
| `/finish-task` | テストし、変更点と確認方法をPRにまとめる |
| `/catch-up` | いない間の変化をまとめる |

## 簡単な導入（WSL・Linux）

古いPCでも動かしやすい方法です。くわしくは [準備の手順](docs/setup-guide.md) を見てください。

```bash
git clone https://github.com/SHIKINAMl/kikaku-room
cd kikaku-room
./install.sh
room config
room check
room start
```

`room backup`、`room update`、`room status` などで管理できます。Docker Desktopを使う場合は、次の「準備」から進めてください。

## 準備

必要なもの: 付けっぱなしにできるPC、Discordのサーバー（管理権限）、ClaudeのAPIキー

> **トークンやキーは、パスワードと同じです。** 自分のPCの `.env` にだけ書き、GitHubやDiscordには貼らないでください（`.env` はGitの対象外です）。

1. **[Docker Desktop](https://www.docker.com/products/docker-desktop/) を入れる**
2. **Discordのボットを作る**
   1. [Developer Portal](https://discord.com/developers/applications) で New Application を押し、名前を付ける
   2. Installation ページで Install Link を **None** にする
   3. Bot ページで **Public Bot をオフ**、**Message Content Intent** と **Server Members Intent をオン**にする
   4. 同じページで Reset Token を押し、トークンを控える
3. **ClaudeのAPIキーを作る**（なくても、Claudeを使わない機能だけで動きます）
   [Claude Console](https://platform.claude.com) でクレジットを購入し、APIキーを発行する。使った分だけかかり、ProやMaxなどの月額プランとは別の支払いです。Console側でも利用上限を設定してください。
4. **GitHubの鍵を作る**（GitHubとつなぐ場合）
   1. GitHubの [Fine-grained tokens](https://github.com/settings/personal-access-tokens) で Generate new token を押す
   2. Resource owner と Repository access を選ぶ。1つの鍵で使えるのは、同じ持ち主のリポジトリだけ
      - **おすすめ:** 企画専用のOrganizationを作って持ち主に選び、**All repositories** にする。新しいリポジトリも自動で対象に入る
      - 個人アカウントに置く場合は **Only select repositories** で、使うものだけを選ぶ
   3. Permissions は次のようにする
      - Contents、Issues、Pull requests: **Read and write**
      - Actions: **Read-only**（テスト結果の表示用）
      - Metadata: Read-only（自動で付く）
      - Administration: **Read and write**（`/project new` でリポジトリも作る場合だけ。削除もできる強い権限なので、企画専用のOrganizationの鍵にだけ付ける）
   4. 期限が切れると止まるので、日付を控えておく

## 導入

1. このページの Code → Download ZIP で保存して展開する（または `git clone`）
2. `.env.example` をコピーして `.env` という名前にし、`DISCORD_TOKEN`、`ANTHROPIC_API_KEY`、`GITHUB_TOKEN` を書く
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

   サーバーに参加すると、次のものを自動で作ります。もとからあるチャンネルやロールは消したり変えたりしません（サーバー全体の権限については「参加と権限」を見てください）。

   | 作るもの | 内容 | 見える人 |
   |---|---|---|
   | #はじめに | 使い方の案内と「参加を申請する」ボタン | 全員 |
   | 共通（お知らせ・雑談・質問・共通資料・作業通話） | 企画をまたいで使う場所。#お知らせ は管理者だけが書き込める | メンバー |
   | 企画ルーム管理（参加申請・設定・変更履歴） | 新しい人の承認、共通の設定、変更の記録 | 管理者 |
   | ロール「メンバー」「企画ルーム管理者」 | サーバーの持ち主には、最初から両方を付ける | — |

6. Discordで `/project new` を実行する。GitHubとつなぐときは、企画のチャンネルで `/project link 持ち主/リポジトリ名`

うまく動かないときは `docker compose logs` を見てください。付けっぱなしにするPCでは、スリープを切り、Docker Desktopの「Start Docker Desktop when you sign in」をオンにします。

**リポジトリの設定:** GitHubの Settings → Rules → Rulesets で、mainへの変更にPRを必須にするのがおすすめです。`kikaku-room` ブランチはボットが文書の保存に使うので、保護の対象から外し、直接は編集しないでください。

**更新するとき:** 新しいファイルに置き換えて（または `git pull`）、`docker compose up -d --build` を実行します。企画のデータは残ります。

## 費用

通知、担当の管理、重なりの見張り、ブランチの状況にはAIを使わないので、APIの費用はかかりません。

| 使う場面 | 標準のモデル |
|---|---|
| 相談、Issueの下書き、バグ報告の確認、週のまとめ | Haiku（とても安い） |
| 「もっと深く考える」、PRの「やさしく説明」 | Sonnet |

モデルと費用の上限は #設定 から変えられます。上限は目安で、少し超えることがあります。

## 別のPCへ移す

このリポジトリにあるのはボットのプログラムだけです。企画の文書や記録は、次の方法で運びます。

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

- ボットはコードを実行しません。Claudeが編集できるのは、企画書などの文書だけです。
- 会話と添付ファイルはClaudeのAPIに送られます。メンバーに伝えておいてください。
- 公開リポジトリとつなぐと、登録したIssueは誰でも見られます。文書を送るかどうかは、つなぐときに選べます。
- ボットがリポジトリを作るのは、管理者が確認の画面で「作る」を押したときだけです。消す機能はありません。
- GitHubの鍵は、企画用のOrganizationか、使うリポジトリだけに限ってください。
- 追加した共通スキルからは、許可を省ける項目（`allowed-tools`、`hooks` など）を自動で取り除きます。

不具合や提案は Issues へどうぞ。ログを貼るときは、トークンや会話の内容が入っていないか確認してください。

## テスト

```
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

## ライセンス

[MIT License](LICENSE)

Claudeを利用した非公式のプロジェクトです。AnthropicおよびDiscord、GitHubとは提携していません。
