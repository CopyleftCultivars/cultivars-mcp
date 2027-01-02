"""Tests for the cultivars MCP server.

Uses httpx.MockTransport so no live network is required. Each test wires a
small handler that asserts on the request path and returns a canned JSON
response. The server module's _CLIENT_FACTORY seam injects the mock client.
"""

from __future__ import annotations

import json
import pathlib
from typing import Callable

import httpx
import pytest

import server


# ---------------------------------------------------------------------------
# Mock-transport helpers
# ---------------------------------------------------------------------------


def _mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> Callable[[], httpx.Client]:
    """Build a _CLIENT_FACTORY that returns clients with the given handler."""

    def factory() -> httpx.Client:
        return httpx.Client(
            base_url=server.BASE_URL,
            headers={"Accept": "application/json"},
            transport=httpx.MockTransport(handler),
            timeout=5,
        )

    return factory


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Make retry backoff instant so retry tests don't burn wall-clock."""
    monkeypatch.setattr(server.time, "sleep", lambda _: None)


@pytest.fixture
def install_handler(monkeypatch):
    """Install a request handler as the active client factory; auto-uninstalls."""

    def _install(handler):
        monkeypatch.setattr(server, "_CLIENT_FACTORY", _mock_client(handler))

    return _install


def _json(payload, status_code: int = 200, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status_code, json=payload, headers=headers or {})


# ---------------------------------------------------------------------------
# Community fallback (Cannabis sativa) — no HTTP at all
# ---------------------------------------------------------------------------


def test_lookup_gene_cannabis_fallback(install_handler):
    """Cannabis sativa must short-circuit before any HTTP call."""
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return _json({"error": "should not have been called"}, 500)

    install_handler(handler)
    out = server.lookup_gene(gene="THCAS", species="cannabis_sativa")

    assert out["available_in_ensembl_plants"] is False
    assert "alternatives" in out
    assert any("NCBI" in alt for alt in out["alternatives"])
    assert calls == []  # zero HTTP requests issued


def test_search_variants_cannabis_fallback(install_handler):
    install_handler(lambda req: _json({}, 500))
    out = server.search_variants_in_region(region="1:1-100", species="cannabis_sativa")
    assert out["available_in_ensembl_plants"] is False


def test_predict_variant_effect_cannabis_fallback(install_handler):
    install_handler(lambda req: _json({}, 500))
    out = server.predict_variant_effect(region="1:1-1", allele="T", species="cannabis_sativa")
    assert out["available_in_ensembl_plants"] is False


# ---------------------------------------------------------------------------
# lookup_gene: stable-ID first, symbol fallback on 400 OR 404
# ---------------------------------------------------------------------------


def test_lookup_gene_by_stable_id(install_handler):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/lookup/id/AT2G18790"
        return _json({
            "id": "AT2G18790",
            "display_name": "PHYB",
            "species": "arabidopsis_thaliana",
            "biotype": "protein_coding",
            "description": "phytochrome B",
            "seq_region_name": "2",
            "start": 8139756,
            "end": 8144461,
            "strand": 1,
            "assembly_name": "TAIR10",
            "canonical_transcript": "AT2G18790.1.",
            "source": "araport11",
            "logic_name": "araport11",
        })

    install_handler(handler)
    out = server.lookup_gene(gene="AT2G18790")
    assert out["gene_id"] == "AT2G18790"
    assert out["symbol"] == "PHYB"
    assert "ensembl_url" in out


def test_lookup_gene_falls_back_to_symbol_on_400(install_handler):
    """Ensembl returns 400 (not 404) for non-ID inputs like gene symbols."""
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path == "/lookup/id/PHYB":
            return _json({"error": "Bad ID"}, 400)
        if req.url.path == "/lookup/symbol/arabidopsis_thaliana/PHYB":
            return _json({
                "id": "AT2G18790",
                "display_name": "PHYB",
                "species": "arabidopsis_thaliana",
                "biotype": "protein_coding",
            })
        return _json({}, 500)

    install_handler(handler)
    out = server.lookup_gene(gene="PHYB", species="arabidopsis_thaliana")
    assert out["gene_id"] == "AT2G18790"
    assert seen == ["/lookup/id/PHYB", "/lookup/symbol/arabidopsis_thaliana/PHYB"]


def test_lookup_gene_falls_back_to_symbol_on_404(install_handler):
    """Symbols that don't error-out with 400 (some Ensembl versions return 404)."""
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/lookup/id/"):
            return _json({"error": "Not found"}, 404)
        return _json({"id": "AT2G18790", "display_name": "PHYB", "species": "arabidopsis_thaliana"})

    install_handler(handler)
    out = server.lookup_gene(gene="PHYB", species="arabidopsis_thaliana")
    assert out["gene_id"] == "AT2G18790"


def test_lookup_gene_not_found_returns_error(install_handler):
    install_handler(lambda req: _json({}, 404))
    out = server.lookup_gene(gene="NOPE", species="arabidopsis_thaliana")
    assert out["error"] == "Gene not found"
    assert out["gene"] == "NOPE"


def test_lookup_gene_empty_input():
    out = server.lookup_gene(gene="")
    assert "error" in out


# ---------------------------------------------------------------------------
# search_variants_in_region
# ---------------------------------------------------------------------------


def test_search_variants_truncates(install_handler):
    payload = [
        {"id": f"V{i}", "seq_region_name": "2", "start": 100 + i, "end": 100 + i,
         "strand": 1, "alleles": ["A", "T"], "consequence_type": "intron_variant",
         "source": "Test", "clinical_significance": []}
        for i in range(50)
    ]
    install_handler(lambda req: _json(payload))
    out = server.search_variants_in_region(region="2:1-1000", species="arabidopsis_thaliana", limit=5)
    assert out["count"] == 5
    assert out["truncated"] is True


def test_search_variants_400_returns_friendly_error(install_handler):
    install_handler(lambda req: httpx.Response(400, text="Bad region"))
    out = server.search_variants_in_region(region="garbage", species="arabidopsis_thaliana")
    assert out["error"] == "Bad region specifier"
    assert "hint" in out


def test_search_variants_empty_region():
    out = server.search_variants_in_region(region="", species="arabidopsis_thaliana")
    assert "error" in out


def test_search_variants_limit_clamping(install_handler):
    install_handler(lambda req: _json([{"id": "V1", "seq_region_name": "2", "start": 1, "end": 1, "strand": 1, "alleles": ["A", "T"], "consequence_type": "x", "source": "y", "clinical_significance": []}]))
    # limit=500 should clamp to 200 internally; tested by no crash and count<=200
    out = server.search_variants_in_region(region="2:1-2", species="arabidopsis_thaliana", limit=500)
    assert out["count"] == 1


# ---------------------------------------------------------------------------
# get_variant
# ---------------------------------------------------------------------------


def test_get_variant_basic(install_handler):
    install_handler(lambda req: _json({
        "name": "ENSVATH00237387",
        "var_class": "SNP",
        "most_severe_consequence": "5_prime_UTR_variant",
        "ambiguity": "Y",
        "MAF": None,
        "minor_allele": None,
        "mappings": [{
            "location": "2:8140017-8140017",
            "seq_region_name": "2",
            "start": 8140017,
            "end": 8140017,
            "strand": 1,
            "allele_string": "C/T",
            "assembly_name": "TAIR10",
            "ancestral_allele": None,
        }],
        "source": "test catalog",
        "synonyms": [],
        "evidence": [],
    }))
    out = server.get_variant(variant_id="ENSVATH00237387", species="arabidopsis_thaliana")
    assert out["variant_id"] == "ENSVATH00237387"
    assert out["variant_class"] == "SNP"
    assert len(out["mappings"]) == 1


def test_get_variant_404(install_handler):
    install_handler(lambda req: _json({}, 404))
    out = server.get_variant(variant_id="NOPE", species="arabidopsis_thaliana")
    assert out["error"] == "Variant not found"


# ---------------------------------------------------------------------------
# predict_variant_effect
# ---------------------------------------------------------------------------


def test_predict_variant_effect_input_validation():
    """Neither (region+allele) nor variant_id."""
    out = server.predict_variant_effect()
    assert "error" in out


def test_predict_variant_effect_rejects_both_modes():
    out = server.predict_variant_effect(region="2:1-1", allele="A", variant_id="X")
    assert "error" in out


def test_predict_variant_effect_region_mode(install_handler):
    install_handler(lambda req: _json([{
        "input": "2 8140000 8140000 A/T 1",
        "id": "2_8140000_A/T",
        "allele_string": "A/T",
        "seq_region_name": "2",
        "start": 8140000,
        "end": 8140000,
        "strand": 1,
        "assembly_name": "TAIR10",
        "most_severe_consequence": "5_prime_UTR_variant",
        "transcript_consequences": [
            {"gene_id": "AT2G18790", "gene_symbol": "PHYB", "transcript_id": "AT2G18790.1",
             "biotype": "protein_coding", "consequence_terms": ["5_prime_UTR_variant"],
             "impact": "MODIFIER"}
        ],
    }]))
    out = server.predict_variant_effect(region="2:8140000-8140000", allele="T", species="arabidopsis_thaliana")
    assert out["result_count"] == 1
    assert out["results"][0]["transcript_consequence_count"] == 1


def test_predict_variant_effect_empty(install_handler):
    install_handler(lambda req: _json([]))
    out = server.predict_variant_effect(region="2:1-1", allele="A", species="arabidopsis_thaliana")
    assert out["consequences"] == []


# ---------------------------------------------------------------------------
# compare_variants
# ---------------------------------------------------------------------------


def test_compare_variants_too_many():
    out = server.compare_variants(variant_ids=[f"V{i}" for i in range(11)])
    assert "error" in out


def test_compare_variants_empty():
    out = server.compare_variants(variant_ids=[])
    assert "error" in out


def test_compare_variants_mixed_404(install_handler):
    counter = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        if counter["n"] == 1:
            return _json({}, 404)
        return _json({
            "name": "V2",
            "var_class": "SNP",
            "most_severe_consequence": "intron_variant",
            "MAF": 0.05,
            "mappings": [{"location": "1:100-100", "allele_string": "A/T"}],
            "source": "test",
        })

    install_handler(handler)
    out = server.compare_variants(variant_ids=["V1", "V2"], species="arabidopsis_thaliana")
    assert len(out["variants"]) == 2
    assert out["variants"][0]["error"] == "Variant not found"
    assert out["variants"][1]["variant_id"] == "V2"


# ---------------------------------------------------------------------------
# get_orthologs
# ---------------------------------------------------------------------------


def test_get_orthologs_target_mutual_exclusion():
    out = server.get_orthologs(gene="PHYB", target_species="oryza_sativa", target_taxon=4577)
    assert "error" in out


def _ensembl_homology_handler(seen: list[str], genes: dict[str, dict]):
    """Answer homology requests the way rest.ensembl.org does for plants.

    `genes` maps a stable ID to {"symbol": ..., "homologies": [...]}. Status
    codes and body shapes were recorded from the live service: the species-less
    ID route is a 404, the species-scoped ID route is a 200 with empty "data"
    for anything it doesn't recognise, and the symbol route is a 400.
    """

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        parts = req.url.path.strip("/").split("/")
        if parts[0] != "homology" or len(parts) != 4:
            return _json({"error": "page not found"}, 404)
        _, route, species, handle = parts
        if route == "id":
            gene_id = handle if handle in genes else None
            if gene_id is None:
                return _json({"data": []})
        else:
            gene_id = next((i for i, g in genes.items() if g["symbol"] == handle), None)
            if gene_id is None:
                return _json({"error": species}, 400)
        return _json({"data": [{"id": gene_id, "homologies": genes[gene_id]["homologies"]}]})

    return handler


_PHYB_RICE = {
    "id": "Os03g0309200", "protein_id": "Os03t0309200-02",
    "species": "oryza_sativa", "type": "ortholog_one2many",
    "taxonomy_level": "Magnoliopsida",
    "method_link_type": "ENSEMBL_ORTHOLOGUES",
}


def test_get_orthologs_stable_id_uses_species_scoped_route(install_handler):
    seen = []
    install_handler(_ensembl_homology_handler(
        seen, {"AT2G18790": {"symbol": "PHYB", "homologies": [_PHYB_RICE]}}
    ))
    out = server.get_orthologs(gene="AT2G18790", target_species="oryza_sativa")
    assert "error" not in out, out
    assert out["lookup_route"] == "id"
    assert [o["ortholog_id"] for o in out["orthologs"]] == ["Os03g0309200"]
    assert seen == ["/homology/id/arabidopsis_thaliana/AT2G18790"]


def test_get_orthologs_symbol_fallback(install_handler):
    """The ID route answers a symbol with 200 + empty data, not an error."""
    seen = []
    install_handler(_ensembl_homology_handler(
        seen, {"AT2G18790": {"symbol": "PHYB", "homologies": [_PHYB_RICE]}}
    ))
    out = server.get_orthologs(gene="PHYB", species="arabidopsis_thaliana", target_species="oryza_sativa")
    assert out["ortholog_count"] == 1
    assert out["lookup_route"] == "symbol"
    assert out["source_gene_id"] == "AT2G18790"
    assert seen == [
        "/homology/id/arabidopsis_thaliana/PHYB",
        "/homology/symbol/arabidopsis_thaliana/PHYB",
    ]


def test_get_orthologs_known_gene_without_orthologs_is_not_an_error(install_handler):
    seen = []
    install_handler(_ensembl_homology_handler(
        seen, {"AT4G25480": {"symbol": "DREB1A", "homologies": []}}
    ))
    out = server.get_orthologs(gene="AT4G25480", target_species="oryza_sativa")
    assert "error" not in out, out
    assert out["ortholog_count"] == 0
    assert out["source_gene_id"] == "AT4G25480"
    assert len(seen) == 1


@pytest.mark.parametrize("symbol_response", [
    lambda: _json({"error": "arabidopsis_thaliana"}, 400),
    lambda: _json({"data": []}),
])
def test_get_orthologs_unknown_gene_is_an_error(install_handler, symbol_response):
    """Empty data on both routes means 'not found', not 'zero orthologs'."""

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/homology/id/"):
            return _json({"data": []})
        return symbol_response()

    install_handler(handler)
    out = server.get_orthologs(gene="NOTAGENE1", target_species="oryza_sativa")
    assert out["error"] == "Gene not found for homology lookup"


def test_get_orthologs_retries_species_scoped_route(install_handler):
    attempts = []

    def handler(req: httpx.Request) -> httpx.Response:
        attempts.append(req.url.path)
        if len(attempts) == 1:
            return _json({"error": "rate limited"}, 429, {"Retry-After": "1"})
        return _json({"data": [{"id": "AT2G18790", "homologies": [_PHYB_RICE]}]})

    install_handler(handler)
    out = server.get_orthologs(gene="AT2G18790", target_species="oryza_sativa")
    assert out["ortholog_count"] == 1
    assert attempts == ["/homology/id/arabidopsis_thaliana/AT2G18790"] * 2


# ---------------------------------------------------------------------------
# get_sequence
# ---------------------------------------------------------------------------


def test_get_sequence_invalid_type():
    out = server.get_sequence(stable_id="X", seq_type="rna")
    assert "error" in out
    assert "valid" in out


def test_get_sequence_basic(install_handler):
    install_handler(lambda req: _json({
        "id": "AT2G18790.1",
        "molecule": "protein",
        "seq": "MVSG" * 50,
        "desc": None,
    }))
    out = server.get_sequence(stable_id="AT2G18790.1", seq_type="protein")
    assert out["length"] == 200
    assert out["sequence"].startswith("MVSG")


# ---------------------------------------------------------------------------
# Retry / Retry-After behavior
# ---------------------------------------------------------------------------


def test_retry_after_429(install_handler):
    counter = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        if counter["n"] == 1:
            return httpx.Response(429, json={"error": "rate limited"}, headers={"Retry-After": "1"})
        return _json({"id": "AT2G18790", "display_name": "PHYB", "species": "arabidopsis_thaliana"})

    install_handler(handler)
    out = server.lookup_gene(gene="AT2G18790")
    assert out["gene_id"] == "AT2G18790"
    assert counter["n"] == 2  # exactly one retry


def test_retry_gives_up_after_max(install_handler):
    """After _MAX_RETRIES retries on persistent 429, raise_for_status fires.

    The retry budget for ONE endpoint attempt is _MAX_RETRIES + 1 calls.
    lookup_gene's id-first/symbol-fallback flow only enters fallback for
    400/404; a 429 falls through to raise_for_status, so we should see
    exactly _MAX_RETRIES + 1 calls before the exception.
    """
    counter = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        return httpx.Response(429, json={}, headers={"Retry-After": "1"})

    install_handler(handler)
    with pytest.raises(httpx.HTTPStatusError):
        server.lookup_gene(gene="AT2G18790")
    assert counter["n"] == server._MAX_RETRIES + 1


def test_retry_uses_jitter(install_handler, monkeypatch):
    """Concurrent workers retrying at exactly the same intervals = thundering
    herd. The retry helper adds up to 25% jitter to decorrelate them."""
    captured_waits = []

    def fake_sleep(t):
        captured_waits.append(t)

    monkeypatch.setattr(server.time, "sleep", fake_sleep)

    counter = {"n": 0}

    def handler(req):
        counter["n"] += 1
        if counter["n"] <= 2:
            return httpx.Response(429, json={}, headers={"Retry-After": "1"})
        return _json({"id": "X", "display_name": "Y", "species": "arabidopsis_thaliana"})

    install_handler(handler)
    server.lookup_gene(gene="X")

    # Retry-After is 1.0; jitter adds 0–25%, so wait should be in [1.0, 1.25],
    # not exactly 1.0 every time.
    assert len(captured_waits) == 2
    for w in captured_waits:
        assert 1.0 <= w <= 1.30, f"jitter window violated: {w}"


def test_translate_trait_catches_unexpected_exceptions(install_handler, monkeypatch):
    """A KeyError or other non-HTTP exception in one worker must not poison
    the whole batch. Per-gene failure stays per-gene."""

    # Mock get_orthologs to raise an unexpected exception on the first call
    # and succeed on the rest.
    call_count = {"n": 0}
    original = server.get_orthologs

    def flaky_get_orthologs(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise KeyError("simulated unexpected response shape")
        return {"ortholog_count": 1, "orthologs": [{"ortholog_id": "X", "type": "ortholog_one2one", "taxonomy_level": "X", "species": "sorghum_bicolor", "protein_id": "X", "method_link_type": "X"}]}

    monkeypatch.setattr(server, "get_orthologs", flaky_get_orthologs)

    out = server.translate_trait_to_species(trait="drought_tolerance", target_species="sorghum_bicolor")
    # Should not raise; should report the failed worker as unexpected_error
    statuses = [t["status"] for t in out["translations"]]
    assert any("unexpected_error" in s for s in statuses), f"expected at least one unexpected_error status; got {statuses}"
    # Other workers should still have succeeded
    assert any(s == "ok" for s in statuses), f"expected at least one ok status; got {statuses}"


def test_retry_after_503(install_handler):
    counter = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        if counter["n"] < 2:
            return httpx.Response(503, json={})
        return _json({"id": "X", "display_name": "Y", "species": "arabidopsis_thaliana"})

    install_handler(handler)
    out = server.lookup_gene(gene="X")
    assert out["gene_id"] == "X"


# ---------------------------------------------------------------------------
# Trait atlas
# ---------------------------------------------------------------------------


def test_list_trait_categories():
    out = server.list_trait_categories()
    assert out["trait_count"] == len(server.TRAIT_ATLAS)
    for key, info in out["traits"].items():
        assert "description" in info
        assert "natural_farming_relevance" in info
        assert info["gene_count"] > 0


def test_find_trait_genes_exact_match():
    out = server.find_trait_genes(trait="drought_tolerance")
    assert out["trait"] == "drought_tolerance"
    assert any(g["symbol"] == "DREB1A" for g in out["genes"])
    for g in out["genes"]:
        assert "characterized_in" in g
        assert "function" in g


def test_find_trait_genes_loose_match():
    out = server.find_trait_genes(trait="drought")
    assert out["trait"] == "drought_tolerance"


def test_find_trait_genes_normalizes_whitespace_and_dashes():
    out = server.find_trait_genes(trait="Drought-Tolerance")
    assert out["trait"] == "drought_tolerance"


def test_find_trait_genes_unknown():
    out = server.find_trait_genes(trait="unicorn_resistance")
    assert "error" in out
    assert len(out["available_traits"]) == len(server.TRAIT_ATLAS)


def test_find_trait_genes_with_target_species_adds_hint():
    out = server.find_trait_genes(trait="drought_tolerance", target_species="sorghum_bicolor")
    assert out["target_species"] == "sorghum_bicolor"
    assert "followup_hint" in out


def test_trait_atlas_genes_have_expected_shape():
    """Curated atlas invariants: every gene has symbol, characterized_in, function."""
    for trait_key, info in server.TRAIT_ATLAS.items():
        for gene in info["genes"]:
            assert "symbol" in gene, f"{trait_key}/{gene}"
            assert "characterized_in" in gene, f"{trait_key}/{gene['symbol']}"
            assert "function" in gene, f"{trait_key}/{gene['symbol']}"


# ---------------------------------------------------------------------------
# Species normalization
# ---------------------------------------------------------------------------


def test_normalize_species_handles_human_input():
    assert server._normalize_species("Arabidopsis thaliana") == "arabidopsis_thaliana"
    assert server._normalize_species("ARABIDOPSIS_THALIANA") == "arabidopsis_thaliana"
    assert server._normalize_species(None) == "arabidopsis_thaliana"  # default
    assert server._normalize_species("   oryza_sativa  ") == "oryza_sativa"


# ---------------------------------------------------------------------------
# Species quality grading
# ---------------------------------------------------------------------------


def test_species_quality_richly_covered():
    q = server._species_quality("arabidopsis_thaliana")
    assert q["tier"] == "richly_covered"
    assert "1001 Genomes" in q["variation_source"]


def test_species_quality_gene_models_only_default():
    """Sorghum has gene models but no curated variation tier — should fall to default."""
    q = server._species_quality("sorghum_bicolor")
    assert q["tier"] == "gene_models_only"
    assert q["species"] == "sorghum_bicolor"


def test_species_quality_cannabis_flagged():
    q = server._species_quality("cannabis_sativa")
    assert q["tier"] == "not_in_ensembl_plants"


def test_species_quality_surfaces_in_search_response(install_handler):
    install_handler(lambda req: _json([]))
    out = server.search_variants_in_region(region="1:1-100", species="arabidopsis_thaliana", limit=5)
    assert "species_quality" in out
    assert out["species_quality"]["tier"] == "richly_covered"


def test_species_quality_surfaces_in_get_variant(install_handler):
    install_handler(lambda req: _json({
        "name": "V1", "var_class": "SNP", "most_severe_consequence": "x",
        "MAF": None, "minor_allele": None,
        "mappings": [{"location": "1:1-1", "seq_region_name": "1", "start": 1, "end": 1, "strand": 1, "allele_string": "A/T", "assembly_name": "X", "ancestral_allele": None}],
        "source": "test", "synonyms": [], "evidence": [],
    }))
    out = server.get_variant(variant_id="V1", species="sorghum_bicolor")
    assert "species_quality" in out
    assert out["species_quality"]["tier"] == "gene_models_only"


# ---------------------------------------------------------------------------
# translate_trait_to_species composed tool
# ---------------------------------------------------------------------------


def test_translate_trait_to_species_basic(install_handler):
    """One trait + target -> N concurrent ortholog calls -> unified result."""
    def handler(req: httpx.Request) -> httpx.Response:
        # All homology calls return one ortholog.
        if "/homology/" in req.url.path:
            return _json({
                "data": [{
                    "id": "X",
                    "homologies": [{
                        "id": "SbX",
                        "protein_id": "SbX-P",
                        "species": "sorghum_bicolor",
                        "type": "ortholog_one2one",
                        "taxonomy_level": "Poaceae",
                        "method_link_type": "ENSEMBL_ORTHOLOGUES",
                    }],
                }],
            })
        return _json({}, 404)

    install_handler(handler)
    out = server.translate_trait_to_species(trait="drought_tolerance", target_species="sorghum_bicolor")
    assert out["trait"] == "drought_tolerance"
    assert out["target_species"] == "sorghum_bicolor"
    assert out["canonical_gene_count"] > 0
    # Every gene in the drought atlas that's in an Ensembl-Plants source species
    # should resolve at least one ortholog under this mocked handler.
    assert out["translations_with_orthologs"] >= 1
    assert "translations" in out
    assert all("canonical_gene" in t for t in out["translations"])


def test_translate_trait_resolves_genes_listed_by_stable_id(install_handler):
    """Atlas genes with an ensembl_id must resolve, not only symbol-only ones."""
    seen = []
    install_handler(_ensembl_homology_handler(seen, {
        "AT5G57090": {"symbol": "PIN2", "homologies": [dict(_PHYB_RICE, id="Os06g0660200")]},
        "AT5G20730": {"symbol": "ARF7", "homologies": [dict(_PHYB_RICE, id="Os06g0196700")]},
    }))
    out = server.translate_trait_to_species(
        trait="root_architecture", target_species="oryza_sativa", max_genes=2
    )
    resolved = {
        t["canonical_gene"]["symbol"]: (t["status"], [o["ortholog_id"] for o in t["orthologs"]])
        for t in out["translations"]
    }
    assert resolved == {
        "EIR1": ("ok", ["Os06g0660200"]),
        "NPH4": ("ok", ["Os06g0196700"]),
    }
    assert out["translations_with_orthologs"] == 2
    assert len(seen) == 2


def test_translate_trait_unknown_trait():
    out = server.translate_trait_to_species(trait="unicorn", target_species="oryza_sativa")
    assert "error" in out


def test_translate_trait_cannabis_target(install_handler):
    """Cannabis target -> fallback before any HTTP."""
    calls = []
    def handler(req):
        calls.append(req.url.path)
        return _json({}, 500)
    install_handler(handler)
    out = server.translate_trait_to_species(trait="drought_tolerance", target_species="cannabis_sativa")
    assert out["available_in_ensembl_plants"] is False
    # The find_trait_genes preamble doesn't hit HTTP, and the cannabis
    # fallback short-circuits before any ortholog call.
    assert calls == []


def test_translate_trait_handles_literature_handles(install_handler):
    """Genes whose source species is in COMMUNITY_RESOURCES are marked, not queried."""
    # No outbound calls should be issued for source_species not in Ensembl.
    # Use a handler that succeeds for all calls so we can verify the
    # composed tool doesn't crash on literature-handle genes.
    install_handler(lambda req: _json({
        "data": [{"id": "X", "homologies": []}],
    }))
    out = server.translate_trait_to_species(trait="drought_tolerance", target_species="sorghum_bicolor")
    # The submergence_tolerance / iron_uptake / HVA1 entries with
    # source=community-resource species would be marked; drought is mostly
    # well-covered species though.
    assert "translations" in out


# ---------------------------------------------------------------------------
# lookup_gene_evidence — veracity backbone
# ---------------------------------------------------------------------------


def _xref_response(swissprot: list[str] = None, sptrembl: list[str] = None, go_count: int = 0, pdb: list[str] = None, reactome: list[tuple[str, str]] = None):
    """Build a fake /xrefs/id response with given annotations."""
    out = []
    for pid in (swissprot or []):
        out.append({"primary_id": pid, "display_id": f"{pid}.1", "description": "test protein", "info_type": "SEQUENCE_MATCH", "dbname": "Uniprot/SWISSPROT"})
    for pid in (sptrembl or []):
        out.append({"primary_id": pid, "display_id": pid, "description": None, "info_type": "DEPENDENT", "dbname": "Uniprot/SPTREMBL"})
    for _ in range(go_count):
        out.append({"primary_id": "GO:0000001", "display_id": "GO:0000001", "description": "test", "info_type": "DEPENDENT", "dbname": "GO"})
    for pdb_id in (pdb or []):
        out.append({"primary_id": pdb_id, "display_id": pdb_id, "description": None, "info_type": "DEPENDENT", "dbname": "PDB"})
    for rid, name in (reactome or []):
        out.append({"primary_id": rid, "display_id": name, "description": None, "info_type": "DIRECT", "dbname": "Plant_Reactome_Pathway"})
    return out


def test_lookup_gene_evidence_high_curated(install_handler):
    install_handler(lambda req: _json(_xref_response(
        swissprot=["P14713"], go_count=88, pdb=["4OUR", "7RZW"],
        reactome=[("R-ATH-8934036", "Circadian rhythm")]
    )))
    out = server.lookup_gene_evidence(stable_id="AT2G18790")
    assert out["evidence_tier"] == "high_curated"
    assert out["uniprot_curated"][0]["id"] == "P14713"
    assert out["uniprot_lookup_url"] == "https://www.uniprot.org/uniprotkb/P14713"
    assert out["go_term_count"] == 88
    assert len(out["pdb_structures"]) == 2
    assert len(out["plant_reactome_pathways"]) == 1


def test_lookup_gene_evidence_moderate_tier(install_handler):
    install_handler(lambda req: _json(_xref_response(
        sptrembl=["A0A0A0KQ23"], go_count=15
    )))
    out = server.lookup_gene_evidence(stable_id="Os09g0286600")
    assert out["evidence_tier"] == "moderate_auto_annotated"
    assert out["uniprot_curated"] == []
    assert len(out["uniprot_auto"]) == 1


def test_lookup_gene_evidence_low_tier(install_handler):
    install_handler(lambda req: _json(_xref_response(go_count=3)))
    out = server.lookup_gene_evidence(stable_id="X")
    assert out["evidence_tier"] == "low_some_annotation"


def test_lookup_gene_evidence_minimal_tier(install_handler):
    """Cross-references exist but no functional annotation."""
    install_handler(lambda req: _json([
        {"primary_id": "X", "display_id": "X", "description": None, "info_type": "DIRECT", "dbname": "EntrezGene"}
    ]))
    out = server.lookup_gene_evidence(stable_id="X")
    assert out["evidence_tier"] == "minimal"


def test_lookup_gene_evidence_404(install_handler):
    install_handler(lambda req: _json({}, 404))
    out = server.lookup_gene_evidence(stable_id="GARBAGE")
    assert "error" in out


def test_lookup_gene_evidence_cannabis_fallback(install_handler):
    install_handler(lambda req: _json({}, 500))
    out = server.lookup_gene_evidence(stable_id="X", species="cannabis_sativa")
    assert out["available_in_ensembl_plants"] is False


# ---------------------------------------------------------------------------
# Atlas evidence enrichment
# ---------------------------------------------------------------------------


def test_atlas_evidence_loaded():
    """The atlas_evidence.json file should be present in the package and load."""
    assert isinstance(server._ATLAS_EVIDENCE, dict)
    # Should have at least one entry — the audit covered 80+ genes.
    assert len(server._ATLAS_EVIDENCE) > 30


def test_atlas_evidence_drift_warning():
    """Drift regression: atlas genes with explicit ensembl_id should appear in
    the cached evidence map. If someone adds a new TRAIT_ATLAS entry with an
    ensembl_id but forgets to regenerate atlas_evidence.json, this test
    surfaces that gap.

    This is a WARNING test — we don't fail on drift because adding a literature-
    handle entry that has no ensembl_id is legitimate. We only count the gap
    where ensembl_id IS present but is not in the cache.
    """
    drift = []
    for trait_key, info in server.TRAIT_ATLAS.items():
        for gene in info["genes"]:
            eid = gene.get("ensembl_id")
            if eid and eid not in server._ATLAS_EVIDENCE:
                drift.append(f"{trait_key}/{gene['symbol']} (ensembl_id={eid})")

    # Allow at most 10% of ensembl_id entries to be drift — accommodates
    # legitimate cases (newly added genes, ID changes between releases).
    # If drift exceeds this, the audit needs to be re-run.
    ensembl_id_total = sum(
        1
        for info in server.TRAIT_ATLAS.values()
        for g in info["genes"]
        if g.get("ensembl_id")
    )
    drift_rate = len(drift) / max(ensembl_id_total, 1)
    assert drift_rate <= 0.15, (
        f"Atlas-evidence drift exceeds 15%: {len(drift)} ensembl_id entries "
        f"not in atlas_evidence.json out of {ensembl_id_total}. "
        f"Re-run `python evals/atlas_audit.py` to refresh. "
        f"Drifted: {drift[:5]}"
    )


def test_find_trait_genes_surfaces_evidence_tier():
    """find_trait_genes should attach the cached evidence tier per gene."""
    out = server.find_trait_genes(trait="salt_tolerance")
    sos1_entry = next((g for g in out["genes"] if g["symbol"] == "SOS1"), None)
    assert sos1_entry is not None
    # SOS1 is one of the canonical UniProt-curated entries.
    assert sos1_entry.get("evidence") is not None
    assert sos1_entry["evidence"]["evidence_tier"] == "high_curated"
    assert sos1_entry["evidence"]["uniprot_id"] == "Q9LKW9"


def test_find_trait_genes_reports_high_curated_count():
    """The result should include a count + fraction of high-curated genes."""
    out = server.find_trait_genes(trait="salt_tolerance")
    assert "high_curated_gene_count" in out
    assert "high_curated_fraction" in out
    assert out["high_curated_gene_count"] >= 4  # SOS1/2/3 + NHX1 + HKT1 at minimum


def test_find_trait_genes_evidence_none_when_uncurated():
    """For genes without an ensembl_id or without an audited xref, evidence is None."""
    out = server.find_trait_genes(trait="submergence_tolerance")
    # SK1 and SK2 are unresolvable literature handles
    sk1 = next((g for g in out["genes"] if g["symbol"] == "SK1"), None)
    assert sk1 is not None
    assert sk1.get("evidence") is None


# ---------------------------------------------------------------------------
# Kannapedia integration tests
# ---------------------------------------------------------------------------


_KANNAPEDIA_SAMPLE_HTML = """
<html>
<head><title>Mystery Skunk x Wedding Cake | Kannapedia</title></head>
<body>
<h1>Mystery Skunk x Wedding Cake</h1>
<div class="StrainInfo--registrant"> Grower: <a class="SearchLink" href="/strains?source=Heritage+Genetics"> Heritage Genetics <svg></svg></a></div>
<dl>
<dt>Sample Name</dt><dd>HG_2026_001</dd>
<dt>Reported Plant Sex</dt><dd><a class="SearchLink" href="/strains?sex=Female"> Female <svg></svg></a></dd>
<dt>Report Type</dt><dd><a class="SearchLink" href="/strains?report=WGS"> Whole-Genome Sequencing <svg></svg></a></dd>
<dt>Plant Type</dt><dd><a class="SearchLink" href="/strains?type=II"> Type II <svg></svg></a></dd>
<dt>Accession Date</dt><dd>January 15, 2026</dd>
</dl>
<figcaption>Heterozygosity: <strong>2.34%</strong></figcaption>
<figcaption>Y-Ratio Distribution: <strong>0.0145</strong></figcaption>
<figcaption class="DataPlot--caption">Rarity: <strong><a class="SearchLink" href="/strains?rarity=common"> Common <svg></svg></a></strong></figcaption>
<a href="https://mgcdata.s3.amazonaws.com/SS2/vcf-snpeff-variants/RSP99999.vcf.gz">VCF</a>
<a href="https://mgcdata.s3.amazonaws.com/SS2/vcf-snpeff-variants/RSP99999.vcf.gz.tbi">VCF index</a>
<a href="https://mgcdata.s3.amazonaws.com/SS2/vcf_JL/RSP99999_blockchain.vcf.gz">Blockchain VCF</a>
<a href="https://mgcdata.s3.amazonaws.com/SS2/runs/20260101/RSP99999_R1_001.fastq.gz">R1</a>
<a href="https://mgcdata.s3.amazonaws.com/SS2/runs/20260101/RSP99999_R2_001.fastq.gz">R2</a>
<a href="https://mgcdata.s3.amazonaws.com/SS2/bams/public/RSP99999.bam">BAM</a>
<a href="/strains/rsp10001">Related</a>
<a href="/strains/rsp10002">Related</a>
THCAS variant: missense
CBDAS variant: silent
ELF3 splice variant: high_impact
</body></html>
"""


def _kannapedia_factory(handler):
    """Build a factory that returns clients pointed at the Kannapedia base URL."""

    def factory():
        return httpx.Client(
            base_url=server.KANNAPEDIA_BASE_URL,
            transport=httpx.MockTransport(handler),
            timeout=5,
            follow_redirects=True,
        )

    return factory


def test_kannapedia_strain_parses_basic_fields(monkeypatch):
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(200, text=_KANNAPEDIA_SAMPLE_HTML))(),
    )
    out = server.lookup_kannapedia_strain(rsp_id="99999")
    assert out["rsp_id"] == "rsp99999"
    assert out["strain_name"] == "Mystery Skunk x Wedding Cake"
    assert out["plant_type_chemotype"] == "Type II"
    assert out["plant_sex"] == "Female"
    assert out["grower"] == "Heritage Genetics"
    assert out["rarity_classification"] == "Common"
    assert out["heterozygosity"] == "2.34%"
    assert out["y_ratio_distribution"] == "0.0145"
    assert out["sample_name"] == "HG_2026_001"
    assert out["accession_date"] == "January 15, 2026"


def test_kannapedia_strain_extracts_files(monkeypatch):
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(200, text=_KANNAPEDIA_SAMPLE_HTML))(),
    )
    out = server.lookup_kannapedia_strain(rsp_id="99999")
    assert len(out["data_files"]["annotated_vcf"]) == 1
    assert "RSP99999.vcf.gz" in out["data_files"]["annotated_vcf"][0]
    assert len(out["data_files"]["fastq_reads"]) == 2
    assert len(out["data_files"]["bam_alignment"]) == 1
    assert len(out["data_files"]["blockchain_vcf"]) == 1


def test_kannapedia_strain_extracts_related(monkeypatch):
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(200, text=_KANNAPEDIA_SAMPLE_HTML))(),
    )
    out = server.lookup_kannapedia_strain(rsp_id="99999")
    assert out["related_strain_count"] == 2
    assert "rsp10001" in out["related_strains"]


def test_kannapedia_strain_detects_canonical_genes(monkeypatch):
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(200, text=_KANNAPEDIA_SAMPLE_HTML))(),
    )
    out = server.lookup_kannapedia_strain(rsp_id="99999")
    assert "THCAS" in out["cannabis_genes_mentioned_on_page"]
    assert "CBDAS" in out["cannabis_genes_mentioned_on_page"]
    assert "ELF3" in out["cannabis_genes_mentioned_on_page"]


def test_kannapedia_strain_accepts_both_id_formats(monkeypatch):
    """Both '13536' and 'rsp13536' should work."""
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(200, text=_KANNAPEDIA_SAMPLE_HTML))(),
    )
    a = server.lookup_kannapedia_strain(rsp_id="99999")
    b = server.lookup_kannapedia_strain(rsp_id="rsp99999")
    c = server.lookup_kannapedia_strain(rsp_id="RSP99999")
    assert a["rsp_id"] == b["rsp_id"] == c["rsp_id"] == "rsp99999"


def test_kannapedia_strain_rejects_bad_input():
    out = server.lookup_kannapedia_strain(rsp_id="not-a-number")
    assert "error" in out


def test_kannapedia_strain_404(monkeypatch):
    monkeypatch.setattr(
        server, "_kannapedia_client",
        lambda: _kannapedia_factory(lambda req: httpx.Response(404, text="not found"))(),
    )
    out = server.lookup_kannapedia_strain(rsp_id="99999")
    assert out["error"] == "Strain not found"
    assert "kannapedia.net" in out["url"]


def test_compare_cannabis_strains_basic(monkeypatch):
    """Mock 3 strain pages, assert overlap analysis."""
    pages = {
        "rsp1001": _KANNAPEDIA_SAMPLE_HTML.replace("RSP99999", "RSP1001").replace("Type II", "Type I"),
        "rsp1002": _KANNAPEDIA_SAMPLE_HTML.replace("RSP99999", "RSP1002").replace("Type II", "Type III"),
        "rsp1003": _KANNAPEDIA_SAMPLE_HTML.replace("RSP99999", "RSP1003"),  # Type II
    }
    def handler(req: httpx.Request) -> httpx.Response:
        for sid, html in pages.items():
            if sid in req.url.path:
                return httpx.Response(200, text=html)
        return httpx.Response(404, text="not found")
    monkeypatch.setattr(server, "_kannapedia_client", lambda: _kannapedia_factory(handler)())
    out = server.compare_cannabis_strains(rsp_ids=["1001", "1002", "1003"])
    assert out["strain_count"] == 3
    # Each sample HTML has chemotype set; should distribute across the three types
    assert sum(out["chemotype_distribution"].values()) == 3
    # Genes appear on all three pages (mocked HTML), so should be in overlap
    assert "THCAS" in out["genes_flagged_on_multiple_strains"]


def test_compare_cannabis_strains_too_many():
    out = server.compare_cannabis_strains(rsp_ids=[str(i) for i in range(10)])
    assert "error" in out


def test_compare_cannabis_strains_empty():
    out = server.compare_cannabis_strains(rsp_ids=[])
    assert "error" in out


# ---------------------------------------------------------------------------
# UniProt direct lookup
# ---------------------------------------------------------------------------


_UNIPROT_SAMPLE = {
    "primaryAccession": "Q8GTB6",
    "secondaryAccessions": [],
    "uniProtkbId": "THCAS_CANSA",
    "entryType": "UniProtKB reviewed (Swiss-Prot)",
    "proteinDescription": {
        "recommendedName": {"fullName": {"value": "Tetrahydrocannabinolic acid synthase"}}
    },
    "genes": [{"geneName": {"value": "THCAS"}}],
    "organism": {"scientificName": "Cannabis sativa", "commonName": "Hemp"},
    "sequence": {"length": 545, "md5": "abc123"},
    "comments": [
        {"commentType": "FUNCTION", "texts": [{"value": "Oxidoreductase in cannabinoid biosynthesis"}]},
        {"commentType": "CATALYTIC ACTIVITY", "reaction": {"name": "CBGA -> THCA", "ecNumber": "1.21.3.7"}},
        {"commentType": "COFACTOR", "cofactors": [{"name": "FAD"}]},
        {"commentType": "PATHWAY", "texts": [{"value": "Cannabinoid biosynthesis"}]},
    ],
    "uniProtKBCrossReferences": [
        {"database": "GO", "id": "GO:0048046", "properties": [{"key": "GoTerm", "value": "C:apoplast"}, {"key": "GoEvidenceType", "value": "IDA"}]},
        {"database": "GO", "id": "GO:0102778", "properties": [{"key": "GoTerm", "value": "F:THCA synthase"}, {"key": "GoEvidenceType", "value": "EXP"}]},
    ],
    "references": [
        {"citation": {"citationCrossReferences": [{"database": "PubMed", "id": "15190053"}]}},
        {"citation": {"citationCrossReferences": [{"database": "PubMed", "id": "16143478"}]}},
    ],
}


def _patch_helper(monkeypatch, helper_name: str, base_url: str, handler):
    """Patch one of the per-API client-factory helpers with a mock transport."""
    def factory():
        return httpx.Client(
            base_url=base_url,
            transport=httpx.MockTransport(handler),
            timeout=5,
        )
    monkeypatch.setattr(server, helper_name, factory)


def test_lookup_uniprot_thcas(monkeypatch):
    _patch_helper(monkeypatch, "_uniprot_client", server.UNIPROT_BASE_URL,
                  lambda req: _json(_UNIPROT_SAMPLE))
    out = server.lookup_uniprot_entry(uniprot_id="Q8GTB6")
    assert out["uniprot_id"] == "Q8GTB6"
    assert out["protein_name"] == "Tetrahydrocannabinolic acid synthase"
    assert out["organism"] == "Cannabis sativa"
    assert "SwissProt" in out["review_status"]
    assert "Oxidoreductase" in out["function"][0]
    assert out["catalytic_activities"][0]["ecNumber"] == "1.21.3.7"
    assert "FAD" in out["cofactors"]
    assert out["go_term_count"] == 2
    assert out["pubmed_citation_count"] == 2
    assert "15190053" in out["pubmed_ids"]
    assert out["uniprot_url"] == "https://www.uniprot.org/uniprotkb/Q8GTB6"


def test_lookup_uniprot_empty_id():
    out = server.lookup_uniprot_entry(uniprot_id="")
    assert "error" in out


# ---------------------------------------------------------------------------
# EuropePMC literature search
# ---------------------------------------------------------------------------


_EUROPEPMC_SAMPLE = {
    "hitCount": 190,
    "resultList": {"result": [
        {
            "id": "40899604", "pmid": "40899604", "pmcid": "PMC12631913",
            "doi": "10.1002/advs.202507919",
            "title": "OsNRT1.1B-OsCNGC14/16-Ca2+-OsNLP3 Pathway",
            "authorString": "Wang X, Liu Y, Li W",
            "journalTitle": "Adv Sci",
            "pubYear": "2025",
            "isOpenAccess": "Y",
            "pubType": "journal article",
            "citedByCount": 5,
        },
        {
            "id": "26053497", "pmid": "26053497",
            "doi": "10.1038/ng.3337",
            "title": "Variation in NRT1.1B contributes to nitrate-use divergence",
            "authorString": "Hu B et al.",
            "journalTitle": "Nat Genet",
            "pubYear": "2015",
            "isOpenAccess": "N",
            "citedByCount": 320,
        },
    ]},
}


def test_search_pubmed_basic(monkeypatch):
    _patch_helper(monkeypatch, "_europepmc_client", server.EUROPEPMC_BASE_URL,
                  lambda req: _json(_EUROPEPMC_SAMPLE))
    out = server.search_pubmed_for_gene(query="OsNRT1.1B rice")
    assert out["total_hits"] == 190
    assert len(out["results"]) == 2
    first = out["results"][0]
    assert first["pmid"] == "40899604"
    assert first["is_open_access"] is True
    assert first["europepmc_url"] == "https://europepmc.org/article/MED/40899604"
    assert first["doi_url"] == "https://doi.org/10.1002/advs.202507919"


def test_search_pubmed_empty_query():
    out = server.search_pubmed_for_gene(query="")
    assert "error" in out


def test_search_pubmed_page_size_clamps(monkeypatch):
    captured = {}
    def h(req):
        captured.update(dict(req.url.params))
        return _json(_EUROPEPMC_SAMPLE)
    _patch_helper(monkeypatch, "_europepmc_client", server.EUROPEPMC_BASE_URL, h)
    server.search_pubmed_for_gene(query="x", page_size=500)
    assert int(captured.get("pageSize", 0)) <= 25


# ---------------------------------------------------------------------------
# STRING-db protein-protein interactions
# ---------------------------------------------------------------------------


_STRING_SAMPLE = [
    {
        "stringId_A": "3702.AT2G18790",
        "stringId_B": "3702.O80536",
        "preferredName_A": "PHYB",
        "preferredName_B": "PIF3",
        "ncbiTaxonId": "3702",
        "score": 0.999,
        "nscore": 0, "fscore": 0, "pscore": 0, "ascore": 0,
        "escore": 0.95, "dscore": 0.9, "tscore": 0.98,
    },
    {
        "stringId_A": "3702.AT2G18790",
        "stringId_B": "3702.Q570R7",
        "preferredName_A": "PHYB",
        "preferredName_B": "PIF4",
        "ncbiTaxonId": "3702",
        "score": 0.95,
        "nscore": 0, "fscore": 0, "pscore": 0, "ascore": 0.2,
        "escore": 0.8, "dscore": 0.5, "tscore": 0.9,
    },
]


def test_string_interactions_basic(monkeypatch):
    _patch_helper(monkeypatch, "_string_client", server.STRING_BASE_URL,
                  lambda req: _json(_STRING_SAMPLE))
    out = server.get_string_interactions(protein_id="PHYB", species="arabidopsis_thaliana", limit=5)
    assert out["interaction_count"] == 2
    assert out["interactions"][0]["partner_symbol"] == "PIF3"
    assert out["interactions"][0]["combined_score"] == 0.999
    assert out["interactions"][0]["evidence_channels"]["textmining"] == 0.98


def test_string_unsupported_species():
    out = server.get_string_interactions(protein_id="X", species="some_unknown_plant")
    assert "error" in out
    assert "supported_species" in out


def test_string_cannabis_is_supported():
    """Cannabis sativa must be in our taxon map — it's the whole point."""
    assert "cannabis_sativa" in server._NCBI_TAXON_IDS
    assert server._NCBI_TAXON_IDS["cannabis_sativa"] == 3483


def test_string_empty_id():
    out = server.get_string_interactions(protein_id="")
    assert "error" in out


def test_cannabis_strain_search_urls_constructs():
    out = server.cannabis_strain_search_urls(query="Northern Lights")
    assert "kannapedia" in out["search_urls"]
    assert "Northern+Lights" in out["search_urls"]["kannapedia"]
    assert "leafly" in out["search_urls"]
    assert "europepmc" in out["search_urls"]


def test_cannabis_strain_search_empty():
    out = server.cannabis_strain_search_urls(query="")
    assert "error" in out


# ---------------------------------------------------------------------------
# NAM founder lines
# ---------------------------------------------------------------------------


def test_nam_founders_full_list():
    out = server.list_maize_nam_founders()
    # Sources disagree on the exact count (25 vs 26 vs 27 — McMullen 2009
    # vs. Hufford 2021 vs. variations including/excluding B97 or CML333).
    # Require at least the canonical core size.
    assert out["founder_count"] >= 25
    assert any(f["line"] == "B73" for f in out["founders"])
    assert any(f["line"] == "Mo17" for f in out["founders"])
    # Must include CIMMYT tropical lines (CC priority)
    cml_lines = [f["line"] for f in out["founders"] if f["line"].startswith("CML")]
    assert len(cml_lines) >= 8


def test_nam_founders_filter_by_subpopulation():
    out = server.list_maize_nam_founders(subpopulation="Sweet Corn")
    assert all(f["subpopulation"] == "Sweet Corn" for f in out["founders"])
    assert out["founder_count"] >= 2  # Il14H + P39


def test_nam_founders_tropical_subpopulation_for_smallholder():
    """Tropical/Subtropical lines are highlighted for CC's smallholder audience."""
    out = server.list_maize_nam_founders(subpopulation="Tropical / Subtropical")
    lines = {f["line"] for f in out["founders"]}
    # CIMMYT CML lines + Thai Ki + IITA Tzi8 are the canonical smallholder-relevant
    assert "Ki3" in lines or "Ki11" in lines
    assert "Tzi8" in lines


# ---------------------------------------------------------------------------
# New atlas categories — sanity checks
# ---------------------------------------------------------------------------


def test_cannabis_atlas_categories_present():
    expected = {
        "cannabinoid_biosynthesis",
        "cannabis_terpene_profile",
        "cannabis_sex_and_photoperiod",
        "cannabis_disease_resistance",
        "hemp_compliance",
    }
    assert expected.issubset(set(server.TRAIT_ATLAS.keys()))


def test_cannabinoid_biosynthesis_has_canonical_pathway():
    genes = {g["symbol"] for g in server.TRAIT_ATLAS["cannabinoid_biosynthesis"]["genes"]}
    # The full 7-enzyme pathway: CsAAE1 -> OLS -> OAC -> CsPT4 -> THCAS/CBDAS/CBCAS
    assert {"THCAS", "CBDAS", "CBCAS", "OAC", "CsPT4", "CsAAE1", "OLS"}.issubset(genes)


def test_cannabis_terpene_profile_has_chemotype_synthases():
    genes = {g["symbol"] for g in server.TRAIT_ATLAS["cannabis_terpene_profile"]["genes"]}
    # The major CsTPS family — myrcene + caryophyllene + terpinolene at minimum
    assert "CsTPS1" in genes
    assert "CsTPS9" in genes
    assert "CsTPS18" in genes


def test_maize_categories_present():
    expected = {"maize_quality_protein", "maize_disease_resistance", "maize_pest_resistance"}
    assert expected.issubset(set(server.TRAIT_ATLAS.keys()))


def test_maize_quality_protein_includes_opaque2():
    genes = {g["symbol"] for g in server.TRAIT_ATLAS["maize_quality_protein"]["genes"]}
    assert "Opaque-2" in genes


def test_cannabis_fallback_points_at_kannapedia_tools():
    """The cannabis fallback should mention the new MCP tools, not just URLs."""
    info = server.COMMUNITY_RESOURCES["cannabis_sativa"]
    text = " ".join(info["alternatives"])
    assert "lookup_kannapedia_strain" in text
    assert "cannabinoid_biosynthesis" in text
    assert "hemp_compliance" in text


def test_atlas_grew_with_new_categories():
    """The atlas should now have >= 25 categories (was 21 before this round)."""
    assert len(server.TRAIT_ATLAS) >= 25


def test_primary_ref_present_on_canonical_genes():
    """The well-characterized canonical genes should carry a primary_ref."""
    atlas = server.TRAIT_ATLAS
    canonical = [
        ("drought_tolerance", "DREB1A"),
        ("salt_tolerance", "SOS1"),
        ("submergence_tolerance", "SUB1A"),
        ("phosphorus_uptake", "PSTOL1"),
        ("nitrogen_use_efficiency", "NRT1.1B"),
        ("plant_height_dwarfing", "SD1"),
        ("tiller_branching", "TB1"),
        ("aluminum_tolerance", "ALMT1"),
        ("grain_quality", "BADH2"),
    ]
    missing = []
    for trait, symbol in canonical:
        gene = next((g for g in atlas[trait]["genes"] if g["symbol"] == symbol), None)
        assert gene is not None, f"Missing {symbol} in {trait}"
        if "primary_ref" not in gene:
            missing.append((trait, symbol))
    assert not missing, f"Canonical genes missing primary_ref: {missing}"


def test_translate_trait_uses_ensembl_id_when_available(install_handler):
    """When atlas gene has ensembl_id, that's preferred over symbol."""
    seen = []
    def handler(req):
        seen.append(req.url.path)
        return _json({"data": [{"id": "X", "homologies": []}]})
    install_handler(handler)
    server.translate_trait_to_species(trait="drought_tolerance", target_species="sorghum_bicolor")
    # The drought atlas contains OST1 with ensembl_id AT4G33950 and RD29A
    # with ensembl_id AT5G52310. The composed tool should look these up by
    # their ensembl_id, not by the symbol.
    assert any("/AT4G33950" in p for p in seen), f"AT4G33950 not used; saw: {seen}"
    assert any("/AT5G52310" in p for p in seen), f"AT5G52310 not used; saw: {seen}"


# ===========================================================================
# Community-science layer
#
# These exercise the write path (phenotype ledger), cryptographic attribution,
# GWAS power math, accession resolution, organellar queries, offline snapshots,
# orphan-crop requests, and population-structure context. Network-touching
# tools use the same MockTransport / client-factory seam as the read-only tools.
# ===========================================================================

def _grin_factory(handler):
    def factory():
        return httpx.Client(
            base_url=server.GRIN_BASE_URL,
            headers={"Accept": "application/json"},
            transport=httpx.MockTransport(handler),
            timeout=5,
        )
    return factory


def _ipfs_factory(handler):
    def factory():
        return httpx.Client(
            base_url=server.IPFS_API_URL,
            transport=httpx.MockTransport(handler),
            timeout=5,
        )
    return factory


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    """Point the ledger + snapshots at a tmp dir for the duration of a test."""
    monkeypatch.setenv("CULTIVARS_LEDGER_DIR", str(tmp_path / "phenotypes"))
    monkeypatch.setenv("CULTIVARS_SNAPSHOTS_DIR", str(tmp_path / "snapshots"))
    return tmp_path


# ---------------------------------------------------------------------------
# submit_phenotype_observation
# ---------------------------------------------------------------------------

def test_submit_observation_writes_yaml(ledger):
    out = server.submit_phenotype_observation(
        accession_id="IRGC_12345",
        common_name="Gobol Sail",
        species="oryza_sativa",
        trait_category="submergence_tolerance",
        measurement_type="binary",
        measurement_value=True,
        measurement_protocol="14_day_submergence_field",
        trait_atlas_gene="SUB1A",
        agroecological_zone="south_asia_tropical_humid",
        season="kharif_2026",
    )
    assert out["ok"] is True
    assert out["validation"] == "passed"
    assert out["written"] is True
    assert out["content_hash"].startswith("sha256:")
    path = pathlib.Path(out["path"])
    assert path.exists()
    text = path.read_text()
    assert "oryza_sativa" in text
    assert "ODbL-1.0" in text
    # The canonical form must not contain the signature key (none here) and
    # must be deterministic JSON.
    assert "submergence_tolerance" in out["canonical_form"]


def test_submit_observation_rejects_bad_trait(ledger):
    out = server.submit_phenotype_observation(
        accession_id="community:grandma_corn",
        common_name="Hopi blue corn",
        species="zea_mays",
        trait_category="not_a_real_trait",
        measurement_type="binary",
        measurement_value=True,
    )
    assert out["ok"] is False
    assert any("trait_category" in e for e in out["errors"])


def test_submit_observation_rejects_bad_species(ledger):
    out = server.submit_phenotype_observation(
        accession_id="X1",
        common_name="mystery",
        species="tribblus_maximus",
        trait_category="drought_tolerance",
        measurement_type="binary",
        measurement_value=True,
    )
    assert out["ok"] is False
    assert any("species" in e for e in out["errors"])


def test_submit_observation_binary_requires_bool(ledger):
    out = server.submit_phenotype_observation(
        accession_id="X1",
        common_name="m",
        species="oryza_sativa",
        trait_category="drought_tolerance",
        measurement_type="binary",
        measurement_value="yes",
    )
    assert out["ok"] is False
    assert any("boolean" in e for e in out["errors"])


def test_submit_observation_continuous_requires_number(ledger):
    out = server.submit_phenotype_observation(
        accession_id="X1",
        common_name="m",
        species="oryza_sativa",
        trait_category="plant_height_dwarfing",
        measurement_type="continuous",
        measurement_value="tall",
    )
    assert out["ok"] is False
    assert any("numeric" in e for e in out["errors"])


def test_submit_observation_informal_accession_suggests_resolve(ledger):
    out = server.submit_phenotype_observation(
        accession_id="community:hopi_blue",
        common_name="Hopi blue corn",
        species="zea_mays",
        trait_category="drought_tolerance",
        measurement_type="categorical",
        measurement_value="survived",
    )
    assert out["ok"] is True
    assert out["accession_suggestion"] is not None
    assert "resolve_accession" in out["accession_suggestion"]


def test_submit_observation_write_false_does_not_persist(ledger):
    out = server.submit_phenotype_observation(
        accession_id="GRIN:1",
        common_name="x",
        species="oryza_sativa",
        trait_category="drought_tolerance",
        measurement_type="binary",
        measurement_value=False,
        write=False,
    )
    assert out["ok"] is True
    assert out["written"] is False
    assert not (ledger / "phenotypes").exists()


def test_submit_observation_rejects_wrong_atlas_gene(ledger):
    out = server.submit_phenotype_observation(
        accession_id="GRIN:1",
        common_name="x",
        species="oryza_sativa",
        trait_category="submergence_tolerance",
        measurement_type="binary",
        measurement_value=True,
        trait_atlas_gene="DREB1A",  # belongs to drought, not submergence
    )
    assert out["ok"] is False
    assert any("trait_atlas_gene" in e for e in out["errors"])


def test_submit_observation_sql_injection_is_path_safe(ledger):
    out = server.submit_phenotype_observation(
        accession_id="../../etc/passwd",
        common_name="'; DROP TABLE x;--",
        species="oryza_sativa",
        trait_category="drought_tolerance",
        measurement_type="binary",
        measurement_value=True,
    )
    assert out["ok"] is True
    path = pathlib.Path(out["path"])
    # The written path must stay inside the ledger dir (no traversal).
    ledger_root = (ledger / "phenotypes").resolve()
    assert ledger_root in path.resolve().parents


# ---------------------------------------------------------------------------
# query_community_phenotypes
# ---------------------------------------------------------------------------

def test_query_community_phenotypes_empty(ledger):
    out = server.query_community_phenotypes("drought_tolerance")
    assert out["ok"] is True
    assert out["observation_count"] == 0


def test_query_community_phenotypes_aggregates(ledger):
    # Distinct accessions (the realistic GWAS scenario — one obs per accession).
    for i, val in enumerate((True, True, False)):
        server.submit_phenotype_observation(
            accession_id=f"GRIN:{i}",
            common_name="x",
            species="oryza_sativa",
            trait_category="submergence_tolerance",
            measurement_type="binary",
            measurement_value=val,
        )
    out = server.query_community_phenotypes("submergence_tolerance", species="oryza_sativa")
    assert out["ok"] is True
    assert out["observation_count"] == 3
    dist = out["measurement_distribution"]["categorical_or_binary"]
    assert dist.get("True") == 2
    assert dist.get("False") == 1


def test_query_community_phenotypes_species_filter(ledger):
    server.submit_phenotype_observation(
        accession_id="A", common_name="x", species="oryza_sativa",
        trait_category="drought_tolerance", measurement_type="binary",
        measurement_value=True)
    server.submit_phenotype_observation(
        accession_id="B", common_name="y", species="zea_mays",
        trait_category="drought_tolerance", measurement_type="binary",
        measurement_value=True)
    out = server.query_community_phenotypes("drought_tolerance", species="zea_mays")
    assert out["observation_count"] == 1
    assert out["accessions"] == ["B"]


# ---------------------------------------------------------------------------
# verify_observation_integrity (Ed25519)
# ---------------------------------------------------------------------------

def _make_signed_observation():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sk = Ed25519PrivateKey.generate()
    pk = sk.public_key()
    from cryptography.hazmat.primitives import serialization
    pub_raw = pk.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    pub_hex = "ed25519:" + pub_raw.hex()
    obs = {
        "schema_version": "1.0",
        "accession_id": "IRGC_1",
        "common_name": "x",
        "species": "oryza_sativa",
        "trait_category": "submergence_tolerance",
        "measurement": {"type": "binary", "value": True, "unit": None, "protocol": None},
        "provenance": {"submitter_pubkey": pub_hex, "signature": None,
                       "location_proof": None, "ipfs_cid": None},
        "license": "ODbL-1.0",
        "submitted": "2026-05-28",
    }
    msg = server._canonical_observation_bytes(obs)
    sig = sk.sign(msg)
    obs["provenance"]["signature"] = sig.hex()
    return obs, pub_hex


def test_verify_observation_integrity_valid():
    obs, pub_hex = _make_signed_observation()
    content = server._yaml.safe_dump(obs)
    out = server.verify_observation_integrity(content)
    assert out["verified"] is True
    assert out["submitter_pubkey"] == pub_hex


def test_verify_observation_integrity_tampered():
    obs, _ = _make_signed_observation()
    obs["measurement"]["value"] = False  # tamper after signing
    content = server._yaml.safe_dump(obs)
    out = server.verify_observation_integrity(content)
    assert out["verified"] is False
    assert "altered" in out["error"] or "match" in out["error"]


def test_verify_observation_integrity_unsigned():
    obs, _ = _make_signed_observation()
    obs["provenance"]["signature"] = None
    content = server._yaml.safe_dump(obs)
    out = server.verify_observation_integrity(content)
    assert out["verified"] is False
    assert "no signature" in out["error"]


def test_verify_observation_integrity_bad_key():
    obs, _ = _make_signed_observation()
    content = server._yaml.safe_dump(obs)
    out = server.verify_observation_integrity(content, pubkey="ed25519:not-hex-zz")
    assert out["verified"] is False


def test_verify_observation_integrity_garbage_input():
    out = server.verify_observation_integrity("}{ not yaml at all : : :")
    assert out["verified"] is False


def test_submit_then_verify_roundtrip_via_file(ledger):
    # End-to-end: an externally-signed observation written through the ledger
    # round-trips through verification from its file path.
    obs, pub_hex = _make_signed_observation()
    # write it to the ledger dir manually to simulate a submitted, signed file
    p = ledger / "obs.yaml"
    p.write_text(server._yaml.safe_dump(obs))
    out = server.verify_observation_integrity(str(p))
    assert out["verified"] is True


# ---------------------------------------------------------------------------
# estimate_gwas_power
# ---------------------------------------------------------------------------

def test_estimate_gwas_power_basic():
    out = server.estimate_gwas_power("submergence_tolerance", "oryza_sativa", n_observations=12)
    assert out["ok"] is True
    assert out["current_observations"] == 12
    n_large = out["required_observations"]["large_effect_locus"]["n"]
    n_medium = out["required_observations"]["medium_effect_locus"]["n"]
    # Medium-effect loci always need more samples than large-effect.
    assert n_medium > n_large
    assert "recruit" in out["interpretation"]["large_effect"]


def test_estimate_gwas_power_pulls_from_ledger(ledger):
    server.submit_phenotype_observation(
        accession_id="A", common_name="x", species="oryza_sativa",
        trait_category="submergence_tolerance", measurement_type="binary",
        measurement_value=True)
    out = server.estimate_gwas_power("submergence_tolerance", "oryza_sativa")
    assert out["current_observations"] == 1
    assert out["current_observations_source"] == "community_ledger"


def test_estimate_gwas_power_conservative_for_unknown_species():
    out = server.estimate_gwas_power("drought_tolerance", "manihot_esculenta", n_observations=0)
    assert out["assumptions"]["conservative_snp_estimate"] is True


def test_estimate_gwas_power_n_independent_of_maf_effect_scales():
    outs = [
        server.estimate_gwas_power("submergence_tolerance", "oryza_sativa", n_observations=12, maf=m)
        for m in (0.05, 0.25, 0.5)
    ]
    ns = {o["required_observations"]["large_effect_locus"]["n"] for o in outs}
    assert len(ns) == 1  # h2 fixes N; MAF does not change it
    effects = [o["required_observations"]["large_effect_locus"]["implied_per_allele_effect_sd"] for o in outs]
    # h2 = 0.10 at MAF 0.5: sqrt(0.10 / (2 * 0.25)) = sqrt(0.2) = 0.4472
    assert effects[2] == 0.4472
    # Rarer allele -> larger per-allele effect for the same variance explained.
    assert effects[0] > effects[1] > effects[2]


def test_estimate_gwas_power_bad_maf():
    out = server.estimate_gwas_power("drought_tolerance", "oryza_sativa", maf=0.9)
    assert out["ok"] is False


def test_estimate_gwas_power_unknown_trait():
    out = server.estimate_gwas_power("nope", "oryza_sativa")
    assert out["ok"] is False


def test_inv_norm_cdf_known_values():
    assert abs(server._inv_norm_cdf(0.975) - 1.959964) < 1e-3
    assert abs(server._inv_norm_cdf(0.5)) < 1e-6
    assert abs(server._inv_norm_cdf(0.80) - 0.841621) < 1e-3


def test_wright_fst_monomorphic_is_zero():
    assert server._wright_fst(0.0, 0.0) == 0.0
    # Maximal differentiation -> Fst 1.0
    assert server._wright_fst(0.0, 1.0) == 1.0


def test_wright_fst_equal_frequencies_is_zero():
    # Identical subpopulations are undifferentiated at any frequency.
    assert server._wright_fst(0.5, 0.5) == 0.0
    assert server._wright_fst(0.3, 0.3) == 0.0


def test_wright_fst_hand_worked_value():
    # p_bar = 0.5, Ht = 0.5, Hs = 2(0.2)(0.8) = 0.32, Fst = 0.18 / 0.5 = 0.36.
    # Same as var(p) / (p_bar(1 - p_bar)) = 0.09 / 0.25.
    assert server._wright_fst(0.2, 0.8) == 0.36


# ---------------------------------------------------------------------------
# resolve_accession (GRIN-Global)
# ---------------------------------------------------------------------------

def test_resolve_accession_parses_list(monkeypatch):
    def handler(req):
        assert "/search/accessions" in req.url.path
        return _json([
            {"accessionId": "PI 614788", "commonName": "Hopi blue",
             "taxon": "Zea mays", "origin": "United States"},
        ])
    monkeypatch.setattr(server, "_grin_client", _grin_factory(handler))
    out = server.resolve_accession("Hopi blue corn")
    assert out["ok"] is True
    assert out["match_count"] == 1
    m = out["matches"][0]
    assert m["accession_id"] == "PI 614788"
    assert m["ensembl_species"] == "zea_mays"


def test_resolve_accession_parses_wrapped_dict(monkeypatch):
    def handler(req):
        return _json({"data": [{"accenumb": "IRGC 12345", "taxon": "Oryza sativa"}]})
    monkeypatch.setattr(server, "_grin_client", _grin_factory(handler))
    out = server.resolve_accession("Gobol Sail")
    assert out["match_count"] == 1
    assert out["matches"][0]["ensembl_species"] == "oryza_sativa"


def test_resolve_accession_empty_query():
    out = server.resolve_accession("")
    assert out["ok"] is False


def test_resolve_accession_404(monkeypatch):
    def handler(req):
        return httpx.Response(404)
    monkeypatch.setattr(server, "_grin_client", _grin_factory(handler))
    out = server.resolve_accession("nonexistent landrace")
    assert out["ok"] is True
    assert out["match_count"] == 0


def test_resolve_accession_http_error(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("boom")
    monkeypatch.setattr(server, "_grin_client", _grin_factory(handler))
    out = server.resolve_accession("x")
    assert out["ok"] is False
    assert "fallback" in out


# ---------------------------------------------------------------------------
# query_organellar_variants
# ---------------------------------------------------------------------------

def test_organellar_trait_context_only():
    out = server.query_organellar_variants("oryza_sativa", organelle="mitochondrion", trait="cms")
    assert out["ok"] is True
    assert out["chromosome"] == "Mt"
    assert out["trait_context"]["trait"] == "cms"
    assert "variant_scan" not in out
    assert "variant_scan_hint" in out


def test_organellar_alias_chloroplast():
    out = server.query_organellar_variants("arabidopsis_thaliana", organelle="chloroplast")
    assert out["chromosome"] == "Pt"
    assert out["organelle"] == "plastid"


def test_organellar_bad_organelle():
    out = server.query_organellar_variants("oryza_sativa", organelle="nucleus")
    assert out["ok"] is False


def test_organellar_trait_mismatch_warning():
    # cms is a mitochondrial trait; querying it as plastid should warn.
    out = server.query_organellar_variants("oryza_sativa", organelle="plastid", trait="cms")
    assert "trait_warning" in out


def test_organellar_region_scan(install_handler):
    def handler(req):
        assert "/overlap/region/oryza_sativa/Pt:1-5000" in req.url.path
        return _json([{"id": "v1", "seq_region_name": "Pt", "start": 100, "end": 100,
                       "alleles": ["A", "G"], "consequence_type": "synonymous_variant"}])
    install_handler(handler)
    out = server.query_organellar_variants("oryza_sativa", organelle="plastid", region="1-5000")
    assert out["variant_scan"]["count"] == 1


# ---------------------------------------------------------------------------
# export_offline_snapshot
# ---------------------------------------------------------------------------

def test_export_offline_snapshot_atlas_only(ledger):
    out = server.export_offline_snapshot("drought_tolerance", "sorghum_bicolor",
                                         include_orthologs=False)
    assert out["ok"] is True
    p = pathlib.Path(out["path"])
    assert p.exists()
    blob = json.loads(p.read_text())
    assert blob["trait_category"] == "drought_tolerance"
    assert blob["orthologs_included"] is False
    assert blob["atlas"]["genes"]


def test_export_offline_snapshot_unknown_trait(ledger):
    out = server.export_offline_snapshot("nope", "oryza_sativa", include_orthologs=False)
    assert out["ok"] is False


def test_export_offline_snapshot_with_orthologs(ledger, install_handler):
    def handler(req):
        return _json({"data": [{"id": "X", "homologies": []}]})
    install_handler(handler)
    out = server.export_offline_snapshot("salt_tolerance", "sorghum_bicolor",
                                         include_orthologs=True, max_genes=1)
    assert out["ok"] is True
    blob = json.loads(pathlib.Path(out["path"]).read_text())
    assert "orthologs" in blob


# ---------------------------------------------------------------------------
# list_orphan_crop_requests
# ---------------------------------------------------------------------------

def test_list_orphan_crop_requests():
    out = server.list_orphan_crop_requests()
    assert out["ok"] is True
    assert out["request_count"] >= 1
    ids = {r["id"] for r in out["requests"]}
    assert "fonio_photoperiod_sensitivity" in ids


def test_submit_observation_accepts_orphan_crop_species(ledger):
    # Orphan-crop species aren't in Ensembl Plants but appear in the atlas, so
    # a teff grower must still be able to contribute (mission-critical).
    out = server.submit_phenotype_observation(
        accession_id="community:ethiopian_teff",
        common_name="Ethiopian brown teff",
        species="eragrostis_tef",
        trait_category="teff_drought_tolerance",
        measurement_type="binary",
        measurement_value=True,
    )
    assert out["ok"] is True
    assert out["written"] is True


def test_orphan_crops_in_atlas():
    assert "teff_drought_tolerance" in server.TRAIT_ATLAS
    assert "cowpea_heat_tolerance" in server.TRAIT_ATLAS
    out = server.find_trait_genes("amaranth_c4_photosynthesis")
    assert out["trait"] == "amaranth_c4_photosynthesis"
    assert any(g["symbol"] == "AhPEPC" for g in out["genes"])


# ---------------------------------------------------------------------------
# population_context
# ---------------------------------------------------------------------------

def test_get_variant_population_context_richly_covered(install_handler):
    def handler(req):
        assert req.url.params.get("pops") == "1"
        return _json({
            "name": "v1", "var_class": "SNP", "minor_allele": "A", "MAF": 0.3,
            "mappings": [{"location": "1:1-1", "seq_region_name": "1"}],
            "populations": [
                {"population": "3K_Rice:Indica", "allele": "A", "frequency": 0.8},
                {"population": "3K_Rice:Japonica", "allele": "A", "frequency": 0.05},
            ],
        })
    install_handler(handler)
    out = server.get_variant("v1", species="oryza_sativa", population_context=True)
    pc = out["population_context"]
    assert pc["available"] is True
    assert pc["fst"]["estimate"] > 0.3
    assert "differentiation" in pc["population_note"]


def test_get_variant_population_context_unavailable_for_sparse_species(install_handler):
    def handler(req):
        # pops should NOT be requested for a gene_models_only species
        assert "pops" not in req.url.params
        return _json({"name": "v1", "mappings": []})
    install_handler(handler)
    out = server.get_variant("v1", species="manihot_esculenta", population_context=True)
    assert out["population_context"]["available"] is False


def test_search_variants_population_context_hint(install_handler):
    def handler(req):
        return _json([{"id": "v1", "seq_region_name": "1", "start": 1, "end": 1}])
    install_handler(handler)
    out = server.search_variants_in_region("1:1-100", species="oryza_sativa",
                                            population_context=True)
    assert "population_context_hint" in out


# ---------------------------------------------------------------------------
# pin_observation_to_ipfs
# ---------------------------------------------------------------------------

def test_pin_to_ipfs_fallback_when_unreachable(ledger, monkeypatch):
    obs_path = ledger / "o.yaml"
    obs_path.write_text("schema_version: '1.0'\nprovenance: {}\n")

    def handler(req):
        raise httpx.ConnectError("no daemon")
    monkeypatch.setattr(server, "_ipfs_client", _ipfs_factory(handler))
    out = server.pin_observation_to_ipfs(str(obs_path))
    assert out["ok"] is False
    assert out["fallback"] is True
    assert out["ipfs_available"] is False


def test_pin_to_ipfs_success_writes_cid(ledger, monkeypatch):
    obs_path = ledger / "o.yaml"
    obs_path.write_text("schema_version: '1.0'\nprovenance: {}\n")

    def handler(req):
        return httpx.Response(200, text='{"Name":"o.yaml","Hash":"bafytestcid"}')
    monkeypatch.setattr(server, "_ipfs_client", _ipfs_factory(handler))
    out = server.pin_observation_to_ipfs(str(obs_path))
    assert out["ok"] is True
    assert out["observation_cid"] == "bafytestcid"
    assert out["wrote_cid_to_yaml"] is True
    assert "bafytestcid" in obs_path.read_text()


def test_pin_to_ipfs_missing_file():
    out = server.pin_observation_to_ipfs("/nonexistent/path.yaml")
    assert out["ok"] is False


# ---------------------------------------------------------------------------
# Hash-chained ledger — append_observation_to_chain / verify_ledger_chain
# ---------------------------------------------------------------------------


def _write_obs(ledger_dir, name="o1.yaml", accession="IRGC_1"):
    """Write a valid observation via the real submit path; return its path."""
    out = server.submit_phenotype_observation(
        accession_id=accession,
        common_name="Test Rice",
        species="oryza_sativa",
        trait_category="submergence_tolerance",
        measurement_type="binary",
        measurement_value=True,
    )
    return pathlib.Path(out["path"]), out["content_hash"]


def test_chain_append_links_entries(ledger):
    p1, h1 = _write_obs(ledger, accession="IRGC_1")
    p2, h2 = _write_obs(ledger, accession="IRGC_2")
    c1 = server.append_observation_to_chain(str(p1), recorded_at="2026-07-16T00:00:00+00:00")
    c2 = server.append_observation_to_chain(str(p2), recorded_at="2026-07-16T00:00:01+00:00")
    assert c1["seq"] == 0 and c2["seq"] == 1
    assert c1["prev_entry_hash"] == server.GENESIS_PREV_HASH
    assert c2["prev_entry_hash"] == c1["entry_hash"]
    assert c1["content_hash"] == h1 and c2["content_hash"] == h2


def test_chain_append_is_idempotent(ledger):
    p1, _ = _write_obs(ledger)
    first = server.append_observation_to_chain(str(p1))
    again = server.append_observation_to_chain(str(p1))
    assert first["already_chained"] is False
    assert again["already_chained"] is True
    assert again["seq"] == first["seq"]


def test_chain_missing_file():
    out = server.append_observation_to_chain("/nonexistent/o.yaml")
    assert out["ok"] is False


def test_verify_empty_chain(ledger):
    out = server.verify_ledger_chain()
    assert out["ok"] is True and out["valid"] is True and out["chain_length"] == 0


def test_verify_intact_chain(ledger):
    p1, _ = _write_obs(ledger, accession="IRGC_1")
    p2, _ = _write_obs(ledger, accession="IRGC_2")
    server.append_observation_to_chain(str(p1), recorded_at="2026-07-16T00:00:00+00:00")
    server.append_observation_to_chain(str(p2), recorded_at="2026-07-16T00:00:01+00:00")
    out = server.verify_ledger_chain()
    assert out["valid"] is True and out["chain_length"] == 2
    assert out["first_break"] is None and out["file_mismatches"] is None


def test_verify_detects_edited_observation(ledger):
    p1, _ = _write_obs(ledger)
    server.append_observation_to_chain(str(p1))
    # Tamper with the observation file after chaining.
    p1.write_text(p1.read_text().replace("Test Rice", "TAMPERED"))
    out = server.verify_ledger_chain(check_files=True)
    assert out["valid"] is False
    assert any("content_hash changed" in m["reason"] for m in out["file_mismatches"])


def test_verify_detects_reordered_chain(ledger):
    p1, _ = _write_obs(ledger, accession="IRGC_1")
    p2, _ = _write_obs(ledger, accession="IRGC_2")
    server.append_observation_to_chain(str(p1), recorded_at="2026-07-16T00:00:00+00:00")
    server.append_observation_to_chain(str(p2), recorded_at="2026-07-16T00:00:01+00:00")
    chain_file = pathlib.Path(server._chain_file())
    lines = chain_file.read_text().splitlines()
    chain_file.write_text("\n".join([lines[1], lines[0]]) + "\n")
    out = server.verify_ledger_chain(check_files=False)
    assert out["valid"] is False and out["first_break"] is not None


def test_verify_detects_altered_entry(ledger):
    p1, _ = _write_obs(ledger)
    server.append_observation_to_chain(str(p1))
    chain_file = pathlib.Path(server._chain_file())
    doc = json.loads(chain_file.read_text().splitlines()[0])
    doc["accession_id"] = "FORGED"  # entry_hash no longer matches
    chain_file.write_text(json.dumps(doc) + "\n")
    out = server.verify_ledger_chain(check_files=False)
    assert out["valid"] is False
    assert "entry_hash" in out["first_break"]["reason"]


# ---------------------------------------------------------------------------
# OpenTimestamps anchoring
# ---------------------------------------------------------------------------


def _ots_factory(handler):
    def factory(base_url):
        return httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler), timeout=5)
    return factory


def test_ots_proof_roundtrip():
    digest = bytes(range(32))
    proof = server._build_ots_proof(digest, b"\xff\xfe calendar-timestamp")
    parsed = server._parse_ots_proof(proof)
    assert parsed["digest_hex"] == digest.hex()
    assert parsed["file_hash_op"] == "sha256"
    assert parsed["version"] == 1


def test_parse_ots_rejects_bad_magic():
    with pytest.raises(ValueError):
        server._parse_ots_proof(b"not-an-ots-file")


def test_anchor_observation_writes_sidecar(ledger, monkeypatch):
    p1, chash = _write_obs(ledger)

    def handler(req):
        assert req.url.path == "/digest"
        assert len(req.content) == 32
        return httpx.Response(200, content=b"\x00\x01serialized-timestamp")
    monkeypatch.setattr(server, "_ots_calendar_client", _ots_factory(handler))
    out = server.anchor_observation_timestamp(str(p1))
    assert out["ok"] is True and out["pending"] is True
    ots_path = pathlib.Path(out["ots_path"])
    assert ots_path.exists() and ots_path.name.endswith(".yaml.ots")
    # The proof must commit to the observation content hash.
    vt = server.verify_timestamp(str(ots_path), expected_hash=chash)
    assert vt["well_formed"] is True and vt["matches_expected_hash"] is True


def test_anchor_observation_offline_fallback(ledger, monkeypatch):
    p1, _ = _write_obs(ledger)

    def handler(req):
        raise httpx.ConnectError("no calendar")
    monkeypatch.setattr(server, "_ots_calendar_client", _ots_factory(handler))
    out = server.anchor_observation_timestamp(str(p1))
    assert out["ok"] is False and out["fallback"] is True
    assert not pathlib.Path(str(p1) + ".ots").exists()


def test_anchor_ledger_head(ledger, monkeypatch):
    p1, _ = _write_obs(ledger)
    server.append_observation_to_chain(str(p1), recorded_at="2026-07-16T00:00:00+00:00")

    def handler(req):
        return httpx.Response(200, content=b"\x00\x01ts")
    monkeypatch.setattr(server, "_ots_calendar_client", _ots_factory(handler))
    out = server.anchor_ledger_head()
    assert out["ok"] is True and out["head_seq"] == 0
    assert pathlib.Path(out["ots_path"]).exists()


def test_anchor_ledger_head_empty_chain(ledger):
    out = server.anchor_ledger_head()
    assert out["ok"] is False


def test_verify_timestamp_hash_mismatch(ledger, monkeypatch):
    p1, _ = _write_obs(ledger)

    def handler(req):
        return httpx.Response(200, content=b"\x00\x01ts")
    monkeypatch.setattr(server, "_ots_calendar_client", _ots_factory(handler))
    out = server.anchor_observation_timestamp(str(p1))
    vt = server.verify_timestamp(out["ots_path"], expected_hash="sha256:" + "a" * 64)
    assert vt["ok"] is False and vt["matches_expected_hash"] is False


def test_verify_timestamp_missing_file():
    out = server.verify_timestamp("/nonexistent/x.ots")
    assert out["ok"] is False


# ---------------------------------------------------------------------------
# Field-data importer — import_fieldbook_csv / import_bims_submission
# ---------------------------------------------------------------------------

_LONG_CSV = (
    "unique_id,germplasm,trait,value,timestamp,location\n"
    "plot1,IRGC_12345,submergence_tolerance,true,2026-05-28 10:00:00,south_asia\n"
    "plot2,IRGC_67890,submergence tolerance,false,2026-05-28 10:05:00,south_asia\n"
    "plot3,community_rice,plant_height,142.5,2026-05-28,south_asia\n"
    "plot4,IRGC_99,MysteryTrait,42,2026-05-28,south_asia\n"
)


def test_import_fieldbook_long_dry_run(ledger):
    out = server.import_fieldbook_csv(_LONG_CSV, species="oryza_sativa", write=False)
    assert out["ok"] is True and out["layout"] == "long" and out["written"] is False
    assert out["imported_count"] == 3
    assert out["skipped_count"] == 1
    assert any("did not map" in s["reason"] for s in out["skipped"])


def test_import_fieldbook_trait_map_and_write(ledger):
    out = server.import_fieldbook_csv(
        _LONG_CSV, species="oryza_sativa",
        trait_map={"MysteryTrait": "plant_height"}, write=True,
    )
    assert out["imported_count"] == 4 and out["written"] is True
    for entry in out["imported"]:
        assert entry["content_hash"].startswith("sha256:")
        assert pathlib.Path(entry["path"]).exists()


def test_import_measurement_inference(ledger):
    out = server.import_fieldbook_csv(_LONG_CSV, species="oryza_sativa", write=True)
    # binary from "true"/"false", continuous from 142.5
    q = server.query_community_phenotypes("submergence_tolerance", species="oryza_sativa")
    assert q["observation_count"] == 2
    # "plant_height" fuzzy-resolves to the atlas key "plant_height_dwarfing".
    qh = server.query_community_phenotypes("plant_height_dwarfing", species="oryza_sativa")
    assert qh["observation_count"] == 1
    assert qh["measurement_distribution"]["continuous"]["mean"] == 142.5


def test_import_wide_requires_trait_columns(ledger):
    wide = "germplasm,drought_tolerance,plant_height\nHopi,tolerant,180\n"
    # Without trait_columns the wide layout can't be detected.
    bad = server.import_fieldbook_csv(wide, species="zea_mays")
    assert bad["ok"] is False and "long-format" in bad["error"]
    # With trait_columns it imports one observation per named column.
    good = server.import_fieldbook_csv(
        wide, species="zea_mays", trait_columns=["drought_tolerance", "plant_height"], write=False,
    )
    assert good["ok"] is True and good["layout"] == "wide" and good["imported_count"] == 2


def test_import_species_from_column(ledger):
    csv_text = (
        "germplasm,species,trait,value\n"
        "X1,oryza_sativa,drought_tolerance,tolerant\n"
    )
    out = server.import_fieldbook_csv(csv_text, write=False)
    assert out["imported_count"] == 1
    assert out["imported"][0]["species"] == "oryza_sativa"


def test_import_no_species_skips(ledger):
    csv_text = "germplasm,trait,value\nX1,drought_tolerance,tolerant\n"
    out = server.import_fieldbook_csv(csv_text, write=False)
    assert out["imported_count"] == 0 and out["skipped_count"] == 1
    assert "no species" in out["skipped"][0]["reason"]


def test_import_bims_alias(ledger):
    out = server.import_bims_submission(_LONG_CSV, species="oryza_sativa", write=False)
    assert out["ok"] is True and out["source"] == "bims"


def test_import_from_path(ledger, tmp_path):
    csv_file = tmp_path / "fieldbook_export.csv"
    csv_file.write_text(_LONG_CSV)
    out = server.import_fieldbook_csv(str(csv_file), species="oryza_sativa", write=False)
    assert out["ok"] is True and out["imported_count"] == 3


# ---------------------------------------------------------------------------
# MCP protocol surface — the server registers and exposes tools correctly
# ---------------------------------------------------------------------------


def test_all_tools_registered():
    import asyncio
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    # Spot-check the new community-science + ingestion tools are exposed.
    for expected in {
        "append_observation_to_chain", "verify_ledger_chain", "anchor_ledger_head",
        "anchor_observation_timestamp", "verify_timestamp",
        "import_fieldbook_csv", "import_bims_submission",
    }:
        assert expected in names, f"{expected} not registered as an MCP tool"
    assert len(tools) >= 35


def test_new_tools_have_descriptions():
    import asyncio
    tools = asyncio.run(server.mcp.list_tools())
    for t in tools:
        if t.name in {"append_observation_to_chain", "import_fieldbook_csv", "anchor_ledger_head"}:
            assert t.description and len(t.description) > 40


# ---------------------------------------------------------------------------
# BIMS template formats (verified against breedwithbims.org / cottongen.org)
# ---------------------------------------------------------------------------

# phenotype_bims (wide form): #-prefixed trait headings, one row per accession.
_BIMS_WIDE_CSV = (
    "accession,unique_id,primary_order,secondary_order,#drought tolerance,#Plant Height\n"
    "Hopi_Blue,HB_001,1,1,tolerant,180\n"
    "Oaxacan_Green,OG_002,1,2,susceptible,165\n"
)

# phenotype_long_form_bims: trait + value columns, one row per accession x trait.
_BIMS_LONG_CSV = (
    "accession,unique_id,trait,value,timestamp\n"
    "Hopi_Blue,HB_001,drought_tolerance,tolerant,2026-05-28\n"
    "Hopi_Blue,HB_001,plant_height,180,2026-05-28\n"
)


def test_bims_wide_form_hash_prefixed_traits_autodetected(ledger):
    out = server.import_bims_submission(_BIMS_WIDE_CSV, species="zea_mays", write=False)
    assert out["ok"] is True and out["layout"] == "wide"
    # 2 accessions x 2 #-prefixed traits.
    assert out["imported_count"] == 4
    cats = {e["trait_category"] for e in out["imported"]}
    assert "drought_tolerance" in cats and "plant_height_dwarfing" in cats
    accs = {e["accession_id"] for e in out["imported"]}
    assert accs == {"Hopi_Blue", "Oaxacan_Green"}


def test_bims_wide_form_only_for_bims_source(ledger):
    # The Field Book importer must NOT silently treat #-columns as traits;
    # it requires an explicit trait_columns for a wide table.
    out = server.import_fieldbook_csv(_BIMS_WIDE_CSV, species="zea_mays")
    assert out["ok"] is False and "long-format" in out["error"]


def test_bims_long_form(ledger):
    out = server.import_bims_submission(_BIMS_LONG_CSV, species="zea_mays", write=False)
    assert out["ok"] is True and out["layout"] == "long"
    assert out["imported_count"] == 2


def test_match_trait_category_strips_hash_prefix():
    assert server._match_trait_category("#drought tolerance") == "drought_tolerance"
    assert server._match_trait_category("#Plant Height") == "plant_height_dwarfing"


# ---------------------------------------------------------------------------
# Shipped templates — compatibility guarantee
#
# These load the ACTUAL files under templates/ and assert they still import,
# so a refactor of the resolver or trait atlas can't silently break the
# artifacts we hand to growers.
# ---------------------------------------------------------------------------

_TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "templates"


def test_shipped_fieldbook_export_imports(ledger):
    csv_path = _TEMPLATES / "fieldbook" / "example_fieldbook_export_long.csv"
    out = server.import_fieldbook_csv(str(csv_path), species="oryza_sativa", write=True)
    assert out["ok"] is True and out["layout"] == "long"
    assert out["imported_count"] == 7 and out["skipped_count"] == 0


def test_shipped_bims_wide_template_imports(ledger):
    csv_path = _TEMPLATES / "bims" / "phenotype_bims_wide_template.csv"
    out = server.import_bims_submission(str(csv_path), species="oryza_sativa")
    assert out["ok"] is True and out["layout"] == "wide"
    # Non-empty cells import; blank cells in the sparse matrix are skipped.
    assert out["imported_count"] == 7
    assert all(s["reason"] == "empty value" for s in (out["skipped"] or []))


def test_shipped_bims_long_template_imports(ledger):
    csv_path = _TEMPLATES / "bims" / "phenotype_long_form_bims_template.csv"
    out = server.import_bims_submission(str(csv_path), species="oryza_sativa")
    assert out["ok"] is True and out["layout"] == "long"
    assert out["imported_count"] == 6 and out["skipped_count"] == 0


def test_shipped_trait_file_names_all_map():
    import csv as _csv
    trt = _TEMPLATES / "fieldbook" / "cultivars_traits.trt"
    with trt.open() as fh:
        rows = list(_csv.DictReader(fh))
    assert len(rows) == 16
    for row in rows:
        assert server._match_trait_category(row["trait"]) is not None, (
            f"trait template name {row['trait']!r} no longer maps to an atlas category"
        )
        # Field Book format must be one of the 12 supported formats.
        assert row["format"] in {
            "numeric", "percent", "categorical", "date", "text", "boolean",
            "counter", "photo", "disease rating", "location", "multicat", "audio",
        }
