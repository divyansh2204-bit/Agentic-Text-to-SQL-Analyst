"""Parser for the hand-written reference queries in sql/reference_queries.sql."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from text2sql.config import SQL_DIR

_META = re.compile(r"^--\s*@(\w+):\s*(.*)$")


@dataclass
class ReferenceQuery:
    id: str
    title: str
    question: str
    concepts: list[str]
    status: str
    sql: str
    extra: dict = field(default_factory=dict)


def load_reference_queries(path: Path = SQL_DIR / "reference_queries.sql") -> list[ReferenceQuery]:
    text = path.read_text()
    blocks = re.split(r"(?m)^(?=--\s*@id:)", text)
    out: list[ReferenceQuery] = []
    for block in blocks:
        if not block.lstrip().startswith("-- @id:"):
            continue
        meta: dict[str, str] = {}
        sql_lines = []
        for line in block.splitlines():
            m = _META.match(line.strip())
            if m and not sql_lines:
                meta[m.group(1)] = m.group(2).strip()
            elif line.strip() or sql_lines:
                sql_lines.append(line)
        sql = "\n".join(sql_lines).strip().rstrip(";").strip()
        out.append(ReferenceQuery(
            id=meta.pop("id"), title=meta.pop("title", ""), question=meta.pop("question", ""),
            concepts=[c.strip() for c in meta.pop("concepts", "").split(",") if c.strip()],
            status=meta.pop("status", "NEEDS HUMAN VERIFICATION"), sql=sql, extra=meta))
    return out
