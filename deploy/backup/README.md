# LearnHouseのGoogleドライブバックアップ

CORE-222のバックアップ運用。毎日06:00 JSTに取得し、06:30 JSTにGoogleドライブの所有者限定フォルダ `BACKUP/learnhouse` へ転送する。各世代の `learnhouse.tar.gz` にはPostgreSQL 16の論理ダンプ、アップロードした教材ファイル、Outline画像台帳を収める。講座・教材本文・受講者・提出・採点はDBに含まれる。転送Jobは保存先の所有権と、今回の保存に必要な空き容量を確認し、データ全体を読み戻してSHA-256が一致してから完了印 `COMPLETE.json` を登録する。

直近14日分を保持し、日数を過ぎた場合も最新の検証済み2世代を残す。期限を過ぎた検証済み世代はGoogleドライブのゴミ箱へ移す。未完了・同名重複・未知の世代は調査用に残す。教材PVCと台帳はDB取得の前後で照合し、変更を検出したらその世代を公開しない。DBとファイルシステムで共通のトランザクションはないので、切替・移行直前に整合した復元点が必要な場合は教材更新を止めてから単発取得する。

OutlineのR2原本は既存のOutlineバックアップで復旧する。Redis上の一時セッションやキャッシュは対象外。DB接続・OAuth・JWT・R2認証などのSecretは障害時に既存の運用経路で再登録する。アーカイブは利用者データを含むため、ダウンロードと復旧先は運用担当者に限定する。保存先は他の利用者と共有せず、アーカイブに追加の暗号化は施さない。

## 初回配備・再配備

`deploy/backup` はアプリ配備から独立したKustomize入口。転送JobはPlane名前空間で既存Outline用Drive認証を参照する。取得JobはLearnHouse名前空間でDBと教材PVCを読み取り、ステージングPVCに書き込む。転送JobにはそのステージングPVだけをノード上の読み取り専用パスで渡す。PVを再作成した場合は、下の手順で新しい割り当てを確認して再配備する。

Kustomizeは共通のDrive転送コードを `imagepit/platform` の `backup/` から取得する。以下の手順を実行する端末では、同リポジトリをHTTPSで読み取れるGit認証を設定する。

本番のJobは `/drive-common/drive_loader.py` を使う。ローカルで `LEARNHOUSE_DRIVE_TRANSPORT_DIR` を設定した場合は、そのディレクトリから読み込む。設定がなければ、リポジトリの親にある `platform/backup`、`imagepit/infra/backup`、`/Users/imagepit/Documents/imagepit/infra/backup` の順に探す。最後の2つは共有部品の移行期間中に使う。

1. 初回は停止状態でリソースを作成し、取得Jobを1回実行する。Jobが完了し、`stage=capture` と `result=verified` がそろうまで待つ。

   ```sh
   kubectl kustomize deploy/backup | kubectl --context mbp16 apply -f -
   kubectl --context mbp16 -n learnhouse create job learnhouse-backup-capture-manual \
     --from=cronjob/learnhouse-backup-capture
   kubectl --context mbp16 -n learnhouse logs -f job/learnhouse-backup-capture-manual
   ```

2. ステージングPVとノードの照合を含むレンダリングを使い、転送Jobを1回実行する。取得から6時間以内に起動する。Jobの完了と `stage=drive`、`result=verified` を確認し、出力の `generation` を控える。

   ```sh
   python3 deploy/backup/render.py | kubectl --context mbp16 apply -f -
   kubectl --context mbp16 -n plane create job learnhouse-backup-drive-manual \
     --from=cronjob/learnhouse-backup-drive
   kubectl --context mbp16 -n plane logs -f job/learnhouse-backup-drive-manual
   ```

3. ドライブから取得した世代を隔離環境で復元する。以下の `GENERATION` に転送Jobが返した識別子を設定する。Job引数の末尾にある `transfer` を `restore-check` に変更し、世代識別子を追記する。検証はJob内のローカルソケット限定の空PostgreSQLと空ディレクトリで行う。

   ```sh
   kubectl --context mbp16 -n plane create job learnhouse-backup-restore-check \
     --from=cronjob/learnhouse-backup-drive --dry-run=client -o json |
     jq --arg gen "$GENERATION" '
       .spec.template.spec.containers[0].args[-1] = "restore-check" |
       .spec.template.spec.containers[0].args += [$gen] |
       .spec.template.spec.volumes |= map(select(.name != "staging")) |
       .spec.template.spec.containers[0].volumeMounts |= map(select(.name != "staging")) |
       .spec.template.spec.nodeSelector = {"kubernetes.io/arch":"amd64"}
     ' | kubectl --context mbp16 apply -f -
   kubectl --context mbp16 -n plane logs -f job/learnhouse-backup-restore-check
   ```

4. 照合と復元が成功したら定時実行を有効にする。再配備時にも同じ入口を使う。予定外の単発実行は、対象CronJobと同じ処理が動いていないことを確認してから起動する。

   ```sh
   python3 deploy/backup/render.py --enable | kubectl --context mbp16 apply -f -
   kubectl --context mbp16 -n learnhouse get cronjob learnhouse-backup-capture
   kubectl --context mbp16 -n plane get cronjob learnhouse-backup-drive
   ```

5. 最初の定時実行は単発と区別して検収する。両Jobの `Complete`、当日の世代が一致すること、転送Jobの `retention` と `drive` が `verified` であることを確認する。運用を止める場合は両CronJobの `spec.suspend=true` を設定する。

## 日次監視

共通バックアップ台帳の `LH-CAP`（06:00）と `LH-DRIVE`（06:30）を朝の点検に含める。次のコマンドを両方の完了予定後に実行する。

```sh
python3 deploy/backup/monitor.py
```

共通の判定器でCronのUID、定時Job名、完了状態とログを確認する。手動で起動したJobや前日の世代は当日の成功に数えない。Drive転送の検証記録は、同じ日の取得Jobが返した世代、バイト数、SHA-256と一致する必要がある。

転送が正常なら、別の読み取り専用Jobで当日の世代をDriveから再確認する。完了印を読み戻し、アーカイブのメタデータを転送時の記録と照合する。フォルダまたはファイル欠落は `drive.result=missing`、認証や照合の失敗は `unconfirmed` とする。どちらも正常にはならない。監視Jobは定時の取得・転送を再実行しない。初回の定時検収では、これに加えて再取得と隔離復元も行う。

`--receipt-only` を付けると、監視Jobを作らずに共通判定の結果を取得する。定時Jobが正常な場合も、Driveを再照合するまで、このオプションで `healthy=true` は返さない。

## 障害時の復旧

Googleドライブから復元する世代の2ファイルを、運用担当者だけがアクセスできる新しいディレクトリへ取得する。`COMPLETE.json` の世代と `archive.bytes`・`archive.sha256` を実ファイルと照合し、アーカイブを展開する。対応するLearnHouseイメージとpgvector付きのPostgreSQL 16を準備する。

1. 新規DBへ `pg_restore --exit-on-error --no-owner --no-privileges` で `database.dump` を復元する。LearnHouse用の所有者・接続設定で投入し、同じDBに上書き復元しない。
2. 展開した `content/` の中身を新規PVCの `/app/api/content` へ復元する。`catalog.json` から `learnhouse-outline-image-catalog` ConfigMapを登録する。登録コマンドは[画像台帳の手順](../README.md#検証環境へ反映する)を参照する。
3. 復旧先で講座を開き、教材ファイル、Outline参照画像、受講・提出記録を照合する。Outline側にも障害がある場合は[Outline復旧手順](https://github.com/imagepit/imagepit/blob/main/ops/operation/outline-drive-backup.md)に従う。

## 教材ZIPのGoogleドライブ保存

教材ZIPの保存、照合、復元は [LearnHouse #78](https://github.com/imagepit/learnhouse/issues/78) の専用ジョブで行う。公開版の保存を組織ごとに有効にでき、管理者は保存版を選んで新規下書きに復元できる。転送先は専用のGoogleドライブのみで、日次の保持期間は適用されない。Drive上で消失した過去版の復元は保証できない。

### 配備前の確認

共通転送部品は [platform PR #164](https://github.com/imagepit/platform/pull/164) の `58d01f35676753dff80b7bfa208c66bbcce5c944` を採用した。自動反映の対象は `deploy/k8s` に限られる。配備にはリリース側の教材専用レンダラーの出力を使う。

1. `learnhouse-content` を読み書きできるノードを確認し、そのノードに専用ディレクトリ `/var/lib/learnhouse-package-exchange` を UID/GID `1001:1001`、モード `0700` で用意する。両ジョブは同じノードに固定される。ディレクトリはシンボリックリンクを含まないローカルパスとし、両ジョブが交換領域を、アプリジョブが教材PVCを読み書きできることを確認する。交換領域は専用の `hostPath` とし、日次のステージングや他の永続ボリュームと共有しない。教材ジョブと交換ボリュームはVeleroの取得対象から除外する。R2バックアップが列挙するPVCも交換領域には作らない。保存確定待ちのZIPは既存仕様でDBにも保持されるため、DB全体の論理ダンプには取得時点の未確定ZIPが含まれ得る。保存成功後にアプリがDBのZIPを消去する。
2. 組織IDをキー、保存先の別名を値にしたJSONを `LEARNHOUSE_PACKAGE_DESTINATIONS` に設定する。例は `{"org_example":"training-example"}`。同じJSONをLearnHouse APIの環境変数と、`learnhouse` 名前空間の `learnhouse-package-api` ConfigMapの `LEARNHOUSE_PACKAGE_DESTINATIONS` キーに渡す。教材アプリジョブは後者から読む。既存のDB接続とアプリ設定を参照し、復元先の教材PVCを使用する。
3. 運用側で組織ごとに専用の親フォルダと、その直下の `教材アーカイブ` を所有者限定のMy Driveに用意する。親およびアーカイブのID、所有者メールアドレス、組織ID、別名を確認する。`plane` 名前空間の `learnhouse-package-drive-destinations` Secretに、次の形のJSONを `allowlist.json` として登録する。Secretに `velero.io/exclude-from-backup=true` のラベルを付ける。アプリから受け取る組織IDと別名はこの許可表で照合する。例示値は検証用の実値に置き換え、登録値はリポジトリ外で管理する。

   ```json
   {
     "org_example": {
       "destination": "training-example",
       "root_id": "exampleArchiveFolderId",
       "root_parent_id": "exampleParentFolderId",
       "owner_email": "owner@example.invalid"
     }
   }
   ```

4. Driveジョブは `plane` の既存 `outline-backup-drive-production` Secretの `rclone.conf` を読み取り専用で参照する。登録された所有者としてアクセスする `drive` リモートを確認する。更新可能な設定コピーはDrive Podのメモリー内一時領域に置く。アプリPodはDB認証を、Drive PodはDrive認証と許可表を受け取る。
5. 教材ワーカーが入ったAPIイメージと、`sh`、`cat`、Python 3.10以降、CA証明書を備えるDrive用イメージをダイジェストで指定する。Drive用イメージは `plane` から取得できるものを使う。リリース側では、ダイジェストを固定した公式のrclone 1.75.1から初期化コンテナが実行ファイルだけを専用ボリュームにコピーする。初期化コンテナは認証情報や教材にアクセスしない。標準のリリースイメージではリポジトリの `apps/api` に対応する作業ディレクトリは `/app/api`。単体APIイメージでは `--api-workdir /app` を指定する。いずれも作業ディレクトリ内の `.venv/bin/python` で `python -m src.services.courses.package_worker --root /exchange` を実行する。
6. 採用済みのコミットを含むローカルのplatformチェックアウトを用意してレンダリングする。下の変数には対象イメージ、ノード、APIの実際のConfigMap名を設定する。レンダラーは指定したコミットのGitオブジェクトから転送部品を同梱し、停止中の2つのCronJobとDriveプログラムのConfigMapを標準出力に書く。

   ```sh
   python3 deploy/backup/render_packages.py \
     --platform-checkout "$PLATFORM_CHECKOUT" \
     --api-image "$API_IMAGE" --drive-image "$DRIVE_IMAGE" \
     --api-config-map "$API_CONFIG_MAP" --exchange-node "$EXCHANGE_NODE" \
     > packages-rendered.yaml
   ```

両CronJobは毎分を予定し、各ジョブの重複起動を禁止する。検証環境で初版と改訂版を保存し、Drive上の件数と実ファイルのSHA-256を照合する。中断後に再試行して件数が増えないことと、名前変更後の旧版を指定して新規下書きへ戻せることを確認する。停止中に残った要求は再開時に処理IDとリース期限で照合する。定時実行を有効にする対象に応じて `--enable-app`、`--enable-drive` を個別に追加して再レンダリングする。組織の自動保存はAPIの組織設定でも有効にする。目視で停止状態と名前空間を確かめてから、リリースの配備手順で反映する。日次用の有効化は従来の入口で行う。

### APIの保存先と読み戻しの確認

本番では組織ごとの別名を1件のConfigMapで管理する。APIのDeploymentには、Argo CDのApplicationのKustomizeパッチで、既存の `envFrom` の末尾に `configMapRef.name: learnhouse-package-api` を追加する。教材アプリジョブも同じConfigMapを参照する。Applicationを作り直す際は、従来のパッチを残してこの参照を復元する。保存先を変更した場合は両方のジョブの停止と、APIの再起動を伴う。管理画面で保存先と有効状態を確認してから処理を再開する。

rclone 1.75.1は転送上限を丸める場合がある。今回の固定版は教材専用の読み戻しでこの差を吸収し、取得後のサイズとSHA-256を厳密に照合する。旧版で転送済みのZIPが読み戻し時に失敗した場合は、保存を新たに要求せず、同じ版の「再試行」を使う。Driveの所有権、親フォルダ、ファイルIDと全量を再確認してから台帳を確定する。

### 教材ファイルの権限と保存時点

教材側は初期化コンテナだけを UID 0、GID 1001、追加権限なしで動かす。教材ボリュームだけをマウントし、root 所有の `orgs`、各組織と直下の `courses` ディレクトリのグループを1001にしてグループの読み書き、検索と継承を有効にする。既存コースの中身は変更しない。組織ディレクトリがリンクの場合や権限の準備ができない場合は起動を止める。初回は検証用のボリュームで所有者とモードを控え、切り戻し時は既存ディレクトリを元の設定へ戻す。通常の両処理は UID/GID 1001 で動く。

共同編集の保存時は本文と画像参照だけを一時的に台帳に残す。5分間の無変更後、教材ワーカーがその版の素材を取得して固定する。素材の中身は確定時点のものになる。取得できない場合は未保存になる。Outline 画像の取得には既存の `learnhouse-outline-r2` の読取設定を教材側で使う。ZIP の転送先は Google ドライブだけとする。字幕やチャプター、サムネイルを伴う動画と未対応の埋め込みは、欠落を防ぐため保存を止める。

### 監視と再開

1件の転送が終わるまで、次の版はDBで待機する。転送の期限は引き渡した時点から数え、手動の再試行で試行回数をリセットする。自動保存を承認した管理者の権限が失効した場合は、現任の管理者が保存先と対象範囲を確認して再承認する。

一覧再構築の全体の制限は既定で24時間。転送側の `--recover-seconds` で変更できる。版ごとの制限は840秒。時間切れは `recovery_incomplete` と終了コード3を返し、途中の一覧を出力しない。実行環境のジョブにも十分な制限時間を設定し、新しい出力名で再実行する。固定した共通部品と合成データで検証する場合は `deploy/backup` で `LEARNHOUSE_PLATFORM_CHECKOUT=/path/to/platform python3 -m unittest test_package_drive` を実行する。

交換領域には処理IDとリースごとのディレクトリが作られる。アプリは `request.json` と保存用の `upload.zip` がそろってからディレクトリをアトミックに公開する。保存・照合・復元のいずれもZIPは最大537919488バイト。Drive側は照合・復元用の `download.zip`、最後に `result.json` をアトミックに公開する。リースはアプリ時刻から900秒で、両ジョブは同じノードの時計を使う。アプリが処理結果を確認し、完了または失効したディレクトリを消去する。Driveジョブは自分の一時ファイルを清掃する。

通年研修は `教材アーカイブ/通年研修`、新人研修は `教材アーカイブ/新人研修/<年度>年度` に分かれる。その下のフォルダ名にはコースIDと保存時のコース名を使う。名前はNFCに正規化し、Drive共通部品が受け付ける文字に揃える。ファイルは `v-<version>-<sha256>.zip`。同一版の再送は同じフォルダ内の既存ファイルを読み戻して確定する。復元と照合は台帳で確定済みのDriveファイルIDを指定し、ZIP全体のサイズとSHA-256を再照合する。

運用では組織管理画面の失敗理由、滞留時間、未保存版を点検し、両CronJobの最終起動時刻とDriveの固定理由ログを確認する。ジョブの完了状態と、教材ごとの保存・照合結果は別に確認する。`transfer_failed` や `transfer_timeout` はジョブ稼働状況とリースを調べる。`storage_full` はDriveとノードの空きを、`permission_denied` と `scope_mismatch` は所有者、親ID、許可表とアプリ設定を確認する。`duplicate_file`、`archive_mismatch`、`missing_file` は対象版の台帳とファイルIDを調べる。原因を解消した後、APIの既存の再試行操作を使う。

停止する際は両方の有効化フラグを外して再レンダリングし、実行中のJob終了を待ってから切り戻す。CronJobを停止すると新規の定時Jobが止まる。交換領域の中に残ったリースとDBの未処理版は、再開したアプリジョブが処理する。Drive上の保存版と教材台帳は切り戻し時にも保持する。

### 消失した版台帳を再構築する

1. 両CronJobを停止し、実行中のJobが終了してから始める。Driveジョブと同じプログラム、許可表、認証で、運用担当者だけが読み出せる専用の出力ディレクトリを使った単発Jobを実行する。出力は交換領域の外に置く。Driveジョブのシェル入口に `--recover /recovery/verified-versions.json` を追加すると、同梱済みの `package_drive.py` が検証結果を書き出す。出力先は既存ファイルがない絶対パスとする。
2. 対象は許可表に登録されたアーカイブ。Drive上の親・所有者・共有範囲・ファイルID、パスとファイル名、ZIP全体と個々の収録ファイルのSHA-256、manifestの組織・コース・版・revision・記録日時、`course.json` の名前を照合する。保存確認済みの版は `versions` に、確認できないファイルや一覧を取得できない枝は `quarantined` の件数に反映される。枝全体を確認できない場合は1件に数える。Drive上のファイルは移動せず、公開リンクの作成や削除も行わない。
3. 出力が `{"versions":[...],"quarantined":0}` の形であることと件数を確認する。`quarantined` が正なら、対象枝の権限、重複や不一致を調査してから取り込み対象を判断する。出力にはコース名とDrive IDが含まれるため、アクセスを限定した経路でアプリ側へ引き渡す。稼働時と同じDB接続、組織設定、`LEARNHOUSE_PACKAGE_DESTINATIONS` を使い、作業ディレクトリから運用担当者が明示的に実行する。

   ```sh
   .venv/bin/python -m src.services.courses.package_worker --recover /recovery/verified-versions.json
   ```

4. 取り込み件数、変更済み台帳との衝突と隔離件数を確認する。取り込んだ1版をAPI経由で照合し、隔離環境の新規下書きに復元する。照合できたら単発Jobの出力を運用手順に従って片付け、両CronJobを再開する。

### ローカル試験

次のコマンドで、共通部品のインタフェースを実装した代替を使って転送、異常系、台帳再構築を確認する。教材と日次の停止・有効化もそれぞれ検証する。platformのチェックアウトやDrive認証は不要。`LEARNHOUSE_APP_CHECKOUT` には配備するアプリのソースがあるディレクトリを指定する。教材ZIPの形式を検証するために使用する。

```sh
LEARNHOUSE_APP_CHECKOUT=/path/to/imagepit-main python3 -m unittest discover -s deploy/backup -p 'test_package_drive.py'
```
