> ◀ [Day 15: 機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](https://qiita.com/mucho243/items/0210111cd846004e0106) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 17: クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](https://qiita.com/mucho243/items/3d54e5588da9378bd00f) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおける新規機能開発および業務モジュール構築の結論は、Globalスコープでの直接実装を排し、Scoped Application（スコープアプリケーション）による名前空間の分離とAPIカプセル化を標準採用することです。

Scoped Applicationは、アプリケーションごとに固有の名前空間（`x_<vendor>_<app>`）と実行時サンドボックス境界を形成し、他スコープのテーブルやスクリプトへのアクセスをメタデータレベルで制御する機構を備えています[^scoped-app-overview]。

開発初期の実装速度のみを優先してGlobalスコープでの開発を選択した場合、中長期の運用において以下の3つの技術的・運用的な問題が発生します。

- **名前空間の共有によるオブジェクト競合と先祖返り**: 複数の開発チームがGlobal内の同一テーブル（`task`、`sys_user`）や共通Script Includeを直接改修した結果、Update Setの適用順序による上書き事故が発生します。
- **OOTB資産との密結合によるアップグレード工数の増大**: 標準機能とカスタムコードの境界が曖昧になり、ファミリーアップグレード時に多数の競合（Skipped Changes）が発生して検証期間が長期化します。
- **権限境界の欠如による過剰なデータアクセス**: 部門固有のアプリケーションや外部委託先のスクリプトが、システム全体の機密テーブルに対して制限なくCRUD操作を実行できる状態となります。

本稿では、Scoped ApplicationとGlobalのアーキテクチャ比較、スコープ間アクセス制御の3層防御モデル（Application Access・Cross-Scope Privileges・RCA）、Public FacadeパターンによるAPIカプセル化、および実務上の注意点を解説します。

## 1. Scoped Application vs Globalのアーキテクチャ比較

Scoped Applicationは、プラットフォームのランタイム層においてモジュール間の疎結合とアクセス境界を強制するアーキテクチャです[^scoped-app-overview]。Globalスコープとの構造的な違いは以下の通りです。

| 比較観点 | Scoped Application（推奨標準） | Globalスコープ（原則非推奨・最小限） |
| :--- | :--- | :--- |
| **名前空間（Namespace）** | `x_<vendor>_<app_id>` の一意なプレフィックスが付与され、複数チーム間のオブジェクト名競合を完全に防止します[^scoped-app-overview]。 | すべてのカスタム資産が汎用プレフィックス `u_` を共有するため、テーブル名やフィールド名の衝突リスクが存在します。 |
| **他スコープへのアクセス** | デフォルトで遮断または追跡され、Cross-Scope PrivilegeとRCAによる明示的な認可が必要です[^cross-scope-privileges][^rca-docs]。 | スコープ境界が存在せず、同一インスタンス内の他モジュール資産や標準スクリプトへ無制限にアクセス可能です。 |
| **ランタイムAPIと保護** | 非推奨API（`gs.print()` や同期 `GlideAjax` 等）が言語仕様として無効化され、システム全体の安定性が保護されます。 | レガシーAPIや同期ブロッキング処理の呼び出しが許容されており、単一スクリプトの不備が全体に影響します。 |
| **デプロイ・ライフサイクル** | Application RepositoryやGit連携によるバージョン単位の一括配信、およびアプリケーション単位のアンインストールが可能です。 | Update Set（`sys_remote_update_set`）による差分XML移行が中心となり、適用順序の依存やマージ競合が発生しやすくなります。 |
| **適用方針** | 新規業務アプリ、部門固有ワークフロー、および外部連携モジュールにおける標準の選択肢となります[^cross-scope-privileges]。 | 既存Global資産の軽微な設定変更や、Scoped非対応のシステム領域に限定して利用します。 |

## 2. スコープ境界を守る3層のアクセス制御モデル

スコープ間のリソース参照やスクリプト実行において、設計者が正確に区別すべき要素が「Application Access」「Cross-Scope Privileges」「Restricted Caller Access（RCA）」の3層です[^cross-scope-privileges][^rca-docs]。これらは通常のACL（レコード・フィールド単位のユーザー権限評価）の前段で、システム・モジュール間の通信可否を判定します。

```text
+-----------------------------------------------------------------------------+
|            Cross-Scope Access: Defense-in-Depth Evaluation Flow             |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [Access Request from External Scope (Scope A)] (Script Exec / Table CRUD)  |
|        |                                                                    |
|        v                                                                    |
|  [Layer 1: Application Access (Resource Exposure Boundary)]                 |
|   - Defined on: sys_db_object / sys_script_include                          |
|   - Check:      Accessible from = All application scopes AND requested      |
|                 operation (Can read / create / update / delete) is enabled? |
|        | [PASS]                                                             |
|        v                                                                    |
|  [Layer 2: Cross-Scope Privileges (Outbound Authorization from Caller)]     |
|   - Table:      sys_scope_privilege                                         |
|   - Check:      Record exists for Scope A -> Target Resource with           |
|                 Status = Allowed?                                           |
|        | [PASS]                                                             |
|        v                                                                    |
|  [Layer 3: Restricted Caller Access / RCA (Inbound Authorization)]          |
|   - Table:      sys_restricted_caller_access                                |
|   - Check:      Per Caller Access policy, specific caller object (BR/SI)    |
|                 record exists with Status = Allowed?                        |
|        | [PASS]                                                             |
|        v                                                                    |
|  [Layer 4: Standard User ACL Evaluation (sys_security_acl)]                 |
+-----------------------------------------------------------------------------+
```

第2層の `sys_scope_privilege` が「Scope AからScope BのテーブルXへのアクセス」というスコープ対リソースの粒度（外向き申請）を管理するのに対し、第3層の `sys_restricted_caller_access` は「Scope Aの特定のBusiness Rule Yから、Scope Bの特定のScript Include Zへの呼び出し」というオブジェクト対オブジェクトの厳密な粒度（内向き承認）を管理します[^rca-docs]。双方が `Status = Allowed` を満たして初めて、クロススコープ処理が実行されます。

## 3. クロススコープAPI設計とカプセル化（Public Facadeパターン）

複数のScoped Application間でデータを連携する際、相手側スコープのテーブルに対して `Can create / Can update` を開放し、外部から直接 `GlideRecord` でレコードを書き換える設計は避けるべきです[^cross-scope-privileges]。外部スコープから直接テーブル操作を許すと、テーブル構造の変更時に全呼び出し元スコープの改修が必要となり、データ整合性の担保が困難になります。

### 3.1 Public Facadeパターンによる内部実装の隠蔽

モジュール間の連携では、テーブルのApplication Accessは原則として `Can read` のみ（または完全非公開）とし、データの作成・更新は公開用Script Include（Public Facade）のメソッド経由でのみ受け付ける設計を採用します[^cross-scope-privileges]。

- **内部クラスの隠蔽**: データベース操作や業務計算を行う内部Script Includeはすべて `Accessible from = This application scope only` に設定し、外部スコープからの直接呼び出しを遮断します。
- **公開APIクラスの定義**: 外部公開用のFacadeクラス（例：`HRProfileServiceAPI`）のみを `Accessible from = All application scopes` に設定します。
- **プレーンオブジェクトによるデータ受け渡し**: メソッドの引数および戻り値には `GlideRecord` インスタンスをそのまま渡さず、入力検証とサニタイズを済ませたプレーンなJavaScriptオブジェクト（DTO）またはJSON文字列を使用します。

```javascript
// Scope B (人事アプリ) 側で外部スコープへ公開する Public Facade の実装例
var HRProfileServiceAPI = Class.create();
HRProfileServiceAPI.prototype = {
    initialize: function() {},

    // 外部スコープには必要な属性のみを格納したプレーンオブジェクトを返却する
    getEmployeeDepartmentInfo: function(userSysId) {
        if (!userSysId) {
            return null;
        }
        // 内部専用クラス (This application scope only) へ処理を委譲
        var internalDao = new HRProfileInternalDAO();
        return internalDao.fetchSanitizedDeptData(userSysId);
    },

    type: 'HRProfileServiceAPI'
};
```

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

スコープ境界設計とカプセル化における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **アプリケーション境界** | 新規業務要件は独立したScoped Applicationとして構築し、名前空間とライフサイクルを分離します[^scoped-app-overview]。 | 既存テーブルへのアクセス設定を省くため、新規業務アプリをすべてGlobalスコープ内に作成します。 |
| **スコープ間データ更新** | テーブルの他スコープ更新権限を閉じ、公開Script Include（Public Facade）経由でデータを更新します[^cross-scope-privileges]。 | テーブルの `Can create / update / delete` を全スコープに開放し、外部から直接 `GlideRecord` で更新します。 |
| **Script Include公開範囲** | 外部連携用の窓口クラスのみを全スコープ公開とし、内部ロジック用クラスは自スコープ内に限定します。 | 作成したすべてのScript Includeを無条件で `All application scopes` に設定し、内部構造を露出させます。 |
| **RCAリリース管理** | `sys_restricted_caller_access` の承認レコードをアプリケーションまたはUpdate Setに含め、移行直後にステータスを検証します[^rca-docs]。 | 本番リリース後にRCAのステータス確認を行わず、`Invalidated` 遷移による実行時ブロックを見落とします。 |

## 5. 実務上の注意点・現場のハマりどころ

Scoped Applicationの開発および環境間移行において、エンジニアが直面しやすい仕様上の注意点を整理します。

### 5.1 Update Set移行時にRCAがInvalidatedへ自動遷移する仕様

開発環境（Dev）でテストを実行し、`sys_restricted_caller_access` 上で `Status = Allowed` となっていた権限であっても、呼び出し元スクリプトや対象リソースを含むUpdate Setを検証環境（Test）や本番環境（Prod）へ適用した際、プラットフォームの整合性検証によってRCAレコードのステータスが自動的に `Invalidated`（無効化）へ遷移する場合があります[^rca-docs][^kb1641480]。

対象リソースのCaller Access設定が `Caller Restriction` である場合、`Status = Invalidated` の状態ではクロススコープ呼び出しが即座に遮断されます。さらに、該当の組み合わせのRCAレコード自体はすでにテーブル上に存在するため、新規の `Requested` レコードも生成されません。デプロイ手順書には、リリース直後に `sys_restricted_caller_access` テーブルで `status = 3`（Invalidated）または `status = 1`（Requested）のレコードを抽出し、管理者が内容を確認して `Allowed` へ更新する手順を組み込む必要があります。なお、特にHRSDのようにアプリケーションスコープが細かく多層に分割されている領域では、リリース前の事前洗い出しだけで全RCAを網羅することは現実的ではありません。そのため、リリース時のチェックに加えて、本番運用フェーズでも定期的に `sys_restricted_caller_access` の `Requested` / `Invalidated` レコードを棚卸し・許可する運用プロセスを組み込むことが不可欠です。

### 5.2 クロススコープ拒否時に発生するTypeErrorとsyslogの識別

Scoped環境において、Cross-Scope PrivilegeやRCAの未承認、あるいは `Accessible from = This application scope only` の設定によってScript Includeの呼び出しが拒否された際、呼び出し元のスクリプトには `Access Denied` という明確な例外は返されません。JavaScriptエンジン上では「対象クラスまたはメソッドが `undefined` である」として扱われるため、実行時には `TypeError: undefined is not a function`（または `Cannot read property of undefined`）が発生します。

このエラーメッセージだけを見てスクリプトの構文ミスと誤認すると、原因特定に多大な時間を要します。クロススコープ呼び出し周辺で `undefined` 系のエラーが発生した場合は、まず `syslog` テーブルを確認し、`Security restricted: Execute operation on script include ... from scope ... was denied` というセキュリティ遮断ログが出力されていないかを点検するのが確実な切り分け手順です[^kb1641480]。

### 5.3 スコープ開発時における宣言的設定とAPI差異の注意点

Scoped Application内では、システム全体の安定性とカプセル化を守るため、Globalスコープとは異なるいくつかの仕様制約が適用されます。

- **宣言的Abort Actionの活用**: クロススコープのテーブルに対するBusiness Rule等で処理を中断する際、スクリプト内の操作だけでなく、Business Ruleフォーム上の宣言的設定である `Abort action` チェックボックスとメッセージ設定を優先的に活用することで、スコープ境界でのトランザクション中断を確実に制御できます。
- **ChoiceフィールドおよびDisplay属性の明示設定**: Scoped Studio等でテーブルやChoiceフィールドを定義する際、参照時に表示される `Display` 属性（`sys_dictionary` の `display = true`）やChoiceリストのスコープ帰属を明示的に設計しないと、他スコープから参照した際にSys IDや空文字が表示される事象が発生します。
- **グローバルAPIの置換**: Scoped内では `gs.log()` や `Packages.*` などのレガシーJavaブリッジ呼び出しが全面的に禁止されているため、`gs.info()` / `gs.debug()` やScoped対応の `GlideDateTime` 等へ置き換える必要があります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、スコープ境界とRCAの動作を確認する手順は以下の通りです。

1. **Application SettingsとRuntime Access Trackingの確認（`sys_app`）**
   - モジュール: `System Applications > Studio`（対象アプリを選択し `File > Settings`）
   - 確認内容: アプリケーション固有のScopeプレフィックス（`x_...`）および `Runtime Access Tracking`（Tracking / Enforcing）の設定状態を確認します。

   ![PDI実機検証：Scoped Application Settings画面 (Demo Core Service)](https://lh3.googleusercontent.com/d/1_cQSHXOF49IcjmPmvrvzSj_iFCme-LT_?v=3)
   *▲ 図6-1：PDI実機における `Custom Application`（`Demo Core Service`）の設定画面。`Scope: x_XXXXXXX_demo_c_0` や `Runtime Access Tracking: Enforcing`、`JavaScript Mode: ECMAScript 2021 (ES12)` を確認できます。*

2. **Cross-Scope Privilegesの確認（`sys_scope_privilege_list.do`）**
   - モジュール: `System Applications > Application Cross-Scope Access`
   - 確認内容: 呼び出し元スコープ（`source_scope`）から対象スコープ（`target_scope`）のリソースに対する操作種別と `status`（Allowed / Requested / Denied）を確認します。

   ![PDI実機検証：Cross scope privileges一覧画面 (sys_scope_privilege.list)](https://lh3.googleusercontent.com/d/1o8cWkR7v8hCaennKUafENiSMVxQUaE1c?v=2)
   *▲ 図6-2：PDI実機における `Cross scope privileges`（`sys_scope_privilege.list`）画面。`Source Scope`、`Target Scope`、`Target Name`、`Operation`、`Status` の一覧を確認できます。*

3. **Restricted Caller Accessの確認（`sys_restricted_caller_access_list.do`）**
   - モジュール: `System Security > Restricted Caller Access`
   - 確認内容: 具体的な呼び出し元オブジェクト（`source`）とターゲット（`target`）のペア、および `status`（Allowed / Invalidated）の遷移を確認します。

   ![PDI実機検証：Restricted Caller Access Privilege画面](https://lh3.googleusercontent.com/d/1XN54aFV68aiaZGgiS_WHrWoXr7r1QGBW?v=2)
   *▲ 図6-3：PDI実機における `Restricted Caller Access Privilege` 画面。`Source Scope: Global` から `Target Scope: Demo Core Service` の `DemoPublicFacade` に対する `Execute API` 許可（`Status: Allowed`）を確認できます。*

4. **Script Includeの公開境界設定の確認（`sys_script_include_list.do`）**
   - モジュール: `System Definition > Script Includes`
   - 確認内容: `Accessible from` フィールド（`This application scope only` / `All application scopes`）と `Caller Access` フィールド（`Caller Tracking` / `Caller Restriction`）の設定箇所を確認します。

   ![PDI実機検証：Script Include Public Facade設定画面](https://lh3.googleusercontent.com/d/1zu-A4JzHwNmJo_LFMeYuRwEdoi3_bqcI?v=3)
   *▲ 図6-4：PDI実機における `Script Include`（`DemoPublicFacade`）の定義画面。`Caller Access: Caller Tracking` と `Accessible from: All application scopes` による公開境界設定を確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 16で解説したScoped Application境界とRCAカプセル化の原則は以下の3点に集約されます。

- **新規モジュールのScoped Application化**: 名前空間の衝突とOOTB資産の汚染を防ぐため、新規業務アプリケーションは原則としてScoped Applicationで構築します。
- **Public Facadeによるデータ操作のカプセル化**: 他スコープからの直接 `GlideRecord` 更新を禁止し、公開用Script Includeを介して入力検証とデータ更新を一元管理します。
- **多層防御（Cross-Scope・RCA）と移行後ステータスの点検**: 外向き認可と内向き認可の双方を管理し、Update Set適用直後に `Invalidated` レコードの有無と `Security restricted` ログを必ず点検します。

:::note info
次回（Day 17 / 12月17日 朝7:00公開予定）は、年2回のプラットフォーム更新を最小工数で乗り切る「クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 15: 機微な不調を見逃さない観測可能性：Log Verbosity・Slow Query・ECC Queue](https://qiita.com/mucho243/items/0210111cd846004e0106) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 17: クリーンなOOTBを保護する原則：Extension PointとSkipped Changes最小化設計](https://qiita.com/mucho243/items/3d54e5588da9378bd00f) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day16.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day16.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^scoped-app-overview]: [ServiceNow Product Docs - Application Scope Overview](https://www.servicenow.com/docs/r/application-development/c_ApplicationScope.html)

[^cross-scope-privileges]: [ServiceNow Product Docs - Application Access Settings](https://www.servicenow.com/docs/r/application-development/c_ApplicationAccessSettings.html)

[^rca-docs]: [ServiceNow Product Docs - Restricted Caller Access Privilege](https://www.servicenow.com/docs/r/application-development/restricted-caller-access-privilege.html)

[^kb1641480]: [ServiceNow Support - Restricted Caller Access (RCA) and Cross-Scope Access troubleshooting (KB1641480)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB1641480)