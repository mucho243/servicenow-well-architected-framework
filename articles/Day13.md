> ◀ [Day 12: ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](https://qiita.com/mucho243/items/e4a4a2cd16aa6ecfe05f) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 14: 一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](https://qiita.com/mucho243/items/b91f0a4aa0cd969aa9bc) ▶

---

## はじめに：イベント駆動アーキテクチャ設計の結論

ServiceNowにおけるイベント駆動アーキテクチャの結論は、大量発生するバッチ系イベントや外部連携イベントをデフォルトキューへ直接流さず、`gs.eventQueue()` の第5引数と専用イベントプロセッサジョブ（`sys_trigger` 側の `Events Process` 複製）を用いて業務重要度別の専用カスタムキューへ分離することです[^event-processing-docs]。

この分離設計が不可欠な理由は、イベントテーブル（`sysevent`）を監視する標準のEvent Processorが単一の共有スケジューラスレッドとして動作する構造にあります。キュー名を指定せずに発行されたすべてのイベントは単一のデフォルトキューに格納され、先着順（FIFO）で順次処理されます。

キューの分離やペイロードサイズの制御を行わずに運用を拡大した場合、現場では以下の技術的・運用的な問題が発生します。

- **重要アラート通知の数時間におよぶ遅延**: 夜間バッチや定期スキャンが数万件のイベントをデフォルトキューへ一斉投入した結果、後続のP1インシデント発生通知メールやエスカレーション処理が長時間待機状態となります[^kb0748609]。
- **巨大パラメータによるJVMメモリとDBへの負荷**: イベントパラメータ（`parm1`, `parm2`）に長大なJSON文字列を格納し、データベースのストレージ肥大化とデシリアライズ時のガベージコレクション（GC）負荷を引き起こします。
- **イベントハンドラー内の同期処理によるワーカー枯渇**: イベントを受け取るScript Action（`sysevent_script_action`）内で重い外部通信を実行し、イベント処理スレッド全体を停滞させます。

本稿では、イベント処理パイプラインの2階層スケジューラ構造、`sysevent` のステータス遷移、カスタムキューとProcessing Frameworkの設計基準、および実務上の注意点を解説します。

## 1. イベント処理パイプラインとスケジューラ協調構造

ServiceNowにおけるイベント駆動処理は、イベントキューテーブル（`sysevent`）と、それをポーリングして処理を実行するバックグラウンドスケジューラ層（Event DelegatorおよびEvent Processor）で構成されます[^events-overview][^event-processing-docs]。

```text
+-----------------------------------------------------------------------------+
|                  ServiceNow Event Processing Pipeline                       |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [1. Producer] Business Rule / Script Include / Flow                        |
|       |  gs.eventQueue('event.name', current, parm1, parm2, 'queue')        |
|       v                                                                     |
|  [2. Event Queue] sysevent Table (Table Rotation: 7 Days x 8 Shards)        |
|       |  State: ready (Queued)                                              |
|       v                                                                     |
|  [3. Scheduler Layer] Event Delegator --> Node Event Processors             |
|       |  State: processing (In Progress)                                    |
|       v                                                                     |
|  [4. Handler Execution] Email Notification / Script Action / Flow Trigger   |
|          State: processed (Completed) or error (Failed)                     |
+-----------------------------------------------------------------------------+
```

### 1.1 パイプラインの4つの構成ステージ

各ステージのコンポーネントと物理動作は以下の通りです。

| パイプラインステージ | コンポーネント | 役割および物理動作 |
| :--- | :--- | :--- |
| **1. イベント発生源** | Business Rule / Script | `gs.eventQueue()` または `gs.eventQueueScheduled()` を呼び出し、非同期イベントレコードを登録します。 |
| **2. イベントキュー** | `sysevent` テーブル | Table Rotationが標準適用された高スループットなキューテーブルとして、未処理・処理済みイベントを保持します。 |
| **3. スケジューラ協調** | Event Delegator / Processor | Delegatorが未処理イベントをフェッチし、クラスタ内の各アプリケーションノードのEvent Processorスレッドへ割り当てます。 |
| **4. ハンドラー実行** | Notification / Script Action | イベント名を購読しているメール通知（`sysevent_email_action`）やScript Action（`sysevent_script_action`）を実行します。 |

### 1.2 `sysevent` レコードのステータス遷移モデル

`sysevent` テーブルに挿入されたレコードは、処理の進行に伴って `state` カラムの値を以下の通りに遷移させます[^event-processing-docs]。

| ステータス値 (`state`) | 状態の意味とプラットフォームの内部動作 |
| :--- | :--- |
| `ready` | レコード挿入直後の初期状態です。Event Delegatorまたは専用キュープロセッサによるピックアップを待機しています。 |
| `processing` | Event Processorが対象レコードをクレーム（ロック）し、割り当てられたノードのワーカースレッド上でハンドラーを実行中です。 |
| `processed` | 紐づくScript Actionやメール通知生成など、すべてのハンドラー処理が正常に完了した確定状態です。 |
| `error` | ハンドラースクリプト内の未処理例外やリソースタイムアウトにより、イベント処理が異常終了した状態です。 |
| `transferred` | Table Rotationのシャード切り替え時点で未処理（`ready`）だったレコードが新シャードへコピーされ、旧シャード側で処理対象外としてマークされた状態です。 |

### 1.3 Event DelegatorとEvent Processorの2階層モデル

マルチノード構成のインスタンスにおいて、標準イベントは単一ノードだけで処理されるわけではなく、「Event Delegator（委任者）」と「Event Processor（処理者）」の2階層モデルで分散処理されます。

- **Event Delegatorの役割**: クラスタ内の1つのノード上で定期実行され、`sysevent` テーブルから `state = ready` のレコードをバッチ単位で取得します。取得したイベントに対し、稼働中の各アプリケーションノード（`claimed_by`）を均等に割り振ります。
- **Event Processorの役割と制約**: 各ノード上のスケジューラワーカーが、自ノードに割り振られたイベントを並行して消費します。ただし、ノードあたりの処理スレッド数には上限があるため、単一キューに大量のイベントが流入すると全ノードのデフォルトプロセッサが飽和し、後続イベントの滞留が発生します。

## 2. カスタムキュー分離と専用イベントプロセッサ設計（`sys_trigger`）

大量イベントによるデフォルトキューの閉塞を防ぐための標準設計が、ワークロード別の「カスタムキュー分離（Queue Partitioning）」です[^custom-queues-guide][^event-processing-docs]。

### 2.1 `gs.eventQueue()` の第5引数によるキュー指定

`gs.eventQueue()` メソッドの第5引数にキュー名（文字列）を指定すると、`sysevent` レコードの `queue` カラムにその名称が記録されます。第5引数を省略（または `null` / 空文字を指定）した場合はすべてデフォルトキューへ流入するため、バッチ処理や外部連携のイベントでは明示的に専用キュー名を指定します[^custom-queues-guide]。

```javascript
// BAD: 第5引数を省略しているため、大量のサーベイ通知がデフォルトキューへ流入する
gs.eventQueue('custom.survey.send', current, recipientId, surveyId);

// GOOD: 第5引数にカスタムキュー名 'batch_notifications' を指定し、デフォルトキューから隔離する
gs.eventQueue('custom.survey.send', current, recipientId, surveyId, 'batch_notifications');
```

### 2.2 `Queue Registration` と `sys_trigger`（Events Process ジョブ）による専用プロセッサの実装

カスタムキュー名を指定して `sysevent` レコードを生成しただけでは、そのキューを消費するワーカーが存在しないためイベントは `state = ready` のまま滞留します。カスタムキューを処理するには、`System Policy > Events > Queue Registration` でキュー定義（`Automatic Job Scheduling`）を構成するか、`System Scheduler > Scheduled Jobs > Scheduled Jobs`（`sys_trigger.list`）にて OOTB の `Events Process` ジョブを複製（Insert and Stay）し、専用キューをポーリングするスケジュールジョブを登録する必要があります[^custom-queues-guide]。

```javascript
// sys_trigger (Events Process のコピー) の Script 欄に記述する処理
GlideEventManager('batch_notifications').process();
```

また、最新リリースで提供されている `System Policy > Events > Queue Registration` を用いると、スクリプトを手書きすることなく、`Automatic Job Scheduling` によってイベント処理順序（`Parallel` / `Sequential`）、ノードスケーリング（`Scale with node`）、およびポーリング間隔（`Poll interval`）を宣言的に設定し、対応するスケジュールジョブを自動構成できます。

| 設計要素 | デフォルトキュー（`queue` 空欄） | カスタムキュー（`Queue Registration` / 専用 `sys_trigger`） |
| :--- | :--- | :--- |
| **対象ジョブ** | OOTB の `Events Process` ジョブが処理します。 | `Queue Registration` で自動構成されたジョブ、または複製した専用ジョブ（例：`Events Process - batch_notifications`）が処理します。 |
| **実行スクリプト** | `GlideEventManager().process();` | `GlideEventManager('batch_notifications').process();` |
| **リソース隔離** | すべての標準イベント・通知とワーカー枠を共有します。 | 専用ワーカーとして独立動作し、デフォルトキューの通知遅延を防ぎます。 |
| **ノード負荷分散** | Event Delegator が各ノードへイベントを割り振ります。 | `Scale with node`（または `System ID` 指定）と実行間隔（`Poll interval`）を業務特性に合わせて調整可能です。 |

## 3. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

イベント駆動アーキテクチャにおける推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **キューの分離設計** | 大量バッチ、統合ログ、優先度の低い通知は `gs.eventQueue()` 第5引数と専用の `sys_trigger`（`Events Process`）ジョブで専用カスタムキューへ分離します[^custom-queues-guide]。 | すべてのイベントで `gs.eventQueue()` の第5引数を省略し、単一のデフォルトキューに混在させます。 |
| **イベント登録の統制** | すべてのカスタムイベントを `Registry`（`sysevent_register`）へ登録し、発生元と用途を文書化します[^events-overview]。 | `Registry` に未登録のイベント名をスクリプトから直接発行し、影響調査を困難にします。 |
| **パラメータの渡し方** | `parm1` / `parm2` には `sys_id` や短い識別子のみを渡し、詳細データはハンドラー側でDBから取得します。 | 数千文字におよぶJSONペイロードやHTML全文を `parm1` に直接格納し、DBとJVMヒープを圧迫します。 |
| **ハンドラーの処理実装** | Script Action内では短時間で完了する処理のみを実行し、外部通信はIntegrationHubや非同期ジョブへ委譲します。 | Script Action内でタイムアウト設定のない同期REST API呼び出しや全件走査クエリを実行します。 |

## 4. 実務上の注意点・現場のハマりどころ

実機運用やイベント遅延のトラブルシューティングにおいて、設計者が直面しやすい3つの仕様上の注意点を解説します。

### 4.1 `gs.eventQueue()` 第5引数省略によるデフォルトキュー流入とDiscoveryイベント滞留事例（KB0748609）

イベントキューの閉塞は、カスタムスクリプトだけでなく、標準プラグインやITOM機能の稼働によっても発生します。サポートナレッジ（KB0748609）で報告されている代表的な事例が、ITOM Discoveryの実行に伴う `discovery.device.complete` 等の大量イベントによるデフォルトキュー滞留です[^kb0748609]。

大規模なネットワークスキャンやクラウドディスカバリが実行されると、短時間に数万〜数十万件のデバイス検出イベントが生成されます。これらがデフォルトキュー（または同一プロセッサ枠）で処理される構成になっている場合、イベントプロセッサがその消化に追われ、同じ時間帯に発生したインシデントのメール通知やSLA breach通知が数時間にわたり `state = ready` のまま滞留します。

運用環境では、`System Diagnostics > System Events Dashboard` または `sysevent` のキュー別集計を定期監視し、特定のイベント名がデフォルトキューの上位を占めている場合は、該当機能を専用キューへ切り出すチューニングが必要です[^custom-queues-guide]。

### 4.2 イベントパラメータ（`parm1`, `parm2`）の4,000文字制限と軽量シグナリング原則

`gs.eventQueue(name, instance, parm1, parm2, queue)` で渡すことができる2つの文字列パラメータ（`parm1` および `parm2`）は、辞書定義上の最大長が4,000文字に制限されています。開発現場では、後続のScript ActionでのDB再検索を省く目的で、`JSON.stringify()` でシリアライズした巨大なオブジェクトを `parm1` に詰め込む実装が見受けられます。

この実装には2つの重大な問題があります。

1. **文字数上限によるデータ欠損（Truncation）**: ペイロードが4,000文字を超えた場合、末尾の文字列が切り捨てられて不正なJSONとなり、受け取り側の `JSON.parse()` で構文エラー（`SyntaxError`）が発生してイベント処理が失敗します。
2. **シャード肥大化とGC負荷**: 1件あたり数キロバイトの文字列が1日数十万件 `sysevent` に書き込まれると、Table Rotationのサブテーブルが急速に肥大化します。さらに、Event Delegatorがバッチフェッチするたびに大きな文字列オブジェクトがJVMヒープ上に生成され、ガベージコレクション（GC）の負荷を高めます。

イベント駆動設計では、パラメータには対象レコードの `sys_id` や変更種別コードといった最小限の識別子のみを渡し、必要なフィールド値はハンドラー（Script Action）側でレコードを再取得する「軽量シグナリング原則」を守る必要があります。

### 4.3 Table Rotationシャード切り替え時の `transferred` ステータス遷移と滞留時の影響

Day 08で解説した通り、`sysevent` テーブルには標準でTable Rotation（通常は1シャードあたり1日〜7日間、計7〜8シャード構成）が適用されています。ここで理解しておくべき仕様が、書き込み先サブテーブル（例：`sysevent0001` から `sysevent0002`）が切り替わる瞬間に、まだ処理が終わっていない `state = ready` のイベントがどのように扱われるかという点です[^event-processing-docs]。

シャードの切り替え時刻を迎えた際、旧シャード内に未処理（`ready`）のイベントが残っていると、プラットフォームはイベントのロストを防ぐため、それらの未処理レコードを新しいシャードへコピー（再INSERT）し、旧シャード側のレコードのステータスを `transferred` に変更します。

平常時であれば未処理イベントは数件〜数十件であるため切り替えは瞬時に完了します。しかし、キュー閉塞によって旧シャードに数十万件の `ready` イベントが滞留している状態でローテーション時刻を迎えると、数十万件のレコードを新シャードへコピーして旧シャードを更新する大量のI/O処理が発生し、さらなる処理遅延を招きます。キューの滞留（Backlog）を放置しないことは、Table Rotationの健全な切り替えを維持する上でも不可欠です。

## 5. PDI実機検証のポイント

個人開発環境（PDI）において、イベント処理パイプラインとカスタムキュー定義を確認する手順は以下の通りです。

1. **Event Logによるキュー状態と処理時間の確認（`sysevent_list.do`）**
   - モジュール: `System Logs > Events`
   - 確認内容: `Name`、`Queue`（空欄がデフォルトキュー）、`State`（`ready` / `processing` / `processed` / `error` / `transferred`）、`Claimed by`（処理ノード名）、および `Processing duration`（ミリ秒）のカラム値を確認します。

   ![PDI実機検証：Event Log画面 (sysevent_list.do)](https://lh3.googleusercontent.com/d/1ofwWRjRxMZrNqEfqxAjvE2Lc_c-q2-0a?v=2)
   *▲ 図5-1：PDI実機における `Events`（`sysevent_list.do`）画面。カスタムキュー `custom_integration_work` で処理されたイベントの `State`（`processed`）、`Processing duration`（5ms）、`Derived priority`（100）を確認できます（※ノード識別子はセキュリティ保護のためマスキング済み）。*

2. **カスタムキュー登録・プロセッサ設定の確認（Queue Registration / `sys_trigger`）**
   - モジュール: `System Policy > Events > Queue Registration`（および `System Scheduler > Scheduled Jobs > Scheduled Jobs`）
   - 確認内容: カスタムキュー `custom_integration_work` の `Automatic Job Scheduling`、`Event Processing Order`（`Parallel` / `Sequential`）、`Scale with node`、`Poll interval`、および `Queue Details` の稼働ジョブ状態を確認します。

   ![PDI実機検証：Queue Registration画面 (custom_integration_work)](https://lh3.googleusercontent.com/d/1zSLJAwTvi6ZiqVIFzJXXqVski6qd6z6R?v=2)
   *▲ 図5-2：PDI実機における `Queue Registration`（`custom_integration_work`）画面。`Event Processing Order: Parallel` や `Job configuration type: Scale with node`、`Poll interval: 30s`、および `Queue Details`（`Active`）を確認できます。*

3. **RegistryとScript Actionsの紐付け確認（`sysevent_register_list.do` / `sysevent_script_action_list.do`）**
   - モジュール: `System Policy > Events > Registry` および `Script Actions`
   - 確認内容: イベント定義レコード（`Queue` 欄の指定値・`Recent Event Stats`）と、そのイベント名をトリガーとして非同期実行される `Script Action` のコード構成を確認します。

   ![PDI実機検証：Event Registration画面 (x_demo.integration.sync)](https://lh3.googleusercontent.com/d/1p7X3U4qUx4B0-cWUlD8v0TozWNEoRpa5?v=2)
   *▲ 図5-3：PDI実機における `Event Registration`（`x_demo.integration.sync`）画面。`Queue: custom_integration_work` の指定と、下部の `Recent Event Stats`（`Logged events: 1` / `Processed events: 1` / `Error events: 0`）を確認できます。*

   ![PDI実機検証：Script Action画面 (Custom Integration Sync Handler)](https://lh3.googleusercontent.com/d/1QmzEwAmIpaFg8zoOTuEnPm5ErrEqZMoF?v=2)
   *▲ 図5-4：PDI実機における `Script Action`（`Custom Integration Sync Handler`）の定義画面。`Event name` に紐づいて非同期実行されるハンドラースクリプトの構成を確認できます。*

## 6. まとめ：アーキテクチャ設計の3原則

Day 13で解説したイベント駆動アーキテクチャとキュー制御の設計原則は以下の3点に集約されます。

- **ワークロード別のカスタムキュー分離**: 大量発生するバッチ通知や外部連携イベントには `gs.eventQueue()` の第5引数で専用キュー名を指定し、P1アラート等が流れるデフォルトキューの閉塞を防ぎます。
- **専用 `sys_trigger` ジョブによるワーカー分離**: `System Scheduler > Scheduled Jobs > Scheduled Jobs`（`sys_trigger`）上で `Events Process` ジョブを複製し、`GlideEventManager('queue_name').process()` で専用プロセッサを稼働させます。
- **軽量シグナリング原則の徹底**: パラメータ（`parm1`, `parm2`）の4,000文字上限超過とJVMヒープ圧迫を防ぐため、引数には最小限の識別子のみを渡し、ハンドラー内の処理も軽量に保ちます。

:::note info
次回（Day 14 / 12月14日 朝7:00公開予定）は、ロール設計やテーブル拡張が契約コストに直結する仕組みを紐解く「ライセンス＆サブスクリプション最適化：Fulfiller棚卸しとトランザクション原価管理」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 12: ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](https://qiita.com/mucho243/items/e4a4a2cd16aa6ecfe05f) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 14: 一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](https://qiita.com/mucho243/items/b91f0a4aa0cd969aa9bc) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day13.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day13.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^events-overview]: [ServiceNow Product Docs - Events Overview](https://www.servicenow.com/docs/r/platform-administration/system-events/events.html)

[^event-processing-docs]: [ServiceNow Product Docs - Monitoring Event Processing](https://www.servicenow.com/docs/r/it-operations-management/event-management/monitor-event-processing-metrics.html)

[^custom-queues-guide]: [ServiceNow Product Docs - Move an Event to Another Queue](https://www.servicenow.com/docs/r/platform-administration/system-events/move_event.html)

[^kb0748609]: [ServiceNow Support - Sysevent Processing and Queue Backlog Resolution (KB0748609)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB0748609)