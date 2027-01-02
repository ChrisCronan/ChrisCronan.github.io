#!/usr/bin/env python3
"""Refresh the @LeadershipBits post cards on chriscronan.com.

Usage
-----
  python3 scripts/update-x-feed.py POSTS.json [--site DIR] [--count 6] [--dry-run]

POSTS.json is the raw JSON returned by the X tool `get_users_posts`
(connectors/x, MCP tool get_users_posts), saved to a file as-is. Accepted shapes:
  * {"data": [post, ...], "includes": {...}, "meta": {...}}   (raw tool output)
  * [post, ...]                                              (just the list)
  * {"posts": [post, ...]}                                   (normalized list)
Each post needs at least "id" and "text". Used when present: "created_at" (ISO UTC),
"note_tweet"/"note_post" ({"text": ...}, the full text of posts over 280 chars),
"referenced_tweets"/"referenced_posts" ([{"type": "replied_to"|"retweeted"|"quoted"}]),
"in_reply_to_user_id", "public_metrics", "url", "entities"/"note_tweet.entities".

How to fetch POSTS.json (same calls every run):
  1. get_users_by_username  {"username": "LeadershipBits"}            -> data.id
     (the id is stable: 2118120524999979009, so this step can be skipped)
  2. get_users_posts        {"id": "2118120524999979009", "max_results": 25,
                             "exclude": ["replies", "retweets"],
                             "post.fields": ["created_at", "text", "note_post",
                                             "public_metrics", "entities"]}
     (the tool adds note_tweet itself; referenced_tweets comes back when present)
  3. Save the returned JSON to a file and run this script on it.

What it does
------------
  * Drops replies and reposts (keeps original posts, including quote posts).
  * Keeps the newest --count posts (default 6), newest first.
  * Uses note_tweet/note_post text when present; removes the trailing t.co link
    X appends for a quoted post or attached media; unescapes &amp; &lt; &gt;.
  * Writes DIR/data/leadershipbits-posts.json (normalized) and rewrites the block
    between <!-- X-FEED:START --> and <!-- X-FEED:END --> in DIR/index.html with
    static HTML cards (works with JavaScript off; no third-party scripts).
  * Also writes DIR/feed.xml (Atom) and refreshes the separate POST-SCHEMA JSON-LD
    block in DIR/index.html from the same posts.
  * DIR defaults to the site root that contains this scripts/ folder.
  * Idempotent: running it twice on the same input leaves all files byte-identical.
    If fewer than --count usable posts are found it exits non-zero and changes nothing.
  * Exit code 0 = ok (prints "updated" or "unchanged"), 1 = error.
"""
import argparse
import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

SCHEMA_START = "<!-- POST-SCHEMA:START -->"
SCHEMA_END = "<!-- POST-SCHEMA:END -->"
SITE = "https://chriscronan.com"
START = "<!-- X-FEED:START -->"
END = "<!-- X-FEED:END -->"
HANDLE = "LeadershipBits"
CT = ZoneInfo("America/Chicago")


def load_posts(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("data", "posts"):
            if isinstance(raw.get(key), list):
                return raw[key]
    raise SystemExit("error: could not find a list of posts in " + path)


def refs_of(p):
    return p.get("referenced_tweets") or p.get("referenced_posts") or []


def is_reply_or_repost(p):
    types = {r.get("type") for r in refs_of(p)}
    if "replied_to" in types or "retweeted" in types:
        return True
    if p.get("in_reply_to_user_id"):
        return True
    text = p.get("text") or ""
    return text.startswith("RT @")


def full_text(p):
    for key in ("note_tweet", "note_post"):
        note = p.get(key)
        if isinstance(note, dict) and note.get("text"):
            return note["text"], note.get("entities") or p.get("entities") or {}
    return p.get("text") or "", p.get("entities") or {}


def clean_text(p):
    text, ents = full_text(p)
    text = html.unescape(text).replace("\r\n", "\n").replace("\r", "\n")
    quoted_ids = {r.get("id") for r in refs_of(p) if r.get("type") == "quoted"}
    # Trailing t.co links: quoted-post permalinks and media links. Drop them.
    trailing = re.compile(r"\s*https://t\.co/[A-Za-z0-9]+\s*$")
    urls = {u.get("url"): u for u in (ents.get("urls") or []) if isinstance(u, dict)}
    while True:
        m = trailing.search(text)
        if not m:
            break
        link = m.group(0).strip()
        u = urls.get(link)
        expanded = (u or {}).get("expanded_url", "")
        is_quote_link = any(q and q in expanded for q in quoted_ids)
        is_media_link = "/photo/" in expanded or "/video/" in expanded
        if u is None or is_quote_link or is_media_link or quoted_ids:
            text = text[: m.start()]
        else:
            break
    # Remaining t.co links inside the text: swap in the expanded URL when known.
    def swap(m):
        u = urls.get(m.group(0))
        return (u or {}).get("expanded_url") or m.group(0)
    text = re.sub(r"https://t\.co/[A-Za-z0-9]+", swap, text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def parse_time(s):
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def normalize(posts, count):
    out = []
    seen = set()
    for p in posts:
        pid = str(p.get("id") or "")
        if not pid or pid in seen or is_reply_or_repost(p):
            continue
        text = clean_text(p)
        if not text:
            continue
        seen.add(pid)
        dt = parse_time(p.get("created_at"))
        # Normalized files store counts at the top level; preserve them on a refresh.
        m = p.get("public_metrics") or {"like_count": p.get("likes"), "repost_count": p.get("reposts")}
        item = {
            "id": pid,
            "url": f"https://x.com/{HANDLE}/status/{pid}",
            "created_at": dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z") if dt else None,
            "text": text,
        }
        if isinstance(m.get("like_count"), int):
            item["likes"] = m["like_count"]
        rt = m.get("repost_count", m.get("retweet_count"))
        if isinstance(rt, int):
            item["reposts"] = rt
        out.append((dt or datetime.min.replace(tzinfo=timezone.utc), int(pid) if pid.isdigit() else 0, item))
    out.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [t[2] for t in out[:count]]


def render(items):
    lines = [START, '        <div class="x-feed">',
             '          <h3 class="x-feed-title" id="x-feed-title">Latest from @LeadershipBits</h3>',
             '          <ol class="x-feed-list" aria-labelledby="x-feed-title">']
    for it in items:
        dt = parse_time(it.get("created_at"))
        if dt:
            local = dt.astimezone(CT)
            date_html = f'<time datetime="{local.date().isoformat()}">{local.strftime("%b")} {local.day}, {local.year}</time>'
        else:
            date_html = ""
        hidden = (f'<span class="visually-hidden"> from {local.strftime("%b")} {local.day}</span>' if dt else "")
        body = html.escape(it["text"], quote=False)
        url = html.escape(it["url"], quote=True)
        lines += [
            '            <li class="x-card">',
            '              <p class="x-card-meta"><span class="x-card-handle">@LeadershipBits</span>'
            + (' <span aria-hidden="true">·</span> ' + date_html if date_html else "") + '</p>',
            f'              <p class="x-card-text">{body}</p>',
            f'              <p class="x-card-link"><a href="{url}" target="_blank" rel="noopener">View post on X{hidden}</a></p>',
            '            </li>',
        ]
    lines += ['          </ol>', '        </div>', '        ' + END]
    return "\n".join(lines)


def feed_title(it):
    # Use the post's own opening sentence; shorten only when it is very long.
    first = re.split(r"(?<=[.!?])\s+|\n", it["text"].strip(), maxsplit=1)[0]
    if len(first) > 120:
        first = first[:117].rsplit(" ", 1)[0].rstrip(" ,;:") + "..."
    return first


def feed_stamp(it):
    dt = parse_time(it.get("created_at"))
    if dt is None:
        raise ValueError("post " + str(it.get("id")) + " has no created_at; Atom requires a date")
    if dt.tzinfo is None:
        raise ValueError("post " + str(it.get("id")) + " has a created_at without a time zone")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def render_atom(items):
    def x(value):
        return html.escape(str(value), quote=True)

    updated = max(feed_stamp(it) for it in items)
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en">',
        '  <title>Leadership Bits by Chris Cronan</title>',
        '  <subtitle>Short leadership thoughts from Chris Cronan, posted as @LeadershipBits.</subtitle>',
        f'  <id>{SITE}/feed.xml</id>',
        f'  <link rel="self" type="application/atom+xml" href="{SITE}/feed.xml"/>',
        f'  <link rel="alternate" type="text/html" href="{SITE}/#follow"/>',
        f'  <updated>{updated}</updated>',
        f'  <author><name>Chris Cronan</name><uri>{SITE}/</uri></author>',
    ]
    for it in items:
        stamp = feed_stamp(it)
        lines += [
            '  <entry>',
            f'    <title>{x(feed_title(it))}</title>',
            f'    <id>{x(it["url"])}</id>',
            f'    <link rel="alternate" type="text/html" href="{x(it["url"])}"/>',
            f'    <published>{stamp}</published>',
            f'    <updated>{stamp}</updated>',
            f'    <content type="text">{x(it["text"])}</content>',
            '  </entry>',
        ]
    lines.append('</feed>')
    return "\n".join(lines) + "\n"


def render_schema(items):
    graph = []
    for it in items:
        graph.append({
            "@type": "SocialMediaPosting",
            "@id": f'{SITE}/#leadershipbits-{it["id"]}',
            "url": it["url"],
            "headline": feed_title(it),
            "articleBody": it["text"],
            "datePublished": feed_stamp(it),
            "author": {"@id": f"{SITE}/#chris"},
            "isPartOf": {"@id": f"{SITE}/#profilepage"},
            "inLanguage": "en",
        })
    data = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=2)
    # Keep post text from closing the script element.
    for ch in "<>&":
        data = data.replace(ch, chr(92) + "u%04x" % ord(ch))
    return SCHEMA_START + '\n  <script type="application/ld+json">\n' + data + '\n  </script>\n  ' + SCHEMA_END


def main():
    ap = argparse.ArgumentParser(description="Refresh the @LeadershipBits post cards on chriscronan.com.")
    ap.add_argument("posts_json")
    ap.add_argument("--site", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--count", type=int, default=6)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    items = normalize(load_posts(a.posts_json), a.count)
    if len(items) < a.count:
        print(f"error: only {len(items)} usable original posts, need {a.count}; nothing changed", file=sys.stderr)
        return 1

    index_path = os.path.join(a.site, "index.html")
    data_path = os.path.join(a.site, "data", "leadershipbits-posts.json")
    with open(index_path, encoding="utf-8") as f:
        page = f.read()
    if page.count(START) != 1 or page.count(END) != 1 or page.index(START) > page.index(END):
        print("error: X-FEED markers missing or duplicated in " + index_path, file=sys.stderr)
        return 1

    s = page.index(START)
    e = page.index(END) + len(END)
    new_page = page[:s] + render(items) + page[e:]
    try:
        atom = render_atom(items)
        schema = render_schema(items)
        starts, ends = new_page.count(SCHEMA_START), new_page.count(SCHEMA_END)
        if starts == 1 and ends == 1 and new_page.index(SCHEMA_START) < new_page.index(SCHEMA_END):
            a_pos = new_page.index(SCHEMA_START)
            b_pos = new_page.index(SCHEMA_END) + len(SCHEMA_END)
            new_page = new_page[:a_pos] + schema + new_page[b_pos:]
        elif starts == 0 and ends == 0 and "</head>" in new_page:
            new_page = new_page.replace("</head>", "  " + schema + "\n</head>", 1)
        else:
            raise ValueError("cannot place POST-SCHEMA block in " + index_path)
    except ValueError as err:
        print(f"error: {err}; nothing changed", file=sys.stderr)
        return 1
    newest = items[0].get("created_at")
    new_data = json.dumps({
        "account": HANDLE,
        "profile_url": f"https://x.com/{HANDLE}",
        "newest_post_at": newest,
        "posts": items,
    }, ensure_ascii=False, indent=2) + "\n"
    old_data = None
    if os.path.exists(data_path):
        with open(data_path, encoding="utf-8") as f:
            old_data = f.read()

    feed_path = os.path.join(a.site, "feed.xml")
    outputs = [(index_path, new_page), (data_path, new_data), (feed_path, atom)]
    pending = []
    for path, content in outputs:
        old = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                old = f.read()
        if old != content:
            pending.append((path, content))
    changed = bool(pending)
    if not a.dry_run and changed:
        os.makedirs(os.path.dirname(data_path), exist_ok=True)
        for path, content in pending:
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
    print(("updated" if changed else "unchanged") + (" (dry run)" if a.dry_run else "")
          + f": {len(items)} posts, newest {newest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
