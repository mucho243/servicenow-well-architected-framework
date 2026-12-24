> ◀ [Day 01: これが真のマルチインスタンス：RaptorDB時代におけるWell-Architected宣言](https://qiita.com/mucho243/items/2a75dc9cdd7d9a9acd11) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 03: 過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](https://qiita.com/mucho243/items/3006eb48f1ac1cdaabd4) ▶

---

## はじめに：結論とデータモデル設計の原則

ServiceNowのデータモデル設計における結論は、独自テーブルの新規作成を避け、公式標準規約である「CSDM 5.0（Common Service Data Model 5.0）」の7大ドメイン構造に準拠することです。企画・開発・運用・サービス提供の各データを標準テーブル群へ適切に配置する設計が、プラットフォーム全体の拡張性とAI活用の精度を決定づけます。

ServiceNowの全モジュール（ITSM、ITOM、SPM、EA〔Enterprise Architecture、旧APM〕、SecOps、Now Assist）は、単一のCMDB（構成管理データベース）と共通のテーブルリレーション（`cmdb_rel_ci`）を参照して動作する内部構造を持っています。各モジュールの自動計算ロジックや影響範囲分析エンジンは、CSDMのクラス階層を前提としてハードコードされています。

CSDMに準拠せず、概念定義と稼働実体を混同した設計やカスタムテーブルによる独自管理を行った場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **障害影響範囲の自動算出不全**: インシデント起票時に上流のビジネスサービスや影響ユーザーを特定する `svc_ci_assoc` の走査が機能せず、手動での影響調査が必要となります。
- **ITOMアラート相関とリスク判定の停止**: インフラCIと論理サービス間のトポロジーが分断され、Event Managementの根本原因分析（RCA）やChange Risk Calculatorが動作しなくなります。
- **生成AI（Now Assist）のコンテキスト欠落**: 構成アイテム間のリレーション構造が欠落するため、AIがシステム間の依存関係やビジネス影響度を解釈できず、表層的な要約しか出力できなくなります。

本稿では、CSDM 5.0の7大ドメイン構造、`Business Application` と `Service Instance` の境界、AI・SBOM統合クラス、段階的導入ロードマップ、および実務上の注意点を解説します。

## 1. CSDM 5.0の全体像：7大ドメインによるライフサイクル統合

CSDMは個別に購入するプラグインやソフトウェア製品ではありません。ServiceNow上の全モジュールを単一データモデル上で連携させるための、CMDBおよび関連標準テーブル群の公式設計フレームワークです[^csdm-wp][^csdm-fundamentals]。

```text
+-----------------------------------------------------------------------------+
|                       CSDM 5.0: 7 Domains Architecture                      |
+-----------------------------------------------------------------------------+
|                                                                             |
|  +-------------------------------+     +---------------------------------+  |
|  | Ideation & Strategy (New)     |     | Design & Planning               |  |
|  |  - Strategic Goal / Priority  |     |  - Business Capability          |  |
|  |  - Product Idea / Demand      |     |  - Business Application         |  |
|  +---------------+---------------+     +----------------+----------------+  |
|                  |                                      |                   |
|                  v                                      v                   |
|  +-------------------------------+     +---------------------------------+  |
|  | Build & Integration           |     | Service Delivery                |  |
|  |  - SDLC Component / AI Model  |     |  - Service Instance (App Svc)   |  |
|  |  - CycloneDX SBOM             |     |  - Technical Service Offering   |  |
|  +---------------+---------------+     +----------------+----------------+  |
|                  |                                      |                   |
|                  +------------------+-------------------+                   |
|                                     |                                       |
|                                     v                                       |
|                   +-----------------------------------+                     |
|                   | Service Consumption               |                     |
|                   |  - Business Service Offering      |                     |
|                   |  - Service Catalog Item           |                     |
|                   +-----------------------------------+                     |
|                                                                             |
|  -------------------------------------------------------------------------  |
|  [Manage Portfolios]     Business / Technical / Service Portfolio           |
|  -------------------------------------------------------------------------  |
|  [Foundation Domain]     Company, User, Group, Department, Location, Model  |
+-----------------------------------------------------------------------------+
```

CSDM 5.0では、従来の5ドメイン構造から戦略立案やAI・ソフトウェア部品表（SBOM）管理を包含する7つのドメインへ拡張されています[^csdm-fundamentals][^kb1989577]。また、従来の `Technical Service` が `Technology Management Service` へ名称変更され、AIおよびAI Control Tower / Super Intelligence Control Tower連携を見据えた `Digital System` 等の新クラスやライフサイクルステータス（`cancelled`, `deployable` 等）も導入されています。

- **Foundation Domain（基盤データ領域）**: 会社（`core_company`）、ユーザー（`sys_user`）、グループ（`sys_user_group`）、ロケーション（`cmn_location`）など、全ドメインが参照する共通マスタを管理します[^csdm-foundation]。
- **Ideation & Strategy Domain（構想・戦略領域）**: CSDM 5.0で新設された領域です。戦略目標（`sn_gf_goal`）やプロダクトアイデア（`sn_align_core_product_idea`）、デマンド（`dmn_demand`）を管理し、ビジネス投資と成果を追跡します[^csdm-ideation]。
- **Design & Planning Domain（設計・計画領域）**: エンタープライズアーキテクチャの観点から、ビジネス機能（`cmdb_ci_business_capability`）と概念上のアプリケーション（`cmdb_ci_business_app`）を定義します[^csdm-design]。
- **Build & Integration Domain（構築・統合領域）**: 開発ライフサイクル（SDLC）コンポーネント（`cmdb_ci_sdlc_component`）、AIデジタル資産、およびSBOMデータを管理し、開発成果物と稼働環境を接続します[^csdm-build]。
- **Service Delivery Domain（サービス提供・技術運用領域）**: 旧Manage Technical Servicesに該当する領域です。稼働環境の実体である `Service Instance`（`cmdb_ci_service_auto`）やインフラCI（`cmdb_ci_server` 等）の依存関係を管理します[^csdm-delivery]。
- **Service Consumption Domain（サービス利用領域）**: 旧Sell / Consumeに該当する領域です。ビジネス部門や顧客に提供される `Business Service Offering`（`service_offering`）とカタログアイテム（`sc_cat_item`）を定義します[^csdm-consumption]。
- **Manage Portfolios Domain（ポートフォリオ管理領域）**: サービスポートフォリオ（`service_portfolio`）を通じて、ビジネス・技術・サービスの各階層を横断的に統制します[^csdm-portfolio]。

各ドメインにおける主要テーブルと管理目的の対応は以下の通りです。

| ドメイン | 主要テーブル (DB Name) | 管理対象・目的 |
| :--- | :--- | :--- |
| **Foundation** | `core_company`, `sys_user`, `sys_user_group`, `cmdb_model`, `cmn_location` | 組織、ユーザー、グループ、拠点、ハードウェア・ソフトウェアモデル等の共通マスタを管理します。 |
| **Ideation & Strategy** | `sn_align_core_product_idea`, `sn_gf_goal`, `dmn_demand`, `pm_project` | 戦略目標、アイデア、デマンド、プロジェクトの投資対効果と計画進捗を管理します。 |
| **Design & Planning** | `cmdb_ci_business_app`, `cmdb_ci_business_capability` | 概念的アプリケーションの設計定義、アーキテクチャ属性、およびビジネス能力を管理します。 |
| **Build & Integration** | `cmdb_ci_sdlc_component`, `cmdb_ci_ai_model`, `sn_sbom_core_*` | 開発コンポーネント、AIモデル資産、およびCycloneDX準拠のソフトウェア部品表を管理します。 |
| **Service Delivery** | `cmdb_ci_service_auto`, `cmdb_ci_service_technical`, `service_offering`, `cmdb_ci_server` | 稼働環境の論理スタック（Service Instance）、技術サービス・提供定義（Technology Management Service Offering）、および物理・仮想インフラCIを管理します。 |
| **Service Consumption** | `service_offering`, `cmdb_ci_service_business`, `sc_cat_item` | 利用者向けのサービス提供条件（SLA/契約）、ビジネスサービス、および要求カタログを管理します。 |
| **Manage Portfolios** | `service_portfolio` | 複数のサービスやアプリケーション群を束ねるポートフォリオ全体のガバナンスを管理します。 |

## 2. Business ApplicationとService Instanceの設計境界

CSDM設計において最も混同が生じやすいポイントが、`Business Application`（`cmdb_ci_business_app`）と `Service Instance` / `Application Service`（`cmdb_ci_service_auto`）の役割分担です[^csdm-deep-dive]。

CSDM 5.0（Yokohamaリリース以降）では、従来 `Application Service` と呼ばれていた稼働環境層が `Service Instance` として汎用化されました。この拡張により、Webアプリケーションの稼働スタックだけでなく、ネットワークサービス（`cmdb_ci_network_service_instance`）、データサービス、ファシリティ、OT（制御技術）機器までを同一の抽象化モデルで管理できる構造となっています。

両クラスの実務上の違いは以下の通りです。

| 比較項目 | Business Application (`cmdb_ci_business_app`) | Service Instance / App Service (`cmdb_ci_service_auto`) |
| :--- | :--- | :--- |
| **データの性質** | 概念としてのアプリケーション（設計・台帳上の定義） | 実際に稼働している論理スタック・環境実体 |
| **レコードの粒度** | システム単位（例：「社内ポータル」「会計システム」） | 環境・拠点単位（例：「会計システム-Prod」「会計システム-Dev」） |
| **主な所管部門** | エンタープライズアーキテクト、IT企画部門、EA担当者 | IT運用チーム、SRE、サービスデスク、SOC |
| **ITSM起票の可否** | 起票対象外（Incident / ChangeのCI欄には指定しません） | 起票対象（Incident / Problem / Changeのアンカーとして指定します） |
| **主な活用目的** | ポートフォリオ評価、投資判断、EOL管理、コンプライアンス統制 | 障害影響度分析、ITOMアラート相関、変更リスク算出、SLA評価 |

`Business Application` は設計・計画領域（Design & Planning）のエンティティであり、本番・検証といった環境の区別や下流インフラCIとの直接的なトポロジーを持ちません。したがって、日常の障害対応（`incident`）や変更管理（`change_request`）の対象CIには、必ず稼働実体である `Service Instance`（`cmdb_ci_service_auto`）または提供条件を定義した `Service Offering`（`service_offering`）を指定する必要があります。

## 3. 生成AI（Now Assist）とSBOM統合におけるCSDM 5.0の役割

CSDM 5.0の標準リレーション構造は、生成AI（Now Assist）や自律型AIエージェント（AI Agents）が推論を行う際のコンテキストグラフ（知識基盤）として機能します[^ai-war]。

Now Assistがインシデントの要約や根本原因の推定、変更要求のドラフト生成を行う際、プロンプトには対象レコードの文字列だけでなく、`cmdb_rel_ci` を介した上下流のCI関係性が注入されます。CSDMに準拠して `Business Service Offering` から `Service Instance`、下流の `cmdb_ci_db_instance` までが接続されていれば、AIは「データベースの応答遅延がどのビジネスサービスと顧客契約に影響しているか」を正確に特定できます。

さらに、CSDM 5.0ではAIガバナンス（AI Control Tower / Super Intelligence Control Tower）および脆弱性管理を統合するため、以下の専用クラス群がBuild & Integration領域およびCMDBに追加されています。

- **AIモデル実体管理（`cmdb_ci_ai_model`）**: 業務に組み込まれたLLMや機械学習モデルのバージョン、プロバイダー、アルゴリズム属性を管理します[^cmdb-ai-model]。
- **AI機能定義（`cmdb_ci_ai_function`）**: AIモデルが業務プロセス上で担う具体的な機能（インシデント要約、感情分析、コード生成など）を定義し、`Business Application` や `Service Instance` と関連付けます。
- **AIデジタル資産（`ai_digital_asset`）**: 学習データセット、システムプロンプト、ガードレール設定などのデジタル資材をAIモデルに紐付けて管理します。
- **CycloneDX準拠SBOM統合（`sn_sbom_core_*`）**: ソフトウェア構成部品やオープンソースライブラリの部品表を格納します[^sbom-csdm]。新規の脆弱性（CVE）が公表された際、`sn_sbom_core` から `cmdb_ci_sdlc_component` を経由して稼働中の `cmdb_ci_service_auto` を逆引きし、影響を受ける本番環境を即座に特定する仕組みを提供します。

## 4. CSDM 5.0 Maturity Modelによる段階的導入ロードマップ

数万件のインフラCIと全社のサービス構造を初期フェーズで一度に構築しようとすると、データメンテナンスの運用負荷が肥大化し、CMDBの形骸化を招きます。ServiceNow公式は、組織の成熟度に合わせて5段階で拡張する「CSDM Maturity Model」を定義しています[^csdm-maturity]。

| 成熟度フェーズ | 整備対象テーブル | 実装内容 | 達成される技術的・組織的効果 |
| :--- | :--- | :--- | :--- |
| **1. Foundation** | `core_company`, `sys_user`, `sys_user_group`, `cmn_location`, `cmdb_model` | 組織、ユーザー、グループ、拠点、製品モデルマスタの正規化とクレンジングを実施します。 | 全モジュール共通の担当者割り当て、承認ルーティング、レポーティングの集計軸が確立されます。 |
| **2. Crawl** | `cmdb_ci_business_app`, `cmdb_ci_service_auto` | アプリケーション台帳を登録し、稼働環境ごとの `Service Instance` と下流インフラCIを関連付けます。 | ITSM（インシデント・問題・変更管理）において、本番環境と非本番環境を区別した影響範囲特定が可能になります。 |
| **3. Walk** | `cmdb_ci_service_technical`, `service_offering` | 技術運用チーム向けの `Technical Service`（`Technology Management Service`）および `Technical Service Offering` を定義します。 | サポートグループの自動アサイン、CIのパッチ・変更管理における運用責任範囲の明確化が実現します。 |
| **4. Run** | `cmdb_ci_service_business`, `service_offering`, `cmdb_ci_business_capability`, `service_portfolio` | 利用部門向けの `Business Service` と `Business Service Offering`（サービス消費層）、ビジネス能力（Capability）、およびサービスポートフォリオを統合します。 | 提供条件ごとのSLA自動計測やEA/SPMとの連動により、ビジネス影響度の可視化、システム重複投資の排除、コスト最適化が可能になります。 |
| **5. Fly** | `cmdb_ci_sdlc_component`, `cmdb_ci_ai_model`, `sn_sbom_core_*` | 開発コンポーネント、AIモデル資産、およびSBOMデータを稼働サービスへ接続します。 | DevOps変更の自動承認、SBOMからの脆弱性影響範囲の逆引き、AIエージェントによる自律運用が実現します。 |

## 5. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

CSDM 5.0に基づくデータモデリングの推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **サービス階層の分離** | 戦略・設計（`cmdb_ci_business_app`）、稼働環境（`cmdb_ci_service_auto`）、提供契約（`service_offering`）の3層を分離してモデリングします[^csdm-wp]。 | 単一のサービス用テーブルに概念名・環境名・契約条件を混在させ、所管部門と利用者の境界を曖昧にします。 |
| **トランザクション紐付け** | `incident` や `change_request` には、`service_offering` と `cmdb_ci_service_auto`（または発生源インフラCI）を指定します。 | 概念管理用の `cmdb_ci_business_app` をインシデントのConfiguration Item欄に直接指定します。 |
| **データ投入と重複排除** | Discoveryや外部連携からのCI登録は、必ずIRE（Identification and Reconciliation Engine）APIを経由させます[^ire-docs]。 | Transform Mapやスクリプトから `cmdb_ci` 系テーブルへ直接 `insert()` を実行し、同一ホストの重複CIを生成します。 |
| **テーブル拡張の判断** | 標準CIクラスに不足する属性がある場合は、CI Class Managerを用いて標準クラスの拡張または標準属性の再利用を行います。 | 標準CMDB構造を敬遠し、`u_system_ledger` 等の独立したカスタムテーブルを新規作成してシステム台帳を管理します。 |

## 6. 実務上の注意点・現場のハマりどころ

CSDMの実装や既存環境の改修において、アーキテクトが直面しやすい技術的なピットフォールと内部動作の仕様を整理します。

### 6.1 `cmdb_ci_business_app` をインシデントに指定した際の内部機能不全

「社内ポータルに障害が発生した」という理由で、インシデントの `cmdb_ci` フィールドに `cmdb_ci_business_app` のレコードを指定してしまうケースがあります。この設計を行った場合、ServiceNow内部では以下の3つの機能不全が連鎖的に発生します。

1. **影響サービス算出テーブル（`svc_ci_assoc`）の未生成**: インシデント画面のUI Action「Refresh Impacted Services」は、指定されたCIから `svc_ci_assoc` テーブルを検索して影響を受ける `cmdb_ci_service_auto` や `service_offering` を関連リスト（`task_cmdb_ci_service`）へ自動登録します。しかし、`cmdb_ci_business_app` は `svc_ci_assoc` の走査対象外であるため、影響サービスが1件も抽出されません。
2. **環境識別の欠落とSLA誤適用**: `cmdb_ci_business_app` には `environment`（Production / Staging / Development）の実行インスタンス概念が存在しないため、開発環境での検証不具合と本番環境の重大障害をシステム上で判別できなくなります。
3. **ITOM Event Managementのアラート相関停止**: 監視ツールから取り込まれたアラート（`em_alert`）は、インフラCIから上流の `cmdb_ci_service_auto` へトポロジーを辿ってサービス健全性マップを描画します。`cmdb_ci_business_app` には運用トポロジーが結線されないため、アラートのグループ化や根本原因分析（RCA）が機能しなくなります。

### 6.2 カスタムテーブル作成によるIRE（識別・調整エンジン）からの隔離

CMDBの継承階層（`cmdb_ci` 配下）に属さない独自のカスタムテーブル（例：`u_custom_asset_list`）を作成した場合、プラットフォーム標準のIRE（Identification and Reconciliation Engine）が適用されなくなります[^ire-docs]。

IREは、複数のデータソース（ServiceNow Discovery、Service Graph Connectors、SCCM、AWS/Azure APIなど）からデータが投入された際、識別ルール（Identification Rules）に基づいて同一性を判定し、優先度ルール（Reconciliation Rules）に従って属性の競合解決を行うエンジンです。カスタムテーブルはIREの管理対象外となるため、重複排除やデータソース間の優先度制御スクリプトをすべて自前で実装・保守する必要が生じます。さらに、ライセンス面でもカスタムテーブル数に応じたサブスクリプション枠（Custom Table Entitlement）を消費する結果となります。

### 6.3 `cmdb_rel_ci` 肥大化に伴うトポロジー走査コストの増大

Crawl〜Walkフェーズにおいて、サーバー内の全プロセスや動的コンテナの親子関係を無制限に `cmdb_rel_ci`（CI Relationship）へ登録すると、数百万件規模のリレーションレコードが蓄積されます。この状態で多段の依存関係検索やImpact Calculationを実行すると、グラフトラバーサル処理のSQL負荷が増大し、インシデント保存時の応答遅延を引き起こします。

実務においては、「障害影響分析や変更リスク判定に使用する構成要素のみをCIおよびRelationshipとして保持する」という粒度基準（Granularity Governance）を定義し、不要な下位コンポーネントの自動登録をフィルタリングする設計が不可欠です。

## 7. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、CSDM 5.0のクラス構造と準拠状況を確認する手順は以下の通りです。

1. **Business ApplicationとApplication Serviceのフォーム構造比較**
   - 対象テーブル: `cmdb_ci_business_app.list` および `cmdb_ci_service_auto.list`
   - 確認内容: `cmdb_ci_business_app` にはアーキテクチャ型や企画属性が配置され、`cmdb_ci_service_auto` には運用ステータス（`operational_status`）や関連アイテム・依存関係マップ（Dependency Views / View Map）が配置されている違いを確認します（※CSDMでは従来の `operational_status` / `install_status` 等のレガシーステータスから、統一されたライフサイクル属性 `life_cycle_stage` / `life_cycle_stage_status` への移行が推奨されていますが、標準フォーム上には後方互換のため従来のステータス項目も併存しています[^csdm-legacy-status]）。

   ![Business Application（Core HR Portal）フォーム](https://lh3.googleusercontent.com/d/1Nq9_xOWOFIROuNiO3cOr7ftRRKr9XdqB)
   *▲ 図7-1：PDI実機における `Business Application`（`cmdb_ci_business_app`）フォーム。設計・企画ドメインの論理エンティティとして、`Category` や `Status` 等の管理属性を保持します。*

   ![Service Instance / Application Service（Core HR Portal - Prod）フォームと Related Items](https://lh3.googleusercontent.com/d/1bgs5dXlEmLTMjodzVKVLx84xxO8k0KbK)
   *▲ 図7-2：PDI実機における `Service Instance` / `Application Service`（`cmdb_ci_service_auto`）フォーム。環境別の稼働実体として `Operational status` を持ち、インシデントや変更要求の直接の起票対象となります。*

   ![Dependency Views（Business Application → Service Instance → Linux Server）](https://lh3.googleusercontent.com/d/18A3r9RdD1HK-9bVM9cmqwd52a_pZ6aay)
   *▲ 図7-3：Dependency ViewsによるCSDM 5.0の階層可視化。`Business Application`（設計概念）が `Service Instance`（稼働実体）を消費（`Consumes::Consumed by`）し、下位の `Linux Server`（物理・論理インフラ）へ依存する構造を確認できます。*

2. **CI Class Managerによる識別ルール（IRE）の確認**
   - モジュール: `Configuration > CI Class Manager`
   - 確認内容: Hierarchyから `Server` や `Service Instance` クラスを選択し、左ペイン（`Class Info`）の `Identification Rule` に定義された一意識別キー（Identifier Entries / Related Entries）と `Reconciliation Rules` 定義を確認します。

   ![CI Class Manager（Server > Identification Rule）画面](https://lh3.googleusercontent.com/d/1gxeNnpT1yRbu1jhwCG1oTuP6QW_1r4BE)
   *▲ 図7-4：PDI実機における `CI Class Manager` の `Identification Rule` 画面。親クラスから継承された識別子エントリー（Priority順）とLookup Rulesの構成を確認できます。*

3. **CSDM Data Foundations Dashboardによる準拠度診断**
   - モジュール: `Configuration > CSDM Data Foundations Dashboard`（プラグイン `com.snc.cmdb.csdm.dashboard` またはCMDB Workspace内）
   - 確認内容: Foundation / Crawl / Walk / Run / Fly の各フェーズにおける必須リレーションの欠落件数や、孤立CI（Orphan CIs）の診断スコアを確認します。

   ![CSDM Data Foundations Dashboard（Foundation タブ）](https://lh3.googleusercontent.com/d/1LvW6s9k9LWBoEK-WatSjxZkqP3QOAMAh)
   *▲ 図7-5：PDI実機における `CSDM Data Foundations Dashboard`（`Foundation` タブ）。ロケーションや組織構造、Product Model等の基礎マスタデータの整備状況がスコア表示されます。*

   ![CSDM Data Foundations Dashboard（Crawl タブ）](https://lh3.googleusercontent.com/d/18xetJVO-t8O_x9S7rTrJ3HgQFEhwoQg6)
   *▲ 図7-6：`CSDM Data Foundations Dashboard`（`Crawl` タブ）。`Business Application` と `Application Service`（`Service Instance`）間の必須リレーション準拠率を確認できます。*

   ![CSDM Data Foundations Dashboard（Walk タブ）](https://lh3.googleusercontent.com/d/1FeT-_RyA8TYqjexOAJWo-lF2xFstLMwS)
   *▲ 図7-7：`CSDM Data Foundations Dashboard`（`Walk` タブ）。`Technical Service Offering` やDynamic CI Group、サポートグループ紐付けの健全性を継続監査できます。*

## 8. まとめ：アーキテクチャ設計の3原則

Day 02で解説したCSDM 5.0データモデリングの設計原則は以下の3点に集約されます。

- **7大ドメインへの厳密なマッピング**: 扱うデータが「設計概念（Design & Planning）」「稼働実体（Service Delivery）」「提供条件（Service Consumption）」のどのドメインに属するかを明確に定義します。
- **トランザクション起票対象の統一**: インシデント・問題・変更要求のアンカーには `Service Instance`（`cmdb_ci_service_auto`）および `Service Offering` を指定し、`cmdb_ci_business_app` は指定しません。
- **標準CMDBクラスとIREの徹底活用**: 独自カスタムテーブルの作成を避け、標準CIクラスとIREを用いたデータ統合を行うことで、将来のモジュール追加とNow Assistの推論精度を担保します。

:::note info
次回（Day 03 / 12月3日 朝7:00公開予定）は、セキュリティとデータベース負荷の境界線となる「過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 01: これが真のマルチインスタンス：RaptorDB時代におけるWell-Architected宣言](https://qiita.com/mucho243/items/2a75dc9cdd7d9a9acd11) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 03: 過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](https://qiita.com/mucho243/items/3006eb48f1ac1cdaabd4) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day02.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day02.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^csdm-wp]: [ServiceNow Community - CSDM 5 Finally!!! Get the CSDM 5 White Paper HERE](https://www.servicenow.com/community/common-service-data-model/csdm-5-finally-get-the-csdm-5-white-paper-here/ta-p/3254967)

[^csdm-fundamentals]: [ServiceNow Product Docs - Common Service Data Model (CSDM) Fundamentals](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/csdm-landing-page.html)

[^csdm-foundation]: [ServiceNow Product Docs - CSDM Foundation Domain](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/foundation-domain.html)

[^csdm-ideation]: [ServiceNow Product Docs - CSDM 5.0 Ideation and Strategy Domain Overview](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/ideation-strategy-domain.html)

[^csdm-design]: [ServiceNow Product Docs - CSDM Design & Planning Domain Model](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/design-domain.html)

[^csdm-build]: [ServiceNow Product Docs - CSDM 5.0 Build & Integration Domain Deep Dive](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/csdm-conceptual-model.html)

[^csdm-delivery]: [ServiceNow Product Docs - CSDM Manage Technical Services Domain (Service Delivery)](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/manage-tech-servs-domain.html)

[^csdm-consumption]: [ServiceNow Product Docs - CSDM Sell/Consume Domain (Service Consumption)](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/sell-consume-domain.html)

[^csdm-portfolio]: [ServiceNow Product Docs - CSDM Manage Business Services Domain (Portfolios)](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/manage-business-services-domain.html)

[^csdm-deep-dive]: [ServiceNow Product Docs - CSDM Crawl stage](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/csdm-implement-crawl-stage.html)

[^ai-war]: [ServiceNow Community - ServiceNow AI Agent Well-Architected Review: A Framework for Production-Ready Agentic Use Cases](https://www.servicenow.com/community/ceg-ai-coe-articles/servicenow-ai-agent-well-architected-review-a-framework-for/ta-p/3519547)

[^cmdb-ai-model]: [ServiceNow Product Docs - AI Model CI Class (cmdb_ci_ai_model)](https://www.servicenow.com/docs/r/servicenow-platform/cmdb-ci-class-models/cmdb-ci-class-models.html)

[^sbom-csdm]: [ServiceNow Product Docs - SBOM Data Integration with CSDM Guidelines](https://www.servicenow.com/docs/r/security-management/vulnerability-response/vr-avr-sbom-csdm-guidelines.html)

[^csdm-maturity]: [ServiceNow Product Docs - CSDM Stages of Adoption and Implementation Guidance](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/csdm-implement-foundation-stage.html)

[^ire-docs]: [ServiceNow Product Docs - Identification and Reconciliation Engine (IRE)](https://www.servicenow.com/docs/r/servicenow-platform/configuration-management-database-cmdb/ire.html)

[^kb1989577]: [ServiceNow Support - Availability of CSDM 5.0 across ServiceNow releases (KB1989577)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB1989577)

[^csdm-legacy-status]: [ServiceNow Product Docs - Legacy status values that are auto-updated](https://www.servicenow.com/docs/r/servicenow-platform/common-service-data-model-csdm/csdm-lifecycle-status-auto-updated.html)