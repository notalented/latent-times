#!/usr/bin/env python3
"""
The Latent Times — AI news aggregator for a TRMNL newspaper screen.

Fetches the RSS/Atom feeds in sources.json, cleans and de-duplicates them,
clusters stories that several outlets are covering, ranks everything, and
writes one compact JSON file (well under 10 KB) for TRMNL to poll.

Standard library only. Usage:
    python build_news.py                       # writes ../docs/news.json
    python build_news.py --out news.json --tz America/Chicago
    python build_news.py --from-dir fixtures/  # offline: read <name>.xml files
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import json
import math
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (compatible; LatentTimesBot/1.0; +https://usetrmnl.com)"
MAX_AGE_HOURS = 72          # ignore anything older than this
HALF_LIFE_HOURS = 20        # recency decay
FOUNDED = datetime(2026, 1, 1, tzinfo=timezone.utc)  # for the "No." on the folio

# ---------------------------------------------------------------- keywords --
BOOST = {  # word/phrase -> score multiplier contribution
    r"\b(launch(es|ed)?|introduc(es|ing|ed)|unveil(s|ed)?|releas(es|ed)|announc(es|ed)|debut)": 0.25,
    r"\b(gpt|claude|gemini|llama|grok|mistral|qwen|deepseek|o\d|sora|veo)\b": 0.30,
    r"\b(openai|anthropic|deepmind|google|meta|microsoft|nvidia|apple|amazon|xai|mistral)\b": 0.20,
    r"\b(raises?|funding|valuation|acquir(es|ed|ition)|ipo|billion)\b": 0.20,
    r"\b(lawsuit|sues?|court|ban|regulat\w*|senate|congress|eu ai act|executive order|ftc|doj)\b": 0.15,
    r"\b(agent(s|ic)?|reasoning|frontier|benchmark|open[- ]weights?|open[- ]source)\b": 0.10,
    r"\b(generally available|\bga\b|now available)\b": 0.10,
}
PENALTY = {
    r"\b(sponsored|insights|webinar|podcast transcript|customer story|case study)\b": 0.55,
    r"\b(year in review|recap|roundup|this week in|newsletter|installer|our favorite|gift guide|deals?)\b": 0.45,
    r"\b(how to|tutorial|step[- ]by[- ]step|guide to)\b": 0.20,
}
SECTION_RULES = [  # (regex, section) — first match overrides the source default
    (r"\b(lawsuit|sues?|court|regulat\w*|senate|congress|policy|eu ai act|ftc|doj|copyright|election|safety researchers)\b", "industry"),
    (r"\b(raises?|funding|valuation|acquir\w+|ipo|vcs?|investors?|wall street|revenue)\b", "industry"),
    (r"\b(open[- ]weights?|hugging ?face|lora|vllm|arxiv|paper|dataset|benchmark)\b", "research"),
    (r"\b(bedrock|sagemaker|databricks|snowflake|fabric|lakehouse|lakebase|azure|copilot studio|enterprise|warehouse)\b", "enterprise"),
]
AI_RE = re.compile(r"\b(ai|a\.i\.|artificial intelligence|llms?|gpt[\w.-]*|chatgpt|claude|gemini|copilot|openai|anthropic|deepmind|"
                   r"model(s)?|agent(s|ic)?|machine learning|ml|neural|genai|generative|chatbot|inference|transformer|"
                   r"nvidia|mistral|llama|grok|xai|robot\w*|deepfake\w*|cortex|mosaic|bedrock)\b", re.I)
STOP = set("""a an the and or of to in on for with from by at as is are was were be been it its this that these
those new how why what who when your you we our their his her they them into over after about than more most can
will just now says said not no vs via up out all ai""".split())

# ------------------------------------------------------------------ fetch --
def fetch(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(4_000_000)  # cap at 4 MB; some vendor feeds are huge


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def child_text(el, *names) -> str:
    for c in el:
        if local(c.tag) in names:
            if local(c.tag) == "link" and c.get("href"):
                if c.get("rel", "alternate") == "alternate":
                    return c.get("href")
                continue
            t = "".join(c.itertext()).strip()
            if t:
                return t
    return ""


def parse_date(s: str):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
TAIL_RE = re.compile(r"(The post .+? appeared first on .+?\.?$)|(\[(…|\.\.\.)\]$)|(Continue reading.*$)|(Read more.*$)|(Comments$)", re.I)


def clean(s: str) -> str:
    s = html.unescape(TAG_RE.sub(" ", s or ""))
    s = WS_RE.sub(" ", s).strip()
    s = TAIL_RE.sub("", s).strip()
    if s.startswith("Article URL:") or s.startswith("Comments URL:"):  # hnrss boilerplate, no real summary
        return ""
    if s.lower().startswith("arxiv:"):  # "arXiv:2512.0001v1 Announce Type: new Abstract: ..."
        s = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*(Abstract:)?\s*", "", s, flags=re.I)
    return s


def parse_feed(raw: bytes, src: dict) -> list[dict]:
    if raw[:2] == b"\x1f\x8b":
        import gzip
        raw = gzip.decompress(raw)
    raw = raw.lstrip(b"\xef\xbb\xbf \r\n\t")
    root = ET.fromstring(raw)
    nodes = [e for e in root.iter() if local(e.tag) in ("item", "entry")]
    out = []
    for n in nodes[: src.get("max_items", 25)]:
        title = clean(child_text(n, "title"))
        if not title:
            continue
        summary = clean(child_text(n, "description", "summary", "encoded", "content"))
        if src.get("ai_only") and not AI_RE.search(title + " " + summary[:400]):
            continue
        out.append({
            "title": title,
            "summary": summary,
            "link": child_text(n, "link", "guid", "id"),
            "published": parse_date(child_text(n, "pubdate", "published", "updated", "date")),
            "source": src["name"],
            "section": src["section"],
            "weight": float(src.get("weight", 1.0)),
        })
    return out


# ---------------------------------------------------------------- ranking --
def tokens(s: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9.\-]+", s.lower())
    return {w.strip(".-") for w in words if w not in STOP and len(w) > 2}


def keyword_factor(text: str) -> float:
    t = text.lower()
    f = 1.0
    for pat, v in BOOST.items():
        if re.search(pat, t):
            f += v
    for pat, v in PENALTY.items():
        if re.search(pat, t):
            f -= v
    return max(f, 0.15)


def assign_section(item) -> str:
    t = (item["title"] + " " + item["summary"][:200]).lower()
    for pat, sec in SECTION_RULES:
        if sec == "research" and item["section"] == "enterprise":
            continue  # a vendor blog post about "datasets" is still enterprise news
        if re.search(pat, t):
            return sec
    return item["section"]


def cluster(items: list[dict], threshold: float = 0.34) -> list[list[dict]]:
    """Greedy title-similarity clustering so one story covered by 3 outlets ranks as one big story."""
    clusters: list[tuple[set, list]] = []
    for it in items:
        tk = tokens(it["title"])
        best, best_sim = None, 0.0
        for c in clusters:
            inter = len(tk & c[0])
            if inter < 2:
                continue
            sim = inter / max(1, min(len(tk), len(c[0])))
            if sim > best_sim:
                best, best_sim = c, sim
        if best and best_sim >= threshold and it["source"] not in {x["source"] for x in best[1]}:
            best[1].append(it)
            best[0].update(tk)
        else:
            clusters.append((set(tk), [it]))
    return [c[1] for c in clusters]


def score_cluster(c: list[dict], now: datetime) -> float:
    s = 0.0
    for it in c:
        age_h = max(0.0, (now - it["published"]).total_seconds() / 3600)
        decay = 0.5 ** (age_h / HALF_LIFE_HOURS)
        s = max(s, it["weight"] * decay * keyword_factor(it["title"] + " " + it["summary"][:240]))
    return s * (1 + 0.45 * (len(c) - 1))  # coverage bonus per extra outlet


# ------------------------------------------------------------- formatting --
def trim(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    cut = s[: n + 1].rsplit(" ", 1)[0].rstrip(",;:—-– ")
    return cut + "…"


def first_sentences(s: str, n: int) -> str:
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z“\"])", s)
    out = ""
    for x in sents:
        if len(out) + len(x) + 1 > n and out:
            break
        out = (out + " " + x).strip()
    out = trim(out, n)
    if out and out[-1] not in ".!?…\"”’)":
        out += "…"
    return out


def age(d: datetime, now: datetime) -> str:
    m = int((now - d).total_seconds() // 60)
    if m < 60:
        return f"{max(m, 1)}m ago"
    h = m // 60
    return f"{h}h ago" if h < 24 else f"{h // 24}d ago"


def story(c: list[dict], now: datetime, dek_len: int, head_len: int = 110) -> dict:
    lead = max(c, key=lambda x: (x["weight"], len(x["summary"])))
    others = [x["source"] for x in c if x is not lead]
    d = {
        "headline": trim(lead["title"], head_len),
        "source": lead["source"],
        "age": age(min(x["published"] for x in c), now),
        "also": others[:3],
        "link": lead["link"],
    }
    if dek_len:
        d["dek"] = first_sentences(lead["summary"], dek_len) if lead["summary"] else ""
    return d


# ------------------------------------------------------------------- main --
def build(cfg: dict, raws: dict[str, bytes], tz: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    items, ok = [], []
    for src in cfg["sources"]:
        raw = raws.get(src["name"])
        if not raw:
            continue
        try:
            got = parse_feed(raw, src)
        except ET.ParseError as e:
            print(f"  ! {src['name']}: parse error {e}", file=sys.stderr)
            continue
        got = [g for g in got if g["published"] and now - g["published"] < timedelta(hours=MAX_AGE_HOURS)
               and g["published"] <= now + timedelta(hours=1)]
        if got:
            ok.append(src["name"])
        items.extend(got)

    # exact-title dedupe, then section, then cluster
    seen, uniq = set(), []
    for it in sorted(items, key=lambda x: x["published"], reverse=True):
        key = re.sub(r"\W+", "", it["title"].lower())[:80]
        if key not in seen:
            seen.add(key)
            it["section"] = assign_section(it)
            uniq.append(it)
    ranked = sorted(cluster(uniq), key=lambda c: score_cluster(c, now), reverse=True)

    # lead and the two second-tier stories need a real summary to fill their columns
    def has_dek(c, n):
        return any(len(x["summary"]) > n for x in c)
    lead_i = next((i for i, c in enumerate(ranked[:8]) if has_dek(c, 160)), 0)
    lead_c = ranked.pop(lead_i) if ranked else None
    second = []
    for _ in range(2):
        j = next((i for i, c in enumerate(ranked[:10]) if has_dek(c, 80)
                  and c[0]["source"] not in [x[0]["source"] for x in second]), None)
        if j is None:
            break
        second.append(ranked.pop(j))

    sec_names = cfg["sections"]
    sections = {k: [] for k in sec_names}
    brief, per_source = [], {}
    for c in ranked:
        sec = c[0]["section"]
        src = c[0]["source"]
        if len(sections[sec]) < 4 and per_source.get((sec, src), 0) < 2:
            sections[sec].append(story(c, now, 0, 96))
            per_source[(sec, src)] = per_source.get((sec, src), 0) + 1
        elif len(brief) < 12 and keyword_factor(c[0]["title"]) >= 0.8:
            brief.append({"headline": trim(c[0]["title"], 80), "source": c[0]["source"]})

    local_now = now.astimezone(ZoneInfo(tz))
    return {
        "edition": {
            "date": local_now.strftime("%A, %B %-d, %Y"),
            "updated": local_now.strftime("%-I:%M %p ").replace("AM", "a.m.").replace("PM", "p.m.") + local_now.strftime("%Z"),
            "number": f"No. {(now - FOUNDED).days + 1}",
            "volume": f"Vol. {local_now.year - 2025}",
            "story_count": len(uniq),
            "source_count": len(ok),
        },
        "lead": story(lead_c, now, 520, 120) if lead_c else None,
        "secondary": [story(c, now, 200, 100) for c in second],
        "sections": [{"key": k, "name": sec_names[k], "items": sections[k]} for k in sec_names],
        "brief": brief,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "sources.json"))
    ap.add_argument("--out", default=str(HERE.parent / "docs" / "news.json"))
    ap.add_argument("--tz", default="America/Chicago")
    ap.add_argument("--from-dir", help="read <source name>.xml files instead of fetching")
    ap.add_argument("--now", help="ISO timestamp to treat as 'now' (testing)")
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text())
    raws: dict[str, bytes] = {}
    if a.from_dir:
        for src in cfg["sources"]:
            p = Path(a.from_dir) / f"{src['name']}.xml"
            if p.exists():
                raws[src["name"]] = p.read_bytes()
    else:
        def grab(src):
            try:
                return src["name"], fetch(src["url"])
            except Exception as e:  # noqa: BLE001 — a dead feed should never break the paper
                print(f"  ! {src['name']}: {e}", file=sys.stderr)
                return src["name"], None
        with cf.ThreadPoolExecutor(8) as ex:
            for name, raw in ex.map(grab, cfg["sources"]):
                if raw:
                    raws[name] = raw

    now = datetime.fromisoformat(a.now) if a.now else None
    paper = build(cfg, raws, a.tz, now)
    if not paper["lead"]:
        sys.exit("No stories parsed — leaving the previous edition in place.")
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(paper, ensure_ascii=False, separators=(",", ":"))
    out.write_text(body)
    print(f"Wrote {out} — {len(body):,} bytes, {paper['edition']['story_count']} stories from "
          f"{paper['edition']['source_count']} sources. Lead: {paper['lead']['headline']}")


if __name__ == "__main__":
    main()
