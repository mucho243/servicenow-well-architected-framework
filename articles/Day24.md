> ◀ [Day 23: サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](https://qiita.com/mucho243/items/62e9142c0877172b7197) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 25: ルールを組織に定着させる最終章：Well-Architected全24項目診断とARB・ADR](https://qiita.com/mucho243/items/65913592cee5a7d6c506) ▶

---

## はじめに：結論と本稿の目的

複数のワークフローや外部APIを自律的に選択・連続実行する自律型AIエージェント（Agentic Workflows）の本番導入では、最小権限の原則（PoLP）に基づく実行スコープの隔離と、Kill SwitchおよびHuman-in-the-Loop（HITL）承認ゲートによる多層統制の実装が結論となります。

ServiceNowの公式技術基準『ServiceNow AI Agent Well-Architected Review (2026)』では、AI Control Towerによる全社エージェントの監視、Agent Containment Listによる緊急隔離、および再帰呼び出し遮断（`aia-kill-switch`）を組み合わせたガバナンス構造が定義されています[^ai-agent-war][^ai-control-tower]。

一方、OWASP Top 10 for LLM（LLM06:2025）が指摘する「Excessive Agency（過剰な自律権限）」への対策を行わないままエージェントに広範な更新権限を付与した場合、現場では以下の3つの技術的・運用的な問題が発生します[^owasp-llm]。

- **無限再帰ループによるセマフォとCPUの枯渇**: エージェントが障害調査中に更新したレコードが自身の起動トリガーを再発火させ、データベース更新と推論リクエストが連鎖してインスタンスのリソースを占有します。
- **外部システムへの意図しない変更操作**: 推論時の誤判定（ハルシネーション）や不十分なパラメータ検証により、外部クラウドのインスタンス停止やアカウント削除APIが承認なしで実行されます。
- **特権コンテキストの悪用とアクセス制御の迂回**: システム管理者権限（`System` / `admin`）で稼働するエージェントが間接プロンプトインジェクションに誘導され、本来要求者がアクセスできない機密テーブルのデータを抽出・変更します。

本稿では、AI Control Towerによるエージェント統制アーキテクチャ、再帰ループ防止とKill Switch Protocolの物理挙動、Flow Designerを用いたHITLゲート設計、および実務上の注意点を解説します。

## 1. エージェント統制基盤：AI Control Towerと最小権限設計

ServiceNowにおける自律型AIエージェントの運用基盤は、統合管理を行う「AI Control Tower」、エージェント間の通信・コンテキスト共有を担う「AI Agent Fabric」、および個別スキルとツールを構成する「Now Assist Skill Kit」の3要素で構成されます[^ai-agent-war][^ai-control-tower][^now-assist-skill-kit]。

- **AI Control Tower**: 組織内の全AIエージェントの稼働監視、Agent Containment List（隔離リスト）の管理、およびKill Switch Protocolの発動を担うガバナンスコンソールです[^ai-control-tower]。
- **AI Agent Fabric**: 複数の専門エージェント間でのタスク委譲や、外部エージェントとのセキュアなメッセージングを制御する通信レイヤーです。
- **Now Assist Skill Kit（`sn_nowassist_skill_config`）**: カスタムプロンプト、呼び出し可能なツール（Flow ActionやScript）、および入出力のJSON Schema定義をバインドする構成基盤です[^now-assist-skill-kit]。
- **Control Enforcement Points（CEP / PEP）**: ServiceNowインスタンス内部だけでなく、Okta / Entra ID（認証セッション）やAWS Bedrock / Azure AI Foundry（推論基盤）など、遮断命令を強制適用する各制御ポイント（公式ドキュメントでは Policy Enforcement Point: PEP とも表記）を指します[^ai-agent-war][^agent-containment]。

Excessive Agency（過剰な自律権限）を防ぐため、エージェントの構築時には以下の3つの最小権限設計（PoLP）を適用します[^ai-agent-war][^owasp-llm]。

1. **Scoped Applicationによる実行境界の分離**: エージェントにバインドするツールやスクリプトは、Globalスコープではなく専用のScoped Application内に配置します。Cross-Scope Privileges（`sys_scope_privilege`）とRestricted Caller Access（RCA）によって、アクセス可能なテーブルとAPIを明示的に制限します。
2. **実行コンテキストの委譲（Run as Caller）**: エージェントがバックグラウンドでツールを実行する際、`Run as System`（管理者権限）での無制限実行を避け、要求元ユーザーのセッション権限（`Run as Caller`）を引き継いで実行します。これにより、既存のACLやSecurity Data Filtersによるデータ保護がSQLレベルでそのまま適用されます。
3. **入力パラメータのJSON Schema検証**: エージェントがツールへ渡す引数には自由形式の文字列を許容せず、`sn_nowassist_skill_config` およびFlow Actionの入力定義において、データ型、許容値リスト（Enum）、正規表現パターンによる厳密なバリデーションを設定します[^now-assist-skill-kit]。

## 2. 再帰ループ防止とKill Switch Protocolの遮断シーケンス

自律型エージェントの安全統制では、通常の運用中に発生する「再帰ループの自動遮断」と、セキュリティインシデント発生時に発動する「緊急隔離（Kill Switch Protocol）」の2段階の停止機構を設計します[^ai-agent-war][^ai-control-tower]。

### 2.1 再帰暴走を遮断するaia-kill-switchと深度カウンター

プラットフォーム標準のサーキットブレーカー機能として、`aia-kill-switch`（AI Agent Kill Switch）が提供されています。同一トランザクションまたは同一レコードに対して短時間に連続したAIトリガーイベントが発生した際、異常な反復呼び出しを検知して自動遮断します。

さらに、アプリケーション設計側の防御策として、Flow Designerやスクリプトの実行コンテキスト内に「再帰深度カウンター（`agent_execution_depth`）」を組み込む設計パターンが推奨されます[^ai-agent-war]。

- **深度カウンターのインクリメント**: 親エージェントが子エージェントや後続の更新ワークフローを呼び出すたびに、`agent_execution_depth` の値を1ずつ加算します。
- **閾値超過時のエスカレーション**: 深度が事前に定めた上限（例：最大3回）に達した時点で自律実行を停止し、対象レコードのステータスを人間による確認待ち（`State = On Hold`, `Reason = Awaiting Human Review`）へ遷移させます。

### 2.2 Agent Containment Listと外部CEP連携による緊急隔離

不正な挙動や攻撃が検知された際、AI Control Towerの「Agent Containment List（エージェント隔離リスト）」からKill Switch Protocolを発動します[^ai-control-tower]。この遮断処理はServiceNowインスタンス内部の停止にとどまらず、外部のControl Enforcement Points（CEP）への非同期APIコールを伴うシーケンスとして実行されます[^ai-agent-war]。

```text
[Security Incident / Anomaly Detected]
                  |
                  v
[AI Security Operator (sn_ai_security.operator) activates Kill Switch]
                  |
                  v
[AI Control Tower: Trigger Kill Switch Protocol]
                  |
  +---------------+---------------+---------------+
  | (Async CEP Enforcement Call)  |               |
  v                               v               v
[Control Enforcement Point 1]   [Control Enforcement Point 2]   [Control Enforcement Point 3]
  - ServiceNow Instance           - Okta / Entra ID               - AWS Bedrock / Azure AI
  - Agent State -> Contained      - Revoke Access Tokens          - Revoke IAM Role / API Key
  - Abort Running Flows           - Terminate Active Sessions     - Abort In-flight Inferences
  +---------------+---------------+---------------+
                  |                               |
                  +---------------+---------------+
                                  |
                                  v
[All CEPs Confirm Enforcement -> Immutable Audit Trail Generated (sys_audit)]
```

1. **隔離命令の発動と職務分掌**: Kill Switchを発動できる権限は、開発者とは分離されたセキュリティ運用ロール（`sn_ai_security.operator`）またはAIガバナンス責任者ロール（`sn_ai_governance.ai_steward`）のみに付与します。
2. **各CEPへの非同期遮断リクエストの送信**: AI Control Towerは対象エージェントの状態を `Contained`（隔離中）へ更新し、同時に各CEPへ遮断命令を送信します。ServiceNow内では実行中のFlowコンテキストを強制終了（Aborted）し、IDプロバイダー（Okta / Entra ID等）ではOAuthトークンを失効させ、外部推論基盤（Bedrock / Azure AI等）ではAPIキーやIAMロールの権限を一時停止します。
3. **監査証跡（Audit Trail）の記録**: すべてのCEPから遮断完了の応答を受信した時点で隔離プロセスが完了し、発動者、発動日時、および各CEPの応答結果が `sys_audit` テーブルへ記録されます[^ai-control-tower]。

## 3. Human-in-the-Loop（HITL）ゲート設計パターン

業務操作の影響度とリスクに応じて、人間の承認を介在させるHuman-in-the-Loop（HITL）ゲートを設計します[^ai-agent-war]。この自律性レベル（Level 1〜3）は固定のシステム設定ではなく、Flow Designerのステートマシンと承認アクション（`Ask for Approval`）を用いて実装する設計パターンです。

| 自律性レベル | 実行モデル | 対象業務の具体例 | Flow Designerにおける実装方式 |
| :--- | :--- | :--- | :--- |
| **Level 1: 完全自動実行** | 人間の介在なしで即時実行 | ログ収集、診断スクリプト実行、ナレッジ検索、低リスクチケットの分類 | ツールを連続実行し、実行結果を `work_notes` に記録して完了します。 |
| **Level 2: 条件付き自動実行 (HITL)** | 人間の承認後にツールを実行 | サービス再起動、セキュリティグループ変更、クラウドリソースの追加 | `Ask for Approval` アクションでFlowを一時停止（Waiting）し、承認後に後続ツールを実行します。 |
| **Level 3: 手動支援 (Co-Pilot)** | 計画とドラフト生成のみ（実行権限なし） | DBスキーマ変更、全社ファイアウォール設定変更、アカウント削除 | 実行計画とスクリプト案をチケットへ提示するのみで、更新用ツール自体はエージェントにバインドしません。 |

Level 2（HITL）におけるFlow Designerの状態遷移は以下の通りです。

```text
[Agent Diagnoses Incident & Selects Tool]
           |
           v
[Evaluate Risk Score & Impact]
           |
    +------+------+
    |             |
[Risk < Threshold]  [Risk >= Threshold]
    |             |
    v             v
[Auto Execute]  [Ask for Approval (sysapproval_approver)]
                  +-- Flow State: Waiting (Suspended)
                  +-- Notify Approver (IT Service Manager)
                          |
                  +-------+-------+
                  |               |
             [Approved]       [Rejected]
                  |               |
                  v               v
            [Resume Flow &]  [Abort Execution &]
            [Execute Tool ]  [Record Reason in Work Notes]
```

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

自律型AIエージェントの権限設計および安全統制における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **実行権限とスコープ設計** | ツールを専用Scoped Appに隔離し、`Run as Caller` で要求者のACL権限を引き継いで実行します[^ai-agent-war]。 | Globalスコープで `Run as System`（`admin` 権限）を付与し、全テーブルの読み書きが可能な汎用エージェントを作成します[^owasp-llm]。 |
| **再帰ループの防止** | 標準の `aia-kill-switch` に加え、更新トリガー条件でのAI自身の除外と `agent_execution_depth` カウンターを実装します。 | インシデントの無条件 `Updated` トリガーでエージェントを起動し、自身の `work_notes` 追記によって無限ループを発生させます。 |
| **緊急停止と隔離プロトコル** | AI Control TowerのAgent Containment Listと外部CEP連携を構成し、異常時にトークンとFlowを即時遮断します[^ai-control-tower]。 | 緊急停止の手段を用意せず、問題発生時に管理者が手動でスクリプトやプラグインを1つずつ無効化します。 |
| **高リスク操作の統制** | 本番環境の状態を変更する操作には、Flow Designerの `Ask for Approval` によるHITL承認ゲートを必須とします[^ai-agent-war]。 | サーバー再起動や外部アカウント削除などの破壊的操作を、承認ゲートなしのLevel 1（完全自動）で実行させます。 |

## 5. 実務上の注意点・現場のハマりどころ

自律型AIエージェントの実装・検証において、アーキテクトが直面しやすい3つの技術的な注意点を整理します。

### 5.1 エージェント自身のワークノート追記によるUpdatedトリガー再発火ループ

現場の実装で最も発生しやすい事故が、イベントトリガーの自己循環による無限ループです。たとえば、「インシデントが更新（`Updated`）されたら起動し、原因調査を行って結果を `work_notes` に書き込むエージェント」を構成したとします。

このとき、エージェントが `work_notes` を更新した処理自体が `incident` テーブルの `Updated` イベントを発生させるため、直後に同じエージェントが再度トリガーされます。プラットフォームの `aia-kill-switch` が最終的に遮断するまでの間にも、不要なLLM推論クレジット（Assists）とセマフォが消費されます。対策として、トリガー条件に「更新者がAIエージェントのサービスアカウントではないこと（`sys_updated_by != <agent_user>`）」を明示するとともに、コンテキスト変数 `agent_execution_depth` による回数制限を必ず併用します。

### 5.2 Kill Switchにおける外部CEP非同期連携のタイムラグとPDI検証制約

AI Control TowerのKill Switchは、ボタン押下と同時にすべての外部通信が物理的に0ミリ秒で切断されるわけではありません[^ai-agent-war]。ServiceNowインスタンス内のFlow強制終了と同時に、Okta等のIDプロバイダーやAWS Bedrock / Azure AI等の外部推論基盤（CEP）に対してトークン失効やセッション切断の非同期APIコールを送信するアーキテクチャとなっています。そのため、すでに外部クラウド側へ送信済みの推論リクエストや実行中の外部ジョブが完全に停止するまでには数秒〜数十秒の非同期連携ラグが生じる点を考慮し、外部システム側でも冪等性（Idempotency）を担保しておく必要があります。

また、Day 23のNow Assistと同様に、無償のPDI（Personal Developer Instance）ではAI Control Towerの商用機能や外部CEPとの本番相当の連携は検証できません。Kill SwitchやAgent Containment Listの動作確認は、商用ライセンスが適用されたSub-production環境またはPartner Demo Hub環境で実施する必要があります。

### 5.3 ツール引数の自由文字列許容によるインジェクションリスクとJSON Schema検証

Now Assist Skill KitでエージェントにFlow ActionやScript Includeをツールとしてバインドする際、入力パラメータを単なる `String`（自由文字列）として定義すると、LLMがプロンプトインジェクションに誘導された際に不正なクエリ条件（Encoded Queryの改ざん等）や意図しない対象IDを引数に埋め込むリスクがあります[^owasp-llm][^now-assist-skill-kit]。

ツールを定義する際は、`sn_nowassist_skill_config` の入力スキーマ設定において、JSON Schemaによる型制約、文字数上限、`sys_id` の32文字16進数正規表現チェック（`^[0-9a-f]{32}$`）、または許可された操作種別のEnum指定を強制し、ツール実行前の段階で不正な引数を機械的に拒絶する実装が不可欠です。

## 6. 実機検証のポイント

第5.2節の通り無償PDIではAI Control Tower等の商用機能が制限されるため、商用ライセンスが適用されたSub-production環境またはPartner Demo Hub環境において、エージェントのスキル定義と統制機能を確認する手順は以下の通りです。

1. **Now Assist Skill Kitのスキル定義と入力スキーマの確認（`sn_nowassist_skill_config_list.do`）**
   - モジュール: `Now Assist Custom Skills > Skills`
   - 確認内容: スキルにバインドされたツール（Tools）のスコープ設定と、入力パラメータのJSON Schemaバリデーション定義を確認します。
2. **AI Control Towerのエージェント監視ダッシュボードの確認**
   - モジュール: `AI Control Tower > Agent Monitoring`
   - 確認内容: 登録されている各AIエージェントの稼働ステータス（`Active`、`Idle`、`Contained`）およびツール呼び出し回数のトレースログを確認します。
3. **Agent Containment List（エージェント隔離画面）の確認**
   - モジュール: `AI Control Tower > Security > Agent Containment`
   - 確認内容: `sn_ai_security.operator` ロール保持者のみが実行可能な `Contain Agent` アクションと、隔離実行後の監査ログ（`sys_audit`）記録を確認します。
4. **Flow DesignerにおけるHITL承認ゲートの動作確認**
   - モジュール: `Process Automation > Flow Designer`
   - 確認内容: 高リスク操作の前に配置した `Ask for Approval` アクションによってFlowが `Waiting` 状態で一時停止し、承認完了後に後続のツール実行が再開される挙動を確認します。

## 7. まとめ：アーキテクチャ設計の3原則

Day 24で解説した自律型AIエージェントの安全統制原則は以下の3点に集約されます。

- **最小権限とスコープ隔離の徹底**: エージェントのツールは専用のScoped Application内に封じ込め、`Run as Caller` の権限委譲とJSON Schema検証によってExcessive Agencyを防止します。
- **二段構えの暴走停止機構**: 更新トリガーの自己除外と `agent_execution_depth` カウンターで再帰ループを防ぎ、緊急時にはAI Control TowerのKill Switchと外部CEP連携によってセッションを遮断します。
- **リスクに応じたHITL承認ゲートの配置**: データの参照や診断は自動実行（Level 1）としつつ、システム状態を変更する操作にはFlow Designerの承認ゲート（Level 2）または手動実行（Level 3）を適用します。

:::note info
次回（最終回・Day 25 / 12月25日 朝7:00公開予定）は、これまでの全24回の設計原則を組織に定着させる「Well-Architected全24項目自己診断チェックリストとARB・ADRガバナンス」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 23: サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](https://qiita.com/mucho243/items/62e9142c0877172b7197) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 25: ルールを組織に定着させる最終章：Well-Architected全24項目診断とARB・ADR](https://qiita.com/mucho243/items/65913592cee5a7d6c506) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day24.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day24.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^ai-agent-war]: [ServiceNow Community - ServiceNow AI Agent Well-Architected Review: A Framework for Production-Ready Agentic Use Cases](https://www.servicenow.com/community/ceg-ai-coe-articles/servicenow-ai-agent-well-architected-review-a-framework-for/ta-p/3519547)

[^owasp-llm]: [OWASP GenAI - LLM06:2025 Excessive Agency](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)

[^ai-control-tower]: [ServiceNow Product Docs - AI Control Tower Landing Page](https://www.servicenow.com/docs/r/intelligent-experiences/aict-landing.html)

[^now-assist-skill-kit]: [ServiceNow Product Docs - Now Assist Skill Kit Landing Page](https://www.servicenow.com/docs/r/intelligent-experiences/now-assist-skill-kit/now-assist-skill-kit-landing.html)

[^agent-containment]: [ServiceNow Product Docs - Configure AI agent containment automatically](https://www.servicenow.com/docs/r/intelligent-experiences/gov-pol-configure-ai-agent-containment.html)