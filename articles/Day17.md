> ◀ [Day 16: テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](https://qiita.com/mucho243/items/4f1cbfc3e9c5d49682bd) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 18: トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](https://qiita.com/mucho243/items/9e9b9e5a46b4efa5c18b) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるアップグレード耐性（Upgradeability）設計の結論は、標準機能（OOTB）レコードへの直接編集を原則禁止し、Extension Point（`sys_extension_point`）やSNCペアリング継承構造を用いて拡張ロジックを別レコードへ分離することです。

ServiceNowのアップグレードエンジンは、顧客による変更履歴が記録された `sys_update_xml` テーブルを参照し、顧客が変更したOOTBレコードを保護するためにベンダー側の最新更新の適用を自動的に保留（Skip）する構造を持っています[^upgrade-engine-docs]。そのため、OOTBレコードの書き換え件数がそのままアップグレード時の手動マージ対象件数に直結します。

標準コードを直接書き換える開発手法を継続した場合、年2回のファミリーリリース適用時において以下の3つの技術的・運用的な問題が発生します。

- **Skipped Changesの増加による検証・マージ工数の増大**: 数百件に及ぶ保留レコード（`sys_upgrade_history_log`）に対して、1件ずつ3-Way差分比較と手動マージを行う工数が発生します[^skipped-changes-best-practices]。
- **標準の新機能やセキュリティ修正の未適用リスク**: カスタマイズを優先してベンダー側の最新コードを却下（Retain custom）し続けた結果、新機能の動作不良や脆弱性修正の適用漏れが発生します。
- **アップグレード期間中の通常開発の停滞**: 差分解消と回帰テストに数週間から数ヶ月を要し、その間の新規業務要件のリリースが凍結されます。

本稿では、アップグレードエンジンの判定ロジック、`GlideScriptedExtensionPoint` を用いた疎結合拡張、SNCペアリング継承構造の評価基準、および実務上の注意点を解説します。

## 1. アップグレードエンジンの動作機序とSkipped Changesの発生原理

ServiceNowは年2回（春・秋）のペースでメジャーなファミリーリリース（Zurich、Australia、Brazil等）を提供します。アップグレード実行時、プラットフォームは内部の `sys_upgrade_history` および `sys_update_xml`（Customer Updates）を照合し、以下の3分岐ロジックで各レコードの処遇を決定します[^upgrade-engine-docs][^skipped-changes-best-practices]。

```text
+-----------------------------------------------------------------------------+
|             ServiceNow Upgrade Engine Decision Logic                        |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [Target Record in Upgrade Package (WAR/Plugin)] (e.g., IncidentUtils)      |
|                                |                                            |
|                                v                                            |
|  [Decision 1: Has the record been customized by the customer?]              |
|   (Check sys_update_xml for customer updates differing from OOTB)           |
|                                |                                            |
|         +-- [No: Clean OOTB]                                                |
|         |     --> [Updated] (Auto-applied, zero manual merge effort)        |
|         |                                                                   |
|         +-- [Yes: Customized]                                               |
|               |                                                             |
|               v                                                             |
|         [Decision 2: Did ServiceNow also update this record in release?]    |
|               |                                                             |
|               +-- [No: No vendor change]                                    |
|               |     --> [Unchanged] (Customer customization preserved)      |
|               |                                                             |
|               +-- [Yes: Vendor also updated (Conflict detected)]            |
|                     --> [Skipped Changes] (Requires manual 3-Way Merge)     |
+-----------------------------------------------------------------------------+
```

つまり、Skipped Changesが発生する条件は「OOTBとして提供された既存レコードに対し、顧客側で変更を加えて `sys_update_xml` に履歴を生成したこと」に起因します。逆に、顧客が新規作成したレコード（新規Extension Instanceや新規Scoped Application内のオブジェクト）はベンダー側の更新対象とSys IDが重ならないため、競合は発生しません。

## 2. OOTBの直接編集を回避するExtension Pointアーキテクチャ

OOTBのスクリプトを1行も変更せずに独自の業務ロジックを追加するための公式フレームワークが、Scripted Extension Points（`sys_extension_point`）です[^extension-points-docs]。

### 2.1 GlideScriptedExtensionPointの動作構造

ITSM、CSM、Procurementなどの主要モジュールでは、標準のScript Includeの処理途中に `GlideScriptedExtensionPoint` APIを用いた拡張フックが組み込まれています[^extension-points-docs]。

```text
[Standard Code (e.g., IncidentUtilsSNC - Read-Only)]
        |
        v
  [Execute Standard Pre-processing]
        |
        v
  [Dynamic Extension Point Invocation]
    var ep = new GlideScriptedExtensionPoint().getExtensions('global.IncidentCustomHook');
    for (var i = 0; i < ep.length; i++) {
        ep[i].processCustomLogic(current); // Execute registered Extension Instances in order
    }
        |
        v
  [Continue Standard Post-processing]
```

プラットフォームは実行時に `sys_extension_instance` テーブルを検索し、対象の拡張ポイントに紐付けられた顧客側のScript Include（Extension Instance）を `order` 順に動的に呼び出します。

### 2.2 Extension Pointを用いた実装手順とアップグレード時の挙動

Extension Pointを活用した拡張は以下の3ステップで完結します。

1. **対象Extension Pointの特定**: `sys_extension_point` テーブルから、拡張したい業務処理に用意されているフック名とインターフェース定義（Example script）を確認します。
2. **Extension Instanceの新規作成**: 関連リストの `Create Implementation` を実行し、顧客独自のScript Includeと、それに対応する `sys_extension_instance` レコードを新規作成します。
3. **アップグレード時の自動適用**: 顧客は標準のScript Includeを一切編集していないため、次期リリースでServiceNow社が標準コードを更新しても `Updated`（自動適用）として処理され、Skipped Changesは0件となります。

## 3. Extension Point不在時におけるSNCペアリング構造と拡張パターンの選択

拡張したい箇所にExtension Pointが提供されていない場合でも、OOTBのベースコードを直接書き換える手法は避ける必要があります。ServiceNowの標準アーキテクチャでは、これに次ぐ拡張機構として、Read-Only な `*SNC` 基底クラスとそれを継承する拡張用 non-SNC Script Include のペア構成（本記事では便宜上「SNCペアリング継承構造」と呼びます）が採用されています[^wrapper-pattern][^script-includes-custom]。

### 3.1 SNCペアリング継承構造（`IncidentUtilsSNC` と `IncidentUtils`）

多くの標準Script Includeは、以下の2つのクラスに分割されて提供されています。

- **ベースクラス（例：`IncidentUtilsSNC`）**: ServiceNow社が実際のビジネスロジックを実装し、ファミリーリリースごとに更新を提供するクラスです。顧客側での編集は禁止（Read-Only）とされています。
- **拡張用サブクラス（例：`IncidentUtils`）**: `IncidentUtilsSNC` を継承（`Object.extendsObject`）する中身が空のラッパークラスです。システム内のBusiness RuleやUI Actionからは、常にこのサブクラス名（`new IncidentUtils()`）で呼び出されます。

カスタマイズが必要な場合は、`IncidentUtilsSNC` には一切触れず、子クラスである `IncidentUtils` 側に対象メソッドのみを定義してオーバーライドします。ServiceNow社によるロジック変更は原則として `SNC` クラス側に対して行われるため、子クラスでのSkipped Changes発生率を最小限に抑えつつ、差分比較の対象を変更メソッドのみに局所化できます。

### 3.2 拡張設計の判断マトリクス

要件に対してどの拡張パターンを採用すべきかの優先順位は以下の通りです[^wrapper-pattern]。

| 優先度 | 判定条件 | 採用すべき拡張アプローチ | アップグレードへの影響 |
| :--- | :--- | :--- | :--- |
| **第1優先** | 対象処理に `sys_extension_point` が提供されている | Extension Instance（新規Script Include）を作成してフックに登録します[^extension-points-docs]。 | 標準コード未変更のため、Skipped Changesは0件となります。 |
| **第2優先** | 独立した前後処理として切り出し可能である | 既存のOOTB Business Ruleは編集せず、新規のScoped Applicationまたは別名のカスタムBusiness Ruleを追加します。 | 新規レコードのため、Skipped Changesは0件となります。 |
| **第3優先** | 標準メソッドの内部挙動の置換が必要で、`SNC` ペアリング構造が存在する | `*SNC` クラスは未変更に保ち、子クラス（非SNC側）で対象メソッドのみをオーバーライドします。 | `*SNC` 側の更新は自動適用され、影響範囲が子クラス単一メソッドに限定されます。 |
| **最終手段** | `SNC` 構造を持たない単一OOTBスクリプトの挙動変更が不可欠である | ARB（アーキテクチャレビュー委員会）の承認のもとで変更し、ATF回帰テストをセットで作成します。 | 次回アップグレード時にSkipped Changesが発生し、手動マージが必要となります。 |

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

アップグレード耐性設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **Script Include拡張** | Extension Pointの実装、またはSNCペアリングの子クラスでの最小限のメソッドオーバーライドを採用します[^extension-points-docs]。 | `*SNC` クラスや単一構造のOOTB Script Includeのコード行を直接書き換えます。 |
| **Business Rule追加** | 独自の入力検証や連動処理は、新規のカスタムBusiness Ruleとして別レコードで作成します[^wrapper-pattern]。 | 既存のOOTB Business Ruleの条件式やスクリプト欄に自社固有のロジックを追記します。 |
| **Service Portal Widget** | OOTB Widgetはそのまま利用し、CSS変数やオプションスキーマ、または新規カスタムWidgetの配置で対応します。 | OOTB Widgetを複製（Clone）または直接編集して標準の更新追従を断ち切ります。 |
| **アップグレード後対応** | Upgrade CenterとATFテストスイートを連動させ、発生したSkipped Changesを即座にトリアージして解消します[^skipped-changes-best-practices]。 | Skipped Changesを未確認のまま一括で `Reviewed / Retain` として処理し、技術的負債を蓄積させます。 |

## 5. 実務上の注意点・現場のハマりどころ

実機開発やアップグレード検証において、アーキテクトが直面しやすい仕様上の注意点を整理します。

### 5.1 独立カスタムラッパー（`IncidentUtilsCustom`）作成に伴う「負債の移転」問題

OOTBの `IncidentUtils` を汚さないために、`IncidentUtilsCustom` という完全に別名のScript Includeを新規作成する手法が採られることがあります。一見すると標準クラスを変更していないためクリーンに見えますが、ここには「負債の移転」という問題が存在します。

新しく作った `IncidentUtilsCustom` を動作させるためには、結局のところ「それを呼び出しているOOTBのBusiness Rule、UI Action、またはFlow」のコードを書き換えて、呼び出し先を `new IncidentUtilsCustom()` に変更しなければなりません。その結果、Script Include側のSkipped Changesは防げたとしても、呼び出し元である多数のOOTB Business RuleやUI ActionがすべてSkipped Changesとして計上されます。標準の呼び出し元を書き換える必要がある場合は、別名クラスを新設するのではなく、第3章で解説した標準のSNCペアリング子クラス（`IncidentUtils`）側でオーバーライドする方が、変更箇所を1レコードに集約できます。

### 5.2 OOTBレコードのInactivate（`active = false`）もSkipped Changes対象となる仕様

「OOTBのBusiness Ruleのスクリプトは書き換えず、`Active` チェックボックスを外して（`active = false` にして）無効化した上で、自作のBusiness Ruleを新設すればSkipped Changesにならない」という認識は正確ではありません。

`active` フィールドを `true` から `false` へ変更する操作自体が、対象OOTBレコードに対する更新として `sys_update_xml` に記録されます。そのため、次回のファミリーアップグレードでServiceNow社がそのOOTB Business Ruleに修正を加えた場合、顧客側で `active = false` に変更されているため競合と判定され、Skipped Changes（Priority 1〜2）としてリストアップされます。もちろん、スクリプト本体を複雑に書き換えた場合と比べて3-Wayマージの確認工数は大幅に小さくなりますが、「無効化であっても `sys_update_xml` に記録されアップグレード時の確認対象になる」という仕様を前提として変更管理を行う必要があります。

### 5.3 オーバーライドしたメソッド内でのSNC親クラス呼び出しと変更追従

SNCペアリング構造の子クラス（`IncidentUtils`）でメソッドをオーバーライドした際、親クラス（`IncidentUtilsSNC`）の同名メソッドのコードを丸ごとコピー＆ペーストして一部だけを書き換えると、将来のアップグレードで親クラス側のロジックが改善されても、子クラス側が古いコピーコードを実行し続けるため新機能が反映されません。

前処理や後処理を追加するだけであれば、子クラスのメソッド内から `IncidentUtilsSNC.prototype.myMethod.call(this, arg1)` のように親クラスのメソッドを呼び出し、標準ロジックの本体は常に `SNC` クラス側で実行させる設計が有効です。

なお、non-SNC 側でのオーバーライドは `*SNC` クラス自体を書き換えないため `*SNC` 側に Skipped Changes を発生させない反面、**「親クラス側のバグ修正やセキュリティパッチが自動適用されても、子クラス側でメソッド全体を上書きしていると Skipped Changes の警告が出ないまま古い処理で上書き（シャドウイング）され続ける」** というトレードオフがあります。やむを得ずメソッド全体を置換した場合は、アップグレード時に `sys_upgrade_history` やリリースノートで親 `*SNC` クラスの変更有無を意図的に監視し、ATF で回帰検証する運用が不可欠です。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、Extension Pointとアップグレード管理画面を確認する手順は以下の通りです。

1. **Scripted Extension Points一覧と定義の確認（`sys_extension_point_list.do`）**
   - モジュール: `System Extension Points > Scripted Points`
   - 確認内容: 標準で提供されている拡張ポイントの一覧、インターフェースのサンプルコード（`example`）、および関連リストの `Implementations`（`sys_extension_instance`）を確認します。

   ![PDI実機検証：Extension Point定義画面 - ActionTypeFactory (sys_extension_point)](https://lh3.googleusercontent.com/d/1olFIng7BhKkxr3g5kjrcqAO89bqMIO6W?v=2)
   *▲ 図6-1：PDI実機における `Extension Point`（`ActionTypeFactory`）の定義画面。`Example` 欄に実装インターフェースのテンプレートが提示されており、下部の `Implementations` 関連リストから登録済みの拡張実装クラス（`PlaybookActionTypeHandler` 等）を確認できます。*

2. **SNCペアリング構造のScript Include確認（`sys_script_include_list.do`）**
   - モジュール: `System Definition > Script Includes`
   - 確認内容: `nameSTARTSWITHIncidentUtils` で検索し、実装本体を持つ `IncidentUtilsSNC` と、それを継承する空の `IncidentUtils` の2階層構造を確認します。

   ![PDI実機検証：Script Includes一覧画面 - IncidentUtils / SNCペアリング (sys_script_include.list)](https://lh3.googleusercontent.com/d/12yzyeawoP106fBM-YvN0fQW-57B268GK?v=2)
   *▲ 図6-2：PDI実機における `sys_script_include.list` の検索結果画面。`IncidentUtils` と `IncidentUtilsSNC`、`SOWIncidentUtils` と `SOWIncidentUtilsSNC` のように、標準実装（`*SNC`）と拡張用サブクラスがペアで構成されていることが確認できます。*

   ![PDI実機検証：Script Include画面 - IncidentUtils継承コード](https://lh3.googleusercontent.com/d/1wwKiv3hRBsgewyJHprCofHK2D5UvWp5A?v=2)
   *▲ 図6-3：`IncidentUtils` のスクリプト画面。`Object.extendsObject(IncidentUtilsSNC, ...)` により親クラスを継承しており、標準ロジック本体を汚さずに必要なメソッドのみをオーバーライドできる構造となっています。*

3. **Upgrade CenterとSkipped Changesの3-Wayマージ画面確認（`sys_upgrade_history_list.do`）**
   - モジュール: `System Upgrades > Upgrade Center > Upgrade Monitor`（または `sys_upgrade_history_list.do`）
   - 確認内容: 最新のアップグレード履歴レコードを開き、`Skipped Changes to Review` 関連リストと `Resolve Conflicts`（3-Way Visual Merge）の比較画面を確認します。

   ![PDI実機検証：System Upgrades履歴一覧画面 (sys_upgrade_history.list)](https://lh3.googleusercontent.com/d/11lqyo4emh_wi0Pr-NZcJVazYo3LaaeKq?v=2)
   *▲ 図6-4：PDI実機における `sys_upgrade_history.list` 画面。各アプリ／プラグインの適用履歴とともに `Changes skipped`・`Changes applied`・`Changes processed` の件数が記録されており、スキップされたレコードの有無を一覧で把握できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 17で解説したOOTB保護とアップグレード耐性設計の原則は以下の3点に集約されます。

- **Extension Pointと新規レコード分離の優先**: 標準コードへの直接編集を避け、`sys_extension_point` や独立した新規オブジェクトの追加によってSkipped Changesの発生をゼロに近づけます。
- **SNCペアリング境界の厳守と呼び出し元の保護**: `*SNC` クラスの編集や呼び出し元OOTBレコードの書き換え（負債の移転）を避け、指定された拡張用サブクラス内で最小限のオーバーライドを行います。
- **OOTB変更の例外審査とATF回帰テストの連動**: やむを得ずOOTBレコードを変更（無効化を含む）する場合は設計審査の対象とし、アップグレード直後に自動検証できるATFテストを必ずセットで整備します。

:::note info
次回（Day 18 / 12月18日 朝7:00公開予定）は、コーディング規約違反やアンチパターンをコミット時に自動検出する「トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 16: テスト容易性とアップグレード耐性を両立：Scoped Application境界とRCAカプセル化](https://qiita.com/mucho243/items/4f1cbfc3e9c5d49682bd) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 18: トリガー連動のCIゲートウェイ：Instance Scanで技術的負債を常時検知する](https://qiita.com/mucho243/items/9e9b9e5a46b4efa5c18b) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day17.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day17.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^upgrade-engine-docs]: [ServiceNow Product Docs - Review Upgrade History and Skipped Changes](https://www.servicenow.com/docs/r/platform-administration/upgrade-center/uc-review-history.html)

[^skipped-changes-best-practices]: [ServiceNow Product Docs - Process Skipped Records](https://www.servicenow.com/docs/r/platform-administration/upgrade-center/uc-process-skipped-records.html)

[^extension-points-docs]: [ServiceNow Product Docs - Extension Points and APIs](https://www.servicenow.com/docs/r/api-reference/web-services/extension-points.html)

[^wrapper-pattern]: [ServiceNow Product Docs - Upgrades Planning Checklist and Customization Best Practices](https://www.servicenow.com/docs/r/release-notes/upgrades-planning-checklist.html)

[^script-includes-custom]: [ServiceNow Product Docs - Script includes and customization](https://www.servicenow.com/docs/r/it-service-management/customize-script-includes-itsm.html)