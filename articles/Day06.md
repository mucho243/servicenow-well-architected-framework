> ◀ [Day 05: 残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](https://qiita.com/mucho243/items/0b1ebe8658e06bbcfda4) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 07: 爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](https://qiita.com/mucho243/items/39be3d4ff3204ce09ede) ▶

---

## はじめに：結論とゼロトラスト認証設計の原則

ServiceNowにおける認証アーキテクチャ設計の結論は、アクセス主体を「人間ユーザー（Human Identity）」と「非人間ID（Non-Human Identity / Machine Identity）」に明確に分離し、固定パスワードによるBasic認証を廃止してコンテキスト適応型の認証基盤へ統合することです。人間にはMulti-Provider SSOとAdaptive Authenticationを適用し、システム間連携にはOAuth 2.0（PKCE / Client Credentials / JWT）およびMutual TLS（mTLS）を適用する設計が標準となります。

ServiceNowは社内IT部門だけでなく、従業員、外部顧客、パートナー企業、さらには外部連携システムや自律型AIエージェントが単一エンドポイント（ポート443）へ接続する統合プラットフォームです。認証の入り口でアクセス主体の属性やネットワーク経路（IPレンジ、証明書、トークンスコープ）を検証する内部構造を確立しなければ、後段のACLだけでは資格情報の窃取に対する防御が成立しません。

レガシーな認証方式や共有アカウントの運用を継続した場合、現場では以下の3つの技術的・運用的な課題が発生します。

- **共有特権アカウントの漏洩による全権侵害**: 外部連携用に `admin` ロールを持つ共有アカウントと固定パスワードを使い回した結果、資格情報漏洩時にREST API経由で全テーブルのデータが取得されます。
- **監査証跡（`sys_audit`）の追跡不能と連鎖停止**: 複数の外部システムが同一アカウントで接続するため、データ改ざん時の発生元システムを特定できず、パスワード変更や失効時に全連携が一斉停止します。
- **Pre-Authenticationポリシーの誤設定によるAPI遮断**: ブラウザユーザーのIP制限を目的として設定した認証ポリシーがInbound REST APIやMID Server通信にも適用され、システム間連携が遮断されます。

本稿では、人間と非人間IDの2元認証アーキテクチャ、Multi-Provider SSOとAdaptive Authenticationの制御境界、OAuth 2.0 PKCEとmTLSの実装仕様、および実務上の注意点を解説します。

## 1. 人間と非人間ID（Machine Identity）の2元認証アーキテクチャ

ゼロトラスト原則に基づくServiceNowの認証設計では、対話型操作を行う人間ユーザーと、プログラム通信を行う非人間ID（Machine Identity）に対して、それぞれ異なる認証プロトコルとセッション統制を適用します[^auth-overview][^zero-trust-docs]。

```text
+-----------------------------------------------------------------------------+
|            ServiceNow Zero Trust Dual-Authentication Architecture           |
+--------------------------------------+--------------------------------------+
| [Human Identity (Human ID)]          | [Non-Human Identity (Machine / AI)]  |
|  - Target:  Browser / Mobile App     |  - Target:  External Sys / MID Server|
|  - AuthN:   Multi-Provider SSO       |  - AuthN:   OAuth 2.0 (JWT / PKCE)   |
|             (OIDC / SAML 2.0)        |             + Mutual TLS (mTLS)      |
|  - Control: Post-Auth Policy         |  - Control: Pre-Auth Policy (IP)     |
|             + Step-up MFA / ACR      |             + Web Service Access Only|
+--------------------------------------+--------------------------------------+
```

各アクセス主体に対応するクライアント種別、認証方式、およびセキュリティ要件の対応は以下の通りです。

| 認証対象の分類 | 対象クライアント | 適用する認証方式・機能 | セキュリティ統制要件 |
| :--- | :--- | :--- | :--- |
| **人間ユーザー (対話型アクセス)** | Webブラウザ、Now Mobileアプリ | Multi-Provider SSO (OIDC / SAML 2.0) | 外部IdP（Entra ID、Okta等）とのフェデレーション認証とMFAを強制します。 |
| **人間ユーザー (コンテキスト制御)** | Webブラウザ、特権ローカルログイン | Adaptive Authentication (`Post-Authentication` / `ACR`) | デバイス状態やロールに応じたStep-up MFA要求、および緊急アカウントの権限降格を行います。 |
| **非人間ID (フロントエンド連携)** | SPA、ネイティブアプリ、外部ウィジェット | OAuth 2.0 Authorization Code Grant with PKCE | クライアントシークレットを保持できない公開クライアントでの認可コード横取りを防止します。 |
| **非人間ID (サーバー間・AI連携)** | 基幹ERP、ETL、CI/CD、自律型AIエージェント | OAuth 2.0 (Client Credentials / JWT) ＋ Mutual TLS (mTLS) | 短命なアクセストークンと、ポート443でのクライアント証明書双方向認証を組み合わせます。 |

## 2. 人間ユーザーの認証：Multi-Provider SSOとAdaptive Authentication

エンタープライズ環境では、正社員、グループ会社社員、外部委託ベンダーなど、複数のIdentity Provider (IdP) を併用する構成が一般的です[^sso-best-practices]。

### 2.1 Multi-Provider SSOとブレークグラス（緊急アカウント）管理

Multi-Provider SSOでは、ログイン画面に入力されたユーザー識別子（メールアドレスのドメイン部等）を判定し、対応するIdP（SAML 2.0またはOpenID Connect）へ自動リダイレクトするルーティングを構成します。

この際、IdP側の広域障害や証明書期限切れによって全管理者がログイン不能となる事態を防ぐため、SSOをバイパスしてServiceNowローカル認証（`side_door.do` 等）でログインできる緊急用特権アカウント（Break-glass Account）を1〜2アカウント保持する設計が必要です。

### 2.2 Adaptive Authenticationの3つのポリシーコンテキスト

Adaptive Authentication（適応型認証）は、アクセス元のIPアドレス、地理情報（Geo-IP）、ロールなどのコンテキストをリアルタイムに評価し、アクセス許否や追加MFAを制御する機能です[^adaptive-auth-docs]。実務設計では、以下の3つのコンテキスト（`sys_auth_policy_context`）の適用範囲を厳密に区別する必要があります。

- **Pre-Authentication Policy（認証前ポリシー）**: 資格情報の検証が行われる「前」のネットワーク接続段階で評価されます。ブラウザからのUIアクセスだけでなく、Inbound REST/SOAP APIやMID Serverからの通信を含む全リクエストに適用されるため、許可IPレンジの網羅性が求められます。
- **Post-Authentication Policy（認証後ポリシー）**: IdPまたはローカルでの認証が成功した「後」に、ブラウザセッションに対して評価されます。ログインユーザーのロールやグループ、属性を参照できるため、「`admin` ロール保持者は社内ネットワークIPからのみ許可する」「機密モジュール参照時にStep-up MFAを要求する」といったきめ細かい制御に適しています。
- **Authentication Control Record (ACR)**: SSO強制環境において、緊急用アカウント等がローカル認証でログインした際、そのセッションの有効ロールを「SSO復旧作業に必要な最小限のロール（`sso_recovery_user` 等）」へ一時的に制限（降格）し、ローカル認証の日常的な悪用を防止します。

## 3. 非人間ID（Machine Identity）の認証：OAuth 2.0 PKCEとmTLS

外部システムやAIエージェントとのAPI連携において、固定パスワードを送受信するBasic認証は廃止し、トークンベース認証とトランスポート層暗号化へ移行する必要があります[^api-security-hardening]。

### 3.1 OAuth 2.0 PKCEおよびJWT Bearer Grantの活用

クライアントの特性に応じて、OAuth 2.0のGrant Typeを使い分けます。

- **Authorization Code Grant with PKCE**: モバイルアプリやSPA（Single Page Application）など、ソースコード内に `client_secret` を安全に秘匿できないパブリッククライアントで使用します。動的に生成した `code_verifier` とハッシュ値 `code_challenge` を検証することで、通信経路上で認可コードが傍受されてもアクセストークンの不正取得を防ぎます。
- **Client Credentials / JWT Bearer Grant**: バックエンドサーバー間のバッチ連携やマイクロサービス間通信で使用します。パスワードの代わりに電子署名付きJWTやクライアント資格情報を用いて、短命なアクセストークン（標準30分等）を都度発行します。

### 3.2 Mutual TLS (mTLS) によるトランスポート層双方向認証

金融システム連携や高機密データを扱うAPI通信では、OAuth 2.0に加えてトランスポート層でクライアント証明書を検証する「Mutual TLS (mTLS)」を構成します。

ServiceNowへのインバウンドmTLS通信は、標準のHTTPSと同じポート `443` で処理されます。事前にインスタンス内の `Certificate Authority (sys_ca_certificate)` テーブルへ信頼するCA証明書を登録し、`User to Certificate Mapping` を設定することで、有効なクライアント証明書を提示した通信のみをアプリケーションノードへ到達させることができます。

### 3.3 非人間ID（サービスアカウント）のアカウント統制

API連携用の非人間ID（`sys_user` レコード）を作成する場合は、以下の3つの属性と権限設計を徹底します[^api-security-hardening]。

1. **対話型ログインの遮断**: `Identity type` を `Machine` に設定して `Web service access only`（`web_service_access_only = true`）を有効化し、ブラウザ画面からのログインを拒否するとともに、トランザクションを `API_INT` セマフォプールへルーティングします（※Yokohama Patch 6以降は `web_service_access_only` の直接編集が不可となり、`Identity type = Machine` に連動して自動設定される仕様に変更されています[^kb2420837]）。
2. **統合ユーザーの明示**: `Internal Integration User`（`internal_integration_user = true`）を有効化し、ライセンス集計およびセキュリティ監査上で非人間IDとして識別可能にします。
3. **1システム・1アカウントと最小権限の原則**: 連携先システムごとに個別のアカウントを発行し、`admin` ロールは付与せず、対象テーブルと必要なHTTPメソッド（Read/Create等）に限定したカスタムロールのみを割り当てます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

認証統合とマシンID管理における推奨パターンと、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **API認証プロトコル** | OAuth 2.0（PKCE / Client Credentials / JWT）とmTLSを組み合わせ、短命トークンと証明書で保護します[^api-security-hardening]。 | Base64エンコードされただけの固定ID・パスワードによるBasic認証を本番のシステム間連携で継続利用します。 |
| **連携アカウントの粒度** | 連携システムごとに専用の非人間IDを発行し、`Identity type = Machine`（`web_service_access_only = true`）と最小限の個別ロールを設定します[^kb2420837]。 | 単一の `integration_admin` アカウント（`admin` 権限付き）を全外部システムで共有して使い回します。 |
| **IP制限と適応型認証** | ロール別のIP制限やMFA要求は `Post-Authentication Policy` で定義し、API通信への誤遮断を防ぎます[^adaptive-auth-docs]。 | API連携サーバーやMID ServerのIPを登録せずに `Pre-Authentication Policy` で全社IP制限を有効化します。 |
| **緊急ログインの統制** | ブレークグラスアカウントには `ACR` による権限制限と、ログイン検知時の即時セキュリティアラート通知を設定します。 | 複数の開発者にローカルパスワードを持たせ、SSOを経由しない通常ログインを常態化させます。 |

## 5. 実務上の注意点・現場のハマりどころ

認証ポリシーやmTLSを実機へ実装する際に、通信遮断や接続エラーを引き起こしやすい3つの技術的仕様を解説します。

### 5.1 Pre-Authentication PolicyによるREST API・MID Serverの通信遮断

Adaptive Authenticationにおいて、「社内オフィスIP以外からのアクセスを遮断する」というルールを `Pre-Authentication Policy` として設定し、本番環境で外部連携がすべて停止する事象が多発しています[^adaptive-auth-docs]。

`Pre-Authentication Policy` はセッション種別を判別する前のネットワーク入り口で評価されるため、ブラウザ画面だけでなく、クラウド上のSaaS（Salesforce、Jira、Azure DevOps等）からのInbound REST API通信や、社内・クラウド上のMID Serverからのポーリング通信にも無条件で適用されます。

したがって、人間ユーザーの端末IP制限やロール別制限は `Post-Authentication Policy` で実装し、`Pre-Authentication Policy` を使用する場合は必ず全連携元システムのグローバルIPおよびMID Serverの送信元IPをホワイトリスト条件に含める設計が必要です。

### 5.2 mTLS接続（ポート443）におけるTLS SNI拡張ヘッダーの必須要件

ServiceNowのmTLS（ポート443）へ外部クライアント（Javaプログラム、cURL、API Gateway、SAP等）から接続した際、正しいクライアント証明書を指定しているにもかかわらず、TLSハンドシェイク段階で `HTTP 401` や `Connection Reset` が発生するケースがあります。

この原因の大半は、クライアントが送信するTLS `Client Hello` パケット内に `SNI（Server Name Indication）` 拡張ヘッダーが含まれていないことに起因します。ServiceNowのクラウド基盤前段にあるロードバランサー（ADC）は、単一のグローバルIPレンジで複数の顧客インスタンスを収容しており、TLSハンドシェイク時にSNIヘッダーに記載されたホスト名（例：`your-instance.service-now.com`）を読み取って、どの顧客インスタンスのCA証明書ストア（`sys_ca_certificate`）でクライアント証明書を検証すべきかをルーティングしています。

レガシーなHTTPクライアントライブラリやIPアドレス直指定に近い設定でSNIが欠落すると、ADC側で宛先インスタンスを特定できずハンドシェイクが破棄されるため、クライアント側で必ずSNI拡張を有効化する実装が必須です。

### 5.3 汎用連携アカウントの使い回しによる監査証跡の喪失と連鎖停止

複数の外部連携（例：人事連携、資産連携、監視アラート連携、BIデータ抽出）で1つのサービスアカウントを共有した場合、運用開始後に以下の2つの問題が顕在化します。

- **フォレンジック・監査追跡の不能化**: `sys_audit`（監査ログ）や `syslog_transaction` の `sys_created_by` / `sys_updated_by` カラムにはすべて同一のアカウント名が記録されます。そのため、不正なデータ更新やAPIクォータ超過（HTTP 429）が発生した際、どの外部システムが原因であるかをログから切り分けることができません。
- **資格情報更新・失効時の連鎖停止（Blast Radiusの拡大）**: 1つの連携先で設定ファイルの漏洩が疑われた場合や、定期的なパスワード・シークレットのローテーションを実施する際、共有アカウントの資格情報を更新した瞬間に、更新が間に合わなかった他のすべての連携システムが認証エラーで一斉停止します。非人間IDは必ず「1連携システム（1インテグレーション）につき1アカウント」の原則で分離する必要があります。

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、ゼロトラスト認証とマシンID設定を確認する手順は以下の通りです。

1. **OAuth Application RegistryのPKCE・トークン設定確認**
   - モジュール: `System OAuth > Application Registry`（`oauth_entity.list`）
   - 確認内容: エンドポイント定義を開き、`Public Client`（PKCE有効化）設定や、`Access Token Lifespan` / `Refresh Token Lifespan` の秒数設定を確認します。

   ![PDI実機検証：OAuth Application Registry (PKCE) 設定画面](https://lh3.googleusercontent.com/d/1cYa5BLMfNBDhPbPeHqmWCaqDyDDtvDne?v=2)
   *▲ 図6-1：PDI実機における `OAuth Application Registry`（`oauth_entity`）の設定画面。`Public Client` が有効化され、`Access Token Lifespan`（1,800秒）や `Refresh Token Lifespan`（86,400秒）が設定されています。*

2. **Adaptive Authenticationのポリシーコンテキスト確認**
   - モジュール: `Adaptive Authentication > Auth Policy Contexts`（`sys_auth_policy_context.list`）
   - 確認内容: `Pre-Authentication Context` や `Post-Authentication Context` を開き、`Default Policy`・`Deny Policy` および `Policy Input` タブの `Filter Criteria` との紐づけ構造を確認します。

   ![PDI実機検証：Adaptive Authentication Policy Context画面](https://lh3.googleusercontent.com/d/17ru3-kxZyZqYlTo_xo-WujPUBOGXtw4_?v=2)
   *▲ 図6-2：PDI実機における `Auth Policy Context`（`Pre Authentication Policy Context`）の画面。`Default Policy` / `Deny Policy` の設定と、`Policy Input` タブでの `Filter Criteria` 管理構造を確認できます。*

3. **非人間ID（連携用ユーザー）の統制フラグ確認**
   - モジュール: `User Administration > Users`（`sys_user.list`）
   - 確認内容: 連携用ユーザーフォームで `Identity type`（`Machine`）および `Internal Integration User` が有効になっていることを確認します（必要に応じて `Configure > Form Layout` から `Web service access only` を表示して確認します）。

   ![PDI実機検証：非人間ID（Machine Identity）ユーザー設定画面](https://lh3.googleusercontent.com/d/10frlg_d8TYi-41uecwhGbCmlwWXiS4cT?v=2)
   *▲ 図6-3：PDI実機における非人間ID（`svc_api_integration`）のユーザーフォーム。最新リリースでは `Identity type: Machine` および `Internal Integration User: true` によってマシンIDとして識別・統制されます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 06で解説したゼロトラスト認証基盤の設計原則は以下の3点に集約されます。

- **人間IDと非人間IDの認証スタック分離**: 人間にはMulti-Provider SSOとPost-Authentication MFAを適用し、非人間IDにはOAuth 2.0（PKCE / JWT）やmTLSを適用してBasic認証を廃止します。
- **Adaptive Authenticationのコンテキスト境界の遵守**: APIやMID Serverにも影響する `Pre-Authentication Policy` と、ブラウザセッションを対象とする `Post-Authentication Policy` の適用範囲を明確に使い分けます。
- **1システム・1マシンIDと最小権限の徹底**: 連携システムごとに個別の `web_service_access_only` アカウントを発行し、`admin` ロールを排除することで、監査証跡の確保と障害影響範囲の局所化を実現します。

:::note info
次回（Day 07 / 12月7日 朝7:00公開予定）は、過負荷からインスタンス全体の可用性を保護する「爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 05: 残された検索性をどう守るか：KMF・FEE暗号化とインデックスのトレードオフ](https://qiita.com/mucho243/items/0b1ebe8658e06bbcfda4) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 07: 爆発的アクセスを捌くセマフォ制御：HTTP 429/504とクォータ設計](https://qiita.com/mucho243/items/39be3d4ff3204ce09ede) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day06.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day06.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^auth-overview]: [ServiceNow Product Docs - Inbound OAuth 2.0 Authentication and Token Flows](https://www.servicenow.com/docs/r/platform-security/authentication/oauth-inbound.html)

[^zero-trust-docs]: [ServiceNow Product Docs - Zero Trust Access (ZTA) and Session Access Policies](https://www.servicenow.com/docs/r/platform-security/session-access.html)

[^sso-best-practices]: [ServiceNow Product Docs - Multiple Provider Single Sign-On (Multi-Provider SSO) Best Practices](https://www.servicenow.com/docs/r/platform-security/authentication/c_MultipleProviderSingleSignOn.html)

[^adaptive-auth-docs]: [ServiceNow Product Docs - Adaptive Authentication Policy Framework and Context Criteria](https://www.servicenow.com/docs/r/platform-security/authentication/adaptive-authentication.html)

[^api-security-hardening]: [ServiceNow Product Docs - Inbound Web Service Authorization and API Hardening Workflow](https://www.servicenow.com/docs/r/platform-security/authentication/authorization-workflow.html)

[^kb2420837]: [ServiceNow Support - Web service access only field is read-only on the User form (KB2420837)](https://support.servicenow.com/kb?id=kb_article_view&sysparm_article=KB2420837)