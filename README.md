# notatnik-it

Zbiór artykułów o IT po polsku, publikowany na GitHub Pages: https://tdopierala.github.io/pages-test/

## Jak to działa

```
content/       artykuły: *.md (Markdown) albo *.html (gotowy fragment HTML)
templates/     szablony stron (układ, artykuł, karta, strona główna)
static/        pliki kopiowane bez zmian (CSS, JS, favicon)
build.py       generator: content/ + templates/ + static/ -> _site/
```

Przy każdym pushu na `main` workflow `.github/workflows/pages.yml` instaluje zależności, uruchamia `build.py` i publikuje katalog `_site/`. Katalog `_site/` nie trafia do repozytorium.

## Nowy artykuł

Utwórz `content/<adres>.md`, np. `content/dns-od-podstaw.md` → strona `dns-od-podstaw.html`. Plik zaczyna się nagłówkiem:

```markdown
---
title: DNS od podstaw
description: Jedno-dwa zdania widoczne na liście artykułów i pod tytułem.
date: 2026-12-20
tags: sieci, dns
kind: Własny artykuł
---

Treść w Markdownie…
```

Obsługiwane są tabele, bloki kodu z podświetlaniem składni (```` ```python ````, `lua`, `nginx`, `http`, `bash`…) i callouty w stylu Obsidiana:

```markdown
> [!tip] Tytuł
> Treść wskazówki.
```

Typy calloutów: `info`, `note`, `tip`, `warning`, `example`, `danger`. Spis treści powstaje automatycznie z nagłówków `##` i `###`. Linki `[[wiki]]` z Obsidiana nie są obsługiwane: build przerwie się z błędem.

Tłumaczenia cudzych tekstów publikuj tylko wtedy, gdy licencja na to pozwala (np. CC BY-SA), i podawaj źródło i licencję w treści.

## Podgląd lokalny (Git Bash)

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
.venv/Scripts/python build.py && python -m http.server 8000 --directory _site
```

Strona będzie pod adresem http://localhost:8000/.
