> ◀ [Day 20: チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](https://qiita.com/mucho243/items/f6f88422bcc444649457) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 22: サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](https://qiita.com/mucho243/items/ed3009d398c1f6451250) ▶

---

## はじめに：結論と本稿の目的

ServiceNowと外部システム（ERP、CRM、人事基盤、クラウド監視基盤等）を統合する際の最優先原則は、不要なデータ複製を排除する「Zero Copy（データ非保持）アーキテクチャ」と、通信特性に応じた非同期イベント駆動連携の使い分けです。

ServiceNow上で更新やワークフローの直接のトリガーとならない参照用データは、Remote Tablesを用いてオンデマンドで仮想参照します[^remote-tables-docs]。また、秒間数十件を超える高頻度のイベントデータは、Stream Connect for Apache Kafkaを介してプル型で取り込むことで、インスタンスのデータベース容量とトランザクション実行枠（セマフォ）を保護できます[^kafka-stream-connect]。

外部システムのマスタデータやトランザクション履歴をすべて定期バッチでServiceNowの物理テーブルへ複製（インポート）する設計とした場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **バッチ処理によるリソース占有**: 数十万件規模の夜間バッチ同期がバックグラウンドワーカーやインポートスレッドを長時間占有し、他ジョブの遅延を引き起こします。
- **同期タイムラグによるデータの陳腐化**: バッチ実行間隔のあいだ、ServiceNow上のデータは外部システムの最新状態と乖離した古いデータ（Stale Data）となり、業務判断の誤りを招きます。
- **ストレージ肥大化と監査ログの急増**: データの二重保持によってデータベース容量が圧迫されるとともに、更新のたびに `sys_audit`（監査ログ）やインデックス再構築の負荷が増大します。

本稿では、外部連携の4大パターンの選定基準、Remote Tablesによるデータ非保持設計、Stream Connect for Apache Kafkaのネットワークトポロジ、および実務上の注意点を解説します。

## 1. ServiceNow外部連携の4大パターンと選定基準

外部システムとの連携方式は、「ServiceNow側でのデータ永続化の要否」と「通信のリアルタイム性・データ量」の2軸によって4つのパターンに分類されます[^integration-patterns-guide]。

| 連携パターン | 主要機能・コンポーネント | データ永続化 | 通信方式・方向 | 主な適用ユースケース |
| :--- | :--- | :--- | :--- | :--- |
| **データ仮想化 (Zero Copy)** | Remote Tables (`sys_script_vtable`) | なし（インメモリ展開のみ） | 同期Pull（REST / SOAP等） | ERPの在庫・購買履歴の画面表示、外部HRの明細参照 |
| **双方向オーケストレーション** | IntegrationHub (Spokes / Flow Designer) | 最小限（相関IDのみ保持） | 双方向（REST / Webhook） | ID管理基盤のアカウント作成、チャット通知、チケット連携 |
| **イベントストリーミング** | Stream Connect for Apache Kafka | 必要項目のみ（構造化抽出） | 非同期Pull（Kafka Topic） | IoTテレメトリ処理、決済イベント連携、SIEMログ取り込み |
| **一括ETLバッチインポート** | Robust Import Set Transformers (IRE) | あり（CMDB / マスタ保存） | 非同期Batch（JDBC / File） | 初期データ移行、外部ディスカバリツールからのCI一括投入 |

各パターンは排他的なものではなく、業務要件に応じて組み合わせて適用します。たとえば、インシデント画面の関連リストで顧客の外部注文履歴をRemote Tablesでリアルタイム表示しつつ、返品承認が下りた際にはIntegrationHubのSpokeからERPの更新APIを呼び出すといった複合設計が有効です[^integrationhub-overview]。

## 2. Remote Tablesによる「Zero Copy」アーキテクチャ

Remote Tablesは、外部APIから取得したデータをServiceNowの物理データベース（MariaDBやRaptorDB）に一切保存せず、標準のテーブル（`GlideRecord`）と同じインターフェースで画面表示やスクリプト参照を可能にするデータ仮想化機能です[^remote-tables-docs]。

### 2.1 メタデータ構造と命名規則

Remote Tablesには専用の管理テーブル（`sys_remote_table` 等）が独立して存在するわけではありません。通常のテーブル定義マスタである `sys_db_object` 上で、`scriptable_table = true` フラグを有効化したレコードとして定義されます。

外部システムへの通信ロジックやデータマッピング処理は、`sys_script_vtable`（Remote Table Script Definition）テーブルに記述します。テーブル作成時には、物理テーブルとの混同を防ぐため、Globalスコープでは `u_st_`、Scoped Applicationでは `<scope>_st_` というプレフィックスがシステムによって自動的に付与されます。

### 2.2 インメモリ展開とセッションキャッシュ（Cache TTL）

ユーザーがRemote Tableのリスト画面を開いた際、またはスクリプトで `GlideRecord('u_st_remote_order').query()` を実行した際、ServiceNowは `sys_script_vtable` のスクリプトを実行して外部REST API等を呼び出します。

取得されたJSON等のレスポンスデータは、アプリケーションノードのJVMヒープメモリ上に一時的な仮想レコードセット（`v_table` API）として展開されます。同一画面の再読み込みやページング操作による外部APIの過剰呼び出しを防ぐため、`sys_script_vtable` では最大3,600秒（60分）までの `Cache TTL`（Time-To-Live）を設定でき、ユーザーセッション単位で結果をキャッシュ保持する仕組みとなっています[^remote-tables-docs]。

### 2.3 ライセンス上の免除規定（Exempt Tables）

ServiceNowのカスタムテーブルライセンス管理（Custom Table Guide）において、`scriptable_table = true` で構成されたRemote Tablesは「免除テーブル（Exempt Tables）」として規定されています。物理データベース上にストレージ領域を確保しないため、App Engine等の有償カスタムテーブル枠（Table Count）を消費せずに外部データ参照画面を追加できます。

## 3. Stream Connect for Apache Kafkaのネットワークトポロジ

秒間数百〜数千件に達するイベントデータをREST APIのPush方式で直接受信すると、アプリケーションノードの `API_INT` セマフォプール（標準4スロット）が飽和します。高スループットの非同期連携には、Stream Connect for Apache Kafkaを採用します[^kafka-stream-connect]。

```text
+-----------------------------------------------------------------------------+
| Pattern A: Stream Connect with Hermes (On-Premises / Private VPC)           |
|  [Internal Kafka Cluster] --> [MID Server (Message Replication)]            |
|                                       | (mTLS / Port 443)                   |
|                                       v                                     |
|                        [ServiceNow Hermes Messaging] --> [Instance Worker]  |
+-----------------------------------------------------------------------------+
| Pattern B: Stream Connect for Direct Kafka (Public Managed Kafka)           |
|  [Confluent Cloud / Amazon MSK] <-- (Direct TLS) <-- [Instance Worker]      |
|   * Consumes topics directly from instance without MID Server               |
+-----------------------------------------------------------------------------+
```

Kafkaクラスタの配置場所（ネットワーク境界）に応じて、以下の2つの接続トポロジを使い分けます。

- **Stream Connect with Hermes（オンプレミス / プライベートVPC）**: 社内ネットワークや閉域網内のKafkaクラスタと接続する構成です。社内側に配置したMID ServerのMessage ReplicationエンジンがKafkaトピックを購読し、ServiceNow側のHermesメッセージング基盤へデータを中継するため、MID Serverの構築が必須となります。
- **Stream Connect for Direct Kafka（パブリックマネージドKafka）**: Confluent CloudやAmazon MSKなど、インターネットから到達可能なエンドポイントを持つマネージドKafkaと接続する構成です。ServiceNowインスタンスからTLS（mTLSまたはSASL）で直接Kafkaブローカーへ接続するため、MID Serverは不要です[^kafka-stream-connect]。

いずれの構成においても、ServiceNow側がコンシューマとして自身の処理余力に応じてメッセージを取り出すプル型（Pull-based）のバックプレッシャー制御が働くため、突発的なトラフィック急増時にもインスタンスのセマフォ枯渇を防止できます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

外部システム連携における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **参照専用データの統合** | 画面表示のみの外部データはRemote Tables（`u_st_`）でオンデマンド取得し、DBへの複製を行いません[^remote-tables-docs]。 | 閲覧用途の外部マスタを毎晩バッチで物理テーブルへ全件インポートし、ストレージと監査ログを消費します。 |
| **高頻度イベントの受信** | 大量イベントはStream Connect for Apache Kafkaでキューイングし、プル型で負荷を平準化して取り込みます[^kafka-stream-connect]。 | 外部監視ツールから毎秒多数のREST APIリクエストを直接送信し、`API_INT` セマフォを枯渇させます。 |
| **接続先と認証情報の管理** | Connection & Credential Aliases（`sys_alias`）を使用し、スクリプトと接続先設定を疎結合に分離します[^integrationhub-overview]。 | Business RuleやScript Include内に外部URLやAPIキーを直接ハードコードし、環境移行時に手動書き換えを行います。 |
| **CMDBへのデータ投入** | 外部資産データの永続化が必要な場合は、Robust Import Set TransformersとIREを経由して名寄せ投入します[^integration-patterns-guide]。 | Transform Mapやスクリプトから `cmdb_ci` テーブルへ直接 `insert()` を実行し、重複CIを発生させます。 |

## 5. 実務上の注意点・現場のハマりどころ

Remote TablesやStream Connectを実装・運用する際、エンジニアが直面しやすい技術的な注意点を整理します。

### 5.1 Remote Tablesの取得件数上限（1,000行）と外部API側の事前フィルタリング

Remote TablesはアプリケーションノードのJVMヒープメモリを保護するため、1回のクエリで保持できるレコード数が標準で最大1,000行に制限されています（Enhanced Capacityオプションの有効化時でも最大100,000行です）[^remote-tables-docs]。

現場で陥りやすい注意点が、「外部APIから全件データを取得してからServiceNow側でフィルタリングすればよい」という設計です。`sys_script_vtable` 内で `v_table.addRow()` を呼び出す際、上限件数を超えたレコードは切り捨てられます。そのため、スクリプト内の `v_query.getCondition()` や `v_query.getParameter()` からユーザーの検索条件（例：`customer_id` や日付範囲）を抽出し、外部REST APIのクエリパラメータへ渡して、外部システム側で1,000件以下に絞り込んだ結果セットのみを受信する実装が必須となります。また、Remote Tablesは物理テーブルではないため、標準テーブルとのSQL JOIN（Database Viewでの結合）や、暗号化カラム・添付ファイルの直接保持には対応していない点にも注意が必要です。

### 5.2 sys_db_object上の定義構造とプレフィックス強制による移行時の注意点

Remote Tablesは `sys_db_object` 上で `scriptable_table = true` として管理され、テーブル名には `u_st_`（Global）または `<scope>_st_`（Scoped）のプレフィックスが強制されます。開発初期に通常の物理カスタムテーブル（`u_order`）として作成してしまった後で、後から `scriptable_table` フラグを書き換えてRemote Tableへ変換することはできません。物理テーブルと仮想テーブルでは内部のストレージエンジン処理とライセンス集計区分が異なるため、必ず最初から `System Definition > Remote Tables > Tables` モジュール経由で新規作成する必要があります。

### 5.3 オンプレミスKafka接続（Hermes）におけるMID Server要件とDirect Kafkaとの違い

Stream Connectの導入時、「Kafka連携であればすべてクラウド間で直接通信できる」と誤認してインフラ設計を進めるケースがあります。MID Serverが不要となるのは、パブリック到達可能なエンドポイントを持つ「Stream Connect for Direct Kafka」のみです[^kafka-stream-connect]。

金融機関や製造業などで、オンプレミスまたは閉域VPC内のKafkaクラスタに接続する場合は「Stream Connect with Hermes」構成となり、社内ネットワーク側に専用のMID Serverを配置する必要があります。さらに、Hermes構成で使用するMID Serverには通常のDiscoveryやREST連携とは異なるメトリクス負荷がかかるため、Kafkaメッセージレプリケーション専用のMID Serverノードを分離してサイジングし、インスタンス側のHermesサービス用の相互TLS（mTLS）証明書を適切に構成する運用設計が求められます。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、Remote Tablesと外部連携構成を確認する手順は以下の通りです。

1. **Remote Tablesのテーブル定義確認（`sys_db_object_list.do`）**
   - モジュール: `System Definition > Remote Tables > Tables`
   - 確認内容: クエリ条件 `scriptable_table=true` で絞り込み、テーブル名に `u_st_` または `<scope>_st_` が付与されていることを確認します。

   ![Remote Table 定義（u_st_external_users / Remote Table フラグ有効）](https://lh3.googleusercontent.com/d/1l9wmuTwi9OQrNC3ZYlmnn96a46AGk_Md)
   *▲ 図6-1：PDI実機における `Remote Table`（`u_st_external_users`）の定義画面。`sys_db_object` 上で `Remote Table`（`scriptable_table = true`）が有効化され、物理ストレージを消費しない仮想テーブルとして構成されます。*

2. **Remote Tableスクリプトとキャッシュ設定の確認（`sys_script_vtable_list.do`）**
   - モジュール: `System Definition > Remote Tables > Definitions`
   - 確認内容: `v_query` による検索条件の取得ロジック、`v_table.addRow()` によるインメモリ行追加、および `Advanced` 有効化時に表示される `Cache TTL` の設定値を確認します。

   ![Remote Table スクリプト定義（v_table.addRow()）](https://lh3.googleusercontent.com/d/1FpjTBA3Ou7TsipIPOus6fLPL3Vbkh41h)
   *▲ 図6-2：`Remote Table Definition`（`sys_script_vtable`）のスクリプト定義画面。外部データを取得して `v_table.addRow()` でインメモリ展開するロジックを記述します。*

   ![Remote Table の Advanced タブ（Cache TTL = 60 秒設定）](https://lh3.googleusercontent.com/d/1gf9RPOFl4vT2QbKks4p8Lla4ObAVJLdH)
   *▲ 図6-3：`Remote Table Definition` で `Advanced` を有効化した際に表示されるキャッシュ設定。`Cache TTL`（秒数、最大3,600秒）を指定してセッション単位のインメモリキャッシュを構成できます。*

3. **Connection & Credential Aliasesの構成確認（`sys_alias_list.do`）**
   - モジュール: `Connections & Credentials > Connection & Credential Aliases`
   - 確認内容: エイリアスレコード（`sys_alias`）に対して、実際の接続先URL（`sys_connection`）と認証情報（`discovery_credentials`）がどのように紐付けられているかを確認します。

   ![Connection & Credential Aliases と Connections 関連リスト](https://lh3.googleusercontent.com/d/1xoHUVBPpU4QTaV8TBFSsxEkqRX_h_YmP)
   *▲ 図6-4：PDI実機における `Connection & Credential Aliases`（`sys_alias`）画面。スクリプト側のエイリアス参照と、環境ごとの接続先URL（`Connections` 関連リスト）を疎結合に分離できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 21で解説した外部連携アーキテクチャの設計原則は以下の3点に集約されます。

- **Zero Copy原則の徹底**: ServiceNow側で状態管理や更新を行わない外部参照データは、物理テーブルへインポートせずRemote Tablesでオンデマンドに表示します。
- **通信特性に応じた4大パターンの選定**: リアルタイム参照にはRemote Tables、プロセス連携にはIntegrationHub、高頻度イベントにはStream Connect for Apache Kafka、CMDB一括投入にはIRE統合ETLを割り当てます。
- **事前フィルタリングとトポロジ適合**: Remote Tablesでは外部API側での絞り込みを必須とし、Kafka統合ではネットワーク境界に応じてHermes（MID Server経由）とDirect Kafkaを適切に選択します。

:::note info
次回（Day 22 / 12月22日 朝7:00公開予定）は、オンプレミス環境やプライベートクラウドとの連携を担う「MID ServerのAMBプッシュ同期・クラスタ設計とルーティング」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 20: チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](https://qiita.com/mucho243/items/f6f88422bcc444649457) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 22: サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](https://qiita.com/mucho243/items/ed3009d398c1f6451250) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day21.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day21.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^integration-patterns-guide]: [ServiceNow Product Docs - Integration Strategy Accelerator Overview](https://www.servicenow.com/docs/r/impact/accelerator-and-initiative-list/integration-strategy.html)

[^integrationhub-overview]: [ServiceNow Product Docs - IntegrationHub Overview](https://www.servicenow.com/docs/r/integrate-applications/integration-hub/integrationhub.html)

[^remote-tables-docs]: [ServiceNow Product Docs - Remote Tables Overview](https://www.servicenow.com/docs/r/servicenow-platform/remote-tables/remote-tables.html)

[^kafka-stream-connect]: [ServiceNow Product Docs - Stream Connect for Apache Kafka](https://www.servicenow.com/docs/r/integrate-applications/integration-hub/stream-connect-apache-kafka.html)