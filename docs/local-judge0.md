# LearnHouseのコードを自分のMacで実行する

Apple SiliconのMacで、Python・TypeScript・Java・Go・Rust・C#をChromeから試せます。Docker DesktopかOrbStackを起動し、使うエンジンを選んでください。Intel版Macやほかのエンジンでは導入できません。2026年12月29日にDocker Desktopで新規導入と旧版からの更新を確認しました。OrbStackでの追加4言語の検証は未実施です。

受講者のPCでJudge0 API、実行ワーカー、Redis、PostgreSQLが起動します。APIの待ち受け先は `127.0.0.1:2358` です。

## 初めて導入するときと更新するとき

受講者はターミナルで次のコマンドを実行します。導入に使うファイルは、公開リポジトリの [imagepit/local-judge0](https://github.com/imagepit/local-judge0) から取得します。GitHubやLearnHouseへのログインは必要ありません。

```bash
asset_url='https://raw.githubusercontent.com/imagepit/local-judge0/a537f9c38c77282dcc283b10c52979f0f9fa60ee'
curl -fsS "${asset_url}/setup.sh" -o setup.sh
bash setup.sh "$asset_url"
```

URLの英数字40桁はコミットSHAで、案内した後にファイルの内容が変わらないように固定しています。`scripts/local-judge0/` を更新したら、同じファイルを `imagepit/local-judge0` にもコミットします。上のURLをそのコミットSHAに書き換え、受講者に新しいURLを案内します。

初回はJudge0 1.13.1を取得し、ARM64のisolate 2.4と下表の実行環境を含むワーカーをビルドします。6言語の出力が `42` になり、Python以外の5言語で型の不一致を検出でき、JavaからH2に接続できると、`Judge0 is ready` とローカル実行キーが表示されます。キーは接続時に使います。ログやスクリーンショットには残さないでください。

**以前の版を使っている場合**も、上のコマンドを同じ導入先とオリジンで再実行します。以前のキーとデータベースは引き継がれます。Pythonのみの版で設定された古い上限は更新されます。Python・TypeScript版から4言語を追加するために `judge0.conf` を変更する必要はありません。Javaの例で `No suitable driver found for jdbc:h2:` と表示された場合や、画面で言語に対応していないと表示された場合も、更新後に接続し直してください。

既定のオリジンは `https://learnhouse.image-pit.com`、設定ファイルの保存先は `~/.local/share/learnhouse-local-judge0/` です。ローカルで検証する場合は、ループバック上のHTTPサーバーから資材を配布し、`bash setup.sh "$asset_url" http://localhost:18043` のように第2引数でLearnHouseのオリジンを指定できます。別のオリジンを使うときは、先に既存環境を停止し、`LEARNHOUSE_JUDGE0_DIR` と `COMPOSE_PROJECT_NAME` をそれぞれ別の値にしてください。

## 言語とコードの書き方

対象は標準ライブラリだけを使う1ファイルのコードです。外部パッケージの追加や複数ファイルのビルドには対応していません。Javaだけは、実行時にデータベースH2のドライバーも使えます。Judge0のAPIは標準の登録名を返すので、画面が接続時に照合する名前と実際の版は異なります。

| 言語ID | Judge0 1.13.1の登録名 | ワーカーの実行環境 | ファイルと条件 |
| ---: | --- | --- | --- |
| 71 | Python (3.8.1) | Python 3.12.16 | `script.py` |
| 74 | TypeScript (3.7.4) | TypeScript 5.9.3、Node.js 24.17.0 | `script.ts` を型検査して実行 |
| 62 | Java (OpenJDK 13.0.1) | Temurin 21.0.13.1+2 | `Main.java` の `Main` クラスに `main` を置く |
| 60 | Go (1.13.5) | Go 1.27.5 | `main.go` の `package main` に `main` 関数を置く |
| 73 | Rust (1.40.0) | Rust 1.101.0、Edition 2024 | `main.rs` の `main` 関数から開始 |
| 51 | C# (Mono 6.6.0.161) | .NET 10.0.16、Roslyn | `Main.cs` のクラス名は自由。トップレベルの文も使用可 |

Javaは `jlink` で組み込んだモジュール（`java.base`、`java.compiler`、`jdk.compiler`、`java.logging`、`java.net.http`、`java.sql` とその依存先）を使えます。実行時のクラスパスにはH2 2.3.232を加えてあり、`DriverManager.getConnection("jdbc:h2:mem:lesson")` のようにメモリ上のデータベースへ接続できます。コンパイル時のクラスパスには加えていないため、`org.h2` のクラスは `import` できません。LombokやThymeleafなど、ほかのライブラリを `import` するレッスンの実行例では、接続中も教材に収録した結果を表示します。Goはcgoを無効にしてビルドした標準ライブラリを使います。C#はインバリアントモードで動作するため、言語や地域に依存する書式に制限があります。

## LearnHouseから実行する

1. Chromeでログインし、レッスンの実行例、プレイグラウンド、公開テストのあるCODE課題のいずれかを開きます。課題では講師が受講者のテスト実行を許可し、**公開テストを受講者のPCで実行** をオンにします。公開テストの合格を保存条件にする課題はサーバーでテストします。穴埋めの練習には課題に保存した言語IDを使います。
2. **このPCのJudge0に接続** を押し、ローカル実行キーを入力します。Chromeがローカル接続の許可を求めたら許可します。レッスンでは本文の先頭から接続します。表示中の節に登場する対応言語だけを順に確認し、接続をレッスン内で共有します。
3. レッスンの実行例では **実行**、プレイグラウンドでは **このPCで実行**、課題では **テストを実行** を押します。接続できた言語の実行例はコードを変更できます。標準出力、出力不一致、コンパイルエラー、実行時エラー、時間切れを画面で区別できます。TypeScriptの標準入力は `require('node:fs').readFileSync(0, 'utf8')` で読み取れます。
4. **切断** を押すと同じタブの全ブロックが未接続に戻ります。保存したキーを消去し、接続確認と結果取得を中断します。Judge0に届いた実行はワーカーの制限時間までに終了します。未接続の実行例では収録済みの結果を表示します。

練習の結果は成績や提出状態に反映されません。課題は別途提出してください。コードの穴埋めの正式な採点で、複数の書き方を認める空欄を自動採点できるのはTypeScriptだけです。

## 制限と計測結果

| 処理 | CPU時間 | 実時間 | アドレス空間 | プロセス・スレッド |
| --- | ---: | ---: | ---: | ---: |
| Python実行 | 1秒 | 4秒 | 64,000 KiB | 1 |
| TypeScript型検査・コンパイル | 5秒 | 8秒 | 1,024,000 KiB | 16 |
| TypeScriptから生成したJavaScriptの実行 | 2秒 | 4秒 | 1,024,000 KiB | 16 |
| Java・Rust・C#のコンパイル | 5秒 | 8秒 | 1,024,000 KiB | 64 |
| Java・Rust・C#の実行 | 2秒 | 4秒 | 1,024,000 KiB | 64 |
| Goのコンパイル | 5秒 | 8秒 | 2,048,000 KiB | 64 |
| Goの実行 | 2秒 | 4秒 | 2,048,000 KiB | 64 |

6言語以外はコンパイル前に拒否します。ネットワーク接続は無効です。コンパイルが必要な5言語では、APIで指定したCPU時間の猶予を無効にします。C#はDLLの読み込みに必要なため、コンパイル・実行ともに同時に開けるファイルを256、ファイルサイズの上限をコンパイル時に32 MiB、実行時に16 MiBにします。

Goのプログラムは、起動時に約700 MiBのアドレス空間を予約します。上限が1,024,000 KiBだと、コンパイルと実行がまれに異常終了するため、Goだけ2,048,000 KiBにします。予約した分をすべてメモリとして使うわけではありません。

Apple SiliconのDocker Desktopで、接続確認と同じ短いコードを言語ごとに3回実行しました。起動済みのワーカーに1件ずつ送信し、250ミリ秒間隔で結果を照会しました。次の値はAPI送信から結果取得までの秒数です。

| 言語 | 1回目 | 2回目 | 3回目 | 接続確認の期限 | 実行1件の期限 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python | 2.081 | 2.087 | 2.096 | 8 | 30 |
| TypeScript | 5.201 | 5.190 | 5.194 | 15 | 20 |
| Java | 3.122 | 3.118 | 3.666 | 15 | 20 |
| Go | 3.107 | 3.107 | 3.117 | 15 | 20 |
| Rust | 3.135 | 3.134 | 3.132 | 15 | 20 |
| C# | 3.122 | 3.121 | 3.141 | 15 | 20 |

追加4言語は最長3.666秒でした。コンパイルと実行の実時間上限の合計12秒に通信や待ち行列の時間を見込み、ブラウザーの期限はTypeScriptと同じにしました。

ワーカー内の追加分はJava 84 MiB（H2を含む）、Go 204 MiB、Rust 569 MiB、C# 145 MiBの合計1,002 MiBです。共通ローダーを含めると約1,003 MiBです。導入先で次のコマンドを実行して測れます。Judge0本体、ビルド用イメージ、キャッシュ、データベースには別途空き容量が必要です。

```bash
docker compose exec workers sh -c 'cd /usr/local/core241-native && du -sm java go rust dotnet /lib/ld-musl-aarch64.so.1'
```

## 停止

```bash
cd ~/.local/share/learnhouse-local-judge0
docker compose stop
```

PCのJudge0を停止したら、レッスンの実行例で **切断** を押すと収録済みの結果を確認できます。CODE課題のテストをサーバー実行に戻すときは、講師が **公開テストを受講者のPCで実行** をオフにします。Pythonのみのワーカーへ戻す場合は、過去の配布版を別の `LEARNHOUSE_JUDGE0_DIR` にセットアップします。先に現在の環境を停止し、待ち受けポートを空けてください。データを分離する場合は、インストーラー実行時の `COMPOSE_PROJECT_NAME` も別名にします。

## 検証用のLearnHouseで確認する

フォークからビルドしたローカルイメージを渡すと、専用のデータベースとLearnHouseを起動し、Judge0の応答を模擬するPlaywrightテストを実行できます。

```bash
docker build --build-arg LEARNHOUSE_PUBLIC=true -t learnhouse-local-runtime:verify .
bash apps/e2e/run-local-runtime.sh learnhouse-local-runtime:verify local-runtime.spec.ts lesson-exec-pair.spec.ts code-blanks.spec.ts
```

実機テストも実行するときは、Judge0が検証用オリジン `http://localhost:18043` を許可するようにセットアップし、`E2E_LOCAL_JUDGE0=1` と起動時に表示されたキーを `E2E_LOCAL_JUDGE0_KEY` に設定してから同じコマンドを実行します。Chromeから6言語の実行とJava・TypeScriptの穴埋めの練習を確認します。Judge0 APIへの直接送信で、実行上限とネットワーク遮断、非対応言語の拒否を確認します。実機テストのトレースには実行キーを記録しません。

旧ワーカーでの再導入案内を実機で確かめる場合は、更新前に `E2E_LOCAL_JUDGE0=1`、`E2E_LOCAL_JUDGE0_OLD=1`、旧版のキーを `E2E_LOCAL_JUDGE0_KEY` に設定し、次のテストだけを実行してください。更新後は `E2E_LOCAL_JUDGE0_OLD` を解除します。

```bash
bash apps/e2e/run-local-runtime.sh learnhouse-local-runtime:verify lesson-exec-pair.spec.ts -g 'old worker'
```
