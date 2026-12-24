> ◀ [Day 02: レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](https://qiita.com/mucho243/items/8b7b2b848d61fee5d10d) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 04: ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](https://qiita.com/mucho243/items/2e907e3bc921fc3aeff1) ▶

---

## はじめに：結論とレコード認可設計の原則

ServiceNowのアクセス制御（ACL: Access Control List）設計における結論は、スクリプトによる評価を最小限に抑え、ロール（`Requires role`）と宣言的な条件式（`Condition`）を優先して構成することです。さらに、大量データの行レベル除外には `Before Query Business Rule` や `Deny-Unless ACL` を適切に組み合わせる設計が、セキュリティの堅牢性と応答性能を両立させます。

ServiceNowのACLは、画面のフォーム・リスト表示だけでなく、REST API、レポート集計、エクスポートなど、あらゆるデータ参照時に1レコード・1フィールド単位でリアルタイムに評価される内部構造を持っています。データベースからフェッチされた各レコードに対してアプリケーション層（JVM）で評価が行われるため、ACLの定義内容はトランザクション全体のCPU消費量とSQL発行数に直結します。

ACLの内部評価順序やランタイム負荷を考慮せずに実装を進めた場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **リスト表示時のN+1クエリ発生と応答遅延**: ACLスクリプト内で `GlideRecord` クエリを発行した結果、100件のリスト表示ごとに数百回の同期SQLが実行され、セマフォの滞留を招きます。
- **テーブル継承の優先順位誤認による権限漏れ**: 親テーブル（`task`）と子テーブル（`incident`）、およびワイルドカード（`*`）の評価順序を誤認し、意図しないフィールドの閲覧や更新を許してしまいます。
- **リスト画面の歯抜け表示によるユーザビリティ低下**: SQLのWHERE句ではなくACLのみで大量レコードを除外したため、ページネーションが崩れ、「Number of rows removed by Security constraints」が頻発します。

本稿では、ACLの2段階ゲート構造と6段階の継承評価順序、ルール内の短絡評価（Short-circuit evaluation）、N+1問題の回避策、および実務上の注意点を解説します。

## 1. ACLの内部評価メカニズム：2段階ゲートと6段階の継承優先度

ServiceNowがユーザーのデータアクセス要求を受け取った際、プラットフォームは「レコードレベル評価」と「フィールドレベル評価」の2段階ゲートを順番に処理します[^acl-eval-order]。

```text
                         [Data Access Request]
                                   |
                                   v
       +-------------------------------------------------------+
       |   Gate 1: Record-Level ACL Evaluation (table.None)    |
       +-------------------------------------------------------+
                   |                               |
             [PASS (Allowed)]                [FAIL (Denied)]
                   |                               |
                   v                               v
+-------------------------------------+   +----------------------------+
| Gate 2: Field-Level ACL Evaluation  |   | Deny Entire Record Access  |
| (Search: table.field -> table.*)    |   | & Terminate Evaluation     |
+-------------------------------------+   +----------------------------+
```

### 1.1 第1ゲート：レコードレベルACL（`table.None`）

最初に対象テーブルのレコード自体へアクセスする権限があるかを、`table.None`（例：`incident.None`）のACLで判定します。この第1ゲートで拒否（`false`）と判定された場合、後続のフィールドレベルACLは評価されず、レコード全体へのアクセスが即座に遮断されます。

### 1.2 第2ゲート：フィールドレベルACLと6段階の優先順位

レコードレベルのアクセスが許可された後にのみ、個々のフィールド（列）に対する権限が評価されます。テーブルの継承関係（例：親テーブル `task` を継承する子テーブル `incident`）とワイルドカード（`*`）が存在する場合、プラットフォームは具体的な定義から汎用的な定義へと向かう以下の6段階の優先度順でACLを検索します[^acl-inheritance]。

| 優先順位 | 評価対象パターン | 具体例（`incident.number` 参照時） | 評価の挙動 |
| :--- | :--- | :--- | :--- |
| **第1順位** | `[Child_Table].[field]` | `incident.number` | 子テーブルの特定フィールドACLが存在すれば評価し、以降の順位は検索しません。 |
| **第2順位** | `[Parent_Table].[field]` | `task.number` | 第1順位が存在しない場合、親テーブルの特定フィールドACLを評価します。 |
| **第3順位** | `*.[field]` | `*.number` | 全テーブル共通の特定フィールドACLを評価します。 |
| **第4順位** | `[Child_Table].*` | `incident.*` | 子テーブルの全フィールドを対象とするワイルドカードACLを評価します。 |
| **第5順位** | `[Parent_Table].*` | `task.*` | 親テーブルの全フィールドを対象とするワイルドカードACLを評価します。 |
| **第6順位** | `*.*` | `*.*` | システム全体のフォールバックとなるワイルドカードACLを評価します。 |

上位の優先順位（例：第1順位の `incident.number`）に一致するACLルールが1つでも存在する場合、下位の優先順位（例：第4順位の `incident.*`）は評価対象から除外される仕様（Match-first hierarchy）となっています。一方で、同一の優先順位（例：`incident.number` に対するRead ACL）が複数定義されている場合は、デフォルトのAllow-If型において「いずれか1つでも `true` を返せばアクセス許可（論理和：OR条件）」として動作します。

## 2. 単一ACLルール内の3段階チェック順序（短絡評価）

1つのACLレコードの内部には、「Requires role（ロール）」「Security Attribute / Condition（条件式）」「Script（スクリプト）」の3つの判定要素が存在します。ServiceNowはCPU負荷の低い要素から順番に評価を行い、途中で不一致となった時点で残りの評価をスキップする短絡評価（Short-circuit evaluation）を採用しています[^acl-rule-eval]。

```text
[Single ACL Rule Evaluation Start]
     |
     v
[Step 1: Requires Role / Security Attribute] --[No Match]--> [FAIL: Immediate Exit]
     | [Match]
     v
[Step 2: Condition (Declarative Builder)]    --[No Match]--> [FAIL: Immediate Exit (No Script)]
     | [Match]
     v
[Step 3: Script (Rhino JavaScript)]          --[false]-----> [FAIL: Access Denied]
     | [true]
     v
[PASS: Access Granted]
```

各ステップのランタイム特性は以下の通りです。

- **ステップ1（ロールおよびセキュリティ属性）**: ログイン時にJVMメモリ内のユーザーセッションにキャッシュされたロール情報を参照するため、ナノ〜マイクロ秒単位で最も高速に完了します。
- **ステップ2（Conditionビルダー）**: データベースから取得済みのレコードオブジェクトに対し、Javaネイティブ層でインメモリ比較を行います。ドットウォーク条件を含め、スクリプトエンジンを起動せずに高速な判定が可能です。
- **ステップ3（Script）**: JVM上のJavaScriptインタープリタ（Rhino）を起動してコンテキスト変数をバインドするため、CPUコストが最も高くなります。ロールと条件式で対象を絞り込み、スクリプトの実行回数を最小化する設計が不可欠です。

## 3. アンチパターン検証：スクリプトACLによるN+1クエリの発生メカニズム

ACLの設計不備がデータベースの高負荷とセマフォ枯渇を引き起こす具体例を検証します。

「インシデントの閲覧を、起票者、担当者、または担当グループのマネージャーに限定する」という要件に対し、`incident.None` のRead ACLスクリプトに以下のコードを実装したケースを確認します。

```javascript
// アンチパターン: ACLスクリプト内で別テーブルへのGlideRecordクエリを発行
answer = checkGroupManager();

function checkGroupManager() {
    if (current.opened_by == gs.getUserID() || current.assigned_to == gs.getUserID()) {
        return true;
    }
    // 1レコードの評価ごとに sys_user_group テーブルへ同期SQLを発行（N+1問題）
    var grp = new GlideRecord('sys_user_group');
    if (grp.get(current.assignment_group)) {
        if (grp.manager == gs.getUserID()) {
            return true;
        }
    }
    return false;
}
```

このスクリプトACLが本番環境で引き起こす処理フローは以下の通りです。

1. ユーザーがインシデント一覧画面（1ページ100件表示）を開きます。
2. プラットフォームは取得した100レコードのそれぞれに対して、`incident.None` のRead ACLを1回ずつ実行します。
3. 自分が起票者・担当者でないレコードが評価されるたびに、`sys_user_group` テーブルへの `SELECT` クエリが個別に発行され、1回の画面表示で最大100回の追加SQLが発生します（N+1クエリ問題）。
4. 始業時間帯に50人のオペレーターが同時にリスト画面を開くと、数千回の同期SQLがデータベースへ集中し、スレッドの応答待ちによってDefaultセマフォが枯渇します。

## 4. 高効率な認可アーキテクチャの4つの設計施策

N+1クエリやCPU負荷を防ぎ、堅牢なアクセス制御を実現するための4つの設計施策を提示します[^scripting-security][^acl-cache]。

### 4.1 スクリプトを排除した宣言的条件式（Condition）の活用

前述のグループマネージャー判定は、スクリプトを使用せず、Conditionビルダーのドットウォーク機能だけで実装が可能です。

- **設定条件**: `[Opened by] [is] [(dynamic) Me] OR [Assigned to] [is] [(dynamic) Me] OR [Assignment group.Manager] [is] [(dynamic) Me]`

宣言的条件式を使用することで、Rhinoスクリプトエンジンの起動コストを削減し、プラットフォーム標準のキャッシュ機構を活かした高速な評価が行われます。

### 4.2 セッションキャッシュAPI（User Object）の利用

複雑な権限判定のためにスクリプト記述が避けられない場合でも、スクリプト内での `new GlideRecord()` や `GlideQuery` の発行は避ける必要があります。代わりに、ログインセッション確立時にメモリ上にロードされている `GlideUser` API（`gs.getUser().isMemberOf()`、`gs.getUser().getMyGroups()`、`gs.hasRole()` など）を使用することで、データベースへのSQL発行をゼロに抑えられます[^acl-cache]。

### 4.3 Deny-Unless ACL（明示的拒否）とAccess Analyzerの活用

従来のACLは「許可条件を積み上げる方式（Allow-If）」のみでしたが、現在は「指定条件を満たさない限りすべてのアクセスを遮断する方式（Deny-Unless ACL）」が標準機能として提供されています。Allow-If ACLよりも先に評価されるDeny-Unless ACLを配置することで、複数ACLの論理和（OR条件）による意図しない権限開放を構造的に防ぐことができます。また、権限変更時の影響範囲は `Access Analyzer` を用いて事前シミュレーションを行います。

### 4.4 UI制御（UI Policy / Client Script）とサーバー認可（ACL）の分離

`UI Policy` や `Client Script` による `g_form.setReadOnly()` や `g_form.setVisible(false)` は、ブラウザ上のDOM表示を制御する補助機能であり、セキュリティ境界ではありません。ブラウザの開発者ツールやREST API、リスト編集（List v2/v3）からのデータ書き換えを防ぐため、機密性の保護は必ずサーバーサイドのACLで実装します。

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

レコード認可設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **フィールド保護の基本構造** | `table.*`（ワイルドカード）で全列をデフォルト閉鎖し、公開・編集が必要な列のみ `table.field` で個別に開放します。 | `table.*` を広範なロールへ開放し、機密列だけを個別のACLで閉じようとします（列追加時の設定漏れリスクが生じます）。 |
| **評価ロジックの実装手段** | `Requires role` と `Condition`（ドットウォーク含む）を最優先で定義し、スクリプト欄は空欄のまま構成します[^arch-perf-bp]。 | 条件式ビルダーで表現できる単純な比較ロジックをスクリプト欄に記述し、毎レコードでRhinoエンジンを起動させます。 |
| **スクリプト内のデータ参照** | `gs.getUser().getMyGroups()` 等のインメモリセッションAPIを利用し、DBアクセスを発生させません[^acl-cache]。 | ACLスクリプト内で `new GlideRecord()` を実行し、リスト表示時にN+1クエリを発生させます。 |
| **特権管理者の統制** | 人事・機密テーブルのACLでは `Admin Overrides` のチェックを外し、さらに `Deny-Unless ACL` を併用して特権アクセスを統制します。 | 全ACLで `Admin Overrides = true` を維持し、システム管理者が機密データを無制限に閲覧できる状態を放置します。 |

## 6. 実務上の注意点・現場のハマりどころ

実機での権限設計や運用保守において、エンジニアが直面しやすい3つの技術的注意点を解説します。

### 6.1 「Number of rows removed by Security constraints」とBefore Queryの使い分け

ACLは、データベースがSQLクエリを実行してレコードを取得した「後」に、アプリケーション層で1件ずつフィルタリングを行います。そのため、10万件のレコードのうちユーザーが閲覧可能なレコードが10件しかない場合、リスト画面の1ページ目（100件取得）で99件がACLによって除外され、画面下部に「Number of rows removed by Security constraints: 99」というメッセージとともに1件だけが表示される「歯抜けリスト現象」が発生します。

この事象を解消する手段が `Before Query Business Rule`（`current.addQuery()`）です。両者の技術的な境界は以下の通りです。

| 比較項目 | Access Control List (ACL) | Before Query Business Rule |
| :--- | :--- | :--- |
| **評価レイヤー** | アプリケーション層（DBからレコード取得後にJVM上で評価） | データベース層（SQL発行前に `WHERE` 句へ条件を動的結合） |
| **リスト表示の挙動** | 権限のない行がページ単位で除外され、件数不一致や歯抜け表示が発生します。 | 最初から権限のある行のみがDBから抽出され、ページネーションが正常に動作します。 |
| **集計・レポートへの影響** | `GlideAggregate` 等の集計結果とリスト表示件数に乖離が生じる場合があります。 | SQLの `WHERE` 句が書き換わるため、`COUNT` 等の集計時もフィルタが強制適用されます。 |
| **設計上の本来の役割** | セキュリティの最終防衛線（Create / Read / Write / Deleteの厳密な認可） | 大量データの事前絞り込みによるパフォーマンス向上とUX改善 |

ただし、`Before Query Business Rule` で除外されたレコードは、スクリプト内の `GlideRecord` 検索からも完全に不可視となるため、重複チェック処理などがすり抜ける副作用があります。したがって、セキュリティ要件の担保はACL（または後述するSecurity Data Filters）で行い、リスト表示の歯抜け防止の補助として `Before Query` を組み合わせる設計が適切です。

### 6.2 従来のData Filtration非推奨化と移行アプローチ

Tokyoリリースで導入された従来の `Data Filtration`（`sys_data_filtration`）プラグインは、Yokohamaリリース以降のロードマップにおいて将来的な非推奨化（Deprecation）の対象となっています[^data-filtration-docs]。

これから新規に構築する環境では、従来のData Filtrationは採用せず、Pre-queryでSQLのWHERE句に条件を注入する後継機能「Security Data Filters (SDF)」（Day 04で詳述）またはプラットフォーム標準の「Deny-Unless ACL」＋「Security Attributes」へ移行する設計方針を採る必要があります。

### 6.3 Admin Overridesの挙動と監査コンプライアンス上の盲点

ACLフォームに存在する `Admin Overrides` チェックボックスが有効（デフォルト `true`）になっている場合、`admin` ロールを持つユーザーは、そのACLに定義されたロール・条件式・スクリプトをすべてバイパスして無条件に `true`（許可）を得ます。

金融機関の監査や人事（HRSD）・セキュリティインシデント（SecOps）の要件において、「システム管理者であっても業務上の権限がない機密レコードは閲覧不可とする（職務分掌：SoD）」という統制が求められる場合、対象テーブルに関連するすべてのAllow-If ACLの `Admin Overrides` を無効化するか、`Admin Overrides = false` を設定した `Deny-Unless ACL` を最前段に配置する必要があります。

## 7. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、ACLの評価順序とSQL負荷を検証する手順は以下の通りです。

1. **ACLルール定義と評価方式（Allow-If / Deny-Unless）の確認**
   - モジュール: `All > System Security > Access Control (ACL)`（要 `security_admin` 権限昇格）
   - 確認内容: `incident.*`（`read`）等のACLレコードを開き、`Decision Type`（Allow If / Deny Unless）、`Admin overrides`、および `Requires role` → `Security Attribute Condition` → `Data Condition` → `Advanced Condition`（`Script`）の配置構造を確認します。

   ![Access Control - incident.* (Basic Settings)](https://lh3.googleusercontent.com/d/19xvT4OF2txQ-qKRxW2CzI_RSwmnpZqtg)
   *▲ 図7-1：PDI実機における `Access Control`（`incident.*`）の基本設定画面。`Decision Type`（`Allow If` / `Deny Unless`）や `Admin overrides` の有効・無効を定義します。*

   ![Access Control - incident.* (Conditions)](https://lh3.googleusercontent.com/d/1i7AOzWBJ-OGQtlq1SZI2YK5l_8FV0FoR)
   *▲ 図7-2：`Access Control` の条件設定セクション。`Requires role`、`Security Attribute Condition`、`Data Condition` の宣言的評価が先行し、すべて通過した場合のみ `Script` が評価される構造を確認できます。*

2. **Debug Security Rulesによる6段階評価ツリーの可視化**
   - モジュール: `All > System Security > Debugging > Debug Security Rules`
   - 確認内容: デバッグ有効化後に `incident` フォームを開き、画面下部のログでテーブルレベル（`record/incident/read`：Deny Unless / Allow If）からフィールド／ワイルドカードレベル（`record/incident.*/read` 等）へ評価が遷移するツリー出力とキャッシュヒット状況を確認します（※確認後は `Stop Debugging` を実行）。

   ![Debug Security Rules - incident Evaluation Log](https://lh3.googleusercontent.com/d/1vx0ygDMmtDFoKD6_-wrPlhLxrvzVjG8Y)
   *▲ 図7-3：`Debug Security Rules` 有効化時のACL評価トレース出力。行レベル（`record/incident/read`）からフィールドレベル（`record/incident.*/read` 等）への段階的評価と、各要素（Role / Condition / Script）の判定結果を確認できます。*

3. **Access Analyzerによる権限シミュレーション**
   - モジュール: `All > Security Center > Access Analyzer > Analyze Permissions`
   - 確認内容: `Evaluate access` タブから特定ユーザー（例：`Abel Tuter`）と対象テーブル（`incident`）のレコードを指定し、どのルール（`Security data filter`、`ACL`、`Access handler`、`Data filtration`）によって各操作が許可または拒否されているかを一覧で確認します。

   ![Access Analyzer - Permissions Evaluation](https://lh3.googleusercontent.com/d/1Qm6Tvu87_fOoWG42Ota4TafqJTbBzyXI)
   *▲ 図7-4：PDI実機における `Access Analyzer` の検証結果画面。対象ユーザーを直接Impersonateすることなく、CRUD操作ごとの最終的な許否判定と根拠ルールを一覧で診断できます。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 03で解説したレコード認可（ACL）設計の原則は以下の3点に集約されます。

- **6段階の継承優先度と最小権限の徹底**: `table.None` で行アクセスを制御した上で、`table.*` で全列を保護し、必要な列のみを `table.field` で開放します。
- **宣言的評価の優先とN+1クエリの排除**: ACLではロールとConditionビルダーを最優先で使用し、スクリプト内で `GlideRecord` によるSQL発行を行わない設計を徹底します。
- **Deny-Unless ACLとSQL層フィルタの適材適所**: 明示的なアクセス遮断には `Deny-Unless ACL` を活用し、大量データのリスト歯抜け防止には `Before Query Business Rule` や `Security Data Filters` を併用します。

:::note info
次回（Day 04 / 12月4日 朝7:00公開予定）は、マルチ組織や機密データの分離要件に対するアーキテクチャ選定「ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 02: レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](https://qiita.com/mucho243/items/8b7b2b848d61fee5d10d) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 04: ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](https://qiita.com/mucho243/items/2e907e3bc921fc3aeff1) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day03.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day03.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^acl-eval-order]: [ServiceNow Product Docs - Access Control Rules Order of Evaluation](https://www.servicenow.com/docs/r/platform-security/access-control/access-control-rules.html)

[^acl-inheritance]: [ServiceNow Product Docs - Access Control Rules Table Inheritance and Execution Order](https://www.servicenow.com/docs/r/platform-security/access-control/exploring-access-control-list.html)

[^acl-rule-eval]: [ServiceNow Product Docs - Access Control Permission Evaluation Process (Role/Condition/Script)](https://www.servicenow.com/docs/r/zurich/platform-security/access-control/permission-evaluation.html)

[^scripting-security]: [ServiceNow Product Docs - Server Scripting Security and Performance](https://www.servicenow.com/docs/r/api-reference/scripts/general-guidelines-code-generation.html)

[^acl-cache]: [ServiceNow Product Docs - ACL Evaluation and Performance Best Practices](https://www.servicenow.com/docs/r/platform-security/access-control/c_AccessControlRulesDebug.html)

[^data-filtration-docs]: [ServiceNow Product Docs - Data Filtration Overview and Migration to Security Data Filters](https://www.servicenow.com/docs/r/zurich/platform-security/data-filtration.html)

[^arch-perf-bp]: [ServiceNow Product Docs - System Performance and Script Execution Standards](https://www.servicenow.com/docs/r/platform-administration/platform-performance/platform-performance-references.html)