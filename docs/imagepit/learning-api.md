# LearnHouseが学習運営サービスへ返すAPI（第4版）

学習運営サービス（learning-ops）は、LearnHouseのデータベースを読まない。LearnHouseの事実は、すべて次のAPIで読む。計算（読了・合格の数え方、日ごとの集計、伸び、帳票）は学習運営サービスが行う。

## 共通

- 場所: `/api/v1/imagepit/learning`。読み取りだけで、LearnHouseの記録は変えない。
- 認証は2つを両方とも求める。
  - `X-Learning-Ops-Key`: サービス同士の鍵。なければ401。利用者のブラウザーから直接は呼べない。
  - 利用者のログイン: ブラウザーから届いた `Cookie`（または `Authorization`）を、学習運営サービスがそのまま渡す。LearnHouseの通常のログイン判定を使い、組織のAPIトークンと未ログインは断る。`GET /members` だけは利用者のログインを求めない。
- 応答は `Cache-Control: private, no-store`。
- 番号（`id`）はLearnHouseの整数の番号、`*_uuid` はLearnHouseの文字列の識別子。日時はUTCのISO 8601（末尾 `Z`）。日付への切り替え（Asia/Tokyo）は学習運営サービスが行う。
- 鍵で守った相手だけが読むため、受講者にまだ見せない教材の名前も返す。`restricted`・`hidden`・`locked` の印を付け、画面に出すかどうかは学習運営サービスが決める。
- 権限がないときは403、対象がないとき、指定した組織と違う組織のものを指したときは404。
- `sections`（小見出しの一覧）の数え方は、どのAPIでも同じ。小見出しに分かれるレッスンは見出しの数だけ、分かれないレッスンは `{"section_id": "", "title": ""}` の1件を返す。課題のレッスンは空の配列。開けないレッスン（`locked`）でも全件返す。名前を画面に出さない処理は、学習運営サービスが行う。
- 責任者の権限は、LearnHouseの `managed_group_ids`・`advanced_enabled`・組織への所属の3つで決まる。学習運営サービスは自分で権限を計算せず、返された値だけを使う。
- OpenAPIとSDKには載せない（`include_in_schema=False`）。この文書を正本とする。

## `GET /session?org_slug=`

呼んだ人と、その人のグループごとの権限。

```json
{
  "user": {"id": 3, "username": "taro", "first_name": "山田", "last_name": "太郎"},
  "org": {"id": 1, "slug": "imagepit", "name": "IMAGEPIT"},
  "admin": false,
  "groups": [
    {"id": 7, "name": "A社 / 2027年1月", "member": true, "progress": false, "members": false}
  ]
}
```

- 組織に所属していなければ403。所属の行がない組織の管理者（`is_org_admin`）は通す。
- `admin`: 組織のすべてのグループを更新できる人（`is_org_admin`）。真なら `groups` は組織の全グループで、`progress`・`members` はすべて真。`member` は実際に所属しているときだけ真。
- `member`: 今の所属（引き継いだ所属を含み、期限切れと開始前を除く）。`progress`: 進捗を見られる責任者。`members`: メンバーを管理できる責任者。親グループの責任者の権限は子グループへ引き継ぐ（`managed_group_ids`）。
- 3つとも偽のグループは含めない。

## `GET /members?org_id=`

退会した人の記録を片付けるための一覧。鍵だけで呼べる。

```json
{"user_ids": [1, 3], "group_ids": [7], "path_uuids": ["path_..."]}
```

- 3つとも、今あるものの一覧。学習運営サービスは、自分の記録にある番号のうち、2回続けてここになかったものを片付ける。一覧が空なら何も片付けない。
- 匿名化した人（`signup_method` が `anonymized`）は、組織に残っていても `user_ids` に含めない。

## `GET /learners/{user_id}?org_id=`

呼んだ人が、この受講者の記録を見てよいか。本人、組織の管理者、受講者が今所属するグループの進捗を見られる責任者だけが200になる。

```json
{"user": {"id": 5, "username": "hana", "first_name": "", "last_name": ""}, "self": false, "groups": [7], "member_groups": [7, 9]}
```

- `groups`: 責任者として見られるグループ。`null` は制限なし（本人と管理者）。
- `member_groups`: 本人と管理者には、受講者が今所属するすべてのグループ。責任者には `groups` と同じものだけを返し、ほかのグループへの所属を見せない。
- 日程を編集できるかは、`GET /session` の `members` が真のグループかどうかで決める。
- 受講者が組織にいなければ、管理者には404、それ以外には403。

以下の `learners/{user_id}/…` は、同じ判定を通った人だけが読める。

## `GET /paths?org_id=`

呼んだ人に見える学習パスの一覧。日程を作る画面で、学習パスを選ぶために使う。並びと見える範囲は、LearnHouseの学習パスの一覧と同じ。

```json
[{"path_uuid": "path_...", "name": "Java基礎"}]
```

## `POST /materials`

保存済みの日程に出てくる教材の名前。学習パスから外れた教材、非公開に戻したレッスンも返す。利用者には見せない範囲を含むため、学習運営サービスは、その日程を見てよい人にだけ、日程にある分を返す。

入力: `{"org_id": 1, "course_uuids": [], "chapter_uuids": [], "activity_uuids": []}`（それぞれ1,000件まで。超える分は分けて呼ぶ）

```json
{
  "courses": {"course_...": "Java基礎"},
  "chapters": {"chapter_...": {
    "name": "変数", "number": 2,
    "lessons": [{"activity_uuid": "activity_...", "name": "変数の使い方", "sections": []}],
    "activity_uuids": ["activity_..."]
  }},
  "activities": {"activity_...": "変数の使い方"}
}
```

- 指定した組織の教材だけを返す。ないものは省く。
- `number`: コースの中で何番目の章か。コースから外れた章は `null`。
- `lessons`: 公開済みのレッスン。`activity_uuids`: 非公開を含む、章のすべてのレッスン。

## `GET /paths/{path_uuid}?org_id=`

学習パスの教材の構成。日程の作成と表示に使う。コースごとにこの学習パスで選んだ章だけを返す。全章の指定なら後から追加した章も返す。削除済みの章と別のコースに移った章は省く。選択から外した章も、保存済みの日程にある名前とコース内の章番号は `POST /materials` で引ける。

```json
{
  "path_uuid": "path_...", "name": "Java基礎",
  "courses": [{
    "course_uuid": "course_...", "name": "Java基礎", "required": true, "restricted": false,
    "chapters": [{
      "chapter_uuid": "chapter_...", "name": "変数",
      "lessons": [{"activity_uuid": "activity_...", "name": "変数の使い方", "sections": [{"section_id": "section-変数とは", "title": "変数とは"}]}]
    }]
  }]
}
```

- コースは学習パスの順、章はコースの順、レッスンは公開済みだけを章の順に並べる。
- `restricted`: 呼んだ人がこのコースを開けない、または見えない（非公開のコースを含む）。日程に新しく加えられるのは `restricted` が偽のコースだけで、既に日程にあるコースは真でも残せる。真でも、章とレッスンの構成は返す。
- 公開済みのレッスンがない章も返す（予定案は、その章にも日を割り当てる）。

## `GET /learners/{user_id}/paths?org_id=`

受講者が受講中の学習パス。新しい受講から順に並べる。学習パスの機能が組織で止まっていれば空の配列。

```json
[{"path_uuid": "path_...", "name": "Java基礎", "group_ids": [7]}]
```

- `group_ids`: この学習パスの公開コースをすべて割り当てられたグループ。日程があるグループは含まない。学習運営サービスは、自分の日程にあるグループをここに足して、責任者に見せる範囲を決める。

## `GET /learners/{user_id}/paths/{path_uuid}?org_id=`

1つの学習パスの受講状況。受講していなければ404。成果に使う章、レッスンと課題、進捗は、この学習パスの構成と同じ範囲に限る。別の学習パスで受講している章は加えない。

```json
{
  "path_uuid": "path_...", "name": "Java基礎",
  "progress": {"percent": 40, "courses_done": 2, "courses_needed": 5},
  "courses": [{
    "course_uuid": "course_...", "name": "Java基礎", "required": true, "hidden": false,
    "state": "in_progress",
    "chapters": [{
      "chapter_uuid": "chapter_...", "name": "変数",
      "lessons": [
        {"activity_uuid": "activity_...", "name": "変数の使い方", "locked": false, "sections": [{"section_id": "...", "title": "..."}], "assignment": null},
        {"activity_uuid": "activity_...", "name": "確認クイズ", "locked": false, "sections": [],
         "assignment": {"assignment_uuid": "assignment_...", "kind": "quiz", "state": "passed", "attempt_number": 1, "passed_before": true}}
      ]
    }]
  }]
}
```

- コースは、必修と、選択のうち受講を始めたものだけ。`state` は `not_started`・`in_progress`・`paused`・`completed`。
- `locked`・`hidden` は、呼んだ人ではなく、受講者が開けるかどうかで決める。受講者が組織の管理者なら `locked` はすべて偽。
- この受講者を見る権限がなければ403、受講していないか学習パスの機能が止まっていれば404。責任者に見せる学習パスの範囲（割り当てと、学習運営サービスにある日程の和）は学習運営サービスが判定し、範囲の外なら404にする。受講を取り消したコースの `state` は `paused`。`completed` は学習パスの修了判定で決める。
- 非公開のコースは含めない。同じレッスンが2つの章にあれば、両方に入れる（数えるのは先の章だけ。学習運営サービスが行う）。
- `progress` は、LearnHouseの `learner_path_progress` の結果をそのまま返す。学習運営サービスでは計算し直さない。
- `hidden`: 受講者に存在を見せないコース。学習運営サービスは、コース名を空にし、章を出さず、数だけを合計に入れる。
- `assignment` は課題のレッスンだけが持つ。採点の対象にならない課題のレッスンは含めない。`kind` は、設問がすべて選択式なら `quiz`、それ以外は `exercise`。`state` は最新の試行の状態をそのまま返し（`unavailable` は、学習運営サービスが画面へ返すときに `failed` にする）、`not_submitted`・`pending`・`retrying`・`failed`・`passed`・`unavailable`。`passed_before` は、一度でも合格した印（`imagepit_passed`）。

## `POST /learners/{user_id}/activity`

受講者がしたこと。日ごとの記録と、成果の数え上げに使う。

入力: `{"org_id": 1, "activity_uuids": ["activity_..."], "since": "2026-12-01T15:00:00Z", "until": "2026-12-31T15:00:00Z"}`

- `activity_uuids` は、学習運営サービスの記録にあるレッスン（1,000件まで、省略可。超えたら422で断り、黙って削らない）。`since`・`until` は、`lessons` に入れる範囲だけに効く。`since` はその時刻を含み、`until` は含まない。省くと `lessons` は `activity_uuids` の分だけになる。

```json
{
  "completed": [{"activity_uuid": "activity_...", "completed_at": "2026-12-20T03:00:00Z", "course_name": "Java基礎"}],
  "submitted": [{"assignment_uuid": "assignment_...", "at": "2026-12-20T04:00:00Z", "course_name": "Java基礎"}],
  "graded": [{"assignment_uuid": "assignment_...", "at": "2026-12-20T04:00:10Z", "attempt_number": 1, "passed": true, "course_name": "Java基礎"}],
  "assignments": {"assignment_...": {"activity_uuid": "activity_...", "kind": "quiz"}},
  "lessons": {"activity_...": {
    "name": "変数の使い方", "chapter_uuid": "chapter_...", "chapter_name": "変数",
    "course_uuid": "course_...", "course_name": "Java基礎", "order": [12, 3, 1, 88],
    "sections": [{"section_id": "...", "title": "..."}]
  }}
}
```

- `completed`: 今も完了のままのレッスンと、もう存在しないが完了の記録があるレッスン。完了を取り消したものは含めない。課題のレッスンは含めない。同じレッスンが何度も完了していれば最後の日時。日時は監査の記録を優先し、なければ受講の記録の作成日時を使う。どちらも読めないものは `null`（伸びの計算では全期間の前に入れ、今日の完了にはしない）。
- `submitted`・`graded`: 全期間の提出と採点を、古い順に返す。同じ試行が採点し直されれば、その回数だけ並ぶ。最初に合格した日、試行ごとの最後の合否は、学習運営サービスが今の `_passed`・`study_events` と同じ規則で求める。`passed` は、配点と点数が正で、合格と判定された採点だけを真とする。
- `assignments`・`lessons` にないものは、もう存在しない。`lessons` には、範囲内に完了・提出・採点があるレッスンと、`activity_uuids` のレッスンを入れる。`order` は、並べ替えに使う番号の並び。章に入っていないレッスンの `chapter_uuid` と `chapter_name` は `null`。

## `GET /lessons/{activity_uuid}`

受講者が今開いているレッスン。小見出しの読了を記録する前に確かめる。

```json
{
  "org_id": 1, "recordable": true, "name": "変数の使い方", "chapter_name": "変数", "course_name": "Java基礎",
  "sections": [{"section_id": "...", "title": "..."}]
}
```

- `recordable`: レッスンとコースが公開済みで、呼んだ人がコースを受講している。偽なら `sections` は空にし、学習運営サービスは何も記録せずに204を返す。
- 名前は今のもの。学習運営サービスは、記録した時点の名前として保存する。
- 受講していても、そのレッスンを開けない人には403。

## `GET /courses/{course_uuid}/gradebook`

コースの成績。コースの更新の権限と、採点の権限（`grade_assignments`）の両方を持つ人だけが読める。

```json
{
  "org_id": 1, "course_uuid": "course_...", "name": "Java基礎",
  "chapters": [{"id": 31, "name": "変数"}],
  "assignments": [{"assignment_uuid": "assignment_...", "title": "確認クイズ", "chapter_id": 31, "max_grade": 100, "ungraded": false}],
  "required_assignment_uuids": [],
  "total_activities": 42,
  "learners": [{
    "user_id": 5, "username": "hana", "first_name": "", "last_name": "", "completed_activities": 10,
    "results": [{"assignment_uuid": "assignment_...", "status": "GRADED", "display_grade": "80/100"}],
    "completion": null
  }],
  "groups": [{"id": 7, "name": "A社 / 2027年1月", "user_ids": [5]}]
}
```

- `org_id`: 学習運営サービスは、設定の組織と違えば404にする。
- 修了条件の設定に使う項目（選べる課題、確定済みの印）は返さない。設定の画面はLearnHouseに残る。
- `total_activities`・`completed_activities`・`display_grade`・`groups` は、LearnHouseの今の帳票（`prepare_course_report`）と同じ条件で数える。`groups` は名前、番号の順。`user_ids` は所属の行をそのまま使い、期間で絞らない（重複の検査も今と同じ）。名前が `企業 / 開催回` の形でないグループと、所属者がいないグループ（空の配列）も返す。
- 成績表の細かな決まり:
  - 提出が複数あれば、試行の番号が大きいもの、同じなら更新が新しいもの、同じなら番号が大きいものの1件だけを `results` に入れる。提出がない課題は入れない。
  - `status` は `PENDING`・`SUBMITTED`・`LATE`・`GRADED` など、LearnHouseの提出の状態をそのまま返す。
  - `display_grade` は、採点済みで `ungraded` でない課題だけに付ける。数値の方式は `点数/配点`、それ以外は `表示 (点数/配点)`。0点も文字列で返す。
  - `total_activities` は章に付いている教材の種類数、`completed_activities` はそのうち受講者が完了した数。どちらも非公開の教材を含む。
  - `completion` の `reasons` は `incomplete`・`not_submitted`・`retrying`・`pending`・`failed`・`unavailable`・`paused`・`cancelled`。修了していれば空の配列。
  - 課題は番号の順、章はコースの順。`chapter_id` は `null` のことがある。
- `learners`: 組織に所属し、受講を取り消していない人。利用者名、番号の順。`completion` は必修の課題を決めたコースだけが持ち（決めていなければ `null`）、`{"completed": false, "reasons": ["pending"]}` の形。
- `groups`: このコースを割り当てたグループと、`learners` に含まれる所属者。
- 企業と開催回の読み取り（名前の `企業 / 開催回`）、重複の検査、CSVとPDFの作成は学習運営サービスが行う。
