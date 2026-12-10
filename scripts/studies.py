"""Study records and claim envelopes (schema 1.4) on their way into the canonical model.

A contribution names a study by a key it already has; the canonical model names it by a study record ID
(`T-…`). Claims point to that ID, so a study's assigned key can change later without rewriting any claim.
"""
from __future__ import annotations

import copy
from typing import Any

from scripts import model


def identifier_keys(study: dict) -> list[str]:
    """Every identifier of a study as a key, in the fixed registry order: registrations, then the main report's DOI,
    OpenAlex and PubMed IDs, then the other reports' in the order listed."""
    identifiers = study['identifiers']
    reports = identifiers['reports']
    main = [r for r in reports if r['main']]
    ordered = sorted(identifiers['registrations'])
    for report in main + [r for r in reports if not r['main']]:
        ordered.extend(report[name] for name in ('doi', 'openalex', 'pmid') if name in report)
    return list(dict.fromkeys(ordered))


def numbers(node: Any) -> list[dict]:
    """Every number object (one with a `decimal`) inside an envelope."""
    if isinstance(node, dict):
        found = [node] if 'decimal' in node else []
        return found + [n for value in node.values() for n in numbers(value)]
    if isinstance(node, list):
        return [n for value in node for n in numbers(value)]
    return []


def check_spans(claim: dict) -> None:
    """A span's text is in the statement at its position, counted in code points, and its digits are the decimal's."""
    statement = claim['statement']
    for number in numbers(claim['envelope']):
        span = number.get('span')
        if span is None:
            continue
        model.fail(span['end'] <= len(statement) and statement[span['start']:span['end']] == span['text'],
             f"{claim['id']}: span {span['start']}–{span['end']} does not hold {span['text']!r} in the statement")
        model.fail([c for c in span['text'] if c.isdigit()] == [c for c in number['decimal'] if c.isdigit()],
             f"{claim['id']}: span {span['text']!r} does not carry the digits of {number['decimal']}")


def check_studies(p: dict) -> None:
    """Each study is listed once, under one of its own identifiers, with at most one main report, sources that
    resolve, and shared counts no larger than either size."""
    sources = {s['id'] for s in p['sources']}
    owner: dict[str, str] = {}
    for study in p.get('studies', []):
        keys = identifier_keys(study)
        model.fail(study['id'] in keys, f"{study['id']}: a study's id must be one of its identifiers")
        reports = study['identifiers']['reports']
        model.fail(sum(1 for r in reports if r['main']) <= 1, f"{study['id']}: a study names one main report")
        for report in reports:
            model.fail(set(report.get('source_ids', [])) <= sources, f"{study['id']}: a report names an unknown source")
        for key in keys:
            model.fail(key not in owner, f"{study['id']}: shares identifier {key} with {owner.get(key)}; list a study once")
            owner[key] = study['id']
        for link in study.get('sharing', []):
            for entry in link['outcomes']:
                counts = [entry[k] for k in ('shared', 'size', 'other_size')]
                if all(isinstance(c, int) for c in counts):
                    model.fail(counts[0] <= min(counts[1:]),
                         f"{study['id']}: shared count {counts[0]} with {link['study_id']} exceeds a study's size")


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
                    sources: dict[str, dict]) -> None:
    """Every identifier resolves to one study record, and every canonical envelope's references resolve."""
    owner: dict[str, str] = {}
    for record in studies.values():
        for key in [record['key'], *record['aliases']]:
            model.fail(key not in owner, f"{record['id']}: identifier {key} also resolves to {owner.get(key)}")
            owner[key] = record['id']
    for claim in claims.values():
        if 'envelope' not in claim:
            continue
        envelope = claim['envelope']
        design = envelope.get('design')
        named = design.get('study_ids', []) if isinstance(design, dict) else []
        model.fail(set(named) <= set(studies), f"{claim['id']}: its envelope names an unknown study record")
        provenance = envelope.get('provenance', {})
        model.fail(set(provenance.get('evidence_ids', [])) <= set(claim['evidence_ids']),
                   f"{claim['id']}: envelope provenance names evidence the claim does not use")
        model.fail(set(provenance.get('source_ids', [])) <= set(sources),
                   f"{claim['id']}: envelope provenance names an unknown source")
        for assessment in envelope.get('assessments', []):
            if assessment['kind'] == 'study_bias':
                model.fail(assessment['study_id'] in named,
                           f"{claim['id']}: a study-bias assessment names a study outside design")


def canonical_record(record_id: str, study: dict, submission_id: str, edition: int) -> dict:
    """A new canonical study record holding one run's record as sent, keyed by its first identifier."""
    keys = identifier_keys(study)
    return {'id': record_id, 'key': keys[0], 'aliases': keys[1:],
            'records': [{'submission_id': submission_id, 'edition': edition, 'study': copy.deepcopy(study)}],
            'matches': []}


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
