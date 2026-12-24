> [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 02: レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](https://qiita.com/mucho243/items/8b7b2b848d61fee5d10d) ▶

---

## はじめに：結論と本連載の目的

ServiceNowのアーキテクチャ設計における最優先事項は、単なる機能要件の充足ではありません。中長期的にスケールし、年2回のプラットフォームアップグレードを最小限の工数で適用できる構造の確立が結論となります。

本連載（全25回）では、ServiceNow公式の4大基準を統合した「ServiceNow Well-Architected Framework」を体系化します。さらに、ハイブリッドデータベース「RaptorDB」の物理構造と、重大障害（Sev-1）を未然に防ぐ設計原則を検証手順とともに提示します。

ServiceNowのベストプラクティスは、Product DocumentationやBest Practices（旧Now Create / Customer Success Centerから統合）[^best-practices-blog]等に分散しています。設計基準を体系化しないまま開発を進めた場合、現場では以下の3つの技術的・運用的な問題が発生します。

- **非機能要件の欠落と性能限界**: トランザクション占有時間やクエリコストを考慮しない実装により、本番稼働後に応答遅延が発生します。
- **標準機能の上書きと保守工数の増大**: 標準機能（OOTB）を直接改変した結果、アップグレード時に大量の競合（Skipped Changes）が発生します。
- **物理リソース境界の誤認による全系停止**: 同期処理で外部APIを呼び出し、アプリケーションノードの実行枠（セマフォ）を枯渇させます。

本稿では、6大アーキテクチャ領域の選定根拠、マルチインスタンスの物理ランタイム構造、共有責任モデル、および実務上の注意点を解説します。

## 1. 6大アーキテクチャ領域の客観的選定根拠

本連載で定義する6大アーキテクチャ領域は、ServiceNow公式が定める4つの技術ガバナンス基準を統合して策定しています[^blueprint-acc][^cta-blueprint][^healthscan-ds][^ai-war]。

```text
+-----------------------------------------------------------------------------+
|                ServiceNow Well-Architected Framework: 6 Pillars             |
+--------------------------------------+--------------------------------------+
| 1. Platform Core Architecture        | 2. Data & Service Architecture       |
|    (Multi-Instance, Nodes, RaptorDB) |    (CSDM 5.0, CMDB, IRE)             |
+--------------------------------------+--------------------------------------+
| 3. Security, Identity & Trust        | 4. Performance & Scalability         |
|    (ACL, Data Filters, KMF/FEE)      |    (Semaphores, Query Opt, Async)    |
+--------------------------------------+--------------------------------------+
| 5. Upgradeability & DevOps           | 6. Integration & Agentic AI          |
|    (Extension Points, ATF, SDK/Git)  |    (Remote Tables, Kafka, AI Control)|
+--------------------------------------+--------------------------------------+
```

各領域は、以下の4つの公式基準と一対一で対応しています。

- **Certified Technical Architect (CTA) Exam Blueprint**[^cta-blueprint]: 最上位資格であるCTAの出題範囲（CSDM、セキュリティ、統合、インスタンス戦略、ATF、ガバナンス）を骨格として採用しています。

- **HealthScan / Instance Scanの5大品質カテゴリ**[^healthscan-ds]: 公式静的解析ツールの5指標（Security, Upgradability, Performance, Manageability, Usability）を評価基準に組み込んでいます。

- **Architecture Blueprint（Impact Accelerator）**[^blueprint-acc]: エンタープライズ標準の3層構造（Data, Application, Technology Architecture）に準拠しています。

- **AI Agent Well-Architected Review (2026)**[^ai-war]: 自律型AIエージェント（Now Assist / Agentic Workflows）の統制基準を第6領域として統合しています。

## 2. Advanced Multi-Instance Architectureの物理ランタイム構造

ServiceNowの可用性と独立性は、独自基盤である「Advanced Multi-Instance Architecture」によって支えられています[^multi-instance]。適切な設計判断を下すには、画面操作の背後にある物理ランタイム構造の理解が不可欠です。

### 2.1 独立した専用データベースとRaptorDBへの進化

ServiceNowでは、顧客の各インスタンス（本番・検証・開発環境）に対して、物理的・論理的に分離された専用データベースが割り当てられます[^multi-instance]。他社とテーブルを共有しないため高い独立性を確保できますが、非効率なクエリやインデックス不全の負荷はすべて自社インスタンスの性能低下として直結します。

従来のデータベース基盤はMariaDB/MySQLが主流でしたが、現在はPostgreSQLを基盤としたHTAP（Hybrid Transactional/Analytical Processing）エンジン「RaptorDB」への移行が進んでいます[^raptordb-overview]。

RaptorDBは、行指向ストレージによるOLTP（トランザクション処理）と、列指向インデックスを用いたOLAP（分析処理）を単一エンジン内で統合しています。公式ベンチマークでは、トランザクション処理時間で最大53%の短縮、レポート・分析処理で最大27倍の高速化、全体スループットで3倍の向上が報告されています。

### 2.2 アプリケーションノードとセマフォプール

インスタンスの処理層は、冗長化された複数のアプリケーションノード（Tomcat上で稼働するJVMプロセス）で構成されます[^instance-perf]。各ノードの内部では、過負荷によるJVMのメモリ枯渇を防ぐため、「セマフォ（Semaphore）」による同時実行数の制御が行われています。

- **アプリケーションノード**: ブラウザや外部システムからのHTTPリクエストを処理するJVMプロセスです。
- **Default Pool（一般UI用）**: 標準で1ノードあたり16スロットが割り当てられ、画面操作や一部の内部通信を処理します。
- **API_INT Pool（外部連携用）**: 標準で4スロットが割り当てられ、Inbound REST/SOAPリクエストをUI処理から分離します。
- **Ambience / Presence Pool**: 非同期メッセージバス（AMB）による通知配信や、ユーザーの在籍状態同期を処理します。
- **バックグラウンドワーカー**: `sys_trigger` テーブルを監視し、Scheduled JobやFlow、非同期イベントを処理する専用スレッドです。

## 3. 共有責任モデル：SaaS基盤とアーキテクトの責務分界点

ServiceNowを安定稼働させるには、ServiceNow社が担保するインフラ領域と、顧客側のアーキテクトが責任を持つ設計領域の分界点を明確に定義する必要があります[^security-best-practices]。

```text
+-----------------------------------------------------------------------------+
|                    [Customer Architect Responsibilities]                    |
|  - Data Model Design (CSDM 5.0, Table Hierarchy, Composite Indexes)         |
|  - Transaction Design (Semaphore Isolation, Transaction Quotas)             |
|  - Script Quality (GlideQuery/GlideAggregate, No N+1, Async Processing)     |
|  - Access Control & Encryption (ACL Order, Security Data Filters, KMF/FEE)  |
|  - Upgradeability (Extension Points, OOTB Protection, ATF Automation)       |
+-----------------------------------------------------------------------------+
                                       ^
=======================================|=======================================
                     SHARED RESPONSIBILITY BOUNDARY
=======================================|=======================================
                                       v
+-----------------------------------------------------------------------------+
|                    [ServiceNow Platform Responsibilities]                   |
|  - Physical Data Centers & Redundant Infra (Power, Cooling, Physical Sec)   |
|  - Hardware & Network Backbone (DDoS Mitigation, Bandwidth, Switch HA)      |
|  - OS & Middleware Patching (Linux, Tomcat, JVM Runtime)                    |
|  - Database HA / DR (Replication, Automated Failover)                       |
|  - Infrastructure Encryption (Cloud Encryption / Full Disk Encryption)      |
+-----------------------------------------------------------------------------+
```

「SaaSであるためインフラやデータベースの考慮は不要である」という認識は誤りです。アプリケーションノード上のスレッド占有時間、データベースのインデックス設計、およびOOTBコードの保護は、顧客側アーキテクトの設計責務となります。

## 4. 障害発生メカニズム：セマフォ枯渇による全系応答停止

マルチインスタンス構造の物理制約を考慮しない設計が引き起こす代表的な重大障害が、セマフォ枯渇（Semaphore Exhaustion）によるインスタンス全体の応答停止です。

インシデント起票時に外部システムからデータを取得するため、`incident` テーブルの同期 `Before Insert/Update Business Rule` 内にREST API呼び出しを実装したケースを検証します。

1. 平常時は外部APIが0.5秒で応答しており、画面操作の遅延は表面化しません。
2. 外部システム側で高負荷やネットワーク遅延が発生し、APIの応答時間が30秒に悪化します。
3. リトルの法則（`L = λW`）の通り、平均処理時間 `W` が0.5秒から30秒へ60倍に延びると、同一のリクエスト到着率 `λ` でもノード内に滞留するトランザクション数 `L` は60倍に増加します。
4. ノードに割り当てられた全16スロットのDefaultセマフォが外部APIの応答待ちスレッドで埋まります。
5. 後続の一般ユーザーによる画面操作リクエストがすべてセマフォ待機キュー（Queue depth上限150件）に滞留し、最終的にインスタンス全体で画面のタイムアウトが発生します。

単一機能の同期通信の設計不備がノード全体のセマフォを占有し、無関係な全業務モジュールの画面応答を停止させる結果となります。

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

トランザクション分離とリソース保護における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **トランザクション分離** | 外部連携や集計処理は `gs.eventQueue()` やFlow Designerの非同期トリガーへ分離し、バックグラウンドワーカーで実行します[^scripting-practices]。 | 画面操作の同期 `Before Business Rule` 内で外部REST APIを呼び出し、Defaultセマフォを長時間拘束します。 |
| **外部通信の隔壁化** | 連携用アカウントに `web_service_access_only = true` を設定し、通信を `API_INT` プール（4スロット）へ隔離します。 | 外部連携に一般ユーザー権限を使用し、画面操作用のDefaultプール（16スロット）を消費します。 |
| **長時間処理の遮断** | Transaction Quotas（`sysrule_quota`）を適切に設定し、上限時間（UIは298秒、RESTは60秒等）を超えた処理を自動中断します[^trans-quota]。 | クォータルールを無効化、または上限値を過度に引き上げて長時間クエリを放置します。 |
| **ノード状態の監視** | `syslog_transaction` や `Slow Transactions` を定期監視し、セマフォ待機時間や低速SQLを早期に特定します[^perf-best-practice]。 | ユーザーから画面遅延の報告が上がるまで、トランザクションログや待機キューを監視しません。 |

## 6. 実務上の注意点・現場のハマりどころ

実機運用やトラブルシューティングにおいて、エンジニアが直面しやすい技術的な注意点を整理します。

### 6.1 syslog_transactionにおける加害・被害トランザクションの切り分け

画面遅延が発生した際、`syslog_transaction`（トランザクションログ）の `response_time` だけを見ると、すべての処理が遅くなっているように見えます。しかし、実際にリソースを占有している「加害トランザクション」と、セマフォが空くのを待たされている「被害トランザクション」は、以下のカラムで明確に切り分けが可能です。

| 診断対象カラム | 解析の観点と切り分けロジック |
| :--- | :--- |
| `response_time` | リクエスト全体の所要時間（ms）です。加害側・被害側の双方で高い数値を示します。 |
| `business_rule_time` | Business Ruleの実行時間（ms）です。この値が高い場合、DB層ではなく同期API呼び出しやスクリプト処理が滞留原因です。 |
| `sql_time` | データベース処理時間（ms）です。この値が低い場合、インデックス不全やDBロックではなくアプリケーション層の待機が原因と判断できます。 |
| `semaphore_wait_time` | セマフォ獲得までの待機時間（ms）です。この値が高いレコードは、セマフォ枯渇に巻き込まれた「被害トランザクション」です。 |
| `session_wait_time` | 同一ユーザーセッション内の先行リクエスト完了待ち時間（ms）です。同一ブラウザからの連打や多重タブ操作による直列化待機を識別します。 |

### 6.2 未定義エンドポイントによるDefaultセマフォの浸食

連携用アカウントに `web_service_access_only = true` を設定していても、自作したScripted REST APIのURIパスが `sys_semaphore` テーブルのルーティング正規表現に合致しない場合、トラフィックがDefaultプールへ流入するケースがあります。外部連携を実装する際は、`/stats.do` や `v_cluster_transaction.list`（`System Diagnostics > Active Transactions (All Nodes)`）／`v_transaction.list` にて、実行スレッドが確実に `API_INT` プールで処理されているかを確認する必要があります。

### 6.3 同一セッション内のSession Synchによる直列化ブロック

ServiceNowはセッション整合性を保つため、同一の `JSESSIONID` Cookieを持つリクエストを1つずつ直列実行（Session Synchronization）します。外部連携クライアントがCookieを保持したまま並列リクエストを送信すると、単一ノード上でセッションロック待ち（`session_wait_time` の増大）が発生し、スループットが低下します。ステートレスなREST API連携では、クライアント側でCookieを破棄する実装が必要です。

## 7. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、物理ランタイム構造とセマフォ稼働状況を確認する手順は以下の通りです。

1. **データベース接続基盤の確認（`/replication.do` / `/stats.do`）**
   - モジュール: `System Diagnostics > Replication Status`（または `System Diagnostics > Cluster > Cluster Node Status` / `sys_cluster_state`）
   - 確認内容: データベース接続文字列が従来の `jdbc:mysql://` であるか、RaptorDB基盤の `jdbc:postgresql://` であるかを確認します（※単一DB構成や標準権限のPDI環境では `/replication.do` が非表示またはアクセス制限される場合があるため、その場合は `/stats.do` や `sys_cluster_state` を主証跡として確認します）。

   ![PDI実機検証：Replication Status画面 (replication.do)](https://lh3.googleusercontent.com/d/1A1ybUL5DbIEYU9SKD-mmXxFzJsOGHJte)
   *▲ 図7-1：PDI実機における `/replication.do` 画面。クラスタノード接続情報およびPrimary Database接続プロトコル（`jdbc:mysql://...`）の確認（※インスタンス名・クラスタノード名・DBホスト名はセキュリティ保護のためマスキング済み）。*

2. **アプリケーションノードとセマフォ統計の確認（`/stats.do`）**
   - モジュール: `System Diagnostics > Stats > Stats`
   - 確認内容: 接続中ノード名、JVMメモリ使用率（`Servlet Memory` の `In use` 等）、および `Default` や `API_INT` セマフォプールの `Available semaphores` / `Queue depth` / `Queue age` を確認します。

   ![PDI実機検証：Servlet Statistics画面 (stats.do)](https://lh3.googleusercontent.com/d/13_rdkI9lEsR_0fkH-9vVFdLM9jMz1jDm)
   *▲ 図7-2：PDI実機における `/stats.do` 画面。稼働ビルド情報（Build name: Brazil）、JVM稼働統計、およびセマフォセット（Default利用可能枠16）のリアルタイム状態の確認（※インスタンス名・Node ID・IPアドレス等はセキュリティ保護のためマスキング済み）。*

3. **トランザクション内訳のフォレンジック確認（`syslog_transaction_list.do`）**
   - モジュール: `System Logs > Transactions (All Users)`
   - 確認内容: リストレイアウトに `response_time`、`business_rule_time`、`sql_time`、`semaphore_wait_time`、`session_wait_time` を追加し、処理時間の内訳を比較します。

   ![PDI実機検証：Transaction Log画面 (syslog_transaction_list.do)](https://lh3.googleusercontent.com/d/1-a_YrmD4lT_DrY511_7NclW5A1uZpSah)
   *▲ 図7-3：PDI実機における `syslog_transaction_list.do` 画面。各トランザクションの `Response time`、`SQL count`、`SQL time`、`Business rule count`、`Semaphore` の詳細内訳が記録されています（※アカウント識別子等はセキュリティ保護のためマスキング済み）。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 01で解説したマルチインスタンス基盤の設計原則は以下の3点に集約されます。

- **セマフォ占有時間の最小化**: 画面操作の同期トランザクション内にはミリ秒単位で完了する処理のみを配置し、外部通信や集計処理は非同期ワーカーへ分離します。
- **共有責任モデルに基づくガバナンス**: データモデルの正規化、インデックス設計、トランザクションクォータ管理、およびOOTB保護を顧客側アーキテクトの責務として遂行します。
- **6大領域の全体最適**: 単一モジュールの短期的な要件充足のために、プラットフォーム基盤やアップグレード耐性を損なわないよう、常に6大領域への波及効果を検証します。

:::note info
次回（Day 02 / 12月2日 朝7:00公開予定）は、全モジュールとAI活用の基盤となるデータモデル設計「CSDM 5.0による7大ドメイン連携」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 02: レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](https://qiita.com/mucho243/items/8b7b2b848d61fee5d10d) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day01.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day01.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^blueprint-acc]: [ServiceNow Product Docs - Architecture Blueprint Accelerator Overview](https://www.servicenow.com/docs/r/impact/accelerator-and-initiative-list/architecture-blueprint.html)

[^cta-blueprint]: [Now Learning - ServiceNow Certified Technical Architect (CTA) Exam Blueprint](https://learning.servicenow.com/lxp/en/credentials/certified-technical-architect-cta-beta-exam-blueprint?id=kb_article_view&sysparm_article=KB0013442)

[^healthscan-ds]: [ServiceNow Product Docs - HealthScan](https://www.servicenow.com/docs/r/impact/healthscan.html)

[^ai-war]: [ServiceNow Community - ServiceNow AI Agent Well-Architected Review: A Framework for Production-Ready Agentic Use Cases](https://www.servicenow.com/community/ceg-ai-coe-articles/servicenow-ai-agent-well-architected-review-a-framework-for/ta-p/3519547)

[^multi-instance]: [ServiceNow Product Docs - Advanced Multi-Instance Architecture Overview](https://www.servicenow.com/docs/r/servicenow-platform/multi-instance-framework-hermes/advanced-high-availability-setup-hermes.html)

[^raptordb-overview]: [ServiceNow Product Docs - RaptorDB Overview and Architecture](https://www.servicenow.com/docs/r/servicenow-platform/raptordb.html)

[^instance-perf]: [ServiceNow Product Docs - System Performance Overview and Best Practices](https://www.servicenow.com/docs/r/platform-administration/platform-performance/platform-performance-references.html)

[^security-best-practices]: [ServiceNow Product Docs - ServiceNow Security Best Practices Guide](https://www.servicenow.com/docs/r/platform-security/security-center/security-best-practices-manager.html)

[^scripting-practices]: [ServiceNow Product Docs - Technical Best Practices for Server Scripting](https://www.servicenow.com/docs/r/api-reference/scripts/general-guidelines-code-generation.html)

[^trans-quota]: [ServiceNow Product Docs - Transaction Quotas Rules and Configuration](https://www.servicenow.com/docs/r/platform-administration/platform-performance/c_TransactionQuotas.html)

[^perf-best-practice]: [ServiceNow Product Docs - Reviewing transaction logs](https://www.servicenow.com/docs/r/platform-administration/platform-performance/c_TransactionLogResponseTimes.html)

[^best-practices-blog]: [ServiceNow Community - What is Best Practices? Does it replace Now Create?](https://www.servicenow.com/community/grc-blog/what-is-best-practices-does-it-replace-now-create/bc-p/3330820)