from collections import Counter
from fractions import Fraction

import pandas as pd

from helpers.data_recovery_engine import DataRecoveryEngine, reference_problem
from models import Diagnostics, SessionRequest
from modules.data_processor import Instrument


def calculate(rows: list[Instrument], request: SessionRequest, recovery: DataRecoveryEngine | None,
              diagnostics: Diagnostics) -> pd.DataFrame:
    results = []
    flags = Counter()
    for row in rows:
        reason = reference_problem(row, request)
        if reason is None:
            if recovery is not None:
                recovery.recover(row)
            if row.reference is None:
                reason = "missing_comparable_reference"
            elif row.current is None:
                reason = "missing_current_close"
        flags.update(row.flags)
        if reason is not None:
            diagnostics.exclusions.append(row.exclusion(reason))
            continue

        reference = Fraction(row.reference)
        change = 100 * (Fraction(row.current) - reference) / reference
        if abs(change) >= 5 and "corporate_action_status_unverified" in row.flags:
            flags["mover_corporate_action_unverified"] += 1
        results.append({"company": row.company, "symbol": row.symbol, "change": change})
        if row.flags & {"security_master_reference", "previous_archive_recovery", "yahoo_recovery"}:
            diagnostics.price_sources[row.security_id] = row.sources
    diagnostics.quality_flags = dict(sorted(flags.items()))
    return pd.DataFrame.from_records(results, columns=["company", "symbol", "change"])
