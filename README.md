# kid-web-gaps

A daily-updated list of websites a child can reach that **Chrome's own "Try to block explicit sites" filter
doesn't cover**, sized for per-child browser block lists such as Google Family Link.

Chrome's filter (SafeSites) targets sexually explicit content, and Chrome forces SafeSearch on Google only. This
list covers the gaps instead:

| Category | Source list | Selection |
|---|---|---|
| Search engines that can't enforce SafeSearch (unfiltered image search) | HaGeZi `nosafesearch` | all |
| Social networks | HaGeZi `social` | Tranco top 10k |
| Filter workarounds: web proxies, VPNs | HaGeZi `doh-vpn-proxy-bypass` | Tranco top 10k |
| Piracy, sideload app stores, modded APKs | HaGeZi `anti.piracy` | Tranco top 10k |
| Gambling | HaGeZi `gambling.mini` | Tranco top 10k |
| AI companion / character role-play chat, AI "undress" image tools (`ai_companion`) | Tranco domains whose name matches companion / role-play wording, plus HaGeZi `nsfw` domains on `.ai` / `.chat` / `.bot` | Tranco top 500k, each one AI-reviewed |
| Mainstream search engines other than Google (`search-engines`) | hand-curated: `curated/search-engines.txt` | all |
| Dating and hook-up sites (`dating`) | hand-curated: `curated/dating.txt` | all |
| Anonymous Q&A / anonymous messages (`anon-qa`) | hand-curated: `curated/anon-qa.txt` | all |
| Stranger chat: random video / text chat, open chat rooms (`stranger-chat`) | hand-curated: `curated/stranger-chat.txt` | all |
| Hand-picked gaps the sources miss (`always-block`) | `overrides/always-block.txt` | all |

No maintained AI-companion block list exists, so that category is discovered two ways: by name (Tranco domains
containing words such as *waifu*, *roleplay*, *ai girlfriend*, *companion*, *character ai*, or *chat* / *crush* /
*spicy* on an `.ai` / `.chat` / `.fm` / `.bot` domain), and from HaGeZi's adult-content (`nsfw`) list, which carries
many brand-named companion services, limited to `.ai` / `.chat` / `.bot` domains. Both over-match on purpose (about
two hundred names) and the review below sorts companion services from false hits; plain porn sites are left to
Chrome's own filter. General AI assistants (ChatGPT, Gemini, Claude, Copilot,
Perplexity, Meta AI, Grok) are excluded outright; well-known companion sites the patterns miss are in the AI section
of `overrides/always-block.txt`.

No maintained list covers mainstream search engines, dating, anonymous Q&A or stranger chat, so those four come
from short hand-curated lists in `curated/` (one file per category, the file name is the category in `gaps.json`).
Chrome forces SafeSearch on Google only, so Bing, DuckDuckGo, Yahoo search, Yandex, Brave Search, Ecosia and the
like are blocked: a child can switch their SafeSearch off. Where a company runs other services on the same domain
only the search host is listed (`search.yahoo.com`, `search.aol.com`, `search.brave.com`); Yandex serves search
from the root of its domains, so `yandex.com` / `yandex.ru` are listed whole. The curated lists hold the well-known
names, not every small clone; send additions as a pull request.

Still not covered: messaging and streaming sites that HaGeZi's `social` list leaves out (Telegram web, Twitch,
Kick, Wattpad...). Add the ones you want to your own block list or to `always-block.txt` in a fork.

Popularity cut-offs keep the list to the few hundred domains people actually visit; the full category lists
(tens of thousands of domains) belong in DNS filtering, not in a browser block list.

## Use it

- **Plain list:** `https://raw.githubusercontent.com/theSiegs/kid-web-gaps/main/gaps.txt` (one domain per line,
  `#` comments). `gaps.json` has the category, Tranco rank and the reason for each domain.
- Each domain is meant to cover its subdomains: add it as a domain entry (`*.example.com`), not as a single page.
- The list stays well below its safety cap of 2,000 domains; Google doesn't publish a size limit for Family Link's
  blocked-sites list.
- Home Assistant users: the Google Family Link integration ([HAFamilyLink](https://github.com/noiwid/HAFamilyLink))
  is getting website-list support; a sync service can keep a child's blocked sites in step with this file.

## How it's built (daily, GitHub Actions)

1. Download the HaGeZi category lists (the five above plus `nsfw`) and the Tranco top-1M ranking.
2. Keep all of `nosafesearch` and the top-10k slice of the others; add the AI companion name matches from the
   Tranco top 500k (minus the general AI assistants).
3. Drop non-navigable infrastructure (a name check for DNS resolvers, CDNs, API hosts) and everything in
   `overrides/never-block.txt`; add everything in `overrides/always-block.txt` and `curated/*.txt` (human
   decisions: published as they stand, no AI review, and a removed line is unblocked at the next build).
   A published domain that falls out of the sources (dropped upstream, or slipped below a rank cut-off) stays for
   14 days before it is removed (`state/missing-since.json`), so the list doesn't flap.
   A failed or cut-off download (fewer entries than a HaGeZi file's own header, a short Tranco file) stops the run;
   yesterday's list stays.
4. Domains that are **new** since the last build are reviewed by an AI model (Google Gemini, free tier) when the
   repository has a `GEMINI_API_KEY` secret: *keep* is published, *drop* is recorded in `never-block.txt` with the
   reason, *unsure* goes to `overrides/pending.txt`. Without a key, or when the model doesn't answer, new domains
   wait in `pending.txt` and are asked again on the next run. **Nothing new from the sources is published
   unreviewed**; the review sees only the domain name, category and rank, so it is a judgement call, and its
   *drop* decisions stay until a human removes them from `never-block.txt`. AI companion candidates get their own question: is this an AI companion, AI
   girlfriend/boyfriend or AI character / role-play chat service a child could use, or something else (a general
   assistant, a developer tool, a business that just has "ai" or "character" in its name)?
5. Commit `gaps.txt` / `gaps.json`; an open issue "Domains waiting for review" lists `pending.txt`.

### Deciding pending domains

Move each line of `overrides/pending.txt` to `always-block.txt` (block it) or `never-block.txt` (don't). The next
run (it also runs on every push to `overrides/` or `curated/`) applies it. Override lines must be bare domains (`example.com`);
anything else is skipped with a warning on the run page.

### Optional AI review setup

1. Create a Gemini API key at [aistudio.google.com](https://aistudio.google.com/apikey) (free tier).
2. Repository **Settings > Secrets and variables > Actions > New repository secret**: `GEMINI_API_KEY`.
3. Optional variable `GEMINI_MODEL` (default `gemini-flash-lite-latest`).

Only public domain names are sent to the model.

## Run locally

```
python scripts/build.py
python -m unittest discover -s tests
```

Standard library only (Python 3.10+). Set `GEMINI_API_KEY` to include the AI review.

## Licence and attribution

GPL-3.0 (see `LICENSE`), because the list is derived from the
[HaGeZi DNS blocklists](https://github.com/hagezi/dns-blocklists) (GPL-3.0). Popularity data:
[Tranco](https://tranco-list.eu), "Tranco: A Research-Oriented Top Sites Ranking Hardened Against Manipulation"
(Le Pochat et al., NDSS 2019).
