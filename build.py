"""Buduje stronę z artykułami: content/*.md|*.html + static/ -> _site/.

Każdy plik w content/ zaczyna się nagłówkiem:

    ---
    title: Tytuł
    description: Jedno-dwa zdania na listę artykułów.
    date: 2026-12-17
    tags: sieci, api
    kind: Własny artykuł        (albo np. „Tłumaczenie · CC BY-SA 4.0”)
    ---

Pliki .md są renderowane (CommonMark + tabele, callouty Obsidiana
„> [!typ] Tytuł”, podświetlanie składni Pygments). Pliki .html są
wstawiane bez zmian. Nazwa pliku to adres strony: rate-limiting.md ->
rate-limiting.html.

Użycie:  python build.py
"""

from __future__ import annotations

import html
import math
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from string import Template

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

ROOT = Path(__file__).parent
CONTENT = ROOT / "content"
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"
OUT = ROOT / "_site"

SITE_NAME = "notatnik-it"
REPO_URL = "https://github.com/tdopierala/pages-test"

MONTHS = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca",
          "sierpnia", "września", "października", "listopada", "grudnia"]
CALLOUT_TITLES = {"info": "Informacja", "note": "Uwaga", "tip": "Wskazówka",
                  "warning": "Ostrzeżenie", "example": "Przykład", "danger": "Niebezpieczeństwo"}
LANG_LABELS = {"text": "", "python": "Python", "lua": "Lua", "nginx": "nginx",
               "http": "HTTP", "bash": "bash", "js": "JavaScript", "sql": "SQL"}


@dataclass
class Article:
    slug: str
    title: str
    description: str
    date: date
    tags: list[str]
    kind: str
    body: str
    toc: list[tuple[int, str, str]] = field(default_factory=list)
    minutes: int = 1


# ---------- Markdown ----------

def _highlight(code: str, lang: str, _attrs) -> str:
    if not lang or lang == "text":
        return ""  # markdown-it sam zrobi escape
    try:
        lexer = get_lexer_by_name(lang)
    except ClassNotFound:
        return ""
    return highlight(code, lexer, HtmlFormatter(nowrap=True))


MD = MarkdownIt("commonmark", {"html": True, "highlight": _highlight}).enable("table")


def _callouts(body: str) -> str:
    def repl(m: re.Match) -> str:
        inner = m.group(1)
        head = re.match(r"\s*<p>\[!(\w+)\][ \t]*([^\n<]*)\n?", inner)
        if not head:
            return m.group(0)
        kind = head.group(1).lower()
        title = head.group(2).strip() or CALLOUT_TITLES.get(kind, kind.capitalize())
        rest = inner[head.end():]
        rest = "<p>" + rest if not rest.lstrip().startswith("<") else rest
        rest = rest.replace("<p></p>", "")
        return (f'<aside class="callout callout-{kind}">'
                f'<p class="callout-title">{title}</p>{rest}</aside>')
    return re.sub(r"<blockquote>(.*?)</blockquote>", repl, body, flags=re.S)


def _code_frames(body: str) -> str:
    def repl(m: re.Match) -> str:
        lang = m.group(1) or "text"
        label = LANG_LABELS.get(lang, lang)
        return (f'<figure class="code" data-lang="{lang}"><div class="code-bar">'
                f'<span>{label}</span><button type="button" class="copy">Kopiuj</button></div>'
                f'<pre><code class="language-{lang}">')
    body = re.sub(r'<pre><code(?: class="language-([\w-]+)")?>', repl, body)
    return body.replace("</code></pre>", "</code></pre></figure>")


def render_markdown(text: str) -> str:
    if "[[" in text:
        sys.exit("Błąd: w Markdownie zostały linki [[wiki]] z Obsidiana.")
    body = MD.render(text)
    body = _callouts(body)
    body = _code_frames(body)
    body = body.replace("<table>", '<div class="table"><table>').replace("</table>", "</table></div>")
    return body


# ---------- wspólne ----------

PL = str.maketrans("ąćęłńóśźż", "acelnoszz")


def slugify(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", html.unescape(text)).lower().translate(PL)
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def add_heading_ids(body: str) -> tuple[str, list[tuple[int, str, str]]]:
    toc, used = [], set()

    def repl(m: re.Match) -> str:
        level, inner = int(m.group(1)), m.group(2)
        base = slugify(inner) or "sekcja"
        slug, n = base, 2
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        toc.append((level, slug, re.sub(r"<[^>]+>", "", inner)))
        return (f'<h{level} id="{slug}">{inner}'
                f'<a class="anchor" href="#{slug}" aria-label="Link do sekcji">#</a></h{level}>')

    body = re.sub(r"<h([23])>(.*?)</h\1>", repl, body, flags=re.S)
    return body, toc


def reading_minutes(body: str) -> int:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.S)
    words = len(re.sub(r"<[^>]+>", " ", text).split())
    return max(1, math.ceil(words / 200))


def parse(path: Path) -> Article:
    raw = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", raw, re.S)
    if not m:
        sys.exit(f"Błąd: {path.name} nie ma nagłówka --- ... ---")
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    text = raw[m.end():]
    body = render_markdown(text) if path.suffix == ".md" else text
    body, toc = add_heading_ids(body)
    return Article(
        slug=path.stem,
        title=meta["title"],
        description=meta.get("description", ""),
        date=date.fromisoformat(meta["date"]),
        tags=[t.strip() for t in meta.get("tags", "").split(",") if t.strip()],
        kind=meta.get("kind", "Artykuł"),
        body=body,
        toc=toc,
        minutes=reading_minutes(body),
    )


def fmt_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def tags_html(tags: list[str]) -> str:
    return "".join(f'<li class="tag">#{html.escape(t)}</li>' for t in tags)


def toc_html(toc: list[tuple[int, str, str]]) -> str:
    if len(toc) < 3:
        return ""
    items = "".join(f'<li class="toc-l{lvl}"><a href="#{slug}">{html.escape(text)}</a></li>'
                    for lvl, slug, text in toc)
    return f'<nav class="toc" aria-label="Spis treści"><p class="toc-title">Spis treści</p><ol>{items}</ol></nav>'


def pygments_css() -> str:
    def tokens_only(style: str) -> str:
        css = HtmlFormatter(style=style).get_style_defs(".code pre")
        # tylko kolory tokenów; tło, numery linii i .hll ustawia style.css
        return "\n".join(line for line in css.splitlines()
                         if line.startswith(".code pre .") and not line.startswith(".code pre .hll"))

    return ("/* wygenerowane przez build.py z Pygments */\n" + tokens_only("friendly")
            + "\n@media (prefers-color-scheme: dark) {\n" + tokens_only("github-dark") + "\n}\n")


def main() -> None:
    articles = sorted((parse(p) for p in CONTENT.iterdir() if p.suffix in (".md", ".html")),
                      key=lambda a: (a.date, a.title), reverse=True)
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(STATIC, OUT)
    (OUT / "assets" / "pygments.css").write_text(pygments_css(), encoding="utf-8")

    base = Template((TEMPLATES / "base.html").read_text(encoding="utf-8"))
    article_t = Template((TEMPLATES / "article.html").read_text(encoding="utf-8"))
    card_t = Template((TEMPLATES / "card.html").read_text(encoding="utf-8"))
    index_t = Template((TEMPLATES / "index.html").read_text(encoding="utf-8"))
    common = {"site": SITE_NAME, "repo": REPO_URL, "year": date.today().year}

    for a in articles:
        content = article_t.substitute(
            title=html.escape(a.title), description=html.escape(a.description),
            date_iso=a.date.isoformat(), date=fmt_date(a.date), minutes=a.minutes,
            kind=html.escape(a.kind), tags=tags_html(a.tags), toc=toc_html(a.toc),
            body=a.body, has_toc="has-toc" if toc_html(a.toc) else "")
        page = base.substitute(common, page_title=html.escape(f"{a.title} · {SITE_NAME}"),
                               meta_description=html.escape(a.description), content=content)
        (OUT / f"{a.slug}.html").write_text(page, encoding="utf-8")
        print(f"  {a.slug}.html  ({a.minutes} min)")

    cards = "".join(card_t.substitute(
        slug=a.slug, title=html.escape(a.title), description=html.escape(a.description),
        date_iso=a.date.isoformat(), date=fmt_date(a.date), minutes=a.minutes,
        kind=html.escape(a.kind), tags=tags_html(a.tags),
        tag_data=html.escape(" ".join(a.tags))) for a in articles)
    all_tags = sorted({t for a in articles for t in a.tags})
    filters = "".join(f'<button type="button" class="filter" data-tag="{html.escape(t)}">#{html.escape(t)}</button>'
                      for t in all_tags)
    content = index_t.substitute(cards=cards, filters=filters, count=len(articles))
    page = base.substitute(common, page_title=f"{SITE_NAME} · artykuły o IT po polsku",
                           meta_description="Artykuły o programowaniu, sieciach i systemach, po polsku.",
                           content=content)
    (OUT / "index.html").write_text(page, encoding="utf-8")
    print(f"Gotowe: {len(articles)} artykuły -> {OUT}")


if __name__ == "__main__":
    main()
