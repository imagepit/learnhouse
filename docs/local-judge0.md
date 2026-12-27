# LearnHouseでPythonとTypeScriptをローカル実行する

この構成はApple Silicon MacとOrbStackを対象に、LearnHouseの単一ファイルPython・TypeScript演習をChromeから試すためのものです。受講者のPCでJudge0 API、実行ワーカー、Redis、PostgreSQLが起動します。APIの待ち受け先は `127.0.0.1:2358` です。

## 起動

`scripts/local-judge0/` の `setup.sh`、`compose.yaml`、`Dockerfile`、`python-arm64.patch` を同じHTTPS配布先へ置きます。リリースごとに固定のURLを案内してください。

```sh
asset_url='https://配布先の固定URL'
curl -fsS "${asset_url}/setup.sh" -o setup.sh
bash setup.sh "$asset_url"
```

初回はJudge0 1.13.1のイメージを取得し、ARM64のIsolate 2.4、Python 3.12.16、Node.js 24.17.0、TypeScript 5.9.3を含むワーカーをビルドします。インストーラーはPythonとTypeScriptで `42` が出力されることと、型の不一致でTypeScriptがコンパイルに失敗することを確認し、`Judge0 is ready` とローカル実行キーを表示します。配布経路を手元で確認する場合は、`scripts/local-judge0/` をループバック上のHTTPサーバーから配布できます。

セットアップは既定で `https://learnhouse.image-pit.com` からの接続を許可します。ローカルのLearnHouseで確認する場合は、第2引数にそのオリジンを指定します。設定ファイルとキーは `~/.local/share/learnhouse-local-judge0/` に保存されます。Pythonのみの版から更新する場合は、同じオリジンで新しいスクリプトを再実行します。以前のインストーラーの既定値に一致する制限を更新し、既存のキーとデータベースを使います。

## LearnHouseから実行する

1. Chromeでログインし、単一ファイルのPython・TypeScriptレッスンか、公開テストのある同言語のCODE課題を開きます。課題を出すときは、受講者のテスト実行を許可し、編集画面で **公開テストを受講者のPCで実行** をオンにします。合格を保存条件にする課題はサーバーでテストします。
2. **このPCのJudge0に接続** を押し、ローカル実行キーを入力します。レッスンの実行例では、本文の先頭にあるボタンを使います。1回の接続で、レッスン内のPythonとTypeScriptの例をすべて実行できます。Chromeがローカル接続の許可を求めたら許可します。
3. 接続確認が成功したら、レッスンの実行例で **実行**、プレイグラウンドで **このPCで実行**、課題で **テストを実行** を押します。実行例のコードは、接続中だけ変更できます。TypeScriptは型検査の後、生成したJavaScriptを実行します。標準入力は、たとえば `require('node:fs').readFileSync(0, 'utf8')` で読み取れます。標準出力、出力不一致、コンパイルエラー、実行エラー、時間切れは画面で区別できます。
4. **切断** を押すと同じタブのすべてのブロックが未接続に戻ります。保存したキーを消去し、進行中の接続確認と結果取得を中断します。課題とプレイグラウンドは再開するブロックで、レッスンの実行例は本文の先頭で接続し直してください。切断中の実行例は、教材に収録した結果を表示します。Judge0に届いている実行はワーカーの時間制限までに終了します。課題で練習を終えたら、正式な提出を従来どおり行います。

| 処理 | CPU時間 | 実時間 | アドレス空間 | プロセス・スレッド |
| --- | ---: | ---: | ---: | ---: |
| Python実行 | 1秒 | 4秒 | 64,000 KiB | 1 |
| TypeScript型検査・コンパイル | 5秒 | 8秒 | 1,024,000 KiB | 16 |
| TypeScriptから生成したJavaScriptの実行 | 2秒 | 4秒 | 1,024,000 KiB | 16 |

ワーカーは公開APIからの送信でも言語ID `71` と `74` だけを処理し、ほかの言語はコンパイル前に拒否します。TypeScriptのコンパイル枠はワーカーが設定します。TypeScript実行時はAPIで時間を指定しても表の上限までに制限し、CPU時間の猶予を無効にします。提出コードのネットワーク接続は無効です。

ARM64のDocker Desktopでは、APIへの送信から結果取得までがPythonで約2.3秒、短いTypeScriptの型検査と実行で約4.2秒でした。短いTypeScriptの実行プロセスの最大RSSは約48,500 KiBでした。コンパイラを単体で動かした計測では、512,000 KiBのアドレス空間制限でNode.jsの起動に失敗し、768,000 KiBと1,024,000 KiBでコンパイルできました。OrbStackでの計測は未実施です。

## 停止

```sh
cd ~/.local/share/learnhouse-local-judge0
docker compose stop
```

レッスンではサーバー実行を選べます。CODE課題のテストをサーバー実行に戻すときは、講師が **公開テストを受講者のPCで実行** をオフにします。Pythonのみのワーカーへ戻す場合は、過去の配布版を別の `LEARNHOUSE_JUDGE0_DIR` にセットアップします。先に現在の環境を停止し、待ち受けポートを空けてください。データを分離する場合は、インストーラー実行時の `COMPOSE_PROJECT_NAME` も別名にします。

## 検証用のLearnHouseで確認する

フォークからビルドしたローカルイメージを渡すと、専用のデータベースとLearnHouseを起動し、Judge0の応答を模擬するPlaywrightテストを実行できます。

```sh
docker build --build-arg LEARNHOUSE_PUBLIC=true -t learnhouse-local-runtime:verify .
bash apps/e2e/run-local-runtime.sh learnhouse-local-runtime:verify
```

実機テストも実行するときは、Judge0が検証用オリジン `http://localhost:18043` を許可するようにセットアップし、`E2E_LOCAL_JUDGE0=1` と起動時に表示されたキーを `E2E_LOCAL_JUDGE0_KEY` に設定してから同じコマンドを実行します。ChromeからのPython・TypeScript実行に加え、Judge0 APIへの直接送信で実行上限と非対応言語の拒否を確認します。実機テストのトレースには実行キーを記録しません。
