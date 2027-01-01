# IMAGEPIT版LearnHouseのアーキテクチャ

[IMAGEPIT版の入口](../../IMAGEPIT.md) / [独自仕様](spec.md)

この文書はリポジトリに記録されたCommunity版PoCの構成を説明します。配備先の稼働状態と任意機能の有効化状態は別途確認が必要です。

## システム全体像

```mermaid
flowchart TD
    Browser["受講者・編集者のブラウザー"] --> Access["Cloudflare Access / Google認証"]
    Access --> Ingress["Kubernetes Ingress / learnhouse名前空間"]
    subgraph App["LearnHouseアプリ Pod / 1 replica"]
        Nginx["Nginx :80"] --> Web["Next.js Web :8000"]
        Nginx --> API["FastAPI :9000"]
        Nginx --> Collab["Hocuspocus Collab :4000"]
        Web --> API
        Collab --> API
    end
    Ingress --> Nginx
    Nginx -.->|設定時のみ /learning-ops/| Ops["学習運営サービス"]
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

画像URLはLearnHouse APIの閲覧権限検査後に発行します。R2とWorkerへの画像リクエストはブラウザーが送信します。取り込みスクリプトはOutlineの公開済み文書と添付メタデータを取得します。

## 学習運営サービスとの分担

LearnHouseは所属と権限、教材、受講、完了・提出・採点の記録を[読み取り専用API](learning-api.md)で返します。学習運営サービスはこのAPIを使い、計画、振り返り、成果の集計、帳票を扱います。LearnHouseのDBには接続しません。画面の切り替えまでは、既存の機能もLearnHouseで動きます。

APIの入口は `apps/api/src/routers/imagepit_learning.py`、読み取り処理は `apps/api/src/services/imagepit_learning/`、契約の試験は `apps/api/src/tests/services/test_imagepit_learning.py` にあります。鍵は任意のSecret `learning-ops-link` の `service-keys` を1行に1つ記載します。既定のファイルは `/run/secrets/learning-ops-link/service-keys` です。`LEARNHOUSE_LEARNING_OPS_KEY_FILE` で変更できます。要求ごとに読み直すため、切り替え中は新旧の鍵を併記できます。読めないときは401を返します。

`docker/start.sh` は `LEARNHOUSE_LEARNING_OPS_UPSTREAM` にホスト名とポートがあるときだけ、Nginxに `/learning-ops/` の転送を設定します。Kubernetesでは `learning-ops.learning-ops.svc.cluster.local:80` に同じパスで渡します。外からの `X-Learning-Ops-Key` は渡しません。名前を解決するのは要求時です。転送先がなくても、ほかの経路と起動確認は引き続き使えます。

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

解答の保存・提出・採点結果と学習進捗はAPI経由でDBに保存します。成績表はDBから受講者と課題・提出状況を集計し、企業・開催回を絞ったPDF・CSVを生成します。詳細は[成績表の仕様](spec.md)を参照してください。

### 必須課題による修了判定

講師の成績表と `/courses/{course_uuid}/gradebook/completion` は同じ権限を検査します。設定と初回登録・提出はコース行のロックで順序を決めます。`imagepit_course_completion` は必須課題のUUIDと固定日時を保持します。課題だけを削除しても設定が消えないように、課題への連鎖削除は設定しません。必須課題を無効にする編集は保存前に409で拒否します。

旧版で登録済みのコースは履歴を削除する前に同じトランザクションで固定日時を記録します。本人の退会、管理者による登録解除、提出の差し戻しで最後の履歴が消えても固定は残ります。

学習パスの修了を確定するとき、設定コースが含まれる場合に限り、公開中で合格済みの未設定コースを `imagepit_path_legacy_credit` に記録します。主キーはパス、受講者、コースの組み合わせです。パスの再判定、学習者と講師の画面、証明書の一覧と公開検証ではこの記録を参照し、設定コースには最新の修了判定を適用します。未修了の選択コースに履修実績を付けることはありません。

[修了判定サービス](../../apps/api/src/services/courses/imagepit_completion.py)が、公開教材の完了と必須課題の確定成績を受講者・コースごとに一括照合します。成績表、企業別帳票、受講履歴、AIの受講者情報・統計、組織のメンバー画面、スマートグループ、動的コンテンツが同じ判定を使います。履歴の `completion` が未設定のときだけ従来の進捗判定を使います。受講画面では履歴の取得失敗時に修了を表示しません。本人用の課題一覧は採点待ちの表示に使い、取得件数に上限のある一覧から合否を推測しません。

教材完了や確定成績と同じトランザクションで受講状態を更新します。PostgreSQLの `FOR NO KEY UPDATE` は、教材進捗の挿入が外部キー検査で取得する `KEY SHARE` と競合せず、同じ受講の修了判定を順に処理できます。受講中から修了に変わったときに限り、コミット後に計測・監査・本人へのアプリ内通知・Webhookを各1回呼びます。通知には既存の通知サービスとコースの受信設定を使います。送信失敗を記録し、確定した成績を維持します。外部への配送保証や自動再送はありません。

必須課題の参照が壊れた場合は、講師が成績表の「要確認」を確認し、運用担当者が対象コースと元の課題UUIDを照合します。復旧記録を残してバックアップから元の課題と紐付けを復元し、再判定します。条件の解除や別課題への差し替えは行いません。

### 学習計画

担当者がグループ詳細で保存した日程を、受講者のダッシュボードがAPIから月単位で取得します。操作と表示の仕様は[学習計画と学習日程](spec.md#学習計画と学習日程)を参照してください。

| 表 | 保存する内容 |
| --- | --- |
| `imagepit_study_plan` | 組織、グループ、学習パス、名称、休講日、版番号。グループと学習パスの組は一意。グループか学習パスを削除すると日程も削除 |
| `imagepit_study_day` | 日程、学習日、並び順、コース、章、テーマ、小見出し。コースと章の外部キーは削除時に`NULL`になり、保存時の名称が残る |

保存では版番号を条件にした`UPDATE`が成功したときだけ、翌日以降の行を入れ替えます。同時に保存した場合は先に確定した1件だけが成功します。当日までの行は変更しません。

既存のコードには次の箇所で接続します。

- 権限は上流の`require_group_access`、有効な所属は`ugu_current`、学習パスと受講できるコースの判定は`get_path`を使います。
- 小見出しのIDは章リーダーの[lessonSections.ts](../../apps/web/components/Objects/Activities/DynamicCanva/lessonSections.ts)と同じ規則でAPIが作ります。[共用の期待値](../../apps/api/src/tests/fixtures/imagepit_lesson_sections.json)をAPIとWebの両方のテストで照合します。片方の規則を変えるときは、もう片方と期待値も変更してください。PostgreSQLでは見出しのノードだけをSQLで取り出し、本文全体は読み込みません。
- `router.py`はAPIの登録、`trail.tsx`は受講者のタブ、`GroupDetail.tsx`は担当者のタブを接続します。

### 学習の記録と振り返り

画面とAPIの仕様は[計画と振り返り](spec.md#計画と振り返り)を参照してください。

| 表 | 保存する内容 |
| --- | --- |
| `imagepit_study_record` | 受講者、教材、小見出し、学習日ごとに1行。先へ進んだかどうかと、コース・章・教材・小見出しの名称。日程とは結び付けない |
| `imagepit_study_journal` | 受講者、日程、学習日ごとに1行。下書き（`draft`）、共有した時点の内容（`shared`）、版番号。日程の外部キーは削除時に`NULL`になり、`plan_ref`と`plan_name`に番号と名称が残る |
| `imagepit_study_comment` | 振り返りへのコメント、投稿者、日時。投稿者のアカウントを削除しても本文は残る |

1日の履修結果は、読み取るときに次の記録から組み立てます。結果を別の表に書き写さないので、完了の取り消しや再採点はそのまま表示に反映されます。

| 履修結果 | 発生元 |
| --- | --- |
| 小見出しの学習と読了 | 章リーダーが`POST /api/v1/imagepit/study/sections`で通知し、`imagepit_study_record`に保存 |
| 教材の完了 | `user_audit_event`の`activity_completed`と、現在の`trailstep`。監査の記録がない古い完了は`trailstep`の作成日時をUTCとして読む |
| 課題の提出と採点 | `user_audit_event`の`assignment_submitted`と`assignment_graded` |

修了判定、受講履歴、提出、採点のデータは読み取るだけで、変更しません。

本人用の`GET /plans/{plan_id}/days`と、担当者・管理者用の`GET /learners/{user_id}/plans/{plan_id}/days`は、応答の型も分けています。担当者用の型には下書きの項目がなく、取得するSQLも共有済みの行に限ります。

既存のコードには次の箇所で接続します。

- `DynamicCanva.tsx`は、元の言語の教材だけ章リーダーに教材の識別子を渡します。
- `ProgressTab.tsx`と`LearningTab.tsx`は、受講者1人の画面を開くボタンを追加します。
- `orgs/users.py`と`admin/admin.py`は、除籍と匿名化のときに本人の記録を削除します。

### 学習成果レポートの集計

レポートは表に保存せず、開くたびに集計します。教材の追加、完了の取り消し、再採点は、次に開いたときの数値に反映されます。件数の定義は[件数の数え方](spec.md#件数の数え方)を参照してください。

| 数値 | 集計元 |
| --- | --- |
| 修了率、コースの状態 | 上流の`PathProgress`と`trailrun`。`paths.py`の`learner_path_progress`が、指定した受講者の結果を返す |
| テキストの読了 | 分母は学習日程と同じ小見出しの取り出し。分子は`imagepit_study_record`の読了と、履修結果と同じ教材の完了 |
| クイズと演習の合格 | `user_audit_event`の`assignment_graded`を試行ごとに読んだ結果と、現在の提出 |
| 課題の状態 | 現在の試行の状態。合否の条件は修了判定と同じ。`imagepit_completion.py`の`assignment_states`が、必須でない課題の分も返す。修了判定と違い、再挑戦の前の合格（`imagepit_passed`）は含めない |

本人用の`GET /reports/{path_uuid}`と、担当者・管理者用の`GET /learners/{user_id}/reports/{path_uuid}`は、同じ関数で受講者を基準に集計します。教材を開けるかどうかも受講者の権限で判定するので、だれが読んでも同じ数値になります。教材の本文は返しません。

コース、章、教材、記録は学習パス全体をまとめて読み、コースの数が増えても問い合わせの回数は増えません。例外は公開日を設定したコースで、章が開いているかどうかを上流の関数がコースごとに調べます。

### Outline連携

[コース取り込みスクリプト](../../deploy/import-outline-course.py) は、公開済みのOutline文書から教材本文を作ります。添付画像のサイズと型をR2で照合した後、既存のアクティビティAPIで本文と画像メタデータを保存し、読み戻します。

更新APIには条件付き書き込みがないため、運用者は照合から読み戻しまで対象教材の編集を止めます。 [取り込み手順](../../deploy/README.md#outlineからコースを取り込む)

### Outline画像の配信

本文の表示範囲に近づいた画像は、WebからAPIへアクティビティ単位で最大32件ずつ認可を要求します。APIは閲覧権限とアクティビティの画像メタデータを検査し、60秒有効のR2署名付きURL、またはWorker向けの暗号化チケットを返します。

変換を有効にした場合、PNG・JPEGのプレビューを640pxまたは1200px以下のWebPに変換します。Workerはチケットを検査してからキャッシュを参照します。SVGなどの形式と拡大表示には原本を使い、変換失敗時もLearnHouse経由で原本へ戻します。受講者への応答は`private, no-store`です。[Workerの手順](../../apps/outline-image-worker/README.md)と[画像配信の仕様](spec.md#outline画像の認可・配信)に詳細があります。

### コードの練習と正式採点

練習ではブラウザーが受講者PCのJudge0へコードと公開テストの標準入力を送り、結果を表示します。従来のCODE課題の採点とCode Playgroundのサーバー実行は共通Judge0設定を使い、Playgroundの提出履歴はLearnHouseのAPIが管理します。 [ローカルJudge0の構築手順](../local-judge0.md)

保存済みの設問形式が `code_blanks` の場合に限り、LearnHouse APIが正式採点します。全空欄が完全一致の設問は、APIが正答と照合するだけで、Judge0へは送りません。複数の書き方を認める空欄を含む設問は、専用のJudge0リレーで実行します。APIは読み取り専用の任意Secretから採点ごとに同じ世代の設定と証明書を読み、設問の組織IDとコースIDの組を照合します。無効、未設定、不整合、許可対象外の場合は送信を止め、実行が必要な提出を採点待ちにします。 [専用接続の実装](../../apps/api/src/services/courses/activities/code_blanks_judge0.py)

専用接続は相互TLSを使い、通信相手の発行元、接続先名、証明書のSHA-256指紋をHTTP送信前に照合します。APIは言語ID、復元したコード、各テストの標準入力だけを提出し、状態と標準出力を受け取ります。期待出力との比較と配点はAPIで行います。コード、入出力、照会URL、認証情報はログや監査に含めません。 [配備手順](../../deploy/README.md)

APIの1プロセスから中継への同時通信は8本までです。接続枠の待ち時間も、言語確認の5秒と各テストの30秒の期限に含めます。実行待ちが続く間は結果照会の間隔を0.8秒から最大1.8秒まで延ばし、待機中は接続枠を返します。通信が失敗したときに同じテストを再提出することはありません。

採点定義のあるZIP提出は、同じ専用接続の言語ID `62` で採点します。APIが保存済みのZIPを読み、確認用のファイルと全部の標準入力を加えた1つの束を作り、Judge0が1回のコンパイルと確認ごとの起動をまとめて行います。期待する表示は送りません。採点定義は講師の権限でだけ設定できるため、穴埋めの許可コースの一覧は使いません。実行を待つ60秒までの間はDBの接続とロックを持たず、書き戻す直前に提出の状態、試行番号、ファイルを読み直します。変わっていれば結果を捨てます。 [ZIPの採点の実装](../../apps/api/src/services/courses/activities/java_zip.py)

## 配備・バックアップ構成

### 配備

`imagepit-main`上で手動実行する[配備workflow](../../.github/workflows/imagepit-deploy.yml)が、同ブランチのHEADまたは指定された40桁のコミットSHAを取得します。指定SHAはフォークのリモートブランチから参照できる必要があります。

Actionsはlinux/amd64のCommunityイメージをビルドし、新規PostgreSQL・Redisでヘルスチェック、ログイン、pgvectorを検証します。非公開Docker Hubへpush後、`learnhouse-release`の`deploy/k8s`とイメージダイジェストを更新します。Argo CDは同ブランチを監視し、mbp16の`learnhouse`名前空間へ同期します。

アプリは1 Podで、Web・API・Collabを同一コンテナー内で動かします。PostgreSQL、Redis、教材にはそれぞれ専用PVCがあります。DBの初期化・マイグレーションはアプリ起動時に実行します。マイグレーション後の切り戻しで旧版が新スキーマに対応しない場合、更新前データの復元も必要です。操作は[配備手順](../../deploy/README.md)を参照してください。

### バックアップ

日次処理は、06:00 JSTの取得Jobと06:30 JSTのDrive転送Jobに分かれます。取得Jobは`learnhouse`名前空間で画像メタデータを含むDBと教材PVCを取得し、ステージングPVCへ書き込みます。`plane`名前空間の転送Jobはステージングを読み取り、所有者限定の`BACKUP/learnhouse`へ保存します。

転送後は全体を読み戻してSHA-256を照合し、成功した世代に`COMPLETE.json`を登録します。保持期間は直近14日で、期限超過時も最新の検証済み2世代を残します。CronJobの初期設定は停止状態で、単発取得・転送・隔離復元を確認してから有効化します。

OutlineのR2原本はOutline側のバックアップで復旧します。Redisの一時データとSecretはLearnHouseのアーカイブに含みません。DBとファイルシステムで共通のトランザクションはないため、整合した復元点が必要な移行前には教材更新を止めます。監視・復旧の詳細は[バックアップ運用](../../deploy/backup/README.md)を参照してください。
