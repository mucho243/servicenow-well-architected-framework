> ◀ [Day 07: 爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](https://qiita.com/mucho243/items/39be3d4ff3204ce09ede) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 09: おかしな重複CIを根絶する：IRE設計と属性優先度原則](https://qiita.com/mucho243/items/20db9fc39bc8c7ac25d7) ▶

---

## はじめに：データライフサイクル設計の結論

ServiceNowを中長期にわたり安定稼働させるための結論は、テーブルの新規設計と同時にデータの破棄・退避（データライフサイクル）を定義することです。システムログや監査履歴、業務トランザクションの性質に応じて、物理パーティショニングとアーカイブ機構を適切に使い分ける設計が不可欠となります。

この設計が求められる理由は、リレーショナルデータベースにおけるB-Treeインデックスの物理構造にあります。単一テーブルのレコード数が数千万から数億件に達すると、インデックスの階層が深くなり、検索（SELECT）だけでなく書き込み（INSERT/UPDATE）時のインデックス再計算コストが増大します。

データライフサイクルを考慮せずに運用を継続した場合、稼働から数年後に以下の技術的・運用的な問題が顕在化します。

- **監査履歴の肥大化による画面表示遅延**: 変更履歴テーブル（`sys_audit`）のレコード数が数億件に達し、フォーム上のアクティビティストリーム読み込みが遅延します。
- **メンテナンス時間の長時間化**: 外部連携ログ（`ecc_queue`）やシステムログ（`syslog`）が肥大化し、バックアップやアップグレード時のスキーマ変更時間が延長されます。
- **ステージング領域の放置によるストレージ圧迫**: Import Setテーブルの古いデータが削除されずに残留し、テーブルスキャン速度を低下させます。

本稿では、`sys_audit` テーブルの肥大化抑止策、標準パーティショニング機構であるTable RotationとTable Extensionの構造、Data ArchivingとTable Cleanerの設計基準、および実務上の注意点を解説します。

## 1. sys_auditの肥大化メカニズムと監査制御

ServiceNowのインスタンス内で最もレコード数が増加しやすいテーブルが、フィールド値の変更履歴を記録する `sys_audit` です[^sys-audit-docs]。

### 1.1 sys_auditのレコード増加構造

テーブルの辞書設定（`sys_dictionary`）で `Audit`（`audit = true`）を有効化すると、対象テーブルにおける全フィールドの更新が1フィールドにつき1レコードずつ `sys_audit` に追記（INSERT）されます。

例えば、1件のインシデントレコードで5つのフィールドが同時に更新された場合、`sys_audit` には5行の監査レコードが新規作成されます。1日に1万件のチケットが更新され、1チケットあたり平均4回のステータス変更が行われる環境では、年間で `10,000 × 5 × 4 × 365 = 7,300万レコード` が単一の `sys_audit` テーブルに蓄積される計算となります。

### 1.2 監査対象を適正化する3つの設計基準

監査ログの無制限な増加を防ぐには、初期構築段階で以下の3つの制御を適用します[^audit-attributes]。

- **高頻度更新フィールドの監査除外（`no_audit` 属性）**: バッチ処理や連携スクリプトで頻繁に更新されるカウンタ、処理フラグ、最終同期日時などのフィールドには、辞書属性（Dictionary Attribute）に `no_audit` キーを付与して監査対象から除外します。
- **監査対象テーブルの厳選**: 外部連携の中間テーブル、ステージングテーブル（Import Set）、および一時的な集計用カスタムテーブルでは、テーブル定義の `Audit` チェックボックスを無効のまま維持します。
- **`sys_history_set` との役割分担の把握**: フォーム下部のアクティビティストリームは、`sys_audit` を直接検索せず、キャッシュテーブルである `sys_history_set` および `sys_history_line` を参照します。不要な監査記録を減らすことは、履歴キャッシュ生成時のCPU負荷軽減にも直結します。

## 2. Table RotationとTable Extensionの物理パーティショニング

ServiceNowは、日々大量に生成されるログやイベントデータを効率的に管理するため、データベースレベルでの物理分割（パーティショニング）機能を提供しています[^table-rotation-docs]。

```text
+-----------------------------------------------------------------------------+
|                  Physical Architecture of Table Rotation                    |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [Logical Table] : sysevent (Event Queue)                                   |
|                                |                                            |
|                                v                                            |
|   +---------------------------------------------------------------------+   |
|   |              Circular Structure of 8 Physical Shards                |   |
|   |                                                                     |   |
|   |   [sysevent0000] --> Week 1 (Active Write Target)                   |   |
|   |   [sysevent0001] --> Week 2                                         |   |
|   |   [sysevent0002] --> Week 3                                         |   |
|   |   ...                                                               |   |
|   |   [sysevent0007] --> Week 8                                         |   |
|   |                                                                     |   |
|   |   * After 8 weeks, wraps to [sysevent0000] and executes TRUNCATE    |   |
|   |     (Fast space reclamation without issuing slow DELETE queries)    |   |
|   +---------------------------------------------------------------------+   |
+-----------------------------------------------------------------------------+
```

物理パーティショニングには「Table Rotation」と「Table Extension」の2つの方式が存在します。それぞれの動作原理と適用対象は以下の通りです。

| 方式 | 動作原理 | 主な適用対象テーブル | アーキテクチャ上の利点 |
| :--- | :--- | :--- | :--- |
| **Table Rotation** | 一定期間（例: 7日間）ごとに書き込み先のサブテーブルを切り替え、規定数（例: 8個）を一巡すると最古のサブテーブルを `TRUNCATE` して再利用します。 | `sysevent`, `syslog`, `ecc_queue` | 重い `DELETE` 文を発行せず、`TRUNCATE` で瞬時に物理領域を解放するため、データベース負荷が発生しません。 |
| **Table Extension** | 一定期間ごとに新しいサブテーブルを順次追加し、`TRUNCATE` を行わずにデータを期間別の物理テーブルへ分割保持し続けます。 | `syslog_transaction`, `sys_email`（※`sys_audit`はサポートによる個別構成） | 単一テーブルのインデックス肥大化を防ぎ、期間指定クエリの走査範囲を特定シャード内に局所化します。 |

標準状態（OOTB）において、`sys_audit` はTable Extensionの対象には含まれておらず、単一の物理テーブルとして稼働しています。なお、監査証跡を保持する `sys_audit` に対して上書き型のTable Rotationを適用すると過去の監査データが消去され、コンプライアンス違反およびHistory Set（`sys_history_line` 側はTable Rotation対象）の生成不全を引き起こすためアンチパターンとされています[^kb1639237][^kb2322582]。数億件規模の環境で `sys_audit` にTable Extensionを適用する場合は、ServiceNowサポート（Now Support）によるバックエンド構成作業が必要となります。

## 3. Data ArchivingとTable Cleanerによるデータ減量

業務トランザクションテーブル（`incident`、`change_request`、`sc_req_item` 等）は、監査や過去参照の要件があるため `TRUNCATE` で一括破棄することはできません。業務データの減量には、Data Archiving（データアーカイブ）とTable Cleaner（自動パージ）を組み合わせて設計します[^data-archiving-docs]。

### 3.1 Data Archiving（アーカイブ退避）の設計手順

参照頻度が低下した過去の業務レコードは、Archive Rules（`sys_archive`）を用いて本番テーブルからアーカイブ専用テーブルへ移動させます。

1. **アーカイブ条件の定義**: 「クローズ後2年以上が経過し、かつ関連するProblemやChangeがすべて完了しているインシデント」のように、日常業務で更新されない完了済みレコードを条件として定義します。
2. **アーカイブテーブル（`ar_` プレフィックス）への移動**: アーカイブバッチが実行されると、対象レコードは `ar_incident` 等の専用テーブルへコピーされ、元の `incident` テーブルから物理削除されます。
3. **関連レコードの連鎖退避（Archive Related Records）**: 親チケットに紐づく `task_sla` 等の関連レコードも、`sys_archive_related` の定義により `ar_task_sla` へ同時に退避させます。

### 3.2 Table Cleaner（`sys_auto_flush`）による一時データの自動削除

アーカイブ保管が不要な中間データやステージングテーブルには、Table Cleaner（`sys_auto_flush`）を設定して一定期間経過後に物理削除します。外部連携のImport Setテーブル（`u_imp_` 等）を作成した際は、処理完了から7日〜30日後に自動パージするルールをセットで登録することが標準規約となります。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

大容量テーブルのライフサイクル管理における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **フィールド監査制御** | 自動連携で毎分更新されるフラグや日時カラムには、辞書属性 `no_audit` を設定して履歴生成を抑止します[^audit-attributes]。 | すべてのカスタムテーブルと全カラムで無条件に `Audit` を有効化し、`sys_audit` を肥大化させます。 |
| **業務データの減量** | クローズ後一定期間が経過した `task` 系レコードは、Archive Rulesで `ar_` テーブルへ段階的に退避します[^data-archiving-docs]。 | 創業以来の全チケットを単一の本番テーブルに保持し続け、日常のリスト検索性能を劣化させます。 |
| **一時データの削除** | Import Setや一時ログテーブルには、テーブル作成時にTable Cleaner（`sys_auto_flush`）の削除定義を組み込みます。 | 削除用バッチスクリプト（`deleteMultiple()`）を独自実装し、大量のトランザクションログとロックを発生させます。 |
| **拡張テーブルの検索** | Table Extension適用テーブルを検索する際は、必ず `sys_created_on` の日時範囲を条件に含めて対象シャードを絞り込みます。 | 日時条件を指定せずに検索を実行し、すべての過去サブテーブルに対する全件走査（Cross-partition scan）を発生させます。 |

## 5. 実務上の注意点・現場のハマりどころ

実機運用やテーブル保守において、設計者が直面しやすい3つの仕様上の注意点を解説します。

### 5.1 辞書属性 `no_audit=false` でも監査が停止したままになるパーサー仕様

特定のカラムの監査を一時停止するために辞書属性へ `no_audit=true` を追加した後、再び監査を有効化しようとして `no_audit=false` に書き換えるケースがあります。しかし、ServiceNowの内部属性パーサーにおいて、`no_audit` はブール値（`true`/`false`）ではなく「属性文字列内に `no_audit` というキー名が存在するか否か」で判定されます。

その結果、`no_audit=false` と記述してもプラットフォーム側は「`no_audit` 属性が指定されている」と解釈し、監査記録は停止したままとなります。フィールドの監査を再開する際は、`false` を代入するのではなく、辞書属性（`attributes` カラム）から `no_audit` という文字列自体を完全に削除するか、`no_audit=` と空値を指定する必要があります[^audit-attributes]。

### 5.2 Table Rotation対象テーブルにおけるTable Cleanerの自動スキップ仕様

`sysevent` や `syslog` などのTable Rotation（またはTable Extension）が定義されているテーブルに対して、保持期間を短縮する目的でTable Cleaner（`sys_auto_flush`）の削除ルールを追加しても、削除処理は実行されません。

Table Cleanerのエンジンは、実行時に対象テーブルが `sys_table_rotation` に登録されているかをチェックしています。ローテーション機構とのロック競合やシャード不整合を防ぐため、ローテーション対象テーブルに対するTable Cleanerルールは内部的に自動スキップされる仕様です。なお、通常のテーブルに対するTable Cleanerは内部で `setWorkflow(false)` を伴って動作するため、削除時にBusiness Ruleが発火しない点も併せて把握しておく必要があります。

### 5.3 Archive Rulesにおけるシステムテーブルの連鎖退避ブロックと残留問題

Archive Rulesで `incident` などの親チケットを `ar_incident` へ退避させた際、関連するすべてのデータが本番テーブルから消えるわけではありません。ServiceNowのアーカイブエンジンは、プラットフォームの内部整合性を保護するため、特定のシステムテーブルに対するArchive Ruleの作成および連鎖退避（`sys_archive_related`）をシステムレベルで制限しています[^data-archiving-docs]。

| 関連データ種別 | 対象テーブル | 親レコードのアーカイブ時における物理挙動 |
| :--- | :--- | :--- |
| **SLA履歴等の業務関連レコード** | `task_sla` 等 | `sys_archive_related` の設定により、アーカイブテーブル（`ar_task_sla`）へ連鎖退避され、元テーブルから削除されます。 |
| **添付ファイル** | `sys_attachment` | アーカイブ専用テーブルへは移動しません。`sys_attachment` 内のレコードはそのまま維持され、参照先ポインタが `ar_` レコードへ付け替えられます。 |
| **監査証跡・削除履歴** | `sys_audit`, `sys_journal_field` | 連鎖アーカイブの対象外です。親チケットがアーカイブまたは削除された後も、監査レコードは本番の `sys_audit` テーブル内に残留し続けます。 |

したがって、親チケットのアーカイブだけでは `sys_audit` の物理容量は削減されません。そのため、そもそも不要な監査レコードを生成させない `no_audit` 設計が重要となります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）において、テーブルパーティショニングとデータライフサイクル定義を確認する手順は以下の通りです。

1. **Table Rotation / Extension 定義画面（`sys_table_rotation_list.do`）**
   - モジュール: `System Definition > Table Rotations`
   - 確認内容: `sysevent` や `ecc_queue` のレコードを開き、`Type`（Rotation / Extension）、`Duration`（7 days等）、`Rotations`（シャード数）の設定値と、関連リスト `Table Rotation Schedule` に生成されている物理サブテーブル（`sysevent0000` 〜 `0007`）の期間割り当てを確認します。

   ![PDI実機検証：Table Rotation Group画面 - ecc_queue (sys_table_rotation)](https://lh3.googleusercontent.com/d/1k6iQnvvtitneiTuz7b1IdOR14pijcLVn?v=2)
   *▲ 図6-1：PDI実機における `ecc_queue` のTable Rotation定義画面。`Type: Rotation`、`Rotations: 7`、`Duration: 1 Day` が設定されており、下部の `Table Rotation Schedule` 関連リストで各シャード（`ecc_queue0000` 〜 `0004` 等）の有効期間が管理されています。*

2. **Archive Rules 定義画面（`sys_archive_list.do`）**
   - モジュール: `System Archiving > Archive Rules`
   - 確認内容: 対象テーブルと抽出条件の設定フォーム、および下部関連リスト `Archive Related Records`（`sys_archive_related`）においてシステムテーブルが選択対象から除外されている仕様を確認します。

   ![PDI実機検証：Archive Ruleフォーム画面 (sys_archive)](https://lh3.googleusercontent.com/d/1-iv91fJNZYvf8R5vWHyb764R2AcDGtcn?v=2)
   *▲ 図6-2：PDI実機における `Archive Rule` 設定画面。アーカイブ対象テーブル、抽出条件（`Conditions`）、およびアーカイブ後の破棄ルール（`Destroy Rule` / `Archive Duration`）が定義されています。*

   ![PDI実機検証：Archive Rule関連リスト - Archive Related Records (sys_archive_related)](https://lh3.googleusercontent.com/d/1j_qvUMS1xmCw1x4ip8o_CXyoRESffHFh?v=2)
   *▲ 図6-3：`Archive Rule` フォーム下部の `Archive Related Records` および `Archive Run` 関連リスト。関連レコードの連鎖退避定義と過去のアーカイブ実行履歴を確認できます。*

3. **辞書属性の監査設定とTable Cleaner画面（`sys_dictionary_list.do` / `sys_auto_flush_list.do`）**
   - モジュール: `System Definition > Dictionary`、およびナビゲーター直接入力 `sys_auto_flush.list`
   - 確認内容: 辞書レコードの `Attributes` 欄における `no_audit` 指定方法と、Table Cleanerにおける `Age in seconds`（保持秒数）および `Cascade delete` の設定構成を確認します。

   ![PDI実機検証：Dictionary Entry画面 - no_audit属性 (sys_dictionary)](https://lh3.googleusercontent.com/d/1MP5bcf4mc9S0q2hjWOew4c7Ij75XAFac?v=2)
   *▲ 図6-4：PDI実機における `Dictionary Entry` 設定画面（`alm_asset.sys_class_name`）。`Attributes` 欄に `no_audit=true` が設定されており、高頻度または不要なフィールド変更が `sys_audit` へ記録されないよう制御されています。*

   ![PDI実機検証：Table Cleaner (Auto Flush) 画面 (sys_auto_flush)](https://lh3.googleusercontent.com/d/12Dt3tCLciym1U7RwH88GUrdYFWnbkId2?v=2)
   *▲ 図6-5：PDI実機における Table Cleaner（`sys_auto_flush`）設定画面（`sys_flow_context`）。`Matchfield`（`sys_updated_on`）、`Age in seconds`（`172,800` 秒＝2日）、`Cascade delete`、および削除対象を絞り込む `Conditions` が定義されています。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 08で解説した大容量テーブル対策とデータライフサイクルの設計原則は以下の3点に集約されます。

- **初期設計でのライフサイクル定義**: テーブルを作成する際は、データの増加速度を試算し、ArchivingまたはTable Cleanerによる退避・削除ルールを初期リリース時に組み込みます。
- **データ特性に応じたパーティショニングの選択**: 一定期間後に破棄可能なシステムログにはTable Rotationを適用し、長期保持が必要なトランザクションにはData ArchivingとTable Extensionを組み合わせます。
- **`sys_audit` への不要な書き込み抑止**: 自動更新フィールドへの辞書属性 `no_audit` の付与（再有効化時は属性キー自体を削除）と、ステージングテーブルでの監査無効化により、変更履歴テーブルの肥大化を構造的に防ぎます。

:::note info
次回（Day 09 / 12月9日 朝7:00公開予定）は、マルチソース環境におけるCMDBの重複登録を防止する「IRE（Identification and Reconciliation Engine）設計と属性優先度原則」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 07: 爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](https://qiita.com/mucho243/items/39be3d4ff3204ce09ede) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 09: おかしな重複CIを根絶する：IRE設計と属性優先度原則](https://qiita.com/mucho243/items/20db9fc39bc8c7ac25d7) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day08.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day08.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^sys-audit-docs]: [ServiceNow Product Docs - Understanding the sys_audit Table](https://www.servicenow.com/docs/r/platform-security/c_UnderstandingTheSysAuditTable.html)

[^audit-attributes]: [ServiceNow Product Docs - Dictionary Attributes (no_audit)](https://www.servicenow.com/docs/r/platform-administration/table-administration-and-data-management/c_DictionaryAttributes.html)

[^table-rotation-docs]: [ServiceNow Product Docs - Table Rotation and Table Extension](https://www.servicenow.com/docs/r/platform-administration/c_TableRotation.html)

[^data-archiving-docs]: [ServiceNow Product Docs - Data Management and Archiving](https://www.servicenow.com/docs/r/platform-administration/c_DataManagement.html)

[^kb1639237]: [ServiceNow Support - Table Rotation, Table Extension and Table Cleaner Best Practices (KB1639237)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB1639237)

[^kb2322582]: [ServiceNow Support - sys_audit table and sys_history_line table management (KB2322582)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB2322582)