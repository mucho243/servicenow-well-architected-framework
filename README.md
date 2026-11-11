# ServiceNow Well-Architected Framework 25選（Qiitaアドベントカレンダー2026）

ServiceNowプラットフォームの設計原則・非機能要件・ガバナンス基準を体系化した「ServiceNow Well-Architected Framework 25選」（Qiitaアドベントカレンダー2026連載）の公式ドキュメントおよび検証コード管理リポジトリです。

RaptorDB（ハイブリッド処理エンジン）、CSDM 5.0（7大ドメイン構造）、Security Data Filters、ServiceNow SDK（Fluent）、および自律型AIエージェント統制（AI Control Tower）を含む6大アーキテクチャ領域をカバーしています。

---

## 6大アーキテクチャ領域

| 領域 | 名称 | 主な対象テーマ |
| :--- | :--- | :--- |
| **1. 基盤・データオントロジー層** | Platform & Data Ontology | マルチインスタンス基盤、RaptorDB、CSDM 5.0、Table Rotation、IRE |
| **2. セキュリティ・信頼境界層** | Security & Trust Boundary | ACL評価順序、Security Data Filters vs Domain Separation、KMF/CLEE、OAuth 2.0 PKCE/mTLS |
| **3. アプリ設計・コードガバナンス層** | App Design & Code Governance | ビジネスロジック配置、GlideQuery、Configurable Workspace、Scoped App/RCA |
| **4. スケーラビリティ・非同期処理層** | Scalability & Async Processing | セマフォ・Transaction Quotas、sys_event/Processing Framework、ライセンス管理、観測可能性 |
| **5. アップグレード耐性・DevOps層** | Upgradeability & DevOps | Extension Point、Instance Scan/HealthScan、ATF、ServiceNow SDK・Git統合 |
| **6. 統合・Agentic AI統制層** | Integration & Agentic AI | Remote Tables/Zero Copy、MID Server、Now Assist Trust Guardrail、AI Control Tower、ARB/ADR |

---

## 全25記事インデックス（Day 01 〜 Day 25）

> 💡 **日次公開について**: 各記事のMarkdown原稿（`articles/DayXX.md`）は、Qiitaアドベントカレンダーの公開日（12月1日〜12月25日）に合わせて毎日1記事ずつ本リポジトリへ自動公開されます。
> また、各記事タイトルの頭文字（『【Day XX】』の直後の1文字）をDay 01からDay 25まで繋げると、「**これからのきばんをつくるあーきてくとたちへささぐる**」になります。

| Day | 公開日 | 記事タイトル（公開後にリンクが有効化されます） |
| :--- | :---: | :--- |
| **Day 01** | 12/01 | 【Day 01】これが真のマルチインスタンス：RaptorDB時代におけるWell-Architected宣言 *(公開予定)* |
| **Day 02** | 12/02 | 【Day 02】レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携 *(公開予定)* |
| **Day 03** | 12/03 | 【Day 03】過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界 *(公開予定)* |
| **Day 04** | 12/04 | 【Day 04】ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation *(公開予定)* |
| **Day 05** | 12/05 | 【Day 05】残された検索性をどう守るか：KMF・CLEE暗号化とインデックスのトレードオフ *(公開予定)* |
| **Day 06** | 12/06 | 【Day 06】協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理 *(公開予定)* |
| **Day 07** | 12/07 | 【Day 07】爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計 *(公開予定)* |
| **Day 08** | 12/08 | 【Day 08】ン（ん）十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化 *(公開予定)* |
| **Day 09** | 12/09 | 【Day 09】を（お）かしな重複CIを根絶する：IRE設計と属性優先度原則 *(公開予定)* |
| **Day 10** | 12/10 | 【Day 10】つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線 *(公開予定)* |
| **Day 11** | 12/11 | 【Day 11】クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護 *(公開予定)* |
| **Day 12** | 12/12 | 【Day 12】ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス *(公開予定)* |
| **Day 13** | 12/13 | 【Day 13】あふれるsys_eventを制御する：キュー閉塞防止とProcessing Framework設計 *(公開予定)* |
| **Day 14** | 12/14 | 【Day 14】ー（一）定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価 *(公開予定)* |
| **Day 15** | 12/15 | 【Day 15】機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue *(公開予定)* |
| **Day 16** | 12/16 | 【Day 16】テスト容易性とアップグレード耐性を両立：Scoped App境界とRCAカプセル化 *(公開予定)* |
| **Day 17** | 12/17 | 【Day 17】クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計 *(公開予定)* |
| **Day 18** | 12/18 | 【Day 18】トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する *(公開予定)* |
| **Day 19** | 12/19 | 【Day 19】タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化 *(公開予定)* |
| **Day 20** | 12/20 | 【Day 20】チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略 *(公開予定)* |
| **Day 21** | 12/21 | 【Day 21】変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合 *(公開予定)* |
| **Day 22** | 12/22 | 【Day 22】サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング *(公開予定)* |
| **Day 23** | 12/23 | 【Day 23】サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計 *(公開予定)* |
| **Day 24** | 12/24 | 【Day 24】軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL *(公開予定)* |
| **Day 25** | 12/25 | 【Day 25】ルールを組織に定着させる最終章：Well-Architected全24項目診断とARB・ADR *(公開予定)* |

---

## フィードバック・コントリビューション（Pull Request / Issue）

ServiceNowのファミリーリリース更新に伴うAPI仕様の変化や、現場での新たな知見・エッジケースのフィードバックを歓迎します。

- **Pull Request**: 公開済み記事の誤字脱字の修正、リンク切れの更新、サンプルコードの改善、実務上の注意点の追記などは、各記事ファイル（`articles/DayXX.md`）を直接編集してPull Requestを作成してください。
- **Issue**: 内容に関する改善提案や技術的な指摘は、[Issueテンプレート](../../issues/new/choose)から起票してください。

詳細なガイドラインや執筆ルールについては [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

---

## レビュー・コントリビューター（Special Thanks）

本フレームワークは、ServiceNow Japan CommunityのCTA（Certified Technical Architect）およびシニアエンジニア有志による査読・フィードバックのご協力を得て編纂されています。

- <!-- レビュー協力いただいた方の GitHub / コミュニティ名 をここに順次追加 -->
- *レビュー協力へのご参加は [CONTRIBUTING.md](CONTRIBUTING.md) または事前査読案内をご覧ください。*
