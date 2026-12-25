# ServiceNow Well-Architected Framework 25選

ServiceNowプラットフォームの設計原則・非機能要件・ガバナンス基準を、公式ドキュメント・KBの一次情報とPDI実機検証に基づいて体系化したアーキテクチャリファレンス（全25テーマ）です。

![ServiceNow Well-Architected Framework 25選 全体構成マップ](assets/architecture_overview_map.png)

## 公式コンテンツ・関連リンク

- **YouTube（全25回・短尺解説プレイリスト）**: [ServiceNow Well-Architected Framework 25選｜Advent Calendar 2026](https://www.youtube.com/playlist?list=PLcadDNnkDt2I)
- **Qiita Advent Calendar 2026（全25記事）**: https://qiita.com/advent-calendar/2026/servicenow-well-architected
- **ServiceNow Community（Japan SNUG まとめ記事）**: [ServiceNow Well-Architected Frameworkを25記事にまとめてみました](https://www.servicenow.com/community/japan-%E6%97%A5%E6%9C%AC-snug/servicenow-well-architected-framework%E3%82%9225%E8%A8%98%E4%BA%8B%E3%81%AB%E3%81%BE%E3%81%A8%E3%82%81%E3%81%A6%E3%81%BF%E3%81%BE%E3%81%97%E3%81%9F/ba-p/3630228)

---

## 記事一覧（6大領域 ＋ 組織ガバナンス基盤）

全体構成マップ（上図）の6つの柱（Pillars）および土台となるガバナンス基盤に沿って整理しています。関心のある領域から直接参照できます。

### PILLAR 1：プラットフォーム基盤 ＆ DB（Platform Core & Database）

| 記事タイトル | 概要 |
| :--- | :--- |
| [これが真のマルチインスタンス：RaptorDB時代におけるWell-Architected宣言](articles/Day01.md) | マルチインスタンスの物理分離構造とRaptorDB（HTAP）の設計前提、共有責任モデルに基づく6大領域ガバナンスの全体像。 |
| [爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](articles/Day07.md) | ノードのセマフォプール枯渇を防ぐTransaction Quota Rulesの設計と、高負荷API・UIトランザクションの遮断基準。 |
| [ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](articles/Day08.md) | 大規模ログ・監査テーブルの肥大化を防ぐTable Rotation／Extensionの使い分けと、`sys_audit` の適切な保持・アーカイブ設計。 |
| [一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](articles/Day14.md) | 非アクティブFulfillerライセンスの自動回収プロセスと、IntegrationHub／Workflow Data Fabricクレジットの原価ガバナンス。 |
| [機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](articles/Day15.md) | `sys_query_pattern` によるスロークエリ検知、ログ出力レベル制御、ECC Queue滞留監視によるプロアクティブな障害予兆検知。 |

### PILLAR 2：データモデル ＆ サービス構成（Data & Service Architecture）

| 記事タイトル | 概要 |
| :--- | :--- |
| [レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](articles/Day02.md) | CSDM 5.0の7大ドメイン構造と導入成熟度モデル（Foundation〜Run）、サービス影響範囲を可視化するためのテーブル配置原則。 |
| [おかしな重複CIを根絶する：IRE設計と属性優先度原則](articles/Day09.md) | Identification and Reconciliation Engine（IRE）の識別ルール・Reconciliation優先度設計により、CMDBの重複CIとデータ汚染を防止。 |

### PILLAR 3：セキュリティ ＆ アイデンティティ（Security, Identity & Trust）

| 記事タイトル | 概要 |
| :--- | :--- |
| [過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](articles/Day03.md) | ACLの6段階評価フローと `Access Analyzer` を用いた最小権限設計、Before Query Business Ruleとの適切な使い分け境界。 |
| [ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](articles/Day04.md) | マルチテナント・部門間データ分離におけるSecurity Data FiltersとDomain Separationの選定基準・制約・SQLレベルでの動作検証。 |
| [残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](articles/Day05.md) | Key Management Framework（KMF）とField Encryption（FE/FEE）の鍵階層、暗号化に伴う検索・ソート・インデックス制約の設計判断。 |
| [協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](articles/Day06.md) | OAuth 2.0 PKCE・相互TLS（mTLS）・Adaptive Authenticationによる認証強化と、連携用マシンID（`Identity type = Machine`）の統制。 |

### PILLAR 4：パフォーマンス ＆ 非同期処理（Performance & Scalability）

| 記事タイトル | 概要 |
| :--- | :--- |
| [つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](articles/Day10.md) | Business Rule（Before/After/Async）・Script Include・Flow Designerの責務境界と、再帰更新・実行順序事故を防ぐ設計ルール。 |
| [クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](articles/Day11.md) | `getRowCount()` によるフルスキャン回避、`GlideAggregate`／`GlideQuery` による堅牢かつ高効率なデータアクセス実装基準。 |
| [ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](articles/Day12.md) | Configurable WorkspaceのShadow DOM構造と非同期クライアント設計、DOM直接操作・同期通信（`getReference` 等）の排除基準。 |
| [あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](articles/Day13.md) | `sysevent` のシャード構造とデフォルトキュー閉塞の回避策、カスタムキュー分離およびバッチ処理（Processing Framework）設計。 |

### PILLAR 5：アップグレード耐性 ＆ DevOps（Upgradeability & Modern DevOps）

| 記事タイトル | 概要 |
| :--- | :--- |
| [テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](articles/Day16.md) | Scoped Applicationによるモジュール分離とRestricted Caller Access（RCA）の権限制御、疎結合なAPI境界設計。 |
| [クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](articles/Day17.md) | 年2回のファミリーリリースで発生するSkipped Changesを最小化するScripted Extension Point活用と、OOTB保護の判断基準。 |
| [トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](articles/Day18.md) | Instance Scanの4種チェック（特にAST解析Linter Check）とCI/CD品質ゲート統合により、アンチパターンの本番昇格を自動遮断。 |
| [タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](articles/Day19.md) | Automated Test Framework（ATF）の自動ロールバック境界、テストデータの自己完結生成（Data Independence）とテストピラミッド実践。 |
| [チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](articles/Day20.md) | ServiceNow SDK（Fluent）とGit Two-Way Sync、Application Repositoryによる不変バージョン配信、クローン保護（Preserve/Exclude）戦略。 |

### PILLAR 6：外部連携 ＆ 自律型AI統制（Enterprise Integration & Agentic AI）

| 記事タイトル | 概要 |
| :--- | :--- |
| [変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](articles/Day21.md) | 外部マスタを物理コピーせず参照するRemote Tables（Zero Copy）と、Stream Connect for Apache Kafkaによる高頻度イベント駆動連携。 |
| [サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](articles/Day22.md) | Port 443アウトバウンド通信・AMBプッシュ通知の仕組み、Load Balancing／Failoverクラスタの使い分けと4段階MID選択アルゴリズム。 |
| [サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](articles/Day23.md) | Now Assist 5層スタック、PIIマスキング・Now Assist Guardian・ACL準拠RAGの統制、Generative AI Controllerによるモデル抽象化。 |
| [軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](articles/Day24.md) | AI Control Towerによる全社監視、最小権限実行（Run as Caller）、Agent Containment（Kill Switch）とFlow DesignerのHITL承認ゲート設計。 |

### 組織定着 ＆ 継続ガバナンス（Governance Foundation）

| 記事タイトル | 概要 |
| :--- | :--- |
| [ルールを組織に定着させる最終章：Well-Architected全24項目診断とARB・ADR](articles/Day25.md) | 6大領域×24項目の自己診断チェックリスト、リリース拒否権を持つ軽量ARB（Architecture Review Board）運用、ADRによる意思決定記録。 |

---

## フィードバック・改善提案

誤字脱字の修正、新ファミリーリリースに伴う仕様更新、および実務知見の追加提案を歓迎します。

- **Pull Request**: `articles/DayXX.md` を編集してPull Requestを作成してください。
- **Issue**: 改善提案や技術的な指摘は [Issueテンプレート](issues/new/choose) から起票してください。
- **ガイドライン**: 詳細は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

---

## Special Thanks（有識者レビュー）

本連載の公開にあたり、ServiceNow Japan Community の Certified Technical Architect (CTA) 認定資格保有者の皆様より実践的な有識者レビューおよびフィードバックをいただきました。心より御礼申し上げます。
