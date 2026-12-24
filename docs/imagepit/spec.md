# IMAGEPIT版LearnHouseの独自仕様

[IMAGEPIT版の入口](../../IMAGEPIT.md) / [アーキテクチャ](architecture.md)

上流1.4.5の基点`6e5f3d20`からの履歴と現在の実装に基づく仕様です。機能の存在と、配備先で有効かどうかは区別します。履歴はリポジトリ直下の`git log --oneline 6e5f3d20..HEAD`で追跡できます。

## 独自機能の一覧

| 機能 | 主な仕様 | 追加・改変履歴 |
| --- | --- | --- |
| 教材向けリッチMarkdown | 課題説明、解説、設問とレッスン用ブロックにMarkdown表示を追加。学習用コールアウト、手順、コード、ファイルツリー、Mermaidに対応 | `ab7921eb`、`3c352804` |
| Outline画像 | アクティビティの閲覧権限と保存済みの画像情報による認可、R2原本、任意のWebPプレビュー、遅延読み込み、拡大表示 | `40337ccc`、`79f78bd4`、`54635706`、`c5cfd2de` |
| 章リーダー | H2でレッスンを分割し、固定目次と前後のセクション移動を提供 | `142105c8` |
| 確認クイズ | 条件を満たすクイズを1問ずつ表示し、最後に提出。解説と正解は採点・公開条件に従って表示 | `6e3bc7f0`、`7fa4cc14` |
| 記述式の複数行回答 | 手動採点の短答設問で、講師が複数行の回答欄を選べる | [#54](https://github.com/imagepit/learnhouse/issues/54) |
| 受講画面の言語 | 日本語と英語で実行例、回答の保存・提出、採点待ち、修了を案内 | [#55](https://github.com/imagepit/learnhouse/issues/55) |
| 成績表・レポート | 章ごとの課題・成績表示と、企業・開催回別PDF・CSV | `b8b17345`、`1b6412be`、`463143bc`、`26afd6b2` |
| 学習計画 | グループごとに学習パスの章を日付へ割り当て、受講者のダッシュボードにカレンダーで表示 | [#67](https://github.com/imagepit/learnhouse/issues/67) |
| ローカルJudge0 | 単一ファイルPythonと公開テストを受講者PCで練習 | `5be122a8` |
| TypeScriptのコード穴埋め課題 | 許可したコースの正式採点を専用Judge0に送り、実行できなかった提出を講師が手動で確定 | [#59](https://github.com/imagepit/learnhouse/issues/59) |
| 計測・配備・復旧 | DB接続取得の計測、同時負荷試験、Community版のGitOps配備、Driveバックアップ | `895adcdf`、`8b72a5eb`、`f9ebdb51` |

## 教材向けリッチMarkdown

課題の説明・解説とタスク説明は`plain`と`markdown`を持ち、既存データの既定値は`plain`です。設問にも形式を保持します。Markdownは最大100,000文字で、APIが保存時に検証します。レッスンのTiptapエディターにはリッチMarkdownブロックを追加しています。

表示はGFM、学習用コールアウト、手順、ファイルツリー、注釈付きコードとコピー、Mermaid図に対応します。MermaidはPeleで描画します。HTMLは`skipHtml`で除外し、形式がMarkdownでない場合や表示上限を超えた場合はプレーンテキストで表示します。

デザインシステムから必要な部品とスタイルをコピーして、`apps/web/components/Objects/RichMarkdown/vendor/`と`apps/web/styles/rich-markdown.css`で管理します。取り込み元の基点は`imagepit/design-system@8d0629a66b413a733993b9fe538a14e41b291508`です。対応ソースと再配布の扱いは[フォーク方針](../../IMAGEPIT-FORK-POLICY.md)と[取り込み元の記録](../../apps/web/components/Objects/RichMarkdown/vendor/SOURCE.md)に従います。

仕様の根拠は[DB定義](../../apps/api/src/db/courses/assignments.py)、[保存時の検証](../../apps/api/src/services/courses/activities/assignments.py)、[Markdown表示](../../apps/web/components/Objects/RichMarkdown/RichMarkdown.tsx)、[レッスン用ブロック](../../apps/web/components/Objects/Editor/Extensions/RichMarkdown/RichMarkdownBlock.ts)です。

## Outlineからのコース取り込み

Outline の `outlineCourse` 登録文書に従い、`courseId` と `editionId` の組を1つの LearnHouse コースに対応させます。教材種別 `text` と `practice` をそれぞれ「テキスト」「演習」の章にし、各 `chapterOrder` の順で本文文書をアクティビティとして並べます。対応づけは LearnHouse API の `extra_metadata.outline` に保存します。

| LearnHouse の対象 | `extra_metadata.outline` のキー |
| --- | --- |
| コース | `courseId`、`editionId` |
| 章 | `materialType` |
| アクティビティ | `documentId` |

テキストと演習のアクティビティは `TYPE_DYNAMIC` / `SUBTYPE_DYNAMIC_PAGE` です。`extra_metadata.reader_layout` が未設定なら `sections` を設定し、本文の H2 を Tiptap のレベル2の `heading` にして章リーダーの区切りに使います。Markdown が参照する画像は出現ごとに `blockImage` にし、Outline 添付では `outlineAttachmentId` を入れます。残りの Markdown は `blockRichMarkdown` の `source` に保存します。スライドは取り込みの対象外です。

`--quizzes-only` は、既存コースの末尾に「確認クイズ」章を追加します。登録文書の `chapterOrder.quiz` に従い、取り込める設問がある文書ごとに `TYPE_ASSIGNMENT` と単一の `QUIZ` タスクを作ります。章は `extra_metadata.outline.materialType=quiz`、アクティビティは `extra_metadata.outlineQuiz.documentId` で照合します。再実行で照合済みのクイズの本文と受講記録を保ちます。

新規コースとアクティビティは下書きで作成します。再取り込みでは同じ対応のレコードを更新し、既存の公開状態を引き継ぎます。コース・章・アクティビティを特定したあとに、本文の変更直前の `current_version` と本文ハッシュを読み直します。照合時から変化していれば取り込みを中断します。教材 API には条件付き更新がないため、照合から読み戻しまで対象コースの編集を止めます。

取り込みスクリプトは章本文の参照をOutlineの添付と照合し、R2上のサイズとMIME型を検証してからアクティビティを保存します。貼り付けた画像に所属文書IDがない場合は、章または教材種別の親文書で確認できたアップロード元から本文の添付IDを照合します。再取り込み時は画像一覧を元の文書の参照に合わせます。 [取り込みと公開の運用手順](../../deploy/README.md#outlineからコースを取り込む)

### レッスンの実行例

実行例は、独立した `lh-exec` フェンスの中に1つのJSONオブジェクトで記述します。例のコードと出力を1つにまとめる表示契約を参考にしています。 [ExecPairの表示契約](https://github.com/imagepit/design-system/blob/b916a96148/packages/ui/src/exec-pair.tsx)

| フィールド | 内容 |
| --- | --- |
| `id` | 同じコース版内で一意の例題ID。先頭は英数字、続く文字は英数字・`_`・`-`、最大80文字 |
| `language` | 小文字英字で始まる言語トークン。続く文字は小文字英数字・`_`・`+`・`-`、最大32文字。PC実行は `typescript` と `python` に対応 |
| `source` | 原本のソースコード。空欄不可 |
| `stdin` | 標準入力。入力不要の場合は `""` |
| `runtimeVersion` | 収録に使用した実行環境とバージョン。空欄不可 |
| `output` | 制作者が確認した標準出力。未収録なら `null`、収録済みで無出力なら `""` |
| `sha256` | 収録時の組に対応する小文字16進数のSHA-256 |

SHA-256の入力は固定順の配列 `[id, language, source, stdin, runtimeVersion, output]` です。文字列内のCRLF・CRはLFに統一し、Unicode文字を保持したまま空白なしのJSONにシリアライズしてUTF-8で符号化します。SHA-256は収録した組の整合性確認に使います。接続した環境の版を固定するものではありません。

取り込みでは本文をH2と画像で分割する前後の組を照合します。各例は1つのRichMarkdownブロック内に収め、ブロックをUTF-16で100,000コード単位以内にします。必須フィールドの欠落、IDの重複、ハッシュ不一致、分断などがある場合は、章と理由を診断に出し、コース全体の書き込みを中止します。制作者が原本を変更したら、出力を再確認してハッシュを更新します。 [収録と取り込み手順](../../deploy/README.md#レッスンの実行例を収録する)

専用表示を許可するのは、Outlineから取り込んだレッスンの受講ページです。実行欄は本文直下の単独の `lh-exec` コードブロックにだけ表示します。引用やリストの中、または追加の指定があるコードブロックには、本文が同じでも表示しません。

収録済み出力は、照合が成功したときに「実行例を再生」でテキスト表示します。PC接続では既存のJudge0接続確認を使い、例題コードは「このPCで実行」を押したときだけ送ります。原本と収録済み出力は保持し、編集中のソースと標準入力は同じレッスンを開いている間だけメモリに保持します。セクションを移動して戻っても編集内容を復元します。切断中は編集中の内容を読み取り専用で表示し、再接続で編集を再開できます。「教材原本の収録出力」と「このPCでの実行結果」を別欄に表示します。コードか標準入力が原本と異なる場合は、切断中も収録出力のそばに違いを明記し、収録時のコードと標準入力を展開して確認できます。

## Outline画像の認可・配信

本文の `blockImage` は `outlineAttachmentId` で画像を参照します。アクティビティの `extra_metadata.outline.images` は添付IDをキーとし、値に `objectKey` と `contentType` を持ちます。R2キーは `uploads/<uuid>/<attachmentId>/...` 形式に限り、パス内の添付IDはリクエストの添付IDと一致する必要があります。

画像情報を書き込むには、対象コースの作成・更新権限を持つ指定の組織APIトークンと `X-LearnHouse-Outline-Import: 1` が必要です。通常の更新では保存済みの画像情報を保持します。未購入・ロック・公開待ちの応答からは画像情報を除きます。

| 項目 | 仕様 |
| --- | --- |
| 一括認可 | `POST /api/v1/courses/{course_uuid}/activities/{activity_uuid}/outline-images`。添付IDを1〜32件、幅を640または1200で指定 |
| 原本取得 | `GET /api/v1/courses/{course_uuid}/activities/{activity_uuid}/outline-images/{attachment_id}`。閲覧権限と当該アクティビティの画像情報の照合後、R2へ302で転送 |
| 有効期間 | APIが発行する署名付きURLとプレビューチケットは60秒 |
| 原本の対応形式 | PNG、JPEG、GIF、WebP、SVG。拡張子とMIME型を照合 |
| 変換 | 設定がある場合にPNG・JPEGを640pxまたは1200px以下のWebPへ変換。Workerの原本サイズ上限は20,000,000バイト |
| Worker認証 | APIと共有するAES-GCM用の鍵で暗号化したチケットを検査。認証後に原本ETag・幅・変換条件に対応したキャッシュを確認 |
| クライアントへの応答 | `Cache-Control: private, no-store`。SVG原本は`Content-Disposition: attachment` |
| 原本への切り替え | SVGなどの形式、拡大表示、プレビュー変換失敗時は原本を使用 |
| 設定不足時 | R2設定がない場合や画像情報の検証に失敗した場合は、URLの発行を拒否。Worker設定を外すとR2原本の表示へ戻る |

本文表示範囲に近い画像から認可し、レッスンの画像ブロックの本文表示幅は最大600pxです。手順内のMarkdown画像にもプレビューと原本の拡大表示を使います。

教材移行では、公開済みのOutlineリビジョンとLearnHouseの版・本文を照合します。保存前にR2のHEADで型とサイズを確認します。教材更新APIに条件付き書き込みはないため、再照合から更新・読み戻しまで対象の編集を止めます。手順は[配備文書](../../deploy/README.md)を参照してください。

実装は[APIルーター](../../apps/api/src/routers/external_activity_images.py)、[画像情報の検証と署名処理](../../apps/api/src/services/media/outline_images.py)、[Webの一括認可](../../apps/web/services/media/outlineImagePreviews.ts)、[画像ブロック](../../apps/web/components/Objects/Editor/Extensions/Image/ImageBlockComponent.tsx)、[Worker](../../apps/outline-image-worker/worker.mjs)にあります。

## 章リーダーと確認クイズ

章リーダーはTiptap本文のH2をセクションの境界にします。見出しから移動用IDを作り、同じ見出しが複数ある場合は連番で区別します。固定目次、H3〜H6への移動、前後のセクション移動を提供します。根拠は[分割処理](../../apps/web/components/Objects/Activities/DynamicCanva/lessonSections.ts)と[リーダー](../../apps/web/components/Objects/Activities/DynamicCanva/LessonSectionReader.tsx)です。

1問ずつの表示は、課題が単一の`QUIZ`タスクだけで構成され、そのタスクに2問以上ある場合に適用します。回答を保存して次へ進み、最後の設問の回答後に提出できます。複数タスクを持つ課題はこの表示条件に含みません。

通常の採点付き課題は、残りの再挑戦回数と設定に応じて正解と解説を開示します。正解は `GRADED` かつ `show_correct_answers` が有効な場合に、解説は `solution_reveal` の設定に従って表示します。

Outline から取り込んだ確認クイズは自動採点し、本人の提出が `GRADED` になったら正解と解説を表示します。再挑戦の回数は無制限です。再挑戦を始めると、次に提出して採点されるまで表示を閉じます。複数選択は選んだ選択肢が正解の組み合わせと一致した場合に得点します。公開された確認クイズは標準のコース修了と認定の条件に含まれます。

根拠は[対象クイズの判定](../../apps/web/components/Objects/Activities/Assignment/assignmentUI.ts)、[クイズ表示](../../apps/web/app/orgs/[orgslug]/dash/assignments/[assignmentuuid]/_components/TaskEditor/Subs/TaskTypes/TaskQuizObject.tsx)、[課題表示](../../apps/web/components/Objects/Activities/Assignment/AssignmentStudentActivity.tsx)です。

## 記述式の複数行回答

講師は手動採点の課題で短答設問（`SHORT_ANSWER`）を開き、「複数行で回答」をオンにして保存します。保存前に同じ設問のタイトルを編集しても、タイトルの自動保存でチェックが外れることはありません。受講者はEnterキーで改行できます。下書きの再読み込み、提出後の本人画面、講師の採点画面でも改行と字下げが残ります。

新しい回答は設問の `contents.imagepit_multiline` が `true` のときだけ複数行入力を有効にします。設定のない設問、自動採点、AIの自動採点、採点対象外の練習は従来の1行入力です。回答は既存の `task_submission.answer` に文字列で保存します。

設定を解除しても、改行を含む保存済みの回答は複数行で開きます。未提出の下書きに追記しても既存の改行は残ります。受講者が改行をすべて削除して保存した場合は、次の読み込みから1行入力に戻ります。

## 受講画面の言語

日本語の教材でも、画面言語が英語なら操作ボタンは英語で表示されます。教材本文の言語と画面言語は別に選べます。教材の言語を指定していない場合は、選択した画面言語の版が公開されていれば、その版が表示されます。画面言語を変えても、実行例のコード、標準入力、出力、保存した回答は翻訳されません。

画面を日本語にするには、次のいずれかの場所で「日本語」を選びます。

- PCでは、プロフィールの「Language」（言語）を開きます。
- スマートフォンでは、画面下の「More」（もっと見る）から「Language」（言語）を開きます。
- ログイン前は、ログイン画面の言語ボタン（英語なら「EN」）を開きます。

ブラウザーが設定の保存を許可していれば、同じブラウザーで教材を再読み込みしても選択が残ります。日本語では「実行例を再生」、英語では「Replay recorded example」と表示されます。PCとスマートフォンのメニューでは、[言語選択の共通処理](../../apps/web/lib/imagepitLanguageChoice.ts)がログイン画面と同じ明示選択の印を記録します。利用者が選ぶまでは既存の言語設定が適用されます。

「教材原本の収録出力」は収録時の結果です。「このPCでの実行結果」は接続したPCで練習した結果です。穴埋め課題では「保存済み」を確認し、「採点を依頼」から「課題を提出」を選びます。採点サーバーでテストを実行できなくても「提出を受け付けました」と表示されたら再提出は不要です。講師の採点を待ち、修了後も「課題の採点状況」から結果を確認できます。

## 受講完了と採点待ち

受講中のコースでは、コース概要と完了画面の両方で自分の課題の採点状況を確認できます。学習の完了件数を0件に戻しても、提出済みの課題の採点状況は残ります。提出済み（期限後を含む）で採点を待っている課題の件数とリンクを教材順に表示します。点数や合否は各課題で確認します。採点対象外の練習、未提出、再挑戦中の下書きは採点待ちに含めません。必須課題を設定していないコースでは、従来どおり公開教材をすべて終えると修了します。

両画面とも本人用の `assignments/me` と現在のコースで開ける課題を照合します。ロック中の課題は件数とリンクから除きます。開ける課題がすべて採点済みでも、公開期間が終わった課題などに採点待ちの提出が残っていれば、一部の採点状況を確認できないと表示します。採点済みの取得は組織全体で直近50件までのため、対応する記録がないときは全件の採点完了を断定しません。取得に失敗した場合は進捗を残し、採点状況だけ再読み込みできます。

## 必須課題とコースの修了

講師は受講者を登録する前に、成績表の「修了条件」で必須課題を選びます。設定にはコースの更新権限と `grade_assignments` 権限が必要です。公開教材に紐づいた同じコースの採点対象から、配点が正の課題を選べます。何も選ばない場合は教材の完了だけで判定します。複製先や移送先には設定を引き継ぎません。

最初の受講登録か提出の時点で条件が固定されます。招待や管理者による登録も含み、全員が退会しても変更できません。既存の登録・提出履歴があるコースも変更できません。受講開始前に必須課題を削除したり非公開にしたりする場合は、先に指定を解除してください。

講師が編集中に最初の受講登録が入ると、成績表の再取得時に未保存の選択を破棄し、固定された条件を表示します。受講履歴を取得できないときは、前回の一覧が残っていても再読み込みを案内します。休止中と取消済みの表示は受講中よりも優先します。教材の完了だけで修了証を取得できるという案内は、必須課題がないことを受講履歴で確認した場合に限ります。

必須課題があるコースでは、公開教材が1件以上あり全件完了し、必須課題の現在の試行がすべて採点済みで、配点・得点が正かつ合格したときに修了します。進捗が100%でも未修了の理由があれば、受講一覧、コース概要、完了画面に表示します。

| 状況 | 受講者の次の操作 |
| --- | --- |
| 未完了の教材、未提出、再挑戦中 | 残りの教材を終え、必要な課題を提出します。以前の試行の合格は使いません。 |
| 採点待ち | 講師の確定を待ちます。採点が保留になっても0点にはなりません。 |
| 0点または合格点未満 | 再挑戦します。期限や回数の制限で再挑戦できない場合は講師に相談します。 |
| 要確認 | 講師に連絡します。設定や教材の欠損を確認します。 |

AI採点中にコードの検証が保留になった場合は、採点案を下書きに保ちます。ほかの設問にもAIの仮点や手動採点の印を残しません。

合格点を0%に設定した場合も、必須課題が0点なら修了できません。確定時に記録した配点と合否を優先し、記録のない旧形式の成績は従来の計算方法で判定します。再採点で条件を満たさなくなれば受講中に戻り、再び条件を満たすと修了します。休止・取消の状態は維持します。

必須課題のあるコースを修了したとき、本人のアプリ内受信箱にコース名とコースへのリンクが届きます。同じ状態での再読み込みでは増えず、再合格で修了に戻るともう1件届きます。コースのアプリ内通知を無効にしている場合は届きません。端末へのプッシュ送信は行いません。

証明書と学習パスでは、必須課題の条件に加えて従来の全課題の条件も確認します。任意課題だけが不合格の場合、研修を修了しても証明書を取得できないことがあります。

必須課題のあるコースとないコースが同じ学習パスに含まれる場合、パス修了時に合格済みの未設定コースは、後から教材が増えてもパス上の修了を維持します。追加教材はコースの進捗に反映されます。設定コースは再採点で条件を失うとパスの判定も更新され、再合格で条件を満たせば元の証明書を再び検証できます。管理者の明示的な取消は維持します。

必須課題がないコースでも、提出後に穴埋め設問を追加すると、版情報が空のまま成績が確定することがあります。この場合も提出全体の直接更新を拒否します。点数の変更には採点または再挑戦の操作を使います。

## 成績表と企業・開催回別レポート

コース管理の成績表は、組織内の受講者と課題を読み取り、章ごとに表示します。複数の提出記録がある旧データでは、試行回数が多い記録、同数なら更新日時が新しい記録を優先し、同日時ならIDが大きい記録を使います。成績の閲覧には、コースの更新権限と`grade_assignments`権限が必要です。

企業別の出力対象は、コースに紐づく`企業名 / 開催回`形式のユーザーグループです。両側の名前が空でないグループを候補にし、同じ企業・開催回が重複する候補は除外します。選択対象が候補に一致しない場合は404、対象受講者が別の対象グループにも重複する場合や受講者がいない場合は409を返します。

PDF・CSVには企業、開催回、受講者、受講進捗、課題の成績・提出状況を出力します。必須課題を指定したコースでは、成績表と両帳票に修了状態と未修了の理由も表示します。CSVはUTF-8 BOM付きで、数式として解釈される可能性があるフィールドの先頭にアポストロフィを付けます。PDFはNoto CJKフォントを使います。

APIは`GET /api/v1/courses/{course_uuid}/gradebook`、候補一覧は同パスの`GET /report-cohorts`、出力は`POST /report.pdf`または`POST /report.csv`です。出力時には対象の`group_id`、`company`、`session`をJSONで指定します。実装は[APIルーター](../../apps/api/src/routers/courses/courses.py)、[成績集計](../../apps/api/src/services/courses/course_gradebook.py)、[企業別出力](../../apps/api/src/services/courses/course_report.py)にあります。

## 学習計画と学習日程

担当者はグループ詳細の「学習日程」で、学習パスの章を学習する日に割り当てます。グループの受講者はダッシュボードの「学習計画」でカレンダーを開き、選んだ日のコース、章、小見出しを確認します。日程がない受講者のダッシュボードにはタブを表示せず、内容も変えません。

| 操作 | できる人 |
| --- | --- |
| 閲覧 | 所属が有効期限内の受講者本人（親グループから継承した所属を含む）、進捗閲覧権限を持つ責任者、グループを更新できる管理者 |
| 作成・変更・削除 | メンバー管理権限を持つ責任者、グループを更新できる管理者 |

「学習日程」のタブはメンバー管理権限を持つ人に表示します。保存した日程を画面で開くには進捗閲覧権限も必要です。日程を任せる責任者には両方の権限を付けてください。

### 日程の作成と変更

1. 学習パス、開始日、学習する曜日、休講日、1章あたりの日数を指定し、「予定案を作成」を選びます。必修コースの章が学習パスの順に並びます。選択コースは担当者が選んで加えます。
2. 予定案の日付、章、テーマ、小見出しを確認し、必要な箇所を変更します。1つの章を複数の日に分けるときは、日ごとに小見出しを選びます。小見出しを選ばない日は、章全体が対象です。
3. 「保存」を選びます。グループ全員の学習計画に同じ内容が表示されます。

日程はグループと学習パスの組ごとに1件です。同じ学習パスで2回目の研修を行う場合や、1人だけ別の日程にする場合は、グループを分けます。祝日は自動で登録しないので、担当者が休講日として登録します。

作成時は過去の日付も登録できます。保存した後に変更できるのは、翌日以降の予定と休講日です。日程の名称はいつでも変更できます。日程を削除できるのは、最初の学習日の前日までです。ほかの担当者が先に保存していた場合や、編集中に日付が変わった場合は409を返し、保存済みの内容を上書きしません。1件の日程に登録できるのは、最初の学習日から3年以内の1000件までです。

### 日付と表示

日付は`LEARNHOUSE_IMAGEPIT_STUDY_TIMEZONE`で指定した時刻帯の0時に切り替わります。未設定なら`Asia/Tokyo`を使います。解決できない値を指定すると、UTCで代用せずにAPIがエラーを返します。前日までの予定を「終了」、当日を「学習中」、翌日以降を「予定」と表示します。今日の日付と状態はAPIが返すので、端末の時刻帯が違っても表示は変わりません。

受講者に日程が複数ある場合は、今日を含む日程、次に開始する日程、直近に終了した日程の順に選んで表示します。ほかの日程には画面で切り替えられます。カレンダーでは、同じコースが続く期間を1本の帯にまとめ、休講日と週の境で区切ります。

章と小見出しから教材を開けます。小見出しとして扱うのは、章リーダーを使う教材のH2です。H2がない教材とほかの教材は、教材全体を1件とします。小見出しは元の言語で表示し、翻訳版で開く受講者には教材の先頭を表示します。

日程に登録した章のコース名、教材名、小見出しは、受講者がそのコースを開けない場合も表示します。APIは教材の本文を返しません。公開前やロック中の教材を開けるかどうかは、従来の閲覧制限で決まります。コース、章、教材を削除した後は、保存時の名称と「教材が見つかりません」を表示します。

APIは`/api/v1/imagepit/study`にあり、ログインした利用者だけが使えます。1回に取得できる期間は6週間までです。実装は[APIルーター](../../apps/api/src/routers/imagepit_study.py)、[日程の保存と取得](../../apps/api/src/services/imagepit_study/plans.py)、[権限と日付](../../apps/api/src/services/imagepit_study/access.py)、[小見出しの取り出し](../../apps/api/src/services/imagepit_study/lessons.py)、[受講者の画面](../../apps/web/components/Pages/Trail/ImagepitStudy/StudyPlan.tsx)、[担当者の画面](../../apps/web/components/Dashboard/Pages/Users/OrgUserGroups/tabs/ImagepitStudyPlanTab.tsx)にあります。

## 受講者PCのJudge0

単一ファイルのPython（言語ID `71`）とTypeScript（`74`）のレッスンでローカル実行を使えます。プレイグラウンドではテストがない場合に標準入力欄の値を使い、65,536文字（UTF-16コード単位）を超えると送信を止めます。テストがある場合は各テストの入力を使います。

CODE課題では、公開テストがあり、出題者が受講者のテスト実行とローカル実行を許可し、公開テスト合格を保存条件にしていないことが必要です。

ブラウザーは`http://127.0.0.1:2358`へ接続し、利用者が入力したローカル実行キーを`sessionStorage`に保持します。教材から送るデータはソースコードと公開入力に限ります。期待出力との照合はブラウザーで行います。正式な提出・採点ではサーバーの処理を使います。練習の結果や接続状態は提出・成績に反映しません。

利用者が接続を選ぶと、`checkLocalRuntime` は言語ID・名前を照合し、その言語の固定サンプルを一度実行します。期待値と一致した場合は `ready` を返します。失敗は `auth`（認証）、`unsupported`（非対応）、`disconnected`（通信・ワーカーの障害）、`timeout`（時間切れ）、`mismatch`（出力不一致）、`compile_error`（コンパイル失敗）、`runtime_error`（実行時エラー）を返します。画面は未接続を `idle`、確認中を `checking` とします。切断時は保存キーを消去し、同じタブの全ブロックで接続確認と結果取得を中断します。利用者がブロックで再接続するまでローカル実行はできません。接続確認全体の期限はPython 8秒、TypeScript 15秒です。接続後の1件ごとの実行期限はPython 30秒、TypeScript 20秒です。

実行ワーカーはネットワーク接続を無効にし、PythonをCPU 1秒、実時間4秒、アドレス空間64,000 KiB、1プロセスに制限します。TypeScriptのコンパイルはCPU 5秒・実時間8秒、生成したJavaScriptの実行はCPU 2秒・実時間4秒が上限です。TypeScriptの両処理はアドレス空間1,024,000 KiB、16プロセス・スレッドを上限とします。APIで時間を指定してもワーカーがTypeScriptの実行上限を適用し、CPU時間の猶予を無効にします。ワーカーは言語ID `71`・`74` 以外をコンパイル前に拒否します。Docker Desktop（ARM64）で短いサンプルのAPI送信から結果取得までPython約2.3秒、TypeScript約4.2秒を確認しました。OrbStackでの検証は別途必要です。[導入と検証手順](../local-judge0.md) · [Webの実行処理](../../apps/web/services/code/localJudge0.ts) · [Compose設定](../../scripts/local-judge0/compose.yaml)

## TypeScriptのコード穴埋め課題

| 評価対象 | 課題形式 | 採点方法 |
| --- | --- | --- |
| 用語の意味 | FORM | 型アノテーションは変数や関数の型を宣言する。型アサーションは式を指定した型として扱うようコンパイラーに伝える。FORMの自動採点は大小文字を区別しない |
| コードの構文と振る舞い | CODEの「TypeScriptのコード穴埋め」 | 固定語は入力と正答の前後の空白を除いて照合し、大小文字と内部の空白は区別する。空白だけの回答は未入力として扱う。保存と実行には元の入力を使う。複数の書き方を認める空欄はコンパイル成功とテストの期待出力との一致で判定する |
| AIに伝える修正指示 | 別課題のSHORT_ANSWER | 自動採点をオフにし、用語の正確さ、守る条件、期待結果の3点を講師が採点する |

講師は固定コードに `{{blank_id}}` を置き、各IDの採点方法と正答例を設定します。公開テストは練習に利用でき、非公開テストはサーバーでの正式採点に使います。正答例と非公開テストは講師権限のある課題閲覧者に開示します。受講者への応答と監査には、採点後や正答表示を許可した課題でも、これらの採点用データを含めません。

空欄はID単位で途中保存します。提出には現在の版と全空欄のIDが必要です。未入力の欄は空文字で提出でき、不正解として扱います。講師の編集後に古い下書きを開いた場合は、同じIDの回答を引き継いで現行版を確認します。提出時には公開ひな型と回答を写し、正式採点では保存したひな型に回答を挿入してコードを再構成します。編集後も提出時の固定部分と回答を表示し、別の版で確定済みの成績・修了判定を再計算しません。別の版の保留中の提出は講師が採点します。

穴埋めから別形式に変更した設問には、旧形式の下書きを提出できません。現行の設問を開き、回答を保存し直します。提出後に追加された穴埋め設問は、その提出の満点にも採点内訳にも含めません。

本人の課題一覧、メンバー画面、AIツールでは、配点を変更した後も確定時の点数と合否を使います。講師が最後の穴埋め設問を削除して採点を再確定した場合は、新しい結果を表示し、修了判定にも反映します。確定済みの点数や提出状態を提出更新APIで直接変更しようとした場合と、採点中に受講者が再挑戦を開始した場合は、HTTP 409を返します。

コースのインポートでは、穴埋め定義を新規作成時と同じ条件で検証し、版とソルトを再生成します。不正な定義を含むコースはロールバックします。単一コースではHTTP 422を返し、一括取り込みでは対象コースの失敗を結果に記録します。

受講者はPCの接続状態にかかわらず保存・提出できます。PCでの練習には講師が許可した公開テストと練習用言語ID `74` を使います。正式採点は、専用設定を有効にした組織とコースの穴埋め課題で行い、専用Judge0の言語ID `74` が利用可能なTypeScriptであることを5秒以内に確認します。設定が無効、未設定、または対象外の場合は送信せず、実行が必要な提出を採点待ちにします。

各テストは一度だけ送信し、提出から30秒以内に結果を照会します。Judge0の状態1・2は期限内に再照会します。状態3で正規化した標準出力が期待値と一致すれば合格です。状態3で出力が一致しない場合と状態4〜12は、そのテストの不合格として既存の配点方式で集計します。照会期限切れ、通信・認証失敗、状態13・14、未知の状態や応答不正が1件でもあれば、提出全体を採点待ちにします。コンパイラーの `strict` 固有の挙動は採点条件に含めません。`await` を問う場合は `async` 関数の中に空欄を置きます。

採点待ちの穴埋め設問は、講師がその提出・試行に個別の点数を保存してから確定します。未採点の設問が1件でも残れば確定時にHTTP 409を返し、専用Judge0が復旧していても保留分は再送しません。確定時は講師の点数を使います。復旧後の新規提出は自動採点の対象になります。

穴埋めを含む課題は課題単位でAI採点の対象から外します。提出後に通常のCODEへ切り替えた場合も、穴埋めの回答が残る提出にはAI採点やAIの下書きを適用できません。

## 計測・配備・バックアップ

同時負荷計測では、20人の独立した利用者、90画像参照を持つ3セクションのレッスン、10問のクイズを用意します。既定の段階は1・5・10・20人で、画像表示と最終提出が重なる試行を記録します。これは[専用環境で実行する計測手順](../../apps/e2e/README.md)であり、本番で保証する性能値ではありません。

`LEARNHOUSE_MEASURE_DB_ACQUIRE=1`で、負荷試験に対応するDBプールの接続取得時間を計測します。接続待ち・新規接続・接続確認を含み、その後の業務SQL実行時間は含みません。実装は[DBイベント処理](../../apps/api/src/core/events/database.py)です。

IMAGEPITの配備は手動Actions、非公開Docker Hub、`learnhouse-release`、Argo CDの順で進みます。日次バックアップは画像メタデータを含むDBと教材を取得し、Drive転送後に読み戻して照合します。詳細は[構成文書](architecture.md)、[配備手順](../../deploy/README.md)、[バックアップ運用](../../deploy/backup/README.md)を参照してください。

## 主要環境変数

変数名と用途を示します。接続文字列、鍵、トークン、署名付きURLの実値は文書や共有ログに記録しません。

| 変数・binding | 用途・条件 |
| --- | --- |
| `LEARNHOUSE_SQL_CONNECTION_STRING` | PostgreSQL接続。Secretから供給 |
| `LEARNHOUSE_REDIS_CONNECTION_STRING`、`LEARNHOUSE_REDIS_URL` | APIと共同編集などで使うRedis接続。配備マニフェストで後者に前者を展開 |
| `LEARNHOUSE_AUTH_JWT_SECRET_KEY`、`NEXTAUTH_SECRET`、`COLLAB_INTERNAL_KEY` | API認証、Web、共同編集用のSecret |
| `LEARNHOUSE_INITIAL_ADMIN_PASSWORD` | 初期構築時の管理者パスワード。Secretから供給 |
| `LEARNHOUSE_DOMAIN`、`LEARNHOUSE_FRONTEND_DOMAIN`、`LEARNHOUSE_ALLOWED_ORIGINS`、`LEARNHOUSE_SSL`、`NEXTAUTH_URL` | 公開ドメイン、許可オリジン、HTTPS、Web認証URL |
| `LEARNHOUSE_INTERNAL_API_URL`、`LEARNHOUSE_API_URL` | サーバー内のAPI接続先。サーバー側認証は内部URLを使用 |
| `NEXT_PUBLIC_LEARNHOUSE_API_URL`、`NEXT_PUBLIC_LEARNHOUSE_BACKEND_URL`、`NEXT_PUBLIC_COLLAB_URL` | ブラウザーに渡すAPI・バックエンド・共同編集の接続先 |
| `LEARNHOUSE_CONTENT_DELIVERY_TYPE` | PoCの教材保存先は`filesystem` |
| `LEARNHOUSE_TENANCY`、`NEXT_PUBLIC_LEARNHOUSE_MULTI_ORG`、`NEXT_PUBLIC_LEARNHOUSE_DEFAULT_ORG` | PoCは単一組織。Webの既定組織を指定 |
| `LEARNHOUSE_IS_AI_ENABLED`、`LEARNHOUSE_MCP_ENABLED` | コミット済みのPoC設定では両方無効 |
| `LEARNHOUSE_OUTLINE_R2_ENDPOINT`、`LEARNHOUSE_OUTLINE_R2_BUCKET` | Outline原本のR2接続先とバケット |
| `LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID`、`LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY` | Outline原本の読み取り専用認証。Secretから供給 |
| `LEARNHOUSE_OUTLINE_IMPORT_TOKEN_UUID` | 画像情報を書き込める組織APIトークンの識別子。未設定時は書き込みを拒否 |
| `LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN`、`LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY` | 任意の画像変換を有効化。WorkerのHTTPSオリジンと64桁16進数の専用鍵 |
| Workerの`PREVIEW_KEY`、`OUTLINE_ORIGINALS`、`IMAGES` | APIと共有するWorker Secret、非公開R2 binding、Images binding |
| `LEARNHOUSE_REPORT_FONT` | PDF出力用のフォントパス。既定はイメージ内のNoto CJK |
| `LEARNHOUSE_IMAGEPIT_STUDY_TIMEZONE` | 学習計画の日付を区切る時刻帯（IANAの名前）。既定は`Asia/Tokyo` |
| `LEARNHOUSE_MEASURE_DB_ACQUIRE` | `1`で同時負荷試験のDB接続取得計測を有効化 |

根拠は[PoCの非Secret設定](../../deploy/k8s/learnhouse.env)、[Secret参照](../../deploy/k8s/workload.yaml)、[内部認証API](../../apps/web/app/api/auth/[...path]/route.ts)、[画像サービス](../../apps/api/src/services/media/outline_images.py)、[Worker設定](../../apps/outline-image-worker/wrangler.toml)です。画像変換用の任意Secretは[Argo CD Application](../../deploy/application.yaml)からも参照します。

## 上流との差分と運用上の制約

| 主な差分箇所 | 変更内容・制約 |
| --- | --- |
| `apps/web/components/Objects/RichMarkdown`と`apps/web/styles` | IMAGEPITから取り込んだ教材表現。更新は部品と依存を選んで再取り込み |
| `apps/api/src/db/courses/assignments.py`と`apps/api/migrations/versions` | Markdownの形式を保持する列とマイグレーション。旧データは`plain`を既定とする |
| `apps/web/components/Objects/Activities`と課題エディター | 章リーダー、順次クイズ、正解・解説表示条件、ローカル実行UI |
| `apps/api/src/services/courses/course_gradebook.py`と`course_report.py` | 成績表と企業別出力。コース権限、組織、対象グループを検査 |
| `apps/api/src/services/imagepit_study`と`apps/web/components/Pages/Trail/ImagepitStudy` | 学習計画。独自の2表に保存し、権限と所属期限は上流のユーザーグループの関数で検査 |
| `apps/api/src/routers/external_activity_images.py`と`apps/api/src/services/media/outline_images.py` | 閲覧権限とアクティビティの画像情報に基づく短命URL発行 |
| `apps/outline-image-worker` | 変換Workerは別配備。R2と同じCloudflareアカウントに置き、設定とSecretを用意する |
| `apps/web/app/api/auth` | サーバー側認証で内部APIを使用 |
| `deploy`と`.github/workflows/imagepit-deploy.yml` | mbp16向けGitOps配備と独立したバックアップ入口 |
| `apps/e2e/features/assignments/load`とDBイベント処理 | 専用環境での同時負荷計測。結果には実行環境・キャッシュ条件を添える |

CommunityイメージのビルドではEnterpriseの実装を除外します。SSOなどのEnterprise機能の利用可否は上流のライセンスと実装に従います。公開経路のAccess認証後も、LearnHouse自身のログインと教材閲覧権限の検査が必要です。

バックアップのCronJobは初期状態で停止しています。運用者が取得・転送・隔離復元を確認して有効化します。Redisの一時データ、Secret、OutlineのR2原本はLearnHouseのバックアップ対象に含みません。復旧時はSecretを再登録し、R2原本はOutline側の復旧手順を使います。
