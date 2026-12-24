> ◀ [Day 21: 変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](https://qiita.com/mucho243/items/0197b0ab87a2b59164c8) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 23: サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](https://qiita.com/mucho243/items/62e9142c0877172b7197) ▶

---

## はじめに：結論と本稿の目的

オンプレミス環境やプライベートクラウド（AWS VPC / Azure VNet）とServiceNowを接続するMID（Management, Instrumentation, and Discovery）Serverの設計では、ワークロード特性に応じた物理・論理プールの分離と、ステートフル処理におけるクラスタ適用の除外が結論となります。

MID Serverは社内ネットワーク内に配置されたJavaプロセスとして稼働し、Asynchronous Message Bus（AMB）によるプッシュ通知と `ecc_queue` テーブルを介して非同期にタスクを処理します[^mid-arch]。用途ごとのCapabilitiesやIP Rangesの定義、および適切なJVMヒープ割り当てを行うことで、企業ネットワーク境界を越える通信の安定性を担保できます。

一方、単一のMID Serverや不適切なクラスタ構成にすべての連携処理を集約した場合、本番環境では以下の3つの技術的・運用的な問題が発生します。

- **ワークロード混在によるリソース枯渇**: 大量のPowerShellやSNMPを並列実行するDiscoveryスキャンがホストのCPUとスレッドを占有し、同時刻に実行されたIntegrationHubのREST API連携がタイムアウトします。
- **クラスタ誤適用によるデータの二重登録**: JDBCデータソースやLDAP同期などのステートフルなバッチ処理にLoad Balancingクラスタを割り当てた結果、通信瞬断時のタスク再実行によってレコードが重複登録されます[^mid-cluster]。
- **ネットワーク要件の考慮漏れによる起動・更新不全**: Port 443のみを開放してPort 80（OCSP証明書失効検証）や自動更新用FQDN（`install.service-now.com`）を遮断したため、エージェントの起動失敗やバージョン不整合によるオフライン化が発生します[^kb-network]。

本稿では、MID Serverのゼロインバウンド通信とAMBプッシュ同期の仕組み、クラスタ設計の適用境界、CapabilitiesとIP Rangesによるルーティング制御、および実務上の注意点を解説します。

## 1. ゼロインバウンド通信とAMBプッシュ同期メカニズム

MID Serverの通信アーキテクチャは、ServiceNowクラウド側から社内ネットワークへのインバウンド接続（ファイアウォールの外向きポート開放）を一切必要としない「ゼロインバウンド設計（Zero Inbound Architecture）」に基づいています[^mid-arch]。すべてのTCPセッションは、社内ネットワーク上のMID ServerからServiceNowインスタンスに向けたアウトバウンド方向のみで確立されます。

```text
+-----------------------------------------------------------------------------------------+
| [ServiceNow Cloud Instance]                                                             |
|                                                                                         |
|   +-------------------+       +-----------------------+       +---------------------+   |
|   | sys_trigger /     | ----> | ecc_queue             | <---> | AMB Broker          |   |
|   | Business Logic    |       | (queue=output/input)  |       | (/mid/server/<sysid>|   |
|   +-------------------+       +-----------------------+       +---------------------+   |
+-------------------------------------------^------------------------------|--------------+
                                            | HTTPS (Port 443)             | Persistent TLS
                                            | (REST / Payload Push/Pull)   | (Push Notification)
      FIREWALL BOUNDARY                     |                              |
============================================|==============================|===============
      ON-PREMISES / PRIVATE VPC             |                              v
+-------------------------------------------|------------------------------|--------------+
| [MID Server Host]                         |                              |              |
|                                           |                              |              |
|   +---------------------------------------+------------------------------v----------+   |
|   | MID Server Java Agent Runtime (Tanuki Wrapper)                                  |   |
|   |                                                                                 |   |
|   |   +-----------------------+       +-------------------+                         |   |
|   |   | AMB Client            | ----> | Task Worker Pool  |                         |   |
|   |   | (Real-time Push Listener)     | (25-200 Threads)  |                         |   |
|   |   +-----------------------+       +-------------------+                         |   |
|   |               |                             |                                   |   |
|   |               | Fallback: mid.poll.time     v Internal Execution                |   |
|   |               +-----------------------> Discovery / PowerShell / REST / JDBC    |   |
|   +---------------------------------------------------------------------------------+   |
|                                                                                         |
|   Outbound HTTP (Port 80):   OCSP Responder (Certificate Revocation Check)              |
|   Outbound HTTPS (Port 443): install.service-now.com (Automatic Binary Upgrades)        |
+-----------------------------------------------------------------------------------------+
```

インスタンスとMID Serverのタスク連携は、外部通信キューである `ecc_queue`（External Communication Channel）テーブルと、永続的TLS接続を用いたAMB（Asynchronous Message Bus）を組み合わせて実行されます[^mid-arch]。物理的なタスク処理ライフサイクルは以下の5段階で構成されます。

1. **タスク投入（`queue=output`, `state=ready`）**: インスタンス側でDiscoveryスキャンやIntegrationHubアクションが起動すると、`ecc_queue` テーブルに `queue = output` かつ `state = ready` のレコードが挿入されます。
2. **AMBによるリアルタイムプッシュ通知**: MID Serverはインスタンスとの永続的接続を介して、固有のAMBチャネル（`/mid/server/<MID_sys_id>`）を常時リッスンしています。`ecc_queue` へレコードが挿入された瞬間に、AMBブローカーから対象のMID Serverへプッシュ通知が送信されます。
3. **タスク取得とステータス遷移（`state=processing`）**: プッシュ通知を受信したMID Serverは、即座にHTTPS経由で対象の `ecc_queue` レコードを取得し、ステータスを `state = processing` に更新して内部ワーカーで処理を開始します。
4. **ポーリングによるフェイルセーフ（`mid.poll.time`）**: プロキシのアイドルタイムアウト等でAMB接続が一時切断された場合、または `mid.disable_amb = true` が設定されている環境では、パラメータ `mid.poll.time`（標準40秒間隔）に基づく定期ポーリングへ自動的にフォールバックします。
5. **結果返却（`queue=input`, `state=ready`）**: 社内ターゲットへのコマンド実行（SNMP、SSH、PowerShell、REST、JDBC等）が完了すると、MID Serverは実行結果ペイロードを `queue = input` かつ `state = ready` として `ecc_queue` へ挿入します。インスタンス側のBusiness Ruleが結果レコードを検知して後続処理を実行し、最終的に `state = processed` へ更新します。

## 2. クラスタ設計の適用境界とトラフィックルーティング

MID Serverの可用性と負荷分散を制御するため、プラットフォームはクラスタ管理機能（`ecc_agent_cluster`）と4段階の自動選択アルゴリズムを提供しています[^mid-cluster][^mid-cap]。

### 2.1 Load Balancing / FailoverクラスタとDedicatedノードの分離

クラスタ構成には、タスクを均等に振り分ける「Load Balancing」と、プライマリ障害時にセカンダリへ切り替える「Failover」の2種類が存在します[^mid-cluster]。しかし、すべての通信にクラスタを適用できるわけではありません。ワークロードのステート管理特性に応じて、最低でも以下の3系統にMID Serverを分離配置する設計が必要です。

- **Discovery / Service Mapping専用プール（Load Balancingクラスタ）**: 広範なIPレンジとインフラ管理プロトコル（SNMP、SSH、WMI、PowerShell）を割り当て、複数ノードでスキャン負荷を分散します。
- **IntegrationHub / リアルタイムAPI連携専用プール（Load Balancingクラスタ）**: 特定の社内APIエンドポイント宛てのIPレンジとREST/SOAP機能を割り当て、Discoveryの高CPU負荷から隔離して応答速度を保護します。
- **JDBC / LDAP / Export Sets専用ノード（クラスタ非所属のDedicatedノード）**: 大量データのバッチ取り込みやファイル出力を行うステートフル処理にはクラスタを適用せず、単一の専用MID Server（Dedicated）を割り当てます[^mid-cluster]。

### 2.2 MID Server選択アルゴリズムの4段階評価フロー

インスタンスが `ecc_queue` タスクのディスパッチ先MID Serverを動的に決定する際、以下の4段階の順序で候補ノードのフィルタリングが行われます[^mid-cap]。

```text
[ECC Queue Task Dispatch]
       |
       v
[Step 1: Status Check] ----------> Status == 'Up' かつ Validated のノードを抽出
       |
       v
[Step 2: Application Filter] ----> 呼び出し元Application (Discovery, IntegrationHub等) が一致
       |
       v
[Step 3: IP Range Match] --------> ターゲットIPアドレスがバインドされたIP Rangeに含まれるか
       |                           (完全一致 > サブネットプレフィックス長一致)
       v
[Step 4: Capability Match] ------> 要求された機能 (SNMP, SSH, PowerShell, REST等) を保持しているか
       |
       v
[Target MID Server(s) Selected] --> 複数存在する場合はLBクラスタ設定に従いラウンドロビン選択
```

この選択アルゴリズムを正しく機能させるための構成原則は以下の2点です。

1. **デフォルトCapability「ALL」の解除**: 新規構築されたMID Serverには、標準でCapabilityに `ALL` が付与されています。`ALL` を残したまま運用すると、すべての種類のトラフィックが同一ノードへ無差別にルーティングされるため、構築直後に `ALL` を削除し、用途別の機能（`Discovery`、`REST`、`Orchestration` 等）を明示的に設定します。
2. **Resolve DNSのサフィックスマッチ制御**: `Resolve DNS` 機能は、対象ホスト名の完全一致ではなく、ドメイン文字列の後方一致（サフィックスマッチ：例 `.corp.local` や `.internal.net`）によって名前解決を担当するMID Serverを振り分けます。拠点やネットワークセグメントごとに異なる内部DNSサーバーを参照させる場合に有効です。

## 3. システムサイジングとホストリソース管理

MID ServerはTanuki Software製のJava Service Wrapper上で稼働します。初期状態のJVM最大ヒープサイズは1,024 MB（1 GB）に設定されており、大規模なDiscoveryや大容量ペイロードを扱う環境ではヒープ拡張とディスク容量管理が不可欠です[^mid-memory]。

1. **JVMヒープメモリの拡張（`wrapper-override.conf`）**: 数百台の同時スキャンやIntegrationHubの並列処理を行う場合、最大ヒープサイズ（`wrapper.java.maxmemory`）を4,096 MB〜8,192 MB（4 GB〜8 GB）へ拡張します[^mid-memory]。
2. **自動アップグレードの停止閾値（空き容量2 GB）と監視基準（10 GB）**: インスタンスのバージョンアップ時、MID Serverは事前チェック（Pre-upgrade check）を実行し、ホストの空きディスク容量が2 GB未満の場合はアップグレードを即時中断します。実際の更新処理ではZIPパッケージのダウンロード、解凍、既存バイナリの退避、およびログ出力が同時に発生するため、運用監視では最低10 GB以上の空き容量維持をアラート閾値として設定します。
3. **PowerShell並列実行によるCPUスパイクの隔離**: Windows環境を対象としたDiscoveryでは、MID Serverのワーカースレッド（標準25スレッド、最大200スレッド）から多数のPowerShellプロセスがホストOS上で並列起動されます。スキャン実行中はホストのCPU使用率が90%〜100%近くまで上昇するため、リアルタイム性が求められるAPI連携用MID ServerとはOSホスト自体を分離するサイジングが推奨されます。

## 4. 推奨パターン（Good Practice）vs アンチパターン（Anti-Pattern）

MID Serverのインフラ設計およびクラスタ構成における推奨設計と、回避すべきアンチパターンの比較は以下の通りです。

| 設計領域 | 推奨パターン (Good Practice) | 回避すべきアンチパターン (Anti-Pattern) |
| :--- | :--- | :--- |
| **ネットワーク・ポート設計** | Port 443に加え、OCSP検証用のPort 80と自動更新用FQDN（`install.service-now.com`）の通信を許可します[^kb-network]。 | Port 443（HTTPS）のみを開放し、Port 80や配信サーバーへの通信をファイアウォールで遮断します。 |
| **バッチ連携の可用性設計** | JDBCデータソース、LDAP同期、Export Setsにはクラスタを適用せず、単一のDedicatedノードを割り当てます[^mid-cluster]。 | ステートフルなJDBCバッチ処理にLoad Balancingクラスタを割り当て、障害時の再実行で二重登録を引き起こします。 |
| **トラフィックルーティング** | デフォルトのCapability `ALL` を削除し、機能とIP Rangeごとに専用のMID Serverプールを構成します[^mid-cap]。 | すべてのMID ServerにCapability `ALL` を残し、DiscoveryとリアルタイムAPIを同一ノードで混在処理させます。 |
| **JVMヒープ設定の恒久化** | `wrapper-override.conf` にメモリ設定を記述し、自動アップグレード後も設定が維持される構成とします[^mid-memory]。 | 標準の `wrapper.conf` を直接編集し、ファミリーリリース更新時に初期値（1,024 MB）へ上書き初期化されます。 |

## 5. 実務上の注意点・現場のハマりどころ

実機運用やインフラ構築において、エンジニアが直面しやすい3つの重大な注意点を整理します。

### 5.1 ステートフル処理（JDBC/LDAP/Export Sets）へのクラスタ適用によるデータ二重登録事故（KB0696772）

MID Serverクラスタリング（`MID Server Cluster Management` ビジネスルール）は、タスク実行中にノード障害や通信タイムアウトを検知すると、対象の `ecc_queue`（`queue=output`）レコードをクラスタ内の別ノードへ再割り当てし、タスクを先頭から再実行（Re-queue）する仕様となっています[^mid-cluster]。

```text
[JDBCデータソースにLoad Balancingクラスタを割り当てた場合の重複登録フロー]
1. MID Server A が基幹DBから100万件のインポートを開始し、50万件をステージングテーブルへ投入完了
2. ネットワーク瞬断またはOutOfMemoryErrorにより MID Server A がダウン
3. Cluster Management BRが障害を検知し、タスクを MID Server B へ自動フェイルオーバー
4. MID Server B がタスクを「1件目から（オフセットなしで）」再実行し、全100万件を再インサート
5. 結果：前半50万件が二重登録され、トランザクション重複計上やユニーク制約違反が発生
```

ServiceNow公式ナレッジ（KB0696772）では、JDBC Data Sources、LDAP統合、およびExport Setsにおけるクラスタ利用をサポート外（非推奨）として明記しています[^mid-cluster]。これらのバッチ連携には必ずクラスタに属さない単一のDedicated MID Serverを指定し、万が一の障害時は自動再実行させずにジョブをエラー停止させ、トランザクション境界を確認した上で手動リカバリを行う設計とします。

### 5.2 Port 80（OCSP検証）閉塞による起動失敗とinstall.service-now.com未許可による更新不全

閉域網やプロキシ環境でMID Serverを構築する際、「インスタンス宛てのPort 443（HTTPS）さえ開放すれば動作する」と判断してトラブルになるケースが多発します[^kb-network]。

第1の罠は、TLSハンドシェイク時のOCSP（Online Certificate Status Protocol）証明書失効検証です。Javaランタイムがサーバー証明書の有効性を確認するため、認証局のOCSPレスポンダーに対してPort 80（HTTP）で通信を行います。NGFWやプロキシでPort 80を一律遮断していると、証明書検証でタイムアウトが発生し、MID Serverが起動不能に陥ります。

第2の罠は、自動アップグレード用の配信サーバーです。インスタンスのパッチ更新時、MID Serverはインスタンス自体からではなく `install.service-now.com`（Port 443）から最新のバイナリパッケージをダウンロードします。プロキシのホワイトリストにこのFQDNが含まれていない場合、バイナリ更新が失敗し、バージョン不整合によってMID Serverがオフライン化します。

### 5.3 wrapper.confの直接編集が自動アップグレードで初期化される問題

JVMのヒープメモリ拡張やカスタムJVM引数を設定する際、`<MID_INSTALL_DIR>/agent/conf/wrapper.conf` を直接編集してしまうミスが頻発します。`wrapper.conf` はプラットフォーム管理ファイルであり、MID Serverの自動アップグレードが実行されるたびに標準テンプレートで上書き初期化されます。

この結果、「構築時には8 GBに拡張したはずのヒープが、パッチ適用後に初期値の1 GB（1,024 MB）へ戻り、翌日の夜間DiscoveryでOutOfMemoryErrorを起こして停止する」という事象が発生します。ヒープサイズ等のカスタム設定は、アップグレード時にも上書きされないオーバーライド専用ファイル `wrapper-override.conf` に記述する必要があります[^mid-memory]。

```properties
# File: <MID_INSTALL_DIR>/agent/conf/wrapper-override.conf
# アップグレード耐性を維持するため、設定変更は必ず本ファイルに記述します。
wrapper.java.initmemory=2048
wrapper.java.maxmemory=8192
```

## 6. PDI実機検証のポイント

個人開発環境（PDI）または検証環境において、MID Serverの構成テーブルとキュー動作を確認する手順は以下の通りです（管理画面へアクセスする際は、物理テーブル名である `ecc_agent` 等を使用します[^mid-arch]）。

1. **MID Serverエージェントマスタと関連リストの確認（`ecc_agent_list.do`）**
   - モジュール: `All > MID Server > Servers`
   - 確認内容: 各MID Serverの `Status` が `Up`、`Validated` が `Yes` であること、および関連リストの `IP Ranges`（`ecc_agent_ip_range_m2m`）と `Capabilities`（`ecc_agent_capability_m2m`）の構成を確認します。

   ![MID Server - mid_docker_01 Form](https://lh3.googleusercontent.com/d/1fixs_tzw7VirzN1ODnPk7Uo_VAwI5tjl?v=2)
   *▲ 図6-1：PDI実機に接続されたMID Server（`mid_docker_01`）の `ecc_agent` フォーム。`Status: Up` および `Validated: Yes` となり、通信が確立している状態を確認できます。*

   ![MID Server - IP Ranges](https://lh3.googleusercontent.com/d/1lBfXv5f142NxzERnGAMYmRrgTTYvMhnS)
   *▲ 図6-2：MID Serverフォーム下部の `IP Ranges`（`ecc_agent_ip_range_m2m`）関連リスト。対象ネットワークセグメントに応じたルーティング範囲を定義します。*

   ![MID Server - Capabilities](https://lh3.googleusercontent.com/d/1_XymTSpTIQkvjCryq8qDtk7pNIbG6Unf)
   *▲ 図6-3：`Capabilities`（`ecc_agent_capability_m2m`）関連リスト。デフォルトの `ALL` を解除し、用途別の機能（`REST` 等）のみを明示的に割り当ててワークロードを分離します。*

2. **MID Serverクラスタ定義の確認（`ecc_agent_cluster_list.do`）**
   - モジュール: `All > MID Server > Clusters`
   - 確認内容: `Type`（`Load Balance` または `Failover`）の設定と、`Includes MID Servers`（`ecc_agent_cluster_member_m2m`）に登録されたメンバーノード構成を確認します。

   ![MID Server Cluster - Includes MID Servers](https://lh3.googleusercontent.com/d/1WE9D_a6_PQsGwYp8DfVO753sUbMeiE7j)
   *▲ 図6-4：`MID Server Cluster`（`ecc_agent_cluster`）定義画面。`Type: Load Balance` の設定と、下部の `Includes MID Servers` に登録されたクラスタ所属ノードを確認できます。*

3. **ECC Queueのリアルタイム状態遷移の確認（`ecc_queue_list.do`）**
   - モジュール: `All > ECC > Queue`
   - 確認内容: `Topic = HeartbeatProbe` 等で対象MID Serverのキュー履歴を確認し、`output`（インスタンス→MID）と `input`（MID→インスタンス）が `processed` へ遷移する挙動を確認します。

   ![ECC Queue - HeartbeatProbe](https://lh3.googleusercontent.com/d/1vZ3xuWOWv2UVgXWsSBa5ImifP0GVIMm-)
   *▲ 図6-5：`ECC Queue`（`ecc_queue.list`）における `HeartbeatProbe` の送受信履歴。`output` キューと `input` キューの双方が `State: processed` へ正常遷移していることを確認できます。*

4. **ホスト側JVM設定ファイルと起動ログの確認（`wrapper-override.conf` / Docker Logs）**
   - ファイルパス: `<MID_INSTALL_DIR>/agent/conf/wrapper-override.conf`（コンテナ版では `/opt/snc_mid_server/agent/conf/wrapper-override.conf`）
   - 確認内容: `wrapper.java.maxmemory` の設定値と、再起動時の起動ログ（オンプレミス版は `agent0.log`、コンテナ版は `docker logs <container>`）を確認します。

   ![wrapper-override.conf - JVM Memory Settings](https://lh3.googleusercontent.com/d/1dDo-duCx9ZAdkLMkpX1CkY9k-e5iK6hs?v=2)
   *▲ 図6-6：MID Serverホスト上の `wrapper-override.conf` 設定内容。自動アップグレードによる初期化を防ぐため、JVMヒープ上限（`wrapper.java.maxmemory`）はオーバーライド設定ファイルに記述します。*

   ![Docker MID Server Startup Logs](https://lh3.googleusercontent.com/d/1zN1FVlYm_UDQb8Y10yPMuWKEcnkH0S93?v=2)
   *▲ 図6-7：Dockerコンテナ版MID Serverの起動ログ出力。Tanuki Wrapper経由でJavaエージェントプロセスが起動し、インスタンスとの通信が開始される様子を確認できます。*

## 7. まとめ：アーキテクチャ設計の3原則

Day 22で解説したMID Serverアーキテクチャの設計原則は以下の3点に集約されます。

- **通信要件とAMB同期の担保**: ゼロインバウンド設計を前提としつつ、OCSP検証（Port 80）と自動更新（`install.service-now.com`）の経路を開放し、AMBによる永続接続を維持します。
- **ワークロード分離とクラスタ適用境界の厳守**: CapabilitiesとIP RangesでDiscoveryとリアルタイムAPIを物理分離し、JDBCやLDAP等のステートフル処理にはクラスタではなくDedicatedノードを割り当てます。
- **アップグレード耐性を備えたサイジング**: JVMヒープ設定は必ず `wrapper-override.conf` に記述し、ホストの空きディスク容量は10 GB以上を監視基準として維持します。

:::note info
次回（Day 23 / 12月23日 朝7:00公開予定）は、エンタープライズ生成AIの安全な活用を支える「Now Assistとモデル非依存設計によるTrust Guardrail」を解説します。

全25回の連載シラバスや公開状況は [Qiita Advent Calendar 2026 カレンダーページ](https://qiita.com/advent-calendar/2026/servicenow-well-architected) および [公式GitHubリポジトリ](https://github.com/mucho243/servicenow-well-architected-framework) をご覧ください。
:::

---

> ◀ [Day 21: 変革を支えるデータ非保持（Zero Copy）連携：Remote TablesとKafka統合](https://qiita.com/mucho243/items/0197b0ab87a2b59164c8) ｜ [目次（Calendar）](https://qiita.com/advent-calendar/2026/servicenow-well-architected) ｜ [Day 23: サービス組込型生成AIのTrust Guardrail：Now Assistとモデル非依存設計](https://qiita.com/mucho243/items/62e9142c0877172b7197) ▶

---

## フィードバック・改善提案（GitHub Pull Request / Issue）

本連載（ServiceNow Well-Architected Framework）の記事原稿および検証コードはGitHubリポジトリで公開・管理しています。誤字脱字の修正、最新リリース仕様へのアップデート提案、現場での知見・アンチパターンの追加などは、以下のリンクからPull RequestまたはIssueとしてお寄せください。

- **連載リポジトリ**: [mucho243/servicenow-well-architected-framework](https://github.com/mucho243/servicenow-well-architected-framework)
- **本記事の原稿ファイル（PR対象）**: [articles/Day22.md](https://github.com/mucho243/servicenow-well-architected-framework/blob/main/articles/Day22.md)
- **Issue作成（誤記報告・改善提案）**: [GitHub Issues](https://github.com/mucho243/servicenow-well-architected-framework/issues)

[^mid-arch]: [ServiceNow Product Docs - MID Server and ECC Queue Architecture](https://www.servicenow.com/docs/r/servicenow-platform/mid-server/ecc-queue-mid-server.html)

[^kb-network]: [ServiceNow Product Docs - MID Server System and Network Requirements](https://www.servicenow.com/docs/r/servicenow-platform/mid-server/r_MIDServerSystemRequirements.html)

[^mid-cluster]: [ServiceNow Product Docs - Configure a MID Server Cluster](https://www.servicenow.com/docs/r/servicenow-platform/mid-server/t_ConfigureAMIDServerCluster.html)

[^mid-cap]: [ServiceNow Product Docs - MID Server Capabilities and IP Routing](https://www.servicenow.com/docs/r/servicenow-platform/orchestration/mid-server-capabilities.html)

[^mid-memory]: [ServiceNow Product Docs - MID Server Sizing and Memory Prerequisites](https://www.servicenow.com/docs/r/servicenow-platform/mid-server/mid-server-install-prereqs.html)