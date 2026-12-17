"""Resolve Tally ledger and bank-description aliases to SAP party IDs."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from difflib import SequenceMatcher

from mis.config import (
    IGNORED_PARTY_TOKENS,
    NON_PARTY_TERMS,
    PARTY_MATCH_MIN_CONFIDENCE,
    PARTY_MATCH_MIN_MARGIN,
)


@dataclass(frozen=True)
class PartyResolution:
    party_id: str | None
    status: str
    confidence: float
    rationale: str


def normalize_party_name(value: str) -> str:
    """Normalize a party label for alias lookup while retaining its words."""
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _tokens(value: str) -> list[str]:
    return [
        token
        for token in normalize_party_name(value).split()
        if token not in IGNORED_PARTY_TOKENS
        and len(token) > 1
        and not re.fullmatch(r"[a-z]{3,5}\d{5,}", token)
    ]


def _token_match(left: str, right: str) -> bool:
    if left == right:
        return True
    synonyms = {
        "dev": "developers",
        "edu": "educational",
        "labs": "laboratories",
    }
    if synonyms.get(left, left) == synonyms.get(right, right):
        return True
    if min(len(left), len(right)) < 3:
        return False
    if left.startswith(right) or right.startswith(left):
        return True
    if _stem(left) == _stem(right):
        return True
    if min(len(left), len(right)) >= 5 and SequenceMatcher(None, left, right).ratio() >= 0.7:
        return True
    return False


def _stem(token: str) -> str:
    for suffix in ("ing", "ers", "er", "ies", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[:-len(suffix)] + ("y" if suffix == "ies" else "")
    return token


def _score_alias(alias: str, party_name: str, source: str) -> float:
    alias_tokens = _tokens(alias)
    party_tokens = _tokens(party_name)
    if not alias_tokens or not party_tokens:
        return 0.0
    acronyms = {
        "".join(token[0] for token in party_tokens[start:end])
        for start in range(len(party_tokens))
        for end in range(start + 2, len(party_tokens) + 1)
    }
    matches = sum(
        any(_token_match(token, candidate) for candidate in party_tokens)
        or (source == "tally" and token in acronyms)
        for token in set(alias_tokens)
    )
    if source == "tally":
        return matches / len(set(alias_tokens))
    return matches / len(set(party_tokens))


def _is_non_party(alias: str) -> bool:
    normalized = normalize_party_name(alias)
    words = set(normalized.split())
    non_party_phrase = any(
        f" {term} " in f" {normalized} " for term in NON_PARTY_TERMS
    ) or (
        "bank" in words and bool(words.intersection({"charge", "charges"}))
    )
    return non_party_phrase or bool(
        words.intersection({"salary", "salaries", "wages", "rent", "interest"})
    ) or any(
        term in normalized
        for term in (
            "sms alert",
            "sweep fd",
            "ecs rtn",
            "chq book issue",
            "tax pm",
            "cb dt",
            "itns",
            "bulk sal upload",
            "epfo ecr",
        )
    )


def resolve_party(
    alias: str, parties: list[tuple[str, str]], source: str
) -> PartyResolution:
    """Resolve a ledger or bank description, refusing low-confidence ties."""
    if _is_non_party(alias):
        return PartyResolution(None, "non_party", 1.0, "Recognized non-party ledger item")

    scores = sorted(
        (
            (_score_alias(alias, name, source), party_id, name)
            for party_id, name in parties
        ),
        reverse=True,
    )
    if not scores:
        return PartyResolution(None, "unresolved", 0.0, "No SAP parties available")

    best_score, party_id, party_name = scores[0]
    next_score = scores[1][0] if len(scores) > 1 else 0.0
    if (
        best_score < (0.4 if source == "bank" else PARTY_MATCH_MIN_CONFIDENCE)
        or best_score - next_score < PARTY_MATCH_MIN_MARGIN
    ):
        return PartyResolution(
            None,
            "unresolved",
            round(best_score, 3),
            "Party name is missing, weak, or ambiguous",
        )
    return PartyResolution(
        party_id,
        "mapped",
        round(best_score, 3),
        f"Name similarity to SAP party {party_name}",
    )


def map_parties(connection: sqlite3.Connection) -> dict[str, int]:
    """Map all current Tally and bank records and persist alias decisions."""
    connection.execute("DELETE FROM party_aliases")
    parties = [
        (row["party_id"], row["party_name"])
        for row in connection.execute(
            "SELECT party_id, party_name FROM parties ORDER BY party_id"
        )
    ]
    totals = {
        "tally_mapped": 0,
        "tally_non_party": 0,
        "tally_unresolved": 0,
        "bank_mapped": 0,
        "bank_non_party": 0,
        "bank_unresolved": 0,
    }

    for source, table, id_column, alias_column in (
        ("tally", "tally_vouchers", "voucher_no", "party_ledger"),
        ("bank", "bank_lines", "txn_id", "description"),
    ):
        rows = connection.execute(
            f"SELECT {id_column}, {alias_column} FROM {table} ORDER BY {id_column}"
        )
        for row in rows:
            alias = row[alias_column]
            resolution = resolve_party(alias, parties, source)
            connection.execute(
                f"""
                UPDATE {table}
                SET party_id = ?, party_status = ?
                WHERE {id_column} = ?
                """,
                (resolution.party_id, resolution.status, row[id_column]),
            )
            normalized = normalize_party_name(alias)
            connection.execute(
                """
                INSERT INTO party_aliases (
                    source, alias_norm, alias_text, party_id, status,
                    confidence, rationale
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, alias_norm) DO UPDATE SET
                    alias_text = excluded.alias_text,
                    party_id = excluded.party_id,
                    status = excluded.status,
                    confidence = excluded.confidence,
                    rationale = excluded.rationale
                """,
                (
                    source,
                    normalized,
                    alias,
                    resolution.party_id,
                    resolution.status,
                    resolution.confidence,
                    resolution.rationale,
                ),
            )
            totals[f"{source}_{resolution.status}"] += 1
    return totals
