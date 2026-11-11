#!/usr/bin/env python3
"""
ServiceNow Well-Architected Framework 2026 - Gemini Autonomous Fact Checker & Reviewer
Uses Gemini Free Tier (gemini-1.5-flash) to review articles against latest ServiceNow standards.
"""
import glob, json, os, subprocess, sys, urllib.request

def call_gemini(api_key, prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json"
        }
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req) as res:
        data = json.load(res)
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text)

REVIEW_PROMPT_TEMPLATE = """あなたはServiceNowの最高峰認定アーキテクト（CTA: Certified Technical Architect）です。
以下のServiceNow技術記事（Markdown）を精読し、最新のアーキテクチャ基準（RaptorDB、CSDM 5.0、最新ファミリーリリース仕様）に照らしてファクトチェックおよびセルフレビューを実施してください。

【レビュー観点】
1. 事実誤認・陳腐化した記述: 旧バージョン（MariaDB前提やCSDM 4.0以前など）の記述が残っていないか？
2. API・コードの正確性: 非推奨APIや、構文エラー、ベストプラクティス違反（N+1、getRowCount等）がないか？
3. 実務上の注意点（ハマりどころ）: 現場でP1重大障害を引き起こしかねない盲点が抜けていないか？

【対象記事】
{article_content}

【出力フォーマット】
以下のJSONフォーマットのみを出力してください：
{{
  "needs_update": trueまたはfalse,
  "summary": "レビュー結果の全体要約（100〜200文字程度）",
  "issues": [
    {{
      "category": "事実誤認" または "API・コード改善" または "実務注意点追加",
      "target_section": "対象の見出し名",
      "current_text": "現在の問題箇所（該当があれば引用）",
      "suggested_text": "推奨する修正テキスト案",
      "rationale": "修正が必要な技術的理由・公式根拠"
    }}
  ]
}}
"""

def main():
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("GEMINI_API_KEY is not configured in Secrets. Skipping Gemini review.")
        sys.exit(0)

    target_day = os.environ.get("TARGET_DAY", "auto").strip()
    target_files = sorted(glob.glob("articles/Day*.md"))

    if not target_files:
        print("No articles found in articles/ directory. (Articles may be published daily in December).")
        sys.exit(0)

    # Filter target file
    files_to_review = target_files
    if target_day != "all" and target_day != "auto":
        files_to_review = [f for f in target_files if target_day.lower() in f.lower()]

    print(f"Reviewing {len(files_to_review)} articles using Gemini 1.5 Flash (Free Tier)...")

    results = []
    for fp in files_to_review:
        with open(fp, "r", encoding="utf-8") as f:
            content = f.read()

        prompt = REVIEW_PROMPT_TEMPLATE.format(article_content=content)
        try:
            res = call_gemini(api_key, prompt)
            day_name = os.path.basename(fp)
            if res.get("needs_update") and res.get("issues"):
                print(f"[{day_name}] Update suggested: {res.get('summary')}")
                results.append((day_name, res))
            else:
                print(f"[{day_name}] Review OK: No critical updates needed.")
        except Exception as e:
            print(f"Error reviewing {fp}: {e}")

    if results:
        report = ["## 🤖 Gemini自律ファクトチェック＆改善提案レポート\n"]
        for day_name, res in results:
            report.append(f"### 📄 `{day_name}`: {res.get('summary')}\n")
            for iss in res.get("issues", []):
                report.append(f"- **[{iss.get('category')}] {iss.get('target_section')}**")
                report.append(f"  - **理由**: {iss.get('rationale')}")
                if iss.get("current_text"):
                    report.append(f"  - **現状**: {iss.get('current_text')}")
                if iss.get("suggested_text"):
                    report.append(f"  - **提案**: {iss.get('suggested_text')}")
                report.append("")

        report_md = "\n".join(report)
        with open("gemini_review_report.md", "w", encoding="utf-8") as fp:
            fp.write(report_md)
        print("Report saved to gemini_review_report.md")

if __name__ == "__main__":
    main()
