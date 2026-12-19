# The Latent Times

A broadsheet-style AI news front page for the **TRMNL X** (1040×780 CSS px, 16 grays).

```
 RSS/Atom feeds ──► GitHub Action (hourly) ──► docs/news.json (~6 KB) ──► TRMNL polls ──► full.liquid
 OpenAI, Google,     build_news.py: fetch,       lead, 2 seconds,          refresh 60 min
 DeepMind, MSFT,     filter to AI, dedupe,       4 sections × 3,
 TechCrunch, Verge,  cluster same story across   page-one list,
 Ars, MIT TR, HN,    outlets, rank, trim         in-brief ticker
 AWS, Databricks,
 Snowflake, HF, arXiv
```

Why an aggregator instead of pointing TRMNL straight at the feeds: several vendor feeds are huge
(OpenAI's is ~900 KB, AWS ML ~680 KB), and ranking "top" stories needs cross-source clustering, which
Liquid can't do. The script is standard-library Python only.

## Ranking

- **Recency** – 20-hour half-life; nothing older than 72 h.
- **Source weight** – per feed in `aggregator/sources.json` (labs and major tech press highest, arXiv lowest).
- **Coverage** – stories that several outlets cover are clustered by headline similarity; each extra outlet adds +45 %.
- **Keywords** – boosts for launches, frontier model names, major labs, funding/M&A, lawsuits/regulation; penalties for
  sponsored posts, roundups, how-tos.
- **Sections** – each feed has a default section; keyword rules move policy/funding stories to *Industry & Policy*,
  open-weights/papers to *Open Source & Research*, platform stories to *Enterprise & Data*.

## Setup (about 10 minutes)

1. **Create a public GitHub repo** named `latent-times` and push this folder to it.
2. **Actions → "Print the edition" → Run workflow** once. Confirm `docs/news.json` was committed.
   It then runs every hour at :17.
3. **TRMNL → Plugins → Private Plugin → Import** and upload `latent-times-trmnl-plugin.zip`
   *after* editing `settings.yml` so `polling_url` uses your GitHub username.
   (Or create it by hand: Strategy = Polling, URL =
   `https://raw.githubusercontent.com/<you>/latent-times/main/docs/news.json`, then paste `full.liquid` into the
   **Full** tab of the markup editor.)
4. **Force Refresh**, check the preview, add it to your TRMNL X playlist.

**Private repo?** Point the polling URL at
`https://api.github.com/repos/<you>/latent-times/contents/docs/news.json` and set Polling Headers to
`authorization=Bearer <fine-grained PAT with Contents:read>&accept=application/vnd.github.raw+json`.

## Customising

| Want to… | Change |
|---|---|
| Add/remove a source | `aggregator/sources.json` (bad or dead feeds are skipped, never fatal) |
| Time zone on the folio | `--tz` in `.github/workflows/print-edition.yml` |
| Different section names | `sections` in `sources.json` (keys must stay `labs/industry/enterprise/research`, or update `SECTION_RULES`) |
| Tune what counts as "top" | `BOOST`, `PENALTY`, `HALF_LIFE_HOURS` in `build_news.py` |
| Rename the paper | `.mast` text in `full.liquid` |

## Local test

```bash
python aggregator/build_news.py --out /tmp/news.json
# preview at device resolution (needs python-liquid + playwright):
python tools/preview.py trmnl-plugin/full.liquid /tmp/news.json preview.png <dir-with-woff2-fonts>
```

## Notes

- Fonts (UnifrakturMaguntia masthead, Playfair Display headlines, Libre Caslon body) load from Google Fonts with
  Georgia/serif fallbacks, so it still reads as a newspaper if the renderer can't fetch them.
- Full layout only. Half/quadrant mashup slots would need their own templates.
- Anthropic has no public RSS feed; its news reaches the paper through TechCrunch, The Verge, Ars and Hacker News.
