# Zero-Tap サインイン デモ

*[English](README.md) | 日本語*

Android の [Restore Credentials API](https://developer.android.com/identity/sign-in/restore-credentials)
を使って、**端末移行をまたいだZero-Tap サインイン**を実際に動かすデモです。

## Windows で端末 A から端末 B への移行を再現する

パスワードを入力するのは端末 A の初回だけです。A で登録した **Restore Key** を未サインインの端末 B に復元し、B に **「Zero-Tapでサインインしました」** と表示されることを確認します。Passkey の登録は不要です。

### 1. 新しい PC にクローンしてサーバーを起動する

Windows に **Git、Docker Desktop（Linux コンテナー）、Android Studio** を用意します。サーバーは Docker 内で動作します。Android Studio はこのプロジェクトの Android Gradle Plugin 9.2.1 に対応する版（Quail 1 以降）を使います。[Android Studio の互換表](https://developer.android.com/build/releases/about-agp)

Docker Desktop を起動し、PowerShell で実行します。

```powershell
git clone https://github.com/taiki-itokawa/android-zero-tap-sign-in-demo.git
cd android-zero-tap-sign-in-demo
.\start-demo.cmd
```

Git を使わない場合は、GitHub の **Code → Download ZIP** で展開し、`compose.yaml` があるフォルダーで `.\start-demo.cmd` を実行します。

**`Ready: https://…trycloudflare.com/healthz` が出たら準備完了です。** この PC 用の HTTPS トンネルが起動し、同じホスト名がサーバーと Android ビルドに自動設定されます。端末 B の確認が終わるまで、Docker Desktop とトンネルを起動したままにします。トンネルの稼働中は公開 URL からデモ API にアクセスできます。

### 2. エミュレーター A・B を用意する

1. Android Studio の **Open** でリポジトリ内の **`android` フォルダー**を開き、Gradle の同期を完了させます。SDK のインストールを求められたら、**SDK Manager** でビルド用の **Android SDK Platform 37**、**Android Emulator**、**Android SDK Platform-Tools** をインストールします。
2. **Device Manager → Create Virtual Device** で Pixel を選び、**API 35 の Google Play システムイメージ**で独立した仮想端末を2台作成します。名前は例として `ZeroTap_API35`（端末 A・移行元）、`ZeroTap_New_API35`（端末 B・移行先）とします。Google Play 開発者サービスの必要バージョンコードは `242200000` 以上です。[Google の Restore Credentials テスト手順](https://developer.android.com/identity/sign-in/test-restore-credentials)
3. 両方を起動します。**先に端末 B** を Android Studio の実行先に選び、**▶ Run** でアプリをインストールします。サインイン画面が出たら何も入力せずに進みます。以前の検証で B がサインイン済みなら、**A で次の手順を始める前に** B でサインアウトします。

### 3. 端末 A で Restore Key を登録し、バックアップを取る

1. 実行先を **端末 A** に切り替え、**▶ Run** を押します。画面上部の「リライング パーティー」に、手順1で発行されたホスト名が表示されます。
2. 初期入力されている `demo` / `demo-password` で **サインイン** を押します。
3. Restore Key カードが **「登録済み」**、サーバー保持数が **「Restore Key 1 個」**になるまで待ちます。「キー」に表示された ID の先頭部分を控えます。バックアップ欄が「この端末のみ」でも、今回の端末間移行は検証できます。
4. Android Studio の **Running Devices** で **端末 A** を選び、ツールバーの **Backup App Data** を開きます。対象に `com.github.jmatsu.zerotap`、方式に **Device to Device** を指定し、PC に保存します（例 `ZeroTap-A.backup`）。

バックアップ後も A はサインインしたままにします。サインアウトや「Restore Keyを作り直す」を実行すると、保存したキーが失効します。

### 4. 端末 B に復元し、Zero-Tap サインインを確認する

**Running Devices** で **端末 B** に切り替え、**Restore App Data** を選びます。手順3で保存したファイルを指定し、復元完了後に B でアプリを開きます。**B の「サインイン」ボタンは押しません。**

| B の画面で見る箇所 | 成功時の表示 |
| --- | --- |
| サインイン結果 | パスワード入力や生体認証を求められず、**「Zero-Tapでサインインしました」**、**「demo としてサインイン中」** と表示される |
| 成功バナーの「使用したキー」 | A で控えた ID の先頭部分と一致する |
| Restore Key カード | **「登録済み」**、**「Restore Key 1 個」**。現在のキーの ID は A で控えたものと異なる |

B は A のキーを一度使ってサインインし、次の移行用に新しいキーを登録します。サーバー側でも照合する場合は、リポジトリ直下の PowerShell で次を実行します。

```powershell
@'
import os, sqlite3
db = sqlite3.connect(os.environ["DB_PATH"])
user = db.execute("SELECT id FROM users WHERE username = ?", ("demo",)).fetchone()
print("method:", db.execute("SELECT method FROM sessions WHERE user_id = ? ORDER BY issued_at DESC LIMIT 1", user).fetchone()[0])
print("active keys:", db.execute("SELECT substr(id, 1, 12) FROM credentials WHERE user_id = ? AND kind = 'restore'", user).fetchall())
'@ | docker compose exec -T backend python -
```

期待値は `method: restore` と、B の Restore Key カードに対応する ID が1件です。

### 再試行と終了

- **`Unable to resolve host` が出る**場合は、リポジトリ直下で `.\start-demo.cmd` を再実行します。ホスト名が変わった場合は、両端末で **▶ Run** を実行して接続先を更新し、A で再度サインインして新しいバックアップを取ります。
- **B がサインイン画面に戻る**場合は、A でキーが「登録済み」になった後に作成した **Device to Device** ファイルを選んだか確認します。成功済みのテストを A → B の順で繰り返すときは、先に B でサインアウトし、A で「Restore Keyを作り直す」を押して新しいバックアップを取ります。
- **終了**するときはリポジトリ直下で `docker compose --profile tunnel down` を実行します。SQLite のデータは名前付きボリュームに残ります。[バックアップ方式の違い](docs/device-to-device-backup-test.ja.md)・[実機での移行](docs/device-migration-test.ja.md)

以下は移植元の画面による端末移行の例です。

| インストール直後 | パスワードでサインインした後 | Restore Key による Zero-Tap Sign-In |
| --- | --- | --- |
| <img src="assets/sign-in-screen.png" width="320" alt="サインイン画面。フローログに Restore Key なしと表示されている"> | <img src="assets/signed-in-screen.png" width="320" alt="サインイン済み画面。Restore Key が登録され、暗号化クラウドバックアップの対象になっている"> | <img src="assets/zero-tap-sign-in-from-backup.gif" width="320"> |
| この端末に Restore Key がないので通常のサインイン | プロンプトなしで Restore Key を登録済み、サーバーも保持している | ユーザー操作なしでサインインが完了する |

## 仕組み

```mermaid
sequenceDiagram
    participant A as 端末 A
    participant S as バックエンド (Python)
    participant B as 端末 B

    A->>S: POST /api/login/password
    S-->>A: セッション トークン
    A->>S: POST /api/restore/register/begin
    S-->>A: PublicKeyCredentialCreationOptionsJSON
    Note over A: CreateRestoreCredentialRequest<br/>(UI は表示されない)
    A->>S: POST /api/restore/register/finish
    Note over S: kind=restore として保存

    Note over A,B: 端末間移行またはクラウド バックアップからの復元

    Note over B: アプリ起動 (または BackupAgent.onRestoreFinished)
    B->>S: POST /api/restore/login/begin
    S-->>B: PublicKeyCredentialRequestOptionsJSON
    Note over B: GetRestoreCredentialOption<br/>(UI は表示されない)
    B->>S: POST /api/restore/login/finish
    Note over S: アサーションを検証したうえで<br/>Restore Keyを削除
    S-->>B: セッション トークン (method=restore)
    B->>S: POST /api/restore/register/begin
    Note over B: 次の移行に備えて新しいRestore Keyを作成
```

- Restore Key は端末移行後に利用できる WebAuthn クレデンシャルです。
- 違いは 2 点
  - **ユーザー操作がない**
    - Zero-Tapのアサーションは User Present フラグも User Verified フラグも持たないため、
    [`backend/ceremonies.py`](backend/ceremonies.py) の復元パスはこれらを要求しない
  - **使い捨て**
    - `POST /api/restore/login/finish` が成功すると、サーバーは使用済みのキーを削除します。同じバックアップをもう一度復元しても、そのキーでサインインすることはできません。

## リポジトリ構成

```
backend/                  Python サーバー（Flask、WebAuthn、SQLite）。移植元の Go 実装も収録
compose.yaml              バックエンドと任意の HTTPS トンネルの起動設定
android/                  Kotlin アプリ: Jetpack Compose UI、Credential Manager、BackupAgent
android/debug.keystore    リポジトリに含めた署名鍵 (証明書が固定 → デフォルトの fingerprint がそのまま使える)
scripts/                  バックアップ テストに必要な 2 台のエミュレーターを作成する
docs/                     移行のテスト手順
```

## ローカル API の確認

バックエンドだけを起動するには `docker compose up --build -d --wait backend`、自動テストには `docker compose run --rm backend python -m unittest -v` を使います。次の例ではパスワード認証のセッションが発行されるため、端末 B のセッション種別を確認し終えてから実行してください。

```powershell
$api = 'http://localhost:8080'
$session = Invoke-RestMethod "$api/api/login/password" -Method Post -ContentType 'application/json' -Body '{"username":"demo","password":"demo-password"}'
Invoke-RestMethod "$api/api/me" -Headers @{Authorization = "Bearer $($session.token)"}
```

## 設定

### バックエンド (環境変数)

| 変数 | デフォルト | 意味 |
| --- | --- | --- |
| `PORT` | `8080` | Windows 側の公開ポート。変更後は Compose を再実行 |
| `ADDR` | `:8080` | コンテナー内の待ち受けアドレス |
| `DB_PATH` | `/data/zerotap.db`（Docker） | SQLite ファイル。単体起動時は `zerotap.db` |
| `RP_ID` | `localhost` | WebAuthn の Relying Party ID。アプリが通信するホスト名と一致させる |
| `RP_NAME` | `Zero-Tap Sign-In Demo` | クレデンシャル UI に表示される名前 |
| `ANDROID_PACKAGE_NAME` | `com.github.jmatsu.zerotap` | asset links ステートメントに載せるパッケージ名 |
| `ANDROID_CERT_FINGERPRINTS` | `android/debug.keystore` の fingerprint | 署名証明書の SHA-256 (コロン区切り 16 進、カンマ区切り)。ここから `android:apk-key-hash:` オリジンを導出する |
| `EXTRA_ORIGINS` | *(空)* | 追加で許可する `clientDataJSON` のオリジン |
| `RESTORE_REQUIRE_USER_PRESENCE` | `false` | `true` にすると復元アサーションにも User Present フラグを要求する |
| `SEED_DEMO_USER` | `demo:demo-password` | 起動時に作成するアカウント。`off`、`none`、`-` で無効化 |

### アプリ (Gradle プロパティ)

| プロパティ | デフォルト | 意味 |
| --- | --- | --- |
| `zerotap.rpId` | `localhost` | Relying Party ID 兼、アプリが呼ぶ `https://<rpId>` のホスト |
| `zerotap.demoUsername` | `demo` | サインイン フォームの初期値。`SEED_DEMO_USER` と揃えること |
| `zerotap.demoPassword` | `demo-password` | サインイン フォームの初期値。両方を空にすると空欄で表示される |

## API

| エンドポイント | 認証 | 用途 |
| --- | --- | --- |
| `POST /api/signup` | — | アカウント作成 |
| `POST /api/login/password` | — | パスワード サインイン |
| `GET /api/me` | Bearer | アカウントとクレデンシャルの概要 |
| `POST /api/logout` | Bearer | セッションを破棄 |
| `POST /api/restore/register/{begin,finish}` | Bearer | Restore Keyの登録 |
| `POST /api/restore/login/{begin,finish}` | — | **Zero-Tap サインイン。キーを失効させる** |
| `POST /api/restore/revoke` | Bearer | サインアウト時にRestore Keyを破棄 |
| `GET /.well-known/assetlinks.json` | — | Digital Asset Links ステートメント |

- `begin` は `{"ceremonyId", "requestJson"}` を返し、`requestJson` はそのまま Credential Manager に渡せる形式(WebAuthn のオプション オブジェクト)
- `finish` は `{"ceremonyId", "credential"}` を受け取る
  - `credential` は Credential Manager が生成したレスポンス JSON
