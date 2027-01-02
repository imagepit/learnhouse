# IMAGEPIT版LearnHouseのアーキテクチャ

[IMAGEPIT版の入口](../../IMAGEPIT.md) / [独自仕様](spec.md)

この文書はリポジトリに記録されたCommunity版PoCの構成を説明します。配備先の稼働状態と任意機能の有効化状態は別途確認が必要です。

## システム全体像

```mermaid
flowchart TD
    Browser["受講者・編集者のブラウザー"] --> Access["Cloudflare Access / Google認証"]
    Access --> Ingress["Kubernetes Ingress / learnhouse名前空間"]
    AI["運用担当者の端末のAI"] -->|"MCPの宛先だけ"| Token["Cloudflare Access / 専用のサービストークン"]
    Token --> Ingress
    subgraph App["LearnHouseアプリ Pod / 1 replica"]
        Nginx["Nginx :80"] --> Web["Next.js Web :8000"]
        Nginx --> API["FastAPI :9000"]
        Nginx --> Collab["Hocuspocus Collab :4000"]
        Web --> API
        Collab --> API
    end
    Ingress --> Nginx
    Nginx -.->|設定時のみ /learning-ops/| Ops["学習運営サービス"]
    API -.->|MCPの学習日程| Ops
    Ops -->|読み取り専用API| API
    API --> PG["PostgreSQL 16 / pgvector / PVC"]
    API --> Redis["Redis / PVC"]
    Collab --> Redis
    API --> Content["教材ファイル / PVC"]
    Browser -->|"短命URLで画像取得"| R2["Outline画像原本 / 非公開R2"]
    Browser -->|"任意のプレビュー"| Worker["Cloudflare Worker / Images変換"]
    Worker --> R2
    Outline["Outline公開済み文書・添付メタデータ"] -->|"認証済み読み取り"| Import["Outline教材取り込み"]
    Import -->|"原本のサイズと型を検証"| R2
    Import -->|"教材と画像情報を保存"| API
    PG --> Capture["取得Job / learnhouse名前空間"]
    Content --> Capture
    Capture --> Stage["ステージングPVC"]
    Stage --> DriveJob["転送Job / plane名前空間"]
    DriveJob --> Drive["Googleドライブ / BACKUP/learnhouse"]
```

AIからの操作は、MCPの宛先だけを許可する別のAccessアプリを通ります。LearnHouseでの本人のログインも必要です。条件は[MCPにつながる相手](spec.md#mcpにつながる相手)を参照してください。

画像URLはLearnHouse APIの閲覧権限検査後に発行します。R2とWorkerへの画像リクエストはブラウザーが送信します。取り込みスクリプトはOutlineの公開済み文書と添付メタデータを取得します。

## 学習運営サービスとの分担

LearnHouseは所属と権限、教材、受講、完了・提出・採点の記録を[読み取り専用API](learning-api.md)で返します。学習運営サービスはこのAPIを使い、計画、振り返り、成果の集計、帳票を扱います。LearnHouseのDBには接続しません。退会・匿名化後の記録の整理も学習運営サービスが行います。

APIの入口は `apps/api/src/routers/imagepit_learning.py`、読み取り処理は `apps/api/src/services/imagepit_learning/`、契約の試験は `apps/api/src/tests/services/test_imagepit_learning.py` にあります。鍵は任意のSecret `learning-ops-link` の `service-keys` を1行に1つ記載します。既定のファイルは `/run/secrets/learning-ops-link/service-keys` です。`LEARNHOUSE_LEARNING_OPS_KEY_FILE` で変更できます。要求ごとに読み直すため、切り替え中は新旧の鍵を併記できます。読めないときは401を返します。

`docker/start.sh` は `LEARNHOUSE_LEARNING_OPS_UPSTREAM` にホスト名とポートがあるときだけ、Nginxに `/learning-ops/` の転送を設定します。画面には接続先を渡さず、利用できる設定かどうかだけを渡します。名前の解決は要求時に行い、外からの `X-Learning-Ops-Key` は転送しません。

[MCPの学習日程](spec.md#mcpからグループの学習日程を扱う)では、LearnHouse APIから学習運営サービスへ直接接続します。[日程のクライアント](../../apps/api/src/services/imagepit_learning/schedules.py)は、操作ごとに `LEARNHOUSE_LEARNING_OPS_UPSTREAM` を読み、`http://<ホスト名>:<ポート>/learning-ops/api/` を呼びます。POSTとPUTには接続先のオリジンと `Content-Type: application/json` を付けます。転送先は追わず、応答は要求ごとに10秒で打ち切ります。未設定や停止時も、ほかのMCP操作は利用できます。

LearnHouse APIは、MCPに接続した本人のログイン用アクセストークンを有効期間5分で発行し、`Authorization` で渡します。学習運営サービスは画面と同じく、このトークンにサービス間の鍵を添えてLearnHouseの読み取り専用APIに所属と権限を問い合わせます。登録・変更にはMCPでの本人の承認も必要です。承認後の実行時にも権限を確認します。

### 学習運営と採点のサービスを使わない構成

`LEARNHOUSE_LEARNING_OPS_UPSTREAM` と `LEARNHOUSE_EXERCISE_GRADING_URL` を設定せずに、通常どおりLearnHouseのイメージを起動します。画面用の設定は不要です。

- 学習運営を使わない場合、学習計画、振り返り、成果レポート、学習日程、学習記録、成績表と帳票の出力は利用できません。小見出しの閲覧記録も送りません。受講、進捗、修了条件の設定は使えます。
- 採点サービスを使わない場合、JavaのZIPと実行が必要なコード穴埋めは提出後に採点待ちになり、講師が採点します。確認クイズや文字の一致で決まる問題はLearnHouseが自動採点します。

## 技術スタック・コンポーネント

| コンポーネント | 実在パス・根拠 | 技術・役割 |
| --- | --- | --- |
| API | [apps/api/pyproject.toml](../../apps/api/pyproject.toml)、[app.py](../../apps/api/app.py) | Python 3.14.7、FastAPI、SQLModel、SQLAlchemy、Alembic。教材、受講、提出・採点、権限、画像認可 |
| Web | [apps/web/package.json](../../apps/web/package.json) | Next.js 16系、React 19、TypeScript、Tailwind CSS、Tiptap。受講・編集・管理画面 |
| 共同編集 | [apps/collab/package.json](../../apps/collab/package.json)、[サーバー](../../apps/collab/src/index.ts) | Hocuspocus、Yjs、WebSocket。教材とボードの編集同期 |
| 画像変換 | [apps/outline-image-worker/worker.mjs](../../apps/outline-image-worker/worker.mjs)、[設定](../../apps/outline-image-worker/wrangler.toml) | Cloudflare Worker、R2 binding、Images binding。PNG・JPEGをWebPへ変換 |
| 開発・セルフホストCLI | [apps/cli/README.md](../../apps/cli/README.md) | Node.js、Commander。開発環境やDocker環境の管理 |
| 外部アプリ用部品 | [SDK](../../packages/sdk/README.md)、[React](../../packages/react/README.md)、[Vue](../../packages/vue/README.md) | `packages/sdk`、`packages/react`、`packages/vue`にAPIクライアントと教材表示を配置 |
| ドキュメントサイト | [docs/package.json](../package.json)、[読み込み設定](../source.config.ts) | Next.js、Fumadocs。上流の記事は`docs/content/`から取得 |
| 統合イメージ | [Dockerfile](../../Dockerfile)、[起動スクリプト](../../docker/start.sh)、[Nginx設定](../../docker/nginx.conf) | Web・API・CollabをPM2で起動し、Nginxが同一オリジンで振り分け |

Nginxは`/api/auth`をWeb、`/api/v1`と`/content`をAPI、`/collab`を共同編集サーバーへ転送します。サーバー側認証では`LEARNHOUSE_INTERNAL_API_URL`を使って内部APIへ接続します。

## データストア・外部連携

| 保存先・連携先 | 保存内容・用途 | 根拠 |
| --- | --- | --- |
| PostgreSQL 16・pgvector | コース、教材本文、利用者、受講、課題、提出、成績。専用PVCを使用 | [PostgreSQLマニフェスト](../../deploy/k8s/postgres.yaml)、[DB初期化](../../apps/api/src/core/events/database.py) |
| Redis | セッション失効情報などの一時データとキャッシュ。専用PVCを使用 | [Redisマニフェスト](../../deploy/k8s/redis.yaml)、[認証処理](../../apps/api/src/security/auth.py) |
| 教材用PVC | LearnHouseにアップロードした教材ファイル。アプリでは`/app/api/content`にマウント | [workload.yaml](../../deploy/k8s/workload.yaml) |
| Outline画像メタデータ | アクティビティの `extra_metadata.outline.images` に添付IDとR2オブジェクトの対応を保存 | [画像サービス](../../apps/api/src/services/media/outline_images.py)、[配備手順](../../deploy/README.md) |
| Outline・R2 | 公開済み文書のMarkdownと添付メタデータを教材移行に使用。画像原本は非公開R2に保持 | [コース取り込み](../../deploy/import-outline-course.py) |
| Cloudflare Worker | 任意の画像変換経路。認証済みチケットを検査し、原本のETagごとに変換キャッシュを保持 | [Workerの手順](../../apps/outline-image-worker/README.md) |
| Googleドライブ | DBダンプと教材ファイルの世代別バックアップ | [バックアップ運用](../../deploy/backup/README.md) |

配備設定の教材保存先は`filesystem`です。Outline原本用のR2認証は専用の読み取り権限で用意します。LearnHouseの教材保存先とOutlineの画像保存先は別です。

### 認証とSSOの位置付け

公開URLではCloudflare AccessのGoogle認証を通った後、LearnHouse自身のログインを行います。Accessの認証とLearnHouseのJWT・閲覧権限検査は別々に実施します。[配備手順](../../deploy/README.md)にこのログイン経路が記載されています。

IMAGEPITのworkflowは`LEARNHOUSE_PUBLIC=true`でCommunity版をビルドします。上流の[README](../../README.md)でEnterprise扱いのSSO・複数組織などを、このPoCで利用可能とは扱いません。

## 主要データフロー

### コース配信・学習

ブラウザーは同一オリジンのWebとAPIを通じて、閲覧可能なコースとアクティビティを取得します。APIは認証・権限を検査し、PostgreSQLの教材本文や教材ストレージを返します。レッスン本文はTiptapの構造を使い、IMAGEPIT向けのMarkdownブロックや章リーダーで表示できます。

解答の保存・提出・採点結果と学習進捗はAPI経由でDBに保存します。学習運営サービスが成績表を表示し、企業・開催回別のPDF・CSVを生成します。

### 必須課題による修了判定

成績の読み取りと修了条件の設定は、どちらもコースの更新権限と採点権限を検査します。設定と初回登録・提出はコース行のロックで順序を決めます。`imagepit_course_completion` は必須課題のUUIDと固定日時を保持します。課題だけを削除しても設定が消えないように、課題への連鎖削除は設定しません。必須課題を無効にする編集は保存前に409で拒否します。

旧版で登録済みのコースは履歴を削除する前に同じトランザクションで固定日時を記録します。本人の退会、管理者による登録解除、提出の差し戻しで最後の履歴が消えても固定は残ります。

学習パスの修了を確定するとき、設定コースが含まれる場合に限り、公開中で合格済みの未設定コースを `imagepit_path_legacy_credit` に記録します。主キーはパス、受講者、コースの組み合わせです。パスの再判定、学習者と講師の画面、証明書の一覧と公開検証ではこの記録を参照し、設定コースには最新の修了判定を適用します。未修了の選択コースに履修実績を付けることはありません。

[修了判定サービス](../../apps/api/src/services/courses/imagepit_completion.py)が、公開教材の完了と必須課題の確定成績を受講者・コースごとに一括照合します。成績表、企業別帳票、受講履歴、AIの受講者情報・統計、組織のメンバー画面、スマートグループ、動的コンテンツが同じ判定を使います。履歴の `completion` が未設定のときだけ従来の進捗判定を使います。受講画面では履歴の取得失敗時に修了を表示しません。本人用の課題一覧は採点待ちの表示に使い、取得件数に上限のある一覧から合否を推測しません。

教材完了や確定成績と同じトランザクションで受講状態を更新します。PostgreSQLの `FOR NO KEY UPDATE` は、教材進捗の挿入が外部キー検査で取得する `KEY SHARE` と競合せず、同じ受講の修了判定を順に処理できます。受講中から修了に変わったときに限り、コミット後に計測・監査・本人へのアプリ内通知・Webhookを各1回呼びます。通知には既存の通知サービスとコースの受信設定を使います。送信失敗を記録し、確定した成績を維持します。外部への配送保証や自動再送はありません。

必須課題の参照が壊れた場合は、講師が成績表の「要確認」を確認し、運用担当者が対象コースと元の課題UUIDを照合します。復旧記録を残してバックアップから元の課題と紐付けを復元し、再判定します。条件の解除や別課題への差し替えは行いません。

### 学習運営サービスを表示する枠

[受講者と担当者の入口](spec.md#学習運営サービスとの連携)は、同じオリジンの `/learning-ops/` 以下をタブやダイアログの中に表示します。`ImagepitLearningFrame.tsx` が初回に `embed=1` と画面言語の `lang`、本人の画面では `section` も渡します。計画と成果の切り替え、保存の依頼、成績表の更新には [学習運営サービスとの取り決め](https://github.com/imagepit/learning-ops/blob/main/docs/embedding.md) に沿って `postMessage` を使います。送信先を同じオリジンに限定し、受信時はオリジン、送信元の枠、データの形式を確認します。

枠は通知された中身の高さに合わせます。準備完了時とスクロール・サイズ変更時に、固定メニューや途中のスクロール領域で隠れる部分を除き、見える範囲を枠の上端からの距離で伝えます。列数を画面全体の幅に合わせるため、同じ通知で親の `window.innerWidth` も送ります。

章リーダーは小見出しの表示と移動を `POST /learning-ops/api/sections` で直接通知します。サービスが停止している間、この記録は残りません。教材の完了・提出・採点・修了判定はLearnHouseだけで処理します。

移行前の計画・日程・学習の記録・振り返り・コメントは[5表の定義](../../apps/api/src/db/imagepit_study.py)と移行履歴を残します。[切り替えの前後](../../IMAGEPIT.md#学習運営サービスへの切り替え)に学習運営サービスと照合します。

### Outline連携

[コース取り込みスクリプト](../../deploy/import-outline-course.py) は、公開済みのOutline文書から教材本文を作ります。添付画像のサイズと型をR2で照合した後、既存のアクティビティAPIで本文と画像メタデータを保存し、読み戻します。

更新APIには条件付き書き込みがないため、運用者は照合から読み戻しまで対象教材の編集を止めます。 [取り込み手順](../../deploy/README.md#outlineからコースを取り込む)

### Outline画像の配信

本文の表示範囲に近づいた画像は、WebからAPIへアクティビティ単位で最大32件ずつ認可を要求します。APIは閲覧権限とアクティビティの画像メタデータを検査し、60秒有効のR2署名付きURL、またはWorker向けの暗号化チケットを返します。

変換を有効にした場合、PNG・JPEGのプレビューを640pxまたは1200px以下のWebPに変換します。Workerはチケットを検査してからキャッシュを参照します。SVGなどの形式と拡大表示には原本を使い、変換失敗時もLearnHouse経由で原本へ戻します。受講者への応答は`private, no-store`です。[Workerの手順](../../apps/outline-image-worker/README.md)と[画像配信の仕様](spec.md#outline画像の認可・配信)に詳細があります。

### コードの練習と正式採点

練習ではブラウザーが受講者PCのJudge0へコードと公開テストの標準入力を送り、結果を表示します。従来のCODE課題の採点とCode Playgroundのサーバー実行は共通Judge0設定を使い、Playgroundの提出履歴はLearnHouseのAPIが管理します。 [ローカルJudge0の構築手順](../local-judge0.md)

LearnHouseは設問の版と回答を検証し、空欄や完全一致だけで決まる点数を付けます。実行が必要な穴埋めは、保存したひな型・採点条件・検証済みの回答・配点・組織ID・コースIDを[採点サービス](https://github.com/imagepit/exercise-grading)に送ります。JavaのZIPは、ファイルと採点条件、配点を送ります。版、ソルト、説明文、受講者の氏名やメールアドレスは要求に含めません。コードの復元、ZIPの検査、Judge0との通信、結果の集計は採点サービスが担当します。

[採点クライアント](../../apps/api/src/services/courses/activities/exercise_grading.py)は採点ごとに接続先と鍵を読みます。接続は3秒、応答は穴埋め50秒、ZIP 80秒、応答本文は64 KiBまでです。接続できなかった場合だけ最大2回再試行します。未設定、通信失敗、不正な応答、範囲外の点数は採点待ちにします。[設定と切り戻し](../../deploy/README.md#演習の正式採点)

ZIPは提出の登録に成功したときだけ採点します。待機中はDBの接続とロックを解放し、書き戻す直前に行をロックし直します。提出の状態、試行番号、ファイルが変わった場合や講師が採点済みの場合は結果を捨てます。保存する `auto_check` には提出時の設問の版を加えます。

## 配備・バックアップ構成

### 配備

`imagepit-main`上で手動実行する[配備workflow](../../.github/workflows/imagepit-deploy.yml)が、同ブランチのHEADまたは指定された40桁のコミットSHAを取得します。指定SHAはフォークのリモートブランチから参照できる必要があります。

Actionsはlinux/amd64のCommunityイメージをビルドし、新規PostgreSQL・Redisでヘルスチェック、ログイン、pgvectorを検証します。非公開Docker Hubへpush後、`learnhouse-release`の`deploy/k8s`とイメージダイジェストを更新します。Argo CDは同ブランチを監視し、mbp16の`learnhouse`名前空間へ同期します。

アプリは1 Podで、Web・API・Collabを同一コンテナー内で動かします。PostgreSQL、Redis、教材にはそれぞれ専用PVCがあります。DBの初期化・マイグレーションはアプリ起動時に実行します。マイグレーション後の切り戻しで旧版が新スキーマに対応しない場合、更新前データの復元も必要です。操作は[配備手順](../../deploy/README.md)を参照してください。

### バックアップ

日次処理は、06:00 JSTの取得Jobと06:30 JSTのDrive転送Jobに分かれます。取得Jobは`learnhouse`名前空間で画像メタデータを含むDBと教材PVCを取得し、ステージングPVCへ書き込みます。`plane`名前空間の転送Jobはステージングを読み取り、所有者限定の`BACKUP/learnhouse`へ保存します。

転送後は全体を読み戻してSHA-256を照合し、成功した世代に`COMPLETE.json`を登録します。保持期間は直近14日で、期限超過時も最新の検証済み2世代を残します。CronJobの初期設定は停止状態で、単発取得・転送・隔離復元を確認してから有効化します。

OutlineのR2原本はOutline側のバックアップで復旧します。Redisの一時データとSecretはLearnHouseのアーカイブに含みません。DBとファイルシステムで共通のトランザクションはないため、整合した復元点が必要な移行前には教材更新を止めます。監視・復旧の詳細は[バックアップ運用](../../deploy/backup/README.md)を参照してください。
