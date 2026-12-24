> ◀ [Day 06: 協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](https://qiita.com/mucho243/items/797eb27aa041de891041) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 08: ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](https://qiita.com/mucho243/items/0d28c1f095f13dc9323a) ▶

---

## はじめに：結論とトランザクション制御設計の原則

ServiceNowにおける高負荷対策と可用性設計の結論は、ワークロード種別（UI操作、外部API連携、バックグラウンド処理）ごとにセマフォプールを確実に分離し、Transaction Quota Rules（`sysrule_quota`）によって長時間トランザクションを自動遮断する防御構造を確立することです。さらに、大規模なバッチ連携や高頻度APIが存在する環境では、UIノードとWorker/Integrationノードの物理分離を含めたサイジング設計が不可欠となります。

ServiceNowの各アプリケーションノード（JVMプロセス）は、無制限なスレッド生成によるOut Of Memory（OOM）を防ぐため、セマフォ（Semaphore）によって同時実行トランザクション数を厳格に制限する内部構造を持っています。すべてのリクエストは対応するセマフォプールの空き枠を獲得してから処理を開始し、空きがない場合は待機キュー（Queue）へ入る仕組みとなっています。

セマフォのプール分類やクォータの評価仕様を考慮せずに外部連携やレポート処理を実装した場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **外部APIのバースト通信によるUI画面の応答停止**: カスタムAPIのトラフィックが画面操作用の `Default` プールへ流入し、一般ユーザーのブラウザ操作が待機キュー溢れやタイムアウトで停止します。
- **長時間クエリの放置によるスレッド拘束**: インデックス不全のレポートや大量データ取得APIが数分間にわたってセマフォを占有し、後続トランザクションの玉突き遅延を引き起こします。
- **HTTP 429とHTTP 504の混同による原因特定の遅延**: セマフォ待機キュー満杯による即時拒否（429）と、ロードバランサーのタイムアウト切断（504）の発生レイヤーを誤認し、障害切り分けに時間を要します。

本稿では、セマフォプールの正式仕様、Transaction Quota Rulesの防御設計、Genericノードと専用ノードの分離アーキテクチャ、および実務上の注意点を解説します。

## 1. アプリケーションノードとセマフォプールの内部構造

ServiceNowのインスタンスは、ロードバランサー（ADC）の背後に配置された複数のアプリケーションノードで構成されます[^semaphore-overview][^perf-best-practices]。各ノード内部では、トランザクションの種類に応じて以下の5つの主要なセマフォプールが定義されており、それぞれ独立した実行スロット（Concurrency Limit）と待機キュー上限（Max Queue Depth）を持っています。

```text
                    [Inbound HTTP/HTTPS Request (Port 443)]
                                       |
                                       v
              [Cloud Load Balancer (ALB / F5: Timeout 300s)]
                                       |
         +-----------------------------+-----------------------------+
         v                             v                             v
+-----------------------------------------------------------------------------+
|                    Application Node (Tomcat / JVM Process)                  |
|                                                                             |
|  +-----------------------+  +-----------------------+  +-----------------+  |
|  | Default Pool          |  | API_INT Pool          |  | Amb / Presence  |  |
|  |  - Slots: 16          |  |  - Slots: 4           |  |  - Amb_Send: 4  |  |
|  |  - Queue Limit: 150   |  |  - Queue Limit: 50    |  |  - Amb_Recv: 4  |  |
|  |  - Usage: UI / Portal |  |  - Usage: REST / SOAP |  |  - Presence: 8  |  |
|  +-----------------------+  +-----------------------+  +-----------------+  |
|  -------------------------------------------------------------------------  |
|  [Background Scheduler Workers (Default 8 Threads: sys_trigger Async Jobs)]  |
+-----------------------------------------------------------------------------+
```

各セマフォプールの標準仕様と処理対象の対応は以下の通りです[^semaphore-overview]。

| セマフォプール名 | 標準実行枠 (1ノードあたり) | 待機キュー上限 (Queue Depth) | 主な処理対象トランザクション |
| :--- | :--- | :--- | :--- |
| `Default` | 16スロット | 150件 | ブラウザからのUI操作全般、Workspace、Service Portal、および一部の内部Ajax通信を処理します。 |
| `API_INT` | 4スロット | 50件 | Table API、Import Set API、Attachment API、SOAPなどの外部インバウンド連携を処理します。 |
| `Amb_Send` | 4スロット | 150件 | Asynchronous Message Bus (AMB / CometD) におけるクライアント発信メッセージを処理します。 |
| `Amb_Received` | 4スロット | 150件 | Record Watcher等によるクライアント画面へのリアルタイム通知配信を処理します。 |
| `Presence` | 8スロット | 50件 | ワークスペース等における複数ユーザーのリアルタイム在籍・閲覧状態（Presence）同期を処理します。 |

このプール分離構造により、仮に外部システムから大量のREST APIリクエストが殺到して `API_INT` プール（4スロット＋キュー50件）が飽和した場合でも、`Default` プール（16スロット）は独立して維持されるため、人間のブラウザ操作が保護される設計となっています。

## 2. Transaction Quota Rules（`sysrule_quota`）による防壁設計

獲得されたセマフォスロットが、非効率なSQLクエリや無限ループによって長時間占有され続ける事態を防ぐ機能が「Transaction Quota Rules（`sysrule_quota`）」です[^sysrule-quota-docs]。バックグラウンドの監視機構が実行中トランザクション（`v_quota_transaction`）の経過時間を常時チェックし、上限時間（`max_duration`）を超過したスレッドに対して強制中断（`Thread.interrupt()`）を発行します。

標準環境（OOTB）で定義されている主要なクォータルールの設定値と設計意図は以下の通りです。

- **UI Transactions（上限：298秒）**: 対話型の画面操作（フォーム保存、リスト検索、レポート表示など）が5分近く滞留した場合に強制キャンセルし、画面上にキャンセル通知を表示してセマフォを解放します。
- **REST Table API request timeout（上限：60秒）**: 外部システムからのTable APIによる大量レコード取得や重い検索クエリを60秒で遮断し、`API_INT` プールの長期拘束を防ぎます。
- **REST Import Set API request timeout（上限：60秒）**: 同期型のImport Set API連携において、重たいTransform処理によるスレッド滞留を60秒で遮断します。
- **REST and JSON Catch All（上限：300秒）**: 個別のAPIクォータルールに合致しなかったREST/JSON通信全体に対するセーフティネットとして機能します。

## 3. ノードアーキテクチャ：Genericノードと専用ノードの物理分離

標準の構成では、インスタンス内のすべてのアプリケーションノードが「Genericノード（汎用ノード）」として稼働しています[^perf-best-practices]。Genericノードでは、単一のJVMプロセスの中にUI処理用の `Default` プール、外部連携用の `API_INT` プール、および非同期ジョブ（`sys_trigger`）を実行する `Scheduler Workers`（標準8スレッド）がすべて同居しています。

しかし、数万人のユーザーと高頻度の外部システム連携が稼働する大規模環境では、同一JVM内での同居構成が以下のリソース競合を引き起こす場合があります。

- **JVMヒープメモリとGC（ガベージコレクション）の干渉**: バックグラウンドの重いバッチ集計や大量のAPIペイロード解析によってJVMヒープが圧迫されると、Stop-The-World GCが発生し、同一ノード上のUIスレッドまで一時停止します。
- **Scheduler WorkerによるDBコネクション競合**: 大量の非同期イベント処理が特定のGenericノードで集中実行されると、そのノードにルーティングされた一般ユーザーの体感速度が低下します。

このような大規模ワークロードに対しては、ServiceNowサポート（またはアーキテクチャレビュー）を通じて、ノードの役割を物理的に分割するサイジング設計を適用します[^perf-best-practices]。

1. **Interactive（UI専用）ノード**: ブラウザからの対話型トラフィックのみを受け付け、バックグラウンドスケジューラを停止（または最小化）して画面応答性能を安定化させます。
2. **Non-Interactive（Worker / Integration専用）ノード**: 重いScheduled Jobやバッチ処理、特定エンドポイント経由の大量API通信を専任で処理し、UIノードへのメモリ・CPU干渉を遮断します。

## 4. アンチパターン検証：API通信がDefaultプールを侵食する3つの要因

「外部連携は `API_INT` プール（4枠）に隔離されるため、大量のAPIを呼び出してもUI画面（`Default` 16枠）には影響しない」と想定していたにもかかわらず、実際にはAPI連携が原因で全ユーザーの画面が停止する事象が発生します。この現象には以下の3つの技術的要因が存在します[^perf-best-practices]。

1. **未定義のカスタムURIパスによるDefaultプールへの流入**: どのリクエストを `API_INT` プールへ割り当てるかは、`sys_semaphore` テーブルに定義されたURIパスの正規表現（例：`/api/now/` 等）によって判定されます。独自に作成したScripted REST APIのネームスペースや特殊なプロセッサ（`.do`）が `API_INT` のルーティング条件から外れている場合、トラフィックが `Default` プールへ流入し、UI用の16スロットを直接消費します。
2. **Cookie（`JSESSIONID`）保持によるSession Synchronizationの直列化待機**: RESTクライアントが初回レスポンスの `JSESSIONID` Cookieを破棄せずに保持したまま、マルチスレッドで並列リクエストを送信すると、プラットフォームはセッション整合性を守るために同一セッションのリクエストを1件ずつ直列化（Session Synch）して処理します。その結果、1つのノードにリクエストが集中して `session_wait_time` が増大し、待機スレッドが滞留します。
3. **データベース層でのテーブルロックとI/O飽和**: たとえアプリケーションノード層のセマフォが `API_INT`（4枠）と `Default`（16枠）に分離されていても、背後のデータベース（RaptorDB / MariaDB）は単一です。API経由でインデックスのない全件検索や大量レコードの同時更新を実行すると、DBのCPUスパイクや行ロック待ちが発生し、結果として `Default` プール側のSQL応答も返らなくなり全系停止へ至ります。

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

セマフォ制御とクォータ設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **API通信のプール分離** | 連携アカウントに `web_service_access_only = true` を設定し、カスタムAPIも確実に `API_INT` プールで処理されるよう構成します[^semaphore-overview]。 | 一般ユーザー権限や未定義パスで大量の外部連携を実行し、UI操作用の `Default` プール（16スロット）を消費させます。 |
| **RESTクライアント実装** | ステートレスなAPI連携ではクライアント側でCookie（`JSESSIONID`）を保持せず、HTTP 429受信時の指数バックオフ再試行を実装します。 | Cookieを保持したまま並列リクエストを送信してSession Synchロックを引き起こし、エラー時に即時リトライを繰り返します。 |
| **クォータ上限値の管理** | OOTBのクォータ設定（UI: 298秒、REST: 60秒）を維持し、タイムアウトする処理はページング分割または非同期化で改修します[^sysrule-quota-docs]。 | タイムアウトエラーを回避するために `sysrule_quota` の秒数を数千秒へ引き上げ、長時間スレッドによるセマフォ占有を許します。 |
| **大量データ連携の方式** | 大量データの投入・抽出には、非同期Import Set（Stagingテーブル投入後に非同期Transform）やStream Connectを使用します。 | 1回の同期REST APIリクエストで数万件のレコードを一括取得・更新しようとし、セマフォとDB I/Oを飽和させます。 |

## 6. 実務上の注意点・現場のハマりどころ

高負荷時のトラブルシューティングやクォータ設定において、エンジニアが正確に理解しておくべき3つの内部仕様を詳述します。

### 6.1 HTTP 429とHTTP 504の発生レイヤーと原因の決定的な違い

外部連携システムがServiceNowへリクエストを送信した際に発生するエラーのうち、`HTTP 429 (Too Many Requests)` と `HTTP 504 (Gateway Timeout)` は発生レイヤーと内部状態がまったく異なります[^semaphore-overview]。

| 比較項目 | HTTP 429 (Too Many Requests) | HTTP 504 (Gateway Timeout) |
| :--- | :--- | :--- |
| **ステータス返却元レイヤー** | アプリケーションノード内部（Tomcat / Servlet層） | インスタンス前段のロードバランサー（ALB / F5 ADC層） |
| **発生の直接トリガー** | セマフォ実行枠（例：`API_INT` 4枠）がすべて埋まり、さらに待機キュー（上限50件）も満杯になった瞬間に発生します。 | リクエストがセマフォ待機キューまたは実行中に入った後、300秒以内に応答が完了しなかった場合に発生します。 |
| **応答までの所要時間** | ミリ秒単位で即座にエラー応答が返却されます（Fail-fast遮断）。 | リクエスト送信から約300秒（5分）経過した時点で切断されます。 |
| **主な原因と対策** | 短時間の過剰な同時リクエスト（バースト送信）が原因です。送信側の並列度抑制とバックオフ制御が必要です。 | 重いSQLや外部通信待ちによるスレッドの長時間拘束が原因です。クエリのインデックス最適化とクォータ設定が必要です。 |

つまり、HTTP 429は「入り口の待機列が満員で入館を断られた状態」であり、HTTP 504は「入館して並んだものの、5分経っても処理が終わらずゲートウェイに強制退去させられた状態」を示します。

### 6.2 UI Transactionsのクォータ上限が300秒ではなく「298秒」である理由

`sysrule_quota` テーブルを確認すると、UI Transactionsの `Max Duration` はキリの良い300秒（5分）ではなく、`298` 秒に設定されています[^sysrule-quota-docs]。

この「2秒の差」には明確なアーキテクチャ上の理由があります。ServiceNowのクラウドインフラ前段に配置されているロードバランサー（ADC）は、無通信状態で300秒が経過したHTTPコネクションをインフラ層で強制切断し、ブラウザへインフラ層の `HTTP 504 Gateway Timeout`（または真っ白なエラー画面）を返す仕様となっています。

もしUIクォータを300秒以上に設定してしまうと、プラットフォーム側がキャンセル画面を返す前にロードバランサーに通信を切断され、ユーザーは何が起きたか分からないままセッションを見失います。そこで、ロードバランサーの300秒タイムアウトが発動する「2秒前（298秒）」にアプリケーションノード側でトランザクションを安全に中断し、「Transaction cancelled: maximum execution time exceeded」という案内メッセージを含む正常なHTMLレスポンスをブラウザへ返却できるように設計されています。したがって、UIクォータを300秒以上へ変更する設定は行ってはなりません。

### 6.3 クォータ評価における「最短 `max_duration` 優先」の仕様

`sysrule_quota` テーブルには `Order` フィールドが存在しません（または評価順序の排他制御を行いません）。Business RuleやACLの感覚で「条件を絞った個別クォータルールを追加すれば、そのルールだけが適用される」と誤解しやすいポイントですが、Transaction Quotaの評価エンジンは異なるアルゴリズムで動作します[^sysrule-quota-docs]。

1つのトランザクションが開始された際、プラットフォームは条件（`Condition`）に合致するすべての有効な `sysrule_quota` レコードを抽出し、その中で「最も短い `max_duration`（最小秒数）を持つルール」を適用してスレッドを中断します。

たとえば、「特定のバッチ用REST APIだけ120秒まで許可したい」と考えて120秒のカスタムクォータルールを追加しても、既存の `REST Table API request timeout`（60秒）の条件にも合致している限り、短い方の60秒で強制キャンセルされます。特定通信の制限時間を緩和する場合は、既存の包括ルール側の条件式に除外条件（例：`URI does not contain ...` 等）を明示的に追加する必要があります。

## 7. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、セマフォプールとクォータの稼働状況を確認する手順は以下の通りです。

1. **ノード統計画面（`/stats.do`）によるセマフォプールの確認**
   - URL / モジュール: `System Diagnostics > Stats > Stats`（`/stats.do`）
   - 確認内容: `Semaphores` セクション内の `Default`（16枠 / Queue 150）、`API_INT`（4枠 / Queue 50）、`Amb_Send`、`Amb_Received`、`Presence` のリアルタイム稼働数値を確認します。

   ![PDI実機検証：Servlet Statistics画面 - Defaultセマフォ (stats.do)](https://lh3.googleusercontent.com/d/17ENtHOJkLir7KjfayjMS6H4StaAKBBkp?v=2)
   *▲ 図7-1：PDI実機における `/stats.do` 画面（`Default` セマフォプール）。最大同時実行数 `16`、待機キュー上限 `150`、および実行中スレッド（`/sys.scripts.do` 等）によるセマフォ占有状況を確認できます（※セッション識別子はセキュリティ保護のためマスキング済み）。*

   ![PDI実機検証：Servlet Statistics画面 - API_INT・Presenceセマフォ (stats.do)](https://lh3.googleusercontent.com/d/1vPn8gNNhatSmaUGCxOL1vux6lJdKy_XG?v=2)
   *▲ 図7-2：PDI実機における `/stats.do` 画面（`API_INT` および `Presence` セマフォプール）。外部連携用の `API_INT`（最大同時実行数 `4`、待機キュー上限 `50`）と在籍状態同期用の `Presence`（最大同時実行数 `8`）が独立して管理されています。*

2. **Transaction Quota Rules（`sysrule_quota`）の定義確認**
   - モジュール: `System Definition > Transaction Quota Rules`（`sysrule_quota.list`）
   - 確認内容: `UI Transactions` のMax Durationが `298` 秒、`REST Table API request timeout` が `60` 秒に設定されていること、および各ルールの条件式（`Condition`）を確認します。

   ![PDI実機検証：Transaction Quota Rules一覧画面 (sysrule_quota.list)](https://lh3.googleusercontent.com/d/13BBIj2vFnMtn5PZj38RpCBfd_SAr9nq-?v=2)
   *▲ 図7-3：PDI実機における `sysrule_quota.list` 画面。各種トランザクション種別ごとに上限時間（`Maximum Duration (seconds)`）と適用条件が定義されています。*

   ![PDI実機検証：Transaction Quota Rule - UI Transactions設定画面](https://lh3.googleusercontent.com/d/1KmE0De4GL2fYnqsa1ZxWEhwvQ_BueTXJ?v=2)
   *▲ 図7-4：`UI Transactions` ルールの詳細画面。ロードバランサーの300秒切断を回避するため `Maximum Duration (seconds)` が `298` 秒に設定され、`URI does not contain sys.scripts` の除外条件が付与されています。*

   ![PDI実機検証：Transaction Quota Rule - REST Table API request timeout設定画面](https://lh3.googleusercontent.com/d/1TqU1nJti7-M3-OiM47QB-0EfpwC0q0iL?v=2)
   *▲ 図7-5：`REST Table API request timeout` ルールの詳細画面。`Type is REST` かつ Table APIのURL正規表現に一致する通信を `60` 秒で強制遮断する設定が確認できます。*

3. **Active Cluster Transactions（`v_cluster_transaction`）による実行中スレッドの確認**
   - モジュール: `System Diagnostics > Active Transactions (All Nodes)`（`v_cluster_transaction.list`）
   - 確認内容: 現在セマフォを獲得して実行中のトランザクション一覧と、異常滞留時の管理者による強制終了（`Kill` UI Action）のインターフェースを確認します。

   ![PDI実機検証：Active Cluster Transactions画面 (v_cluster_transaction.list)](https://lh3.googleusercontent.com/d/1PJBLf2CmKAEZysjuqGRu4R8d6NQ4t4Fq?v=2)
   *▲ 図7-6：PDI実機における `v_cluster_transaction.list` 画面。長時間実行中の `/sys.scripts.do`（`Default-thread-35`、経過時間 `1 Hour 37 Minutes`、SQL実行数 `7,337,433`）などのスレッド状態や実行時間を確認でき、右上の `Actions on selected rows...` 等から強制終了（Kill）が可能です（※Node ID・アカウント識別子はセキュリティ保護のためマスキング済み）。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 07で解説したセマフォ制御とクォータ設計の原則は以下の3点に集約されます。

- **ワークロード別のセマフォプール隔離**: 外部連携には必ず `web_service_access_only` と適切なエンドポイント設計を適用し、`API_INT` プール（4枠）へ隔離してUI用の `Default` プール（16枠）を保護します。
- **298秒ルールと最短優先仕様に基づくクォータ設計**: ロードバランサーの300秒切断を防ぐ298秒の設計意図を守り、合致ルールの中で最短秒数が優先される仕様を踏まえて `sysrule_quota` を管理します。
- **非同期化とノード物理分離によるスケーラビリティ確保**: 大量データ処理は非同期ワーカーへオフロードし、大規模環境ではUIノードとWorker/Integrationノードの物理分割を適用します。

:::note info
次回（Day 08 / 12月8日 朝7:00公開予定）は、数年後のデータベース肥大化と性能劣化を未然に防ぐ「大容量テーブルのライフサイクル設計：Table Rotationとsys_audit最適化」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 06: 協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](https://qiita.com/mucho243/items/797eb27aa041de891041) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 08: ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](https://qiita.com/mucho243/items/0d28c1f095f13dc9323a) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day07.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day07.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^semaphore-overview]: [ServiceNow Product Docs - I/O and Semaphores Performance Metrics](https://www.servicenow.com/docs/r/impact/io-semaphores-performance-metrics.html)

[^perf-best-practices]: [ServiceNow Product Docs - System Performance Overview and Best Practices](https://www.servicenow.com/docs/r/platform-administration/platform-performance/platform-performance-references.html)

[^sysrule-quota-docs]: [ServiceNow Product Docs - Transaction Quotas Rules Configuration](https://www.servicenow.com/docs/r/platform-administration/platform-performance/c_TransactionQuotas.html)