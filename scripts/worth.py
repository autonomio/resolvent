"""Effective number of studies for one outcome, with exact bounds for grade decisions."""
from __future__ import annotations

import json
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any

LOW_FLOOR = Fraction(9, 5)
UNKNOWN = (Fraction(1), 1)
NONE = (Fraction(0), 1)


def _correlation(shared: Any, size: Any, other_size: Any) -> tuple[Fraction, int]:
    """The upper bound of the correlation between two studies' results, as numerator and the integer under the root."""
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (shared, size, other_size)):
        return UNKNOWN
    if size == 0 or other_size == 0:
        return NONE
    return Fraction(shared), size * other_size


def _higher(a: tuple[Fraction, int], b: tuple[Fraction, int]) -> bool:
    return a[0] * a[0] * b[1] > b[0] * b[0] * a[1]


def _bounds(term: tuple[Fraction, int], digits: int) -> tuple[Fraction, Fraction]:
    value, root = term
    exact = isqrt(root)
    if exact * exact == root:
        return value / exact, value / exact
    scale = 10 ** digits
    low = Fraction(isqrt(root * scale * scale), scale)
    return value / (low + Fraction(1, scale)), value / low


@dataclass(frozen=True)
class Worth:
    """How many independent studies a claim's evidence amounts to, kept exact: each pair's correlation is a numerator
    over the square root of an integer."""

    studies: int
    correlations: tuple[tuple[Fraction, int], ...]
    flagged: tuple[tuple[str, str], ...]
    pairs: tuple[dict, ...] = ()
    study_ids: tuple[str, ...] = ()

    def _sums(self, digits: int) -> tuple[Fraction, Fraction]:
        bounds = [_bounds(term, digits) for term in self.correlations]
        return sum((b[0] for b in bounds), Fraction(0)), sum((b[1] for b in bounds), Fraction(0))

    def at_least(self, floor: Fraction) -> bool:
        """Whether the worth is at least the floor, decided exactly; no counted study is worth nothing."""
        n = self.studies
        if n == 0:
            return False
        limit = (Fraction(n * n) / floor - n) / 2
        digits = 8
        while True:
            low, high = self._sums(digits)
            if high <= limit:
                return True
            if low > limit:
                return False
            digits *= 2

    def approximate(self, digits: int = 12) -> Fraction:
        """The worth to within 10^-digits, for display."""
        if self.studies == 0:
            return Fraction(0)
        low, high = self._sums(digits)
        return Fraction(self.studies ** 2) / (self.studies + low + high)


def time_point(value: Any) -> Any:
    """A time point as it is compared: text as written; a typed time point as its value, unit and start, with the
    value as an exact fraction and without its span; an unstated one as its state."""
    if not isinstance(value, dict) or 'state' in value:
        return value.get('state') if isinstance(value, dict) else value
    number = value['value']
    return (Fraction(number['decimal']) if 'decimal' in number else number['state'],
            json.dumps(value['unit'], sort_keys=True), json.dumps(value['from'], sort_keys=True))


def stated_time_point(value: Any) -> bool:
    """Whether a time point is given: as text, or typed with its value, unit and start all stated."""
    if isinstance(value, str):
        return True
    return isinstance(value, dict) and 'state' not in value and not any(
        isinstance(part, dict) and 'state' in part for part in (value['value'], value['unit'], value['from']))


def matches_outcome(entry: dict, outcome: dict) -> bool:
    identity = entry['outcome']
    measurement = identity.get('measurement')
    return (identity['name'] == outcome.get('name')
            and time_point(identity['time_point']) == time_point(outcome.get('time_point'))
            and (not isinstance(measurement, str) or measurement == outcome.get('measurement')))


def _population(entry: dict) -> str:
    """An entry's analysis population as a key: the term, the other population's name, or its unstated state."""
    return json.dumps(entry.get('analysis_population', {'state': 'unreported'}), sort_keys=True)


def _chosen(found: dict[str, set[str]], ids: tuple[str, str]) -> str | None:
    """The analysis population a pair's worth uses: intention to treat when an entry gives it, otherwise the one
    population both studies' records give, otherwise the only one given; None when none of these settles it."""
    itt = json.dumps('intention_to_treat')
    if itt in found:
        return itt
    shared = [key for key, sides in found.items() if set(ids) <= sides]
    if len(shared) == 1:
        return shared[0]
    return next(iter(found)) if len(found) == 1 else None


def worth(study_ids: list[str], outcome: Any, records: dict[str, list[dict]], resolve: dict[str, str]) -> Worth:
    """The worth of the studies named that have a record, from every record of each, using the sharing entries for the
    outcome; a study every run has withdrawn counts for nothing. A pair
    judges duplicates and disagreements within one analysis population: intention to treat if an entry gives it,
    otherwise the one both studies' records give. When neither settles it, every entry counts and the pair is
    flagged."""
    ids = [i for i in dict.fromkeys(study_ids) if records.get(i)]
    outcome = outcome if isinstance(outcome, dict) else {}
    stated = isinstance(outcome.get('name'), str) and stated_time_point(outcome.get('time_point'))
    linked: set[frozenset] = set()
    entries: dict[frozenset, dict[str, set]] = {}
    sides: dict[frozenset, dict[str, set[str]]] = {}
    for study_id in ids:
        for study in records.get(study_id, []):
            for link in study.get('sharing', []):
                other = resolve.get(link['study_id'])
                if other not in ids or other == study_id:
                    continue
                pair = frozenset((study_id, other))
                linked.add(pair)
                for entry in link['outcomes']:
                    if stated and matches_outcome(entry, outcome):
                        sizes = {study_id: entry['size'], other: entry['other_size']}
                        first, second = sorted(pair)
                        population = _population(entry)
                        entries.setdefault(pair, {}).setdefault(population, set()).add(
                            tuple(v if isinstance(v, int) else None for v in (entry['shared'], sizes[first], sizes[second])))
                        sides.setdefault(pair, {}).setdefault(population, set()).add(study_id)
    correlations, flagged, pairs = [], [], []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            pair = frozenset((a, b))
            by_population = entries.get(pair, {})
            population = _chosen(sides.get(pair, {}), (a, b)) if by_population else None
            unsettled = len(by_population) > 1 and population is None
            listed = sorted(by_population[population] if population is not None else
                            {e for found in by_population.values() for e in found}, key=repr)
            independent = stated and pair not in linked
            chosen = (0, None, None) if independent else (None, None, None)
            highest = NONE if independent else UNKNOWN
            for index, entry in enumerate(listed):
                found = _correlation(*entry)
                if index == 0 or _higher(found, highest):
                    highest, chosen = found, entry
            correlations.append(highest)
            if len(listed) > 1 or unsettled:
                flagged.append(tuple(sorted(pair)))
            pairs.append({'study_ids': sorted(pair), 'linked': pair in linked, 'shared': chosen[0], 'size': chosen[1],
                          'other_size': chosen[2], 'correlation': highest, 'flagged': len(listed) > 1 or unsettled,
                          'analysis_population': json.loads(population) if population is not None else None,
                          'unknown': not independent and highest == UNKNOWN and None in chosen})
    return Worth(len(ids), tuple(correlations), tuple(flagged), tuple(pairs), tuple(ids))


def _decimal(value: Fraction, places: int = 4) -> str:
    scaled = round(value * 10 ** places)
    sign = '-' if scaled < 0 else ''
    whole, part = divmod(abs(scaled), 10 ** places)
    return f'{sign}{whole}.{part:0{places}d}'


def _exact(term: tuple[Fraction, int]) -> str | None:
    value, root = term
    exact = isqrt(root)
    return str(value / exact) if exact * exact == root else None


def _written(term: tuple[Fraction, int]) -> str:
    return _exact(term) or f'{term[0]}/√{term[1]}'


def worth_report(found: Worth, keys: dict[str, str]) -> dict:
    """The worth and the numbers behind it, for readers: exact where it is rational, and to four places. In each pair,
    `size` is the first study's and `other_size` the second's."""
    exact = [_exact(term) for term in found.correlations]
    value = None
    if found.studies == 0:
        value = Fraction(0)
    elif all(e is not None for e in exact):
        value = Fraction(found.studies ** 2) / (found.studies + 2 * sum((Fraction(e) for e in exact), Fraction(0)))
    return {
        'exact': None if value is None else str(value),
        'decimal': _decimal(value if value is not None else found.approximate()),
        'at_least_1_8': found.at_least(LOW_FLOOR),
        'studies': [{'id': i, 'key': keys.get(i)} for i in found.study_ids],
        'pairs': [{**{k: v for k, v in pair.items() if k != 'correlation'},
                   'correlation': {'exact': _written(pair['correlation']),
                                   'decimal': _decimal(sum(_bounds(pair['correlation'], 12)) / 2)}}
                  for pair in found.pairs],
    }
