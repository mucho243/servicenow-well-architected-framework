> ◀ [Day 24: 軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](https://qiita.com/mucho243/items/c4d541d2f9583f386262) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected)

---

## はじめに：結論と本稿の目的

ServiceNowのアーキテクチャ原則を長期的に維持するための結論は、6大領域の自己診断基準を定期監査に組み込み、リリース拒否権（Veto Power）を持つアーキテクチャ審査委員会（ARB）とアーキテクチャ決定記録（ADR）を組織の標準プロセスとして定着させることです。

本連載（Day 01〜Day 24）では、マルチインスタンスの物理構造やRaptorDB、CSDM 5.0、ACLと暗号化、非同期処理、Scoped ApplicationによるOOTB保護、CI/CDと自動テスト、そしてZero Copy連携や自律型AIエージェントの統制まで、技術仕様と設計基準を体系化してきました[^now-create][^ai-agent-war]。

しかし、技術標準を策定しただけでも、日々の開発・運用プロセスで強制力を持つガバナンス体制が存在しない場合、現場では以下の3つの技術的・運用的な課題が再発します。

- **納期優先による設計原則の形骸化**: 個別プロジェクトの短期的なスケジュール要求が優先され、Globalスコープでの直接改修やOOTBスクリプトの上書きが再び増加します。
- **設計判断の背景喪失と属人化**: なぜ特定の連携方式やテーブル構造を選択したのかという記録が残らず、担当者の異動後に不適切な改修が行われて障害を招きます。
- **経年劣化の放置によるアップグレード工数の肥大化**: 四半期ごとの健全性監査が行われない結果、Skipped Changesや低速クエリが蓄積し、年2回のバージョンアップ対応期間が長期化します。

最終回となる本稿では、6大領域を網羅した「ServiceNow Well-Architected自己診断チェックリスト（全24項目）」、ARB（Architecture Review Board）の組織規約、Gitリポジトリと統合したADR（Architecture Decision Records）の運用テンプレート、および実務上の注意点を解説します。

## 1. ServiceNow Well-Architected Frameworkの6大領域（Pillars）

ServiceNow CTA（Certified Technical Architect）の出題領域、HealthScan / Instance Scanの品質指標、Now Createの導入メソドロジー、およびAI Agent Well-Architected Review (2026)を統合した6大アーキテクチャ領域の全体像は以下の通りです[^now-create][^scan-dashboard][^ai-agent-war]。

- **Pillar 1: Platform Core & Database Architecture**: マルチインスタンス構造、RaptorDB HTAPエンジン、セマフォプール制御、Table Rotation、および `sys_audit` の最適化（Day 01, 07, 08, 14, 15）
- **Pillar 2: Data & Service Architecture**: CSDM 5.0の7大ドメイン設計、Service Instance、IRE（Identification and Reconciliation Engine）による名寄せ統合、およびデータライフサイクル管理（Day 02, 09）
- **Pillar 3: Security, Identity & Trust**: ACLの6段階評価順序、Security Data Filters、KMF/CLEE暗号化のインデックス制約、およびマシンID（`web_service_access_only`）のゼロトラスト認証（Day 03, 04, 05, 06）
- **Pillar 4: Performance & Scalability**: `GlideQuery` / `GlideAggregate` によるDB集計、カスタムイベントキュー分離、クライアント通信の非同期化、およびNext Experienceの観測可能性（Day 10, 11, 12, 13）
- **Pillar 5: Upgradeability & Modern DevOps**: Scoped Application境界、Extension PointによるOOTB保護、Instance ScanのCIゲート化、ATF回帰テスト自動化、およびServiceNow SDK / Git統合（Day 16, 17, 18, 19, 20）
- **Pillar 6: Enterprise Integration & Agentic AI**: Remote TablesによるZero Copy参照、MID Serverのクラスタ分離とルーティング、Now AssistのTrust Guardrail、およびAI Control TowerによるKill Switch統制（Day 21, 22, 23, 24）

## 2. ServiceNow Well-Architected 自己診断チェックリスト（全24項目）

本番リリース判定および四半期ごとのアーキテクチャ監査において確認すべき全24項目の診断基準は以下の通りです。

### 2.1 Pillar 1: プラットフォーム基盤＆データベース

1. **ノードとセマフォ保護（Day 01, 07）**: 長時間トランザクションを `sysrule_quota` で遮断し、同期処理からの外部API呼び出しを排除して `Default` / `API_INT` セマフォの枯渇を防いでいるか確認します。
2. **テーブル階層とインデックス上限（Day 08, 15）**: `task` や `cmdb_ci` の単一テーブル継承（TPH）構造において、RDBMSの1テーブルあたり64インデックス上限を意識し、無秩序なカスタムカラム追加を抑制しているか確認します。
3. **監査ログ（`sys_audit`）の肥大化抑止（Day 08）**: 高頻度で更新されるセンサー値やステータスカラムに辞書属性 `no_audit` を設定しているか確認します（監査を再開する際は、`no_audit=false` への書き換えではなく属性文字列自体を削除しているか確認します）。
4. **大容量データのライフサイクル管理（Day 08, 14）**: 肥大化するログテーブルにTable Rotationを構成し、完了から一定期間が経過した業務レコードにData Archiving（`sys_archive`）を適用しているか確認します。

### 2.2 Pillar 2: データモデル＆サービス構成

1. **CSDM 5.0の7大ドメイン準拠（Day 02）**: 全社IT資産がCSDM 5.0の7大ドメインにマッピングされ、`cmdb_ci_service_auto` がService Instanceとして正しく構成されているか確認します。
2. **運用プロセスとCIの紐付け（Day 02）**: インシデントや変更要求の参照先として設計概念のBusiness Application（`cmdb_ci_business_app`）を直接指定せず、稼働実体であるApplication ServiceやService Offeringを指定しているか確認します。
3. **IREによるCMDBデータ完全性（Day 09）**: すべての外部データ取り込み経路（Discovery、Import Set、IntegrationHub ETL）にIRE（Identification and Reconciliation Engine）を適用し、重複CIの生成を防いでいるか確認します。
4. **影響範囲の動的可視化（Day 02）**: Dynamic CI GroupやService Mappingを用いてCI間の依存関係を維持し、インフラ障害時の業務サービス影響範囲を自動特定できるか確認します。

### 2.3 Pillar 3: セキュリティ＆アイデンティティ

1. **ACLスクリプトのクエリ排除（Day 03）**: Access Control（`sys_security_acl`）のスクリプト欄での `new GlideRecord()` 実行を排除し、ロール・セキュリティ属性・ドットウォーク条件式のみで高速に評価しているか確認します。
2. **データ分離方式の適正選定（Day 04）**: 単一企業内の部門間データ秘匿に対してマルチテナント用のDomain Separationを誤用せず、Security Data FiltersやBefore Query Business Ruleを適切に使い分けているか確認します。
3. **暗号化カラムの検索制約と役割分担（Day 05）**: KMF / CLEEで暗号化したカラムではB-Treeインデックスによる前方一致・範囲検索やソートが制限される仕様を踏まえ、アクセス制御層（ACL / SDF）と暗号化層の適用対象を明確に分けているか確認します。
4. **マシンIDの分離とゼロトラスト認証（Day 06）**: 外部連携用アカウントに `web_service_access_only = true`（Machine Identity）を設定し、OAuth 2.0（PKCE）や相互TLS（mTLS）による認証を適用しているか確認します。

### 2.4 Pillar 4: パフォーマンス＆観測可能性

1. **DB集計APIの徹底（Day 11）**: 件数取得における `GlideRecord.getRowCount()` の使用を禁止し、`GlideAggregate` または `GlideQuery.count()` によるデータベース層の集計に統一しているか確認します。
2. **非同期イベントキューの分離（Day 13）**: 大量イベント処理に `sysevent` テーブルのカスタムキュー分離（`gs.eventQueue` 第5引数）と専用ワーカー（`Queue Registration` / `sys_trigger`）を割り当て、標準のデフォルトキューの滞留を防いでいるか確認します。
3. **クライアント通信の非同期化（Day 10, 12）**: Client Script内での同期型 `GlideAjax`（`getXMLWait()`）やコールバックなしの `g_form.getReference()` を排除し、`g_scratchpad` と非同期 `getXMLAnswer()` を使用しているか確認します。
4. **ログ出力先の管理と定点観測（Day 15）**: `gs.log()` 等による `syslog` テーブル肥大化を避け、Slow Queries（`sys_query_pattern`）や `syslog_transaction` の待機時間を継続監視しているか確認します。

### 2.5 Pillar 5: アップグレード耐性＆DevOps

1. **Scoped Applicationによる開発隔離（Day 16）**: 新規のカスタム業務アプリケーションをScoped Applicationとして構築し、Globalスコープへのオブジェクト追加を最小限に抑えているか確認します。
2. **Extension PointによるOOTB保護（Day 17）**: 標準Script Includeの直接編集を避け、`sys_extension_point` やSNC継承パターン（`<Class>SNC` のオーバーライド）によって `sys_update_xml` の競合（Skipped Changes）をゼロに保っているか確認します。
3. **Instance ScanのCIパイプライン統合（Day 18）**: `scan_check_suite` による静的解析をCIパイプラインに組み込み、Critical / High違反を含むコードの本番昇格を自動ブロックしているか確認します。
4. **ATFによる回帰テスト自動化（Day 19）**: 主要な業務フローとカスタムスクリプトに対するATF（Automated Test Framework）テストスイートを整備し、アップグレード検証を自動化しているか確認します。
5. **GitとApp Repoの二層デプロイ（Day 20）**: GitリポジトリをSingle Source of Truthとし、上位環境への反映はApp Repoを介したロールフォワード型デプロイに統一しているか確認します。

### 2.6 Pillar 6: 外部連携＆自律型AI統制

1. **Remote TablesによるZero Copy連携（Day 21）**: 更新を伴わない外部参照データにはRemote Tables（`u_st_` / `<scope>_st_`）を採用し、外部API側での事前フィルタリングによって1,000行上限内で高速に表示しているか確認します。
2. **MID Serverのワークロード分離（Day 22）**: CapabilitiesとIP RangesでDiscoveryとリアルタイムAPIを分離し、JDBC / LDAP等のステートフル処理にはクラスタではなく単一のDedicatedノードを割り当てているか確認します。
3. **生成AIのTrust Guardrailと自律統制（Day 23, 24）**: Now Assist利用時にPII RedactionとAI Search ACL Groundingを有効化し、自律型AIエージェントには `Run as Caller`、AI Control TowerのKill Switch、およびHITL承認ゲートを実装しているか確認します。

## 3. アーキテクチャ審査委員会（ARB）と決定記録（ADR）の運用設計

上記の24項目を組織のルールとして定着させるため、アーキテクチャ審査委員会（ARB）とアーキテクチャ決定記録（ADR）の2つのガバナンス制度を導入します[^arb-guide][^now-create]。

### 3.1 ARBの構成ロールと5大審査トリガー基準

ARB（Architecture Review Board）は、個別プロジェクトの進捗管理（PMO）から独立した技術審査機関として設置します[^arb-guide]。構成メンバーの役割分担は以下の通りです。

- **Platform Owner（プラットフォームオーナー）**: 全社ロードマップの承認、投資対効果（ROI）の評価、およびカスタムテーブル等のライセンス枠の配分を決定します。
- **Lead Technical Architect（CTA / リードアーキテクト）**: 6大領域の設計基準への適合性審査、OOTB代替案の提示、および技術的例外の承認可否を判断します。
- **Security & Compliance Lead（セキュリティリード）**: ACL、Security Data Filters、KMF暗号化、およびAI Guardrailのセキュリティ妥当性を評価します。
- **Platform Operations Lead（運用・インフラリード）**: セマフォ負荷、インデックス設計、MID Serverサイジング、およびアップグレード影響度を検証します。

すべての軽微な変更をARBで審査すると開発速度が低下するため、以下の「5大審査トリガー基準」のいずれかに該当する案件のみ、実装着手前のARB審査を必須とします[^arb-guide]。

1. **新規カスタムテーブルの作成**: ライセンス上のテーブルカウント（Custom Table Guide）を消費する物理テーブルを新設する場合。
2. **GlobalスコープまたはOOTBオブジェクトの直接改変**: Extension Point等では要件を満たせず、標準オブジェクトの直接変更（`sys_update_xml` の上書き）を申請する場合。
3. **高頻度外部連携またはJDBCバッチ接続の新設**: 秒間複数回のAPI呼び出し、またはオンプレミスDBとの大量データ同期を新設する場合。
4. **10万件超の大容量テーブル設計**: 年間レコード増加数が10万件を超えるトランザクションテーブルを追加する場合。
5. **自律型AIエージェントへの更新系ツールのバインド**: データの作成・更新・削除や外部API実行を伴うツールをAIエージェントへ付与する場合。

### 3.2 アーキテクチャ決定記録（ADR）の標準テンプレート

ARBで審査・採択された設計判断は、背景や却下した代替案を含めてADR（Architecture Decision Records）として文書化し、Gitリポジトリ内の `docs/adr/` ディレクトリ等でソースコードとともにバージョン管理します[^now-create]。

> # ADR-021: 購買システムの品目マスタ参照におけるRemote Tablesの採用
> - 作成日: 2026-12-25
> - ステータス: Accepted
> - 起案者: 購買システム連携開発チーム
> - 承認者 (ARB): Lead Technical Architect
>
> ## 1. Context (背景と解決すべき課題)
> 購買システムの品目マスタ（約50万件）をServiceNowの要求画面から参照する必要がある。
> 従来の夜間バッチによる全件インポート方式では、インスタンスのストレージ消費と同期タイムラグが課題となる。
>
> ## 2. Options Considered (検討した代替案)
> - 案A: Scheduled Data Importによる夜間JDBCバッチ同期（物理テーブルへ保存）
> - 案B: Client ScriptからGlideAjax経由で都度REST APIを呼び出して画面項目へセット
> - 案C: Remote Tables（sys_script_vtable / u_st_）を用いたオンデマンドZero Copy参照
>
> ## 3. Decision (採択した決定事項)
> 案Cの「Remote Tables（Zero Copy方式）」を採用し、外部API側でのクエリ絞り込みとセッションキャッシュ（TTL 900秒）を設定する。
>
> ## 4. Rationale (採択理由とWell-Architected基準との整合性)
> - Pillar 6（Day 21）のZero Copy原則に合致し、DB容量とsys_auditの消費をゼロに抑えられる。
> - Custom Table Guide上の免除テーブル（Exempt Table）に該当し、有償テーブル枠を消費しない。
>
> ## 5. Consequences & Trade-offs (生じる制約と運用上の対応)
> - メリット: データ二重保持の排除とリアルタイム参照の達成。
> - 制約と対策: 1回の取得上限（1,000行）があるため、検索条件（品目コード前方一致またはカテゴリ指定）を必須入力とし、外部API失敗時のエラーハンドリングをスクリプト内に実装する。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

アーキテクチャガバナンスと組織運用における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **ARBの権限設計** | ARBに本番リリース拒否権（Veto Power）を付与し、Criticalな規約違反がある場合は昇格を差し戻します[^arb-guide]。 | ARBを単なる助言・報告の場にとどめ、納期を理由としたOOTB直接改変や不適切な実装をそのまま本番通過させます。 |
| **審査対象の選定** | 5大審査トリガー基準を明文化し、リスクの高い設計変更に絞って開発着手前に審査を実施します。 | 審査基準を定めず、全案件を審査してボトルネック化するか、逆に本番リリース直前の事後報告のみで済ませます。 |
| **設計判断の記録管理** | 決定理由とトレードオフをADR（Markdown）に記述し、Gitリポジトリ内でコードと同梱管理します[^now-create]。 | 設計判断の理由をチャットや会議議事録のみに残し、数年後に背景が不明となって設計原則を覆す改修を行います。 |
| **健全性の継続監査** | 四半期ごとにInstance Scan、CMDB Health、Upgrade Centerの指標を計測し、技術的負債を早期に解消します[^scan-dashboard][^cmdb-health]。 | 年2回のファミリーアップグレード直前まで健全性を確認せず、大量のSkipped Changesに直面します。 |

## 5. 実務上の注意点・現場のハマりどころ

ガバナンス体制（ARB・ADR・定期監査）を実際の組織へ導入・定着させる際、直面しやすい3つの運用上の注意点を整理します。

### 5.1 ARBが助言機関にとどまり納期優先で形骸化する問題とVeto（拒否権）の明文化

多くの企業でARBを設置しても機能しなくなる最大の原因は、「事業部門や開発ベンダーからの納期プレッシャーに対して、ARBがリリースを止める権限を持っていないこと」にあります。強制力のないレビューでは、「今回は納期が迫っているためGlobalスコープへの直接実装や同期REST呼び出しを特例で認め、次フェーズでリファクタリングする」という妥協が繰り返され、結果として次フェーズでの改修予算も確保されないまま技術的負債が固定化します。

この形骸化を防ぐには、経営層およびPlatform Ownerの承認のもと、システム変更管理規程（Change Management Policy）の中に「ARBによる承認およびInstance ScanのCritical違反ゼロを本番変更要求（Normal Change）の必須承認条件とし、基準未達の場合はARBがリリース拒否権（Veto Power）を行使できる」と明文化する必要があります[^arb-guide]。また、人の目による事後チェックに頼るのではなく、Day 18で解説したCI/CDパイプライン上の自動ゲートと連動させることが不可欠です。

### 5.2 設計判断の背景が失われる問題とGitリポジトリ内でのADR同梱管理

大規模なエンタープライズ環境では、構築から2〜3年が経過すると初期構築メンバーや担当SIerが入れ替わります。この際、「なぜこの機能は物理テーブルではなくRemote Tableで作られているのか」「なぜこのカラムには `no_audit` が付いているのか」という設計の背景（Why）が共有されていないと、後任のエンジニアが良かれと思って標準テーブルへ作り替えたり、制限を解除してパフォーマンス障害を再発させたりする事象が起きます。

Excelの設計書をファイルサーバーやSharePointに保管する運用では、コードの改修とドキュメントの更新が乖離しやすくなります。ADRはServiceNow SDK（Fluent）やStudioと連携したGitリポジトリのディレクトリ内に配置し、Pull Requestのレビュー時に「コードの変更とADRの記述が一致しているか」を同時に審査する運用とすることで、設計意図の散逸を防止できます。

### 5.3 四半期ごとの自己診断とInstance Scan / CMDB Health / Upgrade Centerの定点監査

アーキテクチャの健全性は一度構築して終わりではなく、日々の運用データ増加や軽微な設定変更によって徐々に変化します。そのため、本稿第2章の24項目チェックリストと併せて、プラットフォーム標準の3つのダッシュボードを四半期ごとに定点監査するサイクルを運用カレンダーに組み込みます[^scan-dashboard][^cmdb-health]。

- **コード品質の定点監査（`scan_dashboard.do`）**: スクリプトのベストプラクティス違反や非推奨APIの使用件数を監視します。
- **データ構造の定点監査（`cmdb_health_dashboard.do`）**: CIの重複（Duplicate）、必須項目欠損、および孤立レコード（Orphan）の割合を監視します。
- **アップグレード耐性の定点監査（`upgrade_center.do`）**: 次期リリース適用時の予測Skipped Changes件数を監視し、OOTB戻し（Revert to Base System）が可能なオブジェクトを定期的に整理します。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または本番・検証環境において、プラットフォーム全体のアーキテクチャ健全性を監査する手順は以下の通りです。

1. **Instance Scan統合ダッシュボードの確認（`All > Instance Scan > Dashboard`）**
   - モジュール: `All > Instance Scan > Dashboard`（Next Experience: `Instance Scan Results Next Experience Dashboard`）
   - 確認内容: 優先度別（Critical / High / Moderate / Low）のFinding件数およびカテゴリ別内訳を確認します（※ダッシュボードは `Scan type = Full scan` かつ `Status = complete` の結果を集計するため、初回は `All > Instance Scan > Checks` から **Execute Full Scan** を実行します）[^scan-dashboard]。

   ![Instance Scan Results Next Experience Dashboard](https://lh3.googleusercontent.com/d/1JU3TBpj13TR4VfMTzKR0LGC2J-E9iFbV)
   *▲ 図6-1：PDI実機における `Instance Scan Results Next Experience Dashboard`。フルスキャン実行後の重要度別Finding件数とカテゴリ別内訳を俯瞰できます。*

2. **CMDB Healthダッシュボードの確認（CMDB Workspace）**
   - モジュール: `All > Workspaces > CMDB Workspace`（または `All > Configuration > CMDB Dashboard > CMDB View`）
   - 確認内容: Completeness（完全性）、Compliance（準拠性）、Correctness（正確性：Duplicate / Orphan / Staleness）の3指標のスコアカードを確認します（※スコアが表示されない場合は、`All > Configuration > CMDB Health > CMDB Health Dashboard Jobs` 配下の各種スコア計算ジョブを実行します）[^cmdb-health]。

   ![CMDB Workspace - Health Dashboard](https://lh3.googleusercontent.com/d/1LQXK1AOPrklLndj5Ya_GZtxLlcyQ_k2B)
   *▲ 図6-2：PDI実機における `CMDB Workspace` の健全性ダッシュボード。Completeness・Compliance・Correctnessの3指標でCMDBデータの品質を定点監査できます。*

3. **Upgrade Centerプレビュー画面の確認（`All > Upgrade Center > Upgrade Preview`）**
   - モジュール: `All > Upgrade Center > Upgrade Preview`
   - 確認内容: 次期ファミリーリリースに対するSkipped Changesの予測件数と、カスタマイズ競合が発生している対象レコード一覧を確認します。

   ![Upgrade Center - Upgrade Preview](https://lh3.googleusercontent.com/d/1BN2uO8i9DLMWvqJdIrT8X11T8gVNgG6x)
   *▲ 図6-3：PDI実機における `Upgrade Center`（`Upgrade Preview`）画面。アップグレード適用前に予測Skipped Changes件数を把握し、技術的負債の解消計画に活用できます。*

## 7. おわりに：全25日間の総括とアーキテクチャ設計の3原則

Day 25で解説したアーキテクチャガバナンスの設計原則は以下の3点に集約されます。

- **6大領域・全24項目による客観的診断**: プラットフォーム基盤、CSDMデータモデル、セキュリティ、パフォーマンス、DevOps、および外部連携・AI統制の6領域を定量的なチェックリストで監査します。
- **Veto権限を持つARBと5大審査トリガーの運用**: リスクの高い設計変更を開発着手前に審査し、規約違反の本番昇格を差し戻す権限を組織規程として確立します。
- **ADRのGit同梱管理と四半期監査サイクルの定着**: 設計判断の背景とトレードオフをコードとともにGitで保全し、標準ダッシュボードを用いた四半期監査で経年劣化を防止します。

:::note info
本連載（Day 01〜Day 25）の各記事タイトルの頭文字（`【Day XX】` の直後の1文字目）を第1回から順番に並べると、「これからのきばんをつくるあーきてくとたちへささぐる（これからの基盤をつくるアーキテクトたちへ捧ぐる）」という25文字の折句（アクロスティック）になっています。
:::

ServiceNowはファミリーリリースごとにRaptorDBやServiceNow SDK、Agentic AIなど新たな技術基盤が追加されますが、マルチインスタンスの物理構造を理解し、標準機能を保護しながら疎結合に設計するというアーキテクチャの本質は変わりません。全25回の記事と検証手順が、エンタープライズ基盤の設計・運用に携わるエンジニアやアーキテクトの皆様の実務において、具体的なリファレンスとして役立てば幸いです。

---

> ◀ [Day 24: 軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](https://qiita.com/mucho243/items/c4d541d2f9583f386262) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected)

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day25.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day25.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^arb-guide]: [ServiceNow Product Docs - Design Review Accelerator and Architecture Governance](https://www.servicenow.com/docs/r/impact/accelerator-and-initiative-list/design-review.html)

[^now-create]: [ServiceNow Product Docs - Architecture Blueprint Accelerator Overview](https://www.servicenow.com/docs/r/impact/accelerator-and-initiative-list/architecture-blueprint.html)

[^scan-dashboard]: [ServiceNow Product Docs - Instance Scan Dashboard and Findings Governance](https://www.servicenow.com/docs/r/platform-administration/instance-scan/hs-landing-page.html)

[^cmdb-health]: [ServiceNow Product Docs - Monitor CMDB Health and Completeness](https://www.servicenow.com/docs/r/servicenow-platform/configuration-management-database-cmdb/t_EnableCMDBHealthDashboardJob.html)

[^ai-agent-war]: [ServiceNow Community - ServiceNow AI Agent Well-Architected Review: A Framework for Production-Ready Agentic Use Cases](https://www.servicenow.com/community/ceg-ai-coe-articles/servicenow-ai-agent-well-architected-review-a-framework-for/ta-p/3519547)