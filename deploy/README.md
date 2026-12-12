# LearnHouseのPoCをmbp16で動かす

[CORE-210](https://plane.itpit.net/imagepit/browse/CORE-210/)の検証用に、LearnHouse Community版をmbp16の `learnhouse` 名前空間に配備する。PostgreSQL 16・pgvector、Redis、教材ファイルはそれぞれ専用のPVCに保存する。アプリは1 Podで動く。データベースの初期化とマイグレーションはアプリの起動時に実行する。初期構築に使える[上流の1.4.5](https://github.com/learnhouse/learnhouse/releases/tag/1.4.5)のダイジェストをマニフェストに記録している。

## Cloudflare Access経由でログインする

[LearnHouseのログイン画面](https://learnhouse.image-pit.com/login)を開く。Cloudflare Accessで `r-takahashi@image-pit.com` のGoogleアカウントを使って認証し、LearnHouseで同じメールアドレスを入力する。初期パスワードは、配備を実行したMacのキーチェーンにある `LearnHouse mbp16 PoC` を参照する。新規に構築した場合は、構築時に入力したパスワードを使う。

### 公開経路を登録する

Cloudflare Zero Trustにセルフホスト型のAccessアプリ `LearnHouse` を作り、`learnhouse.image-pit.com` の全パスを保護する。Presentonと同じGoogleの認証方法を選び、許可ルールを `r-takahashi@image-pit.com` の完全一致にする。Accessアプリとポリシーを確認してからIngressを適用する。

```sh
kubectl --context mbp16 apply --dry-run=server -f deploy/k8s/ingress.yaml
kubectl --context mbp16 apply -f deploy/k8s/ingress.yaml
```

ログインしていない状態でトップページ、ログイン画面、APIがCloudflare Accessへ移ることを確認する。公開を止める場合は、Accessアプリを維持したままIngressを削除する。

## フォークから更新する

旧画像台帳を使う環境から初めて更新する場合は、Actionsの起動前にアクティビティへの移行を済ませる。 [既存の画像台帳を移す](#既存の画像台帳を移す)

[Deploy LearnHouse](https://github.com/imagepit/learnhouse/actions/workflows/imagepit-deploy.yml)を `imagepit-main` で実行する。既定で[フォークのimagepit-mainブランチ](https://github.com/imagepit/learnhouse/tree/imagepit-main)を使う。別の版を配備する場合は、フォークのブランチから参照できる40桁のコミットSHAを `source_sha` に指定する。

Actionsはlinux/amd64のCommunityイメージをビルドし、新しいPostgreSQLとRedisで起動する。ヘルスチェック、組織のログイン画面、管理者ログイン、pgvectorを確認する。イメージはDocker Hubの非公開リポジトリ `imagepit/learnhouse` にプッシュする。Actionsがダイジェストを `learnhouse-release` にコミットし、Argo CDが変更を検知してmbp16へ同期する。

プッシュにはこのリポジトリのGitHub Actions環境 `presenton-dockerhub` の認証情報を使う。Kubernetesでは、`learnhouse` 名前空間の `presenton-dockerhub` imagePullSecretに同じ読み取り認証を設定する。認証を更新する場合は、両方の名前空間のimagePullSecretを更新する。

## クラスタを新規に構築する

既設の環境では、この節の操作は不要。構築先に `standard` StorageClassとArgo CDがあり、Argo CDから `imagepit/learnhouse` を読み取れることを確認する。

名前空間とSecretを作る。以下はBash用。初期パスワードはパスワード管理ツールに保管した強いパスワードを入力する。

```bash
(
  set -e
  kubectl --context mbp16 apply -f deploy/k8s/namespace.yaml
  read -rs -p 'Initial admin password: ' admin_password
  printf '\n'
  test -n "$admin_password"
  postgres_password="$(openssl rand -hex 24)"
  redis_password="$(openssl rand -hex 24)"
  kubectl --context mbp16 -n learnhouse create secret generic learnhouse-env \
    --from-literal=POSTGRES_PASSWORD="$postgres_password" \
    --from-literal=REDIS_PASSWORD="$redis_password" \
    --from-literal=LEARNHOUSE_SQL_CONNECTION_STRING="postgresql://learnhouse:$postgres_password@learnhouse-postgres:5432/learnhouse" \
    --from-literal=LEARNHOUSE_REDIS_CONNECTION_STRING="redis://:$redis_password@learnhouse-redis:6379/0" \
    --from-literal=LEARNHOUSE_INITIAL_ADMIN_PASSWORD="$admin_password" \
    --from-literal=LEARNHOUSE_AUTH_JWT_SECRET_KEY="$(openssl rand -hex 32)" \
    --from-literal=NEXTAUTH_SECRET="$(openssl rand -hex 32)" \
    --from-literal=COLLAB_INTERNAL_KEY="$(openssl rand -hex 32)"
)
```

名前空間 `learnhouse` に、Presentonと同じDocker Hubの読み取り認証で `presenton-dockerhub` imagePullSecretを用意する。

Argo CDのApplicationを登録する。 `learnhouse-release` ブランチが存在することを確認してから実行する。

```sh
kubectl --context mbp16 apply --dry-run=server -k deploy/k8s
kubectl --context mbp16 apply -f deploy/application.yaml
```

Applicationが `Synced`、`Healthy` になり、3つのPVCが `Bound` になったことを確認する。

```sh
kubectl --context mbp16 -n argocd get application learnhouse
kubectl --context mbp16 -n learnhouse get pods,pvc
kubectl --context mbp16 -n learnhouse get pods \
  -o custom-columns='NAME:.metadata.name,IMAGE:.status.containerStatuses[0].imageID'
```

クラスタ内の応答を確認する場合は、ポートフォワードを開く。

```sh
kubectl --context mbp16 -n learnhouse port-forward --address 127.0.0.1 svc/learnhouse 18032:80
```

別の端末で `curl -fsS http://localhost:18032/api/v1/health` を実行し、`true` が返ることを確認する。ブラウザーでログインする場合は、Cloudflare Accessの公開URLを使う。

## 前の版に戻す

`learnhouse-release` のイメージ参照を直前の確認済みのダイジェストへ戻す。アプリは起動時にDBを更新するため、マイグレーションを伴う更新の前にはDBと教材ファイルをバックアップする。前の版が新しいスキーマに対応しない場合は、更新前のデータも復元する。

## バックアップ

日次の取得、Googleドライブ転送、隔離復元の手順は [バックアップ運用](backup/README.md) を参照する。

## Outlineからコースを取り込む

### 接続を用意する

1. 良輔が対象組織の管理画面で **Developers → API Access → Create Token** を開く。コース、章、アクティビティの **Create・Read・Update** だけを有効にして、組織のトークンを発行する。登録後の公開操作は、管理画面にログインした編集者が行う。 [IMAGEPITの組織API設定](https://learnhouse.image-pit.com/orgs/imagepit/dash/developers/api)
2. 取り込みを実行する Mac のログインアカウントで、発行画面に表示されたトークンを Keychain の `learnhouse-outline-import-token` に登録する。末尾の `-w` が開く対話プロンプトへ値を入力する。

```sh
security add-generic-password -a "$(id -un)" -s learnhouse-outline-import-token -w
```

3. LearnHouse のポートフォワードを開く。

```sh
kubectl --context mbp16 -n learnhouse port-forward --address 127.0.0.1 svc/learnhouse 18032:80
```

4. 別の端末で `LEARNHOUSE_API_URL=http://127.0.0.1:18032` と対象の数値ID `LEARNHOUSE_ORG_ID` を環境変数に設定する。組織スラッグの既定値は `imagepit`。別組織では `--org-slug` も指定する。ラッパーが Keychain のトークンを `LEARNHOUSE_API_TOKEN` として子プロセスへ渡す。
5. 対象コレクションを読める Outline API トークンを `outline-import-read-token` に登録する。`-w` が開く対話プロンプトにトークンを入力する。許可する API スコープは `documents.info`、`attachments.list`、`attachments.redirect`。ラッパーが `OUTLINE_API_TOKEN` として渡す。`OUTLINE_API_URL` の既定値は `https://outline.itpit.net`。内部経路を使う場合は接続先を指定する。画像が別ユーザーのアップロードなら、アップロード担当者のトークンか、該当コレクションを読める Outline ワークスペース管理者のトークンを使う。章や親文書の作成者・更新者・共同編集者以外の添付を探すときは `--outline-attachment-user` にそのユーザーの UUID を指定する。

```sh
security add-generic-password -a "$(id -un)" -s outline-import-read-token -w
```

6. Outline 添付のあるコースを取り込む前に、資格情報ブローカーの `r2-read` で短命トークンの発行を依頼する。出力された `approve_url` を開いてパスキーで承認し、`id` を控える。取り込み1回につき承認は1回。取り込み直しでは新しい承認を使う。

```sh
cf_exec="$HOME/Library/Application Support/credential-broker/bin/cf-exec"
"$cf_exec" r2-read --request-only --reason 'LearnHouseのOutline原本を読み取り'
```

ブローカーは Cloudflare アカウント所有のトークンを発行する。取り込みプロセスは `cf-exec` が渡したトークンを `/accounts/{account_id}/tokens/verify` で照合する。応答のトークン ID とトークン値の SHA-256 を S3 互換認証として使い、アカウント ID から R2 エンドポイントを組み立てる。 [アカウントトークンの検証 API](https://developers.cloudflare.com/api/accounts/tokens/methods/verify/) · [Cloudflare R2 の認証仕様](https://developers.cloudflare.com/r2/api/tokens/)

ラッパーは LearnHouse と Outline の Keychain 項目を確認し、取得できない項目があれば項目名を表示して終了する。

### 取り込む

新APIで初めて取り込む前に、組織の `GET /api/v1/orgs/{org_id}/api-tokens` で取り込み用トークンの `token_uuid` を確認する。サーバーの `LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID` と一致するトークンを使う。 [切替時の設定先](#既存の画像台帳を移す)

1. Outlineで `outlineCourse` を含む「コース設定」を開き、文書のURLまたはUUIDを `registry` に設定する。ドライランでコース、章、アクティビティ、画像参照の件数を確認する。ドライランにはR2の承認が不要。

```sh
deploy/run-import-outline-course.sh "$registry" --dry-run
```

2. 対象コースの編集者に編集停止を伝え、自動処理による書き込みも止める。照合から読み戻しまで、同じコースの取り込みを同時に実行しない。
3. アクセスを制限した作業領域を用意する。承認済みのR2読み取り依頼IDを `request_id` に設定し、新しい `--out` に取り込む。

```sh
workdir=$(mktemp -d)
"$cf_exec" --request-id "$request_id" -- deploy/run-import-outline-course.sh "$registry" \
  --out "$workdir/course-1"
```

スクリプトは、対象の全画像をR2で確認してからLearnHouseへ書き込む。HEADがHTTP 401を返した場合は10秒間隔で最大120秒待つ。拡張子のない画像はファイル先頭の形式も照合する。失敗後は原因を解消し、新しい依頼IDと出力先で実行する。保存済みのコース、章、アクティビティは `extra_metadata` で照合して再利用する。

R2の読み取り権限だけを確認する場合は、既存のオブジェクトキーを `probe_key` に設定し、承認済みトークンでHEADと範囲GETを実行する。

```sh
"$cf_exec" --request-id "$request_id" -- deploy/run-import-outline-course.sh --check-r2-object "$probe_key"
```

認証を切り分けるには `--diagnose-r2-object "$probe_key"` を単独で実行する。Cloudflare RESTのバケット情報と、開始直後・30秒後・60秒後のHEADのHTTPステータスを表示する。 [Cloudflareのバケット情報取得API](https://developers.cloudflare.com/api/r2/buckets/methods/get/)

### 確認して公開する

1. `receipt.json` のUUIDと件数を対象コースと照合する。LearnHouseのコース編集画面で下書きを開き、章リーダーでセクション、本文、画像を確認する。
2. 同じ登録文書を新しい `--out` へ再度取り込む。2回の `receipt.json` でコース、章、アクティビティのUUIDと件数が一致することを確認する。本文に変更がない場合は、アクティビティの版と本文ハッシュも一致する。検証結果と受講画面のスクリーンショットをPRに残す。
3. 管理画面のコース構成から対象アクティビティを公開する。コース上部の公開ボタンで、受講者に合う公開範囲を選んでコースを公開する。閲覧権限を持つ利用者で章と画像を確認し、編集を再開する。

### レッスンの実行例を収録する

教材用PCで例題を実行し、標準入力・出力と使った環境の版を確認します。たとえば以下を `example.json` に保存します。

```json
{
  "id": "advance-type-normal",
  "language": "typescript",
  "source": "const answer: number = 42; console.log(answer);",
  "stdin": "",
  "runtimeVersion": "TypeScript 5.9.3 / Node.js 24.17.0",
  "output": "42\n"
}
```

リポジトリ直下で `uv run --with markdown-it-py python deploy/outline_exec_pair.py example.json` を実行します。出力された `sha256` 付きJSONをOutlineの単独のコードブロックに貼り付け、Markdownの言語を `lh-exec` にします。取り込み元のMarkdownで開始行が ```` ```lh-exec ````、終了行が ```` ``` ```` になることを確認してください。通常のコードブロックと出力らしい文章を並べても、実行例としては取り込みません。例題IDは同じコース版内で一意にします。例題と出力の更新時は新たに実行して確認し、同じ手順でJSONを作り直します。

章の H2 や画像は実行例フェンスの外に置きます。出力未収録は `"output": null`、収録時に無出力だった場合は `"output": ""` とします。例題がエラーを起こすときは、標準出力を収録する場合だけ出力欄を設定します。型エラーなどはPC実行の結果欄で確認できます。

検証には権限を限定した非公開のOutlineと検証用LearnHouseを使用します。「TypeScript基礎・実行確認」の `advance-type` と `async` を登録し、正常例・型エラー例・時間切れの例と確認用画像を置きます。上記の取り込み手順で `--dry-run` を実行し、章別のエラーがないことを確認します。取り込みを異なるレシート出力先で2回実行し、章順、アクティビティID、本文ハッシュ、例題数、画像表示を照合します。受講ページでは未接続の再生、Chromeでの編集・PC実行・原本への初期化、切断後の編集内容、390px幅の出力欄を確認します。専用環境を引き継ぐ場合は非公開のままアクセス権を付与します。

通常のコード掲載に戻すには、Outlineで `lh-exec` の組を言語指定付きのコードフェンスに置き換えます。出力も掲載する場合は別の `text` フェンスに記述し、ドライランと再取り込みで変更を反映します。

### 既存コースに確認クイズを追加する

1. コース設定の登録文書を `registry` に指定する。ドライランの文書数、追加するアクティビティ数、設問形式、対象外理由を確認する。クイズ専用モードはR2の承認を必要としない。

```sh
deploy/run-import-outline-course.sh "$registry" --quizzes-only --dry-run
```

2. 取り込みを承認されたら、組織のAPIトークンの権限で、既存のコースの作成・読み取り・更新に加えて `assignments.action_create` を有効にする。対象トークンは組織管理者が `PUT /api/v1/orgs/{org_id}/api-tokens/{token_uuid}` で更新できる。既存の権限は更新時にも指定する。取り込み中は対象コースの編集を止める。
3. 新しい出力先を指定して確認クイズを取り込む。

```sh
workdir=$(mktemp -d)
deploy/run-import-outline-course.sh "$registry" --quizzes-only --out "$workdir/quizzes"
```

4. `receipt.json` と確認クイズ章の課題を照合する。受講者として設問に回答して提出し、採点、正解、解説を確認する。再実行時は新しい `--out` を指定する。取り込み済みのクイズについては保存時の Outline の版番号がレシートに残る。

取り込んだクイズは公開済みの課題としてコース末尾に追加される。標準の修了・認定条件に含まれるため、受講中または修了済みの受講者にも追加分が反映される。最後の試行の得点で判定し、再挑戦中は標準の認定ルールに従う。

## Outlineの画像を非公開R2から表示する

運用担当者は、非公開バケット `outline-originals` に限定したR2 Object Read認証を `learnhouse` 名前空間の `learnhouse-outline-r2` に登録する。キー名は `access-key-id` と `secret-access-key`。LearnHouseは、閲覧を認可したアクティビティの `extra_metadata.outline.images` から画像を解決する。保存形式と署名条件は[画像配信の仕様](../docs/imagepit/spec.md#outline画像の認可・配信)を参照する。

### 既存の画像台帳を移す

旧版から更新するときに一度実施する。旧APIとConfigMapは移行中も稼働させる。新しい構築先で既存の台帳がない場合、この作業は不要。

1. 対象教材の編集と取り込みを止める。旧台帳をアクセス制限付きの作業領域に退避する。

```sh
migration_dir=$(mktemp -d)
kubectl --context mbp16 -n learnhouse get configmap learnhouse-outline-image-catalog \
  -o jsonpath='{.data.catalog\.json}' > "$migration_dir/catalog.json"
```

2. マージ済みのcheckoutから実行する。LearnHouseのポートフォワードと組織APIトークンを準備し、確認モードで結果の `images` を退避した台帳の行数と照合する。現在の目安は338件。所属、R2キー、MIME型、既存メタデータとの衝突を解消してから次へ進む。 [接続を用意する](#接続を用意する)

```sh
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json"
```

3. `--apply` で移行する。アクティビティごとに画像情報を保存し、本文と版を含めて読み戻す。途中で失敗した場合は原因を直し、同じ控えから再実行する。確認モードを再度実行し、全件が検証されて `pending: 0` になったことを確認する。

```sh
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json" --apply
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json"
```

4. 取り込み用トークンの識別子 `token_uuid` を、`learnhouse-env` の `LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID` に運用経路から登録する。値は組織のAPIトークン一覧で確認できる `apitoken_…` の識別子を使う。新しいアプリとKubernetes設定を同じリリースで同期する。旧台帳をマウントしないバックアップの取得・転送CronJobも再配備し、新しいバックアップ世代を検証する。 [フォークから更新する](#フォークから更新する) · [バックアップ運用](backup/README.md#初回配備・再配備)
5. Outlineにログインしていない閲覧許可済みの利用者で、旧「Git基礎研修」と取り込み済みのGit基礎を開く。PNG、拡張子なし画像、SVGを含む章で画像を確認し、別の章の画像と閲覧権限のないリクエストが拒否されることを確かめる。署名URLやCookieを検証記録に含めない。
6. 確認が済んだら旧ConfigMapを削除し、控えは切り戻しに備えて保管する。編集を再開する。後続コースの投入は移行担当者が別途判断する。

旧ConfigMapへの適用が失敗したコースの行は、先行移行の対象に含めない。後続コースの投入を再開するときに、Outlineの各コース設定から新しい取り込みコマンドで再取り込みする。本文と名称が同じ場合も、画像情報が欠けていれば既存のアクティビティに保存する。 [コースを取り込む](#outlineからコースを取り込む)

### 切替を戻す

新APIでの取り込みを始める前に旧版へ戻す場合は、保存した台帳でConfigMapを先に用意する。その後、旧版のイメージと配備設定へ戻す。台帳の控えを取った後に取り込んだ画像は、その控えに含まれないため、旧版での配信に必要な行を確認してから切り戻す。

```sh
kubectl --context mbp16 -n learnhouse create configmap learnhouse-outline-image-catalog \
  --from-file=catalog.json="$migration_dir/catalog.json" --dry-run=client -o yaml |
  kubectl --context mbp16 -n learnhouse apply -f -
```
