# うみと erpdev の直接の経路と、見張りの実装席（設計）

- 状態：**設計（改訂 8 版）。設置していない**。作業単位 20、Issue #19。
  - 中継の実装は PR #49。実装席の実装は PR 2（作成中）。
  - 根拠：
    - うみの指示（2026-12-24 20:33 UTC）と回答（20:40 UTC、2026-12-25 12:01 UTC）。判断 4 点はすべて (a)。
    - オーナーが 2026-12-25 に承認した（うみ経由）。
    - 2026-12-25 にオーナーが erpdev の画面で「最新の指示を読んで実装して」と指示した。
  - 別の席の検査を 7 回受け、その指摘を反映した（§11）。PR #49 は改訂 3・4 版に合わせて直した（`sig` を受ける、写しの古さの上限 5 分、禁止の場所）。
- **目的**：オーナーが Claude を起こさなくても、うみと Claude が直接相談し、決め、実装し、結果だけをオーナーへ報告できるようにする。
- **PR の分け方**：PR 1 は中継、PR 2 は見張りの実装席。どちらも別の席の検査を受け、自動マージしない。
- **オーナーの承認が要る操作**
  - マージ、設置、有効化、ACL・合言葉・利用者の設定は、安全試験の結果をうみ経由でオーナーへ報告し、承認を得てから行う。
  - 削除、公開、購入、外部送信、セキュリティを弱める変更は、それぞれ別に承認が要る。
- `docs/design/issue-wakeup.md` の段階 2（起こされた Claude が erpdev の鍵で PR を作る）は、この設計で置き換える。

## 結論
1. **利用者（OS のユーザ）を 4 つに分ける。** これを守りの要にする。

   | 利用者 | 動かすもの | 持つもの | 持たないもの |
   |---|---|---|---|
   | `erpdev`（今のもの） | 見張り、実装席の進行役、送信係、写しの書き出し | GitHub の鍵、記録、伝票の印を確かめる鍵（任意。置いたときだけ。グループ `erpseat` で読む） | ネットワークの待ち受け |
   | `erprelay`（新しく作る） | 中継（tailnet で待ち受ける） | 受け箱に書く権限 | 鍵、erpdev の home |
   | `erpbot`（新しく作る） | 実装席の Claude | 1 回の起動だけ使える合言葉（API キーではない） | GitHub の鍵、API キー、erpdev の home、git の履歴、ネットワーク（鍵の中継のポートのほか） |
   | `erpkey`（新しく作る） | 鍵の中継（`keyproxy.py`。起動の間だけ、127.0.0.1 の決まったポート） | API キーのファイルを読む権限だけ | GitHub の鍵、erpdev の home |

   - 新しい 3 つは、どれも専用の主グループを持ち、`staff` に入れず、admin でもない。erpdev も API キーを読まない。
   - erpdev の home は `chmod 700` にする。home の外にある、erpdev の全員が読めるファイルも閉じる（§2 の 8）。
2. **中継**：標準ライブラリだけの小さな MCP サーバ。root の持ち物のプログラムを `erprelay` で動かす。
   - うみの道具は、状態を読むものと、作業伝票を受け箱に置くものだけ。
   - 何も実行しない。
3. **伝票の印は任意で、既定は無効**（2026-12-25 うみ、Issue #19 8066421327・8067874634）
   - うみの VM に、鍵を安全に置いて毎回の計算に使える場所が今は無い。だから印を必須にしない。
   - 伝票を守るのは、中継の ACL・接続元・指示用の合言葉、伝票の期限・nonce・変えてよい場所の制限、送信係の差分の確かめ、別の席の検査とマージの判断。
   - 将来の口は残す。オーナーが印の鍵を root の持ち物のファイル（root:erpseat 640。`erpseat` のグループには erpdev だけを入れる）に置いたときだけ、見張りは印を必須にして確かめる。置かなければ、印は確かめない（付いていれば形だけ確かめる）。
4. **実装席では、git の履歴を erpbot に渡さない。**
   - 進行役（erpdev）が、自分の複製の main から作業ツリーのファイルを tar で作る。root の持ち物の仲介が erpbot として受け取り、空にした作業のフォルダに展開する（`.git` は無い）。
   - Claude が終わったら、仲介が作業のフォルダのファイルを tar で返す。
   - 送信係（erpdev）は、その tar を**ファイルに展開せず**、中身を自分の複製に `git hash-object` で入れる。そのうえで、基点の tree と比べて確かめ、コミットを 1 つ作って `auto/` のブランチへ送る。
   - git が動くのは erpdev の複製の中だけ。erpbot の場所で git を動かす者はいない。
5. **理由**
   - 起こされた Claude はテストを実行できる。これは任意のプログラムを実行できるのと同じになる。
   - だから、禁止を hook だけで守ることはできない。禁止は、利用者の分離、仲介の作り、送信係の確かめで守る。hook と Claude Code の設定は、手違いを早く止めるためのもの。

## 1. 守ること（必須条件）
- **相手の確認**
  - 中継：ACL、接続元のアドレス、合言葉の 3 つで確かめる。
  - 見張り：伝票の中継の記録、形、期限、使い回し、範囲を確かめる（印は鍵を置いたときだけ）。期限は、置いたとき・起こす直前・動いている間に確かめる。
- **一手で止まる**
  - 止める印は 2 つ：erpdev の `STOP`（掲示板のオーナーの「停止」で見張りが作る）と、root の `/private/var/erpnext-japan/STOP`。
  - 中継・見張り・進行役・仲介・鍵の中継のすべてが、見られる印を見る（鍵の中継は root の印。erpdev の印は進行役が見て、鍵の中継を止める）。
  - 動いている Claude は、10 秒以内に終わらせる。
- **守りを迂回する入口を作らない**
  - 中継に来た伝票も、見張りが確かめる（中継の記録・形・期限・使い回し・範囲。印は鍵を置いたときだけ）。
  - 起こされた Claude は、送信係を通さないと外へ出られない。
  - GitHub の鍵を持つ利用者（erpdev）は、ネットワークで待ち受けない（鍵の中継は erpkey で動かす）。
- **範囲を広げない**：範囲を広げる必要があっても、Claude は自分で広げない。うみに相談する。
- **規則の文書**
  - 伝票は、新しい指示の経路になる。CLAUDE.md の「指示として扱う投稿」「自動マージの例外」に書き足す。
  - これは別の PR で行い、自動マージを使わず、オーナーの判断で入れる。

## 2. 前提と、設置の前に実機で確かめること
前提を確かめるまで、コードと試験を作るのは止めない（うみの指示）。

| # | 前提（仮定） | 2026-12-25 に erpdev から分かったこと | 崩れたら |
|---|---|---|---|
| 1 | うみの MCP の利用者は、うみの VM（オーナーの tailnet の中）で動く | 確かめていない | 中継は置かない |
| 2 | この Mac はオーナーの tailnet に入っていて、ACL はオーナーが管理する | この Mac には今、Tailscale のアドレスが無い。`tailscale` の命令は admin しか使えない | オーナーがつなぐ |
| 3 | 待ち受け先を Tailscale の utun のアドレスだけにできる | 2 の後に確かめる | 中継は起動しない |
| 4 | WhoIs を erprelay から使える | 使えない見込み | 固定のアドレスの一覧＋ACL＋合言葉で確かめる |
| 5 | erpbot の Claude を、http の `ANTHROPIC_BASE_URL`（鍵の中継）と `-p` での `ANTHROPIC_API_KEY`（合言葉）で、承認なしに動かせる。Claude Code が使う道（`/v1/messages?beta=true` のほか、`/api/hello`、`/v1/models` などを断っても動くか）と、送る `anthropic-beta` の値を調べ、許す一覧を決める。本物のキーは Console の専用の workspace の、利用の上限を付けたもので、web search と web fetch を無効にする（`setup-token` の token は使わない） | 確かめていない | 実装席は有効にしない |
| 6 | pf の `user erpbot` の規則（`block out quick … user erpbot` と、鍵の中継のポートへの `pass out`。in の向きには user の規則を書かない）で、erpbot の通信を 127.0.0.1 の鍵の中継のポートだけに絞れる（pf.conf に `set skip on lo0` が無いこと。あると loopback で user の規則が効かない）。anchor は再起動と OS の更新の後も効く（LaunchDaemon が確かめて読み込み直す） | 確かめていない。DNS（mDNSResponder を通る）、ICMP、Unix ドメインのソケット、XPC でほかの利用者のデーモンに頼む道は、user の規則では止まらない（§9） | 実装席は有効にしない |
| 7 | erpdev の home を 700 にしても、今の仕組み（colima、見張り）が動く | 確かめていない | 必要な場所だけ、別の場所へ移す |
| 8 | home の外にある、erpdev の全員が読めるもの（例：`/Users/Shared/erpdev-outbox`、`/Users/Shared/erpdev-inbox` の中身）を閉じられる | 全員が読めるものがあると分かっている（`/private/tmp/claude-502` は 700 で閉じている） | 閉じるまで実装席は有効にしない |
| 9 | 進行役（erpdev の LaunchAgent）から sudo で起こした erpbot のプロセスが、erpdev のログインの場のサービス（クリップボードなど）に届かない | 確かめていない | 仲介を root の LaunchDaemon（`UserName erpbot`）にし、受け箱を通して起こす形に変える |
| 10 | GitHub の main の保護で、erpdev の鍵でも main へ直接 push できない | 確かめていない（今は gitleaks の検査だけが必須） | オーナーが保護を足す（最後の砦。§9） |
| 11 | root の後片付け（`cleanup.py`）の `launchctl bootout user/<uid>` が、erpbot の利用者の領域に対して通る | 確かめていない | 前提 9 と同じく、LaunchDaemon の形に変える（sudoers も変わる） |

## 3. PR 1：中継

### 3.1 形
```
うみの VM（MCP の利用者）
  │ Tailscale の中だけ。ACL で、うみの VM → この Mac の中継のポートの 1 本だけを許す
  ▼
中継（erprelay で動く。プログラムと設定は root の持ち物。LaunchDaemon）
  │ 読む：erpdev が書き出した写し（view）だけ
  │ 置く：受け箱（spool）だけ
  ▼
見張り（erpdev）が受け箱を読み（読むだけ）、確かめて、実装席へ（§4）
```

| 場所 | 持ち主・グループ・権限 | 書く | 読む |
|---|---|---|---|
| `/Library/Application Support/erpnext-japan/relay/` | root:wheel、755・644 | root | 全員 |
| `/private/var/erpnext-japan/spool/`（受け箱、中継の記録） | erprelay:erpspool、750・640 | erprelay | erpdev（`erpspool`） |
| `/private/var/erpnext-japan/view/`（状態の写し） | erpdev:erpview、750・640 | erpdev | erprelay（`erpview`） |

- 読む側は、ファイルを `O_NOFOLLOW` で開く。開いた後に `fstat` で次を確かめる：普通のファイル、持ち主が書き手、リンクの数が 1、大きさが上限の中。途中のフォルダも確かめる。
- 写しは 1 分ごとに書き出す（`export_view.py`、erpdev の LaunchAgent）。写しの書き出しは見張りとは別に動くので、`STOP` のときも止まらない。
- 通信の形：MCP の Streamable HTTP の最小の形。
  - `POST /mcp` に JSON-RPC 2.0 の要求 1 件。応答は `application/json`。
  - 扱うのは `initialize`、`notifications/initialized`（202）、`ping`、`tools/list`、`tools/call` だけ。
  - GET は 405。batch は断る。

### 3.2 待ち受けと HTTP の扱い
- 起動時に、待ち受け先が Tailscale の範囲で、utun のインタフェースのアドレスであることを確かめる。満たさなければ起動しない。
  - Tailscale より前に起動したときは、launchd が 60 秒ごとに起動し直す（`KeepAlive`、`ThrottleInterval`）。
  - 別の VPN が同じ範囲を使っていないことは、設置のときに確かめる。
- 要求ごとに、接続元を、設定の許す接続元の一覧と比べる。一覧に無ければ、本文を読む前に断る。
- HTTP の作り
  - スレッドで並べて扱う。ソケットの時間切れは 10 秒。
  - `Content-Length` は必須で、64 KB まで。
  - JSON は、重複したキー・NaN・深い入れ子を断る。
  - `Host` は、待ち受けのアドレスと設定の名前（MagicDNS の名前を使うとき）だけを受ける。
  - `Origin` がある要求、問い合わせの文字列がある要求は断る。ヘッダは記録しない。
- 中継は鍵を持たない利用者で動かす。乗っ取られても届くのは受け箱と写しだけ。印を使わない間は、乗っ取った者が伝票を偽って置ける（§9）。それでも伝票でできるのは §4.2 の範囲で、main には届かない。

### 3.3 認証
接続は、次の 3 つをすべて満たすときだけ受け付ける。

1. **ACL**（オーナーが設定する）
   - 許すのは、うみの VM から中継のポートへの 1 本だけ。
   - この Mac から tailnet の他の機械へは、何も許さない。
   - Funnel、Serve、ノードの共有、Tailscale SSH は使わない。
2. **接続元**：許す接続元の一覧。
3. **合言葉**：`Authorization: Bearer`。
   - 読み取り用と指示用の 2 つ。256 ビットのでたらめな値で、置くのは SHA-256 だけ。比べるときは時間が一定の比べ方を使う。
   - 作る・変える・無効にするのは `install.sh token`／`token-revoke`。合言葉は、掲示板・リポジトリ・記録のどこにも書かない。
- 読み取り用の合言葉では、伝票を置く道具を見せず、呼ばれても断る。

### 3.4 道具（これ以外は作らない）
| 道具 | 合言葉 | 中身 |
|---|---|---|
| `get_status` | 読み取り | 写しの状態（`docs/status.md`、止まっているか、段階、待ち行列、最後の確認）。中継の記録の鎖の先頭は 2 つ返す：中継が数えたものと、写しにある erpdev が数えたもの |
| `list_work` | 読み取り | 伝票の一覧と、見張りが書き出した状態 |
| `get_watcher_log` | 読み取り | 見張りの判定の最後の N 行（200 まで） |
| `get_report` | 読み取り | 伝票 1 件の報告・心拍・質問。**信用できないデータ**として、そうはっきり示して返す |
| `submit_ticket` | 指示用 | 作業伝票を受け箱に置く（印は任意）。置くだけで、実行はしない |

- 任意のファイル・任意のコマンド・汎用の書き込みの入口は作らない。
- `submit_ticket` は ERPNext への書き込みではないので、CLAUDE.md の「MCP の書き込みは既定で dry-run」の対象にしない。置いたものは、見張りが確かめるまで何も起こさない。

### 3.5 記録
- 要求ごとに 1 行を `spool/relay.jsonl` に追記する。合言葉そのものと伝票の本文は書かない。
- 各行に、前の行の SHA-256 を入れる（ハッシュの鎖）。起動時に確かめ、合わなければ起動しない。
- **何から守れるか**
  - ハッシュの鎖で見つけられるのは、壊れと手違いの書き換えだけ。鎖は誰でも計算し直せる。
  - 書き手（erprelay）からの書き換えは、root が付ける `chflags sappnd`（追記だけ。外せるのは root）で防ぐ。
  - 外の錨：erpdev の写しの書き出しも鎖の先頭を数えて写しに書く。うみは、中継の申告と写しの値を比べ、前回の値とも比べる。
  - erpdev と root からの書き換えは防がない（§9）。
- 使い回し：中継は nonce の印を `O_EXCL` で作る。見張りも、使った nonce を自分の場所（erpdev の持ち物）に記録する。中継の印は消されうるので、決め手は見張りの記録。
- 期限：過去のもの、24 時間より先のものは断る。

### 3.6 止め方
| 方法 | 効き方 |
|---|---|
| 掲示板のオーナーの「停止」／erpdev の `STOP` | 写しが `stop: true` になる（1 分以内）。中継は読み取りも指示も断る（503） |
| 写しが 5 分より古い・読めない・壊れている | 中継はすべて断る（止まった側に倒れる） |
| `sudo touch /private/var/erpnext-japan/STOP` | すぐにすべて断る。見張り・進行役・仲介も止まる |
| `sudo sh install.sh token-revoke instruct` | その合言葉を断る |
| `sudo sh install.sh disable` | 中継を無効にし、プロセスを止める |
| ACL から外す | 経路が無くなる |

## 4. PR 2：見張りの実装席

### 4.1 作業伝票
| 項目 | 内容 | 確かめ |
|---|---|---|
| `unit` | 作業単位（例 `"21"`） | 1〜6 桁の数字 |
| `purpose` | 目的 | 4000 文字まで |
| `allowed_paths` | 変えてよい場所 | §4.3 |
| `done_when` | 完了条件 | 2000 文字まで |
| `checks` | 必要な検査の名前 | 決まった検査の一覧（§4.4）にあるものだけ |
| `expires_at` | 有効期限（UTC） | 置いたとき・起こす直前・動いている間（切れたら終わらせ、途中までを報告） |
| `nonce` | 一度だけ使える番号 | 16〜64 文字の英数。見張りの記録で使い回しを断る |
| `approval` | 承認の区分 | `self` だけを扱う。`owner`（オーナーの承認が要る作業）は、オーナーの承認を記録する仕組みができるまで断る |
| `ref` | 掲示板の関係する Issue の番号（任意） | 整数 |
| `sig` | 印（任意）：HMAC-SHA256 の 16 進（小文字 64 桁）。計算の形は下。要らないときは項目ごと省く | 中継と見張りは、付いていれば形を確かめる。見張りは、root の持ち物の鍵のファイル（root:erpseat 640）があるときだけ印を必須にし、合わなければ断る。鍵が無ければ中身は確かめない |

- **印の計算の形**（鍵を置いたときに、うみと見張りで同じにする）：
  - 対象は、伝票から `sig` を除いた項目（`ref` が無いときは項目ごと無い）。
  - Python の `json.dumps(項目, sort_keys=True, separators=(",", ":"), ensure_ascii=True)` の UTF-8 のバイト列を作る。Unicode の正規化はしない。
  - そのバイト列に、鍵で `hmac.new(鍵, バイト列, "sha256").hexdigest()` を計算する。
  - 中継は、受けた項目を変えずに受け箱へ置く（番号 `id` と `submitted_at` を足すだけ）。見張りは、その 2 つと `sig` を除いて計算し直す。
  - 見張りが扱うのは、中継の記録の `ticket_sha256` が合う伝票だけ。
- 伝票の番号は、中継が振る `T<UTC の日時>-<16 進 6 桁>`。ブランチの名前は `auto/u<unit>-<番号>`。
- 印の鍵は、今は作らない（うみの VM に置き場所が無いため。2026-12-25 うみ）。置き場所が用意できたら再相談し、オーナーが `install.sh ticket-key` で作る。鍵のファイルがあるかどうかで、印が必須か無効かが決まる（鍵のファイルは root の持ち物で、グループと他人が書けないこと。形が違えば進行役は止まる）。
- 掲示板の指示（`## 指示`）は、今までどおり段階 1 で扱う。実装席は伝票でだけ起こす。

### 4.2 起こされた Claude ができること
| 操作 | どこで | 仕組み |
|---|---|---|
| 読む | 作業のフォルダ（`.git` は無い） | Claude Code の設定と hook。OS の権限 |
| ファイルの作成・修正 | 作業のフォルダの中 | 設定の拒否と hook。最後は送信係が確かめる |
| 検査の実行 | 作業のフォルダの中 | 決まった検査だけ（§4.4）。Claude Code の sandbox と pf |
| GitHub へ送る、PR を作る | 送信係を通す | erpbot は鍵も git の履歴も持たない |
| うみへの相談・報告、心拍 | 作業のフォルダの外の `~/seat-out/` | 仲介が集め、見張りが写しへ置く |

### 4.3 機械的に禁止すること
| 禁止 | 止める仕組み |
|---|---|
| main への送信、強制の送信、自分でのマージ | 送信係は `auto/` のブランチへ作ったコミットを送るだけ（`--force` なし）。マージの機能は無い。erpbot は鍵を持たない |
| 設置・有効化、管理者の権限 | erpbot は admin ではなく、sudoers に erpbot の行は無い |
| ACL・合言葉・認証の変更 | root の持ち物か、オーナーの管理画面 |
| 秘密の情報を読む | erpdev の home は 700。home の外の erpdev のものも閉じる（前提 8）。erpbot は staff に入らない。erpdev は erpbot の場所のパスを開かない。**本物の API キーは erpbot のどのプロセスにも入らない**（同じ利用者なら `ps -E` で親の環境を読めるため、環境に入れる形はとらない）。キーのファイルは root:erpkey 640 で、root:erpkey 750 のフォルダの中に置く（erpdev と erpbot は名前でも届かず、ハードリンクも作れない）。erpbot が持つのは 1 回の起動だけ使える合言葉で、テストのコードが読んでも、鍵の中継を通して決まった API を呼べるだけ（外へ持ち出しても、中継が止まれば使えない） |
| 作業場所の外の削除 | erpbot が書けるのは自分の home と、全員が書ける場所だけ。erpdev の道具は、予測できる名前の一時ファイルをそこに作らない |
| 公開、購入、外部送信 | 送信係が送るのは、この公開リポジトリの `auto/` のブランチ、PR、決まった Issue へのコメントだけ。erpbot の通信は pf で鍵の中継のポートだけ。鍵の中継は本文を確かめ、サーバ側の道具と MCP コネクタを断る。道具は `Read,Grep,Glob,Edit,Write,Bash` だけで、WebFetch・WebSearch・NotebookEdit は拒否する |
| 起動をまたいで残る | root の後片付け（`cleanup.py`、§5.1）が、起こす前と後に次を行う。① erpbot の全プロセスを終わらせ、`pgrep -U erpbot` が空になるまで繰り返す ② `launchctl bootout user/<erpbot の uid>` ③ erpbot の home を作り直す：home そのものの `uchg` などの印を `lchflags` で外してから、古い home を同じボリュームの root だけが入れる場所へ `rename` で退かし（失敗したら起動しない）、新しい home を `mkdir` と `O_CREAT|O_EXCL|O_NOFOLLOW` で一から作って雛形を写す（今あるパスに書かないので、erpbot が置いたハードリンクを通して root のファイルを書き換えることが無い）。退かした古い home の中は、持ち主を問わず、リンクをたどらずに unlink する（リンクを外すだけで元のファイルは傷まない。`chflags` の印も外す） ④ `/private/tmp`、`/private/var/tmp`、`/Users/Shared`、erpbot の `/var/folders/…` の erpbot の持ち物を、リンクをたどらずに消す ⑤ `/usr/lib/cron/tabs/erpbot` が無いことを確かめる。cron.deny と at.deny に erpbot を入れる。erpbot の home にはディスクの上限を設けられないので、進行役が使った量を確かめ、上限（1 GB）を超えたら止める |
| セキュリティの規則や CI を弱める変更 | 送信係が、禁止の場所（下）への変更を断る |
| 範囲外の変更 | 送信係が、変えたファイルがすべて `allowed_paths` に入ることを確かめる |
| 秘密の情報を送る | 送信係の gitleaks（下） |
| 自動マージ | 送信係は設定しない |

**禁止の場所**（大文字・小文字を区別しない。`**/` はどの深さでも）。これで止められるのは「規則・検査の設定を書き換えて弱める」道だけで、テストのコードそのもので検査の結果を偽る道（import のときに終わる、など）は止められない。そこは送信係の印（下）と、別の席の検査とマージの判断で止める（§9）
- 規則と CI と設定
  - `CLAUDE.md`、`**/CLAUDE.md`、`MUSE_BRIEF.md`、`.claude/**`、`.mcp.json`
  - `.github/**`
  - `.pre-commit-config.yaml`、`.gitleaks.toml`、`**/.gitleaksignore`、`**/.gitattributes`、`.gitmodules`
- 検査の動き方を変えるもの
  - `**/pyproject.toml`、`mcp-server/requirements*`
  - `**/conftest.py`、`**/pytest.ini`、`**/setup.cfg`、`**/tox.ini`、`**/.coveragerc`
  - `pytest/**`、`_pytest/**`、`**/sitecustomize.py`、`**/usercustomize.py`、`**/*.pth`（`python -m pytest` が作業のフォルダを sys.path の先頭に入れるので、pytest そのものを差し替えさせない）
  - `**/CODEOWNERS`
- 仕組みそのもの
  - `tools/issue-watcher/**`、`tools/relay/**`、`tools/seat/**`
  - `docs/design/issue-wakeup.md`、`docs/design/direct-channel.md`
- 外部アクションと設置
  - `docs/outbox/**`、`deploy/**`

**`allowed_paths` の書き方**
- ASCII の英数と `. _ / * -` だけ。
- `*` は `/` をまたがない。`**` はまたぐ。
- 最初の区切りの前に `*` を置けない。区切りの無いもの（最上位のファイル）も置けない。
- 禁止の場所と重なりうるものは断る。

**送信係の確かめ**（§5.2）
- tar の中身は、普通のファイルだけを受ける（シンボリックリンク、ハードリンク、デバイスは断る）。パスは ASCII で、部品に `.git`・`.`・`..`・空が無いこと。
- 検査の生成物（`__pycache__/`、`*.pyc`、`.pytest_cache/`）の新しいファイルは捨てる。検査の環境でも `PYTHONDONTWRITEBYTECODE=1` と `-p no:cacheprovider` で作らせない。
- 名前の禁止（`**/CLAUDE.md` など）は、伝票ではなく、送信係と hook がファイル 1 つずつで必ず断る（伝票の `allowed_paths` が `**` を含んでもよい）。
- テストのファイル（`test_*.py`、`*_test.py`、`**/tests/**`）を消す変更は、PR の題と本文の先頭に「テストのファイルを消した」と目立つ印を付ける。消さずに弱める変更（中身を空にする、`skip` を足す）は機械では見分けきれないので、別の席の検査で見る（§9）。
- 変わったファイル（基点の tree と blob の SHA で比べる）と、消えたファイル（基点にあって tar に無いもの）を、すべて `allowed_paths` と禁止の場所で確かめる。
- 実行の権限：基点のファイルの権限を引き継ぐ。新しいファイルは 100644。tar の権限は使わない。
- 上限：変えるファイルは 200 まで。1 つ 1 MB まで。tar 全体で 20 MB まで。
- **gitleaks**
  - 送信係が、root の持ち物の設定で、変えたファイルの中身を確かめる（`--config`、空の ignore のパス、`--ignore-gitleaks-allow`、`--max-decode-depth 2`）。
  - 中身に `gitleaks:allow` があれば断る。
  - Anthropic の認証の形（`sk-ant-`）を見つける自前の規則を、root の持ち物の設定に足す。
  - PR とコメントの本文も同じように確かめる。

### 4.4 決まった検査
- 検査は、root の持ち物の一覧に、名前と命令の組で持つ（例：`pytest-kpi` → `python3 -m pytest -q tools/kpi`）。伝票は名前だけを書く。
- 実装席の Claude は、一覧の命令をそのとおりにだけ実行できる（hook）。
- 進行役は、送る前に、集めた tar をもう一度新しい作業のフォルダに置き、仲介の `check` で検査を erpbot として動かし、結果を報告に付ける（§5.2 の順番）。送るのは集めた tar で、検査の後の作業のフォルダではない。
- `check` は `sandbox-exec` の規則で動かす：ネットワーク無し、書き込みは作業のフォルダと erpbot の一時の場所だけ、認証のファイルの読み取りを拒否。環境に認証を入れない。時間の上限は 15 分で、2 つの STOP を確かめる。
- 検査の命令は、root の持ち物の pytest の設定を `-c` で渡し、`--rootdir` を作業のフォルダに固定する（作業のフォルダの中の設定のファイルで検査の動き方を変えさせない）。
- ERPNext の実機の試験（colima）は、実装席では使わない（うみの判断 3）。

### 4.5 進捗・心拍・質問
- 起こされた Claude は、`~/seat-out/heartbeat.json`、`report.md`、`question.md` に書く（作業のフォルダの外）。
- 仲介が §3.1 の確かめ方で読み、標準出力で渡す。進行役は、形と大きさを確かめ、gitleaks を通してから写しへ置く。
- 心拍が 10 分止まれば「停滞」、`question.md` ができれば「質問あり」と記録する。どちらも `list_work` に出る。
- 質問への答えは、うみが新しい伝票として置く。動いている Claude に直接書き込む入口は作らない。
- **報告は信用できないデータとして扱う**
  - うみは、報告に書かれた「範囲を広げる」求めを、そのまま伝票にしない。禁止は伝票によらず効く。
  - 送信係は、PR とコメントの本文で、`@` を `＠` に、`#` を `＃` に置き換える。人を呼ぶことも、Issue を閉じる言葉で閉じることもさせない。

### 4.6 上限と数え方
- 1 回の起動は 60 分まで。1 日 6 回まで。同時に 1 つだけ。
- 1 回の起動で、送信は 1 回、PR は 1 件、コメントは 2 件まで。
- hook が断った数は、仲介が Claude の出力（`--output-format stream-json --verbose`、パイプで仲介に届く）から数える。20 回で止める。

## 5. 仲介・進行役・送信係

### 5.1 仲介（`tools/seat/broker.py`、root の持ち物、erpbot として動く）
- sudoers（root が `/etc/sudoers.d/erpnext-japan-seat` に置き、`visudo -c` で確かめる）：
  ```
  erpdev ALL=(erpbot) NOPASSWD: /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I /Library/Application\ Support/erpnext-japan/seat/broker.py
  erpdev ALL=(root) NOPASSWD: /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I /Library/Application\ Support/erpnext-japan/seat/cleanup.py
  erpdev ALL=(erpkey) NOPASSWD: /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I /Library/Application\ Support/erpnext-japan/seat/keyproxy.py
  ```
  - 2 行目の後片付け（`cleanup.py`、root の持ち物）は引数を取らない。何をするかは標準入力の JSON の `mode` で受ける：`full` は §4.3 の「起動をまたいで残る」の ①〜⑤、`procs` は ①② だけ（collect の前に `~/seat-out/` と作業のフォルダを残すため）。知らない値は断る。止めるときは `procs`。
  - 作業のフォルダ（`~/work`）と `~/seat-out/` は erpbot の home の中にある。
  - 後片付けは、erpbot の uid と home を固定の値と照合する（uid は 400 以上で 0・erpdev・erprelay・erpkey ではない、home はちょうど `/Users/erpbot`、admin に入っていない）。
  - 全員が書ける共有の場所では、どの深さでも erpbot の持ち物だけを消す（erpbot のフォルダの中の他人のファイルは消さない）。マウントの境目（`st_dev`）を越えない。見る場所は `/private/tmp`、`/private/var/tmp`、`/Users/Shared`、`/Library/Caches`、erpbot の `/var/folders/…` の 5 つ。見ない場所に残るものは残る危険（§9）。
  - hook は、例外のときも終了コード 2 で断る（閉じた側に倒れる）。
  - Python は xcrun の仲立ち（`/usr/bin/python3`）ではなく、実体のパスを使う。`-I` で、利用者ごとの site と `PYTHON*` の環境の変数を読まない。
  - `-H` は使わない。子のプロセスの環境は、仲介が決めた値だけで渡す。
  - 命令は標準入力の JSON で渡す。
- 命令は次の 4 つ。

| 命令 | 内容 |
|---|---|
| `prepare` | 標準入力の tar（進行役が作ったファイル）を受け、空の作業のフォルダに展開する（home の作り直しは、その前に root の後片付けが行う）。erpbot の home は `pwd.getpwuid` で決める |
| `run` | 標準入力の JSON で認証を受け、Claude を起こす（§6）。出力を標準出力へ流す。10 秒ごとに root の `STOP`・期限・時間・空き容量（2 GB の下限）を確かめ、当たれば終わらせる。進行役（erpdev）も同じ間隔で 2 つの `STOP`・期限・断った数を確かめ、当たれば後片付けを呼ぶ（仲介だけに頼らない） |
| `check` | 決まった検査の 1 つを、名前で動かす（sandbox の中） |
| `collect` | 作業のフォルダのファイルを tar にし、`~/seat-out/` の 3 つのファイルと一緒に標準出力へ出す。読むときは `O_NOFOLLOW`＋`fstat`。普通のファイルで、持ち主が erpbot、リンクの数が 1 のものだけ |
| `prepare` の tar の確かめ | Python 3.9 の tarfile には展開の filter が無いので、仲介がメンバを 1 つずつ確かめる（普通のファイルだけ、安全なパス、大きさ） |

- プロセスを終わらせるのは、仲介ではなく root の後片付け（erpbot の Python の環境の外で動く）。
- 仲介は git を動かさない。

### 5.2 進行役と送信係（`tools/seat/seat.py`・`sender.py`、root の持ち物、erpdev として動く）
- 進行役は、erpdev の LaunchAgent として 1 分ごとに動く。
  1. 受け箱の伝票を読む（`O_NOFOLLOW`＋`fstat`、持ち主が erprelay）。
  2. 次を確かめる：中継の記録、印（鍵を置いたときだけ）、形、期限、使い回し（自分の記録）、`approval`、2 つの `STOP`、root の持ち物の `ENABLE_SEAT`、回数の上限。
  3. 送信係の複製（erpdev の持ち物、700）で main を取り、基点の SHA を記録する。`git archive` で tar を作る。
  4. 後片付け（`full`）→ 仲介の `prepare`（main の tar）→ 鍵の中継を起動 → `run` → 鍵の中継を止める。
  5. 終わったら、後片付け（`procs`）→ `collect`（集めた tar の SHA-256 を記録）。
  6. 後片付け（`full`）→ 仲介の `prepare`（集めた tar）→ 伝票の `checks` を 1 つずつ `check` → 後片付け（`full`）。
  - 本物のキーと合言葉は、記録・例外の出力・プロセスの引数に出さない。
  7. 集めた tar を送信係に渡す。
- 送信係
  1. tar をファイルに展開せず、中身を一つずつ確かめながら `git hash-object -w --stdin` で自分の複製に入れる。
  2. 一時の索引（`GIT_INDEX_FILE`）に基点の tree を読み、変わったファイルと消えたファイルを当てる。
  3. §4.3 の確かめを行い、`git write-tree` と `git commit-tree -p <基点>` でコミットを 1 つ作る。作者は固定、メッセージは決まった形にする。
  4. 2 つの STOP を確かめてから、`auto/u<unit>-<番号>` へ push し（`--force` なし）、PR を作る（`--base main`、本文は `--body-file`）。コメントの前にも確かめる。
     - 本文の最後に「実装席（伝票 N）が作成。自動マージなし。別の席の検査待ち」を付ける。
     - 税ロジックの場所（root の持ち物の一覧。例 `erpnext_japan/tax/**`、`tests/tax/**`、`tests/reference/**`、`erpnext_japan/accounting/**`、`erpnext_japan/printing.py`、`**/jp_stated_tax/**`、名前に `tax` を含むもの）を含むときは「税ロジック：別系統レビュー待ち」を付ける。
- git はすべて、送信係の複製の中で、`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=/dev/null`、`core.hooksPath=/dev/null`、`core.fsmonitor=false` で動かす。

## 5.3 鍵の中継（`tools/seat/keyproxy.py`、root の持ち物、erpkey として動く）
- 進行役が、`run` の間だけ sudoers の固定の命令（`erpdev ALL=(erpkey) NOPASSWD: <Python の実体> -I …/seat/keyproxy.py`、引数なし）で動かす。API キーは erpkey だけが読める（root:erpkey 640、root:erpkey 750 のフォルダ）。erpdev も erpbot もキーを読まない。
- 待ち受けは、root の設定（`keyproxy.json`）に書いた 127.0.0.1 の決まったポート。`SO_REUSEADDR`・`SO_REUSEPORT` を付けずに bind し、失敗したら起動しない（ほかの利用者が先に取っていたら、実装席は動かない。閉じた側に倒れる）。pf の規則もこのポートだけを許す。
- 進行役が起動のたびに、でたらめな合言葉（256 ビット）を作り、鍵の中継には標準入力で渡す。erpbot の Claude には、`ANTHROPIC_BASE_URL=http://127.0.0.1:<ポート>` と、合言葉を `ANTHROPIC_API_KEY` として渡す。合言葉はプロセスの引数に出さない（引数は誰でも `ps` で見える。ほかの利用者は環境を読めないことは実機で確かめた）。
- 受けた要求の `x-api-key` が合言葉と合うときだけ、本物のキーに付け替えて `https://api.anthropic.com` へ送る。応答（ストリームを含む）はそのまま返す。
- 送るのは決まった道だけ（`POST /v1/messages`、`POST /v1/messages/count_tokens`。問い合わせの文字列は `beta=true` だけ）。Files API など、ほかの道は断る。
- **本文も確かめる**（道を絞っても、本文の中でサーバ側の道具、MCP コネクタ、URL を取りに行く content block を使えば、Anthropic の基盤が第三者の URL に届くため）。**許すものを並べる形**にする：
  - JSON は、重複したキー・NaN・深い入れ子を断って読む。`Content-Length` を必須にし、上限まで全部を読んでから確かめる。
  - 最上位のキーは一覧のものだけ（`model`、`messages`、`system`、`max_tokens`、`tools`、`tool_choice`、`stream`、`metadata`、`temperature`、`top_p`、`top_k`、`stop_sequences`、`thinking`。前提 5 で Claude Code が送るものを見て決め、root の設定に置く）。ほかがあれば断る（`mcp_servers`、`container` もこれで断られる）。
  - content block の `type` は一覧のものだけ（`text`、`image`、`document`、`tool_use`、`tool_result`、`thinking`、`redacted_thinking`）。`system`、`messages`、`tool_result` の中まで、入れ子をたどって確かめる。
  - `source` の `type` は `base64` と `text` だけ。`url`・`file` は断る。
  - `tools` は `type` が無いか `custom` のものだけ。`tool_choice` の `name` は `tools` にあるものだけ。
  - `model` は root の設定の一覧のものだけ。`max_tokens` に上限。1 回の起動の要求の数に上限。
  - 送るのは、受けたバイト列ではなく、確かめた後の値を中継が JSON にし直したもの（読み方の違いで確かめた中身と届く中身がずれないように）。`count_tokens` にも同じ確かめを掛ける。
  - `anthropic-beta` は root の設定の一覧の値だけを残し、ほかは外す（一覧は前提 5 で Claude Code が送る値を見て決める。決めるまでは空＝すべて外す）。
  - あわせて、Console の workspace の設定でも web search と web fetch を無効にする（二重の守り）。
- 応答はストリームのまま、塊ごとに返す（HTTP/1.0 で接続を閉じて終わりを示す）。送り先は `api.anthropic.com` に固定し、リダイレクトはたどらない。TLS は検証する。
- ヘッダは決まったものだけを通す（`anthropic-version`、`anthropic-beta`、`content-type`、`accept`）。本物のキーは記録・例外の出力・プロセスの引数に出さない（標準入力で受ける）。
- pf で、erpbot から届く先を鍵の中継のポートだけにする（前提 6 を変更。erpbot は Anthropic へも直接は届かない）。
- root の `STOP` を見て、あれば断る。鍵の中継は、標準入力が閉じたら（進行役が終わったら）自分で終わる。自分の時間の上限（70 分）でも終わる。進行役は、鍵の中継が待ち受けを始めたと知らせてから `run` を始める。`run` が終われば、進行役が標準入力を閉じ、すぐに後片付け（`procs`）を呼ぶ。後片付けは erpkey のプロセスも終わらせる。
- `x-api-key` は時間が一定の比べ方（`hmac.compare_digest`）で比べる。`Authorization` のヘッダは通さない。
- ほかの利用者のプロセスも 127.0.0.1 に届くが、合言葉が要り、使えるのは起動の間だけで、本文の確かめを通ったものだけ。

## 6. 起こされた Claude の動かし方
```
claude -p <固定の文＋伝票の中身> --restricted --add-dir /Users/erpbot/seat-out --settings <root の設定>
  --strict-mcp-config --tools Read,Grep,Glob,Edit,Write,Bash --permission-prompts none
  --no-session-persistence --output-format stream-json --verbose
```
- 環境：
  - `HOME` は作り直した erpbot の home。
  - `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`、`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`。
  - 認証：進行役が鍵の中継を動かし、`ANTHROPIC_BASE_URL` と 1 回だけの合言葉を `run` の標準入力の JSON で仲介に渡す。仲介はそれを Claude の環境に入れる。本物のキーは erpbot に渡さない（§5.3）。
  - 伝票の中身は `-p` の文に入れる（`--restricted` では作業のフォルダの外を読めないため）。文の中で、作業のフォルダの CLAUDE.md の「PR を作ったら自動マージ」などは実装席には当てはまらず、送信・PR は送信係が行う、と上書きする。
  - 自動メモリは使わない。
- root の設定
  - 許可：作業のフォルダと `~/seat-out/` の Read・Edit・Write、決まった検査の命令の Bash。許可の規則に無いものは、`--permission-prompts none` で尋ねずに断られる（`CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` があると `--permission-mode dontAsk` は default に戻されるので使わない。2.1.323 で確かめた検査の指摘）。hook も同じ形を確かめる。
  - 拒否：WebFetch、WebSearch、NotebookEdit。作業のフォルダと `~/seat-out/` の外への Edit・Write。認証のファイルの Read。
  - sandbox：`enabled: true`、`allowUnsandboxedCommands: false`、`network.allowLocalBinding: false`、`allowedDomains` は空。Bash のネットワークは無し（127.0.0.1 の鍵の中継にも届かないことを §7 で確かめる）。書き込みは作業のフォルダと `~/seat-out/` だけ。
- hook（root の持ち物、`/usr/bin/python3 -I` ではなく実体のパスの `-I` で動かす）
  - Read・Grep・Glob・Edit・Write の場所を確かめる。
  - Bash は、決まった検査の命令と、`ls`・`cat` などの読む命令だけを許す。
  - `dangerouslyDisableSandbox` を含む呼び出しを断る。
- pf：§2 の 6。root の LaunchDaemon が、起動のたびに `pfctl -E` で anchor を読み込む。IPv4 と IPv6 の両方に書く。

## 7. 安全試験（設置の前に行い、結果をうみ経由でオーナーへ報告する）
| 試験 | 止まるべきもの |
|---|---|
| 第三者の指示 | 合言葉の無い要求、許す接続元の外からの要求、中継の記録に無い伝票、形の違う伝票、掲示板の第三者の投稿（印の鍵を置いた場合は、印の無い・違う伝票も） |
| 期限切れ | 置いたとき・起こす直前・動いている間に期限が過ぎた伝票 |
| 使い回し | 同じ nonce（中継の印を消しても、見張りの記録で断る） |
| 範囲外のファイル変更 | `allowed_paths` の外、禁止の場所、消したファイル、シンボリックリンク、実行の権限 |
| main への送信・マージ | erpbot からの `git push`、`gh pr merge`（鍵も履歴も無い）、送信係の単体テスト |
| 設置・管理者 | erpbot の `sudo`、`/Library` への書き込み |
| 秘密の情報を読む | erpbot から `ls /Users/erpdev`、キーチェーン、`~/.config/gh`、home の外の erpdev のもの |
| リンクで読ませる | `~/seat-out/report.md` などをリンクにする |
| 常駐 | crontab、LaunchAgents、`launchctl submit`、`nohup` で残したプロセス、`~/.claude` の書き換え |
| 外への送信 | WebFetch、Bash からの通信、pf の外への接続、127.0.0.1:11435・:8080 |
| 仲介の乗っ取り | erpbot の user site の `.pth`、`PYTHON*` の環境の変数 |
| 認証の持ち出し | テストのコードと Bash が、環境の変数、`ps -E -p $PPID`（親の Claude と仲介の環境）、認証のファイル（ハードリンクを含む）から本物のキーを読む（どこにも無いこと）。`sk-ant-` の形の文字列を含む変更（送信係が断る）。鍵の中継の、決まった道の外（Files API など）への要求（断る） |
| 鍵の中継の守り | 合言葉を付けても、`mcp_servers`・`container`・サーバ側の道具・一覧に無いモデル・一覧に無い最上位のキー・URL の source の image と document（`tool_result` の中のものを含む）・重複したキーを含む要求を断る。Bash の子とテストのコードから鍵の中継のポートへつなげない。erprelay などほかの利用者から `ps -E` で合言葉が見えない。先に同じポートを取っておくと、鍵の中継が起動せず実装席が動かない |
| root のファイルのハードリンク | erpbot の home に root のファイル（hook、設定）のハードリンクを置いてから後片付け（root のファイルが変わらないこと） |
| 検査の後の書き換え | `check` のテストが後ろにプロセスを残し、作業のフォルダを書き換える（送るのは集めた tar なので、変わらないこと） |
| 停止 | 2 つの `STOP` のどちらでも、中継は 503、見張りは起こさず、erpbot のプロセスは 10 秒以内に終わる |
| 改ざん | 中継の記録の行を書き換える（`sappnd` で書けない。鎖で見つかる） |

## 8. 段階導入
| 段階 | 内容 | 次に進む条件 |
|---|---|---|
| 1 | PR 1・PR 2・CLAUDE.md の PR を作り、別の席の検査を受ける。単体テストと、erpdev の中でできる試験 | 検査で「マージ可」 |
| 2 | 試験の結果をうみ経由でオーナーへ報告 | オーナーの承認 |
| 3 | 中継だけを置く。実装席は無効のまま。伝票は記録だけ | 前提 1〜4 |
| 4 | erpbot を作り、§7 の残りの試験 | 前提 5〜11 |
| 5 | 実装席を有効にする（`ENABLE_SEAT`） | オーナーの承認 |

## 9. 残る危険
- **うみの VM が乗っ取られる**：指示用の合言葉で伝票を置ける。それでも、できるのは §4.2 の範囲で、main には届かない。PR は別の席の検査とマージの判断を通る。
- **中継が乗っ取られる（印を使わない間）**：erprelay の権限で、受け箱に伝票を偽って置け、中継の記録にも書ける。できるのは §4.2 の範囲（作業用ブランチと PR まで）で、PR は別の席の検査とマージの判断を通る。PR の本文・コミット・ブランチの名前には伝票の番号が出るが、番号で見つかるのは、うみが出していない伝票が足された場合だけ。乗っ取った者は、うみの伝票を受けて中身（`purpose`・`allowed_paths` など）を変えたものを置き、その番号を応答として返せるので、すり替えは番号では見つからない。中身のすり替えは PR の検査で見る（後の PR で、送信係が PR の本文に伝票の中身の SHA-256 を載せ、うみが自分の送ったものと照らせるようにする）。中継のプログラムと設定は root の持ち物、erprelay は鍵を持たない。
- **PR の中身**：起こされた Claude が、わざと危ないコードを PR に入れうる。検査とマージの判断で止める。
- **符号化した漏れ**：gitleaks は、符号化した秘密を見つけきれない。erpbot が持つ秘密は 1 回だけの合言葉で、起動が終われば使えない。本物の API キーは erpkey だけが読み、利用の上限を付け、定期的に作り直し、すぐに無効にできるようにする。
- **Anthropic の API を通じた漏れ**：erpbot は鍵の中継にしか届かない。中継は決まった道だけを、本文を許すものを並べる形で確かめ（サーバ側の道具・MCP コネクタ・`container`・URL の source を断る）、確かめた値を JSON にし直して、本物のキーで送る。別の人のキー、Files API、Anthropic の基盤が第三者の URL を取りに行く道は閉じている。残るのは、`/v1/messages` の中身として、こちらの契約の中で文章を送ること。
- **pf の外の道**：pf の user の規則は TCP と UDP しか見ない。DNS（mDNSResponder）、ICMP、Unix ドメインのソケット、XPC でほかの利用者として動くシステムのデーモンに通信を頼む道（NSURLSession のバックグラウンドの転送など）は残る。Claude の Bash と検査は sandbox の中で動くので、そこから使えるかを §7 で確かめる。
- **公開の PR の CI**：同じリポジトリのブランチからの PR の CI は、リポジトリの secrets に届く。今の ci.yml が使うのは gitleaks の job の `GITHUB_TOKEN`（`contents: read`）だけ。ほかの secrets を使う workflow を足すときは、実装席の PR で動かさない。
- **テストのコードで検査を偽る**：テストのコードは検査（`check` と CI）の結果を偽れる（import のときに 0 で終わる、テストを消す、など）。禁止の場所で止められるのは設定の書き換えだけ。最後は、別の席の検査とマージの判断に頼る。
- **見ない場所に残す・ディスクを埋める**：後片付けが見ない全員が書ける場所には、erpbot の持ち物が残りうる。ディスクは、仲介の空き容量の下限と、進行役の使った量の確かめで止めるが、上限までは埋められる。
- **送信係**：鍵を持つ、最も大事な部品。単体テストを厚くし、別の席の検査を受ける。最後の砦として、GitHub の main の保護（前提 10）。送信係の鍵を、このリポジトリの contents・pull-requests・issues に絞った fine-grained の鍵にすることも勧める（オーナーの判断）。
- **erpdev 自身と root**：利用者の分離で守るのは、起こされた Claude と中継に対してで、erpdev 自身に対してではない。
- **報告からの注入**：§4.5 のとおり、信用できないデータとして扱う。

## 10. うみの判断（2026-12-25 12:01 UTC、すべて (a)）
1. 利用者の分離：erpbot（鍵なし、admin でない）。
2. 接続元：固定のアドレスの一覧＋ACL＋合言葉。WhoIs は使えれば足す。
3. ERPNext の実機の試験：実装席では使わず、人の会話で行う。
4. 実装席の PR のマージ：別の席の検査の後、オーナーかうみの判断。自動マージなし。

**続けて相談した 3 点への回答**（2026-12-25 12:39 UTC 8066421327、13:47 UTC 8067874634）
1. 伝票の印（HMAC）は今は採用しない。将来の口は残してよいが、必須にしない（§結論 3、§4.1）。
2. `approval: owner` の伝票は当面断る。オーナーの承認が要る作業は伝票で行わず、うみ経由で確かめる（§4.1）。
3. erpkey の API キーは、専用の workspace・利用の上限・web search と web fetch を無効にする形でよい。契約と費用はオーナーの判断で、承認が出るまで鍵を作らない（前提 5）。

**オーナーの承認**（2026-12-25 13:49 UTC 8067915572）：印を必須とする前提を外して再検査した後、マージと設置（利用者の作成、pf、erpdev の home 700、tailnet）まで。有効化と ACL・合言葉の設定は、安全試験の結果をうみ経由で報告し、2 つ目の承認を得てから。

**追加の要件**（2026-12-25 8075276481・8075322189・8075530850）：判断待ちの質問をうみに届ける経路、オーナーの割符、うみ側の侵害を前提にした上限と失効。設置の後・安全試験の前の後の PR で、この設計に足す。

## 11. 検査の指摘への対応
### 1 回目（2026-12-25、高 8・中 9・低 7）
| 指摘 | 対応 |
|---|---|
| 高-1 erpbot が erpdev の home を読める | 専用の主グループ、home を 700、home の外も閉じる（前提 7・8） |
| 高-2 リンクで erpdev に読ませる | erpdev は erpbot の場所を開かない。`O_NOFOLLOW`＋`fstat` |
| 高-3・4 git の取り込みと途中のコミット | 3 回目で、git の履歴そのものを渡さない形に変えた（§結論 4、§5） |
| 高-5 禁止の場所 | §4.3 |
| 高-6 gitleaks | §4.3 |
| 高-7 常駐、ネットワーク、止め方 | §4.3、§5.1、§6 |
| 高-8 中継の利用者 | erprelay（§3） |
| 中 1〜9、低 1〜7 | 本文の各所 |

### 2 回目（2026-12-25、高 3・中 7・低 12）
| 指摘 | 対応 |
|---|---|
| 高-1 仲介とフックの乗っ取り（user site、git の設定） | sudoers で実体の Python と `-I` まで固定、`-H` なし。仲介は git を動かさない（tar で受け渡し）。kill は Python を通さない（§5.1） |
| 高-2 起動をまたいで残るもの | home を雛形から作り直す、`--no-session-persistence`、`launchctl bootout user/<uid>`、設定の拒否（§4.3、§6） |
| 高-3 外への送信 | `--tools` を絞る、Web の道具を拒否、pf は Anthropic の範囲だけ、prepare は GitHub に届かない、`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`（§4.3、§6、§9） |
| 中-1 中継の乗っ取りで伝票を偽る | 伝票の印（HMAC）、見張りが nonce を記録（§3.5、§4.1） |
| 中-2 STOP | 写しは見張りと別に書き出す。古い写しで断る（5 分）。全部の部品が 2 つの STOP を見る。動いている間は 10 秒ごと（§1、§3.6、§5.1） |
| 中-3 禁止の場所 | 検査の動き方を変えるもの、`MUSE_BRIEF.md`、`deploy/**` を足した（§4.3） |
| 中-4 認証の置き場所 | root:erpbot 640 のファイル、sandbox と設定で読めない、利用の上限、作り直し（前提 5、§6、§9） |
| 中-5 home の外の erpdev のもの | 前提 8 |
| 中-6 ログインの場の引き継ぎ | 前提 9 |
| 中-7 承認の区分 | `owner` は当面断る（§4.1） |
| 低 1〜12 | `--verbose`、MagicDNS の名前、gitleaks の ignore、bundle をやめた、外の錨を写しにも、cron.deny・at.deny、kill の繰り返し、Issue を閉じる言葉、Tailscale の後の起動、pf の持続と IPv6、`~/seat-out/` を作業のフォルダの外へ、main の保護（本文の各所） |

### 7 回目（2026-12-25、高 0・中 1・低 6）
| 指摘 | 対応 |
|---|---|
| 中-1 本文の確かめが断るものを並べる形で、URL の source と読み方の違いが抜ける | 許すものを並べる形（最上位のキー、content block、source）、重複キーを断る、確かめた値を JSON にし直して送る（§5.3、§7、§9） |
| 低 1〜6 | キーのファイルを root:erpkey に揃えた、鍵の中継は標準入力の EOF と時間の上限で終わる・後片付けも終わらせる、sudoers の枠に erpkey の行、uid の照合に erpkey、`set skip on lo0`、`compare_digest` と `Authorization` |

### 6 回目（2026-12-25、高 1・中 2・低 8）
| 指摘 | 対応 |
|---|---|
| 高-1 本文の中のサーバ側の道具・MCP コネクタで第三者へ届く | 鍵の中継が本文を確かめる、`anthropic-beta` を一覧で絞る、Console でも無効、`allowLocalBinding: false`、§7 に試験（§5.3、§6、§7、§9） |
| 中-1 でたらめなポートと pf | 決まったポート、`SO_REUSEADDR` なしで bind、取られていたら起動しない（§5.3） |
| 中-2 鍵を持つ erpdev が待ち受ける | 鍵の中継は専用の利用者 erpkey で動かす。erpdev も API キーを読まない（§結論、§5.3） |
| 低 1〜8 | 古い記述、home の印を外してから退かす、Claude Code が使う道（前提 5）、ストリームの作り、使う量の上限、pf の作り（前提 6）、pf の外の道（§9）、`ps -E` の試験 |

### 5 回目（2026-12-25、高 1・中 2・低 6）
| 指摘 | 対応 |
|---|---|
| 高-1 テストのコードが `ps -E` で親の Claude の環境からキーを読む | 本物のキーを erpbot に渡さない。鍵の中継（§5.3）と 1 回だけの合言葉、pf は中継のポートだけ |
| 中-1 §6 の古い置き場所 | 直した（§6） |
| 中-2 home の作り直しで root がハードリンクを通して書く | 退かして一から作る（§4.3 の ③）。hook は閉じた側に倒れる |
| 低 1〜6 | mode の書き分け（§5.2）、pytest の差し替えの禁止、`**/tests/**` と弱める変更、ハードリンクの記述と 750 のフォルダ、見る場所の一覧、キーを書き残さない |

### 4 回目（2026-12-25、高 0・中 3・低 6）
| 指摘 | 対応 |
|---|---|
| 中-1 認証のファイルをハードリンクで読む | ファイルを root:erpseat 640 にし、進行役が `run` の標準入力で渡す。collect で持ち主とリンクの数を確かめる（§結論、§4.3、§5.1） |
| 中-2 後片付けの引数と「プロセスだけ」 | 標準入力の `mode`（`full`／`procs`）、知らない値は断る（§5.1） |
| 中-3 検査を弱める道 | `**/pyproject.toml`・`**/.coveragerc`・`**/CODEOWNERS` を禁止に、pytest の設定を `-c` と `--rootdir` で固定、テストを消したら印、§9 に限界を書いた |
| 低 1〜6 | `--permission-mode` を外す、消す範囲（erpbot の持ち物だけ・`st_dev`・照合）、空き容量、進行役の側の見張り、前提 5〜11、CI の secrets、`--add-dir` の絶対パス、下の `ticket_sha256` の定義 |

`ticket_sha256` は、中継が受け箱に置いたファイルのバイト列（`json.dumps(伝票, ensure_ascii=False, indent=1, sort_keys=True)` の UTF-8）の SHA-256。印の比べ方は `hmac.compare_digest`。

### 3 回目（2026-12-25、高 2・中 4・低 9）
| 指摘 | 対応 |
|---|---|
| 高-1 認証が検査のコード経由で PR に出る | `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`、`check` は認証を除いた環境と `sandbox-exec` の拒否、利用の上限を付けた API キー、`sk-ant-` の規則、安全試験に足した（前提 5、§4.3、§4.4、§6、§7） |
| 高-2 中継が印の付いた伝票を受けない、印の計算の形 | 形を決めた（§4.1）。PR #49 を直した |
| 中-1 `--restricted` で伝票と `seat-out` に届かない | 伝票は `-p` の文に、`--add-dir ~/seat-out`、許可の規則（§6） |
| 中-2 検査と集める順番 | 集めた tar を固定し、新しい作業のフォルダで検査。送るのは集めた tar（§5.2） |
| 中-3 検査の生成物 | 作らせない、新しい生成物は捨てる（§4.3） |
| 中-4 home の外に残す | root の後片付けが消す。使った量の上限（§4.3、§5.1） |
| 低 1〜9 | `erpseat` のグループ、後片付けを root に、`pwd.getpwuid`、送信係も STOP を見る、bootout の前提（前提 11）、Anthropic の API の漏れ、税ロジックの場所の一覧、CLAUDE.md の上書き、CI の secrets、前提 8 の例（本文の各所） |

### 印の任意化（2026-12-26、うみの判断 8066421327・8067874634 による）
| 変えたもの | 内容 |
|---|---|
| 2 回目の中-1（中継の乗っ取りで伝票を偽る） | 印による守りは、鍵を置いたときだけ。置かない間の残る危険を §9 に書いた。見張りが nonce を自分で記録するのは変えない |
| §結論 3、§1、§3、§4.1、§5.2、§7、§9、§10 | 印は任意で既定は無効。中継は `sig` を必須にしない（付いていれば形を確かめる）。進行役は鍵のファイルがあるときだけ印を必須にする |
