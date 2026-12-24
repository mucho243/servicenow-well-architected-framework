> ◀ [Day 14: 一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](https://qiita.com/mucho243/items/b91f0a4aa0cd969aa9bc) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 16: テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](https://qiita.com/mucho243/items/4f1cbfc3e9c5d49682bd) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおける観測可能性（Observability）設計の結論は、障害顕在化後のログ調査ではなく、ログ出力レベル（Log Verbosity）、低速クエリ（Slow Queries）、および外部通信キュー（`ecc_queue`）の3指標を定量監視してインフラ負荷を事前抑制する仕組みの確立です。

ServiceNowのログ記録や外部通信は、アプリケーションノードのローカルディスクやデータベースの共有テーブル（`syslog`、`ecc_queue`）に対する物理I/Oを伴います。そのため、無制御なデバッグログ出力や未最適化のSQL、滞留した通信キューは、それ自体がデータベースやJVMヒープを圧迫する要因となります。

観測可能性の設計と出力統制を欠いたまま運用を続けた場合、現場では以下の3つの技術的・運用的な問題が発生します。

- **無条件のログ出力によるディスクI/O圧迫と検知遅延**: 本番コード内に残されたデバッグ出力がノードのディスクI/Oや `syslog` テーブルを消費し、重要なエラーログの特定を困難にします。
- **高頻度な準低速クエリの累積によるDB負荷増大**: 単発では1秒程度で完了するSQLが1日に数十万回実行され、データベースのCPU使用率とセマフォ待機時間を恒常的に押し上げます。
- **MID Server通信キューの滞留による連携停止**: 外部通信の異常時に `ecc_queue` 上の未処理レコードが肥大化し、Discoveryや外部システム連携が全面的に停滞します。

本稿では、システムプロパティを用いた動的ログレベル制御、`sys_query_pattern` によるSlow Query分析、`ecc_queue` の健全性監視、および実務上の注意点を解説します。

## 1. ログレベル（Log Verbosity）の動的制御とI/O保護

ServiceNowのログ基盤は、呼び出すAPIによって物理的な出力先と負荷特性が異なります[^syslog-best-practices][^log-verbosity]。本番環境のI/Oリソースを保護するには、各APIの動作機序に基づいた使い分けが不可欠です。

### 1.1 ログ出力APIの物理出力先と本番影響

開発時にデバッグ目的で記述される `gs.print()` や `gs.log()` と、Scoped環境でも標準利用される `gs.info()` / `gs.debug()` の違いは以下の通りです。

- **アプリケーションノードのローカルファイル出力（`gs.print()`）**: データベースの `syslog` テーブルには書き込まれず、実行ノードのローカルファイル（`localhost_log`）に直接出力されます。システムプロパティによる出力抑止が効かないため、高トランザクション処理内で実行されるとノードのディスクI/O競合を引き起こします。
- **データベーステーブルへのINSERT（`gs.info()` / `gs.warn()` / `gs.error()`）**: 全ノード共通の `syslog` テーブルに対してSQLのINSERT文を発行します。無条件で大量の情報を出力すると、データベースの書き込み負荷とストレージ消費を増大させます。

### 1.2 System Propertyによる動的ログレベル制御パターン

本番コード内には固定の `gs.info()` や `gs.print()` を記述せず、システムプロパティ（`sys_properties`）またはモジュール別のVerbosity設定によって、障害調査時のみ出力を有効化できる実装を標準とします[^log-verbosity]。

```javascript
// システムプロパティおよび gs.isDebugging() を用いた動的ログ制御の例
var isIntegrationDebug = gs.getProperty('x_comp_app.integration.debug', 'false') === 'true';

if (isIntegrationDebug || gs.isDebugging()) {
    gs.debug('Integration request payload: {0}', JSON.stringify(payload));
}
```

通常稼働時はプロパティを `false` に保つことでデータベースへのINSERTをゼロに抑え、障害発生時のみコード改修なしでデバッグログを取得できます。

## 2. Slow Queries分析によるデータベース性能の維持

ServiceNowには、実行時間が一定の閾値（標準で1,000ミリ秒以上）を超えたSQLクエリを自動検出し、正規化されたパターン単位で集約する `sys_query_pattern`（Slow Queries）機構が備わっています[^slow-query-docs]。

### 2.1 総負荷（Total Execution Time）に基づく優先度判定

Slow Queriesの分析において、単発の最大実行時間（Max execution time）のみに注目するのは適切ではありません。性能改善の優先順位は、「実行回数（Execution count）× 平均実行時間（Average execution time）＝ 総実行時間（Total execution time）」の大きさで決定します[^slow-query-docs]。

たとえば、夜間バッチで1日1回だけ15秒かかるクエリ（総負荷15秒/日）よりも、ポータル画面の表示ごとに1.2秒かかり1日10万回実行されるクエリ（総負荷120,000秒/日）の方が、データベースとセマフォプールに与える負荷は8,000倍大きくなります。週次レビューでは、`Total execution time` の降順で上位10件を抽出して対策を講じます。

### 2.2 全表走査（Table Scan）の排除とインデックス設計

数千万件のレコードを保持する `task` や `sys_audit`、`syslog` テーブルに対して、インデックスが効かない条件（中間一致の `CONTAINS` や `!=` 否定条件、インデックス未設定カラムでのソート）を指定すると、全表走査（Full Table Scan）が発生します。クエリ条件には `sys_created_on` の期間指定や、`active = true` などの選択性の高いインデックス列を必ず含める設計が必要です。

## 3. ECC Queue（External Communication Channel）の健全性監視

ServiceNowインスタンスとオンプレミス環境内のMID Serverを接続する非同期通信基盤が `ecc_queue` テーブルです[^ecc-queue-monitoring]。Discovery、Orchestration、およびMID Server経由のREST/JDBC連携はすべて `ecc_queue` を介して実行されます。

### 3.1 ECC Queueの処理遷移と滞留メカニズム

MID Server連携のトランザクションは、以下の4つのステータス（`state`）と2つの方向（`queue`）の組み合わせで遷移します。

```text
[ServiceNow Instance]                                    [MID Server]
  1. Queue = output / State = ready を INSERT
     ─────────────────────────────────────────▶ 2. ポーリングまたはAMBで検知・取得
                                                   Queue = output / State = processing
                                                3. 外部処理（SSH/WMI/REST/JDBC）を実行
                                                   完了後 State = processed へ更新
  4. BR (Sensor) が起動し結果を処理  ◀───────── 5. 実行結果を返信 INSERT
     Queue = input / State = processing            Queue = input / State = ready
     完了後 State = processed へ更新
```

MID Serverのプロセス停止、ファイアウォールの通信遮断、または対象機器の応答遅延が発生すると、`queue = output` かつ `state = ready` のレコードが処理されずに滞留します。同様に、インスタンス側のSensor処理（Business Rule）が過負荷になると、`queue = input` かつ `state = ready` のレコードが滞留します。

### 3.2 監視すべきアラート閾値

アーキテクトは以下の2つの指標に対して監視アラートを設定し、キューの閉塞を早期に検知する必要があります[^ecc-queue-monitoring]。

- **Stuck Messages（滞留レコード）**: `state = ready` のまま15分以上経過しているレコード件数を監視し、閾値超過時にMID Serverの稼働状態とスレッド使用率を点検します。
- **Error Rate（エラー率の上昇）**: `state = error` となったレコードの急増を検知し、認証失敗や接続先エンドポイントの障害を切り分けます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

観測可能性とインフラ保護における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **ログ出力制御** | `gs.debug()` とシステムプロパティを組み合わせ、通常稼働時はDBへのログ出力を抑制します[^log-verbosity]。 | 本番スクリプト内に `gs.print()` や無条件の `gs.info()` を残し、常時ディスクI/OとDB書込を発生させます。 |
| **Slow Query改善** | `sys_query_pattern` の総実行時間（回数×平均時間）上位を特定し、クエリ条件の絞り込みを優先します[^slow-query-docs]。 | クエリの書き方やソート条件を見直さず、遅延が発生するたびに新規インデックスを無計画に追加します。 |
| **ECC Queue運用** | `state = ready` の滞留時間とペイロードサイズを常時監視し、大容量データは分割連携します[^ecc-queue-monitoring]。 | 数十MBの巨大ペイロードを単一の `ecc_queue` レコードで送受信し、MID ServerのJVMヒープを圧迫します。 |
| **ログ保持期間設計** | テーブルローテーションの標準保持期間を把握し、長期保管が必要な監査ログは外部SIEM等へ転送します[^syslog-best-practices]。 | `syslog` テーブルのローテーション期間を直接延長し、シャード肥大化によるDB性能低下を招きます。 |

## 5. 実務上の注意点・現場のハマりどころ

実機運用やパフォーマンスチューニングにおいて、エンジニアが直面しやすい技術的な注意点を整理します。

### 5.1 gs.print()が動的抑制不能でローカルログを肥大化させる仕様

Globalスコープで歴史的に使われてきた `gs.print()` は、データベースの `syslog` テーブルではなく、アプリケーションノード上の物理ファイル（`localhost_log`）へ直接テキストを書き出します。このメソッドはログレベル（Verbosity）の概念を持たないため、システムプロパティで出力をオフにすることができません。

ループ処理や高頻度のBusiness Rule内に `gs.print()` が残存していると、呼び出された回数だけノードのファイルシステム書込が発生し、さらに有用なスタックトレースが大量の文字列に埋もれて調査効率が低下します。Instance Scanを用いてコードベースから `gs.print()` を完全に排除する運用が必要です。

### 5.2 TPH構造テーブルにおけるDB制約とインデックス設計の注意点（MariaDB / RaptorDB）

Slow Queryを解消する際、すぐにカスタムインデックスの追加を選択するのはリスクを伴います。MySQL/MariaDBを基底とするデータベース環境では、「1つの物理テーブルあたり最大64個までしかインデックスを作成できない」というRDBMS上の物理制約が存在します。

特に `task` や `cmdb_ci` は、配下の全拡張テーブルを単一の物理テーブルに格納するTPH（Table-Per-Hierarchy）構造を採用しています。標準機能だけですでに数十個のインデックスが消費されているため、各プロジェクトが独自のカスタムカラムに次々と単一インデックスを追加すると、64個の上限に到達して以降のテーブル拡張が不能になります。なお、最新の **RaptorDB（PostgreSQLベース）** 環境では MariaDB のような「64インデックス上限」という物理制約は解消されますが、インデックスの乱立は **INSERT/UPDATE 時の書き込みオーバーヘッド・バキューム／ストレージ負荷・クエリプランナの負荷** に直結します。したがって、MariaDB／RaptorDB のいずれの環境においても、安易なインデックス追加より先に `active = true` の付与や不要な `orderBy` の削除など、クエリ側の改修を最優先で実施する原則は変わりません。

### 5.3 `ecc_queue` の512KB超過時における `sys_attachment` 自動退避と `syslog` の56日保持仕様

`ecc_queue` テーブルの `payload` フィールドに直接格納できるインライン文字列の上限は、標準設定（システムプロパティ `glide.ecc.max_payload_size` 等）で約512KB（512,000バイト）です。ペイロードがこのサイズを超過すると、プラットフォームは自動的に文字列を `payload` カラムから切り離し、`sys_attachment` テーブル上に `payload.txt` という名称の添付ファイルとして退避させます。スクリプトで `gr.payload` を直接パースしている場合、512KBを超えた時点で値が `<see_attachment/>` に変わりパースエラーとなるため、`GlideEncrypter` や標準のSensor API経由で取得する必要があります。また、添付退避されたとしても数MBを超える巨大レスポンスはMID Server側のJVMヒープ枯渇（OutOfMemoryError）を招くため、1回の通信は数MB以内に分割する設計が安全です。

あわせて、ログテーブルの保持期間（Table Rotation）の正確な仕様把握も重要です。`ecc_queue` の標準ローテーションが「1日×7シャード＝7日間」であるのに対し、`syslog` テーブルの標準ローテーションは「7日×8シャード＝56日間（約8週間）」に設定されています[^syslog-best-practices]。両者の保持期間の違いを混同せず、コンプライアンス要件に応じた外部ログ基盤へのエクスポート設計を行います。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、ログ制御、Slow Queries、およびECC Queueの動作を確認する手順は以下の通りです。

1. **Slow Queries集計テーブルの確認（`sys_query_pattern_list.do`）**
   - モジュール: `System Diagnostics > Slow Queries`
   - 確認内容: 正規化されたSQLパターン（`pattern`）、実行回数（`example_count`）、平均実行時間（`average_execution_time`）、および総実行時間（`total_execution_time`）を降順で確認します。

   ![PDI実機検証：Slow Queries一覧画面 (sys_query_pattern.list)](https://lh3.googleusercontent.com/d/17bFxRyU83QUgtfkDiapwxtTS-QG9qoPZ?v=2)
   *▲ 図6-1：PDI実機における `Slow Queries`（`sys_query_pattern.list`）画面。`Total execution time` の降順で、平均実行時間と実行回数の積が大きいクエリパターンを特定できます。*

2. **ノードローカルログとリアルタイムログの確認（`v_log_files_list.do` / `channel.do`）**
   - モジュール: `System Logs > Utilities > Node Log File Browser`（および `/channel.do?sysparm_channel=logtail`）
   - 確認内容: `localhost_log` ファイルの出力内容を確認し、マルチノード環境での調査時は `Download Logs from Near Nodes` 機能による他ノードログ取得手順を確認します。

   ![PDI実機検証：Node Log File Browser画面](https://lh3.googleusercontent.com/d/1US7IWl21mRsMiBk9hl2ZDXuao5RzgTWz?v=2)
   *▲ 図6-2：PDI実機における `Node Log File Browser` 画面。時間範囲・ログレベル・Thread Name を指定してノードローカルログを検索できます。*

   ![PDI実機検証：リアルタイムログストリーム (#logtail) 画面](https://lh3.googleusercontent.com/d/1X6isHwZKb7TIH-qQFNyKtlnwM5uUwB3g?v=2)
   *▲ 図6-3：PDI実機における `/channel.do?sysparm_channel=logtail`（`Channel: #logtail`）のリアルタイムログ出力画面。ワーカーやトランザクションの挙動を即時追跡できます。*

3. **ECC Queueのステータス遷移とペイロード構造の確認（`ecc_queue_list.do`）**
   - モジュール: `ECC > Queue`
   - 確認内容: `queue`（output / input）と `state`（ready / processing / processed / error）および `Payload` 欄の構造を確認します（※MID Server 連携等の実稼働環境で 512KB を超える場合は `Payload` が `<see_attachment/>` となり `payload.txt` が添付ファイルへ自動退避されます）。

   ![PDI実機検証：ECC Queueフォーム画面 (ecc_queue)](https://lh3.googleusercontent.com/d/1ywb1MsI8WnzLQ4t7ovTaOC5eR8NkzjA8?v=2)
   *▲ 図6-4：PDI実機における `ECC Queue` フォーム画面。`Queue`（`output`）、`State`（`processed`）、および `Payload` 欄の構造を確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 15で解説した観測可能性アーキテクチャの原則は以下の3点に集約されます。

- **動的プロパティによるログ出力統制**: 本番コードでの `gs.print()` 使用を禁止し、システムプロパティと `gs.debug()` を組み合わせた動的Verbosity制御によってI/O負荷を最小化します。
- **総実行時間に基づくSlow Queryの継続改善**: 64インデックス上限を念頭に置き、安易なインデックス追加ではなく「実行回数×平均時間」の大きいクエリの条件改修を優先します。
- **ECC Queueの滞留監視とペイロードサイズ制限**: `state = ready` の滞留アラートと512KB自動添付退避の仕様を踏まえ、MID Server連携の閉塞とメモリ枯渇を防止します。

:::note info
次回（Day 16 / 12月16日 朝7:00公開予定）は、変更影響の局所化とアップグレード耐性を両立する「Scoped Application境界とRCAカプセル化」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 14: 一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](https://qiita.com/mucho243/items/b91f0a4aa0cd969aa9bc) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 16: テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](https://qiita.com/mucho243/items/4f1cbfc3e9c5d49682bd) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day15.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day15.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^syslog-best-practices]: [ServiceNow Product Docs - Table Rotation and syslog Management](https://www.servicenow.com/docs/r/platform-administration/c_TableRotation.html)

[^log-verbosity]: [ServiceNow Product Docs - Technical Best Practices for Logs and Queues](https://www.servicenow.com/docs/r/platform-security/system-logs.html)

[^slow-query-docs]: [ServiceNow Product Docs - Resolving Slow Queries](https://www.servicenow.com/docs/r/platform-administration/platform-performance/t_UseASlowQueryLog.html)

[^ecc-queue-monitoring]: [ServiceNow Product Docs - Overview Graphs and Performance Metrics (ECC Queue)](https://www.servicenow.com/docs/r/impact/io-ecc-queue-perf-metrics.html)