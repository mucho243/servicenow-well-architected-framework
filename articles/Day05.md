> ◀ [Day 04: ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](https://qiita.com/mucho243/items/2e907e3bc921fc3aeff1) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 06: 協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](https://qiita.com/mucho243/items/797eb27aa041de891041) ▶

---

## はじめに：結論と暗号化設計の原則

ServiceNowにおけるデータ暗号化設計の結論は、物理ストレージ保護を目的とする「Cloud Encryption（保存時暗号化）」を基本とし、カラム単位の暗号化「Field Encryption Enterprise (FEE、旧 Column-Level Encryption Enterprise: CLEE）[^fe-docs]」は検索・集計・AI要約の対象とならない受動的終端データ（マイナンバー、口座番号、APIシークレット等）に限定して適用することです。業務で検索や条件分岐に利用する機密項目は、暗号化ではなく認可層（ACLおよびSecurity Data Filters）で保護する設計が原則となります。

ServiceNowの全文検索エンジン（AI Search / Zing）やデータベースのB-Treeインデックスは、データベース上に格納された平文テキストの順序性やトークン構造を前提として動作しています。アプリケーション層でフィールドを暗号化すると、データベースにはランダム化された暗号文のみが格納されるため、インデックス走査や文字列解析の内部機構が制約を受けます。

暗号化の特性とプラットフォーム機能への影響を切り分けずに、`short_description`（件名）や `description`（詳細）などの主要業務フィールドへFEE（旧CLEE）を適用した場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **全文検索およびAI Assist機能の停止**: 暗号化された列はトークン化が行われないため、キーワード検索にヒットしなくなり、Now Assistによるインシデント要約や類似チケット検索の対象からも除外されます。
- **B-Treeインデックスの無効化によるクエリ遅延**: 暗号化列に対する部分一致検索やソート（`ORDER BY`）、グループ化（`GROUP BY`）が機能しなくなり、フルテーブルスキャンによる応答遅延が発生します。
- **鍵管理およびプロキシ運用の保守工数増大**: 暗号化モジュールのアクセス権（MAP）設定や鍵ローテーション、既存環境におけるEdge Encryption（YokohamaリリースでEoR入り）のプロキシクラスタ維持など、恒常的な運用負荷が加わります。

本稿では、ServiceNowの3大暗号化レイヤーの比較、Key Management Framework (KMF) とエンベロープ暗号化の構造、暗号化方式の選定フロー、および実務上の注意点を解説します。

## 1. ServiceNow暗号化の3大レイヤー比較

ServiceNowが提供する暗号化機能は、保護対象のレイヤーと暗号化キーの管理方式によって以下の3種類に分類されます[^encryption-overview][^kmf-docs]。

```text
+-----------------------------------------------------------------------------+
|                 3 Data Encryption Layers in ServiceNow                      |
+-----------------------------------------------------------------------------+
|                                                                             |
|  [1. Infrastructure Layer: Cloud Encryption / Full Disk Encryption]         |
|   - Target:   Entire DB storage (Data-at-Rest encryption)                   |
|   - Keys:     ServiceNow-managed (Optional Customer-Supplied Key / BYOK)    |
|   - Impact:   None (Preserves indexes, AI Search, sorting, & aggregation)   |
|                                                                             |
|  [2. Application Layer: Field Encryption Enterprise (FEE / 旧CLEE)]          |
|   - Target:   Specific fields & attachments (via KMF framework)             |
|   - Keys:     Customer-managed (Cryptographic Module / Module Access Policy)|
|   - Impact:   High (No full-text search; index & sort constraints apply)    |
|                                                                             |
|  [3. Gateway Layer: Edge Encryption (EoR / 2028-12 EOL)]                                        |
|   - Target:   HTTP payloads encrypted at on-prem Edge Proxy                 |
|   - Keys:     Customer on-prem only (Keys never sent to ServiceNow cloud)   |
|   - Impact:   Severe (Breaks server-side Business Rules, Flows, & Search)   |
+-----------------------------------------------------------------------------+
```

各暗号化方式における脅威モデルとプラットフォーム機能への影響比較は以下の通りです。

| 比較項目 | Cloud Encryption (保存時暗号化) | FE/FEE (旧CLE/CLEE: KMFアプリケーション層暗号化) | Edge Encryption (プロキシ層暗号化 ※EoR/2028年12月EOL) |
| :--- | :--- | :--- | :--- |
| **暗号化の粒度** | インスタンスのデータベース全体 | 指定した特定カラム / 添付ファイル | 指定した特定カラム / 添付ファイル |
| **対象の脅威モデル** | 物理ディスクの盗難・不正廃棄への対策 | 特権管理者（`admin`）を含む内部不正閲覧の防止 | クラウド事業者（ServiceNow社）からの平文隔離 |
| **全文検索 (AI Search)** | 完全対応（影響はありません） | 非対応（平文トークンを生成できません） | 非対応（平文トークンを生成できません） |
| **DBインデックスとソート** | 完全対応（B-Treeインデックスを維持します） | 制限あり（Equality暗号化の完全一致のみ可） | 制限あり（Order Preserving等の限定利用のみ） |
| **サーバーサイドロジック** | 完全対応（全スクリプト・Flowが動作します） | 条件付き対応（MAP許可された処理のみ復号可） | 非対応（インスタンス側で平文を評価できません） |
| **運用・保守負荷** | 低（プラットフォーム標準で透過的に動作） | 中（暗号化モジュールとアクセスポリシーの管理） | 高（オンプレミスProxy群の冗長化と更新追従） |

## 2. Key Management Framework (KMF) とFE/FEE（旧CLEE）の内部構造

現在のServiceNowプラットフォームでは、すべてのアプリケーション層暗号化と鍵ライフサイクル管理が「Key Management Framework (KMF)」に統合されています[^kmf-docs][^kmf-architecture]。KMF上で動作するField Encryption / Field Encryption Enterprise (FE/FEE、旧CLE/CLEE) は、NIST SP 800-57に準拠した階層型のエンベロープ暗号化（Envelope Encryption）を採用しています。

- **データ暗号化キー（DEK: Data Encryption Key）**: 対象フィールドのレコードデータや添付ファイルを直接暗号化する対称鍵（AES-256等）です。
- **キー暗号化キー（KEK: Key Encryption Key）**: DEK自体を暗号化して保護するための上位鍵であり、HSM（Hardware Security Module）等で保護されます。
- **Cryptographic Module（`sys_kmf_crypto_module`）**: 使用する暗号化アルゴリズム（AES-256-GCM、AES-256-CBC等）、鍵の生成元（ServiceNow生成または顧客BYOK）、およびローテーション周期を定義するコンテナです。
- **Module Access Policy（MAP: `sys_kmf_crypto_caller_policy`）**: 定義したCryptographic Moduleに対して、「どのロール」「どのスコープ」「どのスクリプト（Script Include等）」からの復号アクセスを許可するかをホワイトリスト形式で制御します。

KMFの職務分掌（Separation of Duties）機能により、システム全体の管理権限を持つ `admin` ロール保持者であっても、`kmf_admin` ロールによるModule Access Policyの許可がなければ、FEE（旧CLEE）で暗号化されたフィールドの平文を閲覧することはできません。

## 3. アーキテクチャ選定の意思決定フロー

監査部門やセキュリティ要件から「データの暗号化」を求められた際は、保護すべき脅威モデルと業務でのデータ利用形態に基づき、以下の意思決定フローで方式を選定します[^clee-best-practices]。

```text
[Requirement: Protect PII or confidential data via encryption]
                    |
                    v
[Q1] Is the primary threat model physical disk theft / media disposal?
    |-- [Yes] ----------> Adopt [Cloud Encryption / Full Disk Encryption] (Recommended)
    |                     (100% preserves search, indexes, & AI capabilities)
    v [No (Need to hide plaintext from admins or unauthorized internal users)]
[Q2] Is the field used in keyword search, list sorting/aggregation, or AI summary?
    |-- [Yes (Short description, comments, category, etc.)]
    |   +---------------> Adopt [Access Control: ACL + SDF + Disable Admin Overrides]
    |                     (Skip FE/FEE; keep B-Tree index & AI Search while blocking access)
    v [No (Terminal passive data: SSN/MyNumber, Credit Card, API Secrets)]
[Q3] Is it mandatory that ServiceNow Cloud never holds the encryption keys?
    |-- [No] -----------> Adopt [Field Encryption Enterprise (FEE / 旧CLEE)]
    |                     (Decrypt only for authorized roles via KMF MAP)
    +-- [Yes] ----------> Evaluate [KMF Customer-Controlled Key (BYOK/HYOK)] first
                          (Edge Encryption is EoR since Yokohama / EOL Dec 2028; evaluate Platform Encryption)
```

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

暗号化アーキテクチャ設計における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **暗号化方式の選定** | 保存時暗号化要件には `Cloud Encryption` を適用し、カラム暗号化（FEE / 旧CLEE）は検索不要な特定項目に限定します[^clee-best-practices]。 | 「機密性が高い」という理由だけで、テーブル内の多数のテキスト項目へ無差別にFEE（旧CLEE）を適用します。 |
| **業務テキストの保護** | `short_description` や `description` の閲覧制限は、`Security Data Filters` と `Deny-Unless ACL`（`Admin Overrides = false`）で実装します。 | インシデントの件名や詳細フィールドをFEE（旧CLEE）で暗号化し、キーワード検索やNow Assistの要約機能を停止させます。 |
| **鍵のアクセス制御** | `Module Access Policy (MAP)` を用いて、復号可能なロールとスクリプトを最小限のホワイトリストで定義します[^kmf-architecture]。 | 広範な共通ロール（`itil` 等）に対して暗号化モジュールの復号権限を付与し、カラム暗号化の目的を形骸化させます。 |
| **鍵管理のアーキテクチャ** | 顧客管理鍵が必要な場合は、KMFの `Customer-Supplied Key (BYOK)` または外部KMS連携を利用してプラットフォーム機能を維持します。 | YokohamaでEoR入りした `Edge Encryption` の新規採用や、直接の後継ではない `Cloud Encryption` への単純置換を前提に設計します。 |

## 5. 実務上の注意点・現場のハマりどころ

FEE（旧CLEE）や既存のEdge Encryptionを実機へ導入・運用する際に、検索性能やバッチ処理で問題となりやすい3つの技術的仕様を詳述します。

### 5.1 確率的暗号（AES-GCM）によるB-Treeインデックス無効化のメカニズム

リレーショナルデータベース（RaptorDB / MariaDB）のB-Treeインデックスは、平文データの辞書順・大小関係（`A < B < C`）を利用してツリー構造を構築し、`O(log N)` の計算量で高速な検索とソートを実現しています。

しかし、FEE（旧CLEE）の標準アルゴリズムである `AES-256-GCM` などの確率的暗号（Probabilistic Encryption）は、暗号化のたびにランダムな初期化ベクトル（IV / Nonce）を生成して結合します。その結果、まったく同じ平文（例：`山田太郎`）を暗号化しても、レコードごとに毎回異なる暗号文が出力されます。平文空間での順序性と同値性が暗号文空間では完全に失われるため、データベースのB-Treeインデックスは機能しなくなり、暗号化列に対するクエリやソート（`ORDER BY`）はすべて無効化またはフルテーブルスキャンとなります。

### 5.2 決定論的暗号（Equality Encryption）の適用範囲と構造的限界

KMF / FEE（旧CLEE）には、同一の平文から常に同一の暗号文を生成する決定論的暗号化オプション「Equality Encryption（同値暗号化）」が用意されています[^clee-best-practices]。Equality Encryptionを選択した場合、データベース上で暗号文同士の完全一致比較が可能となるため、`WHERE encrypted_field = '値'`（または `IN` 句）のクエリに限ってインデックスを利用できます。

ただし、Equality Encryptionを採用しても、以下の検索・集計操作は暗号文のブロック構造上、動作しません。

- **前方一致・部分一致検索（`STARTSWITH` / `CONTAINS` / `LIKE`）**: 平文の一部分に対応する暗号文パターンは存在しないため、部分一致検索はすべて使用不可となります。
- **範囲検索およびソート（`>` / `<` / `BETWEEN` / `ORDER BY`）**: 同一平文が同一暗号文になるだけであり、平文の大小順序は保持されないため、日付や数値の範囲指定や昇順・降順ソートはできません。
- **頻度分析に対する考慮**: 性別やステータスなど、取り得る値の種類（カーディナリティ）が少ない列にEquality Encryptionを適用すると、暗号文の出現頻度から元の平文が推測されやすくなるため、高カーディナリティな識別子（社員番号やマイナンバー等）に限定して適用する必要があります。

### 5.3 Edge EncryptionのEoR/EOL（2028年12月）と移行設計の注意点

ゲートウェイ層の `Edge Encryption` は、顧客ネットワーク内に配置したEdge Proxyサーバーでデータを暗号化してからServiceNowクラウドへ送信する方式です。ServiceNowインスタンス側には復号用の鍵が存在しないため、クラウド上のJVM（アプリケーションノード）は対象フィールドの平文を一切参照できません。

その結果、対象フィールドを参照・加工するサーバーサイドの `Business Rule`、`Script Include`、`Flow Designer`、承認ルーティング条件、メール通知の変数展開、およびREST API連携のすべてが動作しなくなります。また、顧客側のインフラ部門において、冗長構成のEdge Proxyサーバー群の24時間監視、ロードバランサー維持、およびServiceNowのバージョンアップに合わせたプロキシモジュール更新を継続する必要があります。なお、Edge EncryptionはYokohamaリリースをもって更新終了（End of Renewal: EoR）ステータスに入っており、2028年12月にサポート終了（End of Life）が予定されています[^edge-eor]。公式の移行推奨先は「Platform Encryption（Cloud Encryption + Field Encryption Enterpriseのバンドル）」ですが、**Cloud Encryptionはオンプレミスプロキシ型であるEdge Encryptionの直接の後継機能（1対1の代替）ではない**点に注意が必要です。移行に際しては、まずCloud Encryptionで要件を満たせるかを評価し、フィールド単位の秘匿や顧客管理鍵要件がある場合はFE/FEE（旧CLEE）を組み合わせて移行設計を行う必要があります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、KMFとFE/FEE（旧CLEE）の設定構造を確認する手順は以下の通りです。

1. **Cryptographic Modules（暗号化モジュール）の構成確認**
   - モジュール: `Key Management > Cryptographic Modules > All`（`sys_kmf_crypto_module.list` ※閲覧にはKMF管理ロールの付与が必要）
   - 確認内容: モジュール内の `Crypto Specifications` タブを開き、アルゴリズム（AES 256 GCM / Equality等）と鍵のライフサイクル設定を確認します。

   ![PDI実機検証：Cryptographic Module画面 (sys_kmf_crypto_module)](https://lh3.googleusercontent.com/d/171T9edXFKyNs19lMY4QTWV8YIC8dgqWN?v=2)
   *▲ 図6-1：PDI実機における `Cryptographic Module`（`global.com_glideapp_agent_glideencrypter`）の設定画面。`Crypto module lifecycle state`（`Published`）や、下部 `Crypto Specifications` タブの暗号化アルゴリズム（`AES 256 GCM`）を確認できます。*

2. **Module Access Policies（MAP）によるホワイトリスト制御の確認**
   - モジュール: `Key Management > Module Access Policies > All`（`sys_kmf_crypto_caller_policy.list`）
   - 確認内容: `Type`（Role / Script / Scope等）と `Result`（Track / Grant / Reject）の設定により、特定ロールやスクリプト以外からの復号要求が遮断される構造を確認します。

   ![PDI実機検証：Module Access Policy画面 (sys_kmf_crypto_caller_policy)](https://lh3.googleusercontent.com/d/16KVi_by-BmQWluyGmaZAmckFzTI52b2x?v=2)
   *▲ 図6-2：PDI実機における `Module Access Policy` の設定画面。`Type: Script` で対象 `Script Include` を指定し、`Result: Track` によって暗号化モジュールへのアクセス可否を制御しています。*

3. **Field Encryption（暗号化適用カラム）の挙動確認**（※有償FE/FEE・旧CLEE環境向け）
   - モジュール: `System Security > Field Encryption > Encrypted Field Configurations`（※無償PDIではFEE（旧CLEE）プラグインが試用不可のため、商用Sub-prod等で確認）
   - 確認内容: 暗号化が適用されたカラムに対してリスト画面でソートや `CONTAINS` 検索を実行し、操作制限および検索結果の挙動を確認します。

## 7. まとめ：アーキテクチャ設計の3原則

Day 05で解説したKMF・FE/FEE（旧CLEE）暗号化設計の原則は以下の3点に集約されます。

- **脅威モデルに応じた暗号化レイヤーの選定**: ストレージ保護要件には機能制約のない `Cloud Encryption` を適用し、内部特権者からの秘匿要件にのみKMF（FEE / 旧CLEE）を検討します。
- **検索・AI対象フィールドの認可層での保護**: 検索、ソート、レポート、Now Assist要約で利用する業務フィールドは暗号化せず、`ACL` と `Security Data Filters` で保護します。
- **FEE（旧CLEE）適用対象の受動的終端データへの限定**: FEE（旧CLEE）はマイナンバーや口座番号、認証シークレットなど、完全一致参照または詳細画面での表示のみを行う末端カラムに限定して適用します。

:::note info
次回（Day 06 / 12月6日 朝7:00公開予定）は、人間ユーザーと外部連携システムの認証を統合する「協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 04: ライバル関係の組織データを分離する：Security Data Filters vs Domain Separation](https://qiita.com/mucho243/items/2e907e3bc921fc3aeff1) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 06: 協調するゼロトラスト認証基盤：OAuth 2.0 PKCE・mTLSとマシンID管理](https://qiita.com/mucho243/items/797eb27aa041de891041) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day05.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day05.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^encryption-overview]: [ServiceNow Product Docs - Platform Encryption Solutions and Architecture Overview](https://www.servicenow.com/docs/r/platform-security/cloud-encryption/dare-overview.html)

[^kmf-docs]: [ServiceNow Product Docs - Key Management Framework (KMF) Overview](https://www.servicenow.com/docs/r/platform-security/platform-encryption/understanding-kmf.html)

[^kmf-architecture]: [ServiceNow Product Docs - Key Management Framework (KMF) Envelope Encryption Architecture](https://www.servicenow.com/docs/r/platform-security/platform-encryption/explore-kmf.html)

[^clee-best-practices]: [ServiceNow Product Docs - Exploring Column Level Encryption Enterprise (CLEE) and Search Constraints](https://www.servicenow.com/docs/r/platform-security/now-platform-encryption-2.html)

[^fe-docs]: [ServiceNow Product Docs - Field Encryption Overview](https://www.servicenow.com/docs/r/platform-security/field-encryption.html)

[^edge-eor]: [ServiceNow Support - Edge Encryption End of Renewal (KB2007685)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB2007685)