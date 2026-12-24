> ◀ [Day 11: クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](https://qiita.com/mucho243/items/ef94af6f094c7c1a49e2) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 13: あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](https://qiita.com/mucho243/items/d68cb99af0a15f3a26fe) ▶

---

## はじめに：クライアント層アーキテクチャ設計の結論

Next ExperienceおよびConfigurable Workspace環境におけるフロントエンド設計の結論は、直接のDOM操作（`document.getElementById` 等）と同期クライアント通信を完全に排除し、プラットフォーム標準の `g_form` API、UI Builderのデータリソース（`sys_ux_data_broker`）、および非同期通信へ統一することです[^next-experience-architecture][^client-script-performance]。

この設計基準が不可欠な理由は、ServiceNowの描画エンジンが従来のサーバーサイドレンダリング（Classic UI / Jelly）から、Web Components規格とShadow DOMを用いたシングルページアプリケーション（SPA）へと構造変化したためです[^next-experience-architecture]。各UIコンポーネントが独立したShadow DOMツリーとしてカプセル化されているため、グローバルスコープからのDOM要素探索は物理的に遮断されます。

フロントエンドの内部構造やスレッドモデルを考慮せずに実装を行った場合、現場では以下の技術的・運用的な問題が発生します。

- **Workspace移行時のスクリプト異常終了と保存不能**: Classic UI時代のDOM操作を含むClient ScriptがWorkspace上で `TypeError` を起こし、後続のUI Policyや保存ボタンのイベント処理が停止します。
- **同期通信によるブラウザメインスレッドの凍結**: フォーム表示時や項目変更時にコールバックなしの `g_form.getReference()` が実行され、応答が返るまで画面のスクロールや入力操作が数秒間停止します。
- **過剰なUI Policyの競合による入力制御の不整合**: 単一フォーム上に数十個のUI PolicyやClient Scriptが無秩序に配置され、実行順序（Order）の競合によって必須チェック漏れや表示崩れが発生します。

本稿では、Classic UIとConfigurable Workspaceの描画構造の違い、クライアント性能ガバナンスの3原則、UI Builder（UIB）の宣言的アーキテクチャ、および実務上の注意点を解説します。

## 1. Classic UIからConfigurable Workspaceへの描画構造の変化

ServiceNowの標準ユーザーインターフェースは、従来のClassic UI（Core UI / UI16）から、Next Experienceフレームワーク上のConfigurable Workspace（Service Operations Workspace等）へ移行しています[^next-experience-architecture][^workspace-overview]。

```text
+-----------------------------------------------------------------------------+
| [Classic UI (Core UI / UI16)]                                               |
|  - Single global DOM tree (Document) exposes all page elements              |
|  - document.getElementById() and jQuery can mutate any DOM element directly |
|  - Fragile: breaks easily when HTML structure changes during upgrades       |
+-----------------------------------------------------------------------------+
                                       |
               Evolution to Next Experience / Web Components
                                       v
+-----------------------------------------------------------------------------+
| [Configurable Workspace (Seismic / Web Components)]                         |
|  - Each UI component is encapsulated in its own #shadow-root (Shadow DOM)   |
|  - External document.getElementById() cannot cross boundary -> returns null |
|  - Control via g_form API or UI Builder State / Data Resources              |
+-----------------------------------------------------------------------------+
```

両アーキテクチャの技術的な差異は以下の通りです。

| 比較項目 | Classic UI (Core UI / UI16) | Configurable Workspace (Next Experience) |
| :--- | :--- | :--- |
| **描画アーキテクチャ** | サーバーサイドレンダリング（Apache Jelly） | クライアントサイドSPA（Web Components / Seismic） |
| **DOMスコープ構造** | 単一のグローバルDOM（CSSやJSが全体に波及） | Shadow DOM によるコンポーネント単位のスコープ隔離 |
| **画面拡張の手法** | Form Layout編集、UI Macro、DOM直接操作 | UI Builder (UIB) による宣言的レイアウトとデータバインド |
| **画面遷移とマルチタスク** | 画面遷移ごとにHTML全体を再読み込み | ワークスペース内のサブタブ・コンテキストペインで並列作業 |
| **スクリプト隔離設定** | 古いスクリプトでは `Isolate script = false` が混在 | 原則として `Isolate script = true`（DOM/グローバル変数遮断） |

## 2. クライアントサイド性能ガバナンスの3原則

ブラウザ上でのレンダリング遅延や画面フリーズを防ぐには、クライアントスクリプトの実装において以下の3つの原則を徹底する必要があります[^client-script-performance]。

### 2.1 同期通信の排除と非同期化・事前データ配布の徹底

ブラウザは単一のメインスレッド上でJavaScriptの実行、スタイル計算、レイアウト計算（Reflow）、および描画（Paint）を順次処理しています。`onLoad` や `onChange` のタイミングで同期通信を実行すると、サーバーからHTTPレスポンスが返却されるまでの間、ブラウザのメインスレッドが完全にブロックされ、画面操作が凍結します[^client-script-performance]。

```javascript
// BAD: コールバック関数を省略した同期 getReference()
// サーバー応答が完了するまでメインスレッドがブロックされ、かつ参照先の全カラムが転送される
var caller = g_form.getReference('caller_id');
if (caller.vip == 'true') {
    g_form.showFieldMsg('caller_id', 'VIPユーザーです', 'info');
}
```

```javascript
// GOOD (1): コールバック関数を指定した非同期 getReference()
g_form.getReference('caller_id', function(caller) {
    if (caller.vip == 'true') {
        g_form.showFieldMsg('caller_id', 'VIPユーザーです', 'info');
    }
});

// GOOD (2): 必要な属性のみを返却する非同期 GlideAjax (getXMLAnswer) の利用
var ga = new GlideAjax('UserInfoAjaxUtil');
ga.addParam('sysparm_name', 'isUserVip');
ga.addParam('sysparm_user_id', newValue);
ga.getXMLAnswer(function(answer) {
    if (answer === 'true') {
        g_form.showFieldMsg('caller_id', 'VIPユーザーです', 'info');
    }
});
```

### 2.2 DOM直接操作の廃止と標準API（`g_form`）への統一

`document.getElementById()`、`$`、`jQuery`、`gel()` などを用いてHTML要素のスタイルや属性を直接書き換える実装は、Shadow DOMを採用するConfigurable Workspaceでは動作しません。また、標準設定である `Isolate script = true`（スクリプト隔離モード）の下では、`window` や `document` オブジェクトへの直接アクセス自体が制限されます。フォームの制御はすべて `g_form` および `g_user` 等の公式クライアントAPIを通じて実装します[^client-script-performance]。

### 2.3 フォーム要素数の適正化とUI Policyの評価順序整理

1つのフォーム上に100個を超えるフィールドを配置し、数十個のUI PolicyやClient Scriptを登録すると、初期描画時の評価コストが増大します。日常業務で常時参照しない管理用フィールドは別タブ（Form Section）へ分割するか、ロールに応じたView Ruleで構成を分ける設計が有効です。また、同一フィールドを制御する複数のUI Policyが存在する場合は、`Order` カラムを明示的に設定して評価順序の競合（Race Condition）を防止します。

## 3. UI Builder（UIB）による宣言的画面設計

Configurable Workspaceの画面を拡張する際は、スクリプトによる手続き的な制御ではなく、UI Builder（UIB）の3大構成要素を用いた宣言的（Declarative）な設計を行います[^ui-builder-docs]。

1. **Pages & Variants（ページとバリアント）**: 同一のURLパスに対して、ログインユーザーのロールやレコード条件（Audience / Conditions）に応じた異なる画面レイアウト（Variant）を切り替えて提供します。
2. **Data Resources（データリソース：`sys_ux_data_broker`）**: コンポーネントが表示するデータをバックエンドから取得するための非同期パイプライン（GraphQLやREST、Transformスクリプト）です。物理テーブル `sys_ux_data_broker` 等として管理され、メインスレッドをブロックせずに複数データを並列フェッチします。
3. **Events & Event Handlers（イベントとハンドラー）**: ボタンクリックやリスト選択時の動作（モーダル表示、レコード更新、サブタブ遷移など）をイベントとハンドラーのバインディングとして定義し、UIロジックのブラックボックス化を防ぎます[^ui-builder-docs]。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

クライアント層およびWorkspace設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **クライアント・サーバー通信** | 初期表示データは `g_scratchpad` で事前配布し、動的取得には非同期 `GlideAjax`（`getXMLAnswer`）を使用します[^client-script-performance]。 | Client Script内でコールバックなしの `g_form.getReference()` や `getXMLWait()`、クライアント `GlideRecord` を実行します。 |
| **画面要素の制御** | `g_form` APIおよびUI Policyの標準アクション（必須・表示・読み取り専用）のみでフォームを制御します。 | `document.getElementById()` や `jQuery` でDOM要素の色やボタン配置を直接書き換えます。 |
| **Workspaceへの移行手順** | 既存Client Scriptのコードを監査し、非推奨APIを改修した上で個別に `UI Type = All` へ変更します[^workspace-overview]。 | 動作検証を行わないまま、Classic UI用Client Scriptの `UI Type` を `Desktop` から `All` へ一括更新します。 |
| **Workspaceの画面拡張** | UI BuilderのVariant複製やDeclarative Actions（宣言的アクション）を用いて拡張し、OOTBページを保護します[^ui-builder-docs]。 | 標準提供されているOOTBのWorkspaceページ定義を直接編集し、アップグレード時の更新適用を阻害します。 |

## 5. 実務上の注意点・現場のハマりどころ

Classic UIからService Operations Workspace（SOW）等への移行プロジェクトや実機開発において、エンジニアが直面しやすい3つの技術的な注意点を解説します。

### 5.1 `UI Type` の一括変更（`Desktop` → `All`）とShadow DOM境界の `TypeError` による画面機能停止

長年Classic UIで運用してきたインスタンスをService Operations Workspace（SOW）へ移行する際、「既存のClient ScriptがWorkspace側で動かないから」という理由で、`sys_script_client` テーブルの `UI Type` を `Desktop` から `All`（または `Mobile / Service Portal`）へ一括変更するケースがあります。これがWorkspace移行時における代表的な障害原因となります。

この障害が発生する内部メカニズムは以下の4段階です。

1. **休眠していたDOM操作コードの発火**: `UI Type = Desktop` の間はWorkspace上で無視されていた古いClient Scriptが、`All` への変更によってWorkspaceのフォーム描画時に一斉に実行されます。
2. **Shadow DOM境界による `null` 返却**: スクリプト内の `var el = document.getElementById('element_name');` が実行されますが、Workspaceのフォーム要素はWeb Componentsの `#shadow-root`（Shadow DOM）内部に隔離されているため、`document.getElementById` は要素を見つけられず `null` を返します。
3. **未処理例外（Uncaught TypeError）の発生**: 直後の行で `el.style.color = 'red';` などを実行した瞬間に、`TypeError: Cannot read properties of null` がスローされます。
4. **後続スクリプトとイベントリスナーの連鎖停止**: クライアントスクリプトの実行パイプラインが例外によって中断されるため、その後に実行される予定だった標準UI Policy（必須項目や表示制御）や、画面上部の「保存（Save）」「解決（Resolve）」ボタンのイベントハンドラー初期化が完了せず、ボタンを押しても反応しない状態に陥ります。

Workspaceへ移行する際は、`UI Type` を一括変更するのではなく、事前にInstance Scanやコード検索で `document.`、`window.`、`$`、`gel(`、`getXMLWait` を含むスクリプトを洗い出し、標準APIへ書き換えたものだけを順次 `All` に切り替える手順が不可欠です。

### 5.2 `g_form.getReference()` のコールバック省略によるメインスレッド凍結と過剰データ転送

2章で触れた `g_form.getReference('field_name')` には、「コールバック省略時の同期通信化」と「参照先レコードの全カラム転送」という二重の性能課題があります[^client-script-performance]。

第2引数のコールバック関数を省略した場合、ブラウザは同期XMLHttpRequest（Synchronous XHR）を発行し、レスポンスが返るまでブラウザ全体のUI描画を凍結させます。さらに、コールバック関数を指定して非同期化したとしても、`getReference()` は参照先レコード（例：`sys_user` や `cmdb_ci`）のすべてのカラム値を含むオブジェクトをサーバーからブラウザへ転送する仕様です。

参照先テーブルに多数のカスタムカラムや長文テキストが存在する場合、1つのフラグを確認するだけのために毎回大きなペイロード通信が発生します。単一属性や複数テーブルの結合値を取得する場面では、必要な値だけをサーバー側のScript Includeで抽出して返す非同期 `GlideAjax`（`getXMLAnswer`）の採用が最適解です。

### 5.3 `Display Business Rule`（`g_scratchpad`）とUI Builder `Data Broker`（`sys_ux_data_broker`）の使い分け

クライアント側へ初期データを渡す手法には、フォーム中心の `Display Business Rule` + `g_scratchpad` と、UI Builder中心の `Data Resource`（`sys_ux_data_broker`）の2つが存在します。開発現場では、拡張対象のレイヤーに応じてこれらを正しく使い分ける必要があります。

- **`Display Business Rule` + `g_scratchpad` を使う場面**: 標準のレコードフォーム（Record Page内のFormコンポーネント）上で動作する `onLoad` / `onChange` / `onSubmit Client Script` に対し、サーバー側の判定値やシステムプロパティ値を渡したい場合に使用します。Classic UIとConfigurable Workspaceの双方のフォームで共通して動作します。
- **`Data Resource`（`sys_ux_data_broker`）を使う場面**: UI Builder上でカスタムのランディングページ、ダッシュボード、またはフォーム外の独自サイドパネル（Contextual Side Panel）やモーダルを構築し、コンポーネントのプロパティへ直接データをバインドしたい場合に使用します[^ui-builder-docs]。

## 6. PDI実機検証のポイント

個人開発環境（PDI）において、WorkspaceのShadow DOM構造とUI Builderの構成を確認する手順は以下の通りです。

1. **ブラウザ開発者ツールによるShadow DOM構造の確認**
   - モジュール: `All > Workspaces > Service Operations Workspace` で任意のインシデントフォームを開きます。
   - 確認内容: ブラウザのDevTools（Elementsタブ）を開き、`now-textarea` などのカスタム要素の配下に `#shadow-root (open)` が階層化されている構造と、コンソール上で `document.getElementById('incident.short_description')` が `null` を返す挙動を確認します。

   ![Service Operations Workspace - Incident Record](https://lh3.googleusercontent.com/d/1bC9TaVIZ1OUqIJ-YdcL_y_Qn3zVX6B_9)
   *▲ 図6-1：PDI実機における `Service Operations Workspace`（SOW）のインシデントレコード画面。Next Experience（Web Components）ベースのSPAとして描画されます。*

   ![DevTools Elements - #shadow-root (open)](https://lh3.googleusercontent.com/d/1qSLZdnk2XfxooD6jIlPYu7qT3wZsLEFp)
   *▲ 図6-2：ブラウザ開発者ツール（Elementsタブ）によるDOMツリーの確認。各UIコンポーネントの配下に `#shadow-root (open)` が形成され、スコープがカプセル化されています。*

   ![DevTools Console - document.getElementById returns null](https://lh3.googleusercontent.com/d/1nujEd5-QZy8yYnba97k7w0zvVErgqMmN)
   *▲ 図6-3：コンソール上で `document.getElementById('incident.short_description')` を実行した結果。Shadow DOM境界によってグローバルDOMからの直接探索が遮断され、`null` が返却されることを確認できます。*

2. **Client Scriptの `UI Type` と `Isolate script` 設定画面（`sys_script_client_list.do`）**
   - モジュール: `All > System Definition > Client Scripts`
   - 確認内容: フォーム上の `UI Type`（Desktop / Mobile / Service Portal / All）と、`Isolate script` チェックボックス（およびフォーム上部のstrict mode注意バナー）の設定状態を確認します。

   ![Client Script - UI Type and Isolate script](https://lh3.googleusercontent.com/d/1mO_VAy2cmqYokWFc_jd2lz1g66LVEcaD)
   *▲ 図6-4：PDI実機における `Client Script` 定義画面。`UI Type` の適用範囲と、`Isolate script`（DOM・グローバル変数アクセスの制限）の設定状態を確認できます。*

3. **UI Builder（UIB）の構成確認（`/now/builder/ui`）**
   - モジュール: `All > Now Experience Framework > UI Builder`
   - 確認内容: `Service Operations Workspace` のエクスペリエンスを開き、左ペインの `Content`（コンポーネントツリー）および下部ペインの `Data and scripts`（`Data resources`、`Client state parameters`、`Client scripts`）と右ペインの `Page configuration`（`Configure` / `Styles` / `Events`）の構造を確認します。

   ![UI Builder - Service Operations Workspace](https://lh3.googleusercontent.com/d/1Cx2pW16WHMepg6SPHirxRABo93roEbI_)
   *▲ 図6-5：PDI実機における `UI Builder`（UIB）の構成画面。左ペインのコンポーネントツリー、下部の `Data resources`（`sys_ux_data_broker`）、および右ペインの宣言的イベントバインディングを確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 12で解説したWorkspaceアーキテクチャとクライアント性能ガバナンスの設計原則は以下の3点に集約されます。

- **Shadow DOMへの準拠とDOM直接操作の排除**: Web Componentsのカプセル化境界を破壊しスクリプト停止を招く `document.getElementById` 等を廃止し、`g_form` APIとUI Policyに統一します。
- **メインスレッドを止めない非同期・事前配布設計**: 画面フリーズを引き起こす同期通信（コールバックなし `getReference()` や `getXMLWait()`）を排除し、`g_scratchpad` または非同期 `GlideAjax` を使用します。
- **UI Builderによる宣言的拡張と移行前監査**: Workspace固有の画面拡張にはUI BuilderのVariantとData Resourceを活用し、既存スクリプトをWorkspaceへ適用する際は事前のコード監査を実施します。

:::note info
次回（Day 13 / 12月13日 朝7:00公開予定）は、非同期イベント処理の滞留と通知遅延を防ぐ「イベント駆動アーキテクチャ：`sysevent` キュー閉塞防止とカスタムワーカー設計」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 11: クエリ最適化の実装基準：getRowCount()全廃とGlideQueryによるDB保護](https://qiita.com/mucho243/items/ef94af6f094c7c1a49e2) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 13: あふれるsyseventを制御する：キュー閉塞防止とProcessing Framework設計](https://qiita.com/mucho243/items/d68cb99af0a15f3a26fe) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day12.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day12.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^next-experience-architecture]: [ServiceNow Product Docs - Understand Different UI Experiences](https://www.servicenow.com/docs/r/application-development/understand-different-ui-experiences.html)

[^workspace-overview]: [ServiceNow Product Docs - App Shells in UI Builder](https://www.servicenow.com/docs/r/application-development/ui-builder/app-shells-uibuilder.html)

[^client-script-performance]: [ServiceNow Developer Site - Client Scripting Technical Best Practices](https://developer.servicenow.com/dev.do#!/guides/xanadu/now-platform/tpb-guide/client_scripting_technical_best_practices)

[^ui-builder-docs]: [ServiceNow Product Docs - UI Builder Overview](https://www.servicenow.com/docs/r/application-development/ui-builder/ui-builder-overview.html)