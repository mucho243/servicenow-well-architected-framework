> ◀ [Day 13: あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](https://qiita.com/mucho243/items/d68cb99af0a15f3a26fe) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 15: 機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](https://qiita.com/mucho243/items/0210111cd846004e0106) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるライセンス管理の結論は、調達部門任せの事後集計ではなく、ロール設計・テーブル継承・外部連携方式を一体化したアーキテクチャ設計による原価統制です。

ServiceNowのサブスクリプション体系は、付与されたロール種別（`sys_user_has_role`）、作成されたカスタムテーブルの継承関係（`sys_db_object`）、および外部連携の実行回数（`ua_ih_usage`）という物理的な実装構造と直結しています。そのため、設計段階での技術選定がライセンス消費量を直接決定づけます。

アーキテクチャ上の課金境界を把握しないまま実装を進めた場合、現場では以下の3つの運用・コスト上の問題が発生します。

- **Fulfillerロールの過剰付与による契約超過**: チケットの閲覧や承認のみを行うユーザーに対して `itil` ロールを付与した結果、高単価なFulfillerライセンスの消費数が契約枠を超過します。
- **テーブル継承の選択ミスによる上位契約の要求**: カスタムテーブル作成時に `task` テーブルを直接継承した結果、App Engine Starter等の標準枠から外れ、上位ライセンスの追加契約が必要となります。
- **高頻度ポーリングによるトランザクション枠の枯渇**: 外部システムとの連携を毎分のREST APIポーリングで実装した結果、データ変更がない時間帯でもIntegrationHubの年間トランザクション枠を消費し尽くします。

本稿では、ServiceNowの3大ライセンスモデルの構造、Fulfiller権限の自動回収設計、IntegrationHubのトランザクション最適化、および実務上の注意点を解説します。

## 1. ServiceNowの3大ライセンスモデルとアーキテクチャ境界

ServiceNowのサブスクリプション体系は、主に「ユーザー権限」「カスタムテーブル数」「トランザクション消費量」の3軸で構成されています[^licensing-overview][^subscription-management]。それぞれの課金単位と設計上の境界は以下の通りです。

| ライセンス種別 | 対象・カウント単位と内部管理基準 | アーキテクチャ設計上の考慮点 |
| :--- | :--- | :--- |
| **1. ユーザーライセンス** | ・Fulfiller: `itil` 等の業務処理・更新権限を持つユーザー<br>・Business Stakeholder: 承認およびレポート閲覧のみを行うユーザー<br>・Requester: ポータルから申請・照会のみを行う一般ユーザー（無償） | ロール付与時の最小権限原則の徹底と、直接付与を排したグループ継承（`sys_user_group`）への一元化が必要です[^role-governance]。 |
| **2. カスタムテーブルエンタイトルメント** | ・課金対象: `ua_custom_table_inventory` に計上される新規テーブル<br>・免除対象（Exempt）: `ua_exempted_table_inventory` に分類される `cmdb_ci` 拡張やM2Mテーブル等[^custom-table-guide] | 新規テーブル作成前の既存OOTBテーブルへのマッピング検討と、継承元クラス（`task` vs `cmdb_ci`）の厳格な審査が求められます。 |
| **3. トランザクション・消費型ライセンス** | ・Workflow Data Fabric クレジット（旧 Integration Hub トランザクション枠）[^wdf-credits][^integrationhub-transactions]<br>・Now Assist: スキル実行時に消費されるAssistsクレジット数[^now-assist-consumption] | 定期ポーリングを排したイベント駆動（Webhook）への転換と、AIスキル呼び出し条件の絞り込みが不可欠です。 |

:::note warn
ライセンス体系（Fulfiller区分、カスタムテーブル免除条件、Workflow Data Fabric クレジット／Integration Hub トランザクションのカウント基準など）は、契約形態・契約時期・製品エディションによって適用条件が異なります。本番設計や見積もりの際は、**必ずServiceNow社のアカウントチームへ最新条件をご確認のうえ**で運用してください。
:::

## 2. Fulfillerロールの肥大化を防ぐ権限設計ガバナンス

ライセンス費用が想定を超えて増加する最大の要因は、Fulfiller（業務実行者）ロールの管理不全にあります[^role-governance]。権限の肥大化を防止するには、ロール階層の分離と休眠アカウントからの自動回収機構を組み込む必要があります。

### 2.1 Business Stakeholderロールによる閲覧・承認の分離

現場から「自部署のチケット一覧を閲覧したい」「部下の申請を承認したい」という要望が上がった際、実装の手間を省くために `itil` ロールを付与する設計は避けるべきです。`itil` ロールはタスクの作成・更新・アサイン変更を含む完全なFulfiller権限であり、フルライセンスを1枠消費します。

承認およびレポート・レコード閲覧のみを行う管理職層には、Fulfillerより低コストで提供される `business_stakeholder`（または `sn_incident_read` 等のRead専用ロール）を割り当てます。業務操作を伴わない参照要件をFulfiller枠から切り離すことで、ライセンス単価を適正化できます。

### 2.2 一定期間未ログインの休眠アカウントからの自動回収

異動や業務変更によりServiceNowを利用しなくなったユーザーがFulfillerグループに残存し続けると、有効なライセンス枠が恒久的に占有されます。対策として、一定期間（例：90日間）ログイン実績のないユーザーを自動検知し、グループから除外してライセンスを回収するScheduled Job（`sysauto_script`）を実装します。

```javascript
// 90日間未ログインのFulfillerユーザーを検知しグループメンバーシップを解除する例
(function reclaimInactiveFulfillers() {
    var cutoffDate = gs.daysAgoStart(90);
    var grMember = new GlideRecord('sys_user_grmember');
    grMember.addQuery('group.roles', 'CONTAINS', 'itil');
    grMember.addQuery('user.active', true);
    grMember.addQuery('user.last_login_time', '<', cutoffDate)
            .addOrCondition('user.last_login_time', 'ISEMPTY', '');
    grMember.query();

    while (grMember.next()) {
        gs.info('Reclaiming Fulfiller license from inactive user: ' + grMember.user.user_name);
        grMember.deleteRecord();
    }
})();
```

## 3. Workflow Data Fabric（旧IntegrationHub）とNow Assistの消費原価管理

Integration Hub を含む統合機能（最新体系では **Workflow Data Fabric クレジット** に統合）や Now Assist は、固定のユーザー数ではなく実行量（クレジット／トランザクションまたはAssists）に応じて消費枠が減算される消費型アーキテクチャを採用しています[^wdf-credits][^integrationhub-transactions][^now-assist-consumption]。利用状況は `All > Workflow Data Fabric Usage > Usage Dashboard`（既存契約環境では IntegrationHub Usage Dashboard / `ua_ih_usage`）から把握します。

### 3.1 ポーリング連携からWebhook・Remote Tablesへの転換

Flow DesignerやIntegrationHubのSpokeを用いて外部システムの変更を監視する際、1分間隔の定期ポーリングを実装すると、1本の連携フローだけで「60回 × 24時間 × 30日 ＝ 月間43,200トランザクション」を消費します。対象データに更新がない時間帯もライセンス枠を消費し続けるため、原価効率が低下します。

外部システムのデータ変更を検知する場合は、相手側システムのWebhook機能からServiceNowのInbound Scripted REST APIを呼び出す「イベント駆動（Push型）連携」を採用します。プラットフォーム標準の Inbound API（Table API、Import Set API、Scripted REST API）の受信処理自体は、Integration Hub Spoke の Outbound トランザクション枠を消費しないため、変更発生時のみの処理に限定できます（ただし、Integration Hub 側の Webhook トリガーを利用する構成や、契約形態によっては Inbound API 利用量・外部へのデータ出力容量（**API Access Volume**[^ihub-overview-pdf]）が [`Monitor inbound API integration usage`](https://www.servicenow.com/docs/r/api-reference/web-services/inbound-api-integration-usage-dashboard.html) ダッシュボードや Workflow Data Fabric クレジットの計測対象となり得るため、適用境界は契約条件に応じて確認してください[^inbound-api-usage][^wdf-credits]）。

また、外部データをServiceNowのデータベースに保存せず画面上に表示したい場合は、`sys_script_vtable`（Remote Tables）を用いたオンデマンド参照を採用します。物理テーブルへの定期同期バッチを廃止できるため、トランザクション数とストレージ容量の双方を削減可能です。

### 3.2 Now AssistのAssists消費とレートカード管理

生成AI機能であるNow Assistは、要約・生成・検索などのスキルを実行するたびに「Assists」と呼ばれるクレジットを消費します[^now-assist-consumption]。機能の性質（単純な要約か、複数ステップを伴う自律型AIエージェントの実行か）によって1回あたりの消費レート（Assists Rate Card）が異なります。

全レコードの保存時に無条件でAI要約を自動実行する設計は、Assists枠の早期枯渇を招きます。特定条件（優先度1〜2の重大インシデントや、エスカレーション発生時など）に合致した場合のみトリガーする条件制御が求められます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

ライセンスとトランザクション原価を最適化する推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **ロール付与方式** | グループ（`sys_user_group`）にロールを紐付け、一時的な権限付与にはTime-Limited User Rolesの自動失効期限を設定します[^role-governance]。 | 個人（`sys_user`）に対して直接 `itil` ロールを付与し、異動やプロジェクト終了後も権限を放置します。 |
| **閲覧・承認権限** | 承認と状況確認のみを行う管理職には `business_stakeholder` ロールを適用し、Fulfiller枠の消費を抑制します。 | チケットの閲覧要件に対して一律で `itil` ロールを割り当て、高単価なFulfiller契約枠を消費します。 |
| **カスタムテーブル設計** | 既存のOOTBテーブルへの格納や、課金免除対象（`cmdb_ci` 拡張等）の活用を優先し、新規テーブル数を最小化します[^custom-table-guide]。 | 業務要件ごとに新規カスタムテーブルや `task` 直接継承テーブルを乱立させ、バンドル上限を超過させます。 |
| **外部システム連携** | 外部からのWebhook通知（Inbound REST）やバッチ集約APIを活用し、IntegrationHubの呼び出し回数を最小化します[^integrationhub-transactions]。 | Flow Designerで数分おきに外部APIをポーリングし、差分がない通信でトランザクション枠を消費します。 |

## 5. 実務上の注意点・現場のハマりどころ

ライセンス監査（True-up）や実機運用において、アーキテクトが直面しやすい仕様上の注意点を整理します。

### 5.1 task直接拡張テーブルにおけるStarter枠対象外の仕様

カスタムテーブルの課金判定は、内部のインベントリテーブルである `ua_custom_table_inventory`（課金対象）および `ua_exempted_table_inventory`（免除対象）によって自動追跡されます[^custom-table-guide]。`cmdb_ci` を継承した構成アイテムテーブルや、多対多（M2M）の中間テーブルは免除対象として扱われます。

一方で、ITSM等に含まれるバンドル枠（Custom Tables Starter枠など）には、「`task` テーブルを直接継承（Direct Task Inherited）したカスタムテーブルはStarter枠の対象外となり、上位のApp Engineサブスクリプションを要求する」という契約条件が存在する場合があります。タスク系の業務を追加する際は、安易に `task` を拡張した新規テーブルを作らず、標準の `incident` や `sc_req_item`、または既存の業務テーブル上でレコードタイプを分けて運用する設計が安全です。

### 5.2 `sys_user_has_role` への直接付与による権限剥奪漏れ

ServiceNowのロール管理テーブル `sys_user_has_role` には、グループ経由で付与されたかを示す `inherited`（true / false）カラムが存在します。運用担当者がユーザー画面から直接ロールを追加すると、`inherited = false` のレコードが生成されます。

直接付与されたロールは、ユーザーが部署異動によって全グループ（`sys_user_grmember`）から外れた後も、個人のアカウントに残り続けます。この残存ロールがライセンス集計エンジンに検出され、実態のないFulfillerカウントを押し上げる原因となります。`sys_user_has_role` に対して `inherited = false` の追加を禁止するBusiness RuleまたはInstance Scanチェックの導入が有効です。

### 5.3 ループ内Spoke呼び出しによるトランザクション枠の急増

IntegrationHubのトランザクション数は、「Flowの実行回数」ではなく「Flow内から外部システムへ向けて実行されたSpokeアクション（Outbound HTTPリクエスト等）のステップ実行回数」として集計されます[^integrationhub-transactions]。

たとえば、1回の夜間バッチFlowの中で10,000件のユーザーレコードを `For Each` ループで回し、1件ずつ外部ID管理システムのSpokeを呼び出すと、1晩で10,000トランザクションが消費されます。大量データの連携では、単一レコードごとのSpoke呼び出しを避け、Bulk APIやCSV/JSONファイル単位の一括連携に設計を変更する必要があります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、サブスクリプション消費状況とテーブル区分を確認する手順は以下の通りです。

1. **Subscription Managementダッシュボードと契約詳細の確認（`subscription_management.do` / `license_details_list.do`）**
   - モジュール: `Subscription Management > Subscriptions`
   - 確認内容: 契約ライセンス数（Purchased）に対する実割当数（Allocated）を比較し、`license_details_list.do` で内部の契約定義レコードを確認します（※無償PDI環境では契約データが空表示となります）。

   ![PDI実機検証：Subscription Management画面](https://lh3.googleusercontent.com/d/19SbqrEN34srHvMfvMB9DDaTlAptnd4cA?v=2)
   *▲ 図6-1：PDI実機における `Subscription Management`（`Instance level entitlements`）画面。商用環境ではここに `Purchased` / `Consumed` の契約ライセンス一覧が表示されます（PDIでは0件）。*

   ![PDI実機検証：Subscriptions (license_details.list) 画面](https://lh3.googleusercontent.com/d/1pySxVXPim69iY--cS1o-HzmgqxypxHC6?v=2)
   *▲ 図6-2：PDI実機における `Subscriptions`（`license_details.list`）画面。`Purchased` / `Allocated` を管理する内部テーブル構造を確認できます。*

2. **カスタムテーブルの課金・免除インベントリの確認（`ua_custom_table_inventory_list.do`）**
   - テーブル: `ua_custom_table_inventory_list.do` および `ua_exempted_table_inventory_list.do`
   - 確認内容: 作成済みのカスタムテーブルが課金対象と免除対象のどちらに分類されているか、および継承元テーブル（Super Class）を確認します。

   ![PDI実機検証：Custom Table Inventory画面 (ua_custom_table_inventory.list)](https://lh3.googleusercontent.com/d/1-r6B2nycKMvybtcZcGIxgPloWyzOYEoP?v=2)
   *▲ 図6-3：PDI実機における `Custom Table Inventory`（`View: Subscription Entitlement`）画面。カスタムテーブル（`u_demo_billable_app` 等）とサブスクリプション紐づけ状況を確認できます。*

   ![PDI実機検証：Exempted Table Inventory画面 (ua_exempted_table_inventory.list)](https://lh3.googleusercontent.com/d/1zvkelMLX-Zmc9aoqEcfIh31PODyEdLI8?v=2)
   *▲ 図6-4：PDI実機における `Exempted Table Inventory` 画面。ライセンス課金免除対象として登録されているテーブルの一覧を確認できます。*

3. **ロールの直接付与とグループ継承の監査（`sys_user_has_role_list.do`）**
   - モジュール: `User Administration > Roles`（または `sys_user_has_role_list.do`）
   - 確認内容: `role.name = itil` かつ `inherited = false` でフィルタリングし、グループを経由せず個人に直接付与されているレコードを抽出します。

   ![PDI実機検証：User Roles直接付与監査画面 (sys_user_has_role.list)](https://lh3.googleusercontent.com/d/19eBblfZQ6pS3O8j_8hmsKJiR40JhL6h9?v=2)
   *▲ 図6-5：PDI実機における `User Roles`（`sys_user_has_role.list`）画面。`Role.Name is itil` かつ `Inherited is false` で絞り込むことで、グループ継承を経由しない直接付与（棚卸し対象）を特定できます。*

4. **IntegrationHubおよびNow Assistの消費メトリクス確認（`ih_usage_accrual.list` / `ua_ih_usage_list.do`）**
   - モジュール: `IntegrationHub > Integration Hub Usage` / `AI Admin Center > Assist Consumption`
   - 確認内容: IntegrationHub使用量テーブルに記録されるSpoke別・プロトコル別のトランザクション消費数と、Now Assistのスキル別クレジット消費傾向を確認します。

   ![PDI実機検証：IntegrationHub usage画面](https://lh3.googleusercontent.com/d/1UYHezZNUv3xYozh88vbaPPYIIC0bIxgD?v=2)
   *▲ 図6-6：PDI実機における `IntegrationHub usage` 画面。`Spoke ID`、`Protocol ID`（`HTTP`）、`Accrual Month`、`Use Count` などのトランザクション消費メトリクスを確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 14で解説したライセンスおよびトランザクション原価最適化の原則は以下の3点に集約されます。

- **ロール付与のグループ一元化と自動回収**: 個人へのロール直接付与を排し、Time-Limited User Rolesおよび未ログインユーザーの自動除外バッチによってFulfiller枠の塩漬けを防止します。
- **テーブル新設の抑制と継承境界の審査**: 新規カスタムテーブルの作成前に既存テーブルの活用を検討し、`task` 直接拡張に伴う上位ライセンス要件を事前に審査します。
- **イベント駆動連携とバルク処理による原価圧縮**: 定周期ポーリングやループ内の単発Spoke呼び出しを廃止し、Webhookや一括連携によってトランザクション消費を最小化します。

:::note info
次回（Day 15 / 12月15日 朝7:00公開予定）は、システムの微細な変調を検知してインフラ資源を保護する「観測可能性アーキテクチャ：Log Verbosity・Slow Query・ECC Queue」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 13: あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](https://qiita.com/mucho243/items/d68cb99af0a15f3a26fe) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 15: 機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](https://qiita.com/mucho243/items/0210111cd846004e0106) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day14.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day14.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^licensing-overview]: [ServiceNow Product Docs - Subscriptions Overview](https://www.servicenow.com/docs/r/platform-administration/subscriptions-overview-v2.html)

[^subscription-management]: [ServiceNow Product Docs - Allocate Subscriptions](https://www.servicenow.com/docs/r/platform-administration/allocate-subscriptions-v2.html)

[^role-governance]: [ServiceNow Product Docs - Managing User Subscriptions and Roles](https://www.servicenow.com/docs/r/platform-administration/managing-user-subscriptions-v2.html)

[^integrationhub-transactions]: [ServiceNow Product Docs - Use the IntegrationHub Usage Dashboard](https://www.servicenow.com/docs/r/integrate-applications/integration-hub/use-integrationhub-usage-dashboard.html)

[^custom-table-guide]: [ServiceNow Product Docs - Grandfathered and Exempt Tables](https://www.servicenow.com/docs/r/platform-administration/grandfathered-and-exempt-tables-v2.html)

[^now-assist-consumption]: [ServiceNow Product Docs - Monitoring Now Assist usage](https://www.servicenow.com/docs/r/platform-administration/monitoring-now-assist-usage.html)

[^wdf-credits]: [ServiceNow Product Docs - Workflow Data Fabric credits](https://www.servicenow.com/docs/r/integrate-applications/credits.html)

[^inbound-api-usage]: [ServiceNow Product Docs - Monitor inbound API integration usage](https://www.servicenow.com/docs/r/api-reference/web-services/inbound-api-integration-usage-dashboard.html)

[^ihub-overview-pdf]: [ServiceNow Community - Integration Hub and Workflow Data Fabric Overview (snc-addendum-integrationhub.pdf)](https://www.servicenow.com/community/s/cgfwn76974/attachments/cgfwn76974/it-service-management-forum/536559/1/snc-addendum-integrationhub.pdf)