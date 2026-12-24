> ◀ [Day 10: つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](https://qiita.com/mucho243/items/18cc90f0f32ba5d42109) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 12: ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](https://qiita.com/mucho243/items/e4a4a2cd16aa6ecfe05f) ▶

---

## はじめに：データアクセス層最適化の結論

ServiceNowのサーバーサイドスクリプトにおける性能最適化の結論は、件数集計での `GlideRecord.getRowCount()` の使用を廃止し、集計には `GlideAggregate`、新規の検索・更新処理にはスキーマ検証と変更検知を内包した `GlideQuery` を標準採用することです[^glidequery-docs][^scripting-performance]。

この実装基準が求められる理由は、アプリケーションノード（JVM）とデータベース間のデータ転送構造にあります。数百万件のレコードが存在する本番環境では、1つの非効率なクエリが大量のレコードオブジェクトをJVMヒープ領域へ展開し、ノード全体のメモリ枯渇やデータベースのI/O飽和を直接引き起こします。

クエリコストやAPI仕様を考慮しないまま本番環境へスクリプトを適用した場合、以下の技術的・運用的な問題が発生します。

- **全件フェッチによるJVMメモリ枯渇**: 件数確認のために `gr.getRowCount()` を実行した結果、対象レコード全件がメモリへロードされ、連続的なFull GCとノード応答停止が発生します。
- **ループ内クエリ（N+1問題）によるDB応答遅延**: `while (gr.next())` ループの内部で別テーブルの検索や多段ドットウォークを実行し、1回のトランザクションで数千回のSQLを発行します。
- **無効なクエリ条件の無視による全件更新・削除**: カラム名のタイポ（誤記）を含む `GlideRecord` クエリが条件なし（全件対象）として実行され、意図しないデータ破壊や `sys_audit` の大量生成を招きます。

本稿では、3大データアクセスAPIの特性比較、`getRowCount()` と `GlideAggregate` の内部動作の違い、`GlideQuery` の保護機構、N+1クエリの解消手法、および実務上の注意点を解説します。

## 1. 3大データアクセスAPIのアーキテクチャ特性比較

ServiceNowのサーバーサイド環境には、データベースを操作するための主要なAPIが3種類用意されています[^glide-api-overview][^glidequery-docs]。

| 比較項目 | GlideRecord | GlideAggregate | GlideQuery |
| :--- | :--- | :--- | :--- |
| **主な用途** | 単一・複数レコードのCRUD操作 | 集計処理（`COUNT`, `SUM`, `MIN`, `MAX`） | 型安全・スキーマ検証付きの検索・更新 |
| **件数取得の内部動作** | `getRowCount()` で全件をメモリへ転送 | `addAggregate('COUNT')` でDB側集計 | `count()` で内部的に `GlideAggregate` を実行 |
| **存在しないカラム指定** | エラーを出さず条件を無視して検索継続 | エラーを出さず条件を無視して集計継続 | 実行時に即座に例外（NiceError）を送出 |
| **メモリ消費量** | 大（全カラムの要素オブジェクトを生成） | 極小（集計結果の数値のみを返却） | 小〜中（`select()` で指定したカラムのみ取得） |
| **推奨される適用場面** | 既存スクリプトの保守、`addExtraField` 利用時 | レコード存在確認、件数取得、統計集計 | 新規開発全般、安全性が求められる更新処理 |

## 2. 件数取得の内部構造：`gr.getRowCount()` vs `GlideAggregate`

特定の条件に合致するレコード件数を取得する際、`GlideRecord.getRowCount()` と `GlideAggregate` では発行されるSQLとメモリ消費構造が異なります[^scripting-performance]。

### 2.1 `getRowCount()` がJVMヒープを圧迫するメカニズム（PRB1751913）

`GlideRecord.getRowCount()` は、SQLの `SELECT COUNT(*)` を実行するメソッドではありません。データベースに対して `SELECT * FROM table WHERE ...` を発行し、該当する全レコード・全カラムのデータをアプリケーションノードのJVMヒープ領域へストリーミング転送した上で、メモリ上の結果セット件数をカウントします。

対象テーブルが数十万件規模の場合、1回の `getRowCount()` 呼び出しで大量のJavaオブジェクトが生成され、JVMのEden/Survivor領域からOld世代（Tenured領域）へ昇格します。Old世代のメモリ使用率が閾値（80%以上）を超えると、全スレッドを一時停止させるStop-the-World Full GCが連続発生し、最終的に `OutOfMemoryError` によるノード再起動に至る事例が報告されています（PRB1751913）[^scripting-performance]。

### 2.2 `GlideAggregate` によるデータベース側集計の実装

レコード件数の取得や存在確認では、必ず `GlideAggregate`（または内部で `GlideAggregate` を呼び出す `GlideQuery.count()`）を使用します。

```javascript
// GOOD: データベースエンジン側で SELECT COUNT(*) を実行し、数値のみを受け取る
var ga = new GlideAggregate('incident');
ga.addQuery('active', true);
ga.addQuery('priority', 1);
ga.addAggregate('COUNT');
ga.query();

var p1Count = 0;
if (ga.next()) {
    p1Count = parseInt(ga.getAggregate('COUNT'), 10);
}
```

数万件規模のテーブルにおけるベンチマークでは、`getRowCount()` と比較して `GlideAggregate` は実行時間で約13倍〜34倍高速に完了し、JVMヒープの消費も最小限に抑えられます。なお、単に「1件でもレコードが存在するか」を判定するだけであれば、`gr.setLimit(1)` を指定した上で `gr.hasNext()` を評価する実装も有効です[^scripting-performance]。

## 3. GlideQueryが提供する3つのデータベース保護機構

レガシーな `GlideRecord` の設計上の課題を解消するため、ServiceNowはモダンなデータアクセスAPIである `GlideQuery`（`sn_scoped_cache` / Global対応）を提供しています[^glidequery-docs]。

1. **スキーマ検証によるフェイルファスト（Fail Fast）**: `GlideQuery` はクエリ実行時にデータディクショナリ（`sys_dictionary`）と照合し、存在しないカラム名や不正な演算子が指定された時点で即座に実行時例外をスローします。条件無視による意図しない全件更新・削除を未然に遮断します。
2. **カラム射影（Projection）によるメモリ節約**: `GlideRecord` が常にテーブルの全カラムを取得するのに対し、`GlideQuery` は `.select('number', 'short_description')` のように必要なカラムのみを明示して取得する構造であり、ネットワーク転送量とメモリ消費を削減します。
3. **ダーティチェック（変更検知）による不要なUPDATE抑止**: 従来の `gr.update()` はフィールド値に変化がなくてもSQLの `UPDATE` 文を発行し、`sys_mod_count` の加算や `sys_audit` の記録、Business Ruleの再発火を引き起こします。一方、`GlideQuery.update()` は変更前後の差分を検証し、値に変化がない場合はDBへの `UPDATE` 発行を自動的にスキップします（意図的に空更新を行う場合は `.forceUpdate()` を使用します）[^glidequery-docs]。

```javascript
// GOOD: GlideQuery による型安全・省メモリな検索処理
new GlideQuery('incident')
    .where('active', true)
    .where('priority', 1)
    .select('number', 'short_description')
    .forEach(function(inc) {
        gs.info('P1 Incident: ' + inc.number + ' - ' + inc.short_description);
    });
```

## 4. ループ内クエリ（N+1問題）と遅延ロードの解消

一覧取得ループの内部で参照先フィールドを辿る「多段ドットウォーク」は、コード上は1行に見えても、内部で多数のSQLを発行するN+1クエリの原因となります[^scripting-performance]。

### 4.1 遅延ロード（Lazy Loading）によるN+1発生例と `addExtraField()` による解消

未アサインのインシデント1,000件に対し、起票者（`caller_id`）の所属部署（`department`）の部門長（`dept_head`）を取得してアサインする処理を比較します。

```javascript
// BAD: ループ内で参照境界を跨ぐたびに個別SQLが発行されるN+1パターン
var incBad = new GlideRecord('incident');
incBad.addNullQuery('assigned_to');
incBad.query();

while (incBad.next()) {
    // caller_id -> department -> dept_head の参照解決で都度SELECT文が発行される
    var deptHead = incBad.caller_id.department.dept_head;
    if (deptHead) {
        incBad.setValue('assigned_to', deptHead);
        incBad.update();
    }
}
```

```javascript
// GOOD: addExtraField() による事前一括取得 (LEFT JOIN) で追加SQLをゼロにするパターン
var incGood = new GlideRecord('incident');
incGood.addNullQuery('assigned_to');
// 初回クエリ時に参照先カラムをLEFT OUTER JOINで一括取得するよう指定
incGood.addExtraField('caller_id.department.dept_head');
incGood.query();

while (incGood.next()) {
    // すでにメモリ上にロードされているため、ループ内での追加SELECT発行はゼロ
    var headId = incGood.caller_id.department.dept_head;
    if (headId) {
        incGood.setValue('assigned_to', headId);
        incGood.update();
    }
}
```

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

データアクセス層の実装における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **件数集計・存在確認** | 件数取得には `GlideAggregate` または `GlideQuery.count()` を使用し、存在確認には `setLimit(1)` を併用します[^scripting-performance]。 | 大規模テーブルに対して `gr.getRowCount()` を呼び出し、全レコードをJVMヒープへロードします。 |
| **クエリの安全性担保** | 新規実装では `GlideQuery` を使用するか、`GlideRecord` 実行前に `addQuery` の引数と `isValidField()` を検証します[^glidequery-docs]。 | カラム名の検証を行わずに `GlideRecord` で `deleteMultiple()` や `updateMultiple()` を実行します。 |
| **参照先データの取得** | ループ内で多段ドットウォークを行う際は、`addExtraField()` または `GlideQuery` のドット記法で事前JOIN取得します。 | 数千回の `while` ループ内で都度 `new GlideRecord()` や3階層以上のドットウォークを実行します。 |
| **検索条件の記述** | インデックスを有効活用するため、`=` や `IN`、`STARTSWITH`（前方一致）を用いて検索条件を指定します[^scripting-performance]。 | 大規模テーブルの文字列検索で `CONTAINS`（`LIKE '%value%'`）を多用し、フルテーブルスキャンを誘発します。 |

## 6. 実務上の注意点・現場のハマりどころ

実機開発や本番障害対応において、エンジニアが直面しやすい3つの仕様上の注意点を解説します。

### 6.1 `GlideRecord` の無効カラム名無視（サイレントフォールト）による全件更新・全件削除

`GlideRecord` の最も注意すべき仕様は、`addQuery()` に存在しないカラム名（タイポや削除済みカラム）を指定した際、エラーをスローせずに「その検索条件自体を無言で破棄し、残りの条件だけでSQLを実行する」というデフォルト挙動です[^glidequery-docs]。

例えば、特定ステータスのレコードだけを削除する意図で以下のコードを実行したケースを検証します。

```javascript
// 危険な例: 'state' を 'statuss' とタイポしている
var gr = new GlideRecord('u_custom_task');
gr.addQuery('statuss', 'closed'); // 存在しないカラムのため条件が破棄される
gr.deleteMultiple(); // WHERE句なしの全件削除として実行される
```

`statuss` というカラムがテーブルに存在しない場合、条件が除外された結果、`gr.deleteMultiple()` はテーブル内の全レコードを削除します。この事故を防ぐには、スキーマ不一致で即座に例外を投げる `GlideQuery` を使用することが根本対策となります。

### 6.2 `glide.invalid_query.returns_no_rows` 変更時の影響（PRB1843418）と `setStrictQuery` の使い分け

無効なクエリ条件による全件取得を防ぐためのシステムプロパティとして、`glide.invalid_query.returns_no_rows` が存在します。このプロパティを `true` に設定すると、存在しないカラム名を含む `GlideRecord` クエリは全件ではなく「0件（空の結果セット）」を返すようになります。

しかし、長年運用されてきた既存インスタンスで当該プロパティを突然 `true` に変更すると、それまで「タイポした条件が無視されることで偶然動いていた既存のBusiness RuleやACL、レポート」が一斉に0件返却となり、業務機能が停止するリスクがあります（PRB1843418）。

そのため、既存環境ではシステム全体のプロパティを安易に変更するのではなく、新規スクリプトで `GlideQuery` を採用するか、特定のバッチ処理セッション内でのみ `gs.getSession().setStrictQuery(true)` を呼び出して影響範囲を局所化する設計が安全です。

### 6.3 多段ドットウォークのLazy Loading（遅延ロード）と `addExtraField()` の制限事項

4章で示した通り、`inc.caller_id.department.dept_head` のような多段ドットウォークをループ内で参照すると、参照テーブル（`sys_user` および `cmn_department`）に対する個別の `SELECT` 文がレコード件数分だけ遅延発行されます。

`inc.addExtraField('caller_id.department.dept_head')` を宣言すれば、初回クエリ時に `LEFT OUTER JOIN` が構成され、1回のSQLで深層フィールドまで取得可能です。ただし、`addExtraField()` で取得した参照先の値は読み取り用キャッシュとして保持されるため、参照先レコード自体の更新（`inc.caller_id.update()` 等）には使用できません。また、過度な数のカラムを `addExtraField()` に指定するとJOINテーブル数が増加してクエリプランナーの負荷が高まるため、実際にループ内で参照する特定カラムのみを指定する必要があります。

## 7. PDI実機検証のポイント

個人開発環境（PDI）および検証環境において、クエリの実行計画と性能指標を測定・確認する手順は以下の通りです。

1. **キャッシュバイアスを排除した実行時間計測（`sys.scripts.do`）**
   - モジュール: `System Definition > Scripts - Background`
   - 確認内容: `GlideStopWatch` APIを用いて、`getRowCount()` と `GlideQuery.count()` / `GlideAggregate`、および `addExtraField()` の有無による実行時間（ms）を比較します。2回目以降の計測ではL2キャッシュによる高速化バイアスを排除するため、必要に応じて `gs.cacheFlush()`（検証環境のみ・本番実行厳禁）や異なる条件値を用いて測定します。

   ![PDI実機検証：Scripts - Background実行時間比較 (sys.scripts.do)](https://lh3.googleusercontent.com/d/1ya6Q42pAr0uzMxCIf4lWrScLNNhMi2l1?v=2)
   *▲ 図7-1：PDI実機における `sys.scripts.do` 実行結果。`GlideRecord.getRowCount()`（`0.075s`）に対し、`GlideQuery('syslog').count()`（`0.013s`）は約5.8倍高速に完了しています。*

2. **SQL Debugによる発行クエリと警告フラグの確認**
   - モジュール: `System Diagnostics > Session Debug > Debug SQL`
   - 確認内容: セッションデバッグを有効化して画面（`incident_list.do` 等）を実行し、Session Log（`$jsdebugger.do`）または画面下部に出力される実際のSQL文（`SELECT ... FROM task` や `LEFT JOIN` の有無）と実行時間を確認します。

   ![PDI実機検証：Debug SQL / Session Log出力画面 (incident_list.do)](https://lh3.googleusercontent.com/d/16N3jMhAwrrHR261Z1vEp0rBPP4w37bEh?v=2)
   *▲ 図7-2：PDI実機で `Debug SQL` を有効化し、`incident_list.do` を開いた際の `Session Log`（`$jsdebugger.do`）出力。発行されたSQL文、`LEFT JOIN` 構造、および各クエリの所要時間を確認できます（※インスタンス名はセキュリティ保護のためマスキング済み）。*

3. **Slow Queriesによる低速クエリパターンの監視（`sys_query_pattern_list.do`）**
   - モジュール: `System Diagnostics > Slow Queries`
   - 確認内容: 正規化されたSQLパターンごとの平均実行時間（`Average execution time`）、実行回数（`Execution count`）、および総所要時間（`Total execution time`）を確認し、インデックス追加やクエリ改修の対象を特定します。

   ![PDI実機検証：Slow Queries一覧画面 (sys_query_pattern.list)](https://lh3.googleusercontent.com/d/1_27EKO5HMqHKKr3bgrlh2A7kewI2J6Fp?v=2)
   *▲ 図7-3：PDI実機における `sys_query_pattern.list` 画面。`Average execution time (ms)` 降順でソートすることで、平均実行時間が長いSQLパターン（`Example`）や呼び出し元スタックトレース（`Example Java stack trace`）・URLを特定できます。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 11で解説したクエリ最適化とデータアクセス層の設計原則は以下の3点に集約されます。

- **`getRowCount()` の廃止とDB側集計の徹底**: JVMヒープ枯渇とFull GCを防ぐため、件数取得には必ず `GlideAggregate` または `GlideQuery.count()` を使用し、存在判定には `setLimit(1)` と `hasNext()` を用います。
- **`GlideQuery` によるフェイルファストと空更新の抑止**: カラム名タイポによる全件更新事故を防ぎ、値変更がない場合の無駄なSQL発行と `sys_audit` 肥大化を防止するため、新規開発では `GlideQuery` を標準採用します。
- **N+1クエリと遅延ロードの排除**: ループ内でのクエリ発行を避け、多段ドットウォークが必要な場合は `addExtraField()` や事前の一括取得（`IN` クエリ）を用いてSQL発行回数を最小化します。

:::note info
次回（Day 12 / 12月12日 朝7:00公開予定）は、フロントエンドの描画構造と品質を統制する「Workspaceアーキテクチャ：Shadow DOMとクライアント性能ガバナンス」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 10: つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](https://qiita.com/mucho243/items/18cc90f0f32ba5d42109) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 12: ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](https://qiita.com/mucho243/items/e4a4a2cd16aa6ecfe05f) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day11.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day11.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^glide-api-overview]: [ServiceNow Developer Site - Server Scoped APIs Reference](https://developer.servicenow.com/dev.do#!/reference/api/xanadu/server/)

[^glidequery-docs]: [ServiceNow Product Docs - GlideQuery Global API Reference](https://www.servicenow.com/docs/r/api-reference/server-api-reference/GlideQueryGlobalAPI.html)

[^scripting-performance]: [ServiceNow Developer Site - Technical Best Practices for Script Performance](https://developer.servicenow.com/dev.do#!/guides/xanadu/now-platform/tpb-guide/scripting_technical_best_practices)