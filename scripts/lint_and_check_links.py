#!/usr/bin/env python3
"""
ServiceNow Well-Architected Framework 2026 - Linter & Link Checker
"""
import glob, os, re, sys, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

BANNED_WORDS = [
    "圧倒的", "次世代の", "新次元", "処方箋", "麻薬", "爆弾", "大惨事",
    "悪夢", "ゴミ箱", "外燃機関", "守護者", "枚挙にいとまがありません",
    "起用しました", "〜していませんか", "一度はあるはずです", "お疲れ様でした",
    "体験してみてください", "未来へ進化しました", "完走してくれました"
]

DEPRECATED_PATTERNS = [
    (r"while\s*\(gr\.next\(\)\)\s*\{[^}]*\.query\(", "Potential N+1 query loop detected inside while(gr.next())"),
]

def check_content(file_path, content):
    issues = []
    lines = content.splitlines()

    for i, line in enumerate(lines, 1):
        for bw in BANNED_WORDS:
            if bw in line:
                issues.append(f"Line {i}: Banned AI/sensational word found: '{bw}'")

    for pat, desc in DEPRECATED_PATTERNS:
        if re.search(pat, content):
            issues.append(f"Code pattern warning: {desc}")

    # Check unparsed bold around Japanese quotes (excluding list labels like - **Label**:)
    for i, line in enumerate(lines, 1):
        lstrip = line.lstrip("0123456789. -*")
        if lstrip.startswith("**") and lstrip.endswith("**"):
            continue # Heading or full bold line is fine
        if re.search(r"[^\s*]\*\*[「『][^\n*]+[」』]\*\*", line):
            issues.append(f"Line {i}: Japanese brackets wrapped in bold ** adjacent to text may fail markdown rendering.")

    return issues

def check_url(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            status = res.getcode()
            if status >= 400:
                return (url, f"HTTP {status}")
            return (url, None)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return (url, "Broken link (HTTP 404)")
        return (url, None) # Ignore 403 bot challenges
    except Exception as e:
        return (url, f"Network error: {type(e).__name__}")

def main():
    target_files = sorted(glob.glob("articles/Day*.md"))
    if not target_files:
        print("No articles/Day*.md files found in articles/ (they are in Secrets before daily publishing).")
        sys.exit(0)

    print(f"Checking {len(target_files)} articles...")
    total_issues = {}
    all_urls = set()
    url_to_files = {}

    for fp in target_files:
        with open(fp, "r", encoding="utf-8") as f:
            content = f.read()
        issues = check_content(fp, content)
        if issues:
            total_issues[fp] = issues

        # Support both regular [^id]: and escaped [\^id]: format
        for m in re.finditer(r"\[\\?\^[^]]+\]:\s*\[?[^\]]*\]?\(?(https?://[^\s)]+)\)?", content):
            u = m.group(1).rstrip(".")
            all_urls.add(u)
            url_to_files.setdefault(u, []).append(fp)

    print(f"Found {len(all_urls)} unique reference URLs to check.")
    broken_links = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, err in ex.map(check_url, list(all_urls)):
            if err:
                files_str = ", ".join(url_to_files.get(u, []))
                broken_links.append(f"- {u} -> {err} (in {files_str})")

    has_errors = False
    report = []
    if total_issues:
        has_errors = True
        report.append("### ⚠️ スタイル・非推奨コード検出レポート\n")
        for fp, iss in total_issues.items():
            report.append(f"#### `{fp}`")
            for item in iss:
                report.append(f"- {item}")
            report.append("")

    if broken_links:
        has_errors = True
        report.append("### 🔗 リンク切れ・参照URLエラー\n")
        report.extend(broken_links)
        report.append("")

    if has_errors:
        report_text = "\n".join(report)
        print(report_text)
        with open("linter_report.md", "w", encoding="utf-8") as fp:
            fp.write(report_text)
        sys.exit(1)
    else:
        print("✅ All checks passed! No banned words, deprecated patterns, or broken links detected.")
        sys.exit(0)

if __name__ == "__main__":
    main()
