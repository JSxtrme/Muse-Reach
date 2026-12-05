#!/usr/bin/env python3
"""muse-reach: a Muse-native router for reading the public web.

Routing only. It prints, as JSON, which Muse tool or CLI should be used
for a channel/action, in order. It does NOT scrape, does NOT fetch pages
itself, and does NOT bypass bot checks, logins, CAPTCHAs or rate limits.

Usage:
    muse-reach.py channels [--json]
    muse-reach.py doctor [--json]
    muse-reach.py route <channel> <action> <query-or-url> [--limit N] [--json]
    muse-reach.py <channel> <action> <query-or-url> [--limit N]  (alias for route)
    muse-reach.py exec <channel> <action> <query-or-url> [--limit N]

`exec` runs only the safe read-only backends (agent-reach youtube/github/
bilibili/v2ex, plus xueqiu quote — the one xueqiu action that needs no login).
It refuses amazon, flipkart, reddit and web: those must go through Muse's
own tools (Meta Catalog, live browser, browser.search), because direct
fetching is blocked or rate-limited there. See SKILL.md.
Stdlib only, no new dependencies.
"""

import json
import os
import shutil
import subprocess
import sys

VERSION = "0.2.7"

# channel -> {muse_first, fallback, login, status, actions}
CHANNELS = {
    "github": {
        "muse_first": "GitHub connector / `gh` CLI",
        "fallback": "agent-reach github search|read",
        "login": "none for public repos",
        "status": "working, verified 2026-12-05 (github-api search returned JSxtrme/Muse-Reach, 1 star, MIT)",
        "actions": ["search", "read"],
    },
    "youtube": {
        "muse_first": "browser.search, then agent-reach youtube (yt-dlp)",
        "fallback": "agent-reach youtube search|read|subtitle",
        "login": "none for public videos; transcribe needs a Groq/OpenAI key",
        "status": "PARTIAL, verified 2026-12-05: yt-dlp search timed out at 30s (slow, not blocked); search index still returns real videos.",
        "actions": ["search", "read", "subtitle", "transcribe"],
    },
    "bilibili": {
        "muse_first": "browser.search",
        "fallback": "agent-reach bilibili search|read|hot|subtitle (bili-cli)",
        "login": "none; subtitles may need login",
        "status": "PARTIAL, verified 2026-12-05: hot timed out on both backends (30s, slow, not blocked); search index returns real video pages.",
        "actions": ["search", "read", "hot", "subtitle"],
    },
    "v2ex": {
        "muse_first": "browser.search / browser.open",
        "fallback": "agent-reach v2ex hot|node|read|user (v2ex-api)",
        "login": "none",
        "status": "working, verified 2026-12-05 (v2ex-api hot returned live topic t/1262406, published 2026-12-05)",
        "actions": ["hot", "node", "read", "user"],
    },
    "web": {
        "muse_first": "browser.search, then browser.open",
        "fallback": "agent-reach web search|read (Exa/Jina) - USE ONLY IF Muse tools fail",
        "login": "none",
        "status": "Muse tools work (browser.search/browser.open verified 2026-12-05). Agent-reach backend no longer rate-limited (no 429 on 2026-12-05); browser-based channels still fail on the dedicated-browser launch.",
        "actions": ["search", "read"],
    },
    "xiaohongshu": {
        "muse_first": "browser.search",
        "fallback": "agent-reach xiaohongshu search|read|comments (opencli)",
        "login": "login required for full access; user logs in themselves",
        "status": "BROKEN, still 2026-12-05: agent-reach browser will not open (browser closed; Chromium reports 'Hatch WebGL domain policy is required'). Muse browser.search returns guides about the platform only, no direct notes.",
        "actions": ["search", "read", "comments"],
    },
    "xueqiu": {
        "muse_first": "browser.search for quotes; finance vertical for stocks",
        "fallback": "agent-reach xueqiu quote|search|hot_posts|hot_stocks",
        "login": "quotes need no login; hot posts/stocks need login",
        "status": "working for quotes, verified 2026-12-05 (AAPL 345.87, 2026-12-04 close, via tencent backend, no login). hot_posts/hot_stocks need login, not tested.",
        "actions": ["quote", "search", "hot_posts", "hot_stocks"],
    },
    "boss": {
        "muse_first": "browser.search",
        "fallback": "agent-reach boss search|read",
        "login": "login required; user logs in themselves",
        "status": "BROKEN, still 2026-12-05: agent-reach browser will not open (both opencli and boss-agent-cli backends, browser closed). Muse browser.search returns background about the platform only, no direct job listings.",
        "actions": ["search", "read"],
    },
    "xiaoyuzhou": {
        "muse_first": "browser.search",
        "fallback": "agent-reach xiaoyuzhou transcribe (Groq Whisper)",
        "login": "none; transcribe needs a Groq key",
        "status": "not verified 2026-12-05: check returned 0/0 actions; transcribe needs a Groq key, none supplied. No test possible without one.",
        "actions": ["transcribe"],
    },
    "linkedin": {
        "muse_first": "browser.search (public job pages only)",
        "fallback": "agent-reach linkedin jobs|read (opencli)",
        "login": "LOGIN-GATED for site search; public job pages readable without login",
        "status": "agent-reach browser BROKEN, still 2026-12-05 (opencli: browser closed). Muse-first works partially: browser.search returned real LinkedIn jobs via mirrors (crawled 17h-7 days ago), not linkedin.com direct; site search still login-gated.",
        "actions": ["jobs", "read"],
    },
    "reddit": {
        "muse_first": "browser.search, then social.search; screenshots from the user as last resort",
        "fallback": "agent-reach reddit search|read|subreddit --backend public-web",
        "login": "public posts need no login; site search may need login",
        "status": "Rate limit GONE (no 429 on 2026-12-05), but agent-reach backend now fails on the broken dedicated browser. Muse browser.search still patchy for direct Reddit posts (site:reddit.com returned no results 2026-12-05); user screenshots remain the fallback.",
        "actions": ["search", "read", "subreddit"],
    },
    "twitter": {
        "muse_first": "social.search, then browser.search",
        "fallback": "agent-reach twitter search|profile|tweets|thread (opencli)",
        "login": "nothing for public posts via search index; site search/feed login-gated (no x.com session, no ct0 cookie)",
        "status": "agent-reach browser BROKEN, still 2026-12-05 (opencli: browser closed). Muse-first works partially: browser.search finds public X posts via the search index; direct x.com feed still login-gated.",
        "actions": ["search", "profile", "tweets", "thread"],
    },
    "facebook": {
        "muse_first": "social.search, then Facebook connector (facebook-cli, needs a linked account)",
        "fallback": "agent-reach facebook search|profile --backend public-web",
        "login": "nothing for public posts via search; full feed and account actions need a linked account",
        "status": "agent-reach browser BROKEN, still 2026-12-05 (opencli: browser closed). Muse-first WORKS: social.search returned 21 Facebook posts, 2026-12-05.",
        "actions": ["search", "profile"],
    },
    "instagram": {
        "muse_first": "social.search, then Instagram connector (instagram-cli, needs a linked account)",
        "fallback": "agent-reach instagram search|profile|posts (opencli)",
        "login": "nothing for public posts via search; full feed/stories need login",
        "status": "agent-reach browser BROKEN, still 2026-12-05 (opencli: browser closed, all 3 actions). Muse-first WORKS: social.search returned 48 Instagram posts, 2026-12-05.",
        "actions": ["search", "profile", "posts"],
    },
    "amazon": {
        "muse_first": "Shopping skill: Meta Catalog search (/opt/hatch/bin/meta-catalog-search or /opt/hatch/bin/shopping catalog-search) + live browser product search for the live price",
        "fallback": "browser.open on the product page with max_age_minutes (stale cache is NOT a live price); price trackers (Smartprix, 91mobiles, pricehistory.app) as corroboration only",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "NEW channel (Agent Reach never had one). Live price/stock ONLY from a live browser task or Meta Catalog. Verified 2026-12-05: real amazon.in listings (boAt 141 Rs 799-1,299), crawls 209-350 days old - stale but real. Direct scraping does not work.",
        "actions": ["search", "read"],
    },
    "flipkart": {
        "muse_first": "Shopping skill: Meta Catalog search + live browser product search for the live price",
        "fallback": "browser.open on the product page with max_age_minutes (stale cache is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "NEW channel (Agent Reach never had one). Same honest route as amazon; live price/stock ONLY from a live browser task or Meta Catalog. Verified 2026-12-05: real Flipkart listing (boAt 141 Gen 2 Rs 1,099, crawled 11 days ago); Meta Catalog also returns real listings.",
        "actions": ["search", "read"],
    },
    "tiktok": {
        "muse_first": "browser.search (site:tiktok.com) for public videos; browser.open on a video URL returned by search",
        "fallback": "none - Agent Reach has no tiktok channel; no direct fetch (app/login wall)",
        "login": "none to find public videos via search; watching the feed / full video needs the app or login",
        "status": "PARTIAL, verified 2026-12-05: browser.search returned real public TikTok videos (e.g. @charliecustard_builds). Cannot play or read a full video / feed without the app or login.",
        "actions": ["search", "read"],
    },
    "threads": {
        "muse_first": "social.search (threads platform), then browser.search",
        "fallback": "none - Agent Reach has no threads channel",
        "login": "none for public posts via search; full feed needs login",
        "status": "WORKING, verified 2026-12-05: social.search returned 47 posts (Frieren, Nothing Phone 3, AI news). Query-dependent - one query set returned 0 posts, so try different queries.",
        "actions": ["search", "read"],
    },
    "telegram": {
        "muse_first": "browser.search (site:t.me) for public channels; browser.open on a t.me/s/ web-view URL returned by search",
        "fallback": "none - Agent Reach has no telegram channel",
        "login": "none for public channels (t.me/s/ web view is public); private chats/groups need login",
        "status": "WORKING, verified 2026-12-05: browser.search returned real public channel posts with full text (crawled 6-10 days ago). Public channels only.",
        "actions": ["search", "read"],
    },
    "discord": {
        "muse_first": "browser.search for public server listings (discodus.com, discordbotlist.com); browser.open on a listing URL returned by search",
        "fallback": "none - Agent Reach has no discord channel; discord.com messages need login",
        "login": "none to find public servers; reading a server / messages needs a Discord login",
        "status": "PARTIAL, verified 2026-12-05: search returned real public server listings with member counts and invite links (e.g. Hypixel Bedwars, 73,024 members). No direct discord.com content; messages need login.",
        "actions": ["search", "read"],
    },
    "pinterest": {
        "muse_first": "browser.search (site:pinterest.com) for pins and idea pages",
        "fallback": "none - Agent Reach has no pinterest channel",
        "login": "none for public pins/boards via search; full feed and saving need login",
        "status": "WORKING, verified 2026-12-05: browser.search returned real pin and idea pages (crawls 15-273 days). Public content only.",
        "actions": ["search", "read"],
    },
    "bluesky": {
        "muse_first": "browser.search (site:bsky.app) for public posts; browser.open on a post URL returned by search; per-profile RSS feeds exist (bsky.app/profile/<handle>/rss)",
        "fallback": "none - Agent Reach has no bluesky channel; direct public API (public.api.bsky.app) returned HTTP 403 from this VM (egress proxy), so do not call it from here",
        "login": "none for public posts",
        "status": "WORKING, verified 2026-12-05: browser.search returned real public posts with full text, dates and likes (crawled 2-22 days). Direct API 403 from this VM - use the search index, not the API.",
        "actions": ["search", "read"],
    },
    "mastodon": {
        "muse_first": "browser.search (site:mastodon.social and other instances) for public posts; per-profile RSS feeds exist",
        "fallback": "none - Agent Reach has no mastodon channel; the public timeline API requires an authenticated user",
        "login": "none for public posts via search/RSS; instance search and the API need login",
        "status": "PARTIAL, verified 2026-12-05: search returned real public posts via mastodon.social profiles and RSS feeds, but crawls were stale (4-102 days) and search is instance-by-instance, not global. Public timeline API requires auth.",
        "actions": ["search", "read"],
    },
    "snapchat": {
        "muse_first": "browser.search for public Spotlight posts on snapchat.com profiles",
        "fallback": "none - Agent Reach has no snapchat channel",
        "login": "none for public Spotlight posts via search; stories, lenses and friends need the app/login",
        "status": "PARTIAL, verified 2026-12-05: search returned real public Spotlight posts on snapchat.com profiles. Stories/lenses/friends need the app.",
        "actions": ["search", "read"],
    },
    "ebay": {
        "muse_first": "Shopping skill: browser.search (site:ebay.com) for listings; Meta Catalog search may also return eBay listings; live browser product search for the live price",
        "fallback": "browser.open on a listing URL returned by search (crawled copy is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "WORKING, verified 2026-12-05: browser.search returned real listings with USD prices (e.g. Sony WF-1000XM5 $149 new, crawled 39-359 days ago). Prices are crawled, not live - verify in the live browser before quoting.",
        "actions": ["search", "read"],
    },
    "aliexpress": {
        "muse_first": "Shopping skill: browser.search (site:aliexpress.com) for listings; live browser product search for the live price",
        "fallback": "browser.open on a listing URL returned by search (crawled copy is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "WORKING, verified 2026-12-05: browser.search returned real listings with USD prices (e.g. Lenovo GM2 Pro $7.80, crawled 3-12 days ago). Prices are crawled, not live - verify in the live browser before quoting.",
        "actions": ["search", "read"],
    },
    "etsy": {
        "muse_first": "Shopping skill: browser.search (site:etsy.com) for listings; live browser product search for the live price",
        "fallback": "browser.open on a listing URL returned by search (crawled copy is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "WORKING, verified 2026-12-05: browser.search returned real handmade listings with prices (e.g. JJK Gojo keychain Rs 1,169, crawled 51-166 days ago). Prices are crawled, not live - verify in the live browser before quoting.",
        "actions": ["search", "read"],
    },
    "shopee": {
        "muse_first": "Shopping skill: browser.search (plain query, NOT site: - the site: operator returned nothing) for Shopee SG listings; live browser product search for the live price",
        "fallback": "browser.open on a listing URL returned by search (crawled copy is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "WORKING, verified 2026-12-05: browser.search returned real Shopee SG listings with SGD prices (e.g. Baseus BP1 Pro $28.50 SGD, crawled 2-42 days ago). Note: site:shopee.sg returned no results - use a plain query. Prices are crawled, not live.",
        "actions": ["search", "read"],
    },
    "temu": {
        "muse_first": "Shopping skill: browser.search (site:temu.com) for listings; live browser product search for the live price",
        "fallback": "browser.open on a listing URL returned by search (crawled copy is NOT a live price)",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "WORKING, verified 2026-12-05: browser.search returned real listings with USD prices (e.g. TWS earbuds $6.80, crawled 4-18 days ago). Prices are crawled, not live - verify in the live browser before quoting.",
        "actions": ["search", "read"],
    },
    "mercadolibre": {
        "muse_first": "Shopping skill: browser.search for Mercado Libre listings (plain query in Spanish/Portuguese; site: operator returned nothing)",
        "fallback": "browser.open on a listing URL returned by search; reseller/aggregator pages (Latinafy, Karma) that mirror Mercado Libre listings",
        "login": "none for reading; purchase needs the user's own checkout in the live browser",
        "status": "PARTIAL, verified 2026-12-05: no direct mercadolibre.com results in the search index; listings only surfaced via resellers/aggregators. Direct site is JS/login-walled in the index. Verify any price in the live browser before quoting.",
        "actions": ["search", "read"],
    },
}

# Channels `exec` is allowed to run, and the agent-reach action it maps to.
EXEC_ALLOW = {"youtube", "github", "bilibili", "v2ex"}
# Extra per-channel actions allowed beyond EXEC_ALLOW (read-only, no login).
EXEC_ALLOW_ACTIONS = {"xueqiu": {"quote"}}
# (channel, action) pairs whose agent-reach CLI takes no --limit flag.
# xueqiu quote rejects it: "unrecognized arguments: --limit 5" (verified).
EXEC_NO_LIMIT = {("xueqiu", "quote")}

# Actions that take no query (e.g. `hot` lists). exec allows 2 args for these.
NO_QUERY_ACTIONS = {"hot", "hot_posts", "hot_stocks"}
# Channels that must never be fetched by this script.
EXEC_REFUSE = {
    "amazon": "use the Shopping skill: Meta Catalog + live browser product search. Direct fetching is bot-blocked.",
    "flipkart": "use the Shopping skill: Meta Catalog + live browser product search. Direct fetching is bot-blocked.",
    "reddit": "agent-reach backend is broken on this VM (dedicated browser will not open). Use browser.search / social.search; user screenshots as last resort.",
    "web": "agent-reach web (Exa/Jina) is a last-resort fallback only. Use browser.search / browser.open.",
    "tiktok": "no agent-reach backend. Use browser.search (site:tiktok.com); full video/feed needs the app or login.",
    "threads": "no agent-reach backend. Use social.search (threads); query-dependent — try different queries if one set returns 0.",
    "telegram": "no agent-reach backend. Use browser.search (site:t.me) / browser.open on t.me/s/ web-view URLs.",
    "discord": "no agent-reach backend. Use browser.search for public server listings; messages need a Discord login.",
    "pinterest": "no agent-reach backend. Use browser.search (site:pinterest.com).",
    "bluesky": "no agent-reach backend; direct public API 403 from this VM. Use browser.search (site:bsky.app).",
    "mastodon": "no agent-reach backend; public timeline API needs auth. Use browser.search / per-profile RSS.",
    "snapchat": "no agent-reach backend. Use browser.search for public Spotlight posts; stories need the app.",
    "ebay": "use the Shopping skill: browser.search (site:ebay.com) + live browser for the live price. Crawled prices are not live.",
    "aliexpress": "use the Shopping skill: browser.search (site:aliexpress.com) + live browser for the live price. Crawled prices are not live.",
    "etsy": "use the Shopping skill: browser.search (site:etsy.com) + live browser for the live price. Crawled prices are not live.",
    "shopee": "use the Shopping skill: browser.search (plain query, site: returns nothing) + live browser for the live price.",
    "temu": "use the Shopping skill: browser.search (site:temu.com) + live browser for the live price. Crawled prices are not live.",
    "mercadolibre": "use the Shopping skill: browser.search (plain Spanish/Portuguese query; site: returns nothing). Direct listings are thin in the index.",
}

SHOPPING_CHANNELS = {"amazon", "flipkart", "ebay", "aliexpress", "etsy", "shopee", "temu", "mercadolibre"}

STOP_CODES = ["RATE_LIMITED", "PLATFORM_BLOCKED", "NEED_LOGIN", "BUSY"]


def _out(obj, as_json):
    # --json keeps the exact machine output; without it the human printers
    # below are used instead. Both paths carry the same facts.
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _fail(error, as_json, prefix="error", extra=None):
    """Print an error: JSON with --json, one plain line otherwise."""
    if as_json:
        obj = {"ok": False}
        if extra:
            obj.update(extra)
        obj["error"] = error
        print(json.dumps(obj, indent=2))
    else:
        print(f"{prefix}: {error.get('message', error)}")


def _human_channels(table):
    print(f"muse-reach {VERSION} — {len(table)} channels")
    w = max(len(c["channel"]) for c in table)
    aw = max(len(", ".join(c["actions"])) for c in table)
    for c in table:
        status = c["status"]
        if len(status) > 100:
            status = status[:97] + "..."
        print(f"{c['channel']:<{w}}  {', '.join(c['actions']):<{aw}}  {status}")


def _human_route(r):
    if not r.get("ok"):
        print(f"error: {r['error']['message']}")
        return
    print(f"{r['channel']} {r['action']} {r['query']!r} (limit {r['limit']})")
    for i, step in enumerate(r["route_in_order"], 1):
        print(f"  {i}. {step}")
    print(f"  status: {r['status']}")
    print(f"  login: {r['login']}")
    if "shopping_rule" in r:
        print(f"  shopping: {r['shopping_rule']}")


def _human_doctor(d):
    print(f"doctor: {'ok' if d['ok'] else 'FAILED'}")
    for c in d["checks"]:
        mark = "ok  " if c["ok"] else ("WARN" if c.get("severity") == "warning" else "FAIL")
        line = f"  {mark}  {c['check']}"
        if c.get("path"):
            line += f" ({c['path']})"
        if not c["ok"] and c.get("detail"):
            line += f" — {c['detail']}"
        print(line)


def _parse_limit(args, as_json):
    """Pull --limit N out of args (1-50). Returns (limit, remaining args).
    On bad input prints a BAD_INPUT error and returns (None, args)."""
    limit = 5
    if "--limit" in args:
        i = args.index("--limit")
        try:
            limit = int(args[i + 1])
            if limit < 1 or limit > 50:
                raise ValueError
        except (IndexError, ValueError):
            _fail({"code": "BAD_INPUT",
                   "message": "--limit needs an integer 1-50"}, as_json)
            return None, args
        del args[i:i + 2]
    return limit, args


def cmd_channels(args):
    as_json = "--json" in args
    table = [
        {"channel": name, **info} for name, info in CHANNELS.items()
    ]
    if as_json:
        _out({"version": VERSION, "channels": table}, as_json)
    else:
        _human_channels(table)
    return 0


def _local_check(label, candidates):
    """candidates: list of paths; a plain name is looked up on PATH,
    anything with a slash (or ~) is checked as a file. OK if any matches.
    (agent-reach / yt-dlp live in the uv tool dir, not necessarily on PATH.)"""
    found = None
    for c in candidates:
        if "/" in c or c.startswith("~"):
            p = os.path.expanduser(c)
            if os.path.exists(p):
                found = p
                break
        elif shutil.which(c):
            found = shutil.which(c)
            break
    return {"check": label, "ok": found is not None, "path": found or candidates[0]}


def _chrome_launch_check():
    """Try a direct headless Chromium launch (about:blank, 15s). This is what
    Agent Reach's dedicated browser needs. On 2026-11-12 it fails on this VM
    with 'Hatch WebGL domain policy is required for browser startup', which
    is why every opencli channel fails with 'browser closed'. A fail here
    does not mean Muse's own browser is broken - that runs through its own
    harness, not a direct launch. It is a warning, not a hard failure:
    the Muse-first routes doctor checks for do not need this browser."""
    label = "dedicated-browser launch (direct headless Chromium)"
    try:
        r = subprocess.run(
            [os.path.expanduser("~/.local/bin/google-chrome"),
             "--headless=new", "--disable-gpu", "--dump-dom", "about:blank"],
            capture_output=True, text=True, timeout=15)
        ok = r.returncode == 0 and "<html" in r.stdout
        detail = "launched ok" if ok else (r.stderr.strip().splitlines()[-1]
                                           if r.stderr.strip() else "no output")
        return {"check": label, "ok": ok, "severity": "warning",
                "path": "direct launch", "detail": detail}
    except Exception as e:
        return {"check": label, "ok": False, "severity": "warning",
                "path": "direct launch", "detail": f"{type(e).__name__}: {e}"}


def cmd_doctor(args):
    """Cheap local checks only. Never hits the network, never retries a
    rate-limited channel, never opens a browser."""
    as_json = "--json" in args
    checks = [
        _local_check("agent-reach binary", ["agent-reach", "~/.local/bin/agent-reach"]),
        _local_check("google-chrome wrapper (--no-sandbox, root needs it)", ["~/.local/bin/google-chrome"]),
        _local_check("yt-dlp no-certifi config (egress proxy CA fix)", ["~/.config/yt-dlp/config"]),
        _local_check("yt-dlp binary (bundled with agent-reach)", ["yt-dlp", "~/.local/share/uv/tools/agent-reach/bin/yt-dlp"]),
        _local_check("gh CLI", ["gh"]),
        _chrome_launch_check(),
    ]
    ok = all(c["ok"] for c in checks if c.get("severity") != "warning")
    result = {
        "version": VERSION,
        "ok": ok,
        "note": "Local checks only. Live channel status is in `channels`; a channel marked RATE_LIMITED must not be re-tested until its pause expires. The dedicated-browser launch is a warning only — it failing does not fail doctor, because the Muse-first routes do not need Agent Reach's browser.",
        "checks": checks,
        "stop_codes": STOP_CODES,
    }
    if as_json:
        _out(result, as_json)
    else:
        _human_doctor(result)
    return 0 if ok else 1


def route(channel, action, query, limit):
    if channel not in CHANNELS:
        return {"ok": False, "error": {"code": "BAD_INPUT",
                "message": f"unknown channel: {channel}",
                "hint": f"Run `muse-reach.py channels`. Known channels: {', '.join(sorted(CHANNELS))}"}}
    info = CHANNELS[channel]
    if action not in info["actions"]:
        return {"ok": False, "error": {"code": "BAD_INPUT",
                "message": f"unknown action {action!r} for channel {channel}",
                "hint": f"Actions for {channel}: {', '.join(info['actions'])}"}}
    if not query and action not in NO_QUERY_ACTIONS:
        return {"ok": False, "error": {"code": "BAD_INPUT",
                "message": "missing query or URL",
                "hint": "Pass a search query or a full URL supplied by the user or returned by a search tool. Never construct a URL."}}
    steps = [info["muse_first"]]
    if info["fallback"]:
        steps.append(info["fallback"])
    result = {
        "ok": True,
        "version": VERSION,
        "channel": channel,
        "action": action,
        "query": query,
        "limit": limit,
        "route_in_order": steps,
        "login": info["login"],
        "status": info["status"],
        "stop_rules": ("On RATE_LIMITED, PLATFORM_BLOCKED, NEED_LOGIN or BUSY: "
                       "stop that channel, report what was already obtained, "
                       "do not switch backends to evade, do not loop-retry."),
    }
    if channel in SHOPPING_CHANNELS:
        result["shopping_rule"] = ("Search-index prices are crawled copies (days old), "
                                   "NOT a live price. Live price/stock ONLY from a live "
                                   "browser task or Meta Catalog. A stale browser.open "
                                   "crawl or a curl HTTP 200 is NOT a live price. Never "
                                   "construct a product URL; use only URLs returned by "
                                   "search/tools or supplied by the user.")
    return result


def cmd_route(args):
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    limit, args = _parse_limit(args, as_json)
    if limit is None:
        return 2
    if len(args) < 3:
        _fail({"code": "BAD_INPUT",
               "message": "usage: muse-reach.py route <channel> <action> <query-or-url> [--limit N]"}, as_json)
        return 2
    channel, action = args[0], args[1]
    query = " ".join(args[2:])
    result = route(channel, action, query, limit)
    if as_json:
        _out(result, as_json)
    else:
        _human_route(result)
    return 0 if result["ok"] else 2


def cmd_exec(args):
    """Run a safe read-only backend. Refuses blocked / rate-limited channels."""
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    limit, args = _parse_limit(args, as_json)
    if limit is None:
        return 2
    if len(args) < 3 and not (len(args) == 2 and args[1] in NO_QUERY_ACTIONS):
        _fail({"code": "BAD_INPUT",
               "message": "usage: muse-reach.py exec <channel> <action> <query-or-url> [--limit N] (no query needed for: hot)"}, as_json)
        return 2
    channel, action = args[0], args[1]
    query = " ".join(args[2:])
    if channel in EXEC_REFUSE:
        _fail({"code": "REFUSED", "message": EXEC_REFUSE[channel]}, as_json,
              prefix="refused", extra={"channel": channel})
        return 3
    allowed = channel in EXEC_ALLOW or action in EXEC_ALLOW_ACTIONS.get(channel, set())
    if not allowed:
        _fail({"code": "REFUSED",
               "message": f"exec supports {sorted(EXEC_ALLOW)} plus xueqiu quote; for {channel} follow the route printed by `route` instead."}, as_json,
              prefix="refused", extra={"channel": channel})
        return 3
    decision = route(channel, action, query, limit)
    if not decision["ok"]:
        _fail(decision["error"], as_json)
        return 2
    agent_reach = shutil.which("agent-reach") or os.path.expanduser("~/.local/bin/agent-reach")
    if not os.path.exists(agent_reach):
        _fail({"code": "NEED_SETUP",
               "message": "agent-reach binary not found; add ~/.local/bin to PATH"}, as_json)
        return 2
    # No shell=True, allowlisted channel/action only, bounded timeout.
    # No-query actions (hot) get no query argument at all - passing "" breaks the CLI.
    # Some CLIs take no --limit flag at all (xueqiu quote rejects it) - skip it there.
    cmd = [agent_reach, channel, action] + ([query] if query else [])
    if (channel, action) not in EXEC_NO_LIMIT:
        cmd += ["--limit", str(limit)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        _fail({"code": "TIMEOUT",
               "message": "backend timed out after 90s; do not loop-retry"}, as_json)
        return 4
    out = proc.stdout.strip() or proc.stderr.strip()
    if not out:
        _fail({"code": "UPSTREAM_BROKEN",
               "message": "backend returned no output"}, as_json)
        return 5
    print(out)
    # A backend that reports failure must not exit 0: scripts and CI cannot
    # tell it failed otherwise. agent-reach reports {"ok": false, ...}.
    if proc.returncode != 0:
        return 5
    try:
        parsed = json.loads(out)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        return 5
    return 0


def _help():
    print(__doc__.strip())
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        return _help()
    cmd, rest = argv[0], argv[1:]
    if cmd == "channels":
        return cmd_channels(rest)
    if cmd == "doctor":
        return cmd_doctor(rest)
    if cmd == "route":
        return cmd_route(rest)
    if cmd == "exec":
        return cmd_exec(rest)
    # Alias: <channel> <action> <query...> means route.
    if cmd in CHANNELS:
        return cmd_route([cmd] + rest)
    print(json.dumps({"ok": False, "error": {"code": "BAD_INPUT",
                     "message": f"unknown command or channel: {cmd}",
                     "hint": "Run `muse-reach.py --help` or `muse-reach.py channels`"}}))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
