> ◀ [Day 03: 過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](https://qiita.com/mucho243/items/3006eb48f1ac1cdaabd4) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 05: 残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](https://qiita.com/mucho243/items/0b1ebe8658e06bbcfda4) ▶

---

## はじめに：結論とデータ分離戦略の原則

ServiceNowにおけるマルチ組織・機密データの分離設計では、「データの分離（レコードの閲覧制限）」と「プロセス・設定の分離（ワークフローや画面定義の個別化）」を厳密に切り分けることが結論となります。単一企業グループ内の子会社間データ分離や機密レコードの秘匿要件に対しては、可逆的かつ高速な「Security Data Filters (SDF)」を第一選択として採用すべきです。

ServiceNowのデータ分離方式には、SQLのWHERE句へ条件を動的注入する「Security Data Filters」、テーブルとビジネスロジックに `sys_domain` 階層を持たせる「Domain Separation」、および物理データベースを分ける「Multi-Instance」の3種類が存在します。各方式はデータベース層へのクエリ負荷、設定の継承構造、およびプラグイン有効化後の可逆性が根本的に異なります。

要件の性質を整理しないまま、単なるレコード閲覧制限のためにDomain Separationを導入した場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **不可逆なアーキテクチャ変更による保守固定化**: Domain Separationは一度有効化すると無効化（ロールバック）ができず、不要になった場合でもインスタンスの再構築以外に解消手段がありません。
- **設定オーバーライドの肥大化とアップグレード工数の増大**: ドメインごとにBusiness RuleやUI Policyの個別上書き（Override）が蓄積し、年2回のアップグレード時に多数の競合（Skipped Changes）が発生します。
- **全社横断レポーティングと集計性能の低下**: ドメイン階層（Top / Leaf）を跨ぐ集計クエリが複雑化し、全社KPIダッシュボードの表示性能やメンテナンス性が低下します。

本稿では、3つのデータ分離アーキテクチャの技術比較、Security Data FiltersのPre-query動作原理、Domain Separationの適用限界、客観的な意思決定ツリー、および実務上の注意点を解説します。

## 1. 3つのデータ分離アーキテクチャの技術比較

ServiceNowにおいて組織間や機密レベルごとにデータを分離する技術方式は、制御レイヤーと分離範囲によって以下の3つに分類されます[^domain-sep-guide][^sdf-docs][^instance-strategy]。

```text
+-----------------------------------------------------------------------------+
|                3 Data Isolation Options in ServiceNow                       |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [1. Security Data Filters (SDF / Pre-query SQL Filtering)]                 |
|   - Layer:         Database SQL Query Generator (Dynamic WHERE Injection)   |
|   - Scope:         Data (Records) only, high-speed filtering                |
|   - Process/UI:    Shared across org (Simple single-domain architecture)    |
|   - Reversibility: Reversible (Enable/disable per filter definition)        |
|                                                                             |
|  [2. Domain Separation]                                                     |
|   - Layer:         Platform-wide (sys_domain / sys_overrides isolation)     |
|   - Scope:         Data + Business Rules, UI, & Config per tenant           |
|   - Process/UI:    Hierarchical management (Support Levels 1-3)             |
|   - Reversibility: Irreversible (Requires instance rebuild to revert)       |
|                                                                             |
|  [3. Multi-Instance]                                                        |
|   - Layer:         Physical Infrastructure (Dedicated URL & RaptorDB/Maria) |
|   - Scope:         Complete isolation (Data, Config, Auth, Upgrade Plan)    |
+-----------------------------------------------------------------------------+
```

各アプローチの非機能特性と運用コストの比較は以下の通りです。

| 比較項目 | Security Data Filters (SDF) | Domain Separation | Multi-Instance (別インスタンス) |
| :--- | :--- | :--- | :--- |
| **主な適用目的** | 特定組織レコード・機密データの閲覧制限 | MSP（複数顧客向け事業）や独立子会社間のテナント分離 | 法規制遵守（データ主権）および完全な物理的・運用的独立 |
| **分離の対象範囲** | データ（レコード）のみ | データ ＋ プロセス ＋ 設定（構成） | プラットフォーム全域（物理レベルで完全独立） |
| **SQL実行への影響** | クエリ生成時に指定条件を `WHERE` 句へ自動結合 | 全クエリに `sys_domain` 経路の条件を自動結合 | なし（別データベースのため相互干渉は発生しません） |
| **導入後の可逆性** | 可逆（ルール単位で即時ON/OFFが可能） | 不可逆（有効化後の無効化は不可能） | 可逆（統合時はマイグレーション開発が必要） |
| **運用・保守負荷** | 低（標準の単一インスタンス運用体制で維持可能） | 高（ドメイン階層とOverrideを管理する専任体制が必要） | 中〜高（インスタンス数に応じたライセンスと管理工数が発生） |

## 2. Security Data Filters (SDF) が第一選択となる技術的根拠

従来のACL（Access Control List）は、データベースからレコードをJVMメモリ上に読み込んだ後に1件ずつ権限を判定するPost-query方式です。そのため、100万件のテーブルから特定子会社の1万件だけを表示する場合でも、ACL単体では不要なレコードの評価コストやリスト画面の歯抜け表示が発生します。

この課題を解決するため、現在のServiceNowアーキテクチャではPre-query（SQL発行前）段階で動作する「Security Data Filters (SDF)」が提供されています[^sdf-docs]。

- **SQLクエリ生成層へのWHERE句動的注入**: ユーザーがリスト画面、レポート、REST API、またはスクリプト（`GlideRecord`）からテーブルへアクセスする際、プラットフォームのクエリ生成エンジンがSQLの `WHERE` 句へフィルタ条件（例：`company = '<自社のsys_id>'`）を自動的に結合します。
- **データベースインデックスを活かした高速抽出**: 条件に合致しないレコードはデータベース層で除外され、アプリケーションノードへ転送されません。さらに、リスト画面の下部に「Number of rows removed by Security constraints」が表示される事象も発生せず、正確な件数カウントとページネーションが維持されます。
- **構成のシンプルさと可逆性**: ビジネスロジック（Business RuleやFlow）を多重化させることなく、対象テーブルと適用対象のSecurity Attribute（ロールやグループ条件）を定義するだけで導入でき、要件変更時には即座に無効化が可能です。

したがって、「単一インスタンス内でグループ会社間や特定部門のレコードを相互に不可視化したい」という要件の大半は、Security Data Filtersによって充足できます。

## 3. Domain Separationの適用基準と構造的トレードオフ

Domain Separationは、単一インスタンス内に仮想的なマルチテナント環境を構築する機能です[^domain-sep-guide]。採用が妥当となるのは、「1つのインスタンスで複数の外部顧客企業へIT運用サービスを提供するMSP（Managed Service Provider）」、または「各子会社が完全に独立したIT部門を持ち、ワークフローや画面設定を個別に自己管理する必要があるコングロマリット企業」に限定されます。

公式ドキュメントでは、Domain Separationの機能を以下の3つのサポートレベルに分類しています[^domain-sep-guide]。

- **Level 1（Tenant Data Management / データ分離）**: 各レコードの `sys_domain` カラムと `sys_domain_path` を用いて、テナント間のデータを論理的に隔離します。
- **Level 2（Tenant Process Management / プロセス分離）**: `sys_overrides` 機構を使用し、標準（Global / Topドメイン）のBusiness Rule、UI Action、SLA定義などを特定の子ドメイン向けに個別上書きします。
- **Level 3（Tenant Self-managed Configuration / 構成管理の委譲）**: 各テナントの管理者に対して、自ドメイン内の設定変更やユーザー管理を独立して行う権限を委譲します。

一方で、Domain Separationを導入する際は、以下の5つの構造的なトレードオフを受け入れる必要があります。

1. **導入の不可逆性**: 一度本番インスタンスでDomain Separationプラグインを有効化すると、データベース全テーブルの構造と内部処理が変更されるため、元の単一ドメイン環境へ戻すことはできません。
2. **設定オーバーライド（`sys_overrides`）によるブラックボックス化**: 子ドメインごとにBusiness RuleやUI Policyの上書きを重ねると、どのドメインでどのロジックが動いているかの追跡が困難になります。
3. **アップグレード検証工数の増大**: ファミリーリリース適用時、ドメインごとに分岐した設定レコードが大量の `Skipped Changes` として検出され、回帰テストのパターン数がドメイン数に比例して増加します。
4. **横断レポーティングとパフォーマンスの制約**: 親ドメインから複数の子ドメインを跨いで集計を行う際、`sys_domain_path` の階層結合クエリが発生し、大規模テーブルでのレポート応答時間が延びる傾向があります。
5. **非対応・制限付きプラグインの存在**: 一部の最新モジュールやAI機能において、Domain SeparationのLevel 2/Level 3が完全にはサポートされない、または追加の構成手順が求められるケースがあります。

## 4. アーキテクチャ選定の客観的意思決定ツリー

組織間・機密データの分離要件に対して、どのアーキテクチャを採用すべきかを判定するマトリクスと意思決定フローは以下の通りです[^domain-sep-guide][^instance-strategy]。

```text
[Requirement: Enforce data access boundaries across orgs / confidentiality tiers]
                    |
                    v
[Q1] Do regulations / data residency (GDPR, China DSL, FISC) mandate physical DB isolation?
    |-- [Yes] ----------> Adopt [Multi-Instance]
    |                     (Dedicated RaptorDB/MariaDB & isolated region)
    v [No]
[Q2] Is isolation needed only for Data (records), or also Process/Config (BR, UI)?
    |-- [Data Only] ----> Adopt [Security Data Filters (SDF)] (Recommended)
    |                     (Pre-query WHERE injection on single-domain instance)
    v [Process/Config also differs]
[Q3] Can differences be parameterized via UI Policy / View Rule / Service Offering?
    |-- [Yes] ----------> Adopt [Security Data Filters + Parameterized OOTB]
    |
    +-- [No (MSP / full tenant process independence required)]
                      +-> Adopt [Domain Separation] (Run sub-prod upgrade PoC)
```

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

データ分離設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **グループ会社間のデータ隔離** | 同一インスタンス内の子会社間データ分離や機密チケット隠蔽には、`Security Data Filters (SDF)` を適用します[^sdf-docs]。 | レコードの閲覧を制限したいだけの要件に対して、不可逆な `Domain Separation` プラグインを有効化します。 |
| **業務プロセスの差異吸収** | 組織ごとの入力項目やSLAの違いは、`Service Offering` や `View Rule`、カタログ変数の条件分岐で標準化します。 | 組織ごとにBusiness RuleやUI Policyを複製・Overrideし、同一テーブル上に多数の分岐ロジックを乱立させます。 |
| **法規制・データ主権への対応** | 国境を越えるデータ移転規制（中国PIPL/DSL、EU GDPR等）や金融監査要件には、`Multi-Instance` による物理分離を選択します[^instance-strategy]。 | 物理的なデータベース分離が求められる法規制要件を、単一インスタンス内の論理分離（Domain Separation）で代替しようとします。 |
| **導入前の影響検証** | Domain Separationを採用する場合は、事前に検証環境で「横断レポートの性能」と「アップグレード時のSkipped処理工数」を検証します。 | 初期構築時の画面分離のしやすさだけを評価して本番導入し、運用開始後の保守工数見積もりを欠落させます。 |

## 6. 実務上の注意点・現場のハマりどころ

データ分離機能を実機へ実装する際に、パフォーマンス障害や設計手戻りを引き起こしやすい3つの技術的注意点を整理します。

### 6.1 SDF条件カラムのインデックス欠落とフルテーブルスキャン（FTS）

Security Data Filters (SDF) は、対象テーブルに対するすべてのSQLクエリの `WHERE` 句にフィルタ条件を強制注入します。この仕組みは裏を返せば、「SDFで指定した条件カラムにデータベースインデックスが存在しない場合、そのテーブルへのあらゆるアクセスがフルテーブルスキャン（Full Table Scan）になる」ことを意味します[^sdf-docs]。

特に以下の2つの設定は、本番環境で深刻なクエリ遅延を引き起こします。

- **インデックス未設定のカスタム項目（`u_*`）の指定**: インデックスを作成していない参照項目や文字列項目をSDFのフィルタ条件に指定すると、数百万件のレコードに対する全件走査が毎トランザクションで発生します。
- **部分一致演算子（`CONTAINS` / `LIKE '%...'`）の使用**: フィルタ条件に `CONTAINS` を使用すると、B-Treeインデックスが構造的に利用できなくなるため、インデックスの有無にかかわらずフルテーブルスキャンが発生します。

SDFを本番適用する前には、必ず公式の診断機能である `SDF Performance Analysis Tool` を実行して対象クエリの実行計画（EXPLAIN）とインデックス適合性を検証し、必要に応じて複合インデックス（Composite Index）を追加する手順が必須です。

### 6.2 従来のData Filtration（`sys_data_filtration`）とSDFのアーキテクチャ差異

ServiceNowには、Tokyoリリースで登場した `Data Filtration`（`com.glide.data_filtration`）と、その後継として導入された `Security Data Filters (SDF)` が存在します。従来のData FiltrationはYokohamaリリース以降で非推奨化（Deprecation）の対象となっており、両者には以下の内部構造上の違いがあります。

- **従来のData Filtration**: データベースからレコードを取得した後、ACL評価の直前にメモリ上でフィルタリングを行うPost-query（Pre-ACL）型の挙動を含んでおり、リスト画面で「Number of rows removed by security constraints」が発生する制限がありました。
- **Security Data Filters (SDF)**: データベースへクエリを発行する前のPre-query段階でSQLの `WHERE` 句自体を書き換えるアーキテクチャに刷新されており、DBインデックスの完全活用とリスト歯抜けの解消を実現しています。新規設計では必ずSDFを選択します。

### 6.3 Domain SeparationにおけるGlobalドメインとVisibility Domainの設計ミス

MSP要件等でDomain Separationを実装する際、マスタデータ（`sys_user`、`cmn_location`、`cmdb_model` 等）をどのドメインに配置するかの設計を誤ると、深刻な参照不整合が発生します。

`global` ドメインに配置したレコードは全テナントから参照可能となりますが、逆にテナントAのレコードからテナントBのユーザーを参照できてしまう情報漏洩リスクが生じます。また、複数ドメインを兼務する運用担当者に対しては、所属ドメインとは別に `Visibility Domains`（閲覧許可ドメイン）や `Contains` 関係を付与する必要がありますが、この階層を深くしすぎるとSQLの `IN ('domain_a', 'domain_b', ...)` 句が肥大化し、クエリ性能が劣化する点に注意が必要です。

## 7. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、Security Data Filtersの設定と性能診断を確認する手順は以下の通りです。

1. **Security Data Filtersの定義画面確認**
   - モジュール: `System Security > Security Data Filters`（`sys_security_data_filter.list`）
   - 確認内容: 対象テーブル（例：`incident`）、適用条件となる `Security Attribute`（ロールやユーザー属性）、および注入される `Filter` 条件の定義構造を確認します。

   ![PDI実機検証：Security Data Filter定義画面 (sys_security_data_filter)](https://lh3.googleusercontent.com/d/1PCHTlCUX5m6b-gyViBLPl2v1cfl1oy-V?v=2)
   *▲ 図7-1：PDI実機における `Security Data Filter` の定義画面（`incident` テーブルに対して `Priority is 1 - Critical` と `Security Attribute Condition` を指定）。*

2. **Access AnalyzerによるData Filter評価の確認**
   - モジュール: `All > Security Center > Access Analyzer > Analyze Permissions`（※環境によってはSDFのパフォーマンス分析機能と併せて確認）
   - 確認内容: 対象ユーザー・対象テーブル（`incident`）を指定して **Evaluate access** を実行し、`Query Evaluation` / `Data Filter Evaluation` タブでSecurity Data Filterの評価結果を確認します。

   ![PDI実機検証：Access Analyzer (Analyze Permissions) によるSDF評価確認](https://lh3.googleusercontent.com/d/1bE844LhQyRWwVX8Db4_vX-0vJlNrTv7n?v=2)
   *▲ 図7-2：PDI実機における `Access Analyzer > Analyze Permissions` の診断結果画面。`Data Filter Evaluation` により対象レコードへのフィルタ適用状態を確認できます。*

3. **Debug SQLによるPre-query WHERE句注入の確認**
   - モジュール: `System Diagnostics > Session Debug > Debug SQL`
   - 確認内容: SDF適用ユーザーのセッション（Impersonate）で `incident_list.do` を開き、Session Logに出力された `SELECT` 文の `WHERE` 句へSDFのフィルタ条件（例：`priority = 1`）が自動結合されていることを確認します。

   ![PDI実機検証：Debug SQLによるPre-query WHERE句注入の確認](https://lh3.googleusercontent.com/d/1Ivpezp7QGbPUpqtVJWUBa6LSmRZmON2u?v=2)
   *▲ 図7-3：PDI実機における `Debug SQL`（Session Log）の出力例。`task` テーブルへの `SELECT` クエリの `WHERE` 句にSDF条件が動的に結合されていることが確認できます。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 04で解説したマルチ組織・機密データ分離の設計原則は以下の3点に集約されます。

- **データ分離とプロセス分離の厳密な切り分け**: レコードの閲覧範囲を分離したい場合は `Security Data Filters (SDF)` を採用し、単一ドメインのシンプルな構成を維持します。
- **SDF条件カラムへのインデックス必須化**: Pre-queryで全SQLに注入されるSDFのフィルタ条件には、`CONTAINS` を使用せず、必ず完全一致（`=`）と適切なDBインデックスを組み合わせます。
- **Domain SeparationとMulti-Instanceの慎重な選定**: 法規制やデータ主権要件には物理分離である `Multi-Instance` を選択し、`Domain Separation` はMSP等のマルチテナント要件に限定して導入します。

:::note info
次回（Day 05 / 12月5日 朝7:00公開予定）は、機密保護とプラットフォーム機能のトレードオフを扱う「残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 03: 過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](https://qiita.com/mucho243/items/3006eb48f1ac1cdaabd4) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 05: 残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](https://qiita.com/mucho243/items/0b1ebe8658e06bbcfda4) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day04.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day04.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^domain-sep-guide]: [ServiceNow Product Docs - What is Domain Separation and Best Practices](https://www.servicenow.com/docs/r/platform-security/bp-what-is-domain-separation.html)

[^sdf-docs]: [ServiceNow Product Docs - Security Data Filters (SDF) Overview and Configuration](https://www.servicenow.com/docs/r/platform-security/security-data-filters.html)

[^instance-strategy]: [ServiceNow Product Docs - Multi-Instance Topologies and Architectural Considerations](https://www.servicenow.com/docs/r/impact/accelerator-and-initiative-list/multi-instance-topologies.html)