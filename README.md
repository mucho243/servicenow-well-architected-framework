# ServiceNow Well-Architected Framework 25選

ServiceNowプラットフォームの設計原則・非機能要件・ガバナンス基準を体系化した「ServiceNow Well-Architected Framework 25選」（Qiita Advent Calendar 2026 全25日完走版）のリポジトリです。

- **Qiita Advent Calendar 2026（全25記事一覧）**: https://qiita.com/advent-calendar/2026/servicenow-well-architected
- **ServiceNow Community（Japan SNUG まとめ記事）**: https://www.servicenow.com/community/japan-%E6%97%A5%E6%9C%AC-snug/servicenow-well-architected-framework%E3%82%9225%E8%A8%98%E4%BA%8B%E3%81%AB%E3%81%BE%E3%81%A8%E3%82%81%E3%81%A6%E3%81%BF%E3%81%BE%E3%81%97%E3%81%9F/ba-p/3630228

---

## 6大アーキテクチャ領域

| 領域 | 名称 | 主な対象テーマ |
| :--- | :--- | :--- |
| **1. 基盤・データオントロジー層** | Platform & Data Ontology | マルチインスタンス基盤、RaptorDB、CSDM 5.0、Table Rotation、IRE |
| **2. セキュリティ・信頼境界層** | Security & Trust Boundary | ACL評価順序、Security Data Filters vs Domain Separation、KMF/FEE、OAuth 2.0 PKCE/mTLS |
| **3. アプリ設計・コードガバナンス層** | App Design & Code Governance | ビジネスロジック配置、GlideQuery、Configurable Workspace、Scoped Application/RCA |
| **4. スケーラビリティ・非同期処理層** | Scalability & Async Processing | セマフォ・Transaction Quotas、sysevent/Processing Framework、ライセンス管理、観測可能性 |
| **5. アップグレード耐性・DevOps層** | Upgradeability & DevOps | Extension Point、Instance Scan/HealthScan、ATF、ServiceNow SDK・Git統合 |
| **6. 統合・Agentic AI統制層** | Integration & Agentic AI | Remote Tables/Zero Copy、MID Server、Now Assist Trust Guardrail、AI Control Tower、ARB/ADR |

---

## 記事一覧（Day 01 〜 Day 25）

| Day | 公開日 | 記事タイトル |
| :--- | :---: | :--- |
| **Day 01** | 12/01 | [【Day 01】これが真のマルチインスタンス：RaptorDB時代におけるWell-Architected宣言](articles/Day01.md) |
| **Day 02** | 12/02 | [【Day 02】レコード設計が全モジュールを制す：CSDM 5.0による7大ドメイン連携](articles/Day02.md) |
| **Day 03** | 12/03 | [【Day 03】過不足なきレコード認可設計：6段階ACL評価順序とBefore Queryの境界](articles/Day03.md) |
| **Day 04** | 12/04 | [【Day 04】ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](articles/Day04.md) |
| **Day 05** | 12/05 | [【Day 05】残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](articles/Day05.md) |
| **Day 06** | 12/06 | [【Day 06】協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](articles/Day06.md) |
| **Day 07** | 12/07 | [【Day 07】爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](articles/Day07.md) |
| **Day 08** | 12/08 | [【Day 08】ン十年肥大化させないテーブル戦略：Table Rotationとsys_audit最適化](articles/Day08.md) |
| **Day 09** | 12/09 | [【Day 09】おかしな重複CIを根絶する：IRE設計と属性優先度原則](articles/Day09.md) |
| **Day 10** | 12/10 | [【Day 10】つなぐビジネスロジック配置の原則：BR・Script Include・Flowの境界線](articles/Day10.md) |
| **Day 11** | 12/11 | [【Day 11】クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](articles/Day11.md) |
| **Day 12** | 12/12 | [【Day 12】ルックスだけではないWorkspace：Shadow DOMとクライアント性能ガバナンス](articles/Day12.md) |
| **Day 13** | 12/13 | [【Day 13】あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](articles/Day13.md) |
| **Day 14** | 12/14 | [【Day 14】一定期間で回収するFulfiller棚卸し：ライセンス最適化とトランザクション原価](articles/Day14.md) |
| **Day 15** | 12/15 | [【Day 15】機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](articles/Day15.md) |
| **Day 16** | 12/16 | [【Day 16】テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](articles/Day16.md) |
| **Day 17** | 12/17 | [【Day 17】クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](articles/Day17.md) |
| **Day 18** | 12/18 | [【Day 18】トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](articles/Day18.md) |
| **Day 19** | 12/19 | [【Day 19】タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](articles/Day19.md) |
| **Day 20** | 12/20 | [【Day 20】チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](articles/Day20.md) |
| **Day 21** | 12/21 | [【Day 21】変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](articles/Day21.md) |
| **Day 22** | 12/22 | [【Day 22】サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](articles/Day22.md) |
| **Day 23** | 12/23 | [【Day 23】サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](articles/Day23.md) |
| **Day 24** | 12/24 | [【Day 24】軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](articles/Day24.md) |
| **Day 25** | 12/25 | [【Day 25】ルールを組織に定着させる最終章：Well-Architected全24項目診断とARB・ADR](articles/Day25.md) |

---

## フィードバック・改善提案

誤字脱字の修正、新ファミリーリリースに伴う仕様更新、および実務知見の追加提案を歓迎します。

- **Pull Request**: `articles/DayXX.md` を編集してPull Requestを作成してください。
- **Issue**: 改善提案や技術的な指摘は [Issueテンプレート](issues/new/choose) から起票してください。
- **ガイドライン**: 詳細は [CONTRIBUTING.md](CONTRIBUTING.md) を参照してください。

---

## Special Thanks（有識者レビュー）

本連載の公開にあたり、ServiceNow Japan Community の Certified Technical Architect (CTA) 認定資格保有者の皆様より実践的な有識者レビューおよびフィードバックをいただきました。心より御礼申し上げます。
