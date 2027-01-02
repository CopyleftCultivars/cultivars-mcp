# Changelog

All notable changes to the Cultivars MCP server. Format adapted from [Keep a Changelog](https://keepachangelog.com/) — augmented with the metrics + reasoning Copyleft Cultivars work tends to surface.

The unreleased section reflects work on the `refactor/plant-genomics-cultivars` branch (this PR).

## [Unreleased] — Calculation fixes (results differ from 0.1.0)

### Fixed

- **Fst was overstated.** `_wright_fst`, used for the population-differentiation
  note in `get_variant(population_context=True)`, averaged p(1-p) instead of
  2p(1-p) for within-subpopulation heterozygosity, so Hs was half its true value.
  Identical subpopulations at 0.5 returned 0.5 instead of 0. Changes on the test
  cases: (0.5, 0.5) 0.5 → 0, (0.2, 0.8) 0.68 → 0.36, (0.8, 0.05) 0.7877 → 0.5754,
  (0, 1) unchanged at 1. Some alleles previously flagged as strongly
  differentiated (Fst > 0.3) will now get the "modest differentiation" note.

### Changed

- **`estimate_gwas_power` `maf` now has a visible effect.** It was validated and
  echoed but never used. The required sample sizes are unchanged and correct: the
  loci are specified by variance explained, and the required N depends only on
  that. `maf` now sets the per-allele effect each locus implies, reported as
  `implied_per_allele_effect_sd`, with a `maf_note` explaining it.

## [Unreleased] — Cryptographic ledger, field-data ingestion & researcher intro

Turns the phenotype ledger from a pile of YAML files into a tamper-evident,
independently auditable ledger; bridges on-farm data collection (Field Book,
BIMS) into it; and adds a faculty-facing introduction.

### Tool count: 28 → **35** (+7)
### Tests: 145 → **172 mocked** (+27) plus an opt-in **live-integration** suite

### Fixed — maize NAM founder list and atlas counts

- **`list_maize_nam_founders` returned 27 lines; it now returns 26.** Mo17 was
  listed but isn't a NAM founder. McMullen 2009 crossed 25 inbreds to B73, and
  Hufford 2021 assembled those 25 plus B73. The docstring also placed B97 in
  Stiff Stalk, while the data correctly has it in Non-Stiff Stalk.
- Docs now give the trait atlas size as 35 categories and 133 genes, counted
  from the code.

### Added — hash-chain + OpenTimestamps anchoring (crypto**graphic**, not crypto**currency**)

- **`append_observation_to_chain`** — links an observation into an append-only
  hash-chain (`CHAIN.jsonl`) where each entry commits to the previous
  (`prev_entry_hash → entry_hash`). A Git-like Merkle spine; idempotent.
- **`verify_ledger_chain`** — walks the chain and detects reordering, splicing,
  altered entries, and post-hoc edits to any chained observation file.
- **`anchor_ledger_head`** / **`anchor_observation_timestamp`** — submit a hash to
  the free public [OpenTimestamps](https://opentimestamps.org) calendars and save
  a standards-compliant detached `.ots` proof (assembled from the calendar
  response with the correct OTS v1 framing). One head anchor timestamps the whole
  chain. Graceful offline fallback; no token, wallet, or fee.
- **`verify_timestamp`** — structural verification of a `.ots` proof (and optional
  commitment-to-expected-hash check); points to the reference `ots` client for
  full Bitcoin confirmation. New optional `anchor` extra pins
  `opentimestamps-client`.
- Observation YAML is never mutated by anchoring (that would change its content
  hash) — proofs live in sidecar files. `phenotypes/README.md` updated to reflect
  the ledger (superseding the earlier "no chain" note) while keeping the
  no-token/no-coin framing explicit.

### Added — Field Book / BIMS field-data ingestion

- **`import_fieldbook_csv`** / **`import_bims_submission`** — map Field Book
  (PhenoApps) and BIMS tabular exports into ledger observations through the same
  `submit_phenotype_observation` validation path (no drifting second code path).
  Synonym-based, version-tolerant column resolver; long (one row per observation)
  and wide (`trait_columns`) layouts; fuzzy trait→atlas mapping with a `trait_map`
  override; measurement-type inference; **dry-run by default**, per-row imported /
  skipped report with reasons.
- Reconciled against the real Field Book and BIMS formats (per
  breedwithbims.org / cottongen.org / docs.fieldbook.phenoapps.org): the resolver
  recognises the BIMS identifier columns (`accession`, `unique_id`,
  `primary_order`, `secondary_order`), and **both BIMS phenotype templates import
  directly** — `phenotype_long_form_bims` (long) is auto-detected, and
  `phenotype_bims` (wide) has its `#`-prefixed trait headings auto-detected as
  traits (trait normalisation strips the `#` prefix and punctuation).

### Added — docs & CI

- **`docs/ACADEMIC_INTRO.md`** — a faculty-facing brief (linked from the README)
  for sharing with researchers/educators, covering the databases, the
  community-science layer, the field-data bridge, and licensing.
- **`live-integration.yml`** — nightly GitHub Actions workflow running the opt-in
  live smoke suite against the real databases + an OTS calendar, off the PR path.
- **`docs/FIELD_DATA_GUIDE.md`** — end-to-end grower guide: install Field Book,
  load the templates, collect, export, import to the ledger, chain + anchor + PR;
  the BIMS path; a trait reference table; an **infrastructure** section; and
  troubleshooting.
- **`templates/`** — ready-to-use starter files, each verified by a CI test that
  imports it: a Field Book field layout (`cultivars_field_template.csv`), a
  Field Book trait file of 16 atlas-mapped traits (`cultivars_traits.trt`), an
  example Field Book long-format export, and both BIMS phenotype templates
  (wide `#`-prefixed and long form). Trait names map 1:1 to the atlas.

### Fixed — ortholog lookup by stable ID

- **`get_orthologs` failed for Arabidopsis stable IDs.** It called
  `/homology/id/{gene}` without a species, which Ensembl answers with 404 for
  plant genes. The symbol fallback then rejected the stable ID too, so
  `AT2G18790` returned "Gene not found". Rice stable IDs worked only because
  the symbol route accepts them. The lookup now uses
  `/homology/id/{species}/{gene}`.
- **`translate_trait_to_species` dropped atlas genes listed by Arabidopsis
  stable ID** for the same reason. For `root_architecture` into rice, EIR1
  (PIN2) and NPH4 (ARF7) came back as "Gene not found"; each now returns its
  rice ortholog. Genes listed by symbol were not affected.
- The species-scoped route answers an unrecognised ID, including any gene
  symbol, with 200 and an empty list. That now triggers the symbol fallback, and
  an empty answer from both routes is reported as an error, not zero orthologs.
- Added nightly live tests for orthologs by stable ID, orthologs by symbol, and
  trait translation. No live test covered homology before, and the mocked tests
  accepted any homology path. Found while benchmarking the server.

## [Unreleased] — Community Science Layer

Transforms cultivars-mcp from a read-only genomics query layer into a
participatory community-science instrument: a write path for grower
observations, cryptographic attribution, collective statistical-power
reasoning, and bridges to formal accession systems and the offline field tool.

### Tool count: 19 → **28** (+9)
### Atlas: 30 → **35 categories** (added 5 orphan-crop seed entries)
### Tests: 91 → **137** (+46 unit/schema/adversarial; still no live network in tests)

### Added — write path & participatory tools

- **`submit_phenotype_observation`** — the write layer. Validates against the
  atlas + species tables, assembles a schema-v1.0 observation, writes a YAML to
  a configurable `ledger_dir` (default `./phenotypes/`), and returns the
  canonical form to sign + PR instructions. No GitHub credentials needed at
  runtime. Path components are sanitized against traversal.
- **`query_community_phenotypes`** — aggregates ledger YAMLs (count,
  measurement distribution, distinct accessions, signed-observation count).
- **`verify_observation_integrity`** — verifies detached **Ed25519** signatures
  over the canonical (signature-stripped, sorted-key JSON) observation form,
  using the `cryptography` package. Pseudonymous scientific attribution, *not*
  a financial instrument.
- **`pin_observation_to_ipfs`** — content-addresses an observation (+ optional
  VCF) via the kubo HTTP API; writes the CID back into the YAML. Structured
  fallback with setup instructions when no IPFS node is reachable.
- **`estimate_gwas_power`** — Bonferroni-corrected additive common-variant power
  calculation (pure-Python probit via Acklam, no scipy). Pulls the current
  sample size live from the ledger; surfaces the formula, assumptions, and the
  "recruit N more" gap. Honest caveats about kinship/structure correction.
- **`resolve_accession`** — bridges folk seed names to USDA **GRIN-Global**
  accessions and maps the taxon back to an Ensembl species string. Defensive
  parsing of GRIN's variable JSON shape.
- **`query_organellar_variants`** — first-class **Mt/Pt** genome queries with a
  curated organellar mini-atlas (CMS, plastid herbicide resistance, plastid
  photosynthesis). Wraps `search_variants_in_region` on the organellar chromosome.
- **`export_offline_snapshot`** — packages a trait's atlas entry, species
  coverage, and optional orthologs into a portable JSON for TinyLLamaFarmer
  (online → offline handoff).
- **`list_orphan_crop_requests`** — surfaces the `WANTED_TRAITS.yaml` bounty list.

### Added — data & licensing

- **`DATA_LICENSE.md`** — adopts **ODbL-1.0** for ledger data (open-data
  copyleft), distinct from the Apache-2.0 code license, to prevent enclosure.
- **`WANTED_TRAITS.yaml`** — orphan-crop contribution bounty list (fonio,
  bambara groundnut, enset, grass pea, quinoa).
- **`phenotypes/README.md`** — ledger layout + schema-v1.0 reference.
- 5 orphan-crop trait categories added to `TRAIT_ATLAS`:
  `teff_drought_tolerance`, `cowpea_heat_tolerance`,
  `finger_millet_calcium_accumulation`, `pigeon_pea_salinity_tolerance`,
  `amaranth_c4_photosynthesis`.

### Changed

- **`get_variant`** and **`search_variants_in_region`** gain an optional
  `population_context` parameter — per-population allele frequencies and a
  coarse Indica/Japonica Wright's Fst for richly-covered species; structured
  "not available" notice otherwise. Existing signatures preserved (new param
  defaults to `False`).
- `find_trait_genes` loose-matching now prefers a prefix match on a tie, so
  `'drought'` still resolves to `drought_tolerance` after orphan-crop keys like
  `teff_drought_tolerance` were added.
- Dependencies: added `pyyaml>=6.0` and `cryptography>=42.0` (the latter for
  Ed25519). YAML import is guarded so genomics tools still work without it.

### Deliberately NOT built (per the upgrade brief)

- No utility token / cryptocurrency / on-chain storage. Attribution is Ed25519
  + ODbL, never a financial instrument.
- ZK location proofs and foundation-model variant prediction are left as future
  work (flagged optional / lower-priority in the brief).

---

## [Prior] — fork from EVEE MCP for plant genomics

### Tool count: 6 (upstream) → **19**
### Atlas: 0 → **30 categories, 123 genes, 73% UniProt-curated**
### Tests: 0 (upstream had none) → **89 unit + 225+ live integration checks**
### External APIs integrated: 1 (Goodfire EVEE) → **5** (Ensembl + UniProt + EuropePMC + STRING + Kannapedia)

---

### Added — Docs round (commit `58f1447`+)

- `LICENSE` (Apache 2.0, copyright Copyleft Cultivars Nonprofit + Caleb DeLeeuw)
- `NOTICE` documenting the upstream EVEE fork lineage + data-source attributions
- `CHANGELOG.md` (this file)
- `CONTRIBUTING.md` — how to add trait categories, regenerate atlas evidence, add species to NCBI taxon table
- `docs/USER_GUIDE.md` — comprehensive ~900-line reference with tool-by-tool walkthrough, 6 workflow recipes, FAQ, glossary
- `docs/PATREON_INTRO.md` — accessible intro post for Copyleft Cultivars Patreon members in CC voice
- Table of contents added to README
- Troubleshooting section + persona-organized workflow recipes added to USER_GUIDE
- SKILL.md gains tool-routing decision table + Cannabis-specific + Maize-specific routing sections
- `test_atlas_evidence_drift_warning` regression test — flags when atlas grows new `ensembl_id` entries without re-running the audit
- `_get_with_retry` (429/503 + Retry-After backoff) now applies to **all 5 external APIs**, not just Ensembl

### Added — Living-document databases round (commit `c1207fe`)

- **`lookup_uniprot_entry`** — direct UniProt REST query. Returns manually-curated function statement, catalytic activity + EC number, cofactors, GO terms with evidence codes (EXP / IDA / IPI / IMP / IGI vs IEA / ISS), PubMed citations. **Works for Cannabis genes** (THCAS Q8GTB6, CBDAS A6P6V9) which are not in Ensembl Plants. Live-verified: Q8GTB6 returns "Tetrahydrocannabinolic acid synthase", EC 1.21.3.7, FAD cofactor, 7 PubMed citations.
- **`search_pubmed_for_gene`** — Europe PMC REST literature search. Returns title, authors, year, DOI, PMID, open-access flag, citation count. The "living document" — returned 2025 + 2026 papers in DREB1A test (newer than training data).
- **`get_string_interactions`** — STRING-db protein-protein interaction network. Per-channel evidence scores (textmining / experimental / database / coexpression / neighborhood / fusion / phylogenetic). **Covers Cannabis sativa** (taxon 3483). Live-verified: SOS1 returns CIPK24 (canonical SOS2 partner) at score 0.999.
- **`compare_cannabis_strains`** — composed tool batching 2–5 Kannapedia strain lookups concurrently. Returns chemotype distribution, rarity distribution, and "genes flagged on multiple strain pages" overlap analysis.
- New per-API client-factory helpers (`_uniprot_client`, `_europepmc_client`, `_string_client`) for test injection.

### Added — Cannabis/Hemp/Corn round (commit `69ff5eb`)

- **`lookup_kannapedia_strain`** — LIVE fetch from Medicinal Genomics Kannapedia by RSP ID. Parses strain name, chemotype (Plant Type I/II/III), plant sex, Y-ratio, heterozygosity, rarity, grower, 12+ cannabis genes flagged on the page, S3-hosted VCF/FASTQ/BAM URLs, and up to 20 phylogenetically-related strain IDs. Live-verified against rsp13536 (Type I) + rsp13534 (Type III hemp).
- **`cannabis_strain_search_urls`** — search-URL constructors for Kannapedia, Leafly, SeedFinder, NCBI Taxonomy, EuropePMC (no HTTP, pure construction).
- **`list_maize_nam_founders(subpopulation)`** — the 26-line maize NAM founder panel from McMullen 2009 (PMID 19661427) + Hufford 2021 (PMID 34353948). Stiff Stalk, Non-Stiff Stalk, Tropical/Subtropical (CIMMYT CML + Thai Ki + IITA Tzi), Popcorn, Sweet Corn.
- 9 new trait atlas categories: `cannabinoid_biosynthesis` (7-enzyme pathway), `cannabis_terpene_profile` (CsTPS family), `hemp_compliance` (BT/BD allele system), `cannabis_sex_and_photoperiod` (MADC2, CsAuto, CsELF3), `cannabis_disease_resistance` (PMR loci, MLO orthologs), `general_lepidopteran_pest_resistance`, `maize_quality_protein` (Opaque-2), `maize_disease_resistance` (Ht1, Htn1, Rcg1), `maize_pest_resistance` (Mir1-CP).
- Cannabis fallback (`COMMUNITY_RESOURCES['cannabis_sativa']`) enriched to point at the new tools.

### Added — Atlas veracity backbone (commit `b63cacc`)

- **`lookup_gene_evidence`** — pulls Ensembl `/xrefs/id?all_levels=1`. Groups cross-references by database: UniProt/SWISSPROT (gold-standard manual curation) vs SPTREMBL (auto-annotated), GO term count, Plant Reactome pathways, PDB structures, TAIR/RAP-DB/MaizeGDB authoritative refs, BioGRID/STRING. Computes evidence_tier: `high_curated` / `moderate_auto_annotated` / `low_some_annotation` / `minimal`.
- `atlas_evidence.json` — cached evidence audit results, committed to the repo. Populated by `evals/atlas_audit.py`. Loaded at module init; `find_trait_genes` enriches each gene with the cached tier.
- 10 canonical atlas entries gained `primary_ref` (PubMed-cited seminal characterization paper) + `evidence_level` (knockout_phenotype / transgenic_complementation / qtl_mapped) fields: DREB1A, SOS1/2/3, SUB1A, NRT1.1B, PSTOL1, SD1, TB1, ALMT1, SbMATE, BADH2.
- Symbol-resolved evidence fallback: even atlas genes without explicit `ensembl_id` (e.g. SOS1) get evidence enrichment via the symbol→ID secondary index.

### Veracity audit results (real measured numbers, 93 atlas genes)

- 73.1% UniProt/SWISSPROT manually curated
- 24.7% in Plant Reactome pathways
- 23.7% with PDB-solved 3D structures
- Mean 11.0 / median 8 GO terms per gene
- 10.8% unresolvable — all are pre-flagged literature handles with citations

### Added — Trait atlas fixes + composed tool + species quality (commit `75f4773`)

- **M1: Trait atlas discoverability** rose from 66.2% → 84.9% (+18.7 pp) after adding `ensembl_id` fields to 24 entries, switching rhizobial_nodulation genes from Lotus japonicus (not in Ensembl Plants) to Medicago truncatula (in Ensembl Plants), and fixing symbol-vs-display-name mismatches.
- **`translate_trait_to_species`** — composed tool with `ThreadPoolExecutor(max_workers=6)` concurrency. M2: workflow latency dropped 11.66s → 3.13s (3.7× speedup). M3: tool calls dropped 7 → 1.
- **`_SPECIES_QUALITY` table** — 4 tiers (`richly_covered` / `moderately_covered` / `gene_models_only` / `not_in_ensembl_plants`) surfaced inside response shapes for `search_variants_in_region`, `get_variant`, `find_trait_genes`, `translate_trait_to_species`.
- 3 new atlas categories: `cell_wall_biosynthesis`, `grain_quality` (Wx/Waxy, BADH2/fgr basmati fragrance), `photosynthesis_c4` (PEPC, NADP-ME, PPDK, RBCS1A).

### Added — Test infrastructure + retry helper + CI + FORK_NOTES (commit `3e0583f`)

- `tests/test_server.py` — pytest suite using `httpx.MockTransport` (no live network). 36 → expanded across rounds → 89 tests. Runs in ~1.2s.
- `_get_with_retry` helper — Retry-After-aware backoff on 429/503 status codes. Initially on Ensembl only; expanded to all 5 APIs in docs round.
- `.github/workflows/ci.yml` — GitHub Actions matrix on Python 3.10 / 3.11 / 3.12.
- `_CLIENT_FACTORY` test seam in `server.py` enables `httpx.MockTransport` injection for unit tests.
- **`FORK_NOTES.md`** — memo to the upstream EVEE Claude Opus author documenting what carried over, what changed, live-API data points (PHYB → AT2G18790 → 88 GO terms → 4 PDB structures), the `/lookup/id` 400-vs-404 gotcha, hexaploid wheat homoeologs, `Mt`/`Pt` chromosomes, ortholog one2one vs many2many at deep taxonomy levels, Cannabis sativa data-gap rationale. 3 postscripts add improvement deltas, veracity audit, and integration testing.
- `pyproject.toml` — declared `[project.optional-dependencies] dev = ["pytest>=8.0"]`, `[tool.pytest.ini_options]` config.

### Refactor round (commit `0e74ece`) — initial fork rebuild

- MCP server name `evee` → `cultivars`
- Backend: Goodfire EVEE API (human ClinVar) → Ensembl Plants REST API (~80 plant species)
- Coordinate convention: 0-based half-open → 1-based fully-closed (matches VCF/GFF, what plant biologists actually use)
- 8 initial tools: `list_plant_species`, `lookup_gene`, `search_variants_in_region`, `get_variant`, `predict_variant_effect`, `compare_variants`, `get_orthologs`, `get_sequence`
- 18 initial trait atlas categories
- `COMMUNITY_RESOURCES` table for Cannabis (not in Ensembl Plants) with structured fallback pointing at NCBI CS10 + Cannabis Genome DB

### Removed (vs upstream EVEE)

- `wait_for_variant_analysis` — Ensembl REST is synchronous; no equivalent of EVEE's on-demand `/analysis` endpoint
- `get_variant_disruptions` — folded into `predict_variant_effect`
- `get_variant_annotations` — no annotation-probe array in Ensembl
- The `pathogenicity_score`, `interpretation`, `evee_url` fields — clinical-only concepts that don't transfer to plant genomics

---

## Process metrics (added in docs round)

- Total commits on fork branch: 8
- Total live verification checks documented: ~225 across unit / integration / consistency / robustness layers
- Total docs added: README (rewrite), USER_GUIDE.md (new ~900 lines), PATREON_INTRO.md (new), FORK_NOTES.md (new with 3 postscripts), CONTRIBUTING.md (new), SKILL.md (significant additions), CHANGELOG.md (new)
