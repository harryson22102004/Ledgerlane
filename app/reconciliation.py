from collections import Counter
from typing import Any


def reconcile_settlement_rows(expected: list[dict[str, Any]], settled: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare internal payment records with an acquirer settlement export.

    Each row requires `provider_reference` and integer `amount_paise` fields.
    The function is deterministic and has no database or network side effects.
    """
    expected_counts = Counter(row["provider_reference"] for row in expected)
    settled_counts = Counter(row["provider_reference"] for row in settled)
    expected_by_ref = {row["provider_reference"]: row for row in expected}
    settled_by_ref = {row["provider_reference"]: row for row in settled}
    results: list[dict[str, Any]] = []

    for reference in sorted(set(expected_counts) | set(settled_counts)):
        expected_count = expected_counts[reference]
        settled_count = settled_counts[reference]
        if settled_count > 1:
            results.append({"provider_reference": reference, "status": "DUPLICATE_SETTLEMENT", "expected_count": expected_count, "settled_count": settled_count})
        elif expected_count == 0:
            results.append({"provider_reference": reference, "status": "UNEXPECTED_SETTLEMENT", "expected_count": 0, "settled_count": settled_count})
        elif settled_count == 0:
            results.append({"provider_reference": reference, "status": "MISSING_SETTLEMENT", "expected_count": expected_count, "settled_count": 0})
        elif expected_count > 1:
            results.append({"provider_reference": reference, "status": "DUPLICATE_INTERNAL_RECORD", "expected_count": expected_count, "settled_count": settled_count})
        elif expected_by_ref[reference]["amount_paise"] != settled_by_ref[reference]["amount_paise"]:
            results.append({
                "provider_reference": reference,
                "status": "AMOUNT_MISMATCH",
                "expected_amount_paise": expected_by_ref[reference]["amount_paise"],
                "settled_amount_paise": settled_by_ref[reference]["amount_paise"],
            })
        else:
            results.append({"provider_reference": reference, "status": "MATCHED", "amount_paise": expected_by_ref[reference]["amount_paise"]})

    counts = Counter(row["status"] for row in results)
    return {"summary": dict(sorted(counts.items())), "items": results}
