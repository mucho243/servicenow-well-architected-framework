> ◀ [Day 19: タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](https://qiita.com/mucho243/items/ebd6127fc630e2309c56) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 21: 変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](https://qiita.com/mucho243/items/0197b0ab87a2b59164c8) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるチーム開発とリリース管理の標準化は、Gitリポジトリを単一の信頼できる情報源（Single Source of Truth）とし、ServiceNow Application Repository（App Repo）を配信ハブとする二層デプロイメントモデルの確立が結論となります。

公式のSDLCガイドラインでは、変更管理の主軸を従来のUpdate SetからSource Control（Git）統合およびApp Repoへ移行する方針が定義されています[^source-control-docs]。さらに、ServiceNow SDKと宣言型コード言語であるServiceNow Fluentの導入により、メタデータをTypeScriptベースのコードとして管理できます。CI/CDパイプラインと自動テストハーネス（ATFおよびInstance Scan）を組み合わせることで、ビルドから品質検証、環境昇格までの自律的な検証サイクルが完結します。

一方、手動でのUpdate Set（`sys_update_set`）のエクスポートとインポートに依存した運用を継続した場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **履歴管理の欠落と依存関係の破損**: XMLファイル単位の手動移行では行単位の変更履歴を追跡できず、適用順序の誤りによる外部キーや参照関係の欠損が発生します。
- **並行開発時の上書きリスク**: 複数人の開発者が同一オブジェクトを編集した際、ブランチ分離や事前マージの仕組みがないため、後勝ちでの設定上書きが生じます。
- **移行作業の属人化と環境間の乖離**: 本番リリース時の手動プレビューや競合解決が特定の管理者に属人化し、開発環境と本番環境のデータ・構成の乖離が拡大します。

本稿では、GitとApp Repoによる二層デプロイメントモデル、ServiceNow SDKおよびApp Engine Studio（AES）を用いた開発ガバナンス、System Cloneによる環境同期戦略、および実務上の注意点を解説します。

## 1. GitとApplication Repositoryの二層デプロイメントモデル

ServiceNowのアプリケーションライフサイクル管理（ALM）は、Gitリポジトリ（GitHub、GitLab、Azure Repos等）との双方向同期と、ServiceNow Application Repository（App Repo）を核とした配信モデルで構成されます[^source-control-docs]。

```text
+-----------------------------------------------------------------------------+
|           ServiceNow SDLC: Git + App Repo Two-Tier Pipeline                 |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [Developers (Dev 1 / Dev 2)]                                               |
|   - ServiceNow SDK / ServiceNow IDE (Fluent) / App Engine Studio            |
|         |                                                                   |
|         v  [Source Control (Git) Integration / Two-Way Sync]                |
|  +-----------------------------------------------------------------------+  |
|  | Remote Git Repository (GitHub / GitLab) - Single Source of Truth      |  |
|  |  - Line-level PR Review & CI Static Analysis / Automated Build        |  |
|  +-----------------------------------------------------------------------+  |
|         |                                                                   |
|         v  (Merge Complete & Publish to App Repo)                           |
|  +-----------------------------------------------------------------------+  |
|  | ServiceNow Application Repository (App Repo) - Distribution Hub       |  |
|  +-----------------------------------------------------------------------+  |
|         |                                                                   |
|         +--------------------------------+                                  |
|         v                                v                                  |
|  +-------------------------------+  +------------------------------------+  |
|  | Test / Stage Environment      |  | Prod Environment                   |  |
|  |  - Install from App Repo      |  |  - Install/Update from App Repo    |  |
|  |  - Run Automated ATF Suite    |  |  - Auto-deploy after CR Approval   |  |
|  +-------------------------------+  +------------------------------------+  |
+-----------------------------------------------------------------------------+
```

二層デプロイメントモデルでは、構成管理と環境配信の役割を明確に分離します。

- **Gitリポジトリ（Single Source of Truth）**: すべてのスクリプト、メタデータ、およびServiceNow Fluent定義の原案を管理します。ブランチ戦略に基づく並行開発、Pull Requestによる行単位の差分レビュー、およびコンフリクト解消の主軸として機能します。
- **ServiceNow Application Repository（配信ハブ）**: 上位環境（Test、Stage、Prod）へのデプロイは、Gitから直接ブランチを切り替えるのではなく、App Repoを経由します。開発環境で検証を完了した特定バージョンのアプリケーションパッケージをApp Repoへパブリッシュし、上位環境側でインストールを実行する仕組みです。

従来の手動Update Set運用と、GitおよびApp Repoを統合したSDLCモデルの比較は以下の通りです。

| 比較項目 | 手動Update Set運用 | Source Control (Git) + App Repo統合 |
| :--- | :--- | :--- |
| **バージョン管理** | `sys_update_xml` の断片スナップショット | Gitコミット履歴、タグ、ブランチによる一元管理 |
| **複数人並行開発** | 同一レコード編集時の競合と上書きリスク | Gitブランチ分離とマージによる並行開発 |
| **差分レビュー** | ServiceNow画面上でのXMLプレビュー比較 | Pull Request上での行単位コードレビュー |
| **デプロイ経路** | 管理者が手動でXMLを順次インポート・コミット | CI/CDパイプラインとApp Repoによる自動配信 |
| **切り戻し対応** | バックアウト時の依存関係不整合リスク | Gitリバートと新バージョン再デプロイによるロールフォワード |

## 2. ServiceNow SDK・FluentとApp Engine Studioによる開発統制

ローコード開発者とプロコード開発者が協業する環境では、開発ツールの統合とガバナンスの標準化が必要です。ServiceNowは、ServiceNow SDK（ServiceNow Fluent）とApp Engine Studio（AES）によって開発基盤を体系化しています[^aes-architecture]。

### 2.1 ServiceNow SDKとServiceNow Fluentによる宣言的コード管理

Xanaduリリース以降、コードファーストな開発基盤としてServiceNow SDKとServiceNow Fluent（旧称：メタデータコード化言語）、およびWebベースのVisual Studio Code環境であるServiceNow IDEが提供されています。

ServiceNow Fluentを用いることで、テーブル定義、Business Rule、Access Control（ACL）、スクリプト等をTypeScriptライクな宣言的構文で記述できます。GUI（StudioやAES）で変更したメタデータとFluentコードは双方向同期（Two-Way Sync）されるため、ローコード開発の生産性とGitベースの厳格なコードレビューを両立できます。

### 2.2 App Engine Studio（AES）とAEMCによる階層化ガバナンス

業務部門の市民開発者が参加するプロジェクトでは、App Engine Studio（AES）とApp Engine Management Center（AEMC）を組み合わせて統制を行います[^aes-architecture]。

- **承認済みテンプレートの適用**: データモデル、ロール権限、セキュリティ設定があらかじめ構成されたテンプレートからのみ新規アプリケーション作成を許可します。
- **デプロイ申請パイプラインの自動化**: 開発者がAES画面からデプロイ申請を実行すると、AEMC上の審査ワークフローが起動します。CI/CD Spokeを介してInstance ScanとATFが自動実行され、基準を満たしたパッケージのみが上位環境へ昇格します。
- **App Engine Management Center（AEMC）による一元監視**: 組織全体で開発・稼働しているカスタムアプリケーションの数、パイプラインの進行状況、およびライセンス消費状況を単一のダッシュボードで把握できます。

## 3. インスタンス同期戦略：System CloneとData Masking

開発環境（Dev）や検証環境（Test）の構成が本番環境（Prod）と乖離していると、テストハーネスによる事前検証の信頼性が損なわれます。環境間の整合性を維持するため、System CloneとData Maskingを用いた定期的なインスタンス同期を設計します[^clone-engine-docs]。

1. **定期クローンのスケジュール化**: 四半期またはリリースサイクルごとに、本番環境から下位環境へデータベースを複製するクローンスケジュールを設定します。環境間のスキーマやマスタデータの差分を定期的に解消することが目的です。
2. **データ除外（Data Exclusion）の定義**: `clone_data_exclude` テーブルを使用し、クローン時にコピー対象から除外して空にするテーブルを指定します。大容量のシステムログや監査データ（`syslog` 等）を除外することで、クローン所要時間を短縮できます。
3. **データ保持（Data Preserver）の定義**: `clone_data_preserver` テーブルを使用し、クローン先の下位環境で上書きせずに維持する環境固有設定を指定します。外部連携の接続先URL（`sys_connection`）、MID Server設定（`ecc_agent`）、およびSSO認証設定などが対象となります。
4. **Data Maskingによる機密データの匿名化**: 本番データを開発環境へ複製する際は、クローン完了直後にData Maskingを自動実行する構成とします。個人情報（PII）や機密データをダミー値へ不可逆置換し、個人情報保護法やGDPR等のコンプライアンス要件を満たします。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

DevOpsパイプラインとインスタンス同期における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **アプリケーション境界** | 新規開発はScoped Applicationとして作成し、Gitリポジトリと連携してソースコード管理を行います[^source-control-docs]。 | すべての新規要件をGlobalスコープで実装し、手動のUpdate Set（`sys_update_set`）で管理します。 |
| **ブランチ戦略** | `main`（本番相当）、`develop`（統合検証用）、`feature/*`（機能開発用）にブランチを分離し、Pull Request経由でマージします。 | 複数の開発者が単一の共有ブランチへ直接コミットし、コードレビューなしでApp Repoへパブリッシュします。 |
| **上位環境への配信** | 検証済みのScoped ApplicationをApp Repoへパブリッシュし、CI/CDパイプライン経由でTest・Prod環境へインストールします[^source-control-docs]。 | 本番環境でGitリポジトリへ直接接続し、ブランチの切り替え（Switch Branch）によって本番反映を行います。 |
| **仕掛かりコードの保護** | クローン実行前にすべての変更をリモートGitリポジトリへCommit & Pushし、クローン後に再インポートします[^clone-engine-docs]。 | `clone_data_preserver` に `sys_update_xml` や開発中のスクリプトテーブルを指定してクローンを実行します。 |

## 5. 実務上の注意点・現場のハマりどころ

ServiceNow SDKやGit統合、およびSystem Cloneを実務で運用する際、エンジニアが直面しやすい6つの技術的注意点を整理します。

### 5.1 ChoiceフィールドのUI設定とメタデータ管理

テーブルの選択肢（Choice）フィールドを構成する際、フォームデザイナーやリスト編集での設定方法によって、生成されるメタデータの格納先（`sys_choice` または `sys_documentation`）が異なります。Git管理下のScoped Applicationでは、Choiceセットが対象スコープのパッケージに正しく含まれているかをStudioやFluent定義上で確認する必要があります。Globalテーブルの既存フィールドにScoped Applicationから選択肢を追加する場合、スコープ境界の制約によりデプロイ後に選択肢が画面表示されない事象が起きやすいため、事前に検証環境での描画確認が不可欠です。

### 5.2 参照テーブルにおけるDisplay属性の明示的指定

カスタムテーブルを作成した際、どのカラムを表示名（Display Value）として使用するかを決定する `display = true` 属性（`sys_dictionary`）の明示的な設定漏れが頻発します。ServiceNowは `name` や `u_name` などのカラムが存在すると自動的にDisplay列として推論しますが、該当する命名のカラムが存在しない場合、参照フィールド（Reference）から対象テーブルを選択した際に画面上に `sys_id` や空白が表示される原因となります。FluentコードまたはDictionary設定において、必ず単一の識別用カラムにDisplay属性を明示します。

### 5.3 ServiceNow SDK & Fluentビルド時のNode.jsヒープメモリ枯渇

大規模なScoped ApplicationをServiceNow SDK（`@servicenow/sdk`）およびFluentで管理する場合、メタデータとTypeScript AST（抽象構文木）のコンパイル処理でローカルまたはCIランナー上のNode.jsプロセスが大量のメモリを消費します。標準のV8ヒープ上限のまま `now-sdk build` を実行すると、`JavaScript heap out of memory` エラーでビルドが異常終了するケースがあります。対策として、プロジェクトルートの `.npmrc` またはCIパイプラインの環境変数に `node-options=--max-old-space-size=4096`（必要に応じて `8192`）を明示的に設定します。

### 5.4 クロススコープアクセス時の宣言的AbortとRCA設定

Scoped Applicationから他スコープやGlobalスコープのテーブル・Script Includeを呼び出す際、実行時の権限不足（Restricted Caller Access: RCAやCross-Scope Privilegeの未承認）により、トランザクションが宣言的に中断（Abort）される事象が発生します。開発環境では管理者が画面操作で都度承認して動作していた処理でも、承認レコード（`sys_scope_privilege` および `sys_restricted_caller_access`）がGitコミットに含まれていない場合、本番デプロイ直後に処理が停止します。外部スコープへのアクセス権限レコードは、必ずアプリケーションのソース管理対象に含める設計が必要です。

### 5.5 破壊的スキーマ変更の不可逆性とロールフォワード型設計

テーブルのカラム削除やデータ型変更（文字列から整数への変更など）といった破壊的なデータベース変更は、Git上でコミットをリバート（Revert）して前バージョンのパッケージを再デプロイしても、上位環境の物理データベース上で自動復元されません。ServiceNowのApp Repoデプロイはデータ消失を防ぐため、既存カラムの物理削除や型縮小を自動的にロールバックしない仕様となっています。したがって、スキーマ変更を伴う改修では、旧カラムを残したまま新カラムを追加し、段階的にデータ移行スクリプトを適用する「ロールフォワード型設計」を標準とします。

### 5.6 clone_data_preserverに仕掛かりコードを含めるリスク

System Cloneの実行時、開発環境で作業中のUpdate Set（`sys_update_set`、`sys_update_xml`）やスクリプトテーブル（`sys_script`、`sys_script_include` 等）を `clone_data_preserver` に登録して保持しようとする設計は避ける必要があります[^clone-engine-docs]。本番環境から複製された新しいテーブルスキーマや辞書定義の上に、古いスキーマを前提とした仕掛かりコードが残存すると、参照整合性の破損やプラットフォーム動作不良を引き起こします。`clone_data_preserver` は接続先URLやMID Server等の環境固有設定のみに限定し、開発中のコードは必ずクローン前にGitリポジトリへPushして退避させます。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、Git統合とクローン設定を確認する手順は以下の通りです。

1. **Source Control接続画面の確認（Studio / `sys_repo_config.list`）**
   - モジュール: `System Applications > Studio`（または旧Studio `/$studio.do`）および `sys_repo_config.list`
   - 確認内容: 任意のScoped Applicationを開き、`Source Control > Link to Source Control` からGitリポジトリURL、Credential Alias、およびブランチ設定ダイアログを確認し、リンク後に `sys_repo_config`（Repository Configurations）へ登録されることを確認します。

   ![Studio の Link to Source Control ダイアログ（Git URL / Credential / Branch）](https://lh3.googleusercontent.com/d/1RJLBbLL8p-cEJSXjJ1d80uNcnJazkOxK?v=2)
   *▲ 図6-1：PDI実機（Studio）における `Link to Source Control` ダイアログ。GitリポジトリURL、Credential、および初期ブランチ名を指定してScoped Applicationをソース管理へ接続します。*

   ![Repository Configurations（sys_repo_config）への登録状態](https://lh3.googleusercontent.com/d/1_5SN8Sye5u7FKfxrcGx_5L__V2Q58Aj0?v=2)
   *▲ 図6-2：Git連携完了後に生成される `Repository Configurations`（`sys_repo_config.list`）レコード。対象アプリケーションとリモートリポジトリURLの紐付けが管理されます。*

2. **変更差分のコミット画面の確認（新 ServiceNow Studio）**
   - モジュール: `All > System Applications > Studio`（左サイドバー Source Control アイコン > `CHANGES` ペイン）
   - 確認内容: リニューアル後の ServiceNow Studio（Fluent対応）において、変更されたメタデータ・SDKファイル一覧（`Staged Changes`）、コミットメッセージ入力欄、および `Push` / `Pull` / `Branch` 操作メニューを確認します。

   ![新 ServiceNow Studio の Source Control（CHANGES / Staged Changes / Push）画面](https://lh3.googleusercontent.com/d/17M8AN9Ru1ER_kUBeqJI0Cc6hPTi8Vd7R?v=2)
   *▲ 図6-3：新 `ServiceNow Studio` の `Source Control`（`CHANGES` ペイン）画面。変更されたメタデータやFluent定義をステージングし、Gitリポジトリへ直接Commit / Pushできます。*

3. **System Cloneの保持・除外設定の確認（`clone_data_preserver_list.do` / `clone_data_exclude_list.do`）**
   - モジュール: `System Clone > Preserve Data` および `System Clone > Exclude Tables`
   - 確認内容: 標準で定義されている `clone_data_preserver` と `clone_data_exclude` の対象テーブルおよび条件式を確認します（PDI単体ではクローン実行自体は制限されているため、定義構成の確認を行います）。

   ![Clone Data Preservers（clone_data_preserver）一覧](https://lh3.googleusercontent.com/d/16YQ_Wbt4su0z9oy1knr_4b3lFOeyYtrV)
   *▲ 図6-4：PDI実機における `Clone Data Preservers`（`clone_data_preserver.list`）画面。クローン先の下位環境で上書きせず保護する環境固有設定テーブルと条件が定義されています。*

   ![Clone Exclude Tables（clone_data_exclude）一覧](https://lh3.googleusercontent.com/d/1MJSnyReHqhUaGy84ZSHpLJwEXj5mX2RV)
   *▲ 図6-5：PDI実機における `Clone Exclude Tables`（`clone_data_exclude.list`）画面。大容量ログテーブル等をクローン対象から除外して所要時間を短縮します。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 20で解説したDevOps実践とインスタンス同期戦略の設計原則は以下の3点に集約されます。

- **GitとApp Repoの二層分離**: ソースコードの真実の源泉（SoT）をGitリポジトリに集約し、上位環境への反映はApp RepoとCI/CDパイプライン経由の自動配信に統一します。
- **ServiceNow SDKとAESによる開発統制**: Fluentによる宣言的コード管理とAESの承認テンプレートを活用し、開発生産性とプラットフォーム品質基準を両立します。
- **安全なクローン同期とロールフォワード運用**: 破壊的スキーマ変更にはロールフォワード型設計を適用し、クローン時の仕掛かりコードは `clone_data_preserver` ではなくGitへの退避によって保護します。

:::note info
次回（Day 21 / 12月21日 朝7:00公開予定）は、外部システムとのデータ統合を最適化する「Remote TablesとKafka統合によるZero Copy連携」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 19: タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](https://qiita.com/mucho243/items/ebd6127fc630e2309c56) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 21: 変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](https://qiita.com/mucho243/items/0197b0ab87a2b59164c8) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day20.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day20.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^source-control-docs]: [ServiceNow Product Docs - Source Control Integration](https://www.servicenow.com/docs/r/application-development/servicenow-studio-classic/source-control-integration.html)

[^aes-architecture]: [ServiceNow Product Docs - App Engine Management Center (AEMC) Architecture](https://www.servicenow.com/docs/r/application-development/app-engine-management-center/app-engine-management-center.html)

[^clone-engine-docs]: [ServiceNow Product Docs - System Clone and Data Preservation](https://www.servicenow.com/docs/r/platform-administration/data-preservation.html)