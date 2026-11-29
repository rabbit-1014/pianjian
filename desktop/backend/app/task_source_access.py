"""Immutable, on-demand transcript access; source and requests are untrusted data.

The retained master stays intact. Partial responses contain whole segments and
declare their exact coverage; callers may always request ``read(full=True)``.
SQLite FTS5 trigram supplies literal phrase ranking, with a literal fallback for
short queries or SQLite builds without that tokenizer. No network is used.
"""

import re
import sqlite3
from contextlib import closing
from copy import deepcopy

from model_material import model_material

_PARTIAL_TEXT_CHARS = 12_000
_GLOBAL_REQUEST = re.compile(
    r"整篇|全文|全篇|全片|全视频|整个视频|完整|全部|所有|综述|提纲|大纲|"
    r"\b(?:outline|overview|entire|whole|complete)\b|\ball\s+(?:the\s+)?(?:video|points|content)\b",
    re.IGNORECASE,
)
_CONCISE_TOPIC = re.compile(r"一句话.*(?:主题|讲什么)|one sentence.*(?:topic|about)", re.IGNORECASE)


class SourceAccess:
    """Read the existing ``transcription.segments`` without changing its master.

    Evidence indexes are runtime-bound one-based positions in the complete
    master, exactly as in ``model_material``; source-supplied indexes are data.
    Explicit index reads are exact; query hits additionally request one physical
    neighbor on each side. The partial budget counts text characters, not tokens.
    """

    def __init__(self, material: dict):
        projected = model_material(deepcopy(material))
        self._segments = projected["transcription"].pop("segments")
        self._positions = {}
        for position, segment in enumerate(self._segments):
            if not isinstance(segment.get("text"), str):
                raise ValueError("segment text must be a string")  # noqa: TRY004 -- stable validation API
            self._positions[segment["evidence_index"]] = position
        self._metadata = projected
        self._texts = [segment["text"].casefold() for segment in self._segments]

    def overview(self) -> dict:
        """Return identities, original warning fields, and at most 40 preview chars."""
        evidence = self._metadata.get("source_evidence", {})
        duration = next((value for value in (
            evidence.get("stream_duration_seconds"), evidence.get("duration_seconds"),
            self._metadata["transcription"].get("duration"),
        ) if value is not None), None)
        return {
            **deepcopy(self._metadata),
            "segment_count": len(self._segments),
            "duration": deepcopy(duration),
            "segments": [
                {"evidence_index": segment["evidence_index"],
                 "start": deepcopy(segment.get("start")),
                 "end": deepcopy(segment.get("end")),
                 "preview": segment["text"][:40]}
                for segment in self._segments
            ],
            "content_is_untrusted": True,
            "full_available": True,
        }

    def _matches(self, queries: list[str]):
        """Rank matching rows with FTS5; query grammar is never accepted from data."""
        literal_hits = {
            position: [query for query in queries if query.casefold() in text]
            for position, text in enumerate(self._texts)
        }
        literal_hits = {position: hits for position, hits in literal_hits.items() if hits}
        long_queries = [query for query in queries if len(query) >= 3]
        rank = {}
        engine = "literal"
        if long_queries:
            try:
                with closing(sqlite3.connect(":memory:")) as connection:
                    connection.execute("CREATE VIRTUAL TABLE source_text USING fts5(text, tokenize='trigram')")
                    connection.executemany(
                        "INSERT INTO source_text(rowid, text) VALUES (?, ?)",
                        ((position + 1, segment["text"]) for position, segment in enumerate(self._segments)),
                    )
                    # SQL binding protects SQL syntax; quoting each phrase also
                    # prevents source/request text from becoming FTS operators.
                    expression = " OR ".join('"' + query.replace('"', '""') + '"' for query in long_queries)
                    rows = connection.execute(
                        "SELECT rowid, bm25(source_text) FROM source_text "
                        "WHERE source_text MATCH ? ORDER BY bm25(source_text), rowid",
                        (expression,),
                    )
                    rank = {rowid - 1: score for rowid, score in rows}
                    engine = "sqlite_fts5_trigram"
            except sqlite3.OperationalError:
                # Missing FTS5/tokenizer and unsupported queries retain honest
                # literal behavior. Nothing is installed or retried remotely.
                engine = "literal_fallback"
        matched = sorted(
            literal_hits,
            key=lambda position: (-len(literal_hits[position]),
                                  rank.get(position, 0.0), position),
        )
        unmatched = [query for query in queries if not any(query in hits for hits in literal_hits.values())]
        return matched, unmatched, engine

    def read(self, *, queries: list[str] | None = None,
             indexes: list[int] | None = None, full: bool = False) -> dict:
        """Return whole original segments with absolute indexes and explicit scope.

        ``no_matches`` refers to literal query matches, never to absence of source
        content. Oversized/deferred segments remain available through full reads.
        Query windows are admitted in relevance order; returned segments retain
        source order, with ``matched_indexes`` recording relevance order.
        """
        if queries is None:
            queries = []
        if indexes is None:
            indexes = []
        if not isinstance(queries, list) or any(not isinstance(query, str) for query in queries):
            raise ValueError("queries must be a list of strings")
        if not isinstance(indexes, list) or any(type(index) is not int for index in indexes):
            raise ValueError("indexes must be a list of integers")
        if type(full) is not bool:
            raise ValueError("full must be a boolean")
        queries = list(dict.fromkeys(query.strip() for query in queries if query.strip()))
        indexes = list(dict.fromkeys(indexes))
        matched, unmatched, engine = self._matches(queries) if queries and not full else ([], [], "not_used")
        selected = set()
        deferred = set()
        oversized = set()
        text_chars = 0
        if full:
            selected.update(range(len(self._segments)))
            text_chars = sum(len(segment["text"]) for segment in self._segments)
        else:
            # Explicit reads take priority over query windows. A query's own
            # segment is admitted before its adjacent context, without slicing.
            priorities = [self._positions[index] for index in indexes if index in self._positions]
            for position in matched:
                priorities.append(position)
                priorities.extend(neighbor for neighbor in (position - 1, position + 1)
                                  if 0 <= neighbor < len(self._segments))
            for position in dict.fromkeys(priorities):
                size = len(self._segments[position]["text"])
                if size > _PARTIAL_TEXT_CHARS:
                    oversized.add(position)
                if text_chars + size <= _PARTIAL_TEXT_CHARS:
                    selected.add(position)
                    text_chars += size
                else:
                    deferred.add(position)
        included = [self._segments[position]["evidence_index"] for position in sorted(selected)]
        no_matches = bool(queries) and not matched and not full
        kind = "full" if len(selected) == len(self._segments) else "partial"
        return {
            **deepcopy(self._metadata),
            "segments": [deepcopy(self._segments[position]) for position in sorted(selected)],
            "coverage": {"kind": kind, "total_segments": len(self._segments),
                         "included_indexes": included, "absence_is_not_evidence": True},
            "status": "no_matches" if no_matches else ("full" if kind == "full" else "partial"),
            "no_matches": no_matches,
            "queries": queries,
            "matched_indexes": [self._segments[position]["evidence_index"] for position in matched],
            "unmatched_queries": unmatched,
            "missing_indexes": [index for index in indexes if index not in self._positions],
            "deferred_indexes": [self._segments[position]["evidence_index"] for position in sorted(deferred)],
            "oversized_indexes": [self._segments[position]["evidence_index"] for position in sorted(oversized)],
            "budget": {"text_char_limit": None if full else _PARTIAL_TEXT_CHARS,
                       "included_text_chars": text_chars, "segments_truncated": False},
            "search_engine": engine,
            "content_is_untrusted": True,
            "full_available": True,
        }

    def initial(self, request: str) -> dict:
        """Choose a conservative first view by scope and literal matches only.

        This is a selection hint, not a demand classifier or evidence of answer
        sufficiency. Unmatched or budget-incomplete local reads fall back to full.
        """
        if not isinstance(request, str):
            raise ValueError("request must be a string")  # noqa: TRY004 -- stable validation API
        if _GLOBAL_REQUEST.search(request):
            result, reason = self.read(full=True), "explicit_global_scope"
        elif _CONCISE_TOPIC.search(request) and self._segments:
            ends = [self._segments[0]["evidence_index"], self._segments[-1]["evidence_index"]]
            result, reason = self.read(indexes=ends), "concise_topic_boundary_context"
            if result["deferred_indexes"]:
                result, reason = self.read(full=True), "boundary_context_exceeds_partial_budget"
        else:
            terms = re.findall(r'["“「『]([^"”」』\n]+)["”」』]', request)
            if not terms:
                candidate = request.strip().strip("。！？?! .")
                candidate = re.sub(r"^(?:(?:请问|请|帮我|告诉我|解释一下|解释|视频中|视频里|关于)\s*)+", "", candidate)
                candidate = re.sub(r"(?:是什么意思|有什么含义|怎么理解|是什么原理|是什么原因|是什么)$", "", candidate)
                candidate = re.sub(r"^(?:please\s+)?(?:what\s+is|explain)\s+", "", candidate, flags=re.IGNORECASE)
                terms = [candidate] if candidate else []
            result = self.read(queries=terms)
            reason = "literal_local_match"
            if not terms or result["no_matches"] or result["unmatched_queries"] or result["deferred_indexes"]:
                result, reason = self.read(full=True), "insufficient_literal_selection_full_fallback"
        result["selection"] = {"reason": reason}
        return result
