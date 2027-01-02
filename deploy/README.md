# LearnHouseのPoCをmbp16で動かす

[CORE-210](https://plane.itpit.net/imagepit/browse/CORE-210/)の検証用に、LearnHouse Community版をmbp16の `learnhouse` 名前空間に配備する。PostgreSQL 16・pgvector、Redis、教材ファイルはそれぞれ専用のPVCに保存する。アプリは1 Podで動く。データベースの初期化とマイグレーションはアプリの起動時に実行する。初期構築に使える[上流の1.4.5](https://github.com/learnhouse/learnhouse/releases/tag/1.4.5)のダイジェストをマニフェストに記録している。

## Cloudflare Access経由でログインする

[LearnHouseのログイン画面](https://learnhouse.image-pit.com/login)を開く。Cloudflare Accessで `r-takahashi@image-pit.com` のGoogleアカウントを使って認証し、LearnHouseで同じメールアドレスを入力する。初期パスワードは、配備を実行したMacのキーチェーンにある `LearnHouse mbp16 PoC` を参照する。新規に構築した場合は、構築時に入力したパスワードを使う。

### 公開経路を登録する

Cloudflare Zero Trustにセルフホスト型のAccessアプリ `LearnHouse` を作り、`learnhouse.image-pit.com` の全パスを保護する。Presentonと同じGoogleの認証方法を選び、許可ルールを `r-takahashi@image-pit.com` の完全一致にする。Accessアプリとポリシーを確認してからIngressを適用する。

```bash
kubectl --context mbp16 apply --dry-run=server -f deploy/k8s/ingress.yaml
kubectl --context mbp16 apply -f deploy/k8s/ingress.yaml
```

ログインしていない状態でトップページ、ログイン画面、APIがCloudflare Accessへ移ることを確認する。公開を止める場合は、Accessアプリを維持したままIngressを削除する。

## AIからの操作を運用担当者だけに開く

運用担当者の端末のAIだけが、LearnHouseのMCPにつながるようにする。AIは、Cloudflare Accessの専用のサービストークンと、LearnHouseでの本人のログインの両方を使う。[つながる相手の条件](../docs/imagepit/spec.md#mcpにつながる相手)

### 設定する

1. `LEARNHOUSE_MCP_ENABLED=True` を含む版を[配備する](#フォークから更新する)。`learnhouse.env` を変えた配備なので、[定期ジョブの設定名もそろえる](#設定を変えた配備で定期ジョブをそろえる)。この時点では、AIはまだ入れない。
2. 運用担当者の端末（macOS）で次を実行し、パスキーで承認する。

   ```bash
   "$HOME/Library/Application Support/credential-broker/bin/cf-exec" cf-access-edit \
     --reason "LearnHouseのMCPを本人のAIだけに開く" -- python3 deploy/setup_mcp_access.py
   ```

   サービストークン `learnhouse-mcp` とAccessアプリ `LearnHouse MCP` を作る。サービストークンの値は画面に出さず、Keychainの `learnhouse-access-client-id` と `learnhouse-access-client-secret` に保存する。同じ名前の設定が既にあれば、何も変えずに止まる。途中で失敗したら、作った設定を消して終わる。
3. 中継の `--login` を実行し、同意画面で「管理」を選ぶ。[中継の使い方](https://github.com/imagepit/agent-skills/blob/main/env/claude/README.md)

`LearnHouse MCP` が許可する宛先は、次の5つだけとする。ほかの宛先は、ブラウザーのログインで守る `LearnHouse` のアプリが受け持つ。

- `/mcp`
- `/.well-known/oauth-protected-resource`
- `/.well-known/oauth-authorization-server`
- `/oauth/register`
- `/oauth/token`

### 確認する

サービストークンなしでは、どの宛先もLearnHouseに届かない。応答に、LearnHouseのエラー本文と `WWW-Authenticate: Bearer resource_metadata=…` が含まれないことを見る。

```bash
for path in /mcp /.well-known/oauth-protected-resource/mcp /.well-known/oauth-authorization-server /oauth/register /oauth/token; do
  curl -sS -o /dev/null -w "%{http_code} $path\n" -X POST "https://learnhouse.image-pit.com$path"
done
```

### 止める

- 1つの接続だけを止めるときは、管理画面の接続の一覧で切断する。反映まで最大30秒かかる。
- 全部止めるときは、Accessアプリ `LearnHouse MCP` を削除する。宛先は `LearnHouse` のアプリの保護に戻り、AIは届かなくなる。
- 組織のAI接続の設定を切ると、呼び出しを断る。接続は残り、設定を戻すとまた使える。

サービストークンの有効期間は1年。期限の前に、Cloudflare Zero Trustのサービストークンの一覧で `learnhouse-mcp` を更新する。値は変わらないので、端末の設定は不要。

### 設定を変えた配備で定期ジョブをそろえる

`learnhouse.env` を変えると、配備でConfigMap `learnhouse-config-<ハッシュ>` の名前が変わり、古いConfigMapは消える。教材パッケージの定期ジョブ `learnhouse-package-app` はArgo CDの対象外で、古い名前を参照したままになる。配備の前に止め、後で本体と同じ値に替える。`learnhouse.env` を元に戻す配備でも同じ手順を使う。

```bash
k() { kubectl --context mbp16 -n learnhouse "$@"; }
k get cronjob learnhouse-package-app -o yaml > package-app-before.yaml
k patch cronjob learnhouse-package-app --type merge -p '{"spec":{"suspend":true}}'
```

配備が終わり、本体のPodが新しい版で動いたら、本体の値を写して再開する。

```bash
image="$(k get deployment learnhouse -o jsonpath='{.spec.template.spec.containers[0].image}')"
config="$(k get deployment learnhouse -o jsonpath='{.spec.template.spec.containers[0].envFrom[0].configMapRef.name}')"
k set image cronjob/learnhouse-package-app "prepare-course-directories=$image" "app=$image"
k patch cronjob learnhouse-package-app --type json -p "[
  {\"op\":\"replace\",\"path\":\"/spec/jobTemplate/spec/template/spec/containers/0/envFrom/0/configMapRef/name\",\"value\":\"$config\"},
  {\"op\":\"replace\",\"path\":\"/spec/suspend\",\"value\":false}]"
k get jobs --sort-by=.metadata.creationTimestamp | tail -3
```

新しいジョブが1回 `Complete` になることを確認する。

## フォークから更新する

旧画像台帳を使う環境から初めて更新する場合は、Actionsの起動前にアクティビティへの移行を済ませる。 [既存の画像台帳を移す](#既存の画像台帳を移す)

[Deploy LearnHouse](https://github.com/imagepit/learnhouse/actions/workflows/imagepit-deploy.yml)を `imagepit-main` で実行する。既定で[フォークのimagepit-mainブランチ](https://github.com/imagepit/learnhouse/tree/imagepit-main)を使う。別の版を配備する場合は、フォークのブランチから参照できる40桁のコミットSHAを `source_sha` に指定する。

Mac StudioのmacOSランナーで、Community版の `linux/amd64` と `linux/arm64` を順番にビルドする。それぞれ新しいPostgreSQLとRedisで起動し、ヘルスチェック、組織のログイン画面、管理者ログイン、pgvectorを確認する。検証済みのイメージをDocker Hubの非公開リポジトリ `imagepit/learnhouse` にまとめて公開する。同じ版を検証済みなら再利用する。

`promote=false` では公開と検証までで終了する。既定の `promote=true` では、Actionsがダイジェストを `learnhouse-release` にコミットし、Argo CDが変更を検知してmbp16へ同期する。

配備が待機中のままなら、次のコマンドで `learnhouse` ラベルのランナーを確認する。`offline` なら復帰まで、`busy` が `true` なら実行中のジョブが終わるまで配備は始まらない。

```bash
gh api repos/imagepit/learnhouse/actions/runners --jq '.runners[] | select(any(.labels[]; .name == "learnhouse")) | {name, status, busy}'
```

プッシュにはこのリポジトリのGitHub Actions環境 `presenton-dockerhub` の認証情報を使う。Kubernetesでは、`learnhouse` 名前空間の `presenton-dockerhub` imagePullSecretに同じ読み取り認証を設定する。認証を更新する場合は、両方の名前空間のimagePullSecretを更新する。

## 演習の正式採点

JavaのZIPと実行が必要なTypeScriptの穴埋めは[採点サービス](https://github.com/imagepit/exercise-grading)が採点します。Judge0の中継先、証明書、穴埋めを許可する組織とコースは採点サービス側で管理します。受講者PCの練習と従来のCODE課題の `LEARNHOUSE_JUDGE0_API_URL` は変更しません。

### 隔離環境での検証

送受信の契約は `apps/api` で `EXERCISE_GRADING_OPENAPI=/path/to/exercise-grading/openapi.json TESTING=true uv run --frozen pytest src/tests/services/test_exercise_grading.py` を実行して照合します。パスを指定しない試験でも送信項目、認証、異常時の採点待ちを確認します。

検証専用の中継にテスト用のCAで署名したサーバー証明書（SANは `judge0-e2e.invalid`）を配置します。管理端末からこの中継だけに届く一時的なTCP転送をループバックに用意します。Docker Desktopから `host.docker.internal` 経由で到達できることを確認します。転送もコンテナ内のTCP中継もTLSを終端しません。

テスト専用の `ca.crt`、`client.crt`、`client.key`、サーバー証明書のDERのSHA-256を小文字16進64桁で保存した `server.sha256` をGit管理外の所有者専用ディレクトリに置きます。端末のDockerを使い、`apps/e2e` で次を実行します。テスト中はほかの採点を止め、実際の教材・受講者情報や本番用の証明書は使いません。

```bash
bun test features/assignments/code-blanks-runtime.test.ts
export E2E_EXERCISE_GRADING_IMAGE="$LOCAL_GRADING_IMAGE"
export E2E_CODE_BLANKS_LIVE=1
export E2E_CODE_BLANKS_BUNDLE="$TEST_BUNDLE"
export E2E_CODE_BLANKS_TUNNEL_PORT="$TEST_PORT"
bash run-local-runtime.sh "$LOCAL_IMAGE" code-blanks.spec.ts
bash run-local-runtime.sh "$LOCAL_IMAGE" --load --smoke
bash run-local-runtime.sh "$LOCAL_IMAGE" --load
```

証明書は採点サービスだけに渡します。毎回、空の許可一覧から始め、作成したコースだけを許可します。採点サービスと中継の間だけを切断して提出し、復旧後に未採点の確定は409、講師の点数での確定は成功、どちらも再送0件であることを確認します。切り戻し試験では許可を解除し、同じ課題の新規提出が採点待ちになり、中継への接続が増えないことを確認します。

負荷試験はローカルのコンテナID・ラベル・公開ポート・接続先の照合後にログインします。第10章（3実行）と第12章（2実行）を章ごとに5・10・20人で各3回、計210提出します。全員の画面とDBが100点で一致し、期限超過・保留・DB接続エラーがないことを確認します。TCP接続数には言語確認と結果照会も含まれます。基盤担当はゲスト側で試験期間中の実行数525件、所要時間、各回終了時の未完了0件を照合します。未達なら20人での運用は保留します。終了後は転送を止め、検証用証明書と一時ファイルを回収します。

終了時の `TCP setup timeouts before TLS` は、検証用TCP中継から管理端末の一時転送へ接続する際に、0.75秒以内に接続できなかった回数です。TLSデータを1バイトも転送していない段階に限り、合計3秒まで同じ宛先へ接続を試みます。提出数やJudge0の実行期限超過とは分けて記録します。

### 本番への反映と切り戻し

1. [基盤の配備](https://github.com/imagepit/platform/issues/181)が完了し、採点サービス2台の `/readyz` が200を返すことを確認します。切り戻しに備え、配備前の `learnhouse-release` のSHAとイメージのダイジェストを記録し、旧証明書のSecretは残します。
2. 秘密管理経路から `learnhouse` 名前空間のSecret `exercise-grading-client` に `api-keys` を登録します。LearnHouseは採点ごとに `/run/secrets/exercise-grading-client/api-keys` の1行目をBearer鍵として使います。交換時は先に採点サービスの全台で新旧の鍵を受け付け、LearnHouseの切り替えを確認してから旧鍵を外します。
3. 接続先 `LEARNHOUSE_EXERCISE_GRADING_URL` は `http://exercise-grading.exercise-grading.svc.cluster.local` です。承認後に `imagepit-main` で `Deploy LearnHouse` を実行します。同期後に検収コースでJavaのZIPとTypeScriptの穴埋めを提出し、点数・表示・成績を照合します。
4. 採点待ちが続く場合は、接続先、鍵の投影と世代、採点サービスの `/readyz`、コースの許可を確認します。鍵や提出内容は記録に残しません。SecretがなくてもPodは起動します。接続先か鍵がなければ採点を依頼しません。
5. 切り戻すときは `learnhouse-release` を記録した版に戻し、配備定義とイメージの両方を確認します。切り替え中に途切れた採点は自動でやり直しません。講師は提出と試行番号を照合して各設問を採点し、成績を確定します。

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

```bash
kubectl --context mbp16 apply --dry-run=server -k deploy/k8s
kubectl --context mbp16 apply -f deploy/application.yaml
```

Applicationが `Synced`、`Healthy` になり、3つのPVCが `Bound` になったことを確認する。

```bash
kubectl --context mbp16 -n argocd get application learnhouse
kubectl --context mbp16 -n learnhouse get pods,pvc
kubectl --context mbp16 -n learnhouse get pods \
  -o custom-columns='NAME:.metadata.name,IMAGE:.status.containerStatuses[0].imageID'
```

クラスタ内の応答を確認する場合は、ポートフォワードを開く。

```bash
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

```bash
security add-generic-password -a "$(id -un)" -s learnhouse-outline-import-token -w
```

3. LearnHouse のポートフォワードを開く。

```bash
kubectl --context mbp16 -n learnhouse port-forward --address 127.0.0.1 svc/learnhouse 18032:80
```

4. 別の端末で `LEARNHOUSE_API_URL=http://127.0.0.1:18032` と対象の数値ID `LEARNHOUSE_ORG_ID` を環境変数に設定する。組織スラッグの既定値は `imagepit`。別組織では `--org-slug` も指定する。ラッパーが Keychain のトークンを `LEARNHOUSE_API_TOKEN` として子プロセスへ渡す。
5. 対象コレクションを読める Outline API トークンを `outline-import-read-token` に登録する。`-w` が開く対話プロンプトにトークンを入力する。許可する API スコープは `documents.info`、`attachments.list`、`attachments.redirect`。ラッパーが `OUTLINE_API_TOKEN` として渡す。`OUTLINE_API_URL` の既定値は `https://outline.itpit.net`。内部経路を使う場合は接続先を指定する。画像が別ユーザーのアップロードなら、アップロード担当者のトークンか、該当コレクションを読める Outline ワークスペース管理者のトークンを使う。章や親文書の作成者・更新者・共同編集者以外の添付を探すときは `--outline-attachment-user` にそのユーザーの UUID を指定する。

```bash
security add-generic-password -a "$(id -un)" -s outline-import-read-token -w
```

6. Outline 添付のあるコースを取り込む前に、資格情報ブローカーの `r2-read` で短命トークンの発行を依頼する。出力された `approve_url` を開いてパスキーで承認し、`id` を控える。取り込み1回につき承認は1回。取り込み直しでは新しい承認を使う。

```bash
cf_exec="$HOME/Library/Application Support/credential-broker/bin/cf-exec"
"$cf_exec" r2-read --request-only --reason 'LearnHouseのOutline原本を読み取り'
```

ブローカーは Cloudflare アカウント所有のトークンを発行する。取り込みプロセスは `cf-exec` が渡したトークンを `/accounts/{account_id}/tokens/verify` で照合する。応答のトークン ID とトークン値の SHA-256 を S3 互換認証として使い、アカウント ID から R2 エンドポイントを組み立てる。 [アカウントトークンの検証 API](https://developers.cloudflare.com/api/accounts/tokens/methods/verify/) · [Cloudflare R2 の認証仕様](https://developers.cloudflare.com/r2/api/tokens/)

ラッパーは LearnHouse と Outline の Keychain 項目を確認し、取得できない項目があれば項目名を表示して終了する。

### 取り込む

新APIで初めて取り込む前に、組織の `GET /api/v1/orgs/{org_id}/api-tokens` で取り込み用トークンの `token_uuid` を確認する。サーバーの `LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID` と一致するトークンを使う。 [切替時の設定先](#既存の画像台帳を移す)

1. Outlineで `outlineCourse` を含む「コース設定」を開き、文書のURLまたはUUIDを `registry` に設定する。ドライランでコース、章、アクティビティ、画像参照の件数を確認する。ドライランにはR2の承認が不要。

```bash
deploy/run-import-outline-course.sh "$registry" --dry-run
```

2. 対象コースの編集者に編集停止を伝え、自動処理による書き込みも止める。照合から読み戻しまで、同じコースの取り込みを同時に実行しない。
3. アクセスを制限した作業領域を用意する。承認済みのR2読み取り依頼IDを `request_id` に設定し、新しい `--out` に取り込む。

```bash
workdir=$(mktemp -d)
"$cf_exec" --request-id "$request_id" -- deploy/run-import-outline-course.sh "$registry" \
  --out "$workdir/course-1"
```

スクリプトは、対象の全画像をR2で確認してからLearnHouseへ書き込む。HEADがHTTP 401を返した場合は10秒間隔で最大120秒待つ。拡張子のない画像はファイル先頭の形式も照合する。失敗後は原因を解消し、新しい依頼IDと出力先で実行する。保存済みのコース、章、アクティビティは `extra_metadata` で照合して再利用する。

R2の読み取り権限だけを確認する場合は、既存のオブジェクトキーを `probe_key` に設定し、承認済みトークンでHEADと範囲GETを実行する。

```bash
"$cf_exec" --request-id "$request_id" -- deploy/run-import-outline-course.sh --check-r2-object "$probe_key"
```

認証を切り分けるには `--diagnose-r2-object "$probe_key"` を単独で実行する。Cloudflare RESTのバケット情報と、開始直後・30秒後・60秒後のHEADのHTTPステータスを表示する。 [Cloudflareのバケット情報取得API](https://developers.cloudflare.com/api/r2/buckets/methods/get/)

### 演習の直後に既存課題を置く

初回の取り込み後、対象コースの「演習」章に管理画面で課題を作成する。演習原稿には「確認課題を開く」などの案内を、装飾のない独立した1行の段落として1か所だけ置く。見出し、箇条書き、コード例、既存リンクは変換対象外。表示文には角括弧とバックスラッシュを使わない。

環境ごとに次のJSONをGit管理外のファイルに保存し、パスを `links` に設定する。値は演習のOutline文書ID、課題のアクティビティUUID（`activity_` 付き）、原稿の案内文に置き換える。1文書につき1課題とし、同じ課題は複数回指定できない。

```json
[
  {
    "document_id": "00000000-0000-4000-8000-000000000001",
    "activity_uuid": "activity_00000000-0000-4000-8000-000000000002",
    "label": "確認課題を開く"
  }
]
```

通常の取り込みと同じ編集停止・R2読み取りの手順で、毎回同じ設定を渡す。ドライランでも全件を照合し、欠落・重複・別コースや別章の課題があれば書き込み前に終了する。

```bash
deploy/run-import-outline-course.sh "$registry" --assignment-links "$links" --dry-run
"$cf_exec" --request-id "$request_id" -- deploy/run-import-outline-course.sh "$registry" \
  --assignment-links "$links" --out "$workdir/course-linked"
```

LearnHouseに保存する本文だけに相対リンクが付く。課題の公開範囲を確認し、受講者として本文リンクと「次のアクティビティ」の両方から同じ課題を開く。課題の内容・公開状態・必須設定は変更しない。

一部を解除するときは該当行を削除し、全解除するときは `--assignment-links` を省いて再取り込みする。案内は原稿の文面に戻り、指定のない手動追加教材は各章の取り込み教材の後ろに現在の相対順で並ぶ。課題と提出履歴は残る。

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

検証には権限を限定した非公開のOutlineと検証用LearnHouseを使用します。「TypeScript基礎・実行確認」の `advance-type` と `async` を登録し、正常例・型エラー例・時間切れの例と確認用画像を置きます。上記の取り込み手順で `--dry-run` を実行し、章別のエラーがないことを確認します。取り込みを異なるレシート出力先で2回実行し、章順、アクティビティID、本文ハッシュ、例題数、画像表示を照合します。受講ページでは、未接続のときにコードが全行見えて「実行」で収録した結果が出ること、Chromeで接続すると同じボタンで編集後のコードを実行できること、切断すると原本に戻り再接続で編集内容が戻ることを、390px幅でも確認します。専用環境を引き継ぐ場合は非公開のままアクセス権を付与します。

通常のコード掲載に戻すには、Outlineで `lh-exec` の組を言語指定付きのコードフェンスに置き換えます。出力も掲載する場合は別の `text` フェンスに記述し、ドライランと再取り込みで変更を反映します。

### 既存コースに確認クイズを追加する

1. コース設定の登録文書を `registry` に指定する。ドライランの文書数、追加するアクティビティ数、設問形式、対象外理由を確認する。クイズ専用モードはR2の承認を必要としない。

```bash
deploy/run-import-outline-course.sh "$registry" --quizzes-only --dry-run
```

2. 取り込みを承認されたら、組織のAPIトークンの権限で、既存のコースの作成・読み取り・更新に加えて `assignments.action_create` を有効にする。対象トークンは組織管理者が `PUT /api/v1/orgs/{org_id}/api-tokens/{token_uuid}` で更新できる。既存の権限は更新時にも指定する。取り込み中は対象コースの編集を止める。
3. 新しい出力先を指定して確認クイズを取り込む。

```bash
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

```bash
migration_dir=$(mktemp -d)
kubectl --context mbp16 -n learnhouse get configmap learnhouse-outline-image-catalog \
  -o jsonpath='{.data.catalog\.json}' > "$migration_dir/catalog.json"
```

2. マージ済みのcheckoutから実行する。LearnHouseのポートフォワードと組織APIトークンを準備し、確認モードで結果の `images` を退避した台帳の行数と照合する。現在の目安は338件。所属、R2キー、MIME型、既存メタデータとの衝突を解消してから次へ進む。 [接続を用意する](#接続を用意する)

```bash
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json"
```

3. `--apply` で移行する。アクティビティごとに画像情報を保存し、本文と版を含めて読み戻す。途中で失敗した場合は原因を直し、同じ控えから再実行する。確認モードを再度実行し、全件が検証されて `pending: 0` になったことを確認する。

```bash
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json" --apply
deploy/run-import-outline-course.sh --migrate-image-catalog "$migration_dir/catalog.json"
```

4. 取り込み用トークンの識別子 `token_uuid` を、`learnhouse-env` の `LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID` に運用経路から登録する。値は組織のAPIトークン一覧で確認できる `apitoken_…` の識別子を使う。新しいアプリとKubernetes設定を同じリリースで同期する。旧台帳をマウントしないバックアップの取得・転送CronJobも再配備し、新しいバックアップ世代を検証する。 [フォークから更新する](#フォークから更新する) · [バックアップ運用](backup/README.md#初回配備・再配備)
5. Outlineにログインしていない閲覧許可済みの利用者で、旧「Git基礎研修」と取り込み済みのGit基礎を開く。PNG、拡張子なし画像、SVGを含む章で画像を確認し、別の章の画像と閲覧権限のないリクエストが拒否されることを確かめる。署名URLやCookieを検証記録に含めない。
6. 確認が済んだら旧ConfigMapを削除し、控えは切り戻しに備えて保管する。編集を再開する。後続コースの投入は移行担当者が別途判断する。

旧ConfigMapへの適用が失敗したコースの行は、先行移行の対象に含めない。後続コースの投入を再開するときに、Outlineの各コース設定から新しい取り込みコマンドで再取り込みする。本文と名称が同じ場合も、画像情報が欠けていれば既存のアクティビティに保存する。 [コースを取り込む](#outlineからコースを取り込む)

### 切替を戻す

新APIでの取り込みを始める前に旧版へ戻す場合は、保存した台帳でConfigMapを先に用意する。その後、旧版のイメージと配備設定へ戻す。台帳の控えを取った後に取り込んだ画像は、その控えに含まれないため、旧版での配信に必要な行を確認してから切り戻す。

```bash
kubectl --context mbp16 -n learnhouse create configmap learnhouse-outline-image-catalog \
  --from-file=catalog.json="$migration_dir/catalog.json" --dry-run=client -o yaml |
  kubectl --context mbp16 -n learnhouse apply -f -
```
