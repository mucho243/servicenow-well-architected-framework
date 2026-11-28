# コントリビューションガイドライン（CONTRIBUTING.md）

`servicenow-well-architected-framework` リポジトリへのフィードバックや改善提案に関心をお持ちいただきありがとうございます。
ServiceNowのバージョンアップ（ファミリーリリース）や現場の実践知を継続的に反映し、日本のServiceNowエンジニア・アーキテクトにとって実用的なリファレンスを維持するため、Pull RequestおよびIssueを受け付けています。

---

## 歓迎するフィードバック・Pull Requestの範囲

1. **誤字脱字・表記揺れ・リンク切れの修正**
   - 公式ドキュメント（ServiceNow Docs / Developer Site / Now Learning等）のURL変更やタイポの修正。
2. **新ファミリーリリースに伴う仕様更新・追従**
   - 新リリースでのAPI仕様変更、非推奨化（Deprecation）、新機能追加に伴う記述のアップデート。
3. **検証コード・設定手順の改善**
   - 記事内のサンプルスクリプト（GlideQuery、Script Include、Fluentコード等）のバグ修正やベストプラクティス改善。
4. **「実務上の注意点・現場のハマりどころ」の追加**
   - 実際のプロジェクトやPDI検証で遭遇したエッジケースや回避策の共有。

## 対象外となるもの（Out of Scope）

- 個別プロジェクトや特定顧客環境におけるトラブルシューティング・導入相談（[ServiceNow Community](https://www.servicenow.com/community/) またはHIサポートをご利用ください）。
- 一次情報（公式ドキュメント・KB・実機検証）の裏付けがない推測ベースの変更。

---

## 執筆・編集スタイルルール（Pull Request作成時のお願い）

記事の一貫性と可読性を保つため、原稿（`articles/Day*.md`）を編集する際は以下のルールに沿った記述をお願いします。

1. **結論ファースト（PREP法）**: 冒頭で結論と技術的根拠を端的に提示します。
2. **客観的な技術記述**: 煽り表現や過剰な形容詞（「圧倒的な」「魔法の」「大惨事」等）を避け、事実とメカニズムに基づいた記述とします。
3. **文体と文長**:
   - 文末は「〜です」「〜ます」「〜となります」の断定形（です・ます調）に統一します。
   - 1文は40〜60文字程度（一文一義）、段落は150文字前後を目安に改行します。
   - 指示代名詞（これ・それ・あれ・この・その）を極力避け、具体的な名詞（テーブル名・API名・機能名）を明記します。
4. **一次情報の脚注付与**: 新たな仕様や数値を追記する場合は、末尾の `## 公式情報ソース・注釈一覧` に公式ドキュメントの参照リンク（`[^id]`）を追加してください。

---

## 技術ファクトチェック＆表記統一ルール（ServiceNow OOTB準拠）

記事の修正や新規知見の追加を行う際は、以下のServiceNow標準（OOTB）仕様との整合性を必ず確認してください。

1. **テーブル物理名の厳密な表記**
   - **イベントテーブル**: 物理名はアンダースコアなしの `sysevent`（シャード名は `sysevent0000`〜`sysevent0007`）です。`sys_event` や `sys_event.list` は使用しません（Day 13の確定タイトル表記を除く）。
   - **イベントキュー処理**: OOTB環境に `sysevent_queue` テーブルは存在しません。カスタムキューを処理する設定は `sys_trigger`（`All > System Scheduler > Scheduled Jobs > Scheduled Jobs`）の `Events Process` ジョブ複製（`GlideEventManager('queue_name').process();`）として記述します。
   - **Slow Queries**: 実体テーブルは `sys_query_pattern`（`sys_query_pattern.list`）です。`syslog_transaction` はトランザクションログであり、Example transaction の参照先として区別します。
   - **`sys_audit` と Table Rotation**: `sys_audit` へ上書き型 Table Rotation を適用する記述は不可（アンチパターン）です。Table Rotation 対象は `sysevent` や `sys_history_line` 等に限られます。
2. **API・セキュリティ・AI機能の仕様**
   - **`GlideQuery` 全件カウント**: 単純な件数取得は `new GlideQuery('table').count()` を使用します（`.aggregate('COUNT', '*')` は避けてください）。
   - **Now Assist Guardian の `Severity` しきい値**: `Low` が最も厳格（微細な兆候も検知）、`High` が最も寛容（明白な攻撃のみ検知）となる仕様を正確に記述します。
3. **ナビゲーションパス（`All > ...`）とコマンド表記**
   - 異なる階層を `/` で誤結合せず、独立したパスとして明記します（例：`All > System Definition > Client Scripts`、`All > System Security > Restricted Caller Access`、`All > System Clone > Preserve Data` / `Exclude Tables`、`All > Process Automation > Flow Designer`）。
   - メニュー名の単複や表記揺れに注意します（`Transaction Quota Rules`、`Table Rotations`、`System Policy > Events > Registry`、`Access Analyzer > Analyze Access`、`Scripts - Background` / `sys.scripts.do`、`Now Assist Admin > Settings` 内の `Settings` タブ）。
4. **永続的な参考文献リンク**
   - `/bundle/...` 等の古いリリース固有 URL は使用せず、`https://www.servicenow.com/docs/r/...` 形式の永続パスや不変の Support KB 番号（`KBxxxxxxx`）を記載してください。
5. **画面キャプチャ・検証画像の取り扱い**
   - PRやIssueにPDI実機の画面キャプチャを添付・提案する場合は、インスタンス番号（`devXXXXX`）や不要な個人情報・企業固有情報のマスキング（ブラウザ検証ツールでの置換やモザイク処理）を必ず行ってください。


