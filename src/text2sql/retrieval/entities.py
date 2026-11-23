"""Entity linking: map words in the question to canonical database values.

Small LLMs often guess names ('Cucumber' instead of 'Cucumbar(Kheera)',
'Nashik market' instead of 'Nasik'). The linker matches the question against
the real vocabulary (loaded with the read-only role) and hands the exact
names to the SQL generator.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass

from sqlalchemy import Engine, text

# Common English / alternative names -> canonical commodity names. Entries
# whose target is not in the database are ignored at load time.
COMMODITY_SYNONYMS = {
    "cucumber": "Cucumbar(Kheera)",
    "okra": "Bhindi(Ladies Finger)",
    "lady finger": "Bhindi(Ladies Finger)",
    "ladyfinger": "Bhindi(Ladies Finger)",
    "chilli": "Green Chilli",
    "chili": "Green Chilli",
    "green chili": "Green Chilli",
    "capsicum": "Capsicum",
    "ridge gourd": "Ridgeguard(Tori)",
    "bitter gourd": "Bitter gourd",
    "bottle gourd": "Bottle gourd",
    "coriander": "Coriander(Leaves)",
    "pigeon pea": "Arhar (Tur/Red Gram)(Whole)",
    "tur": "Arhar (Tur/Red Gram)(Whole)",
    "maize": "Maize",
    "corn": "Maize",
    "soybean": "Soyabean",
    "soya bean": "Soyabean",
    "jaggery": "Gur(Jaggery)",
    "sorghum": "Jowar(Sorghum)",
    "jowar": "Jowar(Sorghum)",
    "pearl millet": "Bajra(Pearl Millet/Cumbu)",
    "bajra": "Bajra(Pearl Millet/Cumbu)",
    "finger millet": "Ragi(Finger Millet)",
    "ragi": "Ragi(Finger Millet)",
    "pomegranates": "Pomegranate",
    "sapota": "Chikoos(Sapota)",
    "chikoo": "Chikoos(Sapota)",
    "brinjals": "Brinjal",
    "eggplant": "Brinjal",
    "aubergine": "Brinjal",
    "tomatoes": "Tomato",
    "onions": "Onion",
    "potatoes": "Potato",
    "bananas": "Banana",
    "grape": "Grapes",
}
PLACE_SYNONYMS = {
    "nasik": ("district", "Nashik"),
    "bangalore": ("district", "Bengaluru"),
    "bengalore": ("district", "Bengaluru"),
    "poona": ("district", "Pune"),
}
GRADE_PATTERNS = {
    "non-faq": "Non-FAQ", "non faq": "Non-FAQ", "faq": "FAQ", "ref grade-1": "Ref grade-1",
    "ref grade-2": "Ref grade-2",
}


@dataclass
class EntityMatch:
    type: str            # state | district | market | commodity | grade
    value: str           # canonical DB value
    matched_text: str
    context: str = ""    # e.g. "district Nashik"
    method: str = "exact"

    def to_dict(self) -> dict:
        return asdict(self)


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def _aliases(name: str) -> set[str]:
    """'Bhindi(Ladies Finger)' -> {'bhindi ladies finger', 'bhindi', 'ladies finger'}."""
    out = {_norm(name)}
    base = name.split("(")[0].strip()
    if base and "(" in name:
        out.add(_norm(base))
    for inner in re.findall(r"\(([^()]*)\)", name):
        for part in inner.split("/"):
            if len(part.strip()) >= 3:
                out.add(_norm(part))
    for part in base.split("/"):
        if len(part.strip()) >= 3:
            out.add(_norm(part))
    return {a for a in out if a}


class EntityLinker:
    def __init__(self, vocabulary: dict[str, list[tuple[str, str]]]):
        """vocabulary: type -> list of (canonical_value, context)."""
        self.vocabulary = vocabulary
        self._index: list[tuple[str, str, str, str]] = []  # alias, type, value, context
        for etype, items in vocabulary.items():
            for value, context in items:
                aliases = _aliases(value)
                if etype == "market" and "(" in value:
                    # A sub-yard 'Pune(Moshi)' must not match a bare 'Pune'.
                    aliases.discard(_norm(value.split("(")[0]))
                for alias in aliases:
                    self._index.append((alias, etype, value, context))
        commodity_names = {v for v, _ in vocabulary.get("commodity", [])}
        for alias, target in COMMODITY_SYNONYMS.items():
            if target in commodity_names:
                self._index.append((_norm(alias), "commodity", target, ""))
        district_names = {v: c for v, c in vocabulary.get("district", [])}
        for alias, (etype, target) in PLACE_SYNONYMS.items():
            if target in district_names:
                self._index.append((alias, etype, target, district_names[target]))
        self._single_words = sorted({a for a, *_ in self._index if " " not in a and len(a) >= 5})

    @classmethod
    def from_engine(cls, engine: Engine) -> "EntityLinker":
        with engine.connect() as conn:
            vocab = {
                "state": [(r[0], "") for r in conn.execute(text("SELECT state_name FROM states"))],
                "district": [(r[0], f"state {r[1]}") for r in conn.execute(text(
                    "SELECT d.district_name, s.state_name FROM districts d JOIN states s USING (state_id)"))],
                "market": [(r[0], f"district {r[1]}") for r in conn.execute(text(
                    "SELECT m.market_name, d.district_name FROM markets m JOIN districts d USING (district_id)"))],
                "commodity": [(r[0], "") for r in conn.execute(text("SELECT commodity_name FROM commodities"))],
            }
        return cls(vocab)

    def link(self, question: str) -> list[EntityMatch]:
        q = f" {_norm(question)} "
        found: list[tuple[int, int, EntityMatch]] = []
        for alias, etype, value, context in self._index:
            start = q.find(f" {alias} ")
            while start != -1:
                found.append((start, start + len(alias) + 1, EntityMatch(etype, value, alias, context)))
                start = q.find(f" {alias} ", start + 1)
        # Grades (case-sensitive vocabulary, simple patterns).
        for pat, grade in GRADE_PATTERNS.items():
            idx = q.find(f" {_norm(pat)} ")
            if idx != -1:
                found.append((idx, idx + len(_norm(pat)) + 1, EntityMatch("grade", grade, pat)))
        # Keep longest matches; drop matches fully inside a longer match.
        found.sort(key=lambda t: (-(t[1] - t[0]), t[0]))
        kept: list[tuple[int, int, EntityMatch]] = []
        for s, e, m in found:
            if any(ks <= s and e <= ke and (ke - ks) > (e - s) for ks, ke, _ in kept):
                continue
            kept.append((s, e, m))
        # Fuzzy single-word matches for typos (e.g. 'tomatoe', 'lasalgon').
        covered = " ".join(m.matched_text for *_, m in kept)
        for word in set(q.split()):
            if len(word) < 5 or word in covered:
                continue
            close = difflib.get_close_matches(word, self._single_words, n=1, cutoff=0.85)
            if close and close[0] != word:
                for alias, etype, value, context in self._index:
                    if alias == close[0]:
                        kept.append((0, 0, EntityMatch(etype, value, word, context, method="fuzzy")))
        unique: dict[tuple[str, str], EntityMatch] = {}
        for *_, m in kept:
            unique.setdefault((m.type, m.value), m)
        order = {"state": 0, "district": 1, "market": 2, "commodity": 3, "grade": 4}
        return sorted(unique.values(), key=lambda m: (order.get(m.type, 9), m.value))

    def known_values(self, etype: str) -> list[str]:
        return sorted(v for v, _ in self.vocabulary.get(etype, []))

    def suggest(self, value: str, n: int = 3) -> list[str]:
        """Closest canonical names (any type) for a literal that matched nothing."""
        names = {v for items in self.vocabulary.values() for v, _ in items}
        lowered = {n_.lower(): n_ for n_ in names}
        hits = difflib.get_close_matches(value.lower(), list(lowered), n=n, cutoff=0.6)
        contains = [lowered[k] for k in lowered if value.lower() in k and lowered[k] not in hits]
        return [lowered[h] for h in hits] + contains[: max(0, n - len(hits))]


def format_entities(entities: list[EntityMatch | dict]) -> str:
    if not entities:
        return "(no database names recognised in the question)"
    lines = []
    for e in entities:
        d = e.to_dict() if isinstance(e, EntityMatch) else e
        ctx = f" ({d['context']})" if d.get("context") else ""
        col = {"state": "states.state_name", "district": "districts.district_name",
               "market": "markets.market_name", "commodity": "commodities.commodity_name",
               "grade": "price_records.grade"}.get(d["type"], d["type"])
        lines.append(f"- {d['type']} '{d['value']}'{ctx}: use {col} = '{d['value']}'  [from \"{d['matched_text']}\"]")
    return "\n".join(lines)
