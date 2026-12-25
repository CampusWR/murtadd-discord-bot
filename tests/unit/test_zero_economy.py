"""Automated guardrail enforcing MURTADD's absolute exclusion of economy features."""

from __future__ import annotations

from core.constants import FORBIDDEN_ECONOMY_TERMS
from database.models import Base


def test_no_economy_tables_or_columns() -> None:
    for table_name, table in Base.metadata.tables.items():
        lower_table = table_name.lower()
        for forbidden in FORBIDDEN_ECONOMY_TERMS:
            assert forbidden not in lower_table, f"Forbidden economy table detected: {table_name}"
        for col in table.columns:
            lower_col = col.name.lower()
            for forbidden in FORBIDDEN_ECONOMY_TERMS:
                assert forbidden not in lower_col, (
                    f"Forbidden economy column detected: {table_name}.{col.name}"
                )
