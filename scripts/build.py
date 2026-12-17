"""Build gaps.txt: sites a child can reach that Chrome's own "block explicit sites" filter doesn't cover.

Sources: HaGeZi DNS blocklists (category lists, GPL-3.0) cut to what people actually visit using the Tranco
top-1M ranking, plus AI companion / character role-play chat sites found by name in the Tranco ranking (no
maintained list of those exists; every name hit goes through the review below). Then:
  - drop non-navigable infrastructure (DNS resolvers, CDNs, API hosts) and anything in overrides/never-block.txt
  - add overrides/always-block.txt and the hand-curated categories in curated/*.txt (search engines, dating,
    anonymous Q&A, stranger chat: no maintained source list covers these); each file name is its category
  - a published domain that leaves the sources stays for GRACE_DAYS first (state/missing-since.json), so an
    upstream hiccup or a site hovering at a rank cut-off doesn't switch blocking on and off
  - domains that are new since the last build go through an optional AI review (Gemini, if GEMINI_API_KEY is
    set): keep -> published, drop -> recorded in never-block.txt with the reason, review -> overrides/pending.txt
    for a human. Without a key, new domains wait in pending.txt; nothing new is published unreviewed.
Outputs gaps.txt (one domain per line) and gaps.json (domain -> category, rank, reason).

Run: python scripts/build.py            (needs only the standard library)
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAGEZI = "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/{}-onlydomains.txt"
TRANCO = "https://tranco-list.eu/top-1m.csv.zip"
TRANCO_MIN_ROWS = 900_000  # fewer means a broken download: stop rather than shrink the list
# category -> Tranco rank cut-off (None = keep the whole list)
CATEGORIES = {
    "nosafesearch": None,           # search engines that can't enforce SafeSearch
    "social": 10_000,
    "doh-vpn-proxy-bypass": 10_000,  # web proxies, VPNs: filter workarounds
    "anti.piracy": 10_000,           # piracy, sideload app stores, modded APKs
    "gambling.mini": 10_000,
}
# AI companion / character role-play chat: no maintained list exists, so candidates are Tranco domains (within
# this rank cut-off) whose name uses companion / role-play wording. The patterns over-match on purpose; the AI
# review (with its own question, see REVIEW_PROMPTS) sorts companion services from everything else.
AI_COMPANION = "ai_companion"
AI_COMPANION_CUT = 500_000
# Wording that points to a companion / role-play service wherever it appears in the name
AI_COMPANION_NAME = re.compile(
    r"waifu|husbando|role-?play|"
    r"(?:(?<![fh])ai|gpt|virtual|dream|my|hi)-?(?:girl|boy)friend|(?:girl|boy)friend-?(?:ai|gpt|chat|bot)|"
    r"(?:ai|gpt|virtual|dream|my)-?companion|companion-?(?:ai|chat|bot|gpt)|"
    r"(?:(?<![fh])ai|gpt)-?(?:gf|bf|chat|char|friend|lover|crush|dating|waifu|sex|nsfw)|"
    r"(?:gf|bf|chat|char|friend|lover|crush|dating|waifu|sex|nsfw|spicy|companion)-?ai(?![a-z])|"
    r"(?:gf|bf|friend|lover|crush|waifu|companion)-?gpt|"
    r"(?:nsfw|spicy|lewd|uncensored)-?(?:chat|char|bot)|"
    r"(?:^|[.-])rp-?(?:chat|bot)|"
    r"characters?-?(?:ai|chat|bot)|(?:ai|my)-?characters?|char(?:ai|bot|chat)s?"
)
# Looser wording, only counted on the TLDs AI chat services use (matched against the name before the TLD)
AI_COMPANION_TLD = re.compile(r"\.(?:ai|chat|fm|bot)$")
AI_COMPANION_TLD_NAME = re.compile(
    r"chat|char|girl|boy|friend|companion|crush|lover|spicy|nsfw|waifu|dating|"
    r"(?:^|-)(?:ai|my)?[gb]f(?:-|$)|(?:^|-)rp(?:-|$)"
)
# Second source of candidates: HaGeZi's nsfw list holds many brand-named companion services the name patterns
# can't find. Its domains on these TLDs (within AI_COMPANION_CUT) go to the same review.
AI_COMPANION_NSFW = "nsfw"
AI_COMPANION_NSFW_TLD = re.compile(r"\.(?:ai|chat|bot)$")
# Sent to the review although the name doesn't match: hosts user-made character bots next to general assistants
AI_COMPANION_EXTRA = {"poe.com"}
# General AI assistants: never candidates of this category (subdomains included), whatever a review would say
AI_ASSISTANTS = {
    "chatgpt.com", "openai.com", "gemini.google.com", "claude.ai", "anthropic.com", "copilot.microsoft.com",
    "perplexity.ai", "meta.ai", "grok.com", "x.ai",
}
# Hand-curated categories that no maintained source covers: curated/<category>.txt, published as they stand
CURATED_DIR = ROOT / "curated"
MAX_DOMAINS = 2_000  # safety cap; Family Link list limits are unknown
GRACE_DAYS = 14  # a published domain missing from the sources stays this long before it is removed
NOT_REVIEWED = "not reviewed yet"  # pending note of a domain the AI never answered for: asked again next run
INFRA = re.compile(
    r"(^|[.-])(cdn|static|api|edge|img|images|media|assets|dns|resolver|cloudfront|akamai|fbcdn|ytimg|gstatic|doh)([.-]|\d|$)"
)
DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest"


def warn(msg: str) -> None:
    """Print a warning; on GitHub Actions it also shows on the run page."""
    print(f"::warning::{msg}" if os.environ.get("GITHUB_ACTIONS") else f"warning: {msg}", file=sys.stderr)


def fetch(url: str, tries: int = 3) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "kid-web-gaps/1.0 (+github.com/theSiegs/kid-web-gaps)"})
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as err:
            if attempt == tries:
                raise
            print(f"fetch {url} failed ({err}), retrying", file=sys.stderr)
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def parse_hagezi(text: str, name: str) -> list[str]:
    """Domains of a HaGeZi onlydomains list. Raises ValueError when the file has fewer entries than its own
    '# Number of entries' header says (a cut-off download), so a bad day never empties a category."""
    lines = [ln.strip().lower() for ln in text.splitlines()]
    doms = [ln for ln in lines if ln and not ln.startswith("#")]
    m = re.search(r"^# Number of entries:\s*(\d+)", text, re.M)
    if not m:
        raise ValueError(f"HaGeZi {name}: no '# Number of entries' header (not a list file?)")
    expected = int(m.group(1))
    if expected == 0 or len(doms) < expected * 0.99:
        raise ValueError(f"HaGeZi {name}: {len(doms)} entries, header says {expected} (truncated download?)")
    return doms


def parse_tranco(data: bytes) -> dict[str, int]:
    rank: dict[str, int] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        with z.open(z.namelist()[0]) as f:
            for row in csv.reader(io.TextIOWrapper(f, encoding="utf-8")):
                if len(row) == 2 and row[0].isdigit():
                    rank[row[1].strip().lower()] = int(row[0])
    if len(rank) < TRANCO_MIN_ROWS:
        raise ValueError(f"Tranco: {len(rank)} rows, expected about 1M (truncated download?)")
    return rank


def read_list(path: Path) -> dict[str, str]:
    """domain -> note, from a one-domain-per-line file with '#' notes."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        body, _, note = line.partition("#")
        dom = body.strip().lower()
        if dom:
            out[dom] = note.strip()
    return out


def write_list(path: Path, header: str, entries: dict[str, str]) -> None:
    lines = [header.rstrip("\n")] + [f"{d}  # {n}" if n else d for d, n in sorted(entries.items())]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def header_of(path: Path) -> str:
    if not path.exists():
        return ""
    return "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("#"))


REVIEW_INTRO = (
    "You review candidate domains for a parental-control block list pushed to a child's Google account "
    "(Family Link, enforced in Chrome). Only page navigations are filtered, so infrastructure hostnames are "
    "useless.\n"
)
# Review question per category; categories not listed here use "default"
REVIEW_PROMPTS = {
    "default": (
        "The list targets what Chrome's own 'block explicit sites' filter misses: search engines without "
        "SafeSearch, social networks, web proxies/VPNs used to bypass filters, piracy and sideload app stores, "
        "gambling.\n"
        "For each domain decide:\n"
        "- keep: a website a child could navigate to that clearly fits its category;\n"
        "- drop: not a navigable site (CDN, API, DNS resolver, ad/tracking host, enterprise or school VPN, "
        "developer tool) or a mainstream legitimate site misfiled in the category (news, sports scores, "
        "ticketing, government);\n"
        "- review: dual-use or unsure (e.g. general file hosting, educational sites).\n"
    ),
    AI_COMPANION: (
        "These domains were picked only because their name looks like an AI companion or AI role-play chat "
        "service, so many are false hits.\n"
        "For each domain decide:\n"
        "- keep: the site is an AI companion, AI girlfriend/boyfriend, or AI character / role-play chat service "
        "a child could open and use;\n"
        "- keep also: an AI 'undress' / nude image generator;\n"
        "- drop: anything else, e.g. a plain porn site or cam site (Chrome's explicit filter covers those), "
        "a general AI assistant (ChatGPT, Gemini, Claude, Copilot, Perplexity and "
        "their clones), an AI developer tool or customer-support chatbot builder, a chat or dating site with "
        "real people, a role-play game server or forum, an image tool, or a business that just has 'ai', "
        "'chat' or 'character' in its name;\n"
        "- review: unsure what the site is, or it mixes user-made character bots with a general assistant.\n"
    ),
}


def gemini_review(items: list[dict]) -> dict[str, dict]:
    """Ask Gemini to classify new candidates. Returns domain -> {decision, reason}; {} without a key."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not items:
        return {}
    # One question per category group (REVIEW_PROMPTS), up to 100 domains per request
    groups: dict[str, list[dict]] = {}
    for i in items:
        groups.setdefault(i["category"] if i["category"] in REVIEW_PROMPTS else "default", []).append(i)
    batches = [(g, its[s:s + 100]) for g, its in groups.items() for s in range(0, len(its), 100)]
    results: dict[str, dict] = {}
    for group, batch in batches:
        prompt = (
            REVIEW_INTRO + REVIEW_PROMPTS[group]
            + "Give a short reason (max 12 words) for every decision.\n\n"
            + "\n".join(f"{i['domain']}\t{i['category']}\trank {i['rank'] or 'n/a'}" for i in batch)
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "domain": {"type": "STRING"},
                            "decision": {"type": "STRING", "enum": ["keep", "drop", "review"]},
                            "reason": {"type": "STRING"},
                        },
                        "required": ["domain", "decision", "reason"],
                    },
                },
            },
        }
        req = urllib.request.Request(
            GEMINI_URL.format(GEMINI_MODEL),
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        for attempt in range(1, 4):
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = json.load(r)
                results.update(parse_review(data["candidates"][0]["content"]["parts"][0]["text"]))
                break
            except Exception as err:
                if attempt < 3:
                    time.sleep(20 * attempt)  # mostly 503 "model overloaded": try again shortly
                else:  # the batch waits in pending.txt and is asked again next run
                    warn(f"AI review failed for a batch of {len(batch)} ({group}): {err}")
    return results


def parse_review(text: str) -> dict[str, dict]:
    """The model's JSON answer -> domain -> {decision, reason}; rows without a valid decision are skipped."""
    results: dict[str, dict] = {}
    for row in json.loads(text):
        if not isinstance(row, dict):
            continue
        dom = str(row.get("domain", "")).strip().lower()
        if row.get("decision") in ("keep", "drop", "review") and dom:
            results[dom] = {"decision": row["decision"], "reason": str(row.get("reason", ""))[:120]}
    return results


def is_assistant(dom: str) -> bool:
    """dom is (a subdomain of) a general AI assistant in AI_ASSISTANTS."""
    parts = dom.split(".")
    return any(".".join(parts[i:]) in AI_ASSISTANTS for i in range(len(parts) - 1))


def ai_companion_candidates(rank: dict[str, int], nsfw: list[str] = ()) -> dict[str, int | None]:
    """Tranco domains within AI_COMPANION_CUT whose name looks like an AI companion / role-play chat site, plus
    the HaGeZi nsfw domains on AI_COMPANION_NSFW_TLD within the same cut."""
    out: dict[str, int | None] = {}
    for dom in nsfw:
        r = rank.get(dom)
        if r is not None and r <= AI_COMPANION_CUT and AI_COMPANION_NSFW_TLD.search(dom):
            out[dom] = r
    for dom, r in rank.items():
        if r > AI_COMPANION_CUT:
            continue
        tld = AI_COMPANION_TLD.search(dom)
        if AI_COMPANION_NAME.search(dom) or (tld and AI_COMPANION_TLD_NAME.search(dom[:tld.start()])):
            out[dom] = r
    for dom in AI_COMPANION_EXTRA:
        out.setdefault(dom, rank.get(dom))
    return {d: r for d, r in out.items() if DOMAIN.match(d) and not INFRA.search(d) and not is_assistant(d)}


def read_overrides(path: Path) -> dict[str, str]:
    """read_list, skipping (with a warning) lines that aren't a bare domain such as a URL or a typo."""
    out = {}
    for dom, note in read_list(path).items():
        if DOMAIN.match(dom):
            out[dom] = note
        else:
            warn(f"{path.name}: '{dom}' is not a domain name (write it like example.com); ignored")
    return out


def read_curated(folder: Path) -> dict[str, dict]:
    """domain -> {category, reason} from curated/<category>.txt; a domain in two files keeps the first."""
    out: dict[str, dict] = {}
    for path in sorted(folder.glob("*.txt")) if folder.exists() else []:
        for dom, note in read_overrides(path).items():
            out.setdefault(dom, {"category": path.stem, "reason": note})
    return out


def decide(
    candidates: dict[str, dict], previous: set[str], prev_meta: dict[str, dict], pending: dict[str, str],
    always: dict[str, str], never: dict[str, str], review: dict[str, dict], missing: dict[str, str],
    rank: dict[str, int], today: dt.date, curated: dict[str, dict] | None = None,
) -> tuple[dict[str, dict], dict[str, str], dict[str, str], dict[str, str]]:
    """The publish decision. Returns (published, pending, never, missing) without touching the inputs.
    always (always-block.txt) and curated (curated/*.txt) are human decisions: published as they stand."""
    pending, never = dict(pending), dict(never)
    human = {d: {"category": c["category"], "reason": c["reason"]} for d, c in (curated or {}).items()}
    human.update({d: {"category": "always-block", "reason": n} for d, n in always.items()})
    published: dict[str, dict] = {}
    for dom, meta in candidates.items():
        # A domain a human already decided on (always-block) is published below, never sent back for review
        if dom in human or (dom in pending and not pending[dom].endswith(NOT_REVIEWED)):
            continue
        if dom in previous:
            published[dom] = {**meta, "reason": prev_meta.get(dom, {}).get("reason", "")}
            continue
        pending.pop(dom, None)
        verdict = review.get(dom)
        if verdict is None:
            pending[dom] = f"new in {meta['category']}, {NOT_REVIEWED}"
        elif verdict["decision"] == "keep":
            published[dom] = {**meta, "reason": f"AI: {verdict['reason']}"}
        elif verdict["decision"] == "drop":
            never[dom] = f"AI: {verdict['reason']}"
        else:
            pending[dom] = f"AI unsure: {verdict['reason']}"
    # Published last time but gone from the sources: keep it GRACE_DAYS, so a source outage or a domain
    # hovering at a rank cut-off doesn't flip blocking on and off. A human decision (never-block, or taking a
    # line out of always-block or a curated list) still applies at once.
    new_missing: dict[str, str] = {}
    for dom in sorted(previous - set(candidates)):
        meta = prev_meta.get(dom, {})
        if dom in never or dom in human or meta.get("category") not in (*CATEGORIES, AI_COMPANION):
            continue
        since = missing.get(dom, today.isoformat())
        if (today - dt.date.fromisoformat(since)).days < GRACE_DAYS:
            new_missing[dom] = since
            published[dom] = {**meta, "rank": rank.get(dom)}
    for dom, meta in human.items():
        published[dom] = {**meta, "rank": rank.get(dom)}
    # A pending domain that no longer appears in any source is dropped from pending
    # ... and so is one a human has since moved to always-block or never-block
    pending = {d: n for d, n in pending.items() if d in candidates and d not in human and d not in never}

    if len(published) > MAX_DOMAINS:
        warn(f"{len(published)} domains exceed MAX_DOMAINS={MAX_DOMAINS}; the lowest-ranked are left out")
        keep = sorted(published, key=lambda d: (d not in human, published[d]["rank"] or 10**9))
        published = {d: published[d] for d in keep[:MAX_DOMAINS]}
    return published, pending, never, new_missing


def main() -> int:
    never = read_list(ROOT / "overrides" / "never-block.txt")
    always = read_overrides(ROOT / "overrides" / "always-block.txt")
    curated = read_curated(CURATED_DIR)
    pending = read_list(ROOT / "overrides" / "pending.txt")
    previous = read_list(ROOT / "gaps.txt")
    prev_meta = json.loads((ROOT / "gaps.json").read_text(encoding="utf-8")) if (ROOT / "gaps.json").exists() else {}
    missing_path = ROOT / "state" / "missing-since.json"
    missing = json.loads(missing_path.read_text(encoding="utf-8")) if missing_path.exists() else {}

    # Any failed or cut-off download stops the build here, before anything is written: yesterday's list stays
    rank = parse_tranco(fetch(TRANCO))
    sources = {cat: parse_hagezi(fetch(HAGEZI.format(cat)).decode("utf-8", "replace"), cat)
               for cat in [*CATEGORIES, AI_COMPANION_NSFW]}

    candidates: dict[str, dict] = {}
    for cat, cut in CATEGORIES.items():
        for dom in sources[cat]:
            if not DOMAIN.match(dom):
                continue
            r = rank.get(dom)
            if cut is not None and (r is None or r > cut):
                continue
            if INFRA.search(dom) or dom in never:
                continue
            candidates.setdefault(dom, {"category": cat, "rank": r})
    for dom, r in ai_companion_candidates(rank, sources[AI_COMPANION_NSFW]).items():
        if dom not in never:
            candidates.setdefault(dom, {"category": AI_COMPANION, "rank": r})

    # New = not published last time and not waiting for a human (a domain the AI never answered for is asked again)
    new = [
        {"domain": d, **m} for d, m in sorted(candidates.items())
        if d not in previous and d not in always and d not in curated and not (d in pending and not pending[d].endswith(NOT_REVIEWED))
    ]
    review = gemini_review(new)
    today = dt.date.today()
    published, pending, never, missing = decide(
        candidates, set(previous), prev_meta, pending, always, never, review, missing, rank, today, curated)

    added = sorted(set(published) - set(previous))
    removed = sorted(set(previous) - set(published))
    head = (
        f"# kid-web-gaps {today.isoformat()}: {len(published)} domains Chrome's explicit-site filter doesn't cover.\n"
        "# Built from HaGeZi DNS blocklists (GPL-3.0, github.com/hagezi/dns-blocklists) ranked with the Tranco list\n"
        "# (tranco-list.eu), plus reviewed AI companion / role-play chat sites found in the Tranco list and\n"
        "# hand-curated search engines, dating, anonymous Q&A and stranger-chat sites.\n"
        "# License: GPL-3.0. Source and overrides: github.com/theSiegs/kid-web-gaps"
    )
    (ROOT / "gaps.txt").write_text(head + "\n" + "\n".join(sorted(published)) + "\n", encoding="utf-8", newline="\n")
    (ROOT / "gaps.json").write_text(json.dumps(dict(sorted(published.items())), indent=1) + "\n", encoding="utf-8", newline="\n")
    write_list(ROOT / "overrides" / "never-block.txt", header_of(ROOT / "overrides" / "never-block.txt"), never)
    write_list(ROOT / "overrides" / "pending.txt", header_of(ROOT / "overrides" / "pending.txt"), pending)
    missing_path.parent.mkdir(exist_ok=True)
    missing_path.write_text(json.dumps(missing, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")

    summary = (
        f"{len(published)} published (+{len(added)} / -{len(removed)}), {len(pending)} pending review, "
        f"{len(missing)} kept while missing from the sources, {len(new)} new candidates, AI reviewed {len(review)}"
    )
    print(summary)
    if out := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"### kid-web-gaps\n{summary}\n\nAdded: {', '.join(added[:50]) or '-'}\n\nRemoved: {', '.join(removed[:50]) or '-'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
