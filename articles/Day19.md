> ◀ [Day 18: トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](https://qiita.com/mucho243/items/9e9b9e5a46b4efa5c18b) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 20: チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](https://qiita.com/mucho243/items/f6f88422bcc444649457) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるリグレッションテスト（回帰テスト）設計の結論は、手動による画面操作確認を排し、プラットフォーム標準のAutomated Test Framework（ATF）を用いて「テストデータの自己完結生成」と「サーバーサイド中心のテストピラミッド」を構築することです。

ATFは、ServiceNowインスタンスの内部データモデルと直結して動作し、テスト実行中に生成された業務トランザクションレコードをテスト完了時に自動的にロールバック（巻き戻し）する機構を備えています[^atf-overview]。さらに、公式のCI/CD REST API（`/api/sn_cicd/testsuite/run`）を通じたパイプラインからの無人実行に対応しています[^cicd-atf-api]。

テスト自動化の設計原則を定めず、手動テストやUI操作偏重のテストケース作成を続けた場合、現場では以下の3つの技術的・運用的な問題が発生します。

- **ファミリーアップグレード時の検証期間の長期化**: 年2回のバージョンアップごとに数千項目の手動テストと画面キャプチャ取得が発生し、検証期間に数ヶ月を要します。
- **UIレイアウト変更に伴うテスト資産の破損**: すべての検証を画面コンポーネント操作（UIステップ）で実装した結果、フォーム配置の軽微な変更でテストが失敗し、保守が困難になります。
- **環境固有データへの依存による実行エラー**: 開発環境上の特定の既存ユーザーや既存レコードのSys IDを直接指定した結果、クローン後や他環境への移行後にテストが動作しなくなります。

本稿では、ATFの3層データモデルと自動ロールバックの物理仕様、保守性を高めるテストピラミッド設計、CI/CD APIによるパイプライン統合、および実務上の注意点を解説します。

## 1. ATFの内部データモデルと自動ロールバック機構の物理仕様

ATFが外部のブラウザ自動化ツール（SeleniumやPlaywright等）と異なる最大の構造的特徴は、インスタンス内部でトランザクション履歴を追跡し、テスト完了後にデータを自動復元できる点にあります[^atf-overview]。

### 1.1 ATFを構成する3層データモデル

ATFのテスト資産は、以下の3つの主要テーブルによって正規化されて管理されています[^atf-overview]。

- **Test Suite（`sys_atf_test_suite`）**: 複数のテストケースや子スイート（Child Test Suites）を階層的に束ねる実行単位です。モジュール単位（ITSM、CSM等）や実行フェーズ単位で編成します。
- **Test（`sys_atf_test`）**: 個別のテストシナリオを定義するエンティティです。テストごとのロールバック有効化フラグや実行制御属性を保持します。
- **Test Step（`sys_atf_step`）**: テスト内の個別の操作手順（レコード作成、ユーザー切り替え、値の検証など）を定義します。各ステップに入力された具体的なパラメータ値は、汎用変数テーブルである `sys_variable_value` に格納されます。

### 1.2 自動ロールバックの対象と除外テーブル仕様

ATFはテスト実行中に記録されたデータベース操作を追跡し、テスト終了時に自動で削除・復元しますが、「すべてのテーブルが100%元の状態に戻る」わけではありません。公式仕様として、監査証跡の保全や外部通信の特性上、ロールバックから明確に除外されるテーブル群（Excluded Tables）が存在します[^atf-excluded-tables]。

| 分類 | ロールバック挙動と対象テーブル例 | アーキテクチャ設計上の考慮点 |
| :--- | :--- | :--- |
| **ロールバック対象（標準業務データ）** | `incident`、`change_request`、`sc_req_item`、`sys_user`、`cmdb_ci` 等の業務トランザクションおよびマスタテーブルはテスト完了時に完全復元されます。 | テスト内で新規作成したテスト用ユーザーやチケットは、後処理ステップを書かなくても自動的に削除されます[^atf-overview]。 |
| **ロールバック除外（監査・履歴・採番）** | `sys_history_line`（履歴明細）、`sys_number_counter`（自動採番カウンタ）、`syslog*`（システムログ）、`cmdb_metric*` 等は復元されません[^atf-excluded-tables]。 | テスト実行のたびにレコード番号（INC0010001等）の採番カウンタはインクリメントされ続け、欠番が発生する仕様を前提とします。 |
| **ロールバック除外（外部通信・メール）** | `ecc_queue`（MID Server通信キュー）、`sys_email`、`sys_email_log`（メール送信キュー）はロールバック対象外です[^atf-excluded-tables]。 | 非本番環境ではメール送信プロパティ（`glide.email.test.user` 等）を制御し、外部への誤送信やMID Serverへの不要な指示を防止します。 |

## 2. 保守性を高めるATFスイートの階層設計原則

ATFの保守コストを最小化し、アップグレード時の破損を防ぐには、UI操作ステップへの過度な依存を避け、サーバーサイド検証を軸とした設計原則を徹底する必要があります[^atf-overview]。

### 2.1 テストピラミッドに基づくServer-Sideステップの優先

テストピラミッドとは、高速で保守性の高い単体・サーバーサイドテストを土台として多数配置し、実行に時間がかかりUI変更で壊れやすいUI/E2Eテストを頂点として最小限に抑える自動テストの階層戦略を指します[^test-pyramid]。

ビジネスロジック（Business Rule、Script Include、ACL、Flow Designer、データポリシー）の検証には、ブラウザレンダリングを伴うUIステップを使用せず、`Record Insert`、`Record Validation`、`Run Server Side Script`、および `Send REST Request` ステップを採用します[^atf-overview]。

サーバーサイドステップはHeadless Browser（Client Test Runner）を起動せずにアプリケーションノード上で直接実行されるため、UIステップと比較して実行速度が約10倍速く、フォームレイアウトの変更によってテストが破損するリスクもありません。UIステップ（`Open a New Form`、`Set Field Values`、`Field State Validation` 等）は、Client ScriptやUI Policyの画面制御を確認する最小限のシナリオに限定します。

### 2.2 データの自己完結生成とデータピル（Data Pill）バインディング

テストケースの独立性（Atomic Test）を担保するため、環境内にあらかじめ存在するユーザーやチケットのSys IDをテストステップに固定値（ハードコード）で指定する手法は禁止します[^atf-overview]。

1. **テストユーザーの動的生成**: テストのステップ1で `Create a User` ステップを実行し、必要なロールやグループを付与した一時ユーザーを動的に生成した上で、同ステップ内の `Impersonate this user` オプションを有効化します。
2. **データピルによる後続ステップへの引き渡し**: 先行ステップで生成されたレコードの参照（例：`{{Step 2: Record Insert.Record}}`）をデータピルとして後続の `Open an Existing Record` や `Record Validation` ステップにバインディングします。

この設計により、クローン直後の環境やデータが空の検証環境であっても、前提データに左右されず100%同じ結果でテストを完走させることができます。

## 3. 公式CI/CD REST APIによるパイプライン自動実行

外部のCI/CDツールやServiceNow DevOpsパイプラインからATFを自動実行する際は、`sn_cicd` スコープで提供される公式のTest Suite実行APIを使用します[^cicd-atf-api]。

```text
[CI/CD Pipeline (GitHub Actions / GitLab CI / Azure DevOps)]
       |
       v
[1. Invoke Test Suite Run API (Async Trigger)]
  POST /api/sn_cicd/testsuite/run?test_suite_sys_id={suite_sys_id}
  Payload (Optional): { "browser_name": "chrome", "os_name": "linux" }
       |  --> Response: Obtain links.progress.id (Progress ID)
       v
[2. Poll Execution Progress]
  GET /api/sn_cicd/progress/{progress_id}
       |  --> Wait until status = "2" (Successful)
       |      (Headless Client Test Runner executes UI tests if included)
       v
[3. Evaluate Test Suite Result (sys_atf_test_suite_result)]
  GET /api/sn_cicd/testsuite/results/{result_id}
  |-- [failed_tests > 0 or error > 0]
  |     --> [Abort Deployment & Rollback] (Regression detected)
  |
  +-- [All Tests Passed]
        --> [Approve Release & Promote to Target Environment]
```

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

ATFの設計と運用における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **テストユーザーの指定** | `Create a User` ステップで必要なロールを持つ一時ユーザーを動的生成し、そのままImpersonateします[^atf-overview]。 | 環境内に存在する特定個人の固定アカウントに対して `Impersonate` を実行し、権限変更や退職時にテストを破損させます。 |
| **テストデータの参照** | テスト内で前提レコードを作成し、データピル（`{{Step X.Record}}`）を用いて後続ステップへ動的に引き渡します。 | 特定の既存インシデント番号やSys IDをハードコードし、クローンやデータ削除のたびにテストを失敗させます。 |
| **検証レイヤーの選択** | BRやACL、Flowの検証は高速で壊れにくいサーバーサイドステップで実装し、UIステップは画面制御の検証に限定します[^atf-overview]。 | すべての業務ロジック確認をブラウザ上のUIクリック操作ステップで作成し、実行時間と保守工数を肥大化させます。 |
| **実行環境の分離** | 開発・検証環境でのみATFの実行を許可し、本番環境ではプロパティによりATF実行を無効化します[^atf-overview]。 | 本番環境でATFを実行し、ロールバック対象外の採番カウンタ進行や `ecc_queue`・監査履歴の生成を引き起こします。 |

## 5. 実務上の注意点・現場のハマりどころ

ATFのテスト実装やCI/CDパイプライン統合において、エンジニアが直面しやすい仕様上の注意点を整理します。

### 5.1 ロールバック除外テーブルによる採番カウンタ進行と外部副作用

第1章で触れた通り、ATFのロールバック機構は業務トランザクション（`incident` 等）を削除しますが、採番管理テーブルである `sys_number_counter` の数値はテスト前の値には戻りません[^atf-excluded-tables]。たとえば、1回のスイート実行で100件のインシデントを作成するテストを回すと、テスト終了後にレコード自体は消えますが、次に作成されるインシデント番号は100番飛んだ数値となります。テスト内で「採番された番号が `INC0010005` と完全一致すること」といった固定文字列アサーションを書くと2回目以降の実行で確実に失敗するため、プレフィックス一致や正規表現、またはレコード参照での検証を行う必要があります。

また、`ecc_queue` や `sys_email` もロールバックされないため、テスト中にMID Server連携やOutbound REST連携が発火する設計になっていると、外部システム側に実データが送信されてしまいます。検証環境では連携先エンドポイントをモックサーバーへ向けるか、ATF実行中は外部送信を抑止する設計が必要です。

### 5.2 CI/CD APIがテストスイート単位の実行のみに対応する仕様制約

外部CI/CDパイプラインからATFを起動する標準API（`POST /api/sn_cicd/testsuite/run`）は、クエリパラメータとして `test_suite_sys_id` または `test_suite_name`（すなわち `sys_atf_test_suite` レコード）の指定のみを受け付けます[^cicd-atf-api]。単一のテストケース（`sys_atf_test`）のSys IDを直接指定して単発実行するエンドポイントは `sn_cicd` のテストスイート実行APIには用意されていません。

そのため、CI/CDパイプラインから自動実行したいテストは、たとえ1件であっても必ず特定の `sys_atf_test_suite`（スモークテスト用スイートやスコープ別スイート等）に所属させておく必要があります。また、UIステップを含むテストスイートを無人で自動実行する場合は、コンテナ環境等でHeadless Browser（Scheduled Client Test Runner）を常時起動させておかないと、ブラウザ待機タイムアウトでスイート全体が失敗する点に注意が必要です。

### 5.3 非同期処理（Flow Designer / Event）検証時のWait条件の設計

Flow Designerの非同期トリガーや `gs.eventQueue()` を介した非同期Business RuleをATFで検証する場合、`Record Insert` ステップの直後に `Record Validation` ステップを配置すると、バックグラウンドワーカーの処理が完了する前にアサーションが走り、タイミング依存の失敗（Flaky Test）が発生します。

非同期処理の結果を検証する際は、`Record Validation` ステップの `Timeout` フィールド（指定秒数の間、条件が満たされるまでポーリング待機する機能）を設定するか、適切な待機ステップを組み込むことで、ワーカーの処理完了を確実に待ち合わせる設計が不可欠です。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、ATFのスイート構造と実行結果を確認する手順は以下の通りです。

1. **Test Suitesの階層構造と実行順序の確認（`sys_atf_test_suite_list.do`）**
   - モジュール: `Automated Test Framework (ATF) > Suites`
   - 確認内容: 親スイートを開き、`Child Test Suites` タブおよび `Test Suite Tests` タブにおいて、複数テストの階層構造と実行順序（`Order`）を確認します。

   ![ATF Test Suite 階層構造と Test Suite Tests 一覧](https://lh3.googleusercontent.com/d/15xN2mVBJbr5mu3uCcLe90QaMlyt03swC)
   *▲ 図6-1：PDI実機における `ATF Test Suite`（`sys_atf_test_suite`）画面。`Test Suite Tests` タブで所属するテストケースと実行順序（`Order`）を束ねて管理します。*

2. **Create a Userステップとデータピルバインディングの確認（`sys_atf_test_list.do`）**
   - モジュール: `Automated Test Framework (ATF) > Tests`
   - 確認内容: テストステップ一覧から `Create a User`（Impersonate有効化）の設定と、後続ステップの入力欄におけるデータピル（`{{Step X: ...}}`）の参照状態を確認します。

   ![ATF Test Steps 一覧（Create a User / Record Insert / Record Validation）](https://lh3.googleusercontent.com/d/1vfj58gFUDHGtJ9yXsSRQwknVhMMeR_k0)
   *▲ 図6-2：サーバーサイド中心の `Test Steps` 構成（`Create a User` → `Record Insert` → `Record Validation`）。UIステップに依存せず高速・安定して業務ロジックを検証できます。*

   ![Record Insert ステップのデータピル参照設定](https://lh3.googleusercontent.com/d/1X1sdWwcUTBQYCAQB2dcpuNcnKMC1U3hA)
   *▲ 図6-3：`Record Insert` ステップにおけるデータピル（`{{Step 1: Create a User.User}}`）のバインディング設定。環境固有の既存データに依存しない自己完結型テストを構成できます。*

3. **Test Resultsとロールバック完了ログ・失敗時画像添付の確認（`sys_atf_test_result_list.do`）**
   - モジュール: `Automated Test Framework (ATF) > Test Results`
   - 確認内容: 実行結果レコードのステータス、実行時間、およびシステムプロパティ `sn_atf.screenshot.mode` に基づきUIステップ失敗時に自動添付されるスクリーンショットを確認します。

   ![ATF Test Results サマリ（Status: Success / Test passed）](https://lh3.googleusercontent.com/d/1XyP25NRIYLu0Fu0toZDvM8mB1WS8M9wN)
   *▲ 図6-4：`Test Result`（`sys_atf_test_result`）の実行サマリ画面。`Status: Success` および実行時間、出力ログを確認できます。*

   ![ATF Test Results の Step Results（全3ステップ Success）](https://lh3.googleusercontent.com/d/1MmmsV373WTtTyHmbaS-BvMCdvRxVgO5U)
   *▲ 図6-5：`Test Result` 下部の `Step Results` 関連リスト。全3ステップが秒単位で正常完了し、テスト終了時に作成データが自動ロールバックされます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 19で解説したATFによるリグレッションテスト自動化の原則は以下の3点に集約されます。

- **サーバーサイド中心のテストピラミッド構築**: ロジックや権限の検証は高速かつUI変更に強いサーバーサイドステップで実装し、UIステップは画面制御の確認に最小化します。
- **前提データの自己完結生成とロールバック除外仕様の把握**: `Create a User` とデータピルによって環境依存を排除し、`sys_number_counter` や `ecc_queue` がロールバック対象外である仕様を前提にアサーションを設計します。
- **テストスイート階層化とCI/CD APIゲート統合**: 単一テストを `sys_atf_test_suite` に体系的に束ね、`/api/sn_cicd/testsuite/run` とHeadless Runnerを連携させてデプロイ・アップグレード検証を自動化します。

:::note info
次回（Day 20 / 12月20日 朝7:00公開予定）は、Update Setの競合や環境間の差分ドリフトを解消する「CI/CDパイプラインとソース管理：App Repo・Git連携とUpdate Setの決別」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 18: トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](https://qiita.com/mucho243/items/9e9b9e5a46b4efa5c18b) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 20: チーム開発を標準化するDevOps実践：ServiceNow SDK・Git統合・同期戦略](https://qiita.com/mucho243/items/f6f88422bcc444649457) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day19.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day19.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^atf-overview]: [ServiceNow Product Docs - Automated Test Framework (ATF) Overview](https://www.servicenow.com/docs/r/application-development/automated-test-framework-atf/atf-landing-page.html)

[^atf-excluded-tables]: [ServiceNow Product Docs - Tables Excluded from ATF Rollback](https://www.servicenow.com/docs/r/application-development/automated-test-framework-atf/atf-excluded-from-rollback.html)

[^cicd-atf-api]: [ServiceNow Developer Site - CI/CD API Test Suite Run Endpoint](https://developer.servicenow.com/dev.do#!/reference/api/xanadu/rest/cicd-api#cicd-POST-testsuite-run)

[^test-pyramid]: [Martin Fowler - Test Pyramid](https://martinfowler.com/bliki/TestPyramid.html)