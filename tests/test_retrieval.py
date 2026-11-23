"""ChromaDB retrieval, reference-query parsing and entity-linking tests."""
import pytest

from text2sql.reference_queries import load_reference_queries
from text2sql.retrieval.entities import EntityLinker, format_entities
from text2sql.retrieval.knowledge import SCHEMA_DOCS, KnowledgeDoc
from text2sql.retrieval.store import HashEmbeddingFunction, KnowledgeStore


def test_reference_queries_parsed_and_marked_unverified():
    qs = load_reference_queries()
    assert len(qs) >= 10
    assert len({q.id for q in qs}) == len(qs)
    for q in qs:
        assert q.status == "NEEDS HUMAN VERIFICATION"
        assert q.question and q.sql.upper().startswith(("SELECT", "WITH"))
    concepts = " ".join(c for q in qs for c in q.concepts).lower()
    for needed in ["filtering", "sorting", "aggregation", "grouping", "multi-table join", "date filtering",
                   "subquery", "common table expression", "window function", "comparative analysis"]:
        assert needed in concepts, needed


def test_hash_embeddings_deterministic_and_normalised():
    ef = HashEmbeddingFunction()
    import numpy as np
    a, b = ef(["onion price trend"]), ef(["onion price trend"])
    assert np.allclose(a[0], b[0])
    assert abs(float(np.dot(a[0], a[0])) - 1.0) < 1e-6


def test_store_retrieves_relevant_examples(knowledge_store):
    hits = knowledge_store.search_examples("month over month change of onion price at Lasalgaon", 3)
    assert "RQ08" in [h.id for h in hits]
    hits = knowledge_store.search_examples("7-day moving average tomato", 3)
    assert hits[0].id == "RQ09"
    assert hits[0].metadata["sql"].upper().startswith("WITH")


def test_store_retrieves_relevant_schema_docs(knowledge_store):
    ids = [h.id for h in knowledge_store.search_schema("which price column means typical modal price", 4)]
    assert "rule_price_measure" in ids
    ids = [h.id for h in knowledge_store.search_schema("tonnes arrival quantity weather forecast", 4)]
    assert "rule_scope" in ids


def test_store_rebuilds_only_when_content_changes(tmp_path):
    store = KnowledgeStore(tmp_path, "hash")
    examples = load_reference_queries()[:2]
    assert store.build(SCHEMA_DOCS, examples)["rebuilt"] is True
    assert store.build(SCHEMA_DOCS, examples)["rebuilt"] is False
    changed = SCHEMA_DOCS + [KnowledgeDoc("extra", "rule", "Extra", "extra document text")]
    info = store.build(changed, examples)
    assert info["rebuilt"] is True and info["schema_docs"] == len(changed)


@pytest.fixture
def toy_linker():
    return EntityLinker({
        "state": [("Maharashtra", "")],
        "district": [("Pune", "state Maharashtra"), ("Nashik", "state Maharashtra")],
        "market": [("Pune", "district Pune"), ("Pune(Moshi)", "district Pune"), ("Lasalgaon", "district Nashik")],
        "commodity": [("Onion", ""), ("Onion Green", ""), ("Cucumbar(Kheera)", ""), ("Bhindi(Ladies Finger)", "")],
    })


def _pairs(matches):
    return {(m.type, m.value) for m in matches}


def test_linker_exact_and_synonyms(toy_linker):
    got = _pairs(toy_linker.link("Average price of onions and cucumber in Nashik"))
    assert got == {("commodity", "Onion"), ("commodity", "Cucumbar(Kheera)"), ("district", "Nashik")}


def test_linker_longest_match_wins(toy_linker):
    got = _pairs(toy_linker.link("price of onion green in Pune(Moshi)"))
    assert ("commodity", "Onion Green") in got and ("commodity", "Onion") not in got
    assert ("market", "Pune(Moshi)") in got
    assert ("market", "Pune") not in got  # bare 'Pune' must not match inside the sub-yard name


def test_linker_reports_both_district_and_market_for_same_name(toy_linker):
    got = _pairs(toy_linker.link("tomato in Pune"))
    assert {("district", "Pune"), ("market", "Pune")} <= got


def test_linker_alias_inside_parentheses_and_fuzzy(toy_linker):
    assert ("commodity", "Bhindi(Ladies Finger)") in _pairs(toy_linker.link("ladies finger prices"))
    fuzzy = toy_linker.link("prices at Lasalgon market")
    assert ("market", "Lasalgaon") in _pairs(fuzzy)
    assert any(m.method == "fuzzy" for m in fuzzy)


def test_linker_place_synonym(toy_linker):
    assert ("district", "Nashik") in _pairs(toy_linker.link("onion in Nasik"))


def test_linker_suggestions(toy_linker):
    assert "Lasalgaon" in toy_linker.suggest("Lasalgaon APMC")


def test_format_entities():
    assert "no database names" in format_entities([])


@pytest.mark.postgres
def test_linker_from_database(linker):
    assert ("market", "Rivertown") in _pairs(linker.link("onion at Rivertown market"))
    assert "Black Gram (Urd Beans)(Whole)" in linker.known_values("commodity") or \
           "Black Gram(Urd Beans)(Whole)" in linker.known_values("commodity")
