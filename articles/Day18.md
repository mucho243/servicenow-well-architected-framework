> ◀ [Day 17: クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](https://qiita.com/mucho243/items/3d54e5588da9378bd00f) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 19: タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](https://qiita.com/mucho243/items/ebd6127fc630e2309c56) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるコード品質管理の結論は、年1〜2回の定期診断（HealthScan）による事後把握ではなく、プラットフォーム標準の静的解析エンジン「Instance Scan」をCI/CDパイプラインに統合し、規約違反のコードをデプロイ段階で機械的に遮断する仕組みの構築です。

Instance Scanは、インスタンス内のテーブル定義、スクリプトの抽象構文木（AST）、および設定メタデータを直接走査して違反レコード（`scan_finding`）を抽出するネイティブ機能であり、REST API（`sn_cicd`）を通じた外部からの自動実行に対応しています[^instance-scan-overview][^cicd-scan-gate]。

継続的な静的解析ゲートを持たず、手動のコードレビューや定期レポートのみに依存した場合、現場では以下の3つの技術的・運用的な問題が発生します。

- **本番稼働後の改修に伴う手戻り工数の増大**: 非推奨APIの使用やOOTBの直接上書きが本番リリース後に発覚した場合、関連機能の再設計と回帰テストに多大な工数を要します。
- **属人的なレビューによる品質基準のばらつき**: レビュアーのスキルや稼働状況によってアンチパターンの見落としが発生し、複数ベンダー間での実装品質が均一化されません。
- **指摘事項の形骸化と負債の累積**: 定期診断で数百件の違反が検出されても、通常開発の優先度に押されて是正が先送りされ、アップグレード時間や性能の悪化が進行します。

本稿では、Instance Scanの4大コンポーネント構造、Rhino ASTを用いたCustom Checksの実装、CI/CDパイプラインへの品質ゲート統合、および実務上の注意点を解説します。

## 1. Instance Scanのアーキテクチャと4大コンポーネント

Instance Scanは、インスタンス上の設定レコードとスクリプトを静的解析するプラットフォーム標準の検査基盤です[^instance-scan-overview][^healthscan-vs-instance-scan]。エンジンは以下の4つの主要テーブル群によって構成されています。

| コンポーネント | 対象テーブル | アーキテクチャ上の役割と種別 |
| :--- | :--- | :--- |
| **1. Check（検査ルール）** | `scan_check` | 個別の検証ロジックを定義する最小単位です。Table Check、Column Type Check、Script Only Check、Linter Checkの4種別が存在します[^instance-scan-overview]。 |
| **2. Suite（検査スイート）** | `scan_check_suite` | 複数のCheckを目的に応じて束ねた実行単位です。中間テーブル `scan_check_suite_check` により多対多で関連付けられます。 |
| **3. Target（検査対象）** | `scan_target` | スキャンの走査範囲（インスタンス全体、特定のScoped Application、特定のUpdate Setなど）を指定します。 |
| **4. Finding（検出結果）** | `scan_finding` | 実行結果（`scan_result`）に紐づく違反レコード、重要度（Critical / High / Medium / Low）、および該当箇所を保持します。 |

また、ServiceNow社が提供するクラウド診断サービス「HealthScan」との役割分担を明確にしておく必要があります[^healthscan-vs-instance-scan]。HealthScanがベンチマーク比較を含む「定期的な全体俯瞰評価」であるのに対し、Instance Scanは組織固有の設計規約を実装して「日々のコミットやデプロイごとに自動実行するCI品質ゲート」として機能します。

## 2. 独自のアーキテクチャ規約を強制するCustom Checksの設計

Instance Scanでは、標準提供されるルールに加えて、組織固有のアーキテクチャ規約（例：`getRowCount()` の禁止、`gs.print()` の禁止、ハードコードされたSys IDの検出など）をCustom Checkとして定義できます[^custom-checks-docs]。

### 2.1 4種類のCheckタイプの選択基準

検証したい対象の性質に応じて、以下の4タイプから最適なCheck種別を選択します[^custom-checks-docs]。

- **Table Check（`scan_table_check`）**: 特定テーブルのレコード属性を条件ビルダまたはスクリプトで検査します（例：`active = true` かつ条件が空のBusiness Ruleの検出）。
- **Column Type Check（`scan_column_type_check`）**: 全テーブルの特定データ型カラム（例：`script` 型や `xml` 型、HTML型）を横断的に走査し、パターン違反を検出します。
- **Linter Check（`scan_linter_check`）**: スクリプトをRhinoエンジンのAST（抽象構文木）にパースし、コメントアウトされたコードに誤反応することなく構文構造を精密に検査します。
- **Script Only Check（`scan_script_only_check`）**: 特定のテーブルレコードに依存しないシステム全体の構成（例：特定システムプロパティの設定値検証など）をスクリプトで検査します。

### 2.2 Rhino ASTを用いたLinter Checkの実装例

文字列の正規表現検索（Column Type Check）では、コメント内の記述にも反応して誤検知（False Positive）が発生する場合があります。Linter Checkを使用すると、実際の関数呼び出しノード（`CALL`）のみを正確に特定できます。以下は `getRowCount()` メソッドの呼び出しを検出する実装例です。

```javascript
// Custom Linter Check (scan_linter_check): Rhino AST を用いた getRowCount() 呼び出しの検出
(function(engine) {
    engine.rootNode.visit(function(node) {
        // 関数・メソッド呼び出し (CALL) ノードであるかを判定
        if (node.getTypeName() === 'CALL') {
            var targetNode = node.getTarget();
            // オブジェクトのプロパティ参照 (GETPROP) かつ識別子が getRowCount であるかを判定
            if (targetNode && targetNode.getTypeName() === 'GETPROP') {
                var propertyNode = targetNode.getProperty();
                if (propertyNode &&
                    propertyNode.getTypeName() === 'NAME' &&
                    propertyNode.getNameIdentifier() === 'getRowCount') {
                    // 違反箇所のASTノードを指定して Finding カウントを加算
                    engine.finding.incrementWithNode(node);
                }
            }
        }
    });
})(engine);
```

## 3. CI/CDパイプラインへの品質ゲート（Scan Gate）統合

策定したCheckルールを形骸化させないための仕組みが、CI/CDパイプライン（GitHub Actions、GitLab CI、Azure DevOps等）とServiceNow標準のCI/CD REST API（`sn_cicd`）を連携させた品質ゲートの自動化です[^cicd-scan-gate]。

```text
[開発環境 (Dev)]
  開発者が Scoped Application または Update Set の変更を完了
       │
       ▼
【1. CI/CDパイプラインから Instance Scan API を非同期起動】
  POST /api/sn_cicd/instance_scan/suite_scan/{suite_sys_id}/scoped_apps
  Payload: { "app_scope_sys_ids": ["<app_sys_id>"] }
       │  ──▶ レスポンス内の links.progress.id (Progress ID) を取得
       ▼
【2. スキャン実行進捗のポーリング待機】
  GET /api/sn_cicd/instance_scan/result/{progress_id}
       │  ──▶ status = "2" (Successful / Completed) になるまで数秒おきに確認
       ▼
【3. 検出結果 (scan_finding) の機械判定】
  完了した scan_result に紐づく未ミュート (muted = false) の Finding を集計
  ├─ [Priority 1 (Critical) または Priority 2 (High) が 1件以上存在]
  │     ──▶ 【パイプラインを即時失敗 (Exit Code 1)】 (上位環境への昇格を遮断)
  │
  └─ [Critical / High の違反が 0件 (PASS)]
        ──▶ 【検証環境 (Test) への自動デプロイステップへ進行】
```

インスタンス全体を毎回フルスキャンすると数分から数十分を要するため、CI/CDゲートでは対象スコープ（`/scoped_apps`）または対象Update Set（`/update_sets`）にターゲットを限定した差分スキャンAPIを呼び出します[^cicd-scan-gate]。これにより、数十秒以内でゲート判定を完了させることができます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

Instance Scanの設計とCI運用における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **スキャン実行タイミング** | Update Setの完了時やCI/CDパイプラインの昇格時に差分スキャンを自動実行し、違反を即時遮断します[^cicd-scan-gate]。 | 年1回のフルスキャンやリリース直前の手動実行のみに頼り、大量の違反を後から発見します。 |
| **スクリプト検査手法** | 構文解析が必要なルールにはLinter Check（Rhino AST）を採用し、コメントへの誤検知を排除します[^custom-checks-docs]。 | すべてのスクリプト検査を単純な文字列一致（`CONTAINS`）で実装し、コメント行での誤検知を多発させます。 |
| **例外（Mute）管理** | やむを得ない例外には `scan_mute_rule` を用いて承認理由と有効期限を記録し、定期的に棚卸しします。 | 違反が出た際にCheck自体を無効化（`active = false`）するか、理由を記録せずに放置します。 |
| **障害再発防止** | 本番で発生した性能遅延や不具合のパターンをCustom Check化し、同一原因の再発を機械的に防止します。 | 再発防止策をWikiやExcelのコーディング規約文書に追記するだけで終わらせ、実装検査を行いません。 |

## 5. 実務上の注意点・現場のハマりどころ

Custom Checkの実装やCI/CD API連携において、エンジニアが直面しやすい仕様上の注意点を整理します。

### 5.1 Linter CheckにおけるFindingメッセージ定義場所の仕様

`scan_linter_check` のスクリプト内で `engine.finding.incrementWithNode(node)` を呼び出す際、スクリプトの引数として動的なエラーメッセージ文字列を渡すことはできません。Instance Scanの仕様上、検出時に出力されるメッセージや修正手順は、スクリプト内ではなく `scan_check`（または `scan_linter_check`）レコード側のフォームフィールド（`Short description`、`Description`、`Resolution details`）に定義された静的テキストが使用されます[^custom-checks-docs]。

そのため、1つのLinter Checkの中に複数の異なるアンチパターン検出ロジックを詰め込むと、どの違反に該当したのかがFinding画面から判別しづらくなります。「1つのCheckレコードにつき1つの明確な規約違反のみを検証する（単一責任の原則）」粒度でCheckを分割して設計する必要があります。

### 5.2 CI/CD API実行時のロール要件と非同期ポーリング制御

外部のCIランナーから `/api/sn_cicd/instance_scan/...` エンドポイントを呼び出す際、連携用サービスアカウントには `sn_cicd.sys_ci_automation` ロール（または `admin` ロール）が付与されている必要があります[^cicd-scan-gate]。権限が不足している場合はHTTP 403エラーとなります。

また、CI/CD APIの起動リクエスト（POST）はスキャンの完了を待たずに即座にHTTP 200（または202）と `progress_id` を返却する非同期設計となっています。POSTの成功ステータスだけを見て「スキャン合格」と判定してしまうパイプラインの実装ミスに注意が必要です。必ず返却された `links.progress.url`（`/api/sn_cicd/progress/{progress_id}` または `/result/{progress_id}`）をポーリングし、`status` が `2`（Successful）に遷移したことを確認した上で、生成された `scan_finding` の件数をTable API等で検証する2段階の制御を実装します。

### 5.3 既存レガシー資産に対する `scan_mute_rule` の例外統制

稼働から数年が経過したインスタンスにInstance ScanのCIゲートを導入すると、過去に作られた既存のコードが違反として検出され、軽微な修正デプロイまでブロックされる事象が発生します。

このような場合は、Checkの重要度を下げるのではなく、`scan_mute_rule`（ミュートルール）テーブルを活用します。特定の既存レコードと特定のCheckの組み合わせに対してミュートルールを作成すると、該当のFindingには `muted = true` フラグが付与されます。CIゲートの判定クエリを `muted = false ^ check.priority IN 1,2` と定義しておくことで、承認済みの既存レガシー箇所をブロック対象から除外しつつ、新規作成コードに対しては厳格なゲート基準を維持できます。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、Instance Scanの構成と検査結果を確認する手順は以下の通りです。

1. **Scan Suitesと紐づくChecks一覧の確認（`scan_check_suite_list.do`）**
   - モジュール: `Instance Scan > Suites`
   - 確認内容: 標準のスイート（PDI環境では例として `Access Auditor` スイート等）を開き、関連リスト（`scan_check_suite_check`）に登録されているCheckの一覧とカテゴリ分類を確認します。

   ![Suite - Access Auditor 画面](https://lh3.googleusercontent.com/d/1WmnBs9krRz0HwC_pcxv5qJr_FpF8VxcA?v=2)
   *▲ 図6-1：PDI実機における `Scan Suite`（`Access Auditor`）の定義画面。複数の `Scan Checks` を目的別のスイートとして束ねて管理する構造を確認できます。*

2. **Check定義とスクリプトの確認（`scan_check_list.do`）**
   - モジュール: `Instance Scan > Checks`
   - 確認内容: `Column Type Check`（例：`Deprecated API: GlideEncrypter usages in Script fields`）や `Linter Check` のレコードを開き、`Resolution details` フィールドの記述と `Run Condition` / `Script` 欄の検査ロジックを確認します（※初期状態のPDIでは `Linter Check` レコードが存在しない場合があるため、`Column Type Check` 等で構造を確認できます）。

   ![Column Type Check 定義画面（Deprecated API: GlideEncrypter）](https://lh3.googleusercontent.com/d/1lGmoH73Se9mNokfVfZaqA_yxgJPjof5b?v=2)
   *▲ 図6-2：PDI実機における `Column Type Check`（`Deprecated API: GlideEncrypter usages in Script fields`）の定義画面。検査対象のカラム型（`Column type: Script`）と、静的解析を実行する `Script` ロジックが定義されています。*

3. **Point Scan実行とScan Results / Findingsの詳細確認（`scan_result_list.do` / `scan_finding_list.do`）**
   - モジュール: 対象レコード（例：`Script Include`）の関連リンク `Run Point Scan`、または `Instance Scan > Results`
   - 確認内容: 非推奨API（`new GlideEncrypter()` 等）を含むスクリプトに対して `Run Point Scan` を実行し、生成された `Scan Result`（`SR00000011` 等）の `Scan Findings` タブに違反レコード（`Source`、`Check`）が検出されることを確認します。

   ![Script Include からの Run Point Scan 実行](https://lh3.googleusercontent.com/d/13QU-AEGCo4vwbDVCD09_ktL73MKdkfs4?v=2)
   *▲ 図6-3：検証用 `Script Include`（`DemoBadPracticeScript`）からの `Run Point Scan` 実行画面。単一レコードに対してその場で静的解析を実行できます。*

   ![Scan Result（SR00000011）の Scan Findings 検出結果](https://lh3.googleusercontent.com/d/1tyhJV0xZAj5ljFVCAVMUGKn8_RVbWPB8?v=2)
   *▲ 図6-4：`Scan Result`（`SR00000011`）の `Scan Findings` 関連リスト。非推奨APIの使用箇所が違反レコード（`Finding`）として自動検出・記録されていることを確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 18で解説したInstance Scanによる継続的静的解析の原則は以下の3点に集約されます。

- **シフトレフトによるコミット時検知**: 定期診断での事後対応ではなく、開発段階およびCI/CD昇格時の差分スキャンによって技術的負債の混入を未然に防ぎます。
- **組織固有規約のCustom Check化**: 標準ルールに加え、性能・セキュリティ・OOTB保護に関する自社の設計基準をLinter CheckやTable Checkとしてコード化します。
- **CI/CDゲートとミュートルールの組み合わせ運用**: Critical/High違反ゼロを自動昇格の条件としつつ、既存資産には `scan_mute_rule` を用いた期限付きの例外統制を適用します。

:::note info
次回（Day 19 / 12月19日 朝7:00公開予定）は、アップグレード検証とリリースサイクルを高速化する「タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 17: クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](https://qiita.com/mucho243/items/3d54e5588da9378bd00f) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 19: タスクを自動検証するATF設計：リグレッションテスト自動化によるリリース高速化](https://qiita.com/mucho243/items/ebd6127fc630e2309c56) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day18.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day18.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^instance-scan-overview]: [ServiceNow Product Docs - Instance Scan Overview](https://www.servicenow.com/docs/r/platform-administration/instance-scan/hs-landing-page.html)

[^healthscan-vs-instance-scan]: [ServiceNow Product Docs - HealthScan](https://www.servicenow.com/docs/r/impact/healthscan.html)

[^custom-checks-docs]: [ServiceNow Product Docs - Health Checks and Custom Scan Checks](https://www.servicenow.com/docs/r/platform-administration/instance-scan/hs-intro-health-check.html)

[^cicd-scan-gate]: [ServiceNow Developer Site - CI/CD REST API Reference (Scan Integration)](https://developer.servicenow.com/dev.do#!/reference/api/xanadu/rest/cicd-api)