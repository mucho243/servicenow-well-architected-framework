> ◀ [Day 08: ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](https://qiita.com/mucho243/items/0d28c1f095f13dc9323a) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 10: つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](https://qiita.com/mucho243/items/18cc90f0f32ba5d42109) ▶

---

## はじめに：CMDBデータ整合性設計の結論

構成管理データベース（CMDB）のデータ品質を維持するための結論は、CMDBに対するすべてのデータ書き込みをIRE（Identification and Reconciliation Engine）経由に統一することです。直接のレコード挿入を禁止し、識別ルールと調停ルールの2段階パイプラインを適用する設計が基本原則となります[^ire-overview]。

この統制が不可欠な理由は、エンタープライズ環境のCMDBが単一のデータソースではなく、複数の異なるシステムから同時にデータを取り込むマルチソース構造であるためです。ITOM Discovery、Service Graph Connectors（SCCM、Intune、AWS、Azure）、外部連携API、および手動インポートが並行して稼働します。

IREを介さずに各データソースが独自の基準でCI（構成アイテム）を登録・更新した場合、現場では以下の技術的・運用的な問題が発生します。

- **同一機器の重複CI生成と履歴の分散**: 同一のサーバーや端末が異なる名称や識別子で複数登録され、インシデントや変更要求の履歴が別々のCIに分散します。
- **データソース間の相互上書き（フリッピング）**: 自動検出された正確なOSバージョンやスペック情報が、日次の台帳インポート処理によって古い値へ書き戻されます。
- **ライセンス集計と影響分析の精度低下**: 重複CIによりIT資産管理（ITAM）でのカウント過多や、イベント管理・AI分析における誤判定が発生します。

本稿では、IREの2段階パイプライン構造、Identification Rules（識別ルール）の階層設計、Reconciliation Rules（調停ルール）の優先度制御、および実務上の注意点を解説します。

## 1. IREの基本動作メカニズム：2段階の調停パイプライン

IREは、CMDBへの書き込みペイロードを受け取ると、同一トランザクション内で「Identification（識別）」と「Reconciliation（調停）」の2つのフェーズを順次実行します[^ire-overview]。

```text
+-----------------------------------------------------------------------------+
|            IRE (Identification and Reconciliation Engine)                   |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [Input Payload] (Discovery / Service Graph Connector / REST API)           |
|         |                                                                   |
|         v                                                                   |
|  +-----------------------------------------------------------------------+  |
|  | Phase 1: Identification                                               |  |
|  |  - Evaluate CI Class Identification Rules by Priority (100 -> 200)    |  |
|  |  - Match Found     --> Classify as UPDATE (Existing CI)               |  |
|  |  - No Match Found  --> Classify as INSERT (New CI)                    |  |
|  +-----------------------------------------------------------------------+  |
|         |                                                                   |
|         v                                                                   |
|  +-----------------------------------------------------------------------+  |
|  | Phase 2: Reconciliation                                               |  |
|  |  - Evaluate DiscoverySource attribute write precedence                |  |
|  |  - Block lower-priority sources from overwriting higher-priority data |  |
|  +-----------------------------------------------------------------------+  |
+-----------------------------------------------------------------------------+
```

### 1.1 第1段階：Identification（識別フェーズ）

入力されたペイロードが「既存のどのCIと同一であるか」を特定するフェーズです。対象CIクラスに定義されたIdentification Rules（識別ルール）を、Priority（優先度）の数値が小さい順（昇順）に走査します[^ci-class-manager]。

いずれかの識別ルールで一意の既存CIが特定された場合は「更新（UPDATE）」と判定されます。すべてのルールを評価しても一致するレコードが存在しない場合に限り、「新規作成（INSERT）」と判定され、同時にデータソース追跡テーブル（`sys_object_source`）へ外部キー情報が記録されます。

### 1.2 第2段階：Reconciliation（調停フェーズ）

特定されたCIに対して、「どのデータソースがどの属性（カラム）を更新する権限を持つか」を制御するフェーズです[^ire-overview]。

Reconciliation Rules（調停ルール）においても、Priorityの数値が小さいほど高い優先度（例：Priority `100` は Priority `200` より上位）を持ちます。上位のデータソース（例：ServiceNow Discovery）によって一度更新された属性は、下位のデータソース（例：手動インポートや固定資産台帳）から更新要求が来ても自動的にマスク（除外）され、値の先祖返りが防止されます。

## 2. Identification Rulesの階層継承と識別子設計

Identification Rulesは、CI Class Manager（`ci_class_manager.do`）を通じてクラス階層（`cmdb_ci_hardware` から `cmdb_ci_computer`、`cmdb_ci_server` への拡張構造）に沿って定義され、親クラスのルールが子クラスへ継承されます[^ci-class-manager]。

### 2.1 識別子（Identifier Entry）の設計基準

標準クラス（`cmdb_ci_hardware` 等）の識別ルールを設計・確認する際は、以下の優先順序を基準とします。

1. **不変の物理識別子を最優先（Priority 100）に配置**: シリアル番号（`serial_number`）やシステムUUIDなど、OSの再インストールやネットワーク変更の影響を受けない物理属性を第1優先のCriterion（識別条件）に設定します。
2. **Lookup Rulesによる1対多属性の照合**: 1台のサーバーが複数のシリアル番号や複数のネットワークアダプタ（MACアドレス）を持つ構成に対応するため、本体テーブルだけでなく関連テーブル（`cmdb_serial_number` 等）を検索するLookup Ruleを活用します。
3. **論理名（`name`）の配置順位の最適化**: ホスト名（`name`）は機器のリプレースや仮想マシンの再構築で再利用されるケースがあるため、物理属性（シリアル番号・MACアドレス）の後ろの優先度に配置します。
4. **Independent CIとDependent CIの区別**: サーバー単体で識別可能なIndependent CI（独立CI）に対し、ネットワークカードやミドルウェアのように「親CIとのリレーション（Hosting / Containment）と自身の識別子の組み合わせ」で初めて一意となる機器は、Dependent CI（従属CI）として定義します[^ire-overview]。

## 3. データ取り込みインターフェースの選定基準

CMDBへデータを投入する際は、利用する統合機能に応じて適切なIRE呼び出し方式を選定する必要があります[^service-graph-connectors]。

| 取り込み方式 | 使用するAPI / 機能 | アーキテクチャ評価と適用場面 |
| :--- | :--- | :--- |
| **Service Graph Connector** | IntegrationHub ETL / IRE内蔵 | 最優先推奨: ServiceNow認定の事前定義コネクタです。変換ロジックとIRE連携が標準で組み込まれており、CSDM準拠のクラス構造へ安全に格納できます[^service-graph-connectors]。 |
| **IRE直接API呼び出し** | `sn_cmdb.IdentificationEngine.createOrUpdateCIEnhanced()` | 標準推奨: カスタムScripted REST APIや独自連携スクリプトからJSONペイロードを渡し、CIとリレーションを一括で識別・調停します[^ire-overview]。 |
| **Transform Map + IRE** | `CMDBTransformUtil.identifyAndReconcileEnhanced()` | 条件付き採用: 既存のImport Set / Transform Map資産を活かしつつ、`onBefore` スクリプトからIREを呼び出す方式です。単一クラスの取り込みに適しています。 |
| **直接Transform Map** | 標準Coalesce / `GlideRecord.insert()` | 非推奨（回避対象）: IREの識別・調停パイプラインと `sys_object_source` の記録をバイパスするため、CMDBクラスへの適用は避ける必要があります。 |

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

CMDBの識別・調停設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **CMDBへの書き込み経路** | すべてのCI登録・更新をService Graph ConnectorまたはIRE API経由に統一します[^ire-overview]。 | Transform MapのCoalesce機能や `GlideRecord.insert()` で `cmdb_ci` 系テーブルへ直接書き込みます。 |
| **識別ルールの拡張** | 親クラス（`cmdb_ci_hardware`）の標準OOTB識別ルールを維持し、クラウド固有クラスのみ個別にルールを定義します[^ci-class-manager]。 | 親クラスの標準識別ルールを削除し、`name` 属性単体の一致のみで全クラスを識別させます。 |
| **データ陳腐化の対策** | Data Refresh Rules（Stale Rules）を併用し、上位ソースの更新が一定期間途絶えた場合は下位ソースの更新を許可します。 | 調停ルールのみを設定し、廃止された上位ツールがロックした属性をどのソースからも更新不能にします。 |
| **投入前の事前検証** | 本番取り込みの前に `Identification Simulation` を実行し、既存CIとの一致判定と更新対象属性を検証します。 | 識別・調停の挙動を検証せずに数万件のインポートジョブを直接実行し、重複CIを大量生成します。 |

## 5. 実務上の注意点・現場のハマりどころ

実機でのCMDB構築やマルチソース統合において、設計者が直面しやすい3つの仕様上の注意点を解説します。

### 5.1 Reconciliation Rulesにおける「特定属性指定」が「全属性指定」を上書きする仕様（KB3037828）

Reconciliation Rules（調停ルール）を設計する際、「Priorityの数値が小さいデータソースが常に勝つ」と認識していると、意図しない属性上書きが発生します。IREの調停アルゴリズムには、「特定の属性を明示指定したルールは、Priorityの数値に関係なく、全属性を対象としたルール（`Applies to all attributes = true`）よりも優先して評価される」という仕様が存在します[^reconciliation-kb]。

例えば、以下のような2つの調停ルールが設定されているケースを検証します。

- **ルールA（上位の想定）**: データソース `ServiceNow`（Discovery）、Priority `100`、`Applies to all attributes = true`（全属性を許可）
- **ルールB（下位の想定）**: データソース `Altiris`（外部資産台帳）、Priority `200`、`Attributes = ram, cpu_count`（特定属性のみを指定）

この状態で両方のデータソースから更新が行われると、`ram` と `cpu_count` に関しては、Priorityが `200` で劣後しているはずのルールB（特定属性指定）がルールA（全属性指定）をオーバーライドします。結果として、Discoveryからの最新スペック更新がマスク（除外）され、外部台帳の値で固定されてしまいます。

この事象を防ぐには、最優先のデータソースであっても `Applies to all attributes = true` だけに依存せず、競合が発生しやすい主要属性（`name`、`ip_address`、`ram`、`os_version` 等）については明示的に属性を選択した個別ルールを作成する必要があります[^reconciliation-kb]。

### 5.2 VMwareクローンやクラウドVMにおけるMAC・シリアル重複と `object_id` の活用

オンプレミス物理サーバー向けに設計された識別ルール（`serial_number` や `mac_address` による識別）をそのままクラウド環境や仮想化基盤に適用すると、別々の仮想マシンが同一のCIとして誤統合（Over-grouping）される事象が発生します。

VMware環境でテンプレートからクローン作成された仮想マシンや、AWS/Azure上でオートスケールにより複製されたインスタンスでは、OSイメージ内のハードウェア情報や仮想NICのMACアドレスが重複するケースがあるためです。

仮想マシンクラス（`cmdb_ci_vm_instance` 等）やクラウド系CIクラスでは、物理機器用のシリアル番号に頼るのではなく、ハイパーバイザーやクラウドプロバイダが発行する一意のインスタンス識別子（`object_id` や `bios_uuid`）を最優先の識別子（Identifier Entry）として構成します。

### 5.3 `CMDBTransformUtil` におけるDependent CI（従属CI）の非対応制限

既存のTransform Mapに数行のスクリプトを追加するだけでIREを呼び出せる `CMDBTransformUtil` クラスは便利ですが、アーキテクチャ上の明確な制限があります。`CMDBTransformUtil` は、単一レコードで識別が完結するIndependent CI（サーバーやPC本体など）にのみ対応しており、親CIとのリレーション定義を必須とするDependent CI（Tomcatインスタンス、データベースインスタンス、ネットワークアダプタ等）の識別には対応していません[^ire-overview]。

Dependent CIを含む階層構造データをインポートする場合は、従来のTransform Mapではなく、複数テーブルとリレーション構造をグラフィカルにマッピングできる「IntegrationHub ETL」を使用するか、`IdentificationEngine.createOrUpdateCIEnhanced()` APIへ構造化JSONペイロードを渡す方式を採用する必要があります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）において、IREのルール定義とシミュレーション動作を確認する手順は以下の通りです。

1. **CI Class Managerでの識別・調停ルール確認（`ci_class_manager.do`）**
   - モジュール: `All > Configuration > CI Class Manager`
   - 確認内容: `Hierarchy` から `Hardware > Computer > Server`（または検証対象の `Linux Server` 等）を選択し、`Class Info > Identification Rule` タブの `Identifier Entries`（Priority順の条件一覧）と、`Reconciliation Rules` タブの優先度設定・Data Refresh Rulesを確認します。

   ![CI Class Manager - Identification Rule](https://lh3.googleusercontent.com/d/1owmDQZV1bRIyfoMQoyB1CNGo3FnWME1q)
   *▲ 図6-1：PDI実機における `CI Class Manager` の `Identification Rule` 画面。`Priority` 昇順（100→200→300）に定義された `Identifier Entries`（シリアル番号・名前・MACアドレス等）の評価順序を確認できます。*

   ![CI Class Manager - Reconciliation Rules](https://lh3.googleusercontent.com/d/11WuroWJvAx8bhOcOWmQ7xV3ZwytQJpQG)
   *▲ 図6-2：`CI Class Manager` の `Reconciliation Rules` 画面。データソース（Discovery source）ごとの優先度定義と、古いデータを更新可能にする `Data Refresh Rules` の構成を確認できます。*

2. **Identification Simulationによるペイロード検証**
   - モジュール: `All > Configuration > Identification/Reconciliation > Identification Simulation`
   - 確認内容: `Start with Existing Payload`（または `Start with Payload`）からデータソースとテスト用JSONペイロードを指定して実行し、既存CIとのマッチング結果（`UPDATE` / `INSERT` 判定）やステップごとの処理ログ（Output）を確認します。

   ![Identification Simulation - Input Payload](https://lh3.googleusercontent.com/d/1qcVbcf9kHwvw9sCfGheCZAPvBtO2wosX)
   *▲ 図6-3：PDI実機における `Identification Simulation` の入力画面。データソースと入力JSONペイロードを指定して、本番投入前にIREの識別・調停動作をシミュレーションできます。*

   ![Identification Simulation - Output Log](https://lh3.googleusercontent.com/d/1ebHCvT06FJmGitcq20z7jMPFYY4RA4iL)
   *▲ 図6-4：`Identification Simulation` の実行結果（Output）画面。どの識別ルールで既存CIにマッチし、`INSERT` または `UPDATE` と判定されたかをステップ単位で追跡できます。*

3. **IRE詳細デバッグログの出力確認（`sys_properties_list.do` / `syslog_list.do`）**
   - モジュール: `All > System Properties > All Properties`（`glide.cmdb.logger.source.identification_engine`）および `All > System Logs > System Log > All`
   - 確認内容: システムプロパティ `glide.cmdb.logger.source.identification_engine` を `debug`（または `debugVerbose` / `info,warn,error,debug`）に設定した状態でIdentification SimulationやCI更新を実行し、`syslog` テーブルで `Source = identification_engine` を絞り込んでデバッグログ（`Commit: UPDATE ...` や調停処理の記録）を確認します（※検証後は元の値へ戻すことを推奨します）。

   ![System Property - glide.cmdb.logger.source.identification_engine](https://lh3.googleusercontent.com/d/1D-Psc249zG1rvcaS6wzOIbuWJx6jxQxP)
   *▲ 図6-5：システムプロパティ `glide.cmdb.logger.source.identification_engine` の設定画面。`Value` に `debug` を追加することで、IREエンジンの詳細な判定トレース出力を有効化します。*

   ![System Log - Source = identification_engine](https://lh3.googleusercontent.com/d/1ujDIRF5KyNb9mGrmJcM24sk4Ph2O8dD4?v=2)
   *▲ 図6-6：PDI実機のシステムログ（`syslog.list`）における `Source = identification_engine` の抽出結果。IREによる識別・調停およびDBコミット（`Commit: UPDATE`）の詳細ログを確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 09で解説したIRE設計とCMDBデータ整合性の原則は以下の3点に集約されます。

- **IREパイプラインへの一元化**: CMDBへのすべてのデータ投入は、Service Graph Connector、IntegrationHub ETL、またはIRE APIを経由させ、直接のINSERT・Coalesce更新を排除します。
- **物理不変属性を軸とした識別順序**: Identification Rulesでは、シリアル番号やクラウド固有の `object_id` を最優先（最小のPriority数値）に置き、変化しやすい論理名（`name`）への単独依存を避けます。
- **特定属性指定の仕様を踏まえた調停設計**: Reconciliation Rulesでは、特定属性ルールが全属性指定ルールを上書きする仕様（KB3037828）を考慮し、競合する重要属性を明示的に定義してData Refresh Rulesと組み合わせます。

:::note info
次回（Day 10 / 12月10日 朝7:00公開予定）は、クライアントとサーバーの責務分界点を定義する「ビジネスロジック配置の原則：Business Rule・Script Include・Flow Designerの境界線」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 08: ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](https://qiita.com/mucho243/items/0d28c1f095f13dc9323a) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 10: つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](https://qiita.com/mucho243/items/18cc90f0f32ba5d42109) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day09.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day09.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^ire-overview]: [ServiceNow Product Docs - Identification and Reconciliation Engine (IRE) Overview](https://www.servicenow.com/docs/r/servicenow-platform/configuration-management-database-cmdb/ire.html)

[^ci-class-manager]: [ServiceNow Product Docs - Components and Process of Identification and Reconciliation](https://www.servicenow.com/docs/r/servicenow-platform/configuration-management-database-cmdb/ci-class-manager-landing-page.html)

[^reconciliation-kb]: [ServiceNow Support - Troubleshooting Identification and Reconciliation Engine (IRE) Rule Priority (KB3037828)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB3037828)

[^service-graph-connectors]: [ServiceNow Product Docs - Service Graph Connectors Available](https://www.servicenow.com/docs/r/servicenow-platform/service-graph-connectors/cmdb-sgc-available.html)