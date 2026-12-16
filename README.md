# Code for "Sport hunting selects species it appears to preserve"

Data and code for a Matters Arising.

**Arising from:** Hill, J. E., Kellner, K. F. & Belant, J. L. Sport hunting
associated with favourable conservation status of mammals. *Nat. Sustain.* 9,
46–50 (2026). doi:10.1038/s41893-025-01714-6

## Introduction

Whether sport hunting benefits or harms wildlife conservation remains contested
and context-dependent, making global assessments valuable. Hill et al. analysed
1,677 terrestrial mammal species and, based on species-level Red List
assessments, found that those recorded as sport-hunted were less likely to be
threatened or have declining populations than mammals not recorded as
sport-hunted, suggesting that sport hunting may be partially responsible for
their more favourable conservation status. However, sport-hunted mammals
generally have larger geographic ranges and are better documented (i.e.
occurrence records and publications) than other mammals. We showed that
accounting for these differences substantially attenuates the association
reported by Hill et al., leaving it statistically uncertain in most model
specifications. We also found a similar pattern when comparing species recorded
as used for clothing, rather than sport-hunted species, with other mammals,
suggesting a possible artefact of which species are used. Therefore, we propose
that, although sport hunting might support conservation in particular contexts,
the global association with IUCN conservation status reported in Hill et al. is
partly due to a broader pattern in which some uses select for more widespread
and well-documented species and which tend to have more positive IUCN
assessments – rather than any causal association arising from unique properties
of sport hunting in particular. Understanding how species are selected for human
use is therefore essential to interpreting associations between use and
conservation outcomes.

## This repository

The analysis reproduces the published models from the authors' archived material,
then adds six measures of how widely each species occurs and how well it has been
recorded, and reports how the sport hunting coefficient responds. It also repeats
the published Fig. 1 with use as clothing in place of sport hunting.

## Repository structure

```
.
├── README.md                                   this file
├── reply_analysis.Rmd                          all models, figures and tables
├── reply_analysis.html                         rendered output, including session details
├── data/
│   ├── SportHuntingDataset_with_external.csv   archived species table with the six measures joined on
│   └── external_data/                          raw retrieved data and the script that retrieved it
│       ├── fetch_external_data.py              queries GBIF, OpenAlex, Wikipedia and IUCN; computes range areas; builds the merged table
│       ├── gbif_cache.csv                      GBIF records, datasets and countries per species
│       ├── openalex_cache.csv                  OpenAlex publication counts per species
│       ├── wiki_cache.csv                      matched Wikipedia article and annual page views per species
│       ├── iucn_cache.csv                      IUCN API fields (retrieved, not used in any model)
│       └── range_sizes_hunting.csv             geographic range areas, computed from IUCN range maps
├── models/                                     cached bootstrap draws (see Caching)
│   ├── bootstrap_<A-H>_redlist.csv             models A–H, threatened status
│   ├── bootstrap_<A-H>_popdec.csv              models A–H, decreasing population trend
│   └── bootstrap_AonH_<response>.csv           model A refitted to the species retained by model H
├── figures/                                    figures as rendered by reply_analysis.Rmd
│   ├── fig-coef-1.png                          sport hunting coefficient across models (Fig. 1)
│   ├── fig-clothing-1.png                      body mass curves, sport hunting and clothing (Fig. 2)
│   ├── fig-covariates-hunting-1.png            six measures by sport hunting status (Supplementary Fig. 1)
│   ├── fig-covariates-redlist-1.png            six measures by red list status (Supplementary Fig. 2)
│   ├── fig-covariates-poptrend-1.png           six measures by population trend (Supplementary Fig. 3)
│   ├── fig-correlation-heatmap-1.png           pairwise correlations (Supplementary Fig. 4)
│   ├── fig-auc-1.png                           discrimination across models
│   ├── fig-roc-overlay-1.png                   ROC curves, model A against model H
│   ├── fig-roc-redlist-1.png                   ROC curves, threatened status
│   └── fig-roc-popdec-1.png                    ROC curves, decreasing population trend
└── Hill_2025/                                  the authors' Zenodo archive, unmodified
    ├── Analysis_IUCN_human_use.Rmd             original analysis
    ├── Analysis_IUCN_human_use.html            original rendered output
    ├── SportHuntingDataset_Oct6.csv            species use, trade and red list data
    ├── trees.nex                               100 mammal phylogenies (VertLife)
    ├── Figure_1.tiff                           published Fig. 1
    ├── Dockerfile, Makefile                    original build configuration
    └── README.md                               the authors' description of the archive
```

`Hill_2025/` is the authors' Zenodo archive (doi:10.5281/zenodo.15837586),
included unchanged so the reproduction can be run without retrieving it
separately.

## Reproducing the analysis

Requires R (>= 4.0) with `ape`, `phylolm`, `ROCR`, `knitr` and `rmarkdown`. From
the repository root:

```r
rmarkdown::render("reply_analysis.Rmd")
```

The analysis was last run under R 4.6.0 with ape 5.8-1, phylolm 2.6.5,
ROCR 1.0-12 and knitr 1.51; full session details are at the foot of the rendered
HTML.

Model specifications, bootstrap settings and data processing follow the original
analysis: phylogenetic logistic regression via `phyloglm`, 50 bootstrap fits on
each of 100 trees drawn from the archived set of 100, seeded with `set.seed(123)`
before each fit so that every model draws the same trees.

| Model | Covariates added to the published specification |
|---|---|
| A | none (published specification) |
| B | log GBIF records |
| C | log Wikipedia views |
| D | log OpenAlex papers |
| E | log GBIF datasets |
| F | log GBIF countries |
| G | log range size |
| H | all six |

Every model contains the published covariates: sport hunting, human food use,
trophic level and log body mass. Models B–G each add one measure to model A; they
are not cumulative.

### Caching

A full run fits eighteen models and takes several hours, so bootstrap draws are
written to `models/` and reused whenever the file already exists. **If the
input data change, delete `models/*.csv` before re-rendering**, or the
tables will be built from draws that belong to the previous data.

Files are named `bootstrap_<model>_<response>.csv`, where response is `redlist`
(threatened status) or `popdec` (decreasing population trend).
`bootstrap_AonH_*.csv` holds the sample restriction check: the published
specification refitted to only the species that model H retains, so that the
effect of the smaller sample can be separated from the effect of the added
measures.

## The six added measures

Compiled by `data/external_data/fetch_external_data.py`, which queries three
public APIs, writes one cache file per source to `data/external_data/`, and joins
them onto the archived species table by `PhylogenyName`, writing the merged table
to `data/SportHuntingDataset_with_external.csv`. Values were retrieved
on 10 June 2026 and reflect the state of each database on that date. Re-running
the script will not reproduce them exactly, since the underlying databases keep
growing.

| Column | Source | Missing |
|---|---|---|
| `gbif_count` | GBIF occurrence records | 50 |
| `gbif_n_datasets` | Distinct GBIF datasets contributing records | 47 |
| `gbif_n_countries` | Distinct countries with GBIF records | 50 |
| `openalex_papers` | OpenAlex works matching an exact-phrase search on the binomial | 0 |
| `wiki_views_annual` | English Wikipedia views, 12 full months to May 2026 | 0 |
| `area_km2` | Geographic range area | 9 |

Missing counts are out of the 1,677 species in the phylogeny, and are what makes
the model sample sizes differ. GBIF gaps are names that did not resolve to a
taxon key.

`area_km2` is not retrieved from an API. It comes from
`data/external_data/range_sizes_hunting.csv`, which the same script computes
from the IUCN mammal range shapefiles (the full Mammals dataset, Red List
version 2025-2, downloaded 24 February 2026 and used as supplied)
when run with `--range-shapefiles <folder>`; this step needs `geopandas`.
Polygons where the species is extant and native, reintroduced or introduced are
kept, projected to Equal Earth (EPSG:8857) and merged per species before the
area is taken. Names that differ between the phylogeny and the IUCN taxonomy
are matched through a manual synonym list in the script. Because introduced
polygons are included, species established outside their native range have
larger values than their native range alone would give; the `introduced` column
flags them. The IUCN licence does not allow the shapefiles to be redistributed,
so they are not included here and must be downloaded from the IUCN Red List
spatial data portal.

Wikipedia counts required resolving each binomial to an article first: the
pageviews API counts the exact title requested and does not follow redirects, and
most scientific names are redirects to a common-name article. Of the 1,677
species, 1,663 resolved through a redirect, 13 matched an exact title and 1 by
full-text search. `wiki_cache.csv` records the article matched, how it was
matched and its URL, so the resolution can be checked species by species.

### Fields retrieved but not used

The script also queries the IUCN Red List API. **None of these columns enter any
model**, and the outcomes analysed (red list status and population trend) are
taken from the archived dataset of Hill and colleagues, not from these fields.
They are left in the shared data for transparency about what was requested.

| Column | State as retrieved |
|---|---|
| `iucn_eoo_km2` | Empty for every species |
| `iucn_gen_length_yr` | Empty for every species |
| `iucn_hunting_threat` | Returned for 1,474 species, but zero in every case, so it carries no information as retrieved |
| `iucn_red_list_code` | Returned for the same 1,474 species and does vary (LC 719, VU 235, EN 217, NT 137, CR 105). Left unused so the outcome definition matches the original analysis exactly; usable as a cross-check on the archived `redlistCategory` |

`taxon_key`, `matched_name` and `introduced` are likewise carried through as
provenance for the joins rather than used as covariates.

### Running the retrieval script

From `data/external_data/`:

```
IUCN_TOKEN=<token> CONTACT_EMAIL=<address> python fetch_external_data.py [--resume] [--workers N]
```

`CONTACT_EMAIL` is optional and is sent to the APIs as a contact address (in the
User-Agent header and as the OpenAlex `mailto` parameter), which some services
use to grant higher rate limits. Without `IUCN_TOKEN` the IUCN columns are
written blank. Wikipedia requests are
throttled globally, and long runs may still be rate limited; `--resume` continues
an interrupted run from the existing caches. OpenAlex enforces a daily request
budget, so `--skip-openalex` finishes the other sources first and
`--refill-openalex` fills the gaps once the budget resets. `--rebuild-full`
rebuilds the merged table from the caches without retrieving anything.
`--range-shapefiles <folder>` recomputes `range_sizes_hunting.csv` from the IUCN
shapefiles (`MAMMALS_part1.shp` and `MAMMALS_part2.shp`) before the rest runs;
combined with `--rebuild-full` it updates only the range areas and the merged
table.

## Notes and limitations

- The six measures are strongly correlated with one another, so they describe
  largely a single axis rather than six independent controls.
- AUC values are in-sample, and part of the rise across specifications is
  expected simply from fitting more covariates. They are reported as evidence
  that the added measures are related to both outcomes, not as a claim about
  model quality.
- Range size is one of the criteria on which red list status is assessed, so its
  contribution to discrimination partly reflects how the outcome is defined.
- OpenAlex counts come from a search on the literal binomial, so works using only
  a common name or a synonym are not counted. They index how much a species is
  written about rather than forming a complete bibliography.
- English Wikipedia is used as a proxy for attention generally, and understates
  species prominent in other languages. Because most names resolve to a
  common-name article, views attach to the article rather than the taxon.

## Provenance and reuse

Material under `Hill_2025/` is the work of Hill, Kellner and Belant and is
redistributed here under the terms of their Zenodo deposit (reference 2 below).
Everything else in this repository is our own. The plotting function behind
Fig. 2 is theirs, unchanged, so that the comparison uses their calculation rather
than a reimplementation of it.

## References

1. Hill, J. E., Kellner, K. F. & Belant, J. L. Sport hunting associated with
   favourable conservation status of mammals. *Nat. Sustain.* 9, 46–50 (2026).
   https://doi.org/10.1038/s41893-025-01714-6
2. Hill, J. E., Kellner, K. F. & Belant, J. L. Sport hunting is associated with
   favorable conservation status of mammals. Zenodo (2025).
   https://doi.org/10.5281/zenodo.15837586
