#!/usr/bin/env python3
"""Fetch external species data (GBIF, IUCN, OpenAlex, Wikipedia) and write four
per-source cache CSVs plus one full merged table; optionally rebuild the range-size
table from the IUCN range polygons.

Reads ``Hill_2025/SportHuntingDataset_Oct6.csv`` and writes (overwriting):

    data/external_data/gbif_cache.csv
    data/external_data/iucn_cache.csv
    data/external_data/openalex_cache.csv
    data/external_data/wiki_cache.csv
    data/external_data/range_sizes_hunting.csv   (only with --range-shapefiles)
    data/SportHuntingDataset_with_external.csv   (full merged table)

The four caches are keyed on the unique ``PhylogenyName`` values and written
incrementally (flushed after every species), so a crash or Ctrl-C leaves
partial-but-valid caches behind. The full table is built once at the end by
joining all four caches -- plus the range-size table (``range_sizes_hunting.csv``;
contributes ``matched_name`` / ``area_km2`` / ``introduced``) -- onto EVERY row of
the SportHunting dataset by ``PhylogenyName``. Every base row and column is kept
and all external columns are appended; nothing is dropped. Rows with no match
(including blank ``PhylogenyName``) keep their base columns with blank external
columns.

``--range-shapefiles DIR`` rebuilds the range-size table from the IUCN mammal
shapefiles (needs geopandas); otherwise the existing table is used.

Usage:
    IUCN_TOKEN=<your-token> CONTACT_EMAIL=<your-address> python fetch_external_data.py \\
        [--workers N] [--full-out PATH] [--range-csv PATH] [--range-shapefiles DIR] \\
        [--resume] [--skip-openalex] [--refill-openalex] [--rebuild-full]

Without ``IUCN_TOKEN`` the IUCN columns are written as blanks.
With ``--workers N`` (default 8) up to N species are processed in parallel.
With ``--resume`` the existing caches are kept and only species missing from them
are (re)fetched -- use it to continue an interrupted or rate-limited run.
OpenAlex now enforces a small daily budget; once spent, calls 429 with a
multi-hour Retry-After. ``--skip-openalex`` leaves openalex_papers blank (to
finish the other sources fast), and ``--refill-openalex`` re-fetches ONLY the
blank openalex values (run it after the budget resets at midnight UTC).
Wikipedia requests are globally throttled (see WIKI_MIN_INTERVAL).
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent      # final/data/external_data
REPO_ROOT = HERE.parent.parent               # final/
SPECIES_CSV = REPO_ROOT / "Hill_2025" / "SportHuntingDataset_Oct6.csv"
SPECIES_COL = "PhylogenyName"

GBIF_OUT = HERE / "gbif_cache.csv"
IUCN_OUT = HERE / "iucn_cache.csv"
OPENALEX_OUT = HERE / "openalex_cache.csv"
WIKI_OUT = HERE / "wiki_cache.csv"

# Full merged table: every row and column of the SportHunting dataset plus all
# four sources' external columns, joined on PhylogenyName. Nothing dropped.
FULL_OUT = HERE.parent / "SportHuntingDataset_with_external.csv"

# Range-size table, left-joined into the full table on PhylogenyName.
RANGE_CSV = HERE / "range_sizes_hunting.csv"

# Cache schemas (single source of truth, shared by the cache writers and the full
# merged table). Each record-building function returns exactly these keys.
GBIF_FIELDS = [SPECIES_COL, "taxon_key", "gbif_count", "gbif_n_datasets",
               "gbif_n_countries"]
IUCN_FIELDS = [SPECIES_COL, "iucn_eoo_km2", "iucn_hunting_threat",
               "iucn_gen_length_yr", "iucn_red_list_code"]
OPENALEX_FIELDS = [SPECIES_COL, "openalex_papers"]
WIKI_FIELDS = [SPECIES_COL, "wiki_article", "wiki_match_type", "wiki_url",
               "wiki_views_annual"]
# External columns appended to the full table (every non-key column, in order).
EXTERNAL_FIELDS = [c for fields in (GBIF_FIELDS, IUCN_FIELDS, OPENALEX_FIELDS,
                                    WIKI_FIELDS) for c in fields if c != SPECIES_COL]
# Columns kept in the caches (to audit fuzzy / unmatched Wikipedia names) but NOT
# merged into the full table -- only wiki_views_annual is used downstream.
FULL_OMIT = ("wiki_article", "wiki_match_type", "wiki_url")

# Contact address for the APIs' polite pools (User-Agent and OpenAlex mailto).
# Read from the environment so that no personal address is stored in the code.
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "").strip()
USER_AGENT = "HillReplyExternalFetcher/1.0" + (f" ({CONTACT_EMAIL})" if CONTACT_EMAIL else "")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

IUCN_TOKEN = os.environ.get("IUCN_TOKEN", "").strip()
SKIP_OPENALEX = False     # set from --skip-openalex; when True, OpenAlex is skipped
DEFAULT_WORKERS = 8
# If a 429/5xx response asks us to wait longer than this many seconds, give up the
# call immediately instead of retrying. A multi-hour Retry-After (e.g. OpenAlex's
# daily-budget reset) means the data is simply unavailable now, so sleeping and
# retrying just stalls the whole run.
MAX_RETRY_WAIT = 120.0


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def load_base_table() -> tuple[list[str], list[dict]]:
    """Return (fieldnames, rows) for the full base dataset, preserving column
    order and EVERY row (nothing dropped). The source CSV is not strictly UTF-8
    (some MacRoman bytes); PhylogenyName itself is ASCII, so a permissive decode
    is fine."""
    with open(SPECIES_CSV, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        if SPECIES_COL not in fields:
            sys.exit(f"Column '{SPECIES_COL}' not in {SPECIES_CSV}")
        rows = list(reader)
    return fields, rows


def unique_species(rows: list[dict]) -> list[str]:
    """Distinct, non-blank PhylogenyName values, in first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for row in rows:
        name = (row.get(SPECIES_COL) or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def load_species() -> list[str]:
    return unique_species(load_base_table()[1])


def read_cache(path: Path) -> dict[str, dict]:
    """Read a cache CSV into {PhylogenyName: row}. Missing file -> empty dict."""
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            key = (row.get(SPECIES_COL) or "").strip()
            if key:
                out[key] = row
    return out


def read_join_table(path: Path) -> tuple[list[str], dict[str, dict]]:
    """Read a static join table into (extra_fields, {PhylogenyName: row}), where
    extra_fields are its non-key columns in file order. Missing file -> ([], {})."""
    if not path.exists():
        return [], {}
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        if SPECIES_COL not in fields:
            sys.exit(f"Column '{SPECIES_COL}' not in {path}")
        extra = [c for c in fields if c != SPECIES_COL]
        out: dict[str, dict] = {}
        for row in reader:
            key = (row.get(SPECIES_COL) or "").strip()
            if key:
                out[key] = row
    return extra, out


def write_full_csv(base_fields: list[str], base_rows: list[dict], full_out: Path,
                   range_csv: Path = RANGE_CSV) -> tuple[int, int, int]:
    """Join the four cache CSVs and the static range-size table onto every base
    row by PhylogenyName and write the full merged table. Returns
    (n_with_fetched_data, n_with_range_data, n_rows_total).

    Nothing is dropped: every base row and column is kept and the external columns
    are appended; rows with no match (including blank PhylogenyName) keep their
    base columns with blank external columns."""
    caches = [read_cache(p) for p in (GBIF_OUT, IUCN_OUT, OPENALEX_OUT, WIKI_OUT)]
    range_fields, range_tbl = read_join_table(range_csv)
    if not range_tbl:
        print(f"Note: range table {range_csv} not found; its columns "
              f"(e.g. area_km2) will be absent from the full table.",
              file=sys.stderr)

    # Columns appended after the base ones: cache external fields, then the range
    # table's own columns, skipping anything already present (dedup, keep order).
    appended: list[str] = []
    for c in EXTERNAL_FIELDS + range_fields:
        if c not in base_fields and c not in appended and c not in FULL_OMIT:
            appended.append(c)
    full_fields = list(base_fields) + appended

    n_fetched = n_range = 0
    with open(full_out, "w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=full_fields, extrasaction="ignore")
        writer.writeheader()
        for row in base_rows:
            sp = (row.get(SPECIES_COL) or "").strip()
            ext = {k: "" for k in appended}
            fetched = False
            for cache in caches:
                rec = cache.get(sp)
                if rec:
                    fetched = True
                    for k, v in rec.items():
                        if k in ext:
                            ext[k] = v
            rrec = range_tbl.get(sp)
            if rrec:
                n_range += 1
                for k, v in rrec.items():
                    if k in ext:
                        ext[k] = v
            merged = dict(row)
            merged.update(ext)
            writer.writerow(merged)
            if fetched:
                n_fetched += 1
    return n_fetched, n_range, len(base_rows)


def request_with_retry(url, params=None, retries=3, timeout=30, headers=None):
    """GET with retry/backoff on transient failures (network error, HTTP 429, or
    5xx), honoring any Retry-After header. Returns the final ``requests.Response``,
    or ``None`` if every attempt raised a network error. A definitive status
    (2xx/3xx, or a 4xx other than 429 -- including 404) returns immediately; the
    caller inspects ``resp.status_code`` itself. ``get_json`` wraps this for the
    common "parse JSON, any error is None" case; the Wikipedia code calls it
    directly so it can tell a real 404 (no data -> 0) from a transient failure."""
    delay = 1.0
    resp = None
    for attempt in range(retries):
        try:
            resp = SESSION.get(url, params=params, timeout=timeout, headers=headers)
        except requests.RequestException as e:
            if attempt == retries - 1:
                print(f"  ! request failed ({url}): {e}", file=sys.stderr)
                return None
            time.sleep(delay)
            delay *= 2
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            ra = resp.headers.get("Retry-After", "")
            wait = float(ra) if ra.strip().isdigit() else delay * 2
            if wait > MAX_RETRY_WAIT:
                return resp          # "come back in hours" -> give up now, not later
            time.sleep(min(wait, 60.0))
            delay *= 2
            continue
        return resp  # definitive: 2xx/3xx, or a 4xx other than 429 (incl. 404)
    return resp  # retries exhausted on 429/5xx; caller sees the last status


def get_json(url, params=None, retries=3, timeout=30, headers=None):
    """GET and parse JSON. Returns None on 404/other 4xx, persistent 429/5xx,
    network failure, or unparseable body (unchanged behaviour for all callers)."""
    resp = request_with_retry(url, params, retries, timeout, headers)
    if resp is None or resp.status_code >= 400:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def write_row(writer, fp, row):
    writer.writerow(row)
    fp.flush()


# ---------------------------------------------------------------------------
# GBIF
# ---------------------------------------------------------------------------
def gbif_record(species: str) -> dict:
    out = {
        "PhylogenyName": species,
        "taxon_key": "",
        "gbif_count": "",
        "gbif_n_datasets": "",
        "gbif_n_countries": "",
    }
    match = get_json("https://api.gbif.org/v1/species/match", {"name": species})
    if not match or not match.get("usageKey"):
        return out
    key = match["usageKey"]
    out["taxon_key"] = key

    base = "https://api.gbif.org/v1/occurrence/search"
    cnt = get_json(base, {"taxonKey": key, "limit": 0})
    if cnt is not None:
        out["gbif_count"] = cnt.get("count", "")

    ds = get_json(base, {"taxonKey": key, "limit": 0,
                         "facet": "datasetKey", "facetLimit": 1500})
    if ds and ds.get("facets"):
        out["gbif_n_datasets"] = len(ds["facets"][0].get("counts", []))

    co = get_json(base, {"taxonKey": key, "limit": 0,
                         "facet": "country", "facetLimit": 300})
    if co and co.get("facets"):
        out["gbif_n_countries"] = len(co["facets"][0].get("counts", []))
    return out


# ---------------------------------------------------------------------------
# IUCN Red List API v4
# ---------------------------------------------------------------------------
def _pick_latest(assessments: list[dict]) -> dict | None:
    if not assessments:
        return None
    def key(a):
        return (a.get("latest") is True, a.get("year_published") or "")
    return sorted(assessments, key=key, reverse=True)[0]


def iucn_record(species: str) -> dict:
    out = {
        "PhylogenyName": species,
        "iucn_eoo_km2": "",
        "iucn_hunting_threat": "",
        "iucn_gen_length_yr": "",
        "iucn_red_list_code": "",
    }
    if not IUCN_TOKEN:
        return out
    parts = species.split()
    if len(parts) < 2:
        return out
    genus, sp = parts[0], parts[1]
    headers = {"Authorization": f"Bearer {IUCN_TOKEN}"}

    tax = get_json(
        "https://api.iucnredlist.org/api/v4/taxa/scientific_name",
        {"genus_name": genus, "species_name": sp},
        headers=headers,
    )
    if not isinstance(tax, dict):
        return out
    assessments = tax.get("assessments") or []
    latest = _pick_latest(assessments)
    if not latest:
        return out
    assessment_id = latest.get("assessment_id") or latest.get("id")
    if not assessment_id:
        return out

    det = get_json(
        f"https://api.iucnredlist.org/api/v4/assessment/{assessment_id}",
        headers=headers,
    )
    if not isinstance(det, dict):
        return out

    rlc = det.get("red_list_category")
    if isinstance(rlc, dict):
        out["iucn_red_list_code"] = rlc.get("code") or rlc.get("category") or ""
    elif isinstance(rlc, str):
        out["iucn_red_list_code"] = rlc

    sup = det.get("supplementary_info") or {}
    out["iucn_eoo_km2"] = (
        sup.get("eoo_km2")
        or det.get("eoo_km2")
        or ""
    )
    out["iucn_gen_length_yr"] = (
        sup.get("generation_length")
        or det.get("generation_length")
        or ""
    )

    # hunting threat = any IUCN threat code starting with 5.1 (Hunting & collecting
    # terrestrial animals); flag as 1 if present, 0 if assessment has threats but
    # none in 5.1, blank if no threats block returned.
    threats = det.get("threats")
    if isinstance(threats, list):
        flag = 0
        for t in threats:
            if not isinstance(t, dict):
                continue
            code = str(t.get("code") or "")
            if code.startswith("5.1"):
                flag = 1
                break
        out["iucn_hunting_threat"] = flag

    return out


# ---------------------------------------------------------------------------
# OpenAlex
# ---------------------------------------------------------------------------
def openalex_record(species: str) -> dict:
    out = {"PhylogenyName": species, "openalex_papers": ""}
    if SKIP_OPENALEX:
        return out
    params = {"search": f'"{species}"', "per_page": 1}
    if CONTACT_EMAIL:
        params["mailto"] = CONTACT_EMAIL
    data = get_json("https://api.openalex.org/works", params)
    if data and isinstance(data.get("meta"), dict):
        out["openalex_papers"] = data["meta"].get("count", 0)
    return out


# ---------------------------------------------------------------------------
# Geographic range area (IUCN Mammals shapefiles, Red List version 2025-2)
# ---------------------------------------------------------------------------
RANGE_SHAPEFILES = ("MAMMALS_part1.shp", "MAMMALS_part2.shp")
RANGE_CRS = 8857                  # Equal Earth
RANGE_FIELDS = [SPECIES_COL, "matched_name", "area_km2", "introduced"]

# PhylogenyName -> IUCN name, where the two differ
RANGE_NAME_FIXES = {
    "Proteles cristata": "Proteles cristatus",
    "Neovison vison": "Neogale vison",
    "Nycticebus pygmaeus": "Xanthonycticebus pygmaeus",
    "Berylmys bowersi": "Berylmys bowersii",
    "Bunomys fratrorum": "Frateromys fratrorum",
    "Canis adustus": "Lupulella adustus",
    "Canis mesomelas": "Lupulella mesomelas",
    "Chinchilla lanigera": "Chinchilla laniger",
    "Dactylonax palpator": "Dactylopsila palpator",
    "Emballonura atrata": "Paremballonura atrata",
    "Eptesicus andinus": "Neoeptesicus andinus",
    "Limnogale mergulus": "Microgale mergulus",
    "Molossops aequatorianus": "Cabreramops aequatorianus",
    "Mustela frenata": "Neogale frenata",
    "Mustela africana": "Neogale africana",
    "Pseudomys fieldi": "Pseudomys gouldii",
    "Herpestes fuscus": "Urva fusca",
    "Herpestes brachyurus": "Urva brachyura",
    "Herpestes edwardsii": "Urva edwardsii",
    "Herpestes semitorquatus": "Urva semitorquata",
    "Herpestes javanicus": "Urva javanica",
    "Herpestes naso": "Xenogale naso",
    "Herpestes smithii": "Urva smithii",
    "Herpestes urva": "Urva urva",
    "Herpestes vitticollis": "Urva vitticolla",
    "Capricornis sumatraensis thar": "Capricornis sumatraensis",
    "Capricornis milneedwardsii": "Capricornis sumatraensis",
    "Capricornis thar": "Capricornis sumatraensis",
    "Paruromys dominator": "Taeromys dominator",
    "Saguinus geoffroyi": "Oedipomidas geoffroyi",
    "Saguinus labiatus": "Tamarinus labiatus",
    "Saguinus leucopus": "Oedipomidas leucopus",
    "Saguinus oedipus": "Oedipomidas oedipus",
    "Saguinus inustus": "Tamarinus inustus",
    "Thylogale lanatus": "Thylogale lanata",
    "Sapajus macrocephalus": "Sapajus apella",
    "Xerus erythropus": "Euxerus erythropus",
    "Genetta maculata": "Genetta fieldiana",
}


def species_range(polys) -> tuple[float | None, bool]:
    """Return (area_km2, introduced) for one species' polygons."""
    import shapely

    introduced = bool((polys["origin"] == 3).any())
    geoms = polys.geometry
    if not geoms.is_valid.all():
        geoms = geoms.make_valid()
    try:
        merged = shapely.union_all(geoms.values)
    except Exception:
        try:
            merged = shapely.union_all(geoms.make_valid().values)
        except Exception:
            print(f"  ! range union failed: {polys['sci_name'].iloc[0]}",
                  file=sys.stderr)
            return None, introduced
    if merged.is_empty:
        return None, introduced
    return merged.area / 1e6, introduced


def build_range_table(shapefile_dir: Path, species_list: list[str],
                      out_path: Path = RANGE_CSV) -> None:
    """Write the range area of each species, computed from the IUCN shapefiles."""
    import geopandas as gpd
    import pandas as pd

    parts = [gpd.read_file(shapefile_dir / f) for f in RANGE_SHAPEFILES]
    mammals = pd.concat(parts, ignore_index=True)
    # extant; native, reintroduced or introduced
    kept = mammals[(mammals["presence"] == 1) & mammals["origin"].isin([1, 2, 3])]
    kept = kept[["sci_name", "origin", "geometry"]].copy()
    kept["geometry"] = kept.geometry.make_valid()
    kept = kept.to_crs(RANGE_CRS)

    wanted = {RANGE_NAME_FIXES.get(sp, sp) for sp in species_list}
    ranges: dict[str, tuple[float | None, bool]] = {}
    groups = kept[kept["sci_name"].isin(wanted)].groupby("sci_name", sort=False)
    for i, (name, polys) in enumerate(groups, 1):
        ranges[name] = species_range(polys)
        if i % 50 == 0:
            print(f"  ranges: {i} of {groups.ngroups} species done")

    n_area = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=RANGE_FIELDS)
        writer.writeheader()
        for sp in species_list:
            matched = RANGE_NAME_FIXES.get(sp, sp)
            area, introduced = ranges.get(matched, (None, None))
            n_area += area is not None
            writer.writerow({
                SPECIES_COL: sp,
                "matched_name": matched,
                "area_km2": "NA" if area is None else format(area, ".15g"),
                "introduced": "NA" if introduced is None else int(introduced),
            })
    print(f"Wrote {out_path} ({n_area} of {len(species_list)} species with a "
          f"range area).")


# ---------------------------------------------------------------------------
# Wikipedia pageviews (English, all-access, last full 12 months)
# ---------------------------------------------------------------------------
# The pageviews API counts views for the EXACT
# title requested and does NOT follow redirects. Scientific names are usually
# redirects to a common-name article (e.g. "Sus scrofa" -> "Wild boar"), so
# fetching the binomial directly misses the bulk of the views and undercounts by
# a large factor (often 10-50x). We therefore resolve each name via the MediaWiki
# action API (exact -> redirect target -> fuzzy full-text-search hit) before
# counting, and record which article matched (wiki_article), how
# (wiki_match_type) and a link (wiki_url) so fuzzy/unmatched rows can be reviewed.
WIKI_PROJECT = "en.wikipedia"   # English Wikipedia (usual proxy for "global" views)
# Agent filter: "user" estimates human traffic (excludes bots/spiders);
# "all-agents" includes everything. This changes totals.
WIKI_AGENT_FILTER = "user"
WIKI_RESOLVE_REDIRECTS = True   # follow redirects (scientific name -> common name)
WIKI_FUZZY_MATCH = True         # full-text-search fallback for typos / renamed taxa


# Politeness throttle for Wikimedia. Its action + REST APIs rate-limit anonymous
# clients, and the resolve/fuzzy/pageviews calls make 2-4 requests per species --
# at several parallel workers that trips 429s, and a 429-hammered call can then
# sleep through minutes of backoff and stall the whole run. Cap the GLOBAL
# Wikipedia request rate across all threads. GBIF/IUCN/OpenAlex are unaffected.
WIKI_MIN_INTERVAL = 0.1          # seconds between Wikimedia requests (~10/s global)
_wiki_gate = threading.Lock()
_wiki_next_at = 0.0


def wiki_throttle() -> None:
    """Block until this thread may issue its next Wikimedia request, spacing all
    such requests at least WIKI_MIN_INTERVAL apart globally."""
    global _wiki_next_at
    with _wiki_gate:
        now = time.monotonic()
        slot = max(now, _wiki_next_at)
        _wiki_next_at = slot + WIKI_MIN_INTERVAL
        wait = slot - now
    if wait > 0:
        time.sleep(wait)


def wiki_api(params: dict) -> dict | None:
    """Query the MediaWiki action API for WIKI_PROJECT; parsed JSON, or None on a
    request failure. A missing page is still a 200 with a 'missing' marker, so
    None here means the call itself failed (transient or hard), not 'no page'."""
    wiki_throttle()
    return get_json(f"https://{WIKI_PROJECT}.org/w/api.php", params, retries=5)


def wiki_search_top(term: str) -> tuple[bool, str | None]:
    """Top full-text-search hit for `term`. Returns (ok, title): ok=False means
    the request failed (caller must NOT treat it as 'no match'); ok=True with
    title=None means the search ran but found nothing. If a term has no hit but
    the API offers a 'did you mean' suggestion, retries once with it -- this is
    what makes the match tolerant of typos."""
    def search1(t):
        return wiki_api({"action": "query", "list": "search", "srsearch": t,
                         "srlimit": 1, "srnamespace": 0, "format": "json"})

    def top_title(body):
        try:
            hits = body["query"]["search"]
            return hits[0]["title"] if hits else None
        except (KeyError, IndexError, TypeError):
            return None

    s = search1(term)
    if s is None:
        return (False, None)                                   # request failed
    title = top_title(s)
    if title:
        return (True, title)
    sugg = (s.get("query", {}).get("searchinfo") or {}).get("suggestion")
    if sugg:                                                   # "did you mean" retry
        s2 = search1(sugg)
        if s2 is None:
            return (False, None)
        title = top_title(s2)
        if title:
            return (True, title)
    return (True, None)                                        # searched, no match


def wiki_resolve_title(article: str) -> tuple[str | None, str]:
    """Resolve `article` to the title we should actually count, plus how it
    matched, for auditing:
        exact    - the title exists as given
        redirect - the title was a redirect; resolved to its target
        fuzzy    - no exact page; matched the top search hit (may be wrong; flagged)
        none     - no page and no fuzzy hit; left as given (counts as 0 views)
        error    - the API call failed (transient); record blank, not a real 0
    """
    if not article:
        return (article, "none")
    if not WIKI_RESOLVE_REDIRECTS and not WIKI_FUZZY_MATCH:
        return (article, "exact")
    # 1) exact title lookup, following redirects when enabled
    params = {"action": "query", "titles": article, "format": "json"}
    if WIKI_RESOLVE_REDIRECTS:
        params["redirects"] = 1
    body = wiki_api(params)
    if not isinstance(body, dict):
        return (None, "error")                                 # API call failed
    query = body.get("query") or {}
    pages = query.get("pages")
    page = next(iter(pages.values()), None) if isinstance(pages, dict) else None
    if page is not None and "missing" not in page and page.get("title"):
        return (page["title"], "redirect" if query.get("redirects") else "exact")
    # 2) fuzzy fallback: full-text search (tolerates typos / name variants)
    if WIKI_FUZZY_MATCH:
        ok, title = wiki_search_top(article)
        if not ok:
            return (None, "error")                             # search failed
        if title:
            return (title, "fuzzy")
    return (article, "none")


def wiki_pageviews_sum(title: str, start: datetime, end: datetime) -> int | None:
    """Sum monthly pageviews for the EXACT `title`. Returns the integer total; 0
    when the article is unknown to the pageviews API (HTTP 404) or has no data in
    the window; or None on a transient failure (recorded as blank, not a real 0)."""
    title_enc = urllib.parse.quote(title.replace(" ", "_"), safe="")
    url = (
        "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
        f"{WIKI_PROJECT}/all-access/{WIKI_AGENT_FILTER}/{title_enc}/monthly/"
        f"{start.strftime('%Y%m%d')}/{end.strftime('%Y%m%d')}"
    )
    wiki_throttle()
    resp = request_with_retry(url, retries=5)
    if resp is None:
        return None
    if resp.status_code == 404:
        return 0                                  # article unknown on this project
    if resp.status_code != 200:
        return None                               # transient (persistent 429/5xx)
    try:
        data = resp.json()
    except ValueError:
        return None
    items = data.get("items") if isinstance(data, dict) else None
    if not items:
        return 0
    return sum(int(i.get("views", 0) or 0) for i in items)


def wiki_record(species: str) -> dict:
    out = {"PhylogenyName": species, "wiki_article": "", "wiki_match_type": "",
           "wiki_url": "", "wiki_views_annual": ""}
    title, match_type = wiki_resolve_title(species)
    out["wiki_match_type"] = match_type
    if match_type == "error":
        return out                       # transient failure; leave blank to re-run
    if title:
        out["wiki_article"] = title
        if match_type != "none":
            out["wiki_url"] = (f"https://{WIKI_PROJECT}.org/wiki/"
                               + urllib.parse.quote(title.replace(" ", "_"), safe=""))
    # Last 12 full calendar months, monthly granularity (current month excluded).
    end = datetime.utcnow().replace(day=1)
    start = (end - timedelta(days=370)).replace(day=1)
    # For an unmatched ("none") name, count the binomial as given (-> 0 if absent).
    views = wiki_pageviews_sum(title or species, start, end)
    out["wiki_views_annual"] = "" if views is None else views
    return out


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------
def fetch_one(species: str) -> dict:
    """Run all four API calls for one species (executed inside a worker)."""
    return {
        "gbif": gbif_record(species),
        "iucn": iucn_record(species),
        "openalex": openalex_record(species),
        "wiki": wiki_record(species),
    }


def refill_openalex(species_list: list[str], workers: int) -> None:
    """Re-fetch OpenAlex ONLY for species whose openalex_papers is blank/missing,
    then rewrite openalex_cache.csv (all species, blanks preserved). Lets the
    OpenAlex gaps be filled after the daily budget resets without re-fetching the
    other three sources or the species that already have a value."""
    existing = read_cache(OPENALEX_OUT)

    def is_blank(sp: str) -> bool:
        rec = existing.get(sp)
        return not rec or (rec.get("openalex_papers") or "").strip() in ("", "NA")

    todo = [sp for sp in species_list if is_blank(sp)]
    print(f"OpenAlex refill: {len(todo)} blank/missing of {len(species_list)}.")
    results = dict(existing)
    filled = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_to_sp = {pool.submit(openalex_record, sp): sp for sp in todo}
        done = 0
        try:
            for fut in as_completed(future_to_sp):
                sp = future_to_sp[fut]
                done += 1
                try:
                    rec = fut.result()
                    raw = rec.get("openalex_papers")   # int on success, "" on fail
                    val = "" if raw is None or raw == "" else str(raw).strip()
                    if val not in ("", "NA"):
                        results[sp] = rec
                        filled += 1
                    print(f"  [{done}/{len(todo)}] {sp} = {val or 'blank'}")
                except Exception as e:
                    print(f"  [{done}/{len(todo)}] ! {sp}: {e}", file=sys.stderr)
        except KeyboardInterrupt:
            print("Interrupted; writing what we have…", file=sys.stderr)
            for f in future_to_sp:
                f.cancel()
    with open(OPENALEX_OUT, "w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=OPENALEX_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for sp in species_list:
            writer.writerow(results.get(sp) or {SPECIES_COL: sp, "openalex_papers": ""})
    print(f"OpenAlex refill: filled {filled}, {len(todo) - filled} still blank "
          f"(budget?); rewrote {OPENALEX_OUT.name}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workers", type=int, default=DEFAULT_WORKERS,
        help=f"Number of species processed in parallel (default {DEFAULT_WORKERS}).",
    )
    parser.add_argument(
        "--full-out", default=str(FULL_OUT),
        help=f"Path for the full merged CSV (SportHunting dataset + all external "
             f"columns, joined on {SPECIES_COL}; default: {FULL_OUT.name}).",
    )
    parser.add_argument(
        "--range-csv", default=str(RANGE_CSV),
        help=f"Range-size table to left-join into the full CSV (and to write when "
             f"--range-shapefiles is given); default: {RANGE_CSV.name}.",
    )
    parser.add_argument(
        "--range-shapefiles", metavar="DIR",
        help="Folder with the IUCN mammal shapefiles; rebuilds the range-size table.",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="Keep rows already in the cache CSVs and fetch only species missing "
             "from them (append mode). Without this, the caches are overwritten.",
    )
    parser.add_argument(
        "--skip-openalex", action="store_true",
        help="Skip OpenAlex calls (openalex_papers left blank). Use when the "
             "OpenAlex daily budget is spent, to finish the other sources fast.",
    )
    parser.add_argument(
        "--refill-openalex", action="store_true",
        help="Re-fetch ONLY blank openalex_papers values and rebuild the full CSV "
             "(run after the OpenAlex budget resets at midnight UTC). Other sources "
             "and the main fetch are not touched.",
    )
    parser.add_argument(
        "--rebuild-full", action="store_true",
        help="Rebuild only the full merged CSV from the existing caches (no "
             "fetching) and exit.",
    )
    args = parser.parse_args()
    workers = max(1, args.workers)
    global SKIP_OPENALEX
    SKIP_OPENALEX = args.skip_openalex

    base_fields, base_rows = load_base_table()
    species_list = unique_species(base_rows)
    print(f"Found {len(base_rows)} rows, {len(species_list)} unique species "
          f"in {SPECIES_COL}")
    print(f"Using {workers} parallel worker(s)")
    if not IUCN_TOKEN:
        print("Warning: IUCN_TOKEN env var not set; iucn_cache.csv will be blank.",
              file=sys.stderr)

    if args.range_shapefiles:
        build_range_table(Path(args.range_shapefiles), species_list,
                          Path(args.range_csv))

    if args.rebuild_full:
        full_out = Path(args.full_out)
        _, _, n_total = write_full_csv(base_fields, base_rows, full_out,
                                       Path(args.range_csv))
        print(f"Rebuilt {full_out} ({n_total} rows) from existing caches.")
        return

    if args.refill_openalex:
        refill_openalex(species_list, workers)
        full_out = Path(args.full_out)
        _, _, n_total = write_full_csv(base_fields, base_rows, full_out,
                                       Path(args.range_csv))
        print(f"Rebuilt {full_out} ({n_total} rows).")
        return

    # Resume: if requested and all four caches already exist with content, keep
    # their rows (append mode) and fetch only species missing from ALL of them.
    cache_files = (GBIF_OUT, IUCN_OUT, OPENALEX_OUT, WIKI_OUT)
    resume = args.resume and all(p.exists() and p.stat().st_size > 0
                                 for p in cache_files)
    done_species: set[str] = set()
    if resume:
        done_species = set.intersection(*(set(read_cache(p)) for p in cache_files))
        print(f"Resume: {len(done_species)} species already cached; "
              f"fetching {len(species_list) - len(done_species)} missing.")
    elif args.resume:
        print("Resume requested but caches are missing/empty; starting fresh.",
              file=sys.stderr)
    todo = [sp for sp in species_list if sp not in done_species]

    write_lock = threading.Lock()
    mode = "a" if resume else "w"

    with open(GBIF_OUT, mode, newline="", encoding="utf-8") as gbif_fp, \
         open(IUCN_OUT, mode, newline="", encoding="utf-8") as iucn_fp, \
         open(OPENALEX_OUT, mode, newline="", encoding="utf-8") as oa_fp, \
         open(WIKI_OUT, mode, newline="", encoding="utf-8") as wk_fp:

        gbif_w = csv.DictWriter(gbif_fp, fieldnames=GBIF_FIELDS, extrasaction="ignore")
        iucn_w = csv.DictWriter(iucn_fp, fieldnames=IUCN_FIELDS, extrasaction="ignore")
        oa_w = csv.DictWriter(oa_fp, fieldnames=OPENALEX_FIELDS, extrasaction="ignore")
        wk_w = csv.DictWriter(wk_fp, fieldnames=WIKI_FIELDS, extrasaction="ignore")
        if not resume:                  # caches were truncated; write fresh headers
            for w in (gbif_w, iucn_w, oa_w, wk_w):
                w.writeheader()

        def commit(result: dict) -> None:
            with write_lock:
                gbif_w.writerow(result["gbif"]);     gbif_fp.flush()
                iucn_w.writerow(result["iucn"]);     iucn_fp.flush()
                oa_w.writerow(result["openalex"]);   oa_fp.flush()
                wk_w.writerow(result["wiki"]);       wk_fp.flush()

        total = len(species_list)
        done = len(done_species)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_sp = {pool.submit(fetch_one, sp): sp for sp in todo}
            try:
                for fut in as_completed(future_to_sp):
                    sp = future_to_sp[fut]
                    done += 1
                    try:
                        commit(fut.result())
                        print(f"[{done}/{total}] {sp}")
                    except Exception as e:
                        print(f"[{done}/{total}] ! {sp}: {e}", file=sys.stderr)
            except KeyboardInterrupt:
                print("Interrupted; cancelling pending tasks…", file=sys.stderr)
                for f in future_to_sp:
                    f.cancel()
                raise

    # Build the full merged table from the (now closed and flushed) caches plus
    # the static range table: every SportHunting row + all external columns,
    # joined on PhylogenyName.
    full_out = Path(args.full_out)
    n_fetched, n_range, n_total = write_full_csv(
        base_fields, base_rows, full_out, Path(args.range_csv))
    print(f"Wrote {full_out}")
    print(f"  {n_total} rows total | {n_fetched} with fetched data | "
          f"{n_range} with range data")


if __name__ == "__main__":
    main()
