#!/usr/bin/env python3
"""
Build the blog — Markdown in, paper-theme pages out (styled by /paper.css). No dependencies.

    python -m scripts.build_blog                 # blog/posts/*.md -> deploy/blog/
    python -m scripts.build_blog --out /tmp/b    # elsewhere (tests)

Each post is a Markdown file in ``blog/posts/`` with a front-matter block::

    ---
    title: Blowing Glass in Lima
    date: 2026-10-17
    author: Glass Database
    series: Theoretical studies
    summary: One sentence shown on the index, the homepage and in the feed.
    image: /img/home/lima.jpg          (optional; shown when the post is featured)
    image_alt: What the picture shows  (optional)
    ---

The renderer covers the Markdown this blog uses — headings, paragraphs,
emphasis, links, inline code, bullet and numbered lists, pipe tables, block
quotes, rules and raw HTML lines — so adding a post needs no build tooling and
no new package. Output:

    deploy/blog/index.html        the list, newest first
    deploy/blog/<slug>.html       one page per post
    deploy/blog/feed.xml          RSS 2.0
    deploy/blog/posts.json        machine-readable list (the homepage reads it at build time)

It also refreshes the "From the blog" block on the homepage: whatever sits
between ``<!-- blog:latest -->`` and ``<!-- /blog:latest -->`` in
``deploy/landing-index.html`` is replaced with the latest posts, so the front
page never goes stale when a post lands. ``deploy/install.sh`` runs this before
it copies the static pages.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POSTS = ROOT / "blog" / "posts"
OUT = ROOT / "deploy" / "blog"
LANDING = ROOT / "deploy" / "landing-index.html"
SITE_TITLE = "Glass Database"
BLOG_TITLE = "Field notes"
BLOG_TAGLINE = "Studies, essays and updates from the open record for glass."
WORDS_PER_MINUTE = 220


# --- front matter + a small Markdown renderer --------------------------------
def parse_post(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
            body = text[end + 4:].lstrip("\n")
    stem = path.stem
    slug = meta.get("slug") or re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem)
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
    d = meta.get("date") or (re.match(r"(\d{4}-\d{2}-\d{2})", stem).group(1)
                             if re.match(r"\d{4}-\d{2}-\d{2}", stem) else date.today().isoformat())
    words = len(re.findall(r"\w+", body))
    return {"slug": slug, "title": meta.get("title") or slug.replace("-", " ").title(),
            "date": d, "author": meta.get("author", ""), "series": meta.get("series", ""),
            "summary": meta.get("summary", ""), "tags": [t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
            "image": meta.get("image", ""), "image_alt": meta.get("image_alt", ""),
            "draft": meta.get("draft", "").lower() in ("1", "true", "yes"),
            "minutes": max(1, round(words / WORDS_PER_MINUTE)), "words": words,
            "body_md": body, "path": str(path)}


_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_AUTOLINK = re.compile(r"(?<![\"'=>])\bhttps?://[^\s<)]+")


def inline(s: str) -> str:
    """Escape, then apply code / bold / italic / links. Code spans are protected first."""
    codes: list[str] = []

    def _code(m):
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"
    s = _INLINE_CODE.sub(_code, s)
    s = html.escape(s, quote=False)
    s = _LINK.sub(lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>', s)
    s = _AUTOLINK.sub(lambda m: f'<a href="{m.group(0)}">{m.group(0)}</a>', s)
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    s = _ITAL.sub(r"<em>\1</em>", s)
    s = re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], s)
    return s


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    cells = [r for r in cells if not all(re.fullmatch(r":?-{2,}:?", c or "---") for c in r)]
    if not cells:
        return ""
    head, body = cells[0], cells[1:]
    out = ['<div class="tbl"><table>', "<thead><tr>"]
    out += [f"<th>{inline(c)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for r in body:
        r = (r + [""] * len(head))[:len(head)]
        out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def render_markdown(md: str) -> str:
    lines = md.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    para: list[str] = []

    def flush():
        if para:
            out.append(f"<p>{inline(' '.join(x.strip() for x in para))}</p>")
            para.clear()

    while i < n:
        line = lines[i]
        s = line.strip()
        if not s:
            flush(); i += 1; continue
        if s.startswith("<"):                                   # raw HTML line(s)
            flush(); out.append(line); i += 1; continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush(); lvl = len(m.group(1)); txt = m.group(2).strip()
            hid = re.sub(r"[^a-z0-9]+", "-", re.sub(r"<[^>]+>", "", txt).lower()).strip("-")
            out.append(f'<h{lvl} id="{hid}">{inline(txt)}</h{lvl}>'); i += 1; continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", s):
            flush(); out.append("<hr>"); i += 1; continue
        if s.startswith("|"):
            flush(); rows = []
            while i < n and lines[i].strip().startswith("|"):
                rows.append(lines[i]); i += 1
            out.append(_table(rows)); continue
        if s.startswith(">"):
            flush(); q = []
            while i < n and lines[i].strip().startswith(">"):
                q.append(lines[i].strip()[1:].strip()); i += 1
            out.append(f"<blockquote><p>{inline(' '.join(q))}</p></blockquote>"); continue
        if re.match(r"^([-*•]|\d+[.)])\s+", s):
            flush()
            ordered = bool(re.match(r"^\d+[.)]\s+", s))
            items: list[str] = []
            while i < n:
                t = lines[i].strip()
                mm = re.match(r"^(?:[-*•]|\d+[.)])\s+(.*)$", t)
                if mm:
                    items.append(mm.group(1)); i += 1
                elif t and items and (lines[i].startswith("  ") or lines[i].startswith("\t")):
                    items[-1] += " " + t; i += 1               # continuation line
                else:
                    break
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        para.append(line); i += 1
    flush()
    return "\n".join(out)


# --- templates (paper theme: deploy/paper.css is the one stylesheet) -----------
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
         '<link href="https://fonts.googleapis.com/css2?family=Fraunces:ital,opsz,wght@0,9..144,300..600;1,9..144,300..500'
         '&family=Inter:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">\n'
         '<link rel="stylesheet" href="/paper.css?v=feature-photo">\n'
         '<script src="/site.js"></script>')

# The site's primary menu, as on the homepage (deploy/landing-index.html).
from central import nav as _nav_src  # noqa: E402  (the one menu definition)

TAGLINE = _nav_src.TAGLINE

# Page-specific rules only; everything shared lives in /paper.css (one owner).
CSS = """
  .nav ul a.on { color: var(--red); }
  /* site.js injects its own (field-data) chip rules after paper.css; outrank them here */
  .nav .gdb-chip { font: 500 12px/1 var(--mono); letter-spacing: .08em; color: var(--muted); }
  .nav .gdb-chip .gdb-dot { background: var(--rule); box-shadow: none; }
  .nav .gdb-chip.on .gdb-dot { background: var(--red); box-shadow: none; }
  .nav .gdb-chip a, .nav .gdb-chip button { color: var(--ink); border: 1px solid var(--ink); border-radius: 0; padding: .45rem .8rem; }
  .nav .gdb-chip a:hover, .nav .gdb-chip button:hover { background: var(--ink); color: var(--paper); }
  .nav .gdb-chip b { color: var(--ink); }
  /* opener */
  .opener { padding: clamp(2.5rem, 5vw, 4rem) 0 clamp(2rem, 4vw, 3rem); border-bottom: 1px solid var(--rule); }
  .opener .s-head { margin-bottom: 0; }
  .opener h1 { font-size: clamp(2.6rem, 6vw, 5.4rem); line-height: .98; font-weight: 320; margin: 1rem 0 1.4rem; max-width: 20ch; }
  .opener h2 { margin: 1rem 0 1.2rem; }
  .opener .label { line-height: 1.8; }
  .opener .sign { margin-top: 1.2rem; }
  /* post body: prose in the 9/12 column under the title */
  .body-grid { display: grid; grid-template-columns: 3fr 9fr; gap: 2rem; padding-block: clamp(2.5rem, 5vw, 4rem); }
  .body-grid aside { display: flex; flex-direction: column; gap: 1.1rem; align-items: flex-start; align-self: start; position: sticky; top: 90px; }
  article.post { max-width: 68ch; font-size: 17px; line-height: 1.65; color: var(--ink-2); }
  article.post p { max-width: none; margin: 0 0 1.2em; }
  article.post h2 { font-size: 2.2rem; line-height: 1.1; color: var(--ink); margin: 2.4em 0 .6em; font-variation-settings: "opsz" 72; }
  article.post h2:first-child { margin-top: 0; }
  article.post h3 { color: var(--ink); margin: 1.8em 0 .5em; }
  article.post strong { color: var(--ink); font-weight: 600; }
  article.post a { color: var(--ink); text-decoration: underline; text-decoration-color: var(--rule); text-underline-offset: 3px; }
  article.post a:hover { color: var(--red); text-decoration-color: var(--red); }
  article.post code { font: 400 .9em var(--mono); background: var(--paper-2); padding: .1em .35em; }
  article.post ul, article.post ol { padding-left: 1.4rem; margin: 0 0 1.2em; }
  article.post li { margin: .35em 0; }
  article.post li::marker { color: var(--red); font-family: var(--mono); font-size: .9em; }
  article.post blockquote { border-left: 2px solid var(--red); margin: 1.6em 0; padding: .3em 0 .3em 1.3rem; color: var(--ink);
    font-family: var(--serif); font-weight: 350; font-size: 1.15em; line-height: 1.45; }
  article.post blockquote p { margin: 0; }
  article.post hr { border: 0; height: 1px; background: var(--rule); margin: 2.6em 0; }
  article.post .tbl table { min-width: 520px; }
  article.post figure.fig { margin: 0 0 2em; }
  article.post figure.fig img { display: block; width: 100%; height: auto; border: 1px solid var(--rule); background: var(--paper-2); }
  article.post figure.fig figcaption { margin-top: .7rem; font: 400 13px/1.55 var(--sans); color: var(--muted); }
  article.post figure.fig figcaption a { color: var(--muted); }
  .post-foot { max-width: 68ch; margin-top: 4rem; padding-top: 2rem; border-top: 1px solid var(--ink); }
  .post-foot .sign { margin-top: 1rem; }
  .post-nav { display: flex; justify-content: space-between; gap: 1rem 2rem; flex-wrap: wrap; margin-top: 2.5rem; padding-top: 1.5rem; border-top: 1px solid var(--rule); }
  /* index */
  .posts-wrap { padding-block: clamp(3rem, 6vw, 5rem); }
  .subnav.wrap { padding-inline: var(--gut); }
  .posts.list { margin-top: 3rem; }
  .posts.list li { grid-template-columns: 9rem 1fr; gap: 1rem; padding: 1.4rem 0; }
  .posts.list li a.t { display: block; font: 350 1.5rem/1.15 var(--serif); letter-spacing: -.01em; text-decoration: none; margin-bottom: .4rem; }
  .posts.list li a.t:hover { color: var(--red); }
  .posts.list li p { color: var(--ink-2); font-size: 16px; margin: 0 0 .8rem; }
  /* breadcrumb on a post */
  .subnav .here { color: var(--ink); min-width: 0; max-width: 46ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .subnav .end { margin-left: auto; }
  /* a post's side menu: on this page, other field notes, all posts */
  .body-grid aside { max-height: calc(100vh - 110px); overflow: auto; width: 100%; }
  .body-grid > *, .archive > * { min-width: 0; }      /* wide tables scroll inside their box, not the page */
  details.side { width: 100%; border-top: 1px solid var(--rule); padding-top: .8rem; }
  details.side summary { cursor: pointer; list-style: none; }
  details.side summary::-webkit-details-marker { display: none; }
  details.side summary::after { content: " +"; color: var(--muted); }
  details.side[open] summary::after { content: " –"; }
  details.side ol, details.side ul { list-style: none; padding: 0; margin: .7rem 0 .9rem; display: grid; gap: .5rem; }
  details.side li { font: 400 14px/1.35 var(--sans); }
  details.side li a { color: var(--ink-2); text-decoration: none; }
  details.side li a:hover { color: var(--red); }
  details.side li[aria-current] span { color: var(--ink); font-weight: 600; }
  details.side li[aria-current] span::before { content: "→ "; color: var(--red); }
  /* index archive: every post, by year, filterable by series */
  .archive { display: grid; grid-template-columns: 3fr 9fr; gap: 2rem; margin-top: clamp(3rem, 6vw, 5rem); padding-top: 2rem; border-top: 1px solid var(--ink); }
  .archive aside { position: sticky; top: 90px; align-self: start; display: grid; gap: .8rem; }
  .archive .filters, .archive .years { display: flex; flex-wrap: wrap; gap: .4rem; }
  .archive .filters button { font: 500 12px/1 var(--mono); letter-spacing: .06em; text-transform: uppercase; background: none; color: var(--ink-2); border: 1px solid var(--rule); padding: .45rem .6rem; cursor: pointer; }
  .archive .filters button.on, .archive .filters button:hover { border-color: var(--ink); color: var(--ink); }
  .archive .filters b { color: var(--muted); font-weight: 500; }
  .archive .years a { font: 500 13px/1 var(--mono); color: var(--ink-2); }
  .archive .yr h3 { margin: 0; }
  .archive .yr .posts.list { margin-top: .6rem; }
  @media (max-width: 980px) { .body-grid, .archive { grid-template-columns: 1fr; } .body-grid aside, .archive aside { position: static; max-height: none; } }
  @media (max-width: 680px) { .posts.list li { grid-template-columns: 1fr; gap: .3rem; } }
"""

SUBSCRIBE_JS = """<script>
  const nav=document.querySelector('.nav'),mb=document.querySelector('.menu-btn');
  mb.addEventListener('click',()=>{const o=nav.classList.toggle('open');mb.setAttribute('aria-expanded',o)});
  async function gdbSubscribe(e){
    e.preventDefault();
    const f = e.target, email = f.email.value.trim();
    const msg = f.nextElementSibling;
    try {
      const r = await fetch('/api/subscribe', { method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({email: email, source:'blog'}) });
      if (r.ok) { msg.textContent = "You're on the list — thanks."; f.reset(); }
      else { const j = await r.json().catch(function(){return {};}); msg.textContent = j.detail || "That didn't work — try again?"; }
    } catch (_) { msg.textContent = "Network error — please try again."; }
    return false;
  }
  if (window.GDB) { GDB.chip('#chip', { compact: true, next: location.pathname }); }
  // on a phone the side menus start folded, so the post comes first
  if (matchMedia('(max-width: 980px)').matches) document.querySelectorAll('details.side').forEach(function (d) { d.open = false; });
</script>"""


def _nav(active: str = "Field notes", index_on: bool = False, crumb: str | None = None) -> str:
    """The site header (as on the homepage) plus the Field-notes sub-nav row: a breadcrumb
    (Field notes > this post) on a post, the section links on the index."""
    if crumb:
        return ('<a class="skip" href="#main">Skip to content</a>\n'
                '<header class="site"><nav class="nav wrap" aria-label="Primary">'
                '<a class="brand" href="/">Glass <i>Database</i></a>'
                f'{_nav_src.menu_placeholder("notes")}'
                '<div class="right"><span id="chip" class="signin gdb-chip"></span>'
                '<button class="menu-btn" aria-expanded="false" aria-controls="menu">Menu</button></div>'
                '</nav></header>\n'
                f'<div class="subnav wrap" role="navigation" aria-label="Breadcrumb"><a class="crumb" href="/blog/">{html.escape(BLOG_TITLE)}</a>'
                f'<span class="here" aria-current="page">{html.escape(crumb)}</span>'
                '<a class="end" href="/blog/#archive">All posts</a></div>')
    return ('<a class="skip" href="#main">Skip to content</a>\n'
            '<header class="site"><nav class="nav wrap" aria-label="Primary">'
            '<a class="brand" href="/">Glass <i>Database</i></a>'
            f'{_nav_src.menu_placeholder("notes")}'
            '<div class="right"><span id="chip" class="signin gdb-chip"></span>'
            '<button class="menu-btn" aria-expanded="false" aria-controls="menu">Menu</button></div>'
            '</nav></header>\n'
            f'<div class="subnav wrap"><span class="crumb">{html.escape(BLOG_TITLE)}</span>'
            f'<a href="/blog/"{" class=on" if index_on else ""}>All posts</a>'
            '<a href="/blog/feed.xml">RSS</a><a href="/#notes">On the homepage</a></div>')


def _footer() -> str:
    return ('<footer><div class="wrap"><div class="fgrid">'
            '<div><p class="label">Glass Database</p>'
            '<p>A record kept by the field, for the field. Writing and data under CC BY 4.0, '
            'with attribution kept and removal on request; code under Apache 2.0.</p></div>'
            '<div><p class="label">Find</p><ul><li><a href="/explore/">The Directory</a></li><li><a href="/graph.html">Who Worked With Whom</a></li>'
            '<li><a href="/studios.html">Studios on a map</a></li><li><a href="/explore/?view=opportunities">Jobs, Calls &amp; Classes</a></li>'
            '<li><a href="/api/docs">For Researchers</a></li></ul></div>'
            '<div><p class="label">Collect</p><ul><li><a href="/games.html">Collecting Events</a></li><li><a href="/events.html">Shows &amp; Sales</a></li>'
            '<li><a href="/register.html">Add to My Collection</a></li><li><a href="/fingerprint/verify.html">Check a Piece</a></li></ul></div>'
            '<div><p class="label">Make</p><ul><li><a href="/glowtbook/">Glowtbook</a></li><li><a href="/fingerprint/enroll.html">Register Your Piece</a></li>'
            '<li><a href="/splat.html">3D Photo</a></li><li><a href="/shop.html">Studio docs</a></li><li><a href="/shop-costs.html">Studio Cost Calculator</a></li></ul></div>'
            '<div><p class="label">Elsewhere</p><ul><li><a href="https://discord.gg/9ek2UxvPT">Discord</a></li>'
            '<li><a href="https://www.instagram.com/glassdatabase/">Instagram</a></li>'
            '<li><a href="/blog/">Field notes</a> · <a href="/blog/feed.xml">RSS</a></li>'
            '<li><a href="https://github.com/alibama/glass-database">GitHub</a></li><li><a href="/#about">About</a></li></ul></div>'
            '</div><div class="legal"><span>Data CC BY 4.0 · Software Apache 2.0</span><span>glassdatabase.org</span></div>'
            '</div></footer>')


def _subscribe(label: str = "Get new studies by email", uid: str = "em") -> str:
    return (f'<p class="label">{label}</p>'
            '<form class="sign light" data-source="blog" onsubmit="return gdbSubscribe(event)">'
            f'<label for="{uid}" class="skip">Email address</label>'
            f'<input id="{uid}" type="email" name="email" placeholder="you@studio.com" required>'
            '<button type="submit">Subscribe</button></form>'
            '<p class="label" role="status" aria-live="polite" style="margin-top:.6rem"></p>')


def _page(title: str, description: str, body: str, canonical: str, extra_head: str = "", index_on: bool = False,
          crumb: str | None = None) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(description, quote=True)}">
<link rel="canonical" href="{html.escape(canonical, quote=True)}">
<link rel="alternate" type="application/rss+xml" title="{SITE_TITLE} — {BLOG_TITLE}" href="/blog/feed.xml">
{FONTS}
<style>{CSS}</style>{extra_head}
</head>
<body>
{_nav(index_on=index_on, crumb=crumb)}
<main id="main">
{body}
</main>
{_footer()}
{SUBSCRIBE_JS}
</body>
</html>
"""


def nice_date(d: str) -> str:
    try:
        return datetime.strptime(d, "%Y-%m-%d").strftime("%b %-d, %Y") if sys.platform != "win32" \
            else datetime.strptime(d, "%Y-%m-%d").strftime("%b %d, %Y").replace(" 0", " ")
    except ValueError:
        return d


def post_url(p: dict) -> str:
    return f"/blog/{p['slug']}.html"


def feature_img(p: dict) -> str:
    """The <img> for a featured post's picture slot, or "" to keep the paper placeholder."""
    if not p.get("image"):
        return ""
    return (f'<img src="{html.escape(p["image"], quote=True)}" '
            f'alt="{html.escape(p.get("image_alt") or p["title"], quote=True)}" loading="lazy">')


def heading_id(txt: str) -> str:
    """The id render_markdown gives a heading."""
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"<[^>]+>", "", txt).lower()).strip("-")


def toc(md: str) -> list[tuple[str, str]]:
    """(id, text) of a post's level-2 headings, for the 'On this page' menu."""
    out = []
    for m in re.finditer(r"^##\s+(.+?)\s*$", md, re.M):
        txt = m.group(1).strip()
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", re.sub(r"[*_`]", "", txt))
        out.append((heading_id(txt), plain))
    return out


SIDE_POSTS = 8      # posts listed in a post's side menu; the rest are one click away on the index


def side_menu(p: dict, posts: list[dict]) -> str:
    """A post's side menu: what is on this page, then the other field notes (the newest
    SIDE_POSTS, this one marked), then every post on the index - so nothing is more than
    one click away however many posts there are."""
    parts = []
    t = toc(p["body_md"])
    if len(t) >= 3:
        items = "".join(f'<li><a href="#{i}">{html.escape(x)}</a></li>' for i, x in t)
        parts.append(f'<details class="side toc" open><summary class="label">On this page</summary><ol>{items}</ol></details>')
    shown = posts[:SIDE_POSTS]
    if p not in shown:
        shown = shown[:-1] + [p]
    items = "".join((f'<li aria-current="page"><span>{html.escape(q["title"])}</span></li>' if q is p else
                     f'<li><a href="{post_url(q)}">{html.escape(q["title"])}</a></li>') for q in shown)
    parts.append(f'<details class="side more" open><summary class="label">Field notes</summary><ul>{items}</ul>'
                 f'<a class="link" href="/blog/#archive">All {len(posts)} post{"s" if len(posts) != 1 else ""}</a></details>')
    parts.append('<p class="fine"><a href="/blog/feed.xml">RSS</a> · '
                 '<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a></p>')
    return "".join(parts)


def render_post(p: dict, prev: dict | None, nxt: dict | None, base: str, posts: list[dict] | None = None) -> str:
    meta = [f"<b>{html.escape(p['series'])}</b>" if p["series"] else "", html.escape(nice_date(p["date"])),
            html.escape(p["author"]) if p["author"] else "", f"{p['minutes']} min read"]
    meta_html = " · ".join(x for x in meta if x)
    lede = f'<p class="lede">{html.escape(p["summary"])}</p>' if p["summary"] else ""
    nav = []
    if nxt:
        nav.append(f'<a class="link" href="{post_url(nxt)}">&larr; Newer: {html.escape(nxt["title"])}</a>')
    nav.append('<a class="link" href="/blog/">All posts</a>')
    if prev:
        nav.append(f'<a class="link" href="{post_url(prev)}">Older: {html.escape(prev["title"])} &rarr;</a>')
    body = f"""
  <section class="opener">
    <div class="wrap s-head">
      <p class="label"><span class="n">{html.escape(BLOG_TITLE)}</span><br>{meta_html}</p>
      <div><h1>{html.escape(p['title'])}</h1>{lede}</div>
    </div>
  </section>
  <div class="wrap body-grid">
    <aside aria-label="Field notes menu">{side_menu(p, posts or [p])}</aside>
    <div>
      <article class="post">
{render_markdown(p['body_md'])}
      </article>
      <div class="post-foot">
        {_subscribe()}
        <nav class="post-nav" aria-label="Older and newer posts">{"".join(nav)}</nav>
      </div>
    </div>
  </div>"""
    ld = {"@context": "https://schema.org", "@type": "Article", "headline": p["title"],
          "datePublished": p["date"], "author": {"@type": "Organization", "name": p["author"] or SITE_TITLE},
          "description": p["summary"], "url": base + post_url(p), "license": "https://creativecommons.org/licenses/by/4.0/"}
    # the link preview: title, summary and, when the post has one, its picture
    og = ['<meta property="og:type" content="article">',
          f'<meta property="og:title" content="{html.escape(p["title"], quote=True)}">',
          f'<meta property="og:description" content="{html.escape(p["summary"] or p["title"], quote=True)}">',
          f'<meta property="og:url" content="{html.escape(base + post_url(p), quote=True)}">']
    if p.get("image"):
        img = p["image"] if p["image"].startswith("http") else base + p["image"]
        og += [f'<meta property="og:image" content="{html.escape(img, quote=True)}">',
               f'<meta property="og:image:alt" content="{html.escape(p.get("image_alt") or p["title"], quote=True)}">',
               '<meta name="twitter:card" content="summary_large_image">']
        ld["image"] = img
    extra = "\n" + "\n".join(og) + f'\n<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>'
    return _page(f"{p['title']} — {SITE_TITLE}", p["summary"] or p["title"], body, base + post_url(p), extra,
                 crumb=p["title"])


def render_index(posts: list[dict], base: str) -> str:
    rows = []
    feature = ""
    if posts:
        p = posts[0]
        meta = " · ".join(x for x in ["Latest", html.escape(p["series"]), html.escape(nice_date(p["date"])),
                                      f"{p['minutes']} min read"] if x)
        feature = (f'<article class="feature"><div><p class="label">{meta}</p>'
                   f'<h3><a href="{post_url(p)}" style="text-decoration:none">{html.escape(p["title"])}</a></h3>'
                   f'<p class="lede">{html.escape(p["summary"])}</p>'
                   f'<div class="btns"><a class="link" href="{post_url(p)}">Read the study</a>'
                   f'<a class="link" href="/blog/feed.xml">RSS</a></div></div>'
                   f'<a class="ph" href="{post_url(p)}" aria-label="{html.escape(p["title"], quote=True)}">{feature_img(p)}</a></article>')
    years: dict[str, list[str]] = {}
    for p in posts:                       # the archive holds every post, the latest included
        meta = " · ".join(x for x in [html.escape(p["series"]), f"{p['minutes']} min read"] if x)
        years.setdefault(p["date"][:4], []).append(
            f'<li data-series="{html.escape(p["series"], quote=True)}"><span>{html.escape(nice_date(p["date"]))}</span><div>'
            f'<a class="t" href="{post_url(p)}">{html.escape(p["title"])}</a>'
            f'{("<p>" + html.escape(p["summary"]) + "</p>") if p["summary"] else ""}'
            f'<p class="label">{meta}</p><a class="link" href="{post_url(p)}">Read</a></div></li>')
    for y, items in years.items():
        rows.append(f'<section class="yr" id="y{y}"><h3 class="label">{y}</h3><ul class="posts list">{"".join(items)}</ul></section>')
    series: dict[str, int] = {}
    for p in posts:
        if p["series"]:
            series[p["series"]] = series.get(p["series"], 0) + 1
    filt = "".join(f'<button type="button" data-series="{html.escape(k, quote=True)}">{html.escape(k)} <b>{v}</b></button>'
                   for k, v in sorted(series.items()))
    jump = "".join(f'<a href="#y{y}">{y}</a>' for y in years)
    listing = (f'<div class="archive" id="archive"><aside aria-label="Browse field notes">'
               f'<p class="label">All field notes · {len(posts)}</p>'
               + (f'<div class="filters" role="group" aria-label="By series"><button type="button" class="on" data-series="">All</button>{filt}</div>' if len(series) > 1 else "")
               + (f'<p class="label">By year</p><div class="years">{jump}</div>' if len(years) > 1 else "")
               + f'</aside><div>{"".join(rows)}</div></div>') if posts else ""
    empty = '<p class="lede">Nothing published yet.</p>' if not posts else ""
    body = f"""
  <section class="opener">
    <div class="wrap s-head">
      <p class="label"><span class="n">№ —</span> {html.escape(BLOG_TITLE)}</p>
      <div><h2>On the <em>business</em> of glass.</h2>
        <p class="lede">{html.escape(BLOG_TAGLINE)}</p>
        <p>What a hot shop costs to build and run, where the buyers are, what the registry's data says,
          and the tools we're building along the way. Everything under CC BY 4.0.</p>
        {_subscribe()}
      </div>
    </div>
  </section>
  <section class="wrap posts-wrap">{feature}{listing}{empty}</section>
  <script>
    document.querySelectorAll('.archive .filters button').forEach(function (b) {{
      b.addEventListener('click', function () {{
        var s = b.dataset.series;
        document.querySelectorAll('.archive .filters button').forEach(function (x) {{ x.classList.toggle('on', x === b); }});
        document.querySelectorAll('.archive li[data-series]').forEach(function (li) {{ li.hidden = !!s && li.dataset.series !== s; }});
        document.querySelectorAll('.archive .yr').forEach(function (y) {{ y.hidden = !y.querySelector('li:not([hidden])'); }});
      }});
    }});
  </script>"""
    return _page(f"{BLOG_TITLE} — {SITE_TITLE}", BLOG_TAGLINE, body, base + "/blog/", index_on=True)


def _absolute(html_text: str, base: str) -> str:
    """Site-relative links and pictures made absolute, for readers that are not on the site."""
    return re.sub(r'((?:src|href)=")/(?!/)', lambda m: m.group(1) + base + "/", html_text)


def render_feed(posts: list[dict], base: str) -> str:
    def rfc(d):
        try:
            return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).strftime("%a, %d %b %Y 00:00:00 +0000")
        except ValueError:
            return d
    items = []
    for p in posts:
        items.append(f"""  <item>
    <title>{html.escape(p['title'])}</title>
    <link>{base}{post_url(p)}</link>
    <guid isPermaLink="true">{base}{post_url(p)}</guid>
    <pubDate>{rfc(p['date'])}</pubDate>
    <description>{html.escape(p['summary'])}</description>
    <content:encoded><![CDATA[{_absolute(render_markdown(p['body_md']), base)}]]></content:encoded>
  </item>""")
    # Deterministic: the newest post's date, not "now". The installer rebuilds the blog
    # on the server, and a changing stamp would dirty a tracked file on every deploy.
    now = rfc(posts[0]["date"]) if posts else "Thu, 01 Jan 2026 00:00:00 +0000"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>{SITE_TITLE} — {BLOG_TITLE}</title>
  <link>{base}/blog/</link>
  <atom:link href="{base}/blog/feed.xml" rel="self" type="application/rss+xml"/>
  <description>{html.escape(BLOG_TAGLINE)}</description>
  <language>en</language>
  <lastBuildDate>{now}</lastBuildDate>
{chr(10).join(items)}
</channel>
</rss>
"""


def render_landing_block(posts: list[dict]) -> str:
    """The 'Field notes' block on the homepage (paper theme): the latest post as the
    feature article, the next two as list rows. Markup matches landing-index.html."""
    if not posts:
        return '<p class="lede">First study coming soon.</p>'
    p = posts[0]
    meta = " · ".join(x for x in ["Latest", html.escape(p["series"]), html.escape(nice_date(p["date"])),
                                  f"{p['minutes']} min read"] if x)
    out = [f'<article class="feature">'
           f'<div><p class="label">{meta}</p><h3>{html.escape(p["title"])}</h3>'
           f'<p class="lede">{html.escape(p["summary"])}</p>'
           f'<div class="btns"><a class="link" href="{post_url(p)}">Read the study</a>'
           f'<a class="link" href="/blog/">All field notes</a><a class="link" href="/blog/feed.xml">RSS</a></div></div>'
           f'<a class="ph" href="{post_url(p)}" aria-label="{html.escape(p["title"], quote=True)}">{feature_img(p)}</a></article>']
    rest = posts[1:3]
    if rest:
        # Two grid cells per row (paper.css .list li): the date, then the title and summary together.
        rows = "".join(f'<li><span>{html.escape(nice_date(q["date"]))}</span><div>'
                       f'<a href="{post_url(q)}" style="text-decoration:none">{html.escape(q["title"])}</a>'
                       f'{(" — " + html.escape(q["summary"])) if q["summary"] else ""}</div></li>' for q in rest)
        out.append(f'<ul class="list dated" style="margin-top:2rem">{rows}</ul>')
    return "\n".join(out)


def update_landing(posts: list[dict], landing: Path = LANDING) -> bool:
    if not landing.exists():
        return False
    txt = landing.read_text(encoding="utf-8")
    start, end = "<!-- blog:latest -->", "<!-- /blog:latest -->"
    a, b = txt.find(start), txt.find(end)
    if a == -1 or b == -1 or b < a:
        return False
    new = txt[:a + len(start)] + "\n" + render_landing_block(posts) + "\n      " + txt[b:]
    if new != txt:
        landing.write_text(new, encoding="utf-8")
    return True


def load_posts(src: Path, include_drafts: bool = False, today: str | None = None) -> list[dict]:
    """Published posts, newest first. A post dated after `today` is scheduled: it stays off every
    page, the feed and the homepage until its date (a daily timer on the server rebuilds the blog,
    so it appears that morning without a deploy). --drafts shows drafts and scheduled posts."""
    today = today or date.today().isoformat()
    posts = [parse_post(p) for p in sorted(src.glob("*.md"))]
    posts = [p for p in posts if include_drafts or (not p["draft"] and p["date"] <= today)]
    posts.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)
    return posts


def build(src: Path = POSTS, out: Path = OUT, base: str = "https://glassdatabase.org",
          landing: Path | None = LANDING, include_drafts: bool = False, prune: bool = False,
          today: str | None = None) -> dict:
    base = base.rstrip("/")
    posts = load_posts(src, include_drafts, today)
    out.mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(posts):
        nxt = posts[i - 1] if i > 0 else None          # newer
        prev = posts[i + 1] if i + 1 < len(posts) else None  # older
        (out / f"{p['slug']}.html").write_text(render_post(p, prev, nxt, base, posts), encoding="utf-8")
    (out / "index.html").write_text(render_index(posts, base), encoding="utf-8")
    (out / "feed.xml").write_text(render_feed(posts, base), encoding="utf-8")
    listing = [{k: p[k] for k in ("slug", "title", "date", "author", "series", "summary", "tags", "minutes")}
               | {"url": post_url(p)} for p in posts]
    (out / "posts.json").write_text(json.dumps(listing, indent=2, ensure_ascii=False), encoding="utf-8")
    landed = update_landing(posts, landing) if landing else False
    removed = []
    if prune:  # a post taken down (draft, rescheduled, deleted) must not stay reachable by its URL
        keep = {f"{p['slug']}.html" for p in posts} | {"index.html"}
        for f in sorted(out.glob("*.html")):
            if f.name not in keep:
                f.unlink()
                removed.append(f.stem)
    return {"posts": len(posts), "out": str(out), "landing_updated": landed,
            "slugs": [p["slug"] for p in posts], "removed": removed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Render the blog (Markdown -> static pages).")
    ap.add_argument("--src", default=str(POSTS))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--base", default="https://glassdatabase.org", help="public origin for canonical URLs + feed")
    ap.add_argument("--landing", default=str(LANDING), help="homepage to refresh (or 'none')")
    ap.add_argument("--drafts", action="store_true", help="include drafts and posts scheduled for a later date")
    ap.add_argument("--prune", action="store_true", help="delete pages in --out for posts no longer published")
    ap.add_argument("--today", help="publish as if it were this date (YYYY-MM-DD); default today")
    a = ap.parse_args(argv)
    r = build(Path(a.src), Path(a.out), a.base, None if a.landing == "none" else Path(a.landing), a.drafts,
              a.prune, a.today)
    print(f"blog: {r['posts']} post(s) -> {r['out']}  (homepage block {'updated' if r['landing_updated'] else 'not touched'})")
    for s in r["slugs"]:
        print("  -", s)
    for s in r["removed"]:
        print("  x", s, "(no longer published; page removed)")
    held = [p for p in load_posts(Path(a.src), True) if not p["draft"] and p["date"] > (a.today or date.today().isoformat())]
    for p in held:
        print(f"  … {p['slug']} scheduled for {p['date']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
