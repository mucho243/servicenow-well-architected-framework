> ◀ [Day 09: おかしな重複CIを根絶する：IRE設計と属性優先度原則](https://qiita.com/mucho243/items/20db9fc39bc8c7ac25d7) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 11: クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](https://qiita.com/mucho243/items/ef94af6f094c7c1a49e2) ▶

---

## はじめに：ビジネスロジック配置設計の結論

ServiceNowにおけるビジネスロジック配置の結論は、データベーストランザクション境界と画面応答への影響度を基準として、実装コンポーネントを明確に使い分けることです。具体的には、コミット前の値補正と検証は `Before Business Rule`、複数ステップの非同期業務プロセスは `Flow Designer`、再利用可能な処理ロジックの実体は `Script Include` へ配置します[^scripting-best-practices]。

この役割分担が求められる理由は、ServiceNowの各自動化コンポーネントが動作するスレッドとデータベーストランザクションのタイミングが物理的に異なるためです。同期実行されるコンポーネントに重い処理を配置すると、アプリケーションノードのDefaultセマフォが拘束され、ユーザーの画面操作が直接ブロックされます。

配置基準を定めずに開発を進めた場合、現場では以下の技術的・運用的な問題が発生します。

- **画面保存時の応答遅延とタイムアウト**: 同期 `Before/After Business Rule` 内で外部通信や大量レコードの更新を実行し、ユーザーの画面遷移を数秒から数十秒にわたり停止させます。
- **再帰呼び出しによる無限ループとスタック消費**: `After Business Rule` 内で不用意に `current.update()` を実行し、同一ルールが繰り返し発火してノードのCPUとメモリを圧迫します。
- **ロジックの重複実装と保守性の低下**: 複数のBusiness RuleやUI Actionに同一の判定コードがコピー＆ペーストされ、仕様変更時の修正漏れやアップグレード時の競合（Skipped Changes）を招きます。

本稿では、クライアントとサーバーの責務分界点、Business Ruleの4つの実行タイミング、Script Includeによるカプセル化、Flow Designerとの使い分け基準、および実務上の注意点を解説します。

## 1. クライアントサイドとサーバーサイドの責務分界点

アーキテクチャ設計の第1ステップは、ブラウザ上で動作するクライアントサイドと、アプリケーションノード上で動作するサーバーサイドの責務を分離することです[^client-vs-server]。

```text
+-----------------------------------------------------------------------------+
| [Client-Side (Browser / UI Layer)]                                          |
|  - Components: UI Policy, Client Script                                     |
|  - Scope:      Dynamic visibility, mandatory, & read-only field controls    |
|  - Comms Rule: Pre-loaded data (g_scratchpad) or Async GlideAjax only       |
+-----------------------------------------------------------------------------+
                                       |
                      HTTP Request / Form Submit
                                       v
+-----------------------------------------------------------------------------+
| [Server-Side (Application Node / DB Layer)]                                 |
|  - Components: Business Rule, Script Include, Flow Designer                 |
|  - Scope:      Pre-commit integrity checks, security, & workflow execution  |
|  - Exec Rule:  Minimize synchronous transactions; offload heavy work async  |
+-----------------------------------------------------------------------------+
```

### 1.1 クライアントサイド（ブラウザ / UI層）の役割

Client ScriptやUI Policyの責務は、操作中のユーザーに対する入力補助と画面表示の制御に限定されます。ブラウザ上のJavaScript制御は開発者ツールやREST API経由の通信によって容易にバイパスできるため、セキュリティや最終的なデータ整合性の担保手段として使用してはなりません[^client-vs-server]。

また、フォーム読み込み時（`onLoad`）にサーバー側の関連データを参照したい場合は、`Display Business Rule` と `g_scratchpad` オブジェクトを組み合わせて初期HTML描画時にデータを事前配布し、追加のネットワーク往復（Round Trip）を発生させない設計が推奨されます。

### 1.2 サーバーサイド（アプリケーションノード / DB層）の役割

データの最終的なバリデーション、ステータス遷移の強制、関連レコードの生成、および外部システム連携は、すべてサーバーサイドで実装します。これにより、画面からの操作だけでなく、REST API、Import Set、モバイルアプリなど、あらゆる経路からのデータ更新に対して一貫したガバナンスを適用できます[^scripting-best-practices]。

## 2. Business Ruleの4大実行タイミングと選定基準

サーバーサイド自動化の基本コンポーネントであるBusiness Rule（`sys_script`）は、`When` フィールドに指定する4つのタイミングによって、データベーストランザクションとの関わり方が異なります[^business-rules-docs][^execution-order]。

| 実行タイミング | DBトランザクションとの関係 | 画面応答（同期/非同期） | 主な適用ユースケースと設計基準 |
| :--- | :--- | :--- | :--- |
| **Display** | DB読み出し後・画面描画前 | 同期（画面表示を待機） | フォーム描画時にクライアント側へ渡す共有オブジェクト（`g_scratchpad`）の事前生成に使用します。 |
| **Before** | DBコミット直前（同一トランザクション内） | 同期（保存完了を待機） | カレントレコード（`current`）のフィールド値計算・補正、および不正な更新の中断（`current.setAbortAction(true)`）に使用します。 |
| **After** | DBコミット直後（同一リクエスト内） | 同期（保存完了を待機） | カレントレコードの保存確定後、直後の遷移画面に即座に反映させる必要がある関連レコードの同期更新に使用します。 |
| **Async** | トランザクション完了後（別スレッド） | 非同期（画面を即時解放） | 画面応答を待たせる必要がない集計処理、通知イベント発行、外部連携処理（`sys_trigger` 経由でバックグラウンド実行）に使用します。 |

カレントレコード自身のフィールド値を変更する場合は、必ず `Before` タイミングを選択します。`Before Business Rule` 内で `current.field_name = 'value'` と代入すれば、直後の標準DB書き込み処理にそのまま合流するため、追加のSQL文を発行することなく最小コストで保存が完了します[^business-rules-docs]。

## 3. Script Includeによるロジックのカプセル化とFlow Designer連携

Business RuleやUI Actionのスクリプト欄に数十行から数百行の業務ロジックを直接記述する実装は、保守性を損なう要因となります。再利用可能なロジックは `Script Include`（`sys_script_include`）へ集約し、プロセス制御は `Flow Designer` と組み合わせる構造が標準です[^business-rules-docs][^flow-designer-architecture]。

### 3.1 Script Includeにロジックを集約する3つの利点

1. **DRY原則（重複排除）と再利用性の向上**: 複雑な計算や判定ロジックをScript Includeのクラスメソッドとして定義しておけば、Business Rule、UI Action、Flow Designerのカスタムアクション、Scripted REST APIから同一の関数を呼び出せます。
2. **単体テスト（ATF）の容易化**: 入出力が明確なメソッド単位に分割されるため、Automated Test Framework（ATF）のサーバーサイドスクリプトテストから個別に検証できます。
3. **トリガー層と実装層の分離**: Business Rule側は「いつ実行するか（条件）」の定義と1行のメソッド呼び出しのみに徹し、Script Include側が「どう処理するか（実装）」を担う疎結合な構造を実現できます[^business-rules-docs]。

### 3.2 Before Business RuleとFlow Designerのハイブリッド協調設計

現代のServiceNowアーキテクチャでは、すべての処理をスクリプトで書くのではなく、`Before Business Rule` と `Flow Designer` の特性を組み合わせるハイブリッド設計が推奨されます[^flow-designer-architecture]。

- **フェーズ1（同期バリデーション）**: ミリ秒単位で完了する `Before Business Rule` により、DB書き込み直前のデータ整合性チェックと `current.setAbortAction(true)` による不正データの遮断を同期実行します。
- **フェーズ2（非同期オーケストレーション）**: レコードの永続化が完了した後、非同期トリガーによって `Flow Designer` を起動します。多段階の承認、待機（Wait for Condition）、IntegrationHub Spokeによる外部連携、および子タスクの生成を、実行履歴が視覚的に追跡可能なフロー上で実行します。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

ビジネスロジックの配置と実装における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **自レコードの値変更** | `Before Business Rule` 内で `current.field = value` のみを代入し、追加の `update()` 呼び出しを行いません[^business-rules-docs]。 | `After Business Rule` 内で自レコードの値を書き換えて `current.update()` を実行し、再帰処理を誘発します。 |
| **プロセス制御の実装** | 承認・通知・外部連携を含む非同期プロセスは `Flow Designer` で構築し、運用時のトレース性を確保します[^flow-designer-architecture]。 | 複雑な非同期プロセスを複数の `Async Business Rule` やイベントの連鎖で実装し、処理フローをブラックボックス化します。 |
| **クライアント通信** | `Display Business Rule` の `g_scratchpad` や、コールバック関数を用いた非同期 `GlideAjax`（`getXMLAnswer`）を使用します[^client-vs-server]。 | Client Script内で `getXMLWait()` やクエリAPIを同期実行し、ブラウザのメインスレッドを凍結させます。 |
| **コードのモジュール化** | 業務ロジックを `Script Include` にカプセル化し、外部公開が不要なクラスでは `Client callable` を無効にします[^business-rules-docs]。 | 複数のBusiness Ruleに直接数百行のスクリプトをコピー＆ペーストし、すべてのScript Includeで `Client callable` を有効にします。 |

## 5. 実務上の注意点・現場のハマりどころ

実機開発や既存環境のトラブルシューティングにおいて、エンジニアが直面しやすい3つの仕様上の注意点を解説します。

### 5.1 After Business Rule内での `current.update()` による再帰ループと `setAbortAction(true)` の無効化

Business Ruleにおける代表的な障害原因が、`After`（または `Before`）タイミングで `current.update()` を呼び出す実装です[^scripting-best-practices]。`After Business Rule` はデータベースへの更新が完了した直後に呼び出されますが、その内部で再度 `current.update()` を実行すると、同じレコードに対する更新トランザクションが最初からやり直されます。結果として、同一のBusiness Ruleが再びトリガーされる無限再帰ループが発生します（プラットフォームの深さ制限により一定回数で強制終了しますが、その間に無駄なSQLと監査ログが大量生成されます）。

また、入力エラー時に更新をキャンセルする `current.setAbortAction(true)` メソッドは、データベースへコミットされる前の `Before Business Rule` 内でのみ有効です。`After Business Rule` が実行される時点ではすでにデータベースへのINSERT/UPDATEが完了しているため、`After` 内で `current.setAbortAction(true)` を呼び出してもデータベースの変更はロールバックされません[^business-rules-docs]。

### 5.2 Configurable Workspace / Service Portal環境での `getXMLWait()` 未サポートによる実行時エラー

Classic UI（UI16）時代に作成された古い `onSubmit Client Script` では、送信前にサーバー側の検証結果を同期的に待つ目的で `GlideAjax.getXMLWait()` が使われているケースがあります。しかし、モダンUIであるConfigurable Workspace（Next Experience）、Service Portal、Employee Center、およびNow Mobile環境では、ブラウザのメインスレッド凍結を防ぐため、同期通信を行う `getXMLWait()` メソッド自体がプラットフォーム側でサポートされていません[^client-vs-server]。

これらの画面環境で `getXMLWait()` を含むClient Scriptが実行されると、コンソール上で `TypeError` または未サポート例外が発生し、以降のフォーム送信処理やUI制御が異常終了します。画面送信時の整合性検証は、サーバーサイドの `Before Business Rule` へ移行するか、`g_scratchpad` を用いた事前データ配布へリファクタリングする必要があります。

### 5.3 Script Includeの不要な `Client callable` 有効化による攻撃対象領域の拡大

Script Includeを作成する際、動作の仕組みを意識せずに「念のため `Client callable` チェックボックスをオンにする」という設定が見受けられます。しかし、`Client callable = true` を有効化すると、そのScript Includeは `AbstractAjaxProcessor` を継承し、ブラウザの `GlideAjax`（内部的には `/xmlhttp.do` エンドポイント）からHTTPリクエスト経由で直接呼び出し可能な状態になります[^business-rules-docs]。

本来はサーバーサイドのBusiness RuleやFlowからのみ呼び出されるべき内部管理用スクリプト（特権操作やレコード更新を含むメソッド）が `Client callable` になっている場合、ログイン済みユーザーがブラウザの開発者ツールから任意のパラメータを送信して内部メソッドを直接実行できるセキュリティリスク（Attack Surfaceの拡大）が生じます。ブラウザから直接呼び出す要件がないScript Includeでは、`Client callable` を必ずオフ（`false`）に維持し、必要な場合も内部でロールやACLチェックを実装することが不可欠です。

## 6. PDI実機検証のポイント

個人開発環境（PDI）において、ビジネスロジックの実行順序とカプセル化構造を確認する手順は以下の通りです。

1. **Business Ruleの実行タイミングとOrder設定画面（`sys_script_list.do`）**
   - モジュール: `System Definition > Business Rules`
   - 確認内容: 任意のレコードを開き、`When to run` タブの `When`（before / after / async / display）および `Order`（数値の小さい順に実行）の設定構造を確認します。

   ![PDI実機検証：Business Rule (When to run) 設定画面](https://lh3.googleusercontent.com/d/1AaVzezUOlSkxN29elDihT8IltnXuIvFs?v=2)
   *▲ 図6-1：PDI実機における `Business Rule`（`Abort changes on group`）の `When to run` タブ。`When: before`・`Order: 100` およびトリガー条件（`Insert` / `Update` / `Filter Conditions`）を設定しています。*

2. **Script Includeのクラス構造とセキュリティ属性（`sys_script_include_list.do`）**
   - モジュール: `System Definition > Script Includes`
   - 確認内容: `Client callable`（最新リリースでは `Glide AJAX enabled`）チェックボックスの有無によるクライアント呼び出し可否（`AbstractAjaxProcessor` 継承）と、`Accessible from`（スコープ公開範囲）の設定を確認します。

   ![PDI実機検証：Script Include (AbstractAjaxProcessor) 設定画面](https://lh3.googleusercontent.com/d/1VYfOJySzIEQKkQ-PDUtQfvq2nbzbtBaN?v=2)
   *▲ 図6-2：PDI実機における `Script Include`（`AbstractAjaxProcessor`）の定義画面。`Glide AJAX enabled`（`Client callable`）や `Accessible from`（`All application scopes`）、`Sandbox enabled` の設定構造を確認できます。*

3. **Flow Designerの実行詳細トレース画面（Execution Details）**
   - モジュール: `Process Automation > Flow Designer`（Workflow Studio）
   - 確認内容: 実行済みフローの `Executions` 履歴を開き、トリガー条件、各アクションの実行ステータス（`Completed`）、および設定詳細（データピル）が可視化される画面を確認します。

   ![PDI実機検証：Workflow Studio Execution Details画面](https://lh3.googleusercontent.com/d/17_xKg1LbOfnehKB1a-238rJGcmE3m29S?v=2)
   *▲ 図6-3：PDI実機における `Workflow Studio` の `EXECUTION DETAILS` 画面（`Demo Incident Notification Flow`）。トリガー・アクション別の実行状態（`Completed`）や入力データピルの構成を確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 10で解説したビジネスロジック配置の設計原則は以下の3点に集約されます。

- **トランザクション境界に基づくタイミング選定**: 自レコードの値補正とコミット前中断は `Before Business Rule` で同期実行し、外部連携や重い後続処理は `Async` または `Flow Designer` へ非同期分離します。
- **Script Includeへの処理集約と最小権限**: スクリプトの直書きを避けて `Script Include` にカプセル化し、ブラウザから呼び出さないクラスでは `Client callable` を無効化して攻撃対象領域を最小化します。
- **モダンUI互換のクライアント設計**: ブラウザを凍結させWorkspace環境でエラーを引き起こす `getXMLWait()` を排除し、`Display Business Rule`（`g_scratchpad`）または非同期 `GlideAjax` に統一します。

:::note info
次回（Day 11 / 12月11日 朝7:00公開予定）は、サーバーサイドスクリプトにおけるデータベース負荷を最小化する「クエリ最適化の実装基準：`getRowCount()` 全廃と `GlideQuery` によるDB保護」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 09: おかしな重複CIを根絶する：IRE設計と属性優先度原則](https://qiita.com/mucho243/items/20db9fc39bc8c7ac25d7) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 11: クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](https://qiita.com/mucho243/items/ef94af6f094c7c1a49e2) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day10.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day10.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^scripting-best-practices]: [ServiceNow Developer Site - Technical Best Practices for Server Scripting](https://developer.servicenow.com/dev.do#!/guides/xanadu/now-platform/tpb-guide/scripting_technical_best_practices)

[^client-vs-server]: [ServiceNow Developer Site - Client Scripting Technical Best Practices](https://developer.servicenow.com/dev.do#!/guides/xanadu/now-platform/tpb-guide/client_scripting_technical_best_practices)

[^business-rules-docs]: [ServiceNow Product Docs - Business Rules and Script Includes](https://www.servicenow.com/docs/r/application-development/business-rules-and-script-includes.html)

[^flow-designer-architecture]: [ServiceNow Product Docs - Flow Designer Architecture and Engine](https://www.servicenow.com/docs/r/application-development/flow-designer.html)

[^execution-order]: [ServiceNow Product Docs - Execution order of scripts and engines](https://www.servicenow.com/docs/r/api-reference/scripts/r_ExecutionOrderScriptsAndEngines.html)