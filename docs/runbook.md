# PropDeDupe Runbook

Operational reference: how to run everything, and what the failures
we've actually hit mean. Update this when something new bites.

## Refreshing data (manual)

Both sources block datacenter IPs (Property24 since July, BuyRentKenya
since 2 Sep, see ADR 0010), so nothing scrapes from CI. The schedules in
`.github/workflows/refresh.yml` are commented out and scraping runs from a
laptop on a home connection.

1. Scrape, hash and stale-check. Overnight; keep the lid open.

   ```bash
   set -o pipefail
   LOG=logs/refresh-$(date +%Y%m%d-%H%M).log
   caffeinate -is python -u -m scripts.refresh --scrape --hashes --stale \
       --sources p24 2>&1 | tee "$LOG"
   echo "exit=$? finished $(date)" | tee -a "$LOG"
   ```

   `-is`, not `-i`: `-s` also blocks system sleep while on mains power.
   A dropped connection kills the hash stage (happened on 30 Sep).
   Deliberately not `--all`, so the site doesn't change while nobody is
   watching. Rent is capped at 1,500 pages by default (free-tier disk, see
   "Disk quota" below); `--rent-max-pages 0` lifts it, only on a paid tier.

2. Check the log before going further:

   ```bash
   grep -E "exit=|SKIPPING|complete=|FAILURE|Forbidden|→ stale" "$LOG" | tail -30
   ```

   Also check the price fill rate for listings seen today. P24 prices
   once went NULL for eleven days without anything failing.

3. Only if that looks sane, rebuild (watch it; property pages 404 for
   the ~90 minutes it runs, see "Known gaps" below):

   ```bash
   caffeinate -is python -u -m scripts.persist_dedup 2>&1 | tee logs/rebuild-$(date +%Y%m%d-%H%M).log
   ```

4. Vacuum the rebuilt tables, one statement at a time in the SQL editor:

   ```sql
   vacuum (analyze) properties;
   vacuum (analyze) matches;
   vacuum (analyze) slug_snapshot;
   ```

   The rebuild deletes and rewrites all three, so each run leaves about
   60 MB of dead rows. Vacuuming makes that reusable by the next rebuild;
   skip it and the next run grows the database instead. `listings` is too
   big for the editor's timeout; autovacuum handles it.

5. Refresh the precomputed page stats, one statement at a time:

   ```sql
   refresh materialized view suburb_stats;
   ```
   ```sql
   refresh materialized view suburb_adverts;
   ```

   `suburb_stats` (counts, medians, price bands) feeds every suburb page,
   the suburb index, the sitemap and the homepage links; `suburb_adverts`
   (~30s) feeds "1,100 adverts, 36% repeats" and the homepage trust
   numbers. Skipped, both stay one build behind. Both were made
   materialized on 22 Dec 2026 because recomputing them per page view
   took 5-15 s. The web app also caches homepage aggregates for 10 min.

Before step 3, check DB size (Supabase dashboard, or
`select pg_size_pretty(pg_database_size(current_database()));`). The
rebuild needs headroom; above ~420 MB of 500, trim first.

If a run dies after scraping, resume with `--hashes`, then
`--stale --sources <what that run scraped> --categories <what COMPLETED>
--stale-cutoff "<'Run started' line from that log>"`. Check the log for
`complete=True`: rent is capped and never completes, so `--categories` is
almost always `sale`. Never a bare `--stale` (see below); the script now
refuses one without `--sources` and `--categories`.

The rebuild checks its inputs before clearing anything and refuses to
start if more than 5% of active listings have no image or no hash, or
more than 10% have no price. "ABORTED before clearing anything" means the
live site is untouched: finish `--hashes`, or find the parser problem.
`--force` overrides it, only when you know why the numbers look wrong.

## Regular operations

```bash
# Full cycle in one go (scrape → hashes → stale → dedup). Hours.
# Rent cap (1500 pages) applies by default.
caffeinate -is python -u -m scripts.refresh --all --sources p24 2>&1 | tee logs/refresh.log

# Read-only preflight / post-run sanity
python -m scripts.refresh --check

# Smoke-test parsers after site changes (never runs stale pass)
python -m scripts.refresh --scrape --max-pages 3

# Dedup rebuild only (re-runnable, clears + rebuilds matches/properties)
caffeinate -is python -u -m scripts.persist_dedup 2>&1 | tee logs/persist.log

# Resume a rebuild that died during singletons
python -m scripts.persist_dedup --singletons-only
# ...then clean orphaned properties in SQL Editor:
# delete from properties p where not exists
#   (select 1 from listings l where l.property_id = p.id);

# Intra-source candidate histogram (read-only)
python -m scripts.intra_source_match

# Web app
uvicorn backend.api.main:app --reload --port 8000
# Admin queue: /admin/review?key=<ADMIN_API_KEY>&scope=intra
# Swagger:     /docs        Tests: pytest tests/test_web.py

# One-off backfills (re-runnable)
python -m scripts.backfill_suburbs
```

## SQL files (backend/db/): run once each in Supabase SQL Editor
| file | provides |
|------|----------|
| `refresh_support.sql` | status backfill/default/check, price_history trigger + baseline |
| `slug_support.sql` | slug column, property_slugs redirects, link_listings RPC, grants |
| `price_range.sql` | price_min/max + backfill |
| `property_first_seen.sql` | crawl stamp + backfill |
| `review_decisions.sql` | durable merge/dismiss decisions |
| `matches_scope.sql` | cross/intra scope on matches |
| `seo_support.sql` | suburb column, suburb_stats view |
| `hash_invalidation.sql` | null hashes when a cover photo URL changes |
| `rental_support.sql` | category columns (sale/rent partition), per-category suburb_stats |
| `admin_stats.sql` | dedup_stats + most_duplicated views, hide_generic_images() |
| `hash_backfill_index.sql` | partial index so the hash backfill query doesn't time out |
| `shortlist_requests.sql` | /find shortlist requests table (RLS on, service_role only) |
| `suburb_adverts.sql` | materialized advert/home counts per segment (refresh after each rebuild) |
| `suburb_stats_matview.sql` | suburb_stats as a materialized view (refresh after each rebuild) |

All idempotent. VACUUM statements must run as single statements (the
editor wraps multi-statement queries in a transaction).

## Failure modes seen in the wild

**`statement timeout` (57014)**: bulk UPDATE/DELETE too slow, usually
after table bloat from repeated full-table rewrites. Fixed globally:
`alter role service_role set statement_timeout = '10min'`. If rebuilds
slow down again: `vacuum (analyze) listings;` (single statement).

**`ConnectionTerminated / GOAWAY`**: Supabase's proxy closes an HTTP/2
connection after ~10k requests. Handled: `with_retry`
(`backend/db/client.py`) reconnects, and the link_listings RPC cut
per-run request count ~100×. If seen elsewhere, wrap the call in
`with_retry`. Only wrap idempotent calls (upserts, keyed updates, selects).

**`APIError` 502 / 503 / 504 from Cloudflare** (e.g. `JSON could not be
generated`, `upstream request timeout`): the gateway in front of
PostgREST failed, so it arrives as a postgrest `APIError`, not an httpx
error, and the old retry let it through. A 502 killed the P24 sale scrape
at page 252 on 3 Nov 2026. `with_retry` now retries these too; the scrape
save, the category lookup and every hash-stage call are wrapped. A crash
mid-scrape now prints `FAILURE: scrape crashed part-way`: pages before it
are saved, re-run that source.

A 504 that keeps coming back is a slow query, not a blip. On 4 Nov the
hash backfill's "unhashed rows, by id" select timed out because it had
no index and 45k new rows sat behind 90k hashed ones. Fixed by
`hash_backfill_index.sql`. Retrying a slow query just times out again:
find the query, add the index.

**Disk quota (free tier, 500 MB)**: on 4 Nov 2026 a run without the rent
cap scraped all 4,370 rent pages (91,725 listings, +45k new) and took the
DB to 427 MB. The cap is now the default so that can't happen by
forgetting a flag. Trimmed by deleting rent rows first seen after the
scraper passed page 1500 (timestamp from the log), their price_history
first, after checking nothing in matches / review_decisions / property
links pointed at them; then `vacuum (analyze) listings;` and the same for
price_history. Plain VACUUM makes the space reusable but
`pg_database_size` stays the same; that's expected. Don't run
VACUUM FULL near the quota: it rewrites the table and needs room for a
second copy.

**`permission denied for table X` (42501)**: new table missing grants.
`grant select, insert, update, delete on public.X to service_role;`
Every new table/view needs this in its SQL file.

**Admin key 401 after editing `.env`**: dotenv loads at process start;
`--reload` watches .py files only. Restart uvicorn. Also URL-encode the
key (`urllib.parse.quote`) if it has special characters.

**Silent rebuild failure**: a crashed persist run leaves the site
serving stale or zero properties with no obvious symptom. Always check
the log tail + `--check` after a run.

**Scrape looks broken (0 listings/page)**: site markup changed. Parser
fix required; the stale-pass guard (<50% of active count) protects the
DB meanwhile.

**Pagination never ends (404s to the page cap)**: sites differ in
end-of-listing behaviour: P24 serves empty pages, BRK 404s. Both
scrapers stop on 2 empty pages OR 3 consecutive failures.

**`chk_status` / check-constraint violation on a rarely-written value**:
a legacy constraint predating the pipeline didn't allow 'delisted';
it only fired on the first run old enough to delist anything.
Constraints on legacy columns fire on FIRST WRITE of a new value, not
at deploy time: test rare transitions early.

**`.env` silently overriding a fix in `config.py`**: the User-Agent
contact and the request delay were corrected in `config.py` on 2 Sep,
but a local `.env` copied from an old `.env.example` still set both, and
`os.getenv` prefers the environment. Local scrapes kept sending a
placeholder contact at a 2s delay until November. When changing a
default, check `.env` too, or print `config.USER_AGENT` before a run.

**`FieldCollapse` / `ParserOutOfDate` during a P24 scrape**: the source
markup changed and a field stopped parsing. Two layers catch it before
anything is written: a page where no listing has an image or a price
(`check_field_coverage`), and a page where at least 25% of listings
already in the DB come back without a field they had (`save.py`). The
category stops and is marked crashed (never complete, so no stale pass,
and `--all` skips the rebuild). Fix the selector in `property24.py`, add
a test from a real tile (`tests/test_p24_fields.py`), rescrape. Isolated
missing fields don't stop a run: url, title, location, address, image,
beds and baths keep their stored value rather than going NULL.
History: prices NULLed in August (37k), images in November (26k).

**Hash stage stopped: "transient failures in a row"**: the network
dropped. Images that failed transiently are left unhashed, not marked
gone; rerun `--hashes`. Only 404/403 or an unreadable file marks an
image unfetchable (`image_phash = ''`), which is permanent.

**Resuming a crashed run's --stale stage**: NEVER bare `--stale`: the
cutoff defaults to the new invocation's start time and mass-stales
everything scraped before it. Pass the original run's timestamp:
`--stale-cutoff "<'Run started' line from the crashed log>"`.
Also pass `--sources` matching what that run scraped (now enforced). On
4 Nov 2026 a P24-only run resumed without it and staled all 12,252
active BRK listings, because BRK hadn't been scraped since 2 Sep.

## Invariants (do not violate casually)
- Python + SQL cluster_key formulas byte-identical.
- `.order("id")` before `.range()` on every paginated fetch.
- Anything that must survive a rebuild is keyed to listings (ADR 0003).
- New properties columns must be written by ALL THREE persist steps
  (cross-source, clusters, singletons) plus a backfill for the current
  build.
- price NULL for POA, never 0.
- Intra auto-merge cut (0.10) changes only with a new audit (ADR 0005).

## Known gaps
- `persist_dedup` clears before it rebuilds, so the site serves nothing
  while it runs and stays empty if it crashes. Build-then-swap would fix
  this; not done yet.
- Field checks are per page only. P24 pages where every listing lacks a
  cover image or a price now raise `ParserOutOfDate` before saving
  (`check_field_coverage`, added after the 24 Nov image incident). There
  is still no run-level fill-rate report, and BRK has no equivalent.
- ADR 0009 (collapse development listings) is decided but not built.

## Google Ads conversion tracking

Set `GOOGLE_ADS_CONVERSION` in Render to the `send_to` value from Google
Ads (`AW-.../label`). Unset or malformed, no Google script is rendered.
The conversion fires on `/find/thanks` only after a stored request.
