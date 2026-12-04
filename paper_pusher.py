#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
前沿论文定向追踪 -> AI 中文精读点评 -> PushPlus 微信卡片推送
针对方向：数控机床/电主轴热误差建模、灰箱热网络、PINN、热滞后与跨工况预测
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import requests

# 确保 Windows 终端 UTF-8 输出不乱码
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
ENV_PATH = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"
HISTORY_PATH = DATA_DIR / "sent_history.json"
OUTPUT_DIR = BASE_DIR / "output"

OPENALEX_API = "https://api.openalex.org/works"
CROSSREF_API = "https://api.crossref.org/works/"
PUSHPLUS_API = "https://www.pushplus.plus/send"

# 忽略系统与环境变量代理的直连会话（解决代理关闭后残留 HTTP_PROXY 报错问题）
_DIRECT_SESSION = requests.Session()
_DIRECT_SESSION.trust_env = False


def http_request(
    method: str,
    url: str,
    *,
    force_direct: bool = False,
    **kwargs: Any,
) -> requests.Response:
    """统一 HTTP 请求：支持强制直连，且遇到失效代理（ProxyError）时自动回退直连。"""
    if force_direct:
        return _DIRECT_SESSION.request(method, url, **kwargs)
    try:
        return requests.request(method, url, **kwargs)
    except requests.exceptions.ProxyError:
        return _DIRECT_SESSION.request(method, url, **kwargs)


def load_env_file(env_path: Path) -> None:
    """轻量读取 .env 文件，不覆盖系统已有的环境变量（兼容 GitHub Actions）。"""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_history() -> dict[str, dict[str, str]]:
    if not HISTORY_PATH.exists():
        return {}
    try:
        return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_history(history: dict[str, dict[str, str]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_PATH.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (title or "").lower())


def reconstruct_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """将 OpenAlex 的 abstract_inverted_index 还原为正常摘要文本。"""
    if not inverted_index:
        return ""
    pos_map: dict[int, str] = {}
    for word, positions in inverted_index.items():
        for pos in positions:
            pos_map[pos] = word
    if not pos_map:
        return ""
    return " ".join(pos_map[i] for i in sorted(pos_map.keys())).strip()


def fetch_crossref_abstract(doi_url: str) -> str:
    """当 OpenAlex 缺摘要时，尝试从 Crossref 补全。"""
    if not doi_url:
        return ""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi_url.strip(), flags=re.I)
    if not doi:
        return ""
    try:
        resp = http_request(
            "GET",
            f"{CROSSREF_API}{doi}",
            headers={"User-Agent": "PaperWeChatPush/1.0"},
            timeout=8,
        )
        if not resp.ok:
            return ""
        raw_abs = resp.json().get("message", {}).get("abstract", "")
        if not raw_abs:
            return ""
        clean = re.sub(r"<[^>]+>", " ", raw_abs)
        return re.sub(r"\s+", " ", html.unescape(clean)).strip()
    except Exception:
        return ""


def fetch_openalex_papers(
    config: dict[str, Any],
    lookback_days: int,
    per_query: int = 25,
) -> list[dict[str, Any]]:
    today = dt.date.today()
    since_date = (today - dt.timedelta(days=lookback_days)).isoformat()
    until_date = (today + dt.timedelta(days=3)).isoformat()  # 避免极少数未来预印日期干扰
    email = os.getenv("OPENALEX_EMAIL", "").strip()

    headers = {
        "User-Agent": (
            f"PaperWeChatPush/1.0 (mailto:{email})"
            if email
            else "PaperWeChatPush/1.0"
        )
    }

    collected: dict[str, dict[str, Any]] = {}
    seen_titles: set[str] = set()

    for q in config.get("queries", []):
        q_name = q.get("name", "未命名检索")
        q_filter = q.get("openalex_filter", "")
        if not q_filter:
            continue

        full_filter = (
            f"{q_filter},from_publication_date:{since_date},"
            f"to_publication_date:{until_date}"
        )
        params = {
            "filter": full_filter,
            "per-page": per_query,
            "sort": "publication_date:desc",
        }
        print(f"[检索] {q_name} (近 {lookback_days} 天)...")
        try:
            resp = http_request("GET", OPENALEX_API, params=params, headers=headers, timeout=20)
            resp.raise_for_status()
            results = resp.json().get("results", [])
        except Exception as exc:
            print(f"  ! 检索失败: {exc}")
            continue

        print(f"  -> 命中 {len(results)} 篇候选文献")
        for work in results:
            title = (work.get("title") or "").strip()
            if not title:
                continue
            doi = (work.get("doi") or "").strip()
            oa_id = (work.get("id") or "").strip()
            norm_t = normalize_title(title)
            uid = doi.lower() if doi else (oa_id.lower() or norm_t)

            if uid in collected or norm_t in seen_titles:
                if uid in collected and q_name not in collected[uid]["matched_queries"]:
                    collected[uid]["matched_queries"].append(q_name)
                continue

            primary_loc = work.get("primary_location") or {}
            source = primary_loc.get("source") or {}
            journal = (source.get("display_name") or "未知期刊/预印本").strip()
            landing_url = primary_loc.get("landing_page_url") or doi or oa_id

            authors = []
            for a in (work.get("authorships") or [])[:5]:
                name = (a.get("author") or {}).get("display_name")
                if name:
                    authors.append(name)
            if len(work.get("authorships") or []) > 5:
                authors.append("et al.")

            abstract = reconstruct_abstract(work.get("abstract_inverted_index"))
            concepts = [
                c.get("display_name", "")
                for c in (work.get("concepts") or [])[:6]
                if c.get("display_name")
            ]

            collected[uid] = {
                "uid": uid,
                "title": title,
                "doi": doi,
                "url": landing_url,
                "publication_date": work.get("publication_date") or "",
                "journal": journal,
                "authors": ", ".join(authors) if authors else "未知作者",
                "abstract": abstract,
                "concepts": concepts,
                "matched_queries": [q_name],
            }
            seen_titles.add(norm_t)

    return list(collected.values())


def score_and_filter_papers(
    papers: list[dict[str, Any]],
    config: dict[str, Any],
    history: dict[str, dict[str, str]],
    ignore_history: bool,
    max_papers: int,
) -> list[dict[str, Any]]:
    priority_journals = {j.lower() for j in config.get("priority_journals", [])}
    boost_keywords: dict[str, int] = {
        k.lower(): int(v) for k, v in config.get("boost_keywords", {}).items()
    }
    exclude_keywords = [k.lower() for k in config.get("exclude_keywords", [])]
    required_any = [k.lower() for k in config.get("required_any_keywords", [])]
    min_score = int(config.get("min_relevance_score", 3))

    scored: list[dict[str, Any]] = []
    for p in papers:
        if not ignore_history and p["uid"] in history:
            continue

        text_blob = f"{p['title']} {p['abstract']} {' '.join(p['concepts'])}".lower()
        if any(bad in text_blob for bad in exclude_keywords):
            continue
        if required_any and not any(req in text_blob for req in required_any):
            continue

        score = 0
        matched_kws: list[str] = []
        title_lower = p["title"].lower()

        for kw, weight in boost_keywords.items():
            if kw in title_lower:
                score += weight + 2  # 标题直接命中额外加权
                matched_kws.append(kw)
            elif kw in text_blob:
                score += weight
                matched_kws.append(kw)

        is_priority = p["journal"].lower() in priority_journals
        if is_priority:
            score += 4

        if score < min_score:
            continue

        p["score"] = score
        p["is_priority_journal"] = is_priority
        p["matched_keywords"] = matched_kws[:6]
        scored.append(p)

    # 先按相关性分数降序，再按发表日期降序
    scored.sort(key=lambda x: (x["score"], x["publication_date"]), reverse=True)
    selected = scored[:max_papers]

    # 仅对最终入选论文尝试 Crossref 摘要补全，减少网络耗时
    for p in selected:
        if not p["abstract"] and p["doi"]:
            fallback_abs = fetch_crossref_abstract(p["doi"])
            if fallback_abs:
                p["abstract"] = fallback_abs

    return selected


def build_fallback_analysis(paper: dict[str, Any]) -> dict[str, Any]:
    """未配置大模型 API 或调用失败时的本地规则兜底分析。"""
    score = paper.get("score", 0)
    stars = 5 if score >= 18 else (4 if score >= 12 else 3)
    advice = "必精读" if stars == 5 else ("速览借鉴" if stars == 4 else "了解动态")
    tags = []
    if paper.get("is_priority_journal"):
        tags.append("目标期刊")
    for kw in paper.get("matched_keywords", [])[:3]:
        tags.append(kw)

    abs_text = paper.get("abstract", "").strip()
    if abs_text:
        snippet = abs_text[:280] + ("..." if len(abs_text) > 280 else "")
    else:
        snippet = "当前数据源暂未开放该文完整摘要（常见于刚上线的新刊文章），请点击下方 DOI 链接查看原文。"

    return {
        "title_zh": paper["title"],
        "relevance_stars": stars,
        "reading_advice": advice,
        "tags": tags or ["热误差前沿"],
        "core_method": snippet,
        "connection": (
            f"命中关注词：{', '.join(paper.get('matched_keywords', [])) or '主轴热误差'}。"
            "（配置 LLM_API_KEY 后可自动生成深度中文拆解与选题借鉴点）"
        ),
        "ai_generated": False,
    }


def extract_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    if fence_match:
        text = fence_match.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


def analyze_papers_with_llm(
    papers: list[dict[str, Any]],
    research_profile: str,
) -> None:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/")
    model = os.getenv("LLM_MODEL", "deepseek-chat").strip()

    if not api_key:
        print("[AI解读] 未配置 LLM_API_KEY，使用本地规则摘要模式（配置后自动开启中文深度精读）。")
        for p in papers:
            p["analysis"] = build_fallback_analysis(p)
        return

    endpoint = f"{base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    print(f"[AI解读] 正在调用 {model} ({base_url}) 解读 {len(papers)} 篇论文...")

    for idx, p in enumerate(papers, 1):
        has_abs = bool(p["abstract"])
        abs_block = (
            p["abstract"][:1800]
            if has_abs
            else "（无完整摘要，仅提供了标题、期刊与主题词，请勿编造实验数据或具体数值结果）"
        )
        prompt = f"""你是一位精密制造与数控机床热误差领域的资深审稿人。请结合读者的研究方向，对下面这篇最新发表论文做极简、硬核、不废话的中文速读卡片。

【读者研究方向】
{research_profile}

【待分析论文】
- 标题：{p['title']}
- 期刊：{p['journal']}
- 发表日期：{p['publication_date']}
- 作者：{p['authors']}
- 主题词：{', '.join(p['concepts'])}
- 摘要：{abs_block}

请严格只输出一个 JSON 对象，不要附加多余解释，字段如下：
{{
  "title_zh": "准确、符合机械工程术语规范的中文标题翻译",
  "relevance_stars": 1到5的整数（5表示与灰箱热网络/PINN/热滞后/变工况电主轴热误差高度直接相关）,
  "reading_advice": "从 必精读 / 速览借鉴 / 了解动态 中三选一",
  "tags": ["2到4个精炼中文短标签，如 PINN、热滞后、跨工况、顶刊"],
  "core_method": "用2句中文概括该论文解决的问题和核心方法；若无摘要请明确标注“基于标题与期刊主题推测”且绝不编造实验指标",
  "connection": "用1-2句中文指出这篇论文对读者当前选题的直接借鉴点（如方法融合、对比基线、痛点论证或实验工况设计）"
}}"""

        payload = {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": "你是严谨的学术论文分析助手，严格输出合法 JSON。",
                },
                {"role": "user", "content": prompt},
            ],
        }

        try:
            resp = http_request("POST", endpoint, headers=headers, json=payload, timeout=45)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            parsed = extract_json_object(content)
            p["analysis"] = {
                "title_zh": str(parsed.get("title_zh") or p["title"]).strip(),
                "relevance_stars": max(1, min(5, int(parsed.get("relevance_stars", 3)))),
                "reading_advice": str(parsed.get("reading_advice") or "速览借鉴").strip(),
                "tags": [str(t).strip() for t in (parsed.get("tags") or [])[:4]] or ["热误差"],
                "core_method": str(parsed.get("core_method") or "").strip(),
                "connection": str(parsed.get("connection") or "").strip(),
                "ai_generated": True,
            }
            print(f"  -> [{idx}/{len(papers)}] 完成解读: {p['analysis']['title_zh'][:36]}...")
        except Exception as exc:
            print(f"  ! [{idx}/{len(papers)}] AI 解读失败，回退规则模式: {exc}")
            p["analysis"] = build_fallback_analysis(p)


PUSHPLUS_MAX_CHARS = 19000


def render_html_report(
    papers: list[dict[str, Any]],
    lookback_days: int,
    research_profile: str,
) -> tuple[str, str]:
    today_str = dt.date.today().strftime("%Y-%m-%d")
    push_title = f"电主轴热误差前沿速递（{today_str}｜{len(papers)}篇）"

    css = (
        "<style>"
        ".pw{max-width:680px;margin:0 auto;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;background:#f1f5f9;padding:12px}"
        ".ph{background:linear-gradient(135deg,#1e3a8a,#2563eb);color:#fff;border-radius:12px;padding:14px 16px;margin-bottom:12px}"
        ".ph-t{font-size:17px;font-weight:700;margin-bottom:4px}"
        ".ph-s{font-size:12px;opacity:.92}"
        ".ph-d{font-size:11px;opacity:.84;margin-top:6px;line-height:1.45}"
        ".pc{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:13px 14px;margin-bottom:12px}"
        ".pm{margin-bottom:6px;line-height:1.4}"
        ".b{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:4px;margin-right:5px}"
        ".b1{background:#fee2e2;color:#b91c1c}.b2{background:#e0f2fe;color:#0369a1}.b3{background:#f3f4f6;color:#4b5563}"
        ".bj{display:inline-block;background:#fef3c7;color:#92400e;font-size:11px;font-weight:600;padding:2px 6px;border-radius:4px;margin-right:5px}"
        ".st{color:#f59e0b;font-size:13px;letter-spacing:1px}"
        ".dt{float:right;color:#94a3b8;font-size:11px}"
        ".tz{font-size:15px;font-weight:700;color:#0f172a;line-height:1.45}"
        ".te{font-size:12px;color:#64748b;line-height:1.4;margin-top:3px}"
        ".info{font-size:12px;color:#475569;margin:7px 0;line-height:1.45}"
        ".tags{margin-bottom:7px}"
        ".tg{display:inline-block;background:#eef2ff;color:#3730a3;font-size:11px;padding:1px 6px;border-radius:9px;margin:0 4px 4px 0}"
        ".bx{padding:7px 9px;border-radius:4px;font-size:13px;line-height:1.55;margin-bottom:7px}"
        ".bm{background:#f8fafc;border-left:3px solid #2563eb;color:#1e293b}"
        ".bc{background:#f0fdf4;border-left:3px solid #16a34a;color:#14532d}"
        ".lk{font-size:12px}.lk a{color:#2563eb;text-decoration:none;word-break:break-all}"
        ".ft{text-align:center;font-size:11px;color:#94a3b8;padding:4px 0 8px}"
        "</style>"
    )

    cards_html: list[str] = []
    for idx, p in enumerate(papers, 1):
        ana = p["analysis"]
        stars = int(ana["relevance_stars"])
        star_str = "★" * stars + "☆" * (5 - stars)
        advice = ana["reading_advice"]

        badge_cls = "b1" if advice == "必精读" else ("b2" if advice == "速览借鉴" else "b3")
        journal_badge = '<span class="bj">重点期刊</span>' if p.get("is_priority_journal") else ""
        tags_html = "".join(f'<span class="tg">#{html.escape(t)}</span>' for t in ana.get("tags", []))

        title_zh = html.escape(ana["title_zh"])
        title_en = html.escape(p["title"])
        title_en_block = f'<div class="te">{title_en}</div>' if ana["title_zh"] != p["title"] else ""

        link_url = html.escape(p["doi"] or p["url"] or "#")
        link_label = html.escape(p["doi"] or "点击查看原文")

        card = (
            '<div class="pc">'
            f'<div class="pm"><span class="b {badge_cls}">{html.escape(advice)}</span>'
            f'{journal_badge}<span class="st">{star_str}</span>'
            f'<span class="dt">{html.escape(p["publication_date"])}</span></div>'
            f'<div class="tz">{idx}. {title_zh}</div>'
            f"{title_en_block}"
            f'<div class="info"><div><b>期刊：</b>{html.escape(p["journal"])}</div>'
            f'<div><b>作者：</b>{html.escape(p["authors"])}</div></div>'
            f'<div class="tags">{tags_html}</div>'
            f'<div class="bx bm"><b>核心方法：</b>{html.escape(ana["core_method"])}</div>'
            f'<div class="bx bc"><b>选题关联：</b>{html.escape(ana["connection"])}</div>'
            f'<div class="lk"><a href="{link_url}">原文链接：{link_label}</a></div>'
            "</div>"
        )
        cards_html.append(card)

    body_html = (
        f"{css}"
        '<div class="pw">'
        '<div class="ph">'
        '<div class="ph-t">电主轴热误差 · 前沿论文速递</div>'
        f'<div class="ph-s">扫描窗口：近 {lookback_days} 天 ｜ 精选 {len(papers)} 篇 ｜ {today_str}</div>'
        f'<div class="ph-d">追踪方向：{html.escape(research_profile)}</div>'
        "</div>"
        f"{''.join(cards_html)}"
        '<div class="ft">数据来源：OpenAlex / Crossref 自动定向监测 · 点击 DOI 直达期刊主页</div>'
        "</div>"
    )
    return push_title, body_html


def render_markdown_report(papers: list[dict[str, Any]], lookback_days: int) -> str:
    today_str = dt.date.today().strftime("%Y-%m-%d")
    lines = [
        f"# 电主轴热误差前沿论文速递（{today_str}）",
        "",
        f"> 检索范围：近 {lookback_days} 天 ｜ 精选 {len(papers)} 篇",
        "",
    ]
    for idx, p in enumerate(papers, 1):
        ana = p["analysis"]
        stars = "★" * int(ana["relevance_stars"]) + "☆" * (5 - int(ana["relevance_stars"]))
        lines.extend(
            [
                f"## {idx}. {ana['title_zh']}",
                f"- **原文标题**：{p['title']}",
                f"- **推荐度**：{stars}（`{ana['reading_advice']}`）",
                f"- **期刊 / 日期**：*{p['journal']}*（{p['publication_date']}）",
                f"- **作者**：{p['authors']}",
                f"- **标签**：{' / '.join(ana.get('tags', []))}",
                f"- **核心方法**：{ana['core_method']}",
                f"- **选题关联**：{ana['connection']}",
                f"- **原文链接**：{p['doi'] or p['url']}",
                "",
            ]
        )
    return "\n".join(lines)


def send_pushplus(
    title: str,
    content_html: str,
    fallback_markdown: str = "",
) -> bool:
    token = os.getenv("PUSHPLUS_TOKEN", "").strip()
    if not token:
        print("[推送] 未配置 PUSHPLUS_TOKEN，跳过微信推送（可在 .env 或 GitHub Secrets 中填写）。")
        return False

    template = "html"
    content = content_html
    if len(content) > PUSHPLUS_MAX_CHARS:
        if fallback_markdown:
            print(
                f"[推送] HTML 长度 {len(content)} 超过 {PUSHPLUS_MAX_CHARS} 字符，"
                "自动切换为 Markdown 模板推送。"
            )
            template = "markdown"
            content = fallback_markdown
        if len(content) > PUSHPLUS_MAX_CHARS:
            suffix = "\n\n> 内容超出 PushPlus 2 万字上限，已自动截断，完整版请查看 output/latest_report.md。"
            content = content[: PUSHPLUS_MAX_CHARS - len(suffix)] + suffix

    topic = os.getenv("PUSHPLUS_TOPIC", "").strip()
    payload: dict[str, Any] = {
        "token": token,
        "title": title,
        "content": content,
        "template": template,
    }
    if topic:
        payload["topic"] = topic

    print(f"[推送] 正在通过 PushPlus 推送到微信（模板: {template}，长度: {len(content)} 字符）...")
    try:
        resp = http_request("POST", PUSHPLUS_API, force_direct=True, json=payload, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") == 200:
            print(f"  -> 微信推送成功！流水号: {data.get('data')}")
            return True
        print(f"  ! PushPlus 返回失败: {data}")
        return False
    except Exception as exc:
        print(f"  ! PushPlus 请求异常: {exc}")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="电主轴热误差前沿论文微信推送工具")
    parser.add_argument("--days", type=int, default=None, help="覆盖检索天数（默认读 config.json）")
    parser.add_argument("--max", type=int, default=None, help="覆盖单次最多推送篇数")
    parser.add_argument("--dry-run", action="store_true", help="仅生成本地 HTML/MD 预览，不推送微信、不写历史")
    parser.add_argument("--ignore-history", action="store_true", help="忽略历史去重记录（适合重新预览）")
    parser.add_argument("--skip-llm", action="store_true", help="跳过大模型调用，使用本地规则摘要")
    parser.add_argument("--test-push", action="store_true", help="发送一条测试卡片验证 PushPlus 配置")
    args = parser.parse_args()

    load_env_file(ENV_PATH)

    if args.test_push:
        ok = send_pushplus(
            "论文推送通道测试成功",
            (
                '<div style="padding:14px;font-family:sans-serif;">'
                '<h3 style="color:#1e3a8a;margin:0 0 8px 0;">PushPlus 微信推送通道已打通！</h3>'
                '<p style="color:#334155;font-size:14px;line-height:1.6;">'
                "接下来每次运行脚本或每周定时触发时，你都会在这里收到「电主轴热误差 / PINN / 灰箱热网络」前沿论文中文速递。"
                "</p></div>"
            ),
        )
        return 0 if ok else 1

    config = load_config(CONFIG_PATH)
    lookback_days = args.days or int(config.get("lookback_days", 30))
    max_papers = args.max or int(config.get("max_papers_per_push", 8))
    research_profile = config.get("research_profile", "")

    history = load_history()
    raw_papers = fetch_openalex_papers(config, lookback_days=lookback_days)
    print(f"[去重] 合并后共 {len(raw_papers)} 篇候选论文")

    selected = score_and_filter_papers(
        raw_papers,
        config=config,
        history=history,
        ignore_history=args.ignore_history or args.dry_run,
        max_papers=max_papers,
    )
    print(f"[筛选] 最终精选 {len(selected)} 篇高相关新论文")

    if not selected:
        print("[结束] 本周期暂无未推送的新增高相关论文。")
        return 0

    if args.skip_llm:
        for p in selected:
            p["analysis"] = build_fallback_analysis(p)
    else:
        analyze_papers_with_llm(selected, research_profile=research_profile)

    push_title, body_html = render_html_report(
        selected, lookback_days=lookback_days, research_profile=research_profile
    )
    md_text = render_markdown_report(selected, lookback_days=lookback_days)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    html_path = OUTPUT_DIR / "latest_preview.html"
    md_path = OUTPUT_DIR / "latest_report.md"

    full_html = (
        '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(push_title)}</title></head>"
        f'<body style="margin:0;background:#f1f5f9;">{body_html}</body></html>'
    )
    html_path.write_text(full_html, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    print(f"[输出] 已保存微信排版预览: {html_path}")
    print(f"[输出] 已保存 Markdown 归档: {md_path}")

    if args.dry_run:
        print("[预览模式] --dry-run 已开启，未向微信发送推送，未修改历史记录。")
        return 0

    pushed = send_pushplus(push_title, body_html, fallback_markdown=md_text)
    if pushed:
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        for p in selected:
            history[p["uid"]] = {
                "title": p["title"],
                "journal": p["journal"],
                "pushed_at": now_iso,
            }
        save_history(history)
        print(f"[记录] 已更新已推送历史（累计 {len(history)} 篇）: {HISTORY_PATH}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
