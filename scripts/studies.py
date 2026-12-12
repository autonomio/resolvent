"""Study records and claim envelopes (schema 1.4) on their way into the canonical model.

A contribution names a study by a key it already has; the canonical model names it by a study record ID
(`T-…`). Claims point to that ID, so a study's assigned key can change later without rewriting any claim.
"""
from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any

from scripts import model

REPORT_KEYS = ('doi', 'openalex', 'pmid')
LOW_FLOOR = Fraction(9, 5)
UNKNOWN = (Fraction(1), 1)
NONE = (Fraction(0), 1)


def registry_order(studies: list[dict]) -> list[str]:
    """Every identifier of one study's records as keys, in the fixed registry order: registration numbers sorted; then
    the main report's DOI, OpenAlex ID and PubMed ID, in that order; then each other report's in the same order, in the
    order listed. With several records, their main reports come first, in record order."""
    reports = [r for study in studies for r in study['identifiers']['reports']]
    ordered = sorted({k for study in studies for k in study['identifiers']['registrations']})
    for report in [r for r in reports if r['main']] + [r for r in reports if not r['main']]:
        ordered.extend(report[name] for name in REPORT_KEYS if name in report)
    return list(dict.fromkeys(ordered))


def identifier_keys(study: dict) -> list[str]:
    """Every identifier of a study as a key, in the fixed registry order."""
    return registry_order([study])


def numbers(node: Any) -> list[dict]:
    """Every number object (one with a `decimal`) inside an envelope."""
    if isinstance(node, dict):
        found = [node] if 'decimal' in node else []
        return found + [n for value in node.values() for n in numbers(value)]
    if isinstance(node, list):
        return [n for value in node for n in numbers(value)]
    return []


SUPERSCRIPT = str.maketrans('\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b', '0123456789+-')
POWER = re.compile('([+\\-\u2212]?[0-9]+(?:\\.[0-9]+)?)(?:\\s*[x\u00d7\u00b7]\\s*10\\s*(?:\\^\\s*([+\\-\u2212]?[0-9]+)'
                   '|([\u207a\u207b]?[\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+))|[eE]([+\\-\u2212]?[0-9]+))')


def power_value(text: str) -> Fraction | None:
    """The exact value of a number written with a power of ten, as in 5 × 10^9, 5×10⁹ or 5e9, or None."""
    found = POWER.fullmatch(text)
    if found is None:
        return None
    exponent = found.group(2) or (found.group(3) or '').translate(SUPERSCRIPT) or found.group(4)
    return Fraction(found.group(1).replace('\u2212', '-')) * Fraction(10) ** int(exponent.replace('\u2212', '-'))


SEPARATOR = re.compile('(?<=[0-9])[,\u2009\u202f\u00a0 ](?=[0-9]{3})')


def states(text: str, decimal: str) -> bool:
    """Whether a span's text writes the decimal: the same sign, digits and point, allowing thousands separators, a
    minus sign written as U+2212 and a leading plus, or a power of ten exactly equal to it."""
    powered = power_value(text)
    if powered is not None:
        return powered == Fraction(decimal)
    written = SEPARATOR.sub('', text.replace('\u2212', '-'))
    return (written[1:] if written.startswith('+') else written) == decimal


def spans_fit(envelope: dict, statement: str) -> bool:
    """Whether every span of the envelope holds its text in the statement and writes its decimal."""
    try:
        check_spans({'id': '', 'statement': statement, 'envelope': envelope})
    except model.Invalid:
        return False
    return True


def check_spans(claim: dict) -> None:
    """A span's text is in the statement at its position, counted in code points, and writes the decimal, as `states`
    decides."""
    statement = claim['statement']
    for number in numbers(claim['envelope']):
        span = number.get('span')
        if span is None:
            continue
        model.fail(span['end'] <= len(statement) and statement[span['start']:span['end']] == span['text'],
             f"{claim['id']}: span {span['start']}–{span['end']} does not hold {span['text']!r} in the statement")
        model.fail(states(span['text'], number['decimal']),
             f"{claim['id']}: span {span['text']!r} does not write {number['decimal']}")


NON_NEGATIVE = ('events', 'total', 'sd', 'size')
SCALE = {'fraction': Fraction(1), 'percent': Fraction(100)}


def _value(node: Any) -> Fraction | None:
    return Fraction(node['decimal']) if isinstance(node, dict) and 'decimal' in node else None


def _ordered(node: Any, claim_id: str) -> None:
    if isinstance(node, list):
        for value in node:
            _ordered(value, claim_id)
        return
    if not isinstance(node, dict):
        return
    for low, high in (('low', 'high'), ('minimum', 'maximum')):
        a, b = _value(node.get(low)), _value(node.get(high))
        if a is not None and b is not None:
            model.fail(a <= b, f"{claim_id}: its {low} {node[low]['decimal']} is above its {high} {node[high]['decimal']}")
    kind = node.get('kind')
    if kind in ('standard_deviation', 'standard_error') and _value(node.get('number')) is not None:
        model.fail(_value(node['number']) >= 0, f"{claim_id}: a {kind.replace('_', ' ')} is negative")
    if kind == 'confidence_interval' and isinstance(node.get('level'), str):
        model.fail(0 < Fraction(node['level']) <= 100, f"{claim_id}: a confidence level of {node['level']} is outside 0 to 100")
    if kind in ('dose', 'duration', 'age', 'sample_size'):
        for name in ('value', 'low', 'high'):
            found = _value(node.get(name))
            model.fail(found is None or found >= 0, f"{claim_id}: a {kind.replace('_', ' ')} is negative")
    for value in node.values():
        _ordered(value, claim_id)


def check_numbers(claim: dict) -> None:
    """Every low is at most its high and every minimum at most its maximum; a confidence level lies above 0 and at
    most 100; a standard deviation or error, a dose, duration, age or sample size, and a group's events, total, SD and
    size are never negative; a binary group's proportion lies within its scale; and groups have distinct names."""
    _ordered(claim['envelope'], claim['id'])
    value = (claim['envelope'].get('assertion') or {}).get('value')
    if not isinstance(value, dict) or value.get('type') != 'group_comparison':
        return
    names = [group['name'] for group in value['groups'] if 'name' in group]
    model.no_duplicates(names, f"{claim['id']}: group comparison names")
    for index, group in enumerate(value['groups'], 1):
        for name in NON_NEGATIVE:
            found = _value(group.get(name))
            model.fail(found is None or found >= 0, f"{claim['id']}: group {index} has a negative {name}")
        proportion = _value(group.get('proportion'))
        if proportion is not None and value.get('proportion_scale') in SCALE:
            model.fail(0 <= proportion <= SCALE[value['proportion_scale']],
                       f"{claim['id']}: group {index} has a proportion outside its {value['proportion_scale']} scale")


def check_groups(claim: dict) -> None:
    """A binary group in a group comparison has no more events than its total."""
    value = (claim['envelope'].get('assertion') or {}).get('value')
    if not isinstance(value, dict) or value.get('type') != 'group_comparison' or value['outcome_kind'] != 'binary':
        return
    for index, group in enumerate(value['groups'], 1):
        events, total = group.get('events', {}).get('decimal'), group.get('total', {}).get('decimal')
        if events is not None and total is not None:
            model.fail(Fraction(events) <= Fraction(total),
                       f"{claim['id']}: group {index} has {events} events of {total}")


def check_study(study: dict) -> None:
    """A study is named by one of its own identifiers, has at most one main report, gives its design groups distinct
    names, and shares no more of an outcome than either size."""
    groups = study.get('design', {}).get('groups')
    if isinstance(groups, list):
        model.no_duplicates([group['name'] for group in groups], f"{study['id']}: design group names")
    model.fail(study['id'] in identifier_keys(study), f"{study['id']}: a study's id must be one of its identifiers")
    reports = study['identifiers']['reports']
    model.fail(sum(1 for r in reports if r['main']) <= 1, f"{study['id']}: a study names one main report")
    for link in study.get('sharing', []):
        for entry in link['outcomes']:
            counts = [entry[k] for k in ('shared', 'size', 'other_size')]
            if all(isinstance(c, int) for c in counts):
                model.fail(counts[0] <= min(counts[1:]),
                           f"{study['id']}: shared count {counts[0]} with {link['study_id']} exceeds a study's size")


def check_studies(p: dict) -> None:
    """Each study is listed once, holds to `check_study`, and names sources that resolve."""
    sources = {s['id'] for s in p['sources']}
    owner: dict[str, str] = {}
    for study in p.get('studies', []):
        check_study(study)
        for report in study['identifiers']['reports']:
            model.fail(set(report.get('source_ids', [])) <= sources, f"{study['id']}: a report names an unknown source")
        for key in identifier_keys(study):
            model.fail(key not in owner, f"{study['id']}: shares identifier {key} with {owner.get(key)}; list a study once")
            owner[key] = study['id']


def check_envelopes(p: dict) -> None:
    """An envelope's spans match its statement and its references resolve within the contribution."""
    check_studies(p)
    studies = {s['id'] for s in p.get('studies', [])}
    sources = {s['id'] for s in p['sources']}
    for claim in p['claims']:
        if 'envelope' not in claim:
            continue
        envelope = claim['envelope']
        check_spans(claim)
        check_groups(claim)
        check_numbers(claim)
        design = envelope.get('design')
        named = design.get('study_ids', []) if isinstance(design, dict) else []
        if isinstance(design, dict):
            model.fail(set(named) <= studies, f"{claim['id']}: its envelope names a study without a study record")
        provenance = envelope.get('provenance', {})
        model.fail(set(provenance.get('evidence_ids', [])) <= set(claim['evidence_ids']),
             f"{claim['id']}: envelope provenance names evidence the claim does not use")
        model.fail(set(provenance.get('source_ids', [])) <= sources, f"{claim['id']}: envelope provenance names an unknown source")
        for assessment in envelope.get('assessments', []):
            if assessment['kind'] == 'study_bias':
                model.fail(assessment['study_id'] in named, f"{claim['id']}: a study-bias assessment names a study outside design")


def check_canonical(claims: dict[str, dict], studies: dict[str, dict], evidence: dict[str, dict],
                    sources: dict[str, dict], sent: Callable[[str, int], dict | None],
                    admitted: Callable[[str], int], runs: list[str]) -> None:
    """Every identifier resolves to one study record; each record holds studies its runs' editions sent, each run's
    from its latest admitted edition or withdrawn by the next edition and not sent since; every study a run's latest
    admitted edition sent is held; each match names a study
    that edition sent, matched on that study's identifiers; and every canonical envelope's references resolve and its
    numbers hold."""
    owner: dict[str, str] = {}
    for record in studies.values():
        model.no_duplicates([kept['submission_id'] for kept in record['records']], f"{record['id']}.records")
        model.fail([record['key'], *record['aliases']] == registry_order([kept['study'] for kept in record['records']]),
                   f"{record['id']}: its key and aliases are not its records' identifiers in registry order")
        for kept in record['records']:
            check_study(kept['study'])
            if 'withdrawn_in' in kept:
                model.fail(kept['withdrawn_in'] > kept['edition'],
                           f"{record['id']}: a record of edition {kept['edition']} is withdrawn in edition {kept['withdrawn_in']}")
        for entry in [*record['records'], *record['matches']]:
            edition = sent(entry['submission_id'], entry['edition'])
            model.fail(edition is not None,
                       f"{record['id']}: names edition {entry['edition']} of {entry['submission_id']}, which it has not reached")
            model.fail(sent(entry['submission_id'], entry.get('withdrawn_in', 1)) is not None,
                       f"{record['id']}: a record is withdrawn in an edition {entry['submission_id']} has not reached")
            by_key = {study['id']: study for study in edition.get('studies', [])}
            if 'study' in entry:
                model.fail(by_key.get(entry['study']['id']) == entry['study'],
                           f"{record['id']}: holds a study edition {entry['edition']} of {entry['submission_id']} did not send")
            else:
                matched = by_key.get(entry['study_key'])
                model.fail(matched is not None and set(entry['basis']) <= set(identifier_keys(matched)),
                           f"{record['id']}: a match names a study or identifiers edition {entry['edition']} of "
                           f"{entry['submission_id']} did not send")
        identifiers = {record['key'], *record['aliases']}
        for kept in record['records']:
            run, latest = kept['submission_id'], admitted(kept['submission_id'])
            if 'withdrawn_in' not in kept:
                model.fail(kept['edition'] == latest,
                           f"{record['id']}: holds edition {kept['edition']} of {run}, whose latest admitted edition is {latest}")
                continue
            model.fail(kept['withdrawn_in'] == kept['edition'] + 1 and kept['withdrawn_in'] <= latest,
                       f"{record['id']}: a record of edition {kept['edition']} is withdrawn in edition {kept['withdrawn_in']}")
            for number in range(kept['withdrawn_in'], latest + 1):
                resent = [study['id'] for study in (sent(run, number) or {}).get('studies', [])
                          if identifiers & set(identifier_keys(study))]
                model.fail(not resent, f"{record['id']}: withdrawn in edition {kept['withdrawn_in']} of {run}, "
                                       f"but edition {number} sends it as {', '.join(resent)}")
        for key in [record['key'], *record['aliases']]:
            model.fail(key not in owner, f"{record['id']}: identifier {key} also resolves to {owner.get(key)}")
            owner[key] = record['id']
    active = {(kept['submission_id'], kept['study']['id']) for record in studies.values() for kept in record['records']
              if 'withdrawn_in' not in kept}
    for run in sorted(runs):
        latest = admitted(run)
        for study in (sent(run, latest) or {}).get('studies', []) if latest else []:
            model.fail((run, study['id']) in active,
                       f"{run}: edition {latest} sends study {study['id']}, which no study record holds")
    held = [(claim['id'], claim, claim) for claim in claims.values()]
    held += [(f"{claim['id']} as of edition {entry['edition']} of {entry['submission_id']}", claim, entry)
             for claim in claims.values() for entry in claim.get('history', [])]
    for label, claim, version in held:
        if 'envelope' not in version:
            continue
        envelope = version['envelope']
        check_spans({'id': label, 'statement': claim['statement'], 'envelope': envelope})
        check_groups({'id': label, 'envelope': envelope})
        check_numbers({'id': label, 'envelope': envelope})
        design = envelope.get('design')
        named = design.get('study_ids', []) if isinstance(design, dict) else []
        model.fail(set(named) <= set(studies), f"{label}: its envelope names an unknown study record")
        provenance = envelope.get('provenance', {})
        model.fail(set(provenance.get('evidence_ids', [])) <= set(version['evidence_ids']),
                   f"{label}: envelope provenance names evidence the claim does not use")
        model.fail(set(provenance.get('source_ids', [])) <= set(sources),
                   f"{label}: envelope provenance names an unknown source")
        for assessment in envelope.get('assessments', []):
            if assessment['kind'] == 'study_bias':
                model.fail(assessment['study_id'] in named,
                           f"{label}: a study-bias assessment names a study outside design")


def canonical_record(record_id: str, study: dict, submission_id: str, edition: int) -> dict:
    """A new canonical study record holding one run's record as sent, keyed by its first identifier."""
    keys = identifier_keys(study)
    return {'id': record_id, 'key': keys[0], 'aliases': keys[1:],
            'records': [{'submission_id': submission_id, 'edition': edition, 'study': copy.deepcopy(study)}],
            'matches': []}


def joined_record(record: dict, study: dict, submission_id: str, edition: int) -> dict:
    """The canonical record with one more run's record of the same study: the key is reassigned in registry order over
    every record, the other identifiers stay aliases, and the match is logged with the identifiers it rested on. A
    later edition of a run replaces that run's earlier record; it is logged as a match only when another run's record
    is there to match, resting on every identifier the record held, the run's earlier record's included."""
    result = copy.deepcopy(record)
    others = [r for r in result['records'] if r['submission_id'] != submission_id or r['edition'] == edition]
    known = set(registry_order([r['study'] for r in result['records']]))
    result['records'] = [*others, {'submission_id': submission_id, 'edition': edition, 'study': copy.deepcopy(study)}]
    ordered = registry_order([r['study'] for r in result['records']])
    result['key'], result['aliases'] = ordered[0], ordered[1:]
    if others:
        result['matches'].append({'submission_id': submission_id, 'edition': edition, 'study_key': study['id'],
                                  'basis': [k for k in identifier_keys(study) if k in known]})
    return result


def counted(record: dict) -> list[dict]:
    """The studies of a canonical study record that count toward worth: every run's record but those a later edition
    of the run withdrew."""
    return [r['study'] for r in record['records'] if 'withdrawn_in' not in r]


def owners(records: dict[str, dict]) -> dict[str, str]:
    """Each identifier of the canonical study records, mapped to the record it resolves to."""
    return {key: record['id'] for record in records.values() for key in [record['key'], *record['aliases']]}


def planned_studies(existing: dict[str, dict], studies: list[dict], new_id: Any, submission_id: str,
                    edition: int) -> tuple[dict[str, str], dict[str, dict]]:
    """Where each sent study goes: the canonical record it shares identifiers with, or a new one. A study sharing
    identifiers with more than one record, or two sent studies resolving to one record, are never matched
    automatically. A new record whose ID an existing record already has takes an ID naming this edition. A record
    holding this run's study from an earlier edition that this edition no longer sends is
    marked withdrawn in this edition."""
    resolved = owners(existing)
    mapping: dict[str, str] = {}
    written: dict[str, dict] = {}
    for study in studies:
        found = sorted({resolved[k] for k in identifier_keys(study) if k in resolved})
        model.fail(len(found) <= 1, f"{study['id']}: shares identifiers with study records {', '.join(found)}; "
                                    'a person decides which study it is')
        model.fail(not found or found[0] not in mapping.values(),
                   f"{study['id']}: resolves to study record {found[0] if found else ''}, as another study this "
                   'contribution sends does; a person decides whether they are one study')
        if found:
            record = written.get(found[0], existing[found[0]])
            written[found[0]] = joined_record(record, study, submission_id, edition)
            mapping[study['id']] = found[0]
        else:
            record_id = new_id(study['id'])
            if record_id in existing or record_id in written:
                record_id = new_id(f"{study['id']}@{edition}")
            mapping[study['id']] = record_id
            written[record_id] = canonical_record(record_id, study, submission_id, edition)
    for record_id, record in existing.items():
        if record_id in written:
            continue
        dropped = [i for i, r in enumerate(record['records']) if r['submission_id'] == submission_id
                   and r['edition'] < edition and 'withdrawn_in' not in r]
        if dropped:
            written[record_id] = copy.deepcopy(record)
            for i in dropped:
                written[record_id]['records'][i]['withdrawn_in'] = edition
    return mapping, written


def comparable(envelope: dict | None) -> dict | None:
    """The envelope without the evidence and sources its provenance lists, which differ between runs that say the
    same thing."""
    if envelope is None:
        return None
    result = copy.deepcopy(envelope)
    for name in ('evidence_ids', 'source_ids'):
        result.get('provenance', {}).pop(name, None)
    return result


def joined_envelope(envelope: dict, other: dict) -> dict:
    """An envelope joined by an identical one: its provenance lists the evidence and sources of both."""
    result = copy.deepcopy(envelope)
    for name in ('evidence_ids', 'source_ids'):
        listed = [*envelope.get('provenance', {}).get(name, []), *other.get('provenance', {}).get(name, [])]
        if listed:
            result.setdefault('provenance', {})[name] = list(dict.fromkeys(listed))
    return result


def canonical_envelope(envelope: dict, studies: dict[str, str], evidence: dict[str, str],
                       sources: dict[str, str], claim_id: str) -> dict:
    """The envelope with the contribution's study keys, evidence and source IDs replaced by canonical IDs."""
    result = copy.deepcopy(envelope)

    def mapped(mapping: dict[str, str], value: Any, what: str) -> str:
        model.fail(value in mapping, f'{claim_id}: envelope names an unknown {what} {value}')
        return mapping[value]

    design = result.get('design')
    if isinstance(design, dict) and 'study_ids' in design:
        design['study_ids'] = [mapped(studies, key, 'study') for key in design['study_ids']]
    provenance = result.get('provenance') or {}
    if 'evidence_ids' in provenance:
        provenance['evidence_ids'] = [mapped(evidence, value, 'evidence record') for value in provenance['evidence_ids']]
    if 'source_ids' in provenance:
        provenance['source_ids'] = [mapped(sources, value, 'source') for value in provenance['source_ids']]
    for assessment in result.get('assessments') or []:
        if 'study_id' in assessment:
            assessment['study_id'] = mapped(studies, assessment['study_id'], 'study')
    return result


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


def _matches(entry: dict, outcome: dict) -> bool:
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
                    if stated and _matches(entry, outcome):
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


def named_studies(claim: dict) -> list[str] | None:
    """The study record IDs a canonical claim's envelope names, or None when it names none."""
    design = claim.get('envelope', {}).get('design')
    return design['study_ids'] if isinstance(design, dict) and 'study_ids' in design else None


def canonical_worth(claim: dict, studies: dict[str, dict]) -> Worth | None:
    """The worth of a canonical claim whose envelope names its studies, from every run's records of them."""
    ids = named_studies(claim)
    if ids is None:
        return None
    named = {i: studies[i] for i in ids if i in studies}
    records = {i: counted(record) for i, record in named.items()}
    return worth(ids, claim['envelope'].get('outcome'), records, owners(named))


def claim_worth_report(claim: dict, study: Callable[[str], dict]) -> dict | None:
    """The worth report of a canonical claim, reading each study record it names, or None when it names none."""
    ids = named_studies(claim)
    if ids is None:
        return None
    named = {i: study(i) for i in ids}
    return worth_report(canonical_worth(claim, named), {i: record['key'] for i, record in named.items()})


def revealed_sharing(claim: dict, sent: list[dict], mapping: dict[str, str], studies: dict[str, dict]) -> list[dict]:
    """The sharing entries a run sent between a claim's studies for the claim's outcome."""
    named = set(claim['envelope']['design']['study_ids'])
    outcome = claim['envelope'].get('outcome') if isinstance(claim['envelope'].get('outcome'), dict) else {}
    resolve = owners(studies)
    found = []
    for study in sent:
        if mapping.get(study['id']) not in named:
            continue
        for link in study.get('sharing', []):
            other = resolve.get(link['study_id'])
            if other in named and other != mapping[study['id']]:
                found.extend({'study_id': mapping[study['id']], 'other_study_id': other, 'sent_study_key': study['id'],
                              'sent_other_study_key': link['study_id'], 'entry': copy.deepcopy(entry)}
                             for entry in link['outcomes'] if _matches(entry, outcome))
    return found


def lowered_claims(claims: dict[str, dict], studies: dict[str, dict]) -> list[str]:
    """Active low-uncertainty claims whose envelope names studies now worth less than 1.8."""
    lowered = []
    for claim_id, claim in sorted(claims.items()):
        if claim['state'] != 'active' or claim['uncertainty'] != 'low':
            continue
        found = canonical_worth(claim, studies)
        if found is not None and not found.at_least(LOW_FLOOR):
            lowered.append(claim_id)
    return lowered


def check_low(claim: dict, records: dict[str, list[dict]], resolve: dict[str, str], independent: bool,
              lacking: str) -> None:
    """A low-uncertainty claim whose envelope names its studies needs a worth of at least 1.8; one whose studies are
    unstated cannot be low; any other keeps the rule of independent evidence."""
    if claim['uncertainty'] != 'low':
        return
    design = claim.get('envelope', {}).get('design')
    if design is None:
        model.fail(independent, f"{claim['id']}: {lacking}")
    elif 'state' in design:
        model.fail(False, f"{claim['id']}: low uncertainty needs its studies known, and design is {design['state']}")
    else:
        found = worth(design['study_ids'], claim['envelope'].get('outcome'), records, resolve)
        model.fail(found.at_least(LOW_FLOOR),
                   f"{claim['id']}: low uncertainty needs a worth of at least 1.8, and its studies are worth "
                   f"{float(found.approximate()):.2f}")
