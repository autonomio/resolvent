"""Optional, read-only claim pages over one host-authorized, immutable revision.

The host owns storage, snapshot isolation and validation. This module has no
repository, compiler or third-party imports. Search matches are discovery hints.
"""
from collections import Counter, defaultdict
from heapq import nsmallest
from itertools import chain
import json
import re


MAX_BYTES = 32 * 1024


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _words(text):
    return set(re.findall(r'\w+', text.casefold()))


def index_terms(statement):
    """One posting per distinct word, plus the empty enumeration key."""
    return _words(statement) | {''}


def inverted_index(claims):
    """Build an optional in-memory lookup over a fixed authorized mapping."""
    terms = defaultdict(list)
    for key, row in claims.items():
        if row['state'] in ('active', 'retired'):
            for word in index_terms(row['statement']):
                terms[word, row['state']].append(key)

    def postings(word, include_retired):
        active = terms.get((word, 'active'), ())
        return chain(active, terms.get((word, 'retired'), ())) if include_retired else iter(active)

    return postings


class ClaimReader:
    """One view of claim metadata, directed links and lazily loaded detail.

    claims maps IDs to records with statement and state. Each link is a tuple
    (from_id, relation, to_id, via_id). load(id) returns JSON for inspection.
    Keep these inputs fixed for the lifetime of the reader. Optional callbacks
    postings(word, include_retired) and neighbors(id) belong to that same view.
    Supply unique visible IDs per word and (other, kind, direction, via)
    tuples for each requested neighborhood. Use links=() with neighbors.
    A lazy store can supply state(id) returning the current state or None
    for an unknown ID without reading the full card.
    """

    def __init__(self, revision, claims, links, load, *, postings=None, neighbors=None, state=None):
        if not isinstance(revision, str) or not revision:
            raise ValueError('A fixed revision is required')
        self.revision = revision
        self.claims = claims
        self.load = load
        self.postings = postings
        self.neighbors = neighbors
        self.state = state
        self.links = defaultdict(list)
        for start, relation, end, via in links:
            if neighbors is not None:
                raise ValueError('Use either links or a neighbor lookup')
            if start not in claims or end not in claims:
                raise ValueError('Link outside this revision')
            self.links[start].append((end, relation, 'outgoing', via))
            self.links[end].append((start, relation, 'incoming', via))

    @classmethod
    def from_knowledge(cls, knowledge, *, indexed=False):
        """Adapt an already verified Knowledge object. Never open a package here."""
        records = knowledge.records

        def links():
            for link in records['graph'].values():
                if link['state'] == 'active':
                    yield link['from'], link['type'], link['to'], link['id']
            for row in records['evidence'].values():
                for claim in row['claim_ids']:
                    for premise in row['premise_claim_ids']:
                        yield claim, 'premise', premise, row['id']

        return cls(knowledge.build['manifest_sha256'], records['claims'], links(),
                   lambda key: knowledge.lookup(key, level=2),
                   postings=inverted_index(records['claims']) if indexed else None)

    def read(self, operation, query, *, offset=0, limit=20, max_bytes=MAX_BYTES, include_retired=False):
        """Read one bounded page. Offsets count cards, or characters for inspect."""
        if (type(offset) is not int or not 0 <= offset < 2**63 or
                type(limit) is not int or not 1 <= limit <= 100 or
                type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES or
                type(include_retired) is not bool or not isinstance(query, str)):
            raise ValueError('Invalid claim query or page bounds')
        page = dict(revision=self.revision, operation=operation, query=query,
                    include_retired=include_retired, offset=offset, next_offset=None)

        if len(_json(dict(page, items=[], total=len(self.claims))).encode()) > max_bytes:
            raise ValueError('Query exceeds page budget')

        def visible(key):
            if self.state is None:
                row = self.claims.get(key)
                state = row['state'] if row is not None else None
            else:
                state = self.state(key)
            return state == 'active' or (include_retired and state == 'retired')

        def card(key):
            row = self.claims[key]
            text = row['statement']
            return dict(id=key, state=row['state'], preview=text[:240], preview_truncated=len(text) > 240)

        if operation == 'find':
            words = _words(query)
            if query.strip() and not words:
                raise ValueError('Use keywords or an empty query to enumerate claims')
            if self.postings is None:
                scores = {}
                for key, row in self.claims.items():
                    if visible(key):
                        score = len(words & _words(row['statement'])) if words else 0
                        if score or not words:
                            scores[key] = score
            else:
                scores = Counter()
                for word in words or {''}:
                    scores.update(self.postings(word, include_retired))
                # Validate before counting, even when the bad ID is off-page.
                if any(not visible(key) for key in scores):
                    raise ValueError('Index outside this view')
            total = len(scores)
            keys = nsmallest(offset + limit, scores, key=lambda key: (-scores[key], key))

            items = (dict(card(key), relevance=scores[key] if words else 0) for key in keys[offset:])
        elif operation in ('expand', 'inspect'):
            if not visible(query):
                raise ValueError('Unknown claim in this view')
            if operation == 'inspect':
                page['state'] = self.claims[query]['state']
                return _passage(page, _json(self.load(query)), max_bytes)
            edges = self.neighbors(query) if self.neighbors is not None else self.links.get(query, ())
            hits = sorted(link for link in edges if visible(link[0]))
            total = len(hits)
            items = (dict(card(key), relation=kind, direction=direction, via=via)
                     for key, kind, direction, via in hits[offset:offset+limit])
        else:
            raise ValueError('Use find, expand or inspect')

        page.update(items=[], total=total)
        for item in items:
            end = offset + len(page['items']) + 1
            candidate = dict(page, items=page['items'] + [item],
                             next_offset=end if end < total else None)
            if len(_json(candidate).encode()) > max_bytes:
                if not page['items']:
                    raise ValueError('Page cannot fit one claim card')
                break
            page = candidate
        return page


def _passage(page, text, max_bytes):
    """Count the serialized response, including UTF-8 and JSON string escaping."""
    start = page['offset']
    if start >= len(text):
        raise ValueError('Offset outside claim detail')
    low, high = start, min(len(text), start + max_bytes)
    result = None
    while low < high:
        end = (low + high + 1) // 2
        candidate = dict(page, text=text[start:end], next_offset=end if end < len(text) else None)
        if len(_json(candidate).encode()) <= max_bytes:
            result = candidate
            low = end
        else:
            high = end - 1
    if result is None:
        raise ValueError('Page cannot fit claim detail')
    return result
