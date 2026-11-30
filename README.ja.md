# Zero-Tap サインイン デモ

*[English](README.md) | 日本語*

Android の [Restore Credentials API](https://developer.android.com/identity/sign-in/restore-credentials)
を使って、**端末移行をまたいだZero-Tap サインイン**を実際に動かすデモです。

## Windows で Python サーバーを起動する

必要なものは Docker Desktop（Linux コンテナー）だけです。GitHub の **Code → Download ZIP** から取得して展開し、`compose.yaml` があるフォルダーで PowerShell を開きます。

```powershell
docker compose up --build -d --wait
Invoke-RestMethod http://localhost:8080/healthz
```

`ok` が `True` なら起動完了です。次のコマンドでデモアカウントにログインし、ユーザー情報を確認できます。

```powershell
$api = 'http://localhost:8080'
$session = Invoke-RestMethod "$api/api/login/password" -Method Post -ContentType 'application/json' -Body '{"username":"demo","password":"demo-password"}'
Invoke-RestMethod "$api/api/me" -Headers @{Authorization = "Bearer $($session.token)"}
```

停止は `docker compose down` です。アカウントと登録済みの鍵は SQLite の名前付きボリュームに残ります。自動テストは `docker compose run --rm backend python -m unittest -v` で実行できます。

| 方式 | ユーザー操作 |
| --- | --- |
| パスワード | ユーザー名とパスワードを入力 |
| Passkey | 生体認証 / 画面ロックのプロンプト |
| **Restore Key** | **なし** |

シナリオ:

1. 端末 A でサインインする (パスワードまたはPasskey)。
2. アプリが**Restore Key**を background で登録
3. 端末 A から端末 B へ移行
4. 端末 B でアプリを開と、ユーザーの確認なしでサインイン済みになる
  - このときサーバーは使ったRestore Keyを失効させ、アプリはすぐ新しいキーを発行し直すこと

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

- Restore Keyは普通の WebAuthn クレデンシャルで、Passkeyと同じ FIDO ライブラリで検証できる
- 違いは 2 点
  - **ユーザー操作がない**
    - Zero-Tapのアサーションは User Present フラグも User Verified フラグも持たないため、
    [`backend/ceremonies.py`](backend/ceremonies.py) の復元パスはこれらを要求しない
    - Passkeyのパスでは引き続き両方を要求する
  - **使い捨て**
    - `POST /api/restore/login/finish` のように、成功時にクレデンシャルを削除することでバックアップを再度復元しても動作しないようにすうr

## リポジトリ構成

```
backend/                  Python サーバー（Flask、WebAuthn、SQLite）。移植元の Go 実装も収録
compose.yaml              バックエンドと任意の HTTPS トンネルの起動設定
android/                  Kotlin アプリ: Jetpack Compose UI、Credential Manager、BackupAgent
android/debug.keystore    リポジトリに含めた署名鍵 (証明書が固定 → デフォルトの fingerprint がそのまま使える)
scripts/                  バックアップ テストに必要な 2 台のエミュレーターを作成する
docs/                     移行のテスト手順
```

## Android で端末移行を試す場合の前提

- JDK 17 以降と Android SDK
  - 一部スクリプトでは `ANDROID_HOME` が設定されていることを要求
- Android Studio Otter (2025.2.1) 以降
  - バックアップ / 復元ツールが搭載されているため。プロジェクトのAGPをあげろという意味ではない
- Android 9 以降の実機 2 台、または **Google Play** システム イメージ (`google_apis_playstore`) の
  エミュレーター 2 台で、Google Play services 24220000 以降
  - [エミュレーターのセットアップ](docs/emulator-setup.ja.md)を参照
- 公開 HTTPS ホスト名。下記の手順では Docker でトンネルを起動する。
  - Credential Manager は [Digital Asset Links](https://developers.google.com/digital-asset-links) を HTTPS 経由でしか検証できないため

## セットアップ

### 1. Android 用の HTTPS トンネルを起動する

```powershell
docker compose --profile tunnel up -d
docker compose logs tunnel
```

### 2. バックエンドに公開ホスト名を設定する

ログに表示された `https://…trycloudflare.com` のホスト名を指定します。トンネルの起動中はデモ API がインターネットからアクセス可能になります。終了時は `docker compose --profile tunnel down` で停止します。

```powershell
$env:RP_ID = 'example.trycloudflare.com'
docker compose up -d --wait backend
Invoke-RestMethod "https://$env:RP_ID/.well-known/assetlinks.json"
```

### 3. アプリをインストールする

`zerotap.rpId` はトンネルのホスト名と一致させること

```powershell
cd android
.\gradlew.bat installDebug "-Pzerotap.rpId=$env:RP_ID"
```

> バックエンドは `demo` / `demo-password` を初期投入し、アプリはそれをあらかじめ入力しているので **サインイン**はそのまま動く

### 4. 端末を移行する

- **[端末間 (Device to Device) バックアップ](docs/device-to-device-backup-test.ja.md)**
  — Android Studio が片方の端末をバックアップし、もう一方で復元

  ```console
  $ cd android && ./gradlew createDemoAvds     # zerotap-a と zerotap-b
  ```

- **[実機での移行](docs/device-migration-test.ja.md)** — 実機 2 台と初期化が必要。
  `BackupAgent.onRestoreFinished()` を本来の文脈で動かせる唯一の経路です。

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
| `POST /api/passkey/register/{begin,finish}` | Bearer | Passkeyの登録 |
| `POST /api/passkey/login/{begin,finish}` | — | Discoverable なPasskey サインイン |
| `POST /api/restore/register/{begin,finish}` | Bearer | Restore Keyの登録 |
| `POST /api/restore/login/{begin,finish}` | — | **Zero-Tap サインイン。キーを失効させる** |
| `POST /api/restore/revoke` | Bearer | サインアウト時にRestore Keyを破棄 |
| `GET /.well-known/assetlinks.json` | — | Digital Asset Links ステートメント |

- `begin` は `{"ceremonyId", "requestJson"}` を返し、`requestJson` はそのまま Credential Manager に渡せる形式(WebAuthn のオプション オブジェクト)
- `finish` は `{"ceremonyId", "credential"}` を受け取る
  - `credential` は Credential Manager が生成したレスポンス JSON
