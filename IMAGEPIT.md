# IMAGEPIT版LearnHouse

LearnHouse 2.0.1を基点に、IMAGEPITの教材表示、Outline画像参照、修了条件と学習運営サービスの連携を追加した公開フォークです。
このページを入口に、システム構成、独自仕様、配備・復旧手順を参照できます。

## 基本情報

以下はリポジトリに記録された構成です。稼働状態やSecretの登録状態は配備先で確認してください。

| 項目 | 内容 |
| --- | --- |
| 稼働URL・環境 | `https://learnhouse.image-pit.com`。mbp16のKubernetes、`learnhouse`名前空間に置くCommunity版PoC。公開経路はCloudflare Accessで保護 |
| ベースブランチ | `imagepit-main`（固定）。IMAGEPITのアプリ改変と運用資材を集約するブランチ。上流の新しい版はタグを `git merge` して取り込む |
| 配備ブランチ | `learnhouse-release`。Actionsが検証済みイメージのダイジェストと`deploy/k8s`を更新し、Argo CDが参照 |
| 上流リポジトリ・基点バージョン | `learnhouse/learnhouse` の2.0.1（`ef160e53`）。API・Web・Collab・SDK・React・Vueの版も2.0.1 |
| 配備方式 | GitHub Actionsでlinux/amd64・linux/arm64のCommunityイメージをビルド・起動検証し、非公開の`docker.io/imagepit/learnhouse`へpush。Argo CDで同期 |
| 関連システム | Outline、Cloudflare Access、Cloudflare R2、任意の画像変換Worker、Googleドライブ、[演習の採点サービス](https://github.com/imagepit/exercise-grading)、共通バックアップ部品を置く`imagepit/platform` |
| データストア | PostgreSQL 16とpgvector、Redis、教材用PVC。Outlineの画像原本は別の非公開R2バケットに保存 |

構成の根拠は[配備手順](deploy/README.md)、[配備workflow](.github/workflows/imagepit-deploy.yml)、[Argo CD Application](deploy/application.yaml)です。

## ドキュメント一覧

| 文書 | 内容 |
| --- | --- |
| [アーキテクチャ](docs/imagepit/architecture.md) | システム全体図、コンポーネント、データフロー、配備・バックアップ構成 |
| [IMAGEPIT独自仕様](docs/imagepit/spec.md) | 教材表現、Outline画像、クイズ、修了条件と学習運営サービスの連携、主要環境変数と制約 |
| [学習運営サービス用API](docs/imagepit/learning-api.md) | 所属・教材・受講・成績を読むための契約 |
| [フォークの改変方針](IMAGEPIT-FORK-POLICY.md) | デザインシステムの部品取り込みと対応ソースの扱い |
| [配備手順](deploy/README.md) | Access、Actions、Argo CD、Outline教材の取り込み、切り戻し |
| [バックアップ運用](deploy/backup/README.md) | 日次取得、Drive転送、監視、隔離復元 |
| [Outline画像Worker](apps/outline-image-worker/README.md) | 画像変換の有効化、短命チケット、キャッシュ、切り戻し |
| [ローカルJudge0](docs/local-judge0.md) | Apple Silicon MacでPython・TypeScript・Java・Go・Rust・C#を実行する手順（Docker Desktopで確認済み。OrbStackでは追加4言語は未確認） |
| [教材UIの取り込み元](apps/web/components/Objects/RichMarkdown/vendor/SOURCE.md) | デザインシステムの基点とライセンス情報 |
| [CLI](apps/cli/README.md) | 上流の開発・セルフホスト用CLI |
| [E2Eテスト](apps/e2e/README.md) | Playwrightによる検収（上流） |
| [同時負荷計測](docs/imagepit/load-testing.md) | レッスン・クイズの同時利用計測（IMAGEPIT独自） |
| [SDK](packages/sdk/README.md) | API用TypeScript SDK |
| [React表示部品](packages/react/README.md) | Reactアプリ向けの教材表示 |
| [Vue表示部品](packages/vue/README.md) | Vueアプリ向けの教材表示 |

## 主な機能・IMAGEPIT独自拡張

上流にはコース、ブロックエディター、課題、ディスカッション、共同編集などの機能があります。IMAGEPITの主な追加・改変は次のとおりです。詳細と実装箇所は[独自仕様](docs/imagepit/spec.md)にまとめています。

| 拡張 | 内容 | 履歴の根拠 |
| --- | --- | --- |
| デザインシステム部品の取り込み | 必要なパーサー、表示部品、スタイルをフォークにコピー。教材向けのコールアウト、手順、ファイルツリー、注釈付きコード、Mermaidを表示 | `ab7921eb`、`3c352804`、`df94f0a4` |
| Outline画像の配信 | 閲覧権限のあるアクティビティから画像情報を取得。R2原本や、任意のWorkerによるWebPプレビューを短命URLで配信 | `40337ccc`、`54635706`、`c5cfd2de` |
| 独自の教材UI | H2単位の章リーダー、固定目次、1問ずつ進む確認クイズ、条件を満たした後の解説表示 | `142105c8`、`7fa4cc14`、`6e3bc7f0` |
| 学習運営サービスとの連携 | 計画・振り返り・成果・成績表は `/learning-ops/` で開く。LearnHouseは修了条件の設定、提出、採点結果と修了判定を受け持ち、所属・教材・受講・成績を読み取り専用APIで提供 | [#165](https://github.com/imagepit/learnhouse/issues/165)、[#166](https://github.com/imagepit/learnhouse/issues/166) |
| 演習の採点 | JavaのZIPと実行が必要なTypeScriptの穴埋めを採点サービスに委ね、LearnHouseで成績を確定。採点できなかった提出は講師が採点 | [#164](https://github.com/imagepit/learnhouse/issues/164) |
| 学習パスで使う章 | コースごとに章を選び、受講者の目次、進捗、学習パスの修了証、日程と成果に反映。管理画面とMCPで設定できる | [#175](https://github.com/imagepit/learnhouse/issues/175) |
| 学習パスの紹介動画 | 学習パスごとにMP4と日本語字幕を登録し、詳細画面で音声付きで再生。一覧はカバー画像のまま | [独自仕様](docs/imagepit/spec.md#学習パスの紹介動画) |
| 受講者PCでの実行 | Python・TypeScript・Java・Go・Rust・C#の単一ファイルをレッスン、プレイグラウンド、課題の公開テストで実行。練習結果は成績に反映しない | `5be122a8`、#43、#116 |
| 配備・運用 | Communityイメージの検証とGitOps配備、Driveバックアップ、画像表示とクイズ提出の同時負荷計測 | `f9ebdb51`、`8b72a5eb` |

## ディレクトリ構成

| パス | 役割 |
| --- | --- |
| `apps/api` | FastAPIのREST API、認証・権限、教材・提出・採点、画像認可、DBマイグレーション |
| `apps/web` | Next.jsの受講画面、管理画面、教材エディター、認証用ルート |
| `apps/collab` | HocuspocusとYjsによる共同編集サーバー |
| `apps/cli` | 開発環境とセルフホスト環境の管理CLI |
| `apps/e2e` | Playwrightによる操作検証、専用環境での負荷計測 |
| `apps/outline-image-worker` | Cloudflare WorkerによるOutline画像のWebP変換 |
| `packages/sdk`、`packages/react`、`packages/vue` | API SDKと外部アプリ向けの教材表示部品 |
| `deploy` | Kubernetes、Argo CD、起動検証、Outline教材の取り込み、バックアップ運用 |
| `.github/workflows` | IMAGEPITの試験・配備と上流のワークフロー |
| `docker` | 統合イメージ内のNginx設定とサービス起動スクリプト |
| `scripts/local-judge0` | 受講者PC用Judge0の構築・起動資材 |
| `docs` | 上流のNext.jsドキュメントサイト。`content/`がサイト記事、`imagepit/`がこのフォークの日本語文書 |

## ローカル開発・検証コマンド

開発環境にはNode.js、Bun、uv、起動済みのDockerが必要です。CLIのNode.js要件は22以上、APIのPython要件は[pyproject.toml](apps/api/pyproject.toml)に記載されています。

以下は既存のスクリプトとCLIで使えるコマンドです。各行の作業ディレクトリから実行してください。

| 用途 | 作業ディレクトリ | コマンド |
| --- | --- | --- |
| API・Web・Collabと開発用DBの起動 | リポジトリ直下 | `npx learnhouse dev` |
| Web依存の取得 | `apps/web` | `bun install --frozen-lockfile` |
| Webの開発サーバー | `apps/web` | `bun run dev` |
| Webのビルド | `apps/web` | `bun run build` |
| Webの既存テスト | `apps/web` | `bun run test` |
| API依存の取得 | `apps/api` | `uv sync --frozen` |
| APIの起動 | `apps/api` | `uv run python app.py` |
| APIの既存テスト | `apps/api` | `uv run pytest src/tests` |
| 画像Workerの既存テスト | `apps/outline-image-worker` | `node --test worker.test.mjs` |
| Playwrightの既存テスト | `apps/e2e` | `bun run test` |
| 文書差分の空白検査 | リポジトリ直下 | `git diff --check` |
| 台帳と独自ルールの検査 | リポジトリ直下 | `CI=true scripts/imagepit/harness.sh` |
| 未コミットの変更も含む検査 | リポジトリ直下 | `scripts/imagepit/harness.sh --hook` |
| 上流差分台帳の検査 | リポジトリ直下 | `/Users/imagepit/github-runners/_tools/spec-harness/v0.4.0/bin/spec-harness eval fork-touchpoints check` |
| 上流差分台帳の集計 | リポジトリ直下 | `/Users/imagepit/github-runners/_tools/spec-harness/v0.4.0/bin/spec-harness eval fork-touchpoints report` |
| 上流の試しマージ | リポジトリ直下 | `/Users/imagepit/github-runners/_tools/spec-harness/v0.4.0/bin/spec-harness eval fork-touchpoints trial-merge <ref>` |
| ルールとテスト名の対応・件数 | リポジトリ直下 | `/Users/imagepit/github-runners/_tools/spec-harness/v0.4.0/bin/spec-harness eval rule-trace --rules scripts/imagepit/rules.md --allow-untested-file scripts/imagepit/allow-untested.txt` |

個別起動は接続先などの設定済み環境を前提とします。`npx learnhouse dev`は公開CLIを取得し、現在のチェックアウトで開発環境を用意します。E2Eの既定実行は公開イメージを起動するため、フォークの検証では[E2Eの接続先設定](apps/e2e/README.md)で対象のインスタンスを指定してください。負荷計測には専用のDB・Redis・画像バケットが必要です。

## 2.0.0から2.0.1への移行と復旧

2.0.0のIMAGEPIT版では、学習パスに紹介動画と字幕の列を追加した `imagepit_path_intro_video` が移行の到達先です。2.0.1では、本家の通報とブロック（`r3p0b1k5m8c2`）、複数組織へのMCP接続（`m7c9o1r3g5s2`）を順に適用し、`imagepit_merge_lh201` で両方の履歴を合流させます。合流自体は表やデータを変更しません。続く `imagepit_path_chapters` で学習パスのコースに使う章の列を追加します。既存行は更新せず、NULLのまま全章を使います。既存DBでは適用済みの親リビジョンを変更したり、到達先を手動でスタンプしたりしないでください。

1. 配備前に旧イメージのダイジェスト、DBの `alembic_version`、教材の世代を記録します。[バックアップの取得・隔離復元](deploy/backup/README.md)に従い、DBと教材を同一世代から新規DBと空のPVCへ復元します。本番への書き込みを許可しない検証環境を使います。
2. `apps/api` で `uv run alembic heads` が `imagepit_path_chapters` のみを示すことを確認します。復元先のDBに接続して新しいイメージを起動し、移行ログ、`uv run python cli.py migrate --status` と `SELECT version_num FROM alembic_version;` で同じ到達先が1件だけあることを確認します。`uv run alembic check` でモデルとDBの一致も確かめます。空のDBは初期作成の経路を通るため、別途確認します。
3. DB移行の所要時間と起動から `/api/v1/health` が成功するまでの時間を記録します。再起動が発生する場合や [startupProbe](deploy/k8s/workload.yaml) の制限に近い場合は配備を保留し、設定の変更を検討します。受講登録、進捗、提出、成績、修了、学習パスの修了証の件数を移行前、移行後、再起動後で照合します。教材、確認クイズ、コードの穴埋め、JavaのZIP提出、採点待ち、学習パスの紹介動画、Outline画像、学習計画と成績表を開きます。学習運営サービスで企業別のPDFとCSVも確認します。
4. 検証環境で旧版への復旧を試した後、配備の承認を得ます。書き込みを止めて直前のバックアップを取得し、復元可能なことを確認してから既存の配備手順を実行します。教材パッケージの定期ジョブも同じイメージに切り替えます。同期したダイジェスト、起動、ログイン、教材、提出、成績を確認するまで書き込みを再開しません。
5. 移行・起動・照合・権限の確認で問題があれば公開を止めます。移行後のDBは保全し、旧イメージと移行直前の世代から復元した新規DB・PVCにまとめて戻します。バックアップ後の書き込みは復元先に含まれません。旧版で手順3の照合と主要操作を再確認し、所要時間と結果を記録してから利用を再開します。

### 1.4.5から2.0.0への移行実績

[更新検証 #49](https://github.com/imagepit/learnhouse/issues/49) では、PostgreSQL 16とpgvector 0.8.2を使い、旧版で作った合成データと教材を隔離環境に復元しました。上流49件と統合1件を適用し、再起動後も到達先は `imagepit_merge_lh200` の1件でした。移行に失敗させた場合もロールバックと再試行を確認しました。復旧後は旧版でログインし、教材本文と提出履歴を確認しました。

| ローカルでの操作 | 実測時間 |
| --- | ---: |
| 初回のDB移行（遅延インデックス作成を含む） | 3.80秒 |
| 新APIの起動からヘルスチェック成功まで（DB移行を含む） | 24.19秒 |
| 旧版への復旧時の `pg_restore` | 0.36秒 |
| 復元後の旧APIの起動からヘルスチェック成功まで | 7.76秒 |

APIはローカルで単体起動しました。本番の停止時間を見積もる際は、実データと教材の復元、配備用イメージの起動を含めて検証環境で再計測してください。

## 学習運営サービスへの切り替え

読み取り専用API、学習運営サービス、記録の取り込み、LearnHouseの画面の順に切り替えます。転送と鍵の設定は[サービスの分担](docs/imagepit/architecture.md#学習運営サービスとの分担)を参照してください。

切り替えの直前に両サービスの記録の更新を止め、旧5表のうち学習の記録、振り返り、コメントが各0件であることを確認します。学習運営サービスの取り込みツールで、計画と日程を含む5表の件数と内容を照合します。一致しなければ配備を止めます。旧画面を外した直後に再び照合し、一致を確認してから更新を再開します。

戻すときは配備用ブランチを切り替え前の内容に戻します。旧画面に出るのは切り替え時点の計画と日程です。切り替え後に学習運営サービスへ書いた記録は旧5表には戻りません。

## SDKの生成

APIの公開仕様を変えた場合は `packages` で `bun install --frozen-lockfile`、`bun run --cwd sdk generate`、`bun run --cwd sdk generate:check` の順に実行し、一般用と管理用の生成差分を確認します。

## 台帳・ルールとAI作業中の検査

上の台帳・ルール検査は、共有ツールを配置したMac Studioでのみ動きます。ハーネスにはPython 3も必要です。CLIはv0.4.0に固定し、検査中にダウンロード・更新しません。`fork-touchpoints`は上流基点との差分、`rule-trace`はルールが指定するテスト名の存在を検査します。続けて`harness.sh`が、台帳の機能名が仕様の一覧にあるかを調べます（`feature-names`）。テストの実行は既存のAPI・Web・E2Eの手順で別に行います。

上流ファイルの変更は[scripts/imagepit/upstream-touchpoints.json](scripts/imagepit/upstream-touchpoints.json)の`modified`に機能・分類・理由を記録し、新規ファイルは`added`に記録します。機能名（`feature`）は、仕様の[独自機能の一覧](docs/imagepit/spec.md#独自機能の一覧)から選びます。新しい機能なら、先に一覧へ行を足します。1つのファイルを複数の機能のために変えたときは、名前を` / `（前後に半角の空白がある斜線）でつなぎます。独自機能の挙動を変えたら[rules.md](scripts/imagepit/rules.md)のID・ルール・根拠・テストも更新してください。pytestは`パス::関数名`または`パス::クラス名::メソッド名`（parametrizeの添字なし）、JavaScript・TypeScriptは`パス::it/testの第1引数`（describe名なし）で指定します。`skipIf`・`runIf`付きは指定しません。テストがない場合は空欄にして、[allow-untested.txt](scripts/imagepit/allow-untested.txt)にIDと`# 追加日 理由`を1行で記録します。テスト追加時は除外行を消し、`matched`・`untested`・`excluded`・`violations`と除外件数の一致を確認します。

テストの場所を変えたときと、CIのワークフローやジョブのIDを変えたときは、`rules.md`の「試験とCIの対応」も更新してください。固定しているCLI（v0.4.0）はこの表を調べないため、更新を忘れてもCIでは止まりません。

[Claude CodeのStopフック](.claude/settings.json)は実行可能な`harness.sh`を`--hook`付きで呼び、ステージ済み・未ステージ・未追跡の変更を含めて検査します。正常は終了コード0、違反は2です。共有CLIやPython 3がない他のマシンでは「未実施」と表示して停止を許可します。通常実行と`CI`が設定された実行では未実施を終了コード1にします。

差し戻しは`$(git rev-parse --git-common-dir)/imagepit-harness/rejections.log`へ、時刻・ブランチ・検査名・対象ID/パス・セッションのハッシュとともにJSONLで記録します。同一セッションで3回続けて差し戻した場合、4回目を記録して停止を許可しますが、違反の解消を意味しません。正常化・未実施・4回目の解除で連続回数をリセットします。セッションIDがない場合とCIでは解除しません。

`IMAGEPIT upstream touchpoints`の`upstream-touchpoints`ジョブは、Mac Studioの`/Users/imagepit/github-runners/learnhouse`にある専用runner（`self-hosted, macOS, ARM64, mac-studio, learnhouse`）で動きます。状態はGitHubのSettings → Actions → Runnersと`gh api repos/imagepit/learnhouse/actions/runners --jq '.runners[] | {name, status, busy}'`で確認できます。ホストでは`cd /Users/imagepit/github-runners/learnhouse && ./svc.sh status`、runnerの実行ユーザーでは`command -v python3`を確認します。実行結果はActionsの同名workflowで確認してください。

このジョブは`imagepit/learnhouse`自身のpush・手動実行と同一リポジトリからのPRだけを対象にします。

## Mac Studioでの試験と配備

[IMAGEPIT CI](.github/workflows/imagepit-ci.yml)は、同じリポジトリから`imagepit-main`へのPRで変更箇所に応じて試験を選びます。手動実行と、このワークフロー自体を変えたPRでは7つすべてを実行します。

| Mac Studioのランナー | 担当 |
| --- | --- |
| Linux（`learnhouse-ci`） | 差分判定、APIとSDKの照合、Webの検査とビルド、パッケージの検査、ロックファイルの照合 |
| macOS（`learnhouse`） | DB移行、受講画面の試験、上流差分の検査、[手動の配備](deploy/README.md#フォークから更新する) |

上流のワークフローはファイルを残し、フォークのActionsで次の16件を停止します。

- IMAGEPIT CIで検査するものは、API Lint、API Migrations、API Tests、Web Lint、Web Tests、Packages Tests、SDK Schema、Lockfilesです。
- E2Eは上流の公開イメージを試験するため停止します。
- 上流の配布や文書に使うCLI Tests、Docs、Notify Infrastructure、Build Community Images、Release、Publish CLI to npm、Publish packages to npmも停止します。

## 上流との関係・変更方針・ブランチ運用

上流のREADMEは製品全体の案内として維持し、IMAGEPIT向けの入口をこの`IMAGEPIT.md`に置きます。日本語の構成・仕様文書は`docs/imagepit/`にまとめます。上流サイトは[docs/source.config.ts](docs/source.config.ts)で`docs/content/`を記事の読み込み先としており、今回の文書はサイトへの記事追加を伴いません。

アプリと運用資材の変更は作業ブランチから`imagepit-main`向けのPRで確認します（`main`は上流の写しのまま維持）。`learnhouse-release`は配備結果を記録するブランチで、[配備workflow](.github/workflows/imagepit-deploy.yml)が更新します。マージ後の配備は同workflowの手動実行で行い、PRのマージだけでは配備されません。

上流の新しい版へ追従するときは、Mac Studioで`git fetch upstream --tags`の後に`/Users/imagepit/github-runners/_tools/spec-harness/v0.4.0/bin/spec-harness eval fork-touchpoints trial-merge <新しいタグ>`で衝突を確認し、`imagepit-main`から切った作業ブランチで`git merge <新しいタグ>`します。競合を解消したら、`scripts/imagepit/upstream-touchpoints.json`の`base.tag`・`base.commit`を新しい基点へ更新してコミットし、`CI=true scripts/imagepit/harness.sh`（およびCIの`IMAGEPIT upstream touchpoints`）で台帳とルールの整合性を確認します。上流タグを取り込むPRは、上流コミットを`imagepit-main`の祖先として残すため必ず **Create a merge commit** でマージします（squash・rebaseは不可）。

上流の新しい版を取り込んだら、`gh workflow list --all` で一覧を確認します。増えた上流のワークフローは `gh workflow disable <ファイル名>` で停止し、上の一覧にも追加します。

IMAGEPITのUIは[フォークの改変方針](IMAGEPIT-FORK-POLICY.md)に従い、必要な部品と依存をコピーして管理します。取り込み元の変更は必要なものを選び、LearnHouseの画面で確認します。公開・配布時の権利確認と対応ソースの扱いは同方針、[取り込み元の記録](apps/web/components/Objects/RichMarkdown/vendor/SOURCE.md)、[LICENSE](LICENSE)を参照してください。
