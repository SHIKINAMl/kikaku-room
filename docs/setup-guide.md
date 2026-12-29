# 準備の手順

上から順に進めます。途中で止めても、続きから再開できます。
目安は、1〜3章が30分、4〜6章が1時間です。

> **トークンと鍵は、パスワードと同じです。** Discord、GitHub、チャット、このファイルには書かないでください。
> 作ったあとは一度しか表示されないので、4章で `room config` を実行するときに発行して、その場で貼るのが安全です。

## 進み具合

- [ ] 1. Discordのサーバーを作る
- [ ] 2. Discordのボットを作る
- [ ] 3. 鍵を2つ用意する
- [ ] 4. PCに入れて起動する
- [ ] 5. 動くか試す
- [ ] 6. 付けっぱなしにする
- [ ] 7. （あとで）Linuxに入れ替える

---

## 1. Discordのサーバーを作る

1. Discordの左端の「＋」→「オリジナルの作成」→「自分と友達のため」
2. サーバー名とアイコンを設定して「新規作成」

ほかの人は、5章で動きを確かめてから招待します。持ち主だけの状態でボットを入れると、権限の設定まで自動で行われます。

## 2. Discordのボットを作る

[Developer Portal](https://discord.com/developers/applications) で「New Application」を押し、名前を付けて作ります。

| ページ | 設定 |
|---|---|
| General Information | アイコンと説明（Description）を入れる |
| Installation | Install Link を **None** にする（先に行わないと、次の Public Bot を切れない） |
| Bot | Public Bot を**オフ** |
| Bot | **Message Content Intent** と **Server Members Intent** を**オン** |

最後に「Save Changes」を押します。トークンは、4章で使うときに「Reset Token」で発行します。

## 3. 鍵を2つ用意する

**ClaudeのAPIキー**（あとからでもよい）

なくても、役割分担、Issue、担当と重なりの管理、素材、進捗の共有は試せます。使えないのは、Claudeとの相談、Issueの自動の下書き、PRの説明、週のまとめです。費用はかかりません。

1. [Claude Console](https://platform.claude.com) に登録し、クレジットを買う（最初は$5で十分）
2. 自動チャージをオフにする。使い切ると止まり、想定外の請求を防げる
3. APIキーは、4章で使うときに発行する

ProやMaxの料金とは別の支払いです。

**GitHubの置き場所と鍵**

企画用のOrganizationを1つ作り、企画のリポジトリはすべてそこに置きます。個人のリポジトリに鍵が届かず、新しい企画も自動で鍵の対象に入ります。

1. GitHub右上の「＋」→ New organization → **Free** で作る
2. [Fine-grained tokens](https://github.com/settings/personal-access-tokens) で Generate new token を押す
3. Resource owner は**作ったOrganization**を選ぶ（自分の名前のままにしない）
4. Repository access は **All repositories** にする
5. Permissions を次のようにする

| 項目 | 権限 |
|---|---|
| Contents | Read and write |
| Issues | Read and write |
| Pull requests | Read and write |
| Actions | Read-only |
| Administration | Read and write（リポジトリの自動作成に使う） |

期限が切れると止まるので、日付をカレンダーに入れておきます。

Administration は、リポジトリの削除や設定の変更もできる**強い権限**です。ボットは新しく作ることと、作ったリポジトリのmainを保護することにしか使いませんが、鍵が漏れると危険です。だから、この鍵は企画専用のOrganizationでだけ使います。自動作成が不要なら、この項目は付けないでください。

メンバーは、OrganizationのPeopleから招待し、使うリポジトリに **Write** の権限を付けます。権限がないと、Issueの担当者に設定できません。GitHubを使わない人は、招待しなくて大丈夫です。

無料のOrganizationでは、非公開リポジトリのmainを保護できない場合があります。そのときは「mainには直接送らず、PRを出す」をチームの約束にします。

**新しい企画を始めるとき:** Discordで `/project new` を開き、`name` に企画名、`repo` にリポジトリ名（半角）を入れます。確認の画面で「作る」を押すと、Discordのカテゴリ、リポジトリ、手元用のスキル、2つの接続、mainの保護（使えるプランの場合）をまとめて行います。

必要なときだけ、次も選べます。選ばなければ、#設定 で決めた初期値になります。

| 項目 | 選べるもの | 最初の初期値 |
|---|---|---|
| `visibility` | 非公開 / 公開 | 非公開 |
| `kind` | 決めない / Unity / Godot / Web・Node.js / Python | 決めない |
| `lfs` | Git LFSを使わない / 使う | 使わない |

- `kind` を選ぶと、不要なファイルの除外（.gitignore）と、素材を置くフォルダが決まります
- `lfs` は、絵・音・3Dが多い場合に使います。開発する人全員が [Git LFS](https://git-lfs.com/) を入れる必要があり、無料で使える容量に上限があります
- 公開を選ぶと、Issueは誰でも見られます。企画書や役割分担などの文書は送りません

`repo` を空にすると、Discordだけで始まります。あとから「GitHubのリポジトリも作る」ボタンで作れます。

**名前を変えるとき:** Discordの企画チャンネルで `/project rename` を使います。`name` で企画（カテゴリとロール）、`repo` でリポジトリの名前を変えられます。片方だけでもかまいません。リポジトリの名前を変えられるのは管理者だけです。

変えたあとは、手元のPCで、#進捗 に出るコマンドを1回実行します。GitHubの画面で変えた場合も、ボットが10分ほどで気づいて続けられます。公開範囲は、GitHubの Settings → General の一番下（Danger Zone）で変えます。

## 4. PCに入れて起動する

### 4-1. WSLを入れる（Windowsの場合）

使えるのは、Windows 11 か、64ビットの Windows 10（2004以降）です。Docker Desktop は入れません。

1. スタートメニューで「PowerShell」を右クリックし、「管理者として実行」

   ```powershell
   wsl --install
   ```

2. PCを再起動する
3. 「Ubuntu」が開いたら、ユーザー名（半角小文字）とパスワードを決める。パスワードは入力しても表示されない

仮想化のエラーが出たら、PCのBIOS（UEFI）で Intel VT-x か AMD-V（SVM）を有効にします。

### 4-2. ボットを入れる（ここからUbuntuの画面）

```bash
cd ~
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/kikaku-room/kikaku-room
cd kikaku-room
./install.sh
```

「WSLの設定を変えました」と出て止まったら、PowerShellで `wsl --shutdown` を実行し、Ubuntuを開き直して、もう一度実行します。

```bash
cd ~/kikaku-room && ./install.sh
```

### 4-3. 鍵を設定して起動する

```bash
room config
room check
```

- `room config` では、2章と3章の画面で発行した鍵を、順番に貼ります。貼っても画面には何も出ません。ClaudeのAPIキーは、まだなければ何も入れずにEnterを押します
- `room check` で ❌ が出たら、書かれているとおりに直して、もう一度実行します
- 続けて、企画のリポジトリを作る**Organizationの名前**を聞かれます。3章で作った名前を入れます。最後の「止まったことを知らせるサービス」は、6章で設定するのでEnterを押します
- 表示された**招待URL**を開き、作ったサーバーを選ぶ

```bash
room start
```

サーバーに「はじめに」「お知らせ」「雑談」などのチャンネルができたら成功です。

## 5. 動くか試す

Discordで、上から順に試します。ふだんの操作は、各チャンネルのボタンだけでできます。

- [ ] `/project new`（name: 練習、repo: practice）→「作る」→ #役割分担 と、GitHubのリポジトリができる
- [ ] 「自己申告」→「まとめ役を決める」→「確定」→ #バグ報告 などが増える
- [ ] （自分で作ったリポジトリを使う場合だけ）#企画 で `/project link 組織名/リポジトリ名`
- [ ] #掲示板 の「GitHubの名前を登録」
- [ ] #バグ報告 に1件書く →「Issueにする」→（APIキーがなければ「直す」で内容を書く）→「登録する」→「自分がやる」
- [ ] GitHubでそのIssueのPRを作ってマージする → 数分後、元のスレッドに結果が届く →「直った」
- [ ] #素材 に画像を1枚出す →「提出する」→「採用する」→ GitHubにPRができる
- [ ] #会議 で「会議を開く」→ スレッドに `決定：テスト` と書く →「会議を終える」→ #資料 に議事録ができる
- [ ] #会議 で「話したいことを出す」→「臨時会議」も試す
- [ ] #企画 で「投票で決める」→ 投票 →「締め切る」→ 決定事項に残る
- [ ] #アイデア箱 と #参考資料 に1つずつ書く
- [ ] `room backup` でバックアップができる
- [ ] 別のアカウントか友人に入ってもらい、#参加申請 に通知が届く

止まったら、`room logs` の最後の20行を確認します。

## 6. 付けっぱなしにする

**WSLの場合**

1. Ubuntuで、Windowsと一緒に動くようにする

   ```bash
   room autostart
   ```

2. Windowsの設定 → システム → 電源で、スリープを「なし」にする。ノートPCは、ふたを閉じたときの動作も「何もしない」にする
3. PCを再起動してサインインし、数分後にDiscordでボットがオンラインになるか確かめる

自動で動き始めるのは、**Windowsにサインインしたあと**です。Windows Updateで再起動したら、サインインが必要です。

**Linuxの場合**は、設定しなくてもPCの起動と一緒に動きます。

### 止まったことを知らせてもらう（おすすめ）

ボットは、自分が止まったことを自分では知らせられません。外の無料サービスに見張ってもらいます。

1. [healthchecks.io](https://healthchecks.io) に登録し、チェックを1つ作る（無料で20個まで）
2. Period を10分、Grace Time を20分にする
3. 表示された `https://hc-ping.com/…` のURLを控える
4. `room config` を実行し、「止まったことを知らせるサービスのURL」で貼る（ほかの項目はEnter）→ `room start`

30分ほど止まると、メールが届きます。

### 普段のPCから操作する（必要な場合だけ）

同じ家のネットワークの中から操作します。ルーターのポート開放はしないでください。

1. 動かすPCのPowerShell（管理者）で、SSHを入れる

   ```powershell
   Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
   Start-Service sshd
   Set-Service -Name sshd -StartupType Automatic
   ipconfig
   ```

2. `ipconfig` の「IPv4 アドレス」を控える
3. 普段のPCのPowerShellからつなぎ、`wsl` と打つ

   ```powershell
   ssh ユーザー名@控えたアドレス
   wsl
   ```

つながらないときは、動かすPCのネットワークが「プライベート」になっているかを確かめます。パスワードは、PINではなくWindowsのアカウントのパスワードです。

## 7. （あとで）Linuxに入れ替える

動きを確かめ、PCをボット専用にすると決めてから行います。**PCの中身はすべて消えます。**

1. Ubuntuの画面で `room backup` を実行し、続けて `room stop` で止める
2. `explorer.exe .` で今のフォルダを開き、`backups` の中の一番新しいファイルをUSBメモリに写す。PCのほかの必要なデータも写す
3. 別のPCで Debian か Ubuntu Server のUSBを作り、入れ替える。途中で「SSH server」を選ぶ
4. 4-2 と同じようにボットを入れ、`room config` で鍵を設定する
5. バックアップを戻して起動する

   ```bash
   room restore 写したファイル
   room start
   ```

同じトークンのボットを、2台で同時に動かさないでください。

---

## 途中の企画を引き継ぐ

1. リポジトリが個人アカウントにあるなら、次のどちらかにする
   - GitHubの Settings → Danger Zone → Transfer で、企画用のOrganizationに移す（おすすめ。古いURLは転送される）
   - 移さずに、そのリポジトリだけを選んだ鍵をもう1つ作り、`room config` の「個人アカウントのリポジトリ用」に貼る（Administration は付けない）
2. #掲示板 の「途中の企画を引き継ぐ」を押し、名前とリポジトリを入れて「引き継ぐ」
3. できたスレッドで「今の状況を書く」か、文書（.md / .txt）を貼る
4. 「引き継ぎを終える」→「この内容で残す」→「まとめてIssueにする」

## よく使うコマンド

| コマンド | 内容 |
|---|---|
| `room status` | 動いているか、最後のバックアップはいつか |
| `room logs` | 記録を見る |
| `room stop`・`room start` | 止める・起動する |
| `room backup` | データを今すぐ保存する（最新の10個を残す） |
| `room restore ファイル` | 保存したデータに戻す |
| `room update` | バックアップしてから、新しい版にする |
| `room voice on`・`off` | 会議の録音と文字起こしを使う・止める（最初はオフ） |
| `room config` | 鍵を変える（変えたあと `room start`） |

毎日4時以降に、自動でもバックアップします（最新の7個）。失敗すると #変更履歴 に出ます。

バックアップは、どちらも同じPCの中にできます。PCが壊れると一緒に失われます。週に1回は、USBメモリや別のPCにも写してください。会話や企画の中身が入っているので、公開の場所には置きません。

## 困ったとき

| 症状 | 確かめること |
|---|---|
| ボットがオフラインのまま | `room status` と `room logs`。Intentが2つともオンか |
| コマンドが出てこない | Discordを開き直す。招待URLから入れ直す |
| 新しいチャンネル（#会議 など）がない | `/setup` を実行 |
| 「権限が足りません」 | `room check` の招待URLから入れ直し、`/setup` を実行 |
| 招待URLが出ない | すでにサーバーに入っている。入れ直すときは、一度サーバーから外してから `room check` |
| Claudeが返事をしない | Consoleのクレジット残高。`/project list` で費用の上限 |
| #進捗 が更新されない | GitHubの鍵の期限と権限 |
| トークンや鍵を人に見せてしまった | すぐ発行元で作り直し、`room config` で入れ替えて `room start` |
