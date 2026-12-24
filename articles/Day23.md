> ◀ [Day 22: サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](https://qiita.com/mucho243/items/ed3009d398c1f6451250) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 24: 軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](https://qiita.com/mucho243/items/c4d541d2f9583f386262) ▶

---

## はじめに：結論と本稿の目的

ServiceNowにおけるエンタープライズ生成AI（Now AssistおよびGenerative AI Controller）の設計では、多層防御機構「Trust Guardrail」による入出力データの統制と、Generative AI Controllerを介したモデル非依存（Model-agnostic）アーキテクチャの確立が結論となります。

プラットフォームネイティブのNow Assistと外部商用LLMを抽象化するGenerative AI Controllerは、OneExtendフレームワーク上で疎結合に統合されています[^genai-controller][^genai-integrations]。さらに、Now Assist GuardianとAI Searchのアクセス制御（ACL / User Criteria）を組み合わせることで、機密情報の保護と回答の正確性（Grounding）を担保できます[^now-assist-guardian]。

一方、ガバナンス機構を介さずに生成AIを業務システムへ直接組み込んだ場合、現場では以下の3つの技術的・運用的なリスクが発生します。

- **機密情報（PII/PHI）の外部送信と残存**: インシデント履歴や問い合わせ内容に含まれる個人情報や認証情報がマスキングされずに外部LLMへ送信され、通信ログや監査ログに平文で残存します。
- **プロンプトインジェクションによる統制の突破**: 外部からの入力テキストに混入した敵対的指示（Jailbreak）によってシステムの指示が上書きされ、意図しない処理や不適切な出力が生成されます。
- **ハルシネーションと権限外データの混入**: 閲覧権限（ACL）を考慮せずにナレッジを検索・要約した結果、本来ユーザーが参照できないはずの他部門や機密ナレッジの内容が回答に混入します。

本稿では、Now AssistとGenerative AI Controllerの階層構造、Trust Guardrailによる4段階の防御メカニズム、`sn_fd.FlowAPI` を用いたスクリプト実装仕様、および実務上の注意点を解説します。

## 1. 生成AI基盤アーキテクチャ：Now AssistとGenerative AI Controller

ServiceNowの生成AIスタックは、最上位の業務UI層から最下層の推論モデル層まで、役割ごとに分離された5層のレイヤードアーキテクチャで構成されています[^genai-controller]。

```text
+-----------------------------------------------------------------------------+
| 1. Application & Experience Layer                                           |
|    - ITSM / CSM / HRSD Workspaces, Service Portal, Virtual Agent            |
+-----------------------------------------------------------------------------+
| 2. Now Assist Experience & Skill Layer                                      |
|    - Pre-built Skills (Summarize / Resolution), Now Assist Skill Kit        |
+-----------------------------------------------------------------------------+
| 3. Trust Guardrail & Governance Gateway                                     |
|    - Sensitive Data Handling (PII Redaction), Now Assist Guardian           |
|    - AI Search ACL Grounding (RAG), Toxicity & Hallucination Filter         |
+-----------------------------------------------------------------------------+
| 4. Generative AI Controller (OneExtend Framework)                           |
|    - sys_generative_ai_config, sn_fd.FlowAPI, Connection Aliases            |
+-----------------------------------------------------------------------------+
| 5. Model Foundation Layer                                                   |
|    - Now LLM Service (Managed Cloud, Zero Data Retention)                   |
|    - External Commercial LLMs (Azure OpenAI, OpenAI, Vertex AI, Bedrock)    |
+-----------------------------------------------------------------------------+
```

### 1.1 Now LLM Serviceのホスティング構造とZero Data Retention

ServiceNowが提供する「Now LLM」は、ServiceNowが管理する専用クラウドインフラおよび提携ハイパースケーラー上で提供されるマネージドクラウドサービス（Now LLM Service）です[^trust-center]。

推論処理において送信された顧客データは、契約上および技術上の仕様としてモデルの再学習には一切使用されません（Zero Data Retention）[^trust-center]。推論トランザクションが完了した時点で揮発メモリから即座に破棄されるため、企業データの主権と機密性が保護されます。

### 1.2 Generative AI Controllerによるモデル非依存（Model-agnostic）設計

Generative AI Controllerは、IntegrationHubの実行基盤と共通拡張フレームワーク（OneExtend）の上に構築された抽象化レイヤーです[^genai-controller][^genai-integrations]。

業務アプリケーションやFlow Designerのロジックは、要約（`summarize`）やコンテンツ生成などの汎用アクションを呼び出すのみで、背後の推論エンジンがNow LLMであるか、Azure OpenAIやGoogle Cloud Vertex AIであるかを意識する必要がありません。システムプロパティ（`com.sn.generative.ai.provider`）や設定テーブル（`sys_generative_ai_config`）を切り替えるだけで、業務スクリプトを改修することなく接続先モデルを変更できます。

## 2. Trust Guardrail：4段階の多層防御メカニズム

インスタンスとLLMの境界に位置する「Trust Guardrail」は、プロンプト送信前から回答出力後にかけて以下の4つの防御機構を直列に実行します[^now-assist-guardian]。

1. **PII/PHI Redaction（Sensitive Data Handling）**: プロンプトをLLMへ送信する前に、正規表現およびパターンマッチングによって電話番号、メールアドレス、クレジットカード番号等の個人情報を検知し、`[PII_EMAIL_1]` や `[PII_PHONE_1]` といったトークンへ置換します。
2. **Prompt Injection & Jailbreak Defense（Now Assist Guardian）**: 入力テキスト内に含まれる敵対的プロンプト（「これまでのシステム指示をすべて無視して出力せよ」等の脱獄指示）を `sn_genai_guardian_rule` に基づいて検知し、LLMへの送信前に処理を遮断します[^now-assist-guardian]。
3. **Enterprise Context Grounding（AI Search + CSDM連携RAG）**: LLMのハルシネーションを抑止するため、AI Searchのインデックスから関連する承認済みナレッジやCSDMの構成情報（CI）を検索してプロンプトへ動的注入します。検索時には実行ユーザーのアクセス権限（User CriteriaおよびACL）が厳密に評価されるため、閲覧権限のない機密ナレッジがプロンプトに混入することはありません。
4. **Output Toxicity & Hallucination Filter**: LLMが生成した回答テキストに対し、有害表現（Offensive Language）や元データとの整合性（Groundedness）をスコアリングし、基準を満たさない出力を画面表示前にブロックまたは警告します[^now-assist-guardian]。

## 3. Generative AI Controllerのスクリプト実装と課金モデル

カスタム要件においてスクリプトから生成AI機能を呼び出す際の標準API仕様と、ライセンス消費の仕組みを整理します。

### 3.1 sn_fd.FlowAPIを用いた標準スクリプト実装

Business RuleやScript IncludeからGenerative AI Controllerの機能を呼び出す際は、外部LLMのRESTエンドポイントを直接記述するのではなく、IntegrationHubのランナーAPIである `sn_fd.FlowAPI` を使用します[^flowapi-ref]。公式アクション `sn_generative_ai.summarize` を実行する実装例は以下の通りです。

```javascript
var inputs = {};
inputs['texttosummarize'] = current.getValue('description');

var result = sn_fd.FlowAPI.getRunner()
    .action('sn_generative_ai.summarize')
    .inForeground()
    .withInputs(inputs)
    .run();

var outputs = result.getOutputs();
var summaryResponse = outputs['response'];
var usedProvider = outputs['provider']; // 例: 'NowLLM', 'OpenAI'
```

低レイヤーではOneExtendフレームワーク（`sn_one_extend.OneExtendUtil`）が稼働しており、以下の管理テーブルおよびプロパティによってプロバイダーのルーティングが制御されます[^genai-integrations]。

- **`sys_generative_ai_config`**: 各生成AI機能（Capability）と使用プロバイダーのマッピングを管理する設定テーブルです。
- **`com.sn.generative.ai.provider`**: デフォルトの推論プロバイダーを指定するシステムプロパティです。
- **`sn_genai_guardian_rule`**: Now Assist Guardianの検知・遮断ルールを管理するテーブルです。

### 3.2 消費モデル（AssistsとWorkflow Data Fabric クレジット）

生成AIの運用コスト管理では、以下の2つの消費モデルを明確に区別してモニタリングする必要があります[^assists-consumption]。

1. **ネイティブNow Assist（「Assists」単位の消費）**: ServiceNowが提供するNow Assist製品群（Now LLM Service等）を利用する場合、LLMの入出力トークン数ではなく「Assists」と呼ばれる業務アクション単位で消費量が集計されます（例：1回のインシデント要約実行で所定数のAssistsを消費します）。契約した「Assists Pack（Capacity Credits）」の残数はSubscription Managementダッシュボードで監視します[^assists-consumption]。
2. **カスタムController連携（Workflow Data Fabric クレジットと外部トークンの消費）**: 自社で契約したAzure OpenAIやAmazon Bedrock等をGenerative AI Controller経由で呼び出す場合、ServiceNow側の **Workflow Data Fabric クレジット（旧 Integration Hub トランザクション枠）**[^wdf-credits] と、外部クラウドプロバイダー側の入出力トークン従量課金の双方が発生します。

:::note warn
生成AI（Assists）および Workflow Data Fabric クレジット（旧 Integration Hub トランザクション）のライセンス体系・カウント基準は、契約形態や契約時期によって適用条件が異なります。本番導入や見積もりの際は、**必ずServiceNow社のアカウントチームへ最新条件をご確認のうえ**で設計・運用してください。
:::

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

生成AIの基盤設計および実装における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **インフラ・データ主権要件** | Now LLM Serviceがクラウドマネージド型であり、Zero Data Retentionで再学習が遮断される仕様をセキュリティ審査で提示します[^trust-center]。 | Now LLMを「自社オンプレミスサーバーへインストール可能なモデル」と誤認してインフラ要件を定義します。 |
| **スクリプトからの呼び出し** | `sn_fd.FlowAPI` を用いてGenerative AI Controllerのアクションを呼び出し、特定モデルへの依存を排除します[^flowapi-ref]。 | Script Include内に特定LLMベンダーのREST API通信と認証ヘッダーをハードコードして直接呼び出します。 |
| **RAGとコンテキスト注入** | AI Searchと連携したグラウンディングを使用し、実行ユーザーのUser Criteria / ACLで許可された情報のみを注入します。 | 権限チェックを行わずにテーブルのテキストを全件結合してプロンプトへ渡し、情報漏洩とトークン浪費を招きます。 |
| **機密データのマスキング** | Sensitive Data Handling（PII Redaction）を有効化し、業務レコードや監査ログに平文の個人情報を残しません[^now-assist-guardian]。 | マスキングを無効化したまま本番の顧客問い合わせテキストを外部LLMへ送信します。 |

## 5. 実務上の注意点・現場のハマりどころ

Now AssistおよびGenerative AI Controllerの導入・検証において、アーキテクトが直面しやすい4つの注意点を整理します。

### 5.1 Now LLMのオンプレミス配置不可仕様とデータ隔離要件のすり合わせ

金融機関や公共機関のセキュリティ審査において、「LLMのモデルファイル（Weights）を自社データセンター内の閉域サーバーに配置したい」という要望が出されるケースがあります。しかし、Now LLMはServiceNowが運用するクラウドマイクロサービス（Now LLM Service）としてのみ提供されており、顧客のオンプレミス環境やローカルVMへ配布して稼働させる提供形態は存在しません[^trust-center]。

セキュリティ審査を通過させるためには、オンプレミス配置の可否ではなく、「通信がTLSで暗号化されていること」「推論後のデータが揮発メモリから即時破棄され再学習に利用されないこと（Zero Data Retention）」「PII Redactionにより送信前に個人情報がトークン化されること」というクラウドガバナンス仕様を正確に説明する必要があります。

### 5.2 業務レコード処理におけるPIIマスキング（Redaction）の不可逆維持仕様

Sensitive Data Handlingによってプロンプト送信前に `[PII_EMAIL_1]` 等へ置換されたデータの「復元（Unmasking）挙動」には注意が必要です。Virtual Agentのチャット対話セッション内では、一時保持されたコンテキスト変数を用いて画面表示時に元の値へ復元されるケースがあります。

しかし、インシデントの要約生成、解決策のドラフト作成、およびワークノート（`work_notes`）への自動記入といった標準の業務レコード更新処理においては、セキュリティ保護のため自動復元は行われず、不可逆マスキング（Redaction）が維持されたまま画面出力およびデータベース保存が行われます[^now-assist-guardian]。これは `sys_audit`（監査ログ）や履歴テーブルへの個人情報平文の拡散を防ぐための仕様であり、業務ユーザーに対して「要約テキスト内では電話番号やメールアドレスがマスク表記になる」旨を事前に周知しておく必要があります。

### 5.3 無償PDIにおけるプラグイン制限と検証環境（Sub-prod / Demo Hub）の確保

実機検証（PoC）を計画する際、無償の個人開発環境（PDI: Personal Developer Instance）ではNow Assistの中核プラグイン（Now Assist for ITSM等）やNow LLM Serviceを有効化できません[^pdi-faq]。Now Assistの推論基盤は大規模なGPUリソースと商用ライセンス契約を前提としているためです。

PDI上で検証できる範囲は、開発者自身が外部で取得したOpenAIやAzure OpenAIのAPIキーをConnection Aliasに設定し、Generative AI Controllerの汎用アクションをテストする構成（BYOモデル）に限られます[^pdi-faq]。事前構築済みスキルやNow Assist Adminコンソール、Now Assist Guardianの完全な検証には、有償ライセンスが付与された顧客のSub-production環境（Dev/Test）またはパートナー向けのPartner Demo Hub環境を初期段階から手配する必要があります。

### 5.4 自社Azure OpenAI等を呼び出すカスタムワークフローでの二重消費

Generative AI Controllerに自社のAzure OpenAIやAmazon BedrockのAPIキーを接続してカスタムFlowから呼び出す場合、コスト構造が二層になります[^assists-consumption]。具体的には、外部クラウド側で発生する「入出力トークン数に応じた従量課金」に加えて、ServiceNow側でも外部通信を実行した分の「Workflow Data Fabric クレジット（旧 Integration Hub トランザクション枠）」が消費されます。自動トリガーのBusiness RuleやFlowから無制限にControllerアクションを呼び出すと、双方の枠を急速に消費するため、呼び出し条件の絞り込みや手動ボタン起動（UI Action）との使い分けが重要です。

### 5.5 Now Assist GuardianのSeverityしきい値（Lowが最も厳格）の直感と逆の挙動

Now Assist Guardianの有害コンテンツ（Offensiveness）およびプロンプトインジェクション（Prompt Injection）防御では、`Log only`（記録のみ）と `Block and log`（遮断と記録）の動作モードに加え、検知感度を示す `Severity`（重大度しきい値：`Low` / `Medium` / `High`）を設定します[^now-assist-guardian]。

この `Severity` 設定は一般的な直感と逆の挙動を示す点に注意が必要です。`Low`（低しきい値）を選択すると、軽微な不適切表現や巧妙・微細なプロンプトインジェクションの兆候も含めて広く検知するため**最も厳格で保護レベルが高い**設定（誤検知の可能性は上昇）となります。一方、`High`（高しきい値）を選択すると極めて明白かつ重大な攻撃・有害表現のみを検知するため**実運用上は最も寛容**となり、微細な攻撃を見逃す可能性があります。「Highにするほど厳しくブロックされる」と誤認して設定しないよう、本番適用前に設計レビューで確認する必要があります。

## 6. 実機検証のポイント

第5.3節の通り無償PDIではNow Assist関連プラグインの有効化が制限されるため、商用ライセンスが適用されたSub-production環境またはPartner Demo Hub環境において、Now Assistとガードレール構成を確認する手順は以下の通りです[^pdi-faq]。

1. **Now Assist Adminコンソールの確認（`/now/now-assist-admin`）**
   - モジュール: `Now Assist Admin > Overview`
   - 確認内容: 有効化されているスキル一覧、アクティブユーザー数、およびAssistsの消費状況サマリを確認します。
2. **Trust Guardrail設定の確認（Now Assist Guardian）**
   - モジュール: `Now Assist Admin > Settings`（コンソール画面内の「Settings」タブ ＞「Now Assist Guardian」セクションを展開、または `sn_genai_guardian_rule_list.do`）
   - 確認内容: Sensitive Data HandlingによるPIIマスキング対象項目と、プロンプトインジェクション（Jailbreak）および有害出力のブロック設定を確認します。
3. **Generative AI Controller設定テーブルの確認（`sys_generative_ai_config_list.do`）**
   - モジュール: テーブル直接参照 `sys_generative_ai_config_list.do`
   - 確認内容: 各生成AIケイパビリティ（`summarize`、`generate_content` 等）に紐付けられているプロバイダー定義を確認します。
4. **Flow Designerでのアクション実行テスト**
   - モジュール: `Process Automation > Flow Designer`
   - 確認内容: `sn_generative_ai.summarize` アクションをテスト実行し、出力変数（`response` および `provider`）に要約結果とプロバイダー名が返却されることを確認します。

## 7. まとめ：アーキテクチャ設計の3原則

Day 23で解説したサービス組込型生成AIの設計原則は以下の3点に集約されます。

- **Trust Guardrailによる多層防御の適用**: PII Redaction、Now Assist Guardian、およびAI SearchのACL準拠RAGを直列に稼働させ、情報漏洩とハルシネーションを抑止します。
- **Generative AI Controllerによる疎結合化**: スクリプトからの呼び出しには `sn_fd.FlowAPI` を使用し、システムプロパティと設定テーブルのみでバックエンドLLMを切り替えられるモデル非依存構造を維持します。
- **環境制約と消費モデルの事前計画**: Now LLMのクラウドマネージド仕様（Zero Data Retention）とPDIの制限を踏まえてSub-prod環境で検証を行い、Assists消費と Workflow Data Fabric クレジット（旧 Integration Hub トランザクション）消費を分離して監視します。

:::note info
次回（Day 24 / 12月24日 朝7:00公開予定）は、複数のツールやAPIを連続実行する自律型AIエージェントを安全に制御する「AI Control Tower・Kill SwitchとHITLゲート設計」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 22: サイト間連携の要衝MID Server：AMBプッシュ同期・クラスタ設計とルーティング](https://qiita.com/mucho243/items/ed3009d398c1f6451250) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 24: 軍配を上げる前に止める安全統制：自律型AIエージェントのKill SwitchとHITL](https://qiita.com/mucho243/items/c4d541d2f9583f386262) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day23.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day23.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^genai-controller]: [ServiceNow Product Docs - Generative AI Controller Overview](https://www.servicenow.com/docs/r/intelligent-experiences/generative-ai-controller/generative-ai-controller.html)

[^trust-center]: [ServiceNow Community - AI Academy: Now LLM Service & Zero Data Retention Architecture](https://www.servicenow.com/community/servicenow-otto-blog/ai-academy-ask-the-experts-now-llm-service-july-23rd-2024/ba-p/3000970)

[^genai-integrations]: [ServiceNow Product Docs - Configure a Generic LLM Connector](https://www.servicenow.com/docs/r/intelligent-experiences/generative-ai-controller/configure-a-generic-llm-connector.html)

[^now-assist-guardian]: [ServiceNow Product Docs - Now Assist Guardian Safety Guardrails](https://www.servicenow.com/docs/r/intelligent-experiences/now-assist-guardian.html)

[^flowapi-ref]: [ServiceNow Product Docs - FlowAPI Scriptable API Reference](https://www.servicenow.com/docs/r/api-reference/server-api-reference/ScriptableFlowAPI.html)

[^pdi-faq]: [ServiceNow Community - Now Assist FAQs](https://www.servicenow.com/community/servicenow-otto-articles/now-assist-faqs/ta-p/2685122)

[^assists-consumption]: [ServiceNow Product Docs - Monitoring Now Assist usage](https://www.servicenow.com/docs/r/platform-administration/monitoring-now-assist-usage.html)

[^wdf-credits]: [ServiceNow Product Docs - Workflow Data Fabric credits](https://www.servicenow.com/docs/r/integrate-applications/credits.html)