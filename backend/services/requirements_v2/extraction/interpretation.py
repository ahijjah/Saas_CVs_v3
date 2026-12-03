"""Stages between the model's raw answer and the stored items that check the AI's reading of how a requirement combines against the job
description's OWN connective words. Offline: no model, no database. Nothing here names a tool, a qualification, an industry or a language:
only the grammar of the text is read (and / or, "such as", "minimum 2-3", the same words stated twice).

Why they exist. A small model often gets the logic wrong while the words are right: it lists "X and Y" as two OPTIONS (any one is enough),
it makes an illustration ("such as Z") a scored requirement of its own, it states the same obligation twice with different importance (both
scored), and it reports a range ("2-3 years") as one exact threshold. Each stage corrects only what the job description's own words establish,
keeps the source wording of every statement, and otherwise leaves the item alone and flags it for the recruiter. Nothing is dropped silently.

    fold_examples          an item (or head) followed by "such as ..." becomes ONE criterion with `logic.examples`; an example the model made
                           a requirement of its own is folded into its head, and is never scored
    split_and_options      options the job description joins only by AND are independent requirements, not alternatives: one item each
    merge_same_statements  the same requirement text stated twice is ONE criterion with one weight, both sources kept; if the importance
                           differs it stays Required (fail closed) and is flagged as conflicting wording for the recruiter
    upgrade_alternatives   plain alternatives (a model's older field, or the code's own OR merge) get the same options structure
    range_note             "minimum 2-3 years" is a range, not a threshold: flagged (the lower figure is kept)
"""
from __future__ import annotations

import copy
import re
from typing import Any

from services.requirements_v2.contract import Issue
from services.requirements_v2.extraction.text import locate_span, normalize, numbers_in

_EXAMPLE_MARKER = re.compile(
    r"(?<![^\W_])(?:such as|for example|for instance|e\.g\.?|including|i\.e\.|like)(?![^\W_])"
    r"|(?<!\S)(?:على سبيل المثال|بما في ذلك|بما فيها|مثلا|مثل)(?!\S)", re.IGNORECASE)
_OR = re.compile(r"(?<![^\W_])or(?![^\W_])|and\s*/\s*or|/|(?<!\S)أو(?!\S)", re.IGNORECASE)
_AND = re.compile(r"(?<![^\W_])(?:and|plus|together with|as well as)(?![^\W_])|&|(?<!\S)و?(?:و|إضافة إلى|بالإضافة إلى)(?!\S)", re.IGNORECASE)
_LIST_SPLIT = re.compile(r"\s*(?:,|،|;|؛|(?<![^\W_])or(?![^\W_])|(?<![^\W_])and(?![^\W_])|(?<!\S)أو(?!\S)|(?<!\S)و(?=\S))\s*", re.IGNORECASE)
_RANGE = re.compile(r"(\d+)\s*(?:-|–|—|to|or|إلى|الى|أو|او)\s*(\d+)\s*\+?\s*(?:years?|yrs?|months?|سنو\w*|سنة|أعوام|عام|أشهر|شهر)", re.IGNORECASE)
_WORD = re.compile(r"\w+", re.UNICODE)
_TRIM = " \t\r\n.,;:،؛-–—•*·()[]"
COVER = 0.75


def _clean(text: str) -> str:
    return " ".join(str(text).strip(_TRIM).split())


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall(normalize(text)) if len(w) >= 3}


def _key(text: str) -> str:
    return " ".join(_WORD.findall(normalize(text)))


def _covered(text: str, pool: set[str]) -> bool:
    words = _tokens(text)
    return bool(words) and sum(1 for w in words if w in pool) / len(words) >= COVER


def _is_item(raw: Any) -> bool:
    return isinstance(raw, dict) and isinstance(raw.get("text"), str) and raw["text"].strip() and isinstance(raw.get("source_text"), str) and raw["source_text"].strip()


def _logic(raw: dict) -> dict:
    existing = raw.get("logic")
    return dict(existing) if isinstance(existing, dict) else {"options": None, "examples": None, "ambiguity": None}


def _flag(raw: dict, note: str) -> None:
    logic = _logic(raw)
    for key in ("options", "examples", "ambiguity"):
        logic.setdefault(key, None)
    current = logic.get("ambiguity")
    current = current.get("note") if isinstance(current, dict) else current
    logic["ambiguity"] = f"{current} {note}" if current else note
    raw["logic"] = logic


def _source(raw: dict, jd: str) -> tuple[str, tuple[int, int] | None]:
    span = locate_span(jd, raw["source_text"]) if jd else None
    return (jd[span[0]:span[1]] if span else raw["source_text"]), span


# ── examples ────────────────────────────────────────────────────────────────────────────────────────────────────────

def _example_names(tail: str) -> list[str]:
    return [p for p in (_clean(x) for x in _LIST_SPLIT.split(tail)) if p]


def fold_examples(items: list, jd: str, category: str, review: list[Issue]) -> list:
    """Illustrations are never requirements. An item whose own words are the illustration after "such as" is folded into its head."""
    out: list = []
    heads: dict[str, dict] = {}                          # source wording -> the item that carries the examples
    for raw in items:
        if not _is_item(raw):
            out.append(raw)
            continue
        source, _ = _source(raw, jd)
        marker = _EXAMPLE_MARKER.search(source)
        logic = raw.get("logic") if isinstance(raw.get("logic"), dict) else {}
        if marker is None or logic.get("options") or raw.get("alternatives"):
            out.append(raw)
            continue
        head_words, tail = source[:marker.start()], source[marker.end():]
        text_tokens = _tokens(raw["text"])
        is_example = bool(text_tokens) and _covered(raw["text"], _tokens(tail)) and not _covered(raw["text"], _tokens(head_words))
        key = _key(source)
        if is_example:
            head = heads.get(key)
            if head is None:                                      # the model made the illustration the requirement: rebuild the head from the wording
                head_text = _clean(head_words)
                if not head_text:
                    out.append(raw)
                    continue
                head = {**{k: copy.deepcopy(v) for k, v in raw.items() if k not in ("logic", "alternatives", "experience", "text")},
                        "text": head_text, "experience": None, "logic": {"options": None, "examples": [], "ambiguity": None}}
                heads[key] = head
                out.append(head)
            head["logic"]["examples"] = [*(head["logic"].get("examples") or []), *[e for e in _example_names(raw["text"]) if e not in (head["logic"].get("examples") or [])]]
            review.append(Issue("example_not_a_requirement", f"\"{_clean(raw['text'])[:60]}\" is an example in \"{_clean(source)[:80]}\"; it was folded into \"{head['text'][:60]}\" and is not scored",
                                category=category))
            continue
        if _tokens(head_words) and _covered(raw["text"], _tokens(head_words)) and not logic.get("examples"):
            names = _example_names(tail)                           # the item is the head: record the illustrations beside it
            if names and not any(_key(n) == _key(raw["text"]) for n in names):
                raw = {**raw, "logic": {**_logic(raw), "examples": names}}
                heads[key] = raw
        elif marker is not None and not _tokens(head_words) and False:
            pass
        out.append(raw)
    return out


# ── options joined by AND ───────────────────────────────────────────────────────────────────────────────────────────

def _option_text(option: Any) -> str | None:
    text = option.get("text") if isinstance(option, dict) else option
    return text.strip() if isinstance(text, str) and text.strip() else None


def split_and_options(items: list, jd: str, category: str, review: list[Issue]) -> list:
    """Options the source wording joins only by AND ("X and Y") are two requirements, not alternatives: the model reversed the logic."""
    out: list = []
    for raw in items:
        logic = raw.get("logic") if _is_item(raw) and isinstance(raw.get("logic"), dict) else None
        options = [t for t in (_option_text(o) for o in (logic or {}).get("options") or []) if t]
        parts = any(isinstance(o, dict) and o.get("all_of") for o in (logic or {}).get("options") or [])
        if not logic or len(options) < 2 or parts:
            out.append(raw)
            continue
        source, span = _source(raw, jd)
        hay = normalize(source)
        cursor, gaps, ok = 0, [], True
        for option in options:
            at = hay.find(normalize(option), cursor)
            if at < 0:
                ok = False
                break
            if gaps is not None and cursor and at >= cursor:
                gaps.append(hay[cursor:at])
            cursor = at + len(normalize(option))
        if not ok:
            out.append(raw)
            continue
        text_between = " | ".join(gaps)
        has_or, has_and = bool(_OR.search(text_between)), bool(_AND.search(text_between))
        if has_and and not has_or:
            for option in options:
                out.append({**{k: copy.deepcopy(v) for k, v in raw.items() if k not in ("logic", "alternatives", "experience", "text", "also_stated_in")},
                            "text": option, "experience": None, "logic": None})
            review.append(Issue("options_joined_by_and_split",
                                f"\"{_clean(source)[:80]}\" joins {len(options)} items with AND: they are separate requirements that must all be met, not alternatives",
                                category=category))
            continue
        if has_and and has_or:
            raw = {**raw}
            _flag(raw, "The wording joins these options with both AND and OR; confirm which are alternatives and which must all be met.")
        out.append(raw)
    return out


# ── the same statement twice ────────────────────────────────────────────────────────────────────────────────────────

def merge_same_statements(items: list, jd: str, category: str, review: list[Issue]) -> list:
    """The same requirement text stated twice is one criterion: one weight, both sources kept. Conflicting importance stays Required (fail
    closed) and is flagged. Statements that differ in any number are different requirements and are never merged."""
    out: list = []
    first_by_key: dict[str, dict] = {}
    for raw in items:
        if not _is_item(raw):
            out.append(raw)
            continue
        key = _key(raw["text"])
        head = first_by_key.get(key)
        if head is None:
            first_by_key[key] = raw
            out.append(raw)
            continue
        source, _ = _source(raw, jd)
        head_source, _ = _source(head, jd)
        if numbers_in(source) != numbers_in(head_source) or head.get("experience") != raw.get("experience"):
            out.append(raw)
            continue
        head_importance = str(head.get("importance", "required")).lower()
        importance = str(raw.get("importance", "required")).lower()
        also = list(head.get("also_stated_in") or [])
        if source and source != head_source and source not in also:
            also.append(source)
        head["also_stated_in"] = also
        review.append(Issue("same_statement_merged", f"\"{_clean(raw['text'])[:60]}\" is stated twice; it is one criterion with one weight (both statements are kept)", category=category))
        if head_importance != importance:
            head["importance"], head["importance_cue"] = "required", None
            _flag(head, "The job description states this as both required and preferred (conflicting wording); it is kept as required until a person confirms.")
            review.append(Issue("conflicting_importance", f"\"{_clean(raw['text'])[:60]}\" is stated as both required and preferred; kept as required and flagged for review", category=category))
    return out


# ── plain alternatives get the options structure ────────────────────────────────────────────────────────────────────

def upgrade_alternatives(items: list) -> list:
    """An item that lists alternatives without the options structure (an older model field, or the code's own OR merge) is given one, so
    every OR criterion is assessed and shown per option."""
    out = []
    for raw in items:
        alternatives = raw.get("alternatives") if isinstance(raw, dict) else None
        logic = raw.get("logic") if isinstance(raw, dict) else None
        has_options = isinstance(logic, dict) and logic.get("options")
        if (isinstance(alternatives, list) and len(alternatives) >= 2 and all(isinstance(a, str) and a.strip() for a in alternatives) and not has_options):
            raw = {**raw, "logic": {**_logic(raw), "options": [{"text": a.strip(), "acceptance": "direct", "all_of": None} for a in alternatives]}}
        out.append(raw)
    return out


# ── a range is not a threshold ──────────────────────────────────────────────────────────────────────────────────────

def range_note(source: str | None) -> str | None:
    match = _RANGE.search(source or "")
    if match and int(match.group(1)) != int(match.group(2)):
        low, high = sorted((int(match.group(1)), int(match.group(2))))
        return f"The job description states a range ({low}-{high}) for this requirement, not one threshold; {low} was used. Confirm the figure."
    return None
