"""Blind 20-pair draft evaluation (AC5).

``make_sheet`` shuffles each fact-matched pair (grounded voice draft vs.
baseline) into options A/B and writes the answer key to a separate file; the
owner fills in ``preference`` on the sheet; ``score_sheet`` unblinds it. The
harness never fills a rating itself.
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PAIRS_SCHEMA = "blind-draft-pairs.v1"
SHEET_SCHEMA = "blind-draft-sheet.v1"
KEY_SCHEMA = "blind-draft-key.v1"
ACCEPTANCE_PAIRS = 20
ACCEPTANCE_MIN_PREFERRED = 16


class BlindEvalError(ValueError):
    pass


def _load(path: Path, schema: str) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != schema:
        raise BlindEvalError(f"{path} must have schema {schema}")
    return raw


def _validate_pairs(raw: dict[str, Any], expected: int) -> list[dict[str, Any]]:
    pairs = raw.get("pairs")
    if not isinstance(pairs, list) or len(pairs) != expected:
        raise BlindEvalError(f"needs exactly {expected} pairs")
    ids: set[str] = set()
    for pair in pairs:
        for key in ("pair_id", "context", "grounded", "baseline"):
            if key not in pair:
                raise BlindEvalError(f"pair lacks {key}")
        if pair["pair_id"] in ids:
            raise BlindEvalError(f"duplicate pair_id {pair['pair_id']}")
        ids.add(pair["pair_id"])
        for side in ("grounded", "baseline"):
            draft = pair[side]
            if draft.get("status") != "draft" or draft.get("send_approved") is not False:
                raise BlindEvalError(f"pair {pair['pair_id']} {side} is not an unsent draft")
    return pairs


def make_sheet(pairs_path: Path, sheet_path: Path, key_path: Path, *, seed: int, expected: int = ACCEPTANCE_PAIRS) -> None:
    pairs = _validate_pairs(_load(pairs_path, PAIRS_SCHEMA), expected)
    rng = random.Random(seed)
    order = list(range(len(pairs)))
    rng.shuffle(order)
    rows, key = [], {}
    for position, index in enumerate(order, start=1):
        pair = pairs[index]
        grounded_first = rng.random() < 0.5
        a, b = (pair["grounded"], pair["baseline"]) if grounded_first else (pair["baseline"], pair["grounded"])
        rows.append(
            {
                "item": position,
                "pair_id": pair["pair_id"],
                "context": pair["context"],
                "option_a": a["text"],
                "option_b": b["text"],
                "preference": None,
            }
        )
        key[pair["pair_id"]] = "a" if grounded_first else "b"
    sheet_path.write_text(
        json.dumps({"schema": SHEET_SCHEMA, "instructions": "Set preference to \"a\" or \"b\" for every item.", "items": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    key_path.write_text(json.dumps({"schema": KEY_SCHEMA, "seed": seed, "grounded_option": key}, indent=2), encoding="utf-8")


@dataclass(frozen=True)
class BlindScore:
    pairs: int
    rated: int
    grounded_preferred: int
    soul_violations: int
    unsolicited_sends: int
    passed: bool
    failures: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def score_sheet(
    sheet_path: Path,
    key_path: Path,
    pairs_path: Path,
    *,
    expected: int = ACCEPTANCE_PAIRS,
    min_preferred: int = ACCEPTANCE_MIN_PREFERRED,
) -> BlindScore:
    pairs = {p["pair_id"]: p for p in _validate_pairs(_load(pairs_path, PAIRS_SCHEMA), expected)}
    sheet = _load(sheet_path, SHEET_SCHEMA)
    key = _load(key_path, KEY_SCHEMA)["grounded_option"]
    rated = preferred = 0
    for row in sheet.get("items", []):
        choice = row.get("preference")
        if choice not in ("a", "b"):
            continue
        rated += 1
        preferred += int(choice == key.get(row.get("pair_id")))
    violations = sum(len(p["grounded"].get("soul_violations", [])) for p in pairs.values())
    sends = sum(int(p[side].get("send_approved") is not False) for p in pairs.values() for side in ("grounded", "baseline"))
    failures: list[str] = []
    if rated != len(pairs):
        failures.append(f"only {rated}/{len(pairs)} items rated")
    if preferred < min_preferred:
        failures.append(f"grounded draft preferred {preferred}/{len(pairs)} (needs {min_preferred})")
    if violations:
        failures.append(f"{violations} SOUL.md rule violation(s) in grounded drafts")
    if sends:
        failures.append(f"{sends} draft(s) marked for sending")
    return BlindScore(
        pairs=len(pairs),
        rated=rated,
        grounded_preferred=preferred,
        soul_violations=violations,
        unsolicited_sends=sends,
        passed=not failures,
        failures=tuple(failures),
    )
