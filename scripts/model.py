"""Small, deterministic integrity layer for Autonomio Resolvent.

This module checks structure and traceability, not whether an assertion is true.
Source text is never executed; no network calls or model-provider keys are used.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Set
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from scripts.answers import validate_answers, validate_space
from scripts.signal_contract import metadata_instant
from scripts.temporal import validate_temporal
from scripts import envelopes, studies

DATA_ROOTS = ('claims', 'evidence', 'sources', 'graph', 'questions', 'studies', 'input-artefacts', 'briefs', 'maintenance')
REVIEWED_RECORDS = (('connectors', 'graph', 'active'), ('questions', 'questions', 'open'))
CANONICAL_ROOTS = ('claims', 'evidence', 'sources', 'graph', 'questions', 'studies')
PREFIXES = {'claims': 'C', 'evidence': 'E', 'sources': 'S', 'graph': 'R', 'questions': 'Q', 'studies': 'T'}
MAX_FILE_BYTES = 10 * 1024 * 1024
RECORD_PREFIX = '|'.join((*PREFIXES.values(), 'RUN', 'BR', 'BC', 'M'))
ID = re.compile(rf'^(?:{RECORD_PREFIX})-[0-9a-f]{{32}}$')


class Invalid(ValueError):
    """A contribution or world model violates an executable rule."""


class StrictRules(yaml.composer.Composer, yaml.constructor.SafeConstructor, yaml.resolver.Resolver):
    """The YAML rules, applied in Python to the events of either parser below.

    Nodes are composed here rather than in libyaml, so the rules see every anchor and alias on both parsers.
    """

    def __init__(self) -> None:
        yaml.composer.Composer.__init__(self)
        yaml.constructor.SafeConstructor.__init__(self)
        yaml.resolver.Resolver.__init__(self)

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        # Reject YAML anchors and aliases to keep data finite and reviewable.
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or event.anchor is not None:
            raise yaml.composer.ComposerError(None, None, "YAML anchors and aliases are not supported",
                                              event.start_mark)
        return super().compose_node(parent, index)


def unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if not isinstance(key, str):
            raise Invalid("Mapping keys must be strings.")
        if key in result:
            raise Invalid(f"Duplicate mapping key: {key}")
        result[key] = value
    return result


def construct_mapping(loader: StrictRules, node: yaml.MappingNode) -> dict:
    return unique_pairs([(loader.construct_object(k), loader.construct_object(v)) for k, v in node.value])


StrictRules.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping)
# Preserve dates as text; the schemas validate explicit date/time strings.
StrictRules.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in values if tag != "tag:yaml.org,2002:timestamp"]
    for k, values in StrictRules.yaml_implicit_resolvers.items()
}


class PythonLoader(yaml.reader.Reader, yaml.scanner.Scanner, yaml.parser.Parser, StrictRules):
    """The strict rules on PyYAML's pure-Python parser."""

    def __init__(self, stream: str) -> None:
        yaml.reader.Reader.__init__(self, stream)
        yaml.scanner.Scanner.__init__(self)
        yaml.parser.Parser.__init__(self)
        StrictRules.__init__(self)


if yaml.__with_libyaml__:
    class LibyamlLoader(StrictRules, yaml.cyaml.CParser):
        """The same rules on libyaml, which scans and parses in C."""

        def __init__(self, stream: str) -> None:
            yaml.cyaml.CParser.__init__(self, stream)
            StrictRules.__init__(self)
else:
    LibyamlLoader = None

# libyaml where PyYAML was built with it, otherwise the pure-Python parser. Their known differences are in
# syntax the writer never emits: libyaml accepts a tab inside a plain scalar and rejects an escaped surrogate pair.
StrictLoader = LibyamlLoader or PythonLoader


def read_data(path: Path) -> dict:
    if path.is_symlink():
        raise Invalid(f"Symlinks are not accepted: {path}")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise Invalid(f"File exceeds the 10 MiB contribution limit: {path}")
    return parse_data(path.read_text(encoding="utf-8"), path)


def parse_data(raw: str, path: Path) -> dict:
    try:
        if path.suffix == ".json":
            value = json.loads(raw, object_pairs_hook=unique_pairs,
                               parse_constant=lambda x: (_ for _ in ()).throw(Invalid(f"Non-finite number: {x}")))
        else:
            value = yaml.load(raw, Loader=StrictLoader)
    except (json.JSONDecodeError, yaml.YAMLError, UnicodeError) as exc:
        raise Invalid(f"Cannot parse {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise Invalid(f"Expected an object in {path}")
    return value


def digest(value: Any, *, stream: bool = False) -> str:
    """Hash the canonical JSON representation of a record."""
    encoder = json.JSONEncoder(sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    parts = encoder.iterencode(value) if stream else (encoder.encode(value),)
    result = hashlib.sha256()
    for part in parts:
        result.update(part.encode())
    return result.hexdigest()


def safe_relative(path: str) -> bool:
    p = Path(path)
    return not p.is_absolute() and ".." not in p.parts and "\\" not in path and bool(p.parts)


def load_state(root: Path, unchanged: dict[str, dict] | None = None) -> dict[str, dict]:
    """Every data record under `root`, by path.

    A record in `unchanged` stands for files already parsed from the same bytes, including any multipart
    manifest and all its parts. Every path is still walked and checked.
    """
    from scripts.multipart import multipart_parts, part_owner, read_multipart

    def read_part(relative: str) -> bytes:
        with (root / relative).open("rb") as handle:
            return handle.read(MAX_FILE_BYTES + 1)

    unchanged = unchanged or {}
    files = []
    for name in DATA_ROOTS:
        folder = root / name
        if folder.is_symlink():
            raise Invalid(f"Data directories cannot be symlinks: {name}")
        if not folder.exists():
            continue
        for path in sorted(folder.rglob("*")):
            if path.is_symlink():
                raise Invalid(f"Symlink in data: {path.relative_to(root)}")
            if not path.is_file() or path.name in (".gitkeep", "README.md"):
                continue
            relative = path.relative_to(root).as_posix()
            if path.suffix not in (".yaml", ".json") and part_owner(relative) is None:
                raise Invalid(f"Unsupported data file: {relative}")
            files.append(relative)
    parts = multipart_parts(files)
    state: dict[str, dict] = {}
    for relative in files:
        if part_owner(relative) is not None:
            continue
        if relative in unchanged:
            state[relative] = unchanged[relative]
            parts.pop(relative, None)
            continue
        path = root / relative
        record = read_data(path)
        if relative in parts or (relative.startswith("input-artefacts/") and "multipart_version" in record):
            record = read_multipart(relative, record, parts.pop(relative, set()), read_part)
        state[relative] = record
    fail(not parts, f"Multipart parts without a run manifest: {', '.join(sorted(parts))}")
    return state


EDITION_FAMILIES = {'edition': ('submission', 'input-artefacts/editions/{}/{}.json'),
                    'edition_closure': ('closure', 'briefs/closed/editions/{}/{}.yaml')}


def family(path: str) -> str:
    if path.startswith('input-artefacts/editions/'):
        return 'edition'
    if path.startswith("input-artefacts/"):
        return "submission"
    if path.startswith('briefs/closed/editions/'):
        return 'edition_closure'
    if path.startswith("briefs/closed/"):
        return "closure"
    if path.startswith("briefs/open/done/"):
        return "brief"
    if path.startswith("briefs/ready/"):
        return "result"
    first = path.split("/")[0]
    if first in CANONICAL_ROOTS or first == "maintenance":
        return first
    raise Invalid(f"Unexpected data path: {path}")


EDITION_PROTOCOLS = ('1.4', '1.5', '1.6')


def keeps_editions(record: dict) -> bool:
    """Whether a contribution's protocol keeps editions, studies and claim envelopes: 1.4 and every later version."""
    return record.get('schema_version') in EDITION_PROTOCOLS


def edition_number(record: dict) -> int:
    """The edition a contribution or its closure is: the contribution's `edition.number`, or the closure's `edition`;
    1 when absent."""
    found = record.get('edition', 1)
    number = found.get('number', 1) if isinstance(found, dict) else found
    return int(number) if isinstance(number, float) and number.is_integer() else number


def edition_path(kind: str, record_id: str, number: int) -> str:
    """Where an edition of a contribution, or that edition's closure, is kept."""
    return EDITION_FAMILIES[kind][1].format(record_id, number)


class SentCopy(dict):
    """A planned edition copy: the record admitted, written as the exact bytes of the file `source` and of its
    multipart parts. `planned` holds the SHA-256 of each of those files as they were before planning, when known."""

    def __init__(self, record: dict, source: str):
        super().__init__(record)
        self.source = source
        self.planned: dict[str, bytes] | None = None


COPY = re.compile(r'input-artefacts/editions/(RUN-[0-9a-f]{32})/([1-9][0-9]*)\.json')


def exact_copy(files: dict[str, bytes], copy: str, sent: str) -> bool:
    """Whether the file digests in `files` show the edition copy `copy` and its parts as the exact bytes of the
    contribution `sent` and its parts."""
    from scripts.multipart import multipart_parts, part_path
    parts = multipart_parts(files)
    count = len(parts.get(copy, ()))
    return (sent in files and files.get(copy) == files[sent] and count == len(parts.get(sent, ())) and
            all(files.get(part_path(copy, i)) == files.get(part_path(sent, i)) for i in range(1, count + 1)))


CLOSURES = ('closure', 'edition_closure')


def admission_closures(idx: dict) -> Iterator[dict]:
    """Each admission once, including earlier editions of the same run."""
    yield from (c for c in idx.get('closure', {}).values() if 'edition' not in c)
    yield from idx.get('edition_closure', {}).values()


def provenance_items(provenance: dict) -> Iterator[tuple[str, dict]]:
    """Read each closure once, at its permanent path."""
    for path, record in provenance.items():
        if family(path) != 'closure' or 'edition' not in record:
            yield path, record


def admitted_input_path(receipt: dict) -> str:
    """Locate the exact input the closure admitted."""
    run = receipt['submission_id']
    if 'edition' in receipt:
        return edition_path('edition', run, receipt['edition'])
    return f'input-artefacts/{run}.json'


def by_id(state: dict[str, dict]) -> dict[str, dict]:
    """Every record by its ID, leaving out the kept copies of editions and their closures, which share the IDs of the
    contribution and its closure."""
    return {record['id']: record for path, record in state.items() if family(path) not in EDITION_FAMILIES}


def receipt_ref(record: dict) -> str:
    """How operations recorded in a receipt are named: a closure of a schema 1.4 or later contribution by its ID
    and edition, as BC-x/2, so each edition's operations stay distinct; any other receipt by its ID."""
    if record.get('id', '').startswith('BC-') and 'edition' in record:
        return f"{record['id']}/{record['edition']}"
    return record['id']


def indexes(state: dict[str, dict]) -> dict[str, dict[str, dict]]:
    """Every record by family and ID; editions and their closures by ID and edition number, as `ID/N`."""
    result: dict[str, dict[str, dict]] = {}
    for path, record in state.items():
        kind = family(path)
        key = record.get("id", "")
        if kind in EDITION_FAMILIES:
            key = f"{key}/{edition_number(record)}"
        by_kind = result.setdefault(kind, {})
        if key in by_kind:
            raise Invalid(f"Duplicate {kind} ID: {key}")
        by_kind[key] = record
    return result


def fail(condition: bool, message: str) -> None:
    if not condition:
        raise Invalid(message)


def check_temporal(claim: dict) -> None:
    if 'valid_time' in claim:
        try:
            validate_temporal(claim['valid_time'], claim['evidence_ids'])
        except ValueError as exc:
            raise Invalid(f"{claim['id']}: {exc}") from exc


def check_answers(claim: dict, questions: dict[str, dict]) -> None:
    try:
        validate_answers(claim, questions)
    except ValueError as exc:
        raise Invalid(f"{claim['id']}: {exc}") from exc


def check_space(question: dict) -> None:
    if 'space' in question:
        try:
            validate_space(question['space'])
        except ValueError as exc:
            raise Invalid(f"{question['id']}: {exc}") from exc


def check_ancestry(source: dict, known_source_ids: Set[str]) -> None:
    if 'ancestry' not in source:
        return
    ancestry = source['ancestry']
    parents = ancestry['parent_source_ids']
    fail(set(parents) <= known_source_ids, f"{source['id']}: unresolved ancestry source")
    fail(source['id'] not in parents, f"{source['id']}: self source ancestry")
    fail(ancestry['status'] != 'original' or not parents,
         f"{source['id']}: declared original source cannot also declare reused parents")
    fail(ancestry['status'] != 'derived' or bool(parents),
         f"{source['id']}: derived source needs declared parents; use unknown when not established")


def no_duplicates(values: list[Any], name: str) -> None:
    fail(len(values) == len(set(values)), f"Duplicate entries in {name}")


def acyclic(edges: list[tuple[str, str]], description: str) -> None:
    graph: dict[str, list[str]] = {}
    for a, b in edges:
        graph.setdefault(a, []).append(b)
    visiting: set[str] = set()
    visited: set[str] = set()
    # Iterative traversal avoids recursion depth failures in large models.
    for start in graph:
        stack = [(start, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                visiting.remove(node)
                visited.add(node)
                continue
            if node in visited:
                continue
            fail(node not in visiting, f"Circular {description} at {node}")
            visiting.add(node)
            stack.append((node, True))
            stack.extend((target, False) for target in graph.get(node, []))


def validate_submission(p: dict, existing: dict[str, dict], existing_sources: dict | None = None) -> None:
    local: dict[str, set[str]] = {}
    for group in ("sources", "evidence", "claims", "connectors", "questions"):
        ids = [x["id"] for x in p[group]]
        no_duplicates(ids, f"{p['id']}.{group}")
        local[group] = set(ids)
    sources = {s["id"]: s for s in p["sources"]}
    known_sources = set(sources) | set(existing_sources or {})
    for source in sources.values():
        check_ancestry(source, known_sources)
    acyclic([(source['id'], parent) for source in sources.values()
             for parent in source.get('ancestry', {}).get('parent_source_ids', [])
             if parent in sources], 'source ancestry')
    evidence = {e["id"]: e for e in p["evidence"]}
    known_claims = local["claims"] | set(existing)
    for e in p["evidence"]:
        fail(set(e["source_ids"]) <= local["sources"], f"{e['id']}: unresolved source")
        fail(set(e["premise_claim_ids"]) <= known_claims, f"{e['id']}: unresolved premise claim")
        if e["independent"]:
            fail(e["kind"] == "external", f"{e['id']}: only external evidence can be independent")
            for sid in e["source_ids"]:
                s = sources[sid]
                fail(s["kind"] in ("publication", "web") and s["access"] == "inspected" and bool(s["uri"]),
                     f"{e['id']}: independent evidence needs an inspected, addressable external source")
    studies.check_studies(p)
    local_studies = {s['id']: [s] for s in p.get('studies', [])}
    for c in p["claims"]:
        check_temporal(c)
        no_duplicates(c["evidence_ids"], c["id"] + ".evidence_ids")
        fail(set(c["evidence_ids"]) <= local["evidence"], f"{c['id']}: unresolved evidence")
        envelopes.check(c, local_studies.keys(), sources.keys(), forms=envelopes.writes_forms(p))
        studies.check_low_basis(c, any(evidence[e]['independent'] for e in c['evidence_ids']),
                                'low uncertainty requires independent inspected evidence in the contribution')
    for r in p["connectors"]:
        fail(r["from"] in known_claims and r["to"] in known_claims, f"{r['id']}: unknown connector endpoint")
        fail(r["from"] != r["to"], f"{r['id']}: self-connector")
        fail(set(r["evidence_ids"]) <= local["evidence"], f"{r['id']}: unresolved connector evidence")
    for q in p["questions"]:
        fail(set(q["claim_ids"]) <= known_claims, f"{q['id']}: unknown question claim")
    if not p["claims"]:
        fail(bool(p["handoff"]["no_claims_reason"]), "A zero-claim contribution needs an explicit reason")
    route = p["input_method"]
    meta = p["method_metadata"]
    if route == "research":
        fail(p["brief"] is not None, "Research requires a brief")
        fail(p["origin"]["mode"] == "live" and p["brief"]["created_before_research"] is True,
             "Retrospective capture uses conversation/source_material, not a fabricated prospective brief")
        expected = [x["id"] for x in p["brief"]["acceptance_criteria"]]
        actual = [x["criterion_id"] for x in p["result"]["acceptance_outcomes"]]
        no_duplicates(expected, "acceptance criteria")
        no_duplicates(actual, "acceptance outcomes")
        fail(set(expected) == set(actual), "Every acceptance criterion needs an explicit outcome")
    if route == "conversation":
        fail(p["origin"]["mode"] == "retrospective", "Conversation capture must be retrospective")
        fail(p["origin"]["coverage"] in ("complete", "partial"), "Record visible chat coverage")
        fail(meta.get("new_research_performed") is False, "Chat capture must explicitly prohibit new research")
        fail(p["brief"] is None, "Do not fabricate a pre-research brief for chat capture")
        if p["origin"]["coverage"] == "partial":
            fail(bool(p["origin"]["limitations"]), "Partial chat capture requires an explicit limitation")
    if route == "simulation":
        for key in ("spec_id", "spec_version", "run_id", "parameters"):
            fail(key in meta and meta[key] is not None, f"Simulation requires {key}")
        fail(isinstance(meta["parameters"], dict), "Simulation parameters must be an object")
    if route == "interview":
        fail(bool(meta.get("participants")) and bool(meta.get("interview_date")), "Interview needs participants and date")
    if route == "intra_model":
        fail(bool(meta.get("source_claim_ids")) and bool(meta.get("source_commit")), "Intra-model input requires source claims and commit")
        fail(set(meta["source_claim_ids"]) <= set(existing), "Intra-model source claims must already exist")
    if route == "liminal_research":
        fail(bool(meta.get("topic")) and bool(meta.get("perspective")) and bool(meta.get("stage_outputs")), "Liminal input requires topic, perspective, and stage outputs")
        fail(meta.get("external_search_performed") is False and meta.get("world_model_read_during_generation") is False,
             "Liminal generation forbids external search and world-model reads")
        fail(all(c["class"] == "assumption" and c["uncertainty"] == "high" for c in p["claims"]),
             "Liminal claims are capped at assumption/high uncertainty")


CHECKED_VALIDATORS: dict[str, Draft202012Validator] = {}


def checked_validator(schema: dict) -> Draft202012Validator:
    """A validator for a schema checked against the metaschema once per distinct content: a schema whose content
    changes is checked again."""
    key = digest(schema)
    if key not in CHECKED_VALIDATORS:
        Draft202012Validator.check_schema(schema)
        CHECKED_VALIDATORS[key] = Draft202012Validator(schema, format_checker=FormatChecker())
    return CHECKED_VALIDATORS[key]


def validate_state(state: dict[str, dict], policy_root: Path, require_closure: bool = False) -> dict[str, int]:
    schemas: dict[str, Draft202012Validator] = {}
    for path, record in state.items():
        kind = family(path)
        if kind in ("brief", "result"):
            fail(set(record) == {"id", "submission_id", kind}, f"Invalid {kind} archive: {path}")
        else:
            named = EDITION_FAMILIES.get(kind, (kind,))[0]
            if named not in schemas:
                schemas[named] = checked_validator(read_data(policy_root / 'docs/schemas' / f"{named}.schema.json"))
            errors = sorted(schemas[named].iter_errors(record), key=lambda e: str(list(e.path)))
            if errors:
                err = errors[0]
                raise Invalid(f"{path} {list(err.path)}: {err.message}")
        if kind in EDITION_FAMILIES:
            expected = edition_path(kind, record['id'], edition_number(record))
            fail(path == expected, f"Unexpected record location: {path}; expected {expected}")
            continue
        fail(record.get("id") == Path(path).stem, f"ID does not match filename: {path}")
        # Exactly one record per file, at a fixed location.
        expected = {
            "submission": f"input-artefacts/{record['id']}.json",
            "closure": f"briefs/closed/{record['id']}.yaml",
            "brief": f"briefs/open/done/{record['id']}.yaml",
            "result": f"briefs/ready/{record['id']}.yaml",
        }.get(kind, f"{kind}/{record['id']}.yaml")
        fail(path == expected, f"Unexpected record location: {path}; expected {expected}")
    idx = indexes(state)
    claims, evidence, sources, graph = [idx.get(n, {}) for n in ("claims", "evidence", "sources", "graph")]
    submissions = idx.get("submission", {})
    recorded_submissions = list(submissions.values())
    recorded_submissions.extend(e for e in idx.get('edition', {}).values()
                                if e['id'] in submissions and digest(e) != digest(submissions[e['id']]))
    for p in recorded_submissions:
        validate_submission(p, claims, sources)
        parent = p["parent_run_id"]
        fail(parent is None or parent in submissions, f"{p['id']}: unknown parent contribution")
        fail(parent != p["id"], "A contribution cannot be its own parent")
    acyclic([(p['id'], p['parent_run_id']) for p in submissions.values() if p['parent_run_id']], 'contribution lineage')
    premise_edges = []
    for source in sources.values():
        check_ancestry(source, sources.keys())
    acyclic([(source['id'], parent) for source in sources.values()
             for parent in source.get('ancestry', {}).get('parent_source_ids', [])], 'source ancestry')
    closures = idx.get("closure", {})
    check_editions(idx, submissions, closures)
    admitted = {c['submission_id']: c['edition'] for c in idx.get('closure', {}).values() if 'edition' in c}
    studies.check_canonical(claims, idx.get('studies', {}), sources, admitted,
                            lambda run, number: edition_input(idx, submissions, run, number))
    for c in claims.values():
        check_temporal(c)
        check_answers(c, idx.get("questions", {}))
        fail(set(c["evidence_ids"]) <= evidence.keys(), f"{c['id']}: unresolved canonical evidence")
        no_duplicates(c["evidence_ids"], c["id"] + ".evidence_ids")
        for entry in c.get('history', []):
            fail(set(entry['evidence_ids']) <= evidence.keys(),
                 f"{c['id']}: its history of edition {entry['edition']} names unresolved evidence")
            snapshot = {**entry, 'id': f"{c['id']} as of edition {entry['edition']} of {entry['submission_id']}"}
            check_temporal(snapshot)
            check_answers(snapshot, idx.get('questions', {}))
        for run_id, number in [*([(c['edition']['submission_id'], c['edition']['number'])] if 'edition' in c else []),
                               *((entry['submission_id'], entry['edition']) for entry in c.get('history', []))]:
            fail(number <= admitted_edition(idx.get('closure', {}), run_id),
                 f"{c['id']}: names edition {number} of {run_id}, which it has not reached")
        for eid in c["evidence_ids"]:
            fail(c["id"] in evidence[eid]["claim_ids"], f"Missing evidence backlink {eid} -> {c['id']}")
            premise_edges.extend((c["id"], premise) for premise in evidence[eid]["premise_claim_ids"])
        if c['state'] != 'withdrawn':
            studies.check_low_basis(c, any(evidence[e]['independent'] for e in c['evidence_ids']),
                                    'low uncertainty lacks independent evidence')
    for e in evidence.values():
        fail(set(e["source_ids"]) <= sources.keys(), f"{e['id']}: unresolved source")
        fail(set(e["premise_claim_ids"]) <= claims.keys(), f"{e['id']}: unresolved derivation premise")
        fail(set(e["claim_ids"]) <= claims.keys(), f"{e['id']}: unresolved claim backlink")
        for cid in e["claim_ids"]:
            fail(e["id"] in claims[cid]["evidence_ids"], f"Missing claim backlink {cid} -> {e['id']}")
        if e["independent"]:
            fail(e["kind"] == "external", f"{e['id']}: non-external evidence cannot be independent")
            fail(all(sources[s]["kind"] in ("publication", "web") and sources[s]["access"] == "inspected" and sources[s]["uri"] for s in e["source_ids"]), f"{e['id']}: independent evidence has an unverified source")
    acyclic(premise_edges, "evidential self-validation")
    for r in graph.values():
        fail(r["from"] in claims and r["to"] in claims, f"{r['id']}: unresolved endpoint")
        fail(r["from"] != r["to"], f"{r['id']}: self-connector")
        fail(set(r["evidence_ids"]) <= evidence.keys(), f"{r['id']}: unresolved evidence")
    acyclic([(r["from"], r["to"]) for r in graph.values() if r["type"] == "dependency" and r["state"] == "active"], "dependency")
    for q in idx.get("questions", {}).values():
        check_space(q)
        fail(set(q["claim_ids"]) <= claims.keys(), f"{q['id']}: unresolved question claim")
    check_replacements(idx.get('claims', {}))
    closed = set()
    for c in closures.values():
        sid = c["submission_id"]
        fail(sid in submissions, f"{c['id']}: missing submission")
        p = submissions[sid]
        fail(c["id"] == sid.replace("RUN-", "BC-"), "Closure ID must match run")
        fail(c["input_method"] == p["input_method"], "Closure route differs from submission")
        awaiting = (keeps_editions(p) and edition_number(c) == edition_number(p) - 1
                    and p['edition']['replaces_sha256'] == c['submission_sha256'])
        if awaiting:
            p = idx['edition'][f'{sid}/{edition_number(c)}']
        fail(c["submission_sha256"] == digest(p), f"{sid}: contribution changed after admission; closure is stale")
        check_closure(c, p, claims, state)
        if p["input_method"] == "research":
            bid = sid.replace("RUN-", "BR-")
            for kind, payload in (("brief", p["brief"]), ("result", p["result"])):
                archive = idx.get(kind, {}).get(bid)
                fail(archive is not None and archive["submission_id"] == sid and archive[kind] == payload,
                     f"{sid}: missing or inconsistent {kind} artifact")
        if not awaiting:
            closed.add(sid)
    for record in idx.get('edition_closure', {}).values():
        if record != closures.get(record['id']):
            check_closure(record, idx['edition'][f"{record['submission_id']}/{record['edition']}"], claims, state)
    from scripts.editions import history_links
    receipts = idx.get('edition_closure', {})
    expected_links: set[tuple] = set()
    initial_grades = {}
    for record in receipts.values():
        for item in record.get('worth_reassessments', []):
            if item['operation_id'] is None:
                cid = item['claim_id']
                fail(cid not in initial_grades, f"{cid}: two admissions set its initial grade")
                initial_grades[cid] = studies.admission_uncertainty(item)
        run, number = record['submission_id'], record['edition']
        sent = idx['edition'][f"{run}/{number}"]
        previous = None if number == 1 else (idx['edition'][f"{run}/{number - 1}"], receipts[f"{record['id']}/{number - 1}"])
        check_edition_closure(record, sent, previous)
        if previous:
            withdrawn = {r['claim_id'] for r in record.get('releases', []) if r['withdrawn']}
            for cid, links in history_links(previous, sent, record['claim_dispositions'], withdrawn).items():
                expected_links.update((cid, run, number, *link) for link in links)
    held = {key: {d['claim_id'] for d in record['claim_dispositions']} |
                 {r['claim_id'] for r in record.get('releases', [])} for key, record in receipts.items()}
    for cid, claim in claims.items():
        fail(claim.get('admission_uncertainty') == initial_grades.get(cid),
             f"{cid}: initial uncertainty differs from its admission")
        versions = [(h['submission_id'], h['edition']) for h in claim.get('history', [])]
        if 'edition' in claim:
            versions.append((claim['edition']['submission_id'], claim['edition']['number']))
        for run, number in versions:
            fail(cid in held.get(f"{run.replace('RUN-', 'BC-')}/{number}", ()),
                 f"{cid}: names edition {number} of {run}, whose closure neither admits nor releases it")
        for entry in claim.get('history', []):
            if 'moved_in' in entry:
                move = entry['moved_in']
                direction = 'moved_to' if 'moved_to' in entry else 'moved_from'
                link = (cid, move['submission_id'], move['number'], direction, entry[direction], entry['statement_changed'])
                fail(link in expected_links, f"{cid}: history records a transfer that the editions do not show")
                expected_links.remove(link)
    if expected_links:
        raise Invalid(f"{min(expected_links)[0]}: history is missing a transfer of support")
    for p in recorded_submissions:
        if "report_passage_target" in p:
            parent = p['parent_run_id'].replace('RUN-', 'BC-')
            fail(parent in closures, f"{p['id']}: report passage target requires a closed parent submission")
            parent_digests = {closures[parent]['submission_sha256']} | {
                r['submission_sha256'] for r in idx.get('edition_closure', {}).values() if r['id'] == parent}
            fail(p['report_passage_target']['submission_sha256'] in parent_digests,
                 f"{p['id']}: report passage target digest differs from every admitted edition of the parent")
    if require_closure:
        fail(set(submissions) <= closed, "Awaiting admission agent: contributions need a materialized closure before merge: " + ", ".join(sorted(set(submissions)-closed)))
    for m in idx.get("maintenance", {}).values():
        if 'trigger' in m:
            from scripts.signal_contract import metadata_instant, signal_id, validate_signal
            try:
                validate_signal(m['trigger']['signal'], policy_root)
                metadata_instant(m['created_at'])
                fail(m['trigger']['signal_id'] == signal_id(m['trigger']['signal']),
                     'Maintenance change-signal fingerprint is inconsistent')
            except ValueError as error:
                raise Invalid(str(error)) from error
        fail(set(m["claim_ids"]) <= claims.keys(), f"{m['id']}: unresolved maintenance claim")
        fail(all(any(subject in idx.get(kind, {}) for kind in CANONICAL_ROOTS)
                 for subject in m.get('subject_ids', [])),
             'Unknown maintenance subject')
        if 'reviewed_editions' in m:
            fail(m['status'] == 'completed' and set(m['reviewed_editions']) <= receipts.keys(),
                 f"{m['id']}: only completed maintenance can review admitted editions")
        fail(set(m["reviewed_claim_ids"]) <= set(m["claim_ids"]), f"{m['id']}: reviewed claims outside workset")
        fail(all(safe_relative(p) and p in state and p.split('/')[0] in CANONICAL_ROOTS for p in m["touched_files"]), "Invalid maintenance touched file")
        if m["status"] == "completed":
            # The next recent window starts after this one, so a completed recent pass covers all of it.
            fail("window" not in m or set(m["reviewed_claim_ids"]) == set(m["claim_ids"]),
                 f"{m['id']}: a completed recent pass reviews every claim in its workset; leave it pending until it does")
            fail(set(m["reviewed_claim_ids"]) == set(m["claim_ids"]) or bool(m["deferred"]), "Incomplete maintenance coverage needs explicit deferrals")
            fail(any(m.get(key) for key in ('touched_files', 'model_operations', 'pending_operations', 'no_change_reason')),
                 "No-change maintenance requires an explanation")
            fail(any(m.get(key) for key in ('findings', 'pending_operations', 'no_change_reason')),
                 "Maintenance needs findings or no-change reason")
        elif require_closure:
            raise Invalid(f"Awaiting maintenance agent: {m['id']} is pending")
    from scripts.model_operations import validate_operations
    validate_operations(state, policy_root)
    historical_coverage = set()
    for record in admission_closures(idx):
        historical_coverage.update(record["touched_files"])
    for record in idx.get("maintenance", {}).values():
        if record["status"] == "completed":
            historical_coverage.update(record["touched_files"])
    canonical_paths = {p for p in state if family(p) in (*CANONICAL_ROOTS, "brief", "result")}
    fail(canonical_paths <= historical_coverage, "Canonical records lack an admission/maintenance provenance record: " + ", ".join(sorted(canonical_paths-historical_coverage)))
    return {name: len(records) for name, records in idx.items()}


def check_closure(c: dict, p: dict, claims: dict[str, dict], state: dict[str, dict]) -> None:
    """A closure accounts for every candidate of the contribution `p` it closed, its connection review, counts,
    releases, worth reassessments and touched files."""
    sid = c['submission_id']
    if 'admission_decisions' in c:
        fail(digest(c['admission_decisions']) == c.get('model_decisions_sha256'),
             f"{sid}: the admission decisions do not match their digest")
    candidate_ids = [d['candidate_id'] for d in c['claim_dispositions']]
    no_duplicates(candidate_ids, 'closure dispositions')
    fail(set(candidate_ids) == {x['id'] for x in p['claims']}, f"{sid}: every candidate needs a disposition")
    for d in c['claim_dispositions']:
        admitted = d['disposition'] in ('created', 'merged', 'updated')
        fail((d['claim_id'] in claims) if admitted else d['claim_id'] is None, f"{sid}: invalid disposition target")
    admitted_ids = {d['candidate_id'] for d in c['claim_dispositions'] if d['claim_id'] is not None}
    reviewed_ids = [r['candidate_id'] for r in c['connection_review']]
    no_duplicates(reviewed_ids, 'connection review')
    fail(set(reviewed_ids) == admitted_ids, f"{sid}: every admitted candidate needs a bounded connection assessment")
    for assessment in c['connection_review']:
        fail(set(assessment['considered_claim_ids']) <= claims.keys(), 'Connection assessment references unknown claims')
        if assessment['outcome'] == 'deferred':
            fail(bool(c['follow_up_gaps']), 'Deferred connection work must be recorded for maintenance')
    expected_counts = {f"{n}_claims": sum(d['disposition'] == n for d in c['claim_dispositions']) for n in ('created', 'merged', 'rejected', 'deferred')}
    expected_counts['created_connectors'] = len(c['created']['graph'])
    if c['schema_version'] == '1.3':
        for cid in c.get('answer_rechecks', []):
            fail(f"claims/{cid}.yaml" in c['updated']['claims'] and
                 any(h.get('answers') for h in claims.get(cid, {}).get('history', [])),
                 f"{sid}: an answer recheck must name an updated claim with earlier answers")
        releases = c.get('releases', [])
        expected_counts.update(updated_claims=sum(d['disposition'] == 'updated' for d in c['claim_dispositions']),
                               withdrawn_claims=sum(r['withdrawn'] for r in releases),
                               released_claims=sum(not r['withdrawn'] for r in releases))
        no_duplicates([r['claim_id'] for r in releases], f"{sid}.releases")
        for release in releases:
            claim = claims.get(release['claim_id'])
            if claim is None or (release['withdrawn'] and claim['state'] != 'withdrawn'):
                raise Invalid(f'{sid}: a claim the closure withdraws is not withdrawn')
            fail(release['replaced_by'] == (claim.get('replaced_by') if release['withdrawn'] else None),
                 f"{sid}: a release names a replacement its claim does not")
            fail(release['replaced_by'] is None or release['reason'] not in ('missing', 'not_admitted'),
                 f"{sid}: a claim released as {release['reason'].replace('_', ' ')} has no replacement")
            fail(set(release['dependents']) <= claims.keys(), f"{sid}: a release names an unknown dependent claim")
    no_duplicates([r['claim_id'] for r in c.get('worth_reassessments', [])], f"{sid}.worth_reassessments")
    proposed = {x['id']: x['uncertainty'] for x in p['claims']}
    created = {d['claim_id']: proposed[d['candidate_id']] for d in c['claim_dispositions'] if d['disposition'] == 'created'}
    for item in c.get('worth_reassessments', []):
        fail((item['submission_id'], item['edition']) == (sid, edition_number(c)),
             f"{sid}: a worth reassessment names another run or edition than its closure")
        fail(not item['worth']['at_least_1_8'], f"{sid}: a worth reassessment of {item['claim_id']} is not below 1.8")
        listed = {study['id'] for study in item['worth']['studies']}
        fail(all(set(pair['study_ids']) <= listed for pair in item['worth']['pairs'])
             and all({s['study_id'], s['other_study_id']} <= listed for s in item['sharing']),
             f"{sid}: a worth reassessment of {item['claim_id']} pairs studies it does not list")
        if item['operation_id'] is None:
            fail(created.get(item['claim_id']) == 'low' and f"claims/{item['claim_id']}.yaml" in c['created']['claims'],
                 f"{sid}: only a new claim proposed at low can start at medium without a reassessment operation")
            continue
        fail(any(op['id'] == item['operation_id'] and op['kind'] == 'reassessment' and item['claim_id'] in op['subject_ids']
                 for op in c.get('model_operations', [])),
             f"{sid}: the worth reassessment of {item['claim_id']} names no reassessment of it in the closure")
    fail(c['counts'] == expected_counts, f"{sid}: closure counts disagree with dispositions")
    touched = []
    for mode in ('created', 'updated'):
        for group, paths in c[mode].items():
            for path in paths:
                fail(safe_relative(path) and path in state and path.startswith(group + '/'), f"{sid}: invalid {mode} path {path}")
            touched.extend(paths)
    fail(set(touched) == set(c['touched_files']), f"{sid}: closure touched-files mismatch")


def linkage_ids(operations: list[dict]) -> set[str]:
    """Identify relationships explicitly reviewed by a batch of operations."""
    ids = set()
    for op in operations:
        if op.get('kind') == 'linkage':
            record = op.get('record')
            if not isinstance(record, dict) or not isinstance(record.get('id'), str):
                raise Invalid('Linkage needs a relationship ID')
            ids.add(record['id'])
    return ids


def check_edition_closure(record: dict, sent: dict, previous: tuple[dict, dict] | None) -> None:
    """An edition's closure creates claims under the run's own IDs; updates in place only a claim its candidate held in
    the previous edition, sent again with the same statement, class and uncertainty; and releases exactly the claims
    the previous edition held that this one holds no longer. The first admitted successor explains the release
    and supplies the replacement when the original claim is withdrawn."""
    from scripts.editions import canonical_id, change_reason, release_candidates

    run, number = record['submission_id'], record['edition']
    earlier: dict[str, str] = {}
    sent_before: dict[str, dict] = {}
    if previous is not None:
        earlier = {d['candidate_id']: d['claim_id'] for d in previous[1]['claim_dispositions'] if d['claim_id']}
        sent_before = {c['id']: c for c in previous[0]['claims']}
    if 'retired_by_omission' in record:
        omitted: dict[str, str] = {}
        for group, folder, _ in REVIEWED_RECORDS:
            earlier_ids = {c['id'] for c in previous[0][group]} if previous else set()
            missing = earlier_ids - {c['id'] for c in sent[group]}
            updated = set(record['updated'][folder])
            for local in missing:
                rid = canonical_id(run, folder, local)
                if f'{folder}/{rid}.yaml' in updated:
                    omitted[rid] = folder
        for rid in linkage_ids(record['model_operations']):
            omitted.pop(rid, None)
        for rid, saved in record['retired_by_omission'].items():
            fail(rid in omitted, f'{run}: {rid} was not retired by omission in edition {number}')
            allowed = ('active',) if omitted[rid] == 'graph' else ('open', 'resolved')
            fail(saved['state'] in allowed, f'{run}: {rid} has an invalid state before omission')
    now = {c['id']: c for c in sent['claims']}
    for d in record['claim_dispositions']:
        if d['disposition'] == 'created':
            local = d['candidate_id']
            fail(d['claim_id'] in (canonical_id(run, 'claims', local), canonical_id(run, 'claims', f"{local}@{number}")),
                 f"{run}: edition {number} creates {d['claim_id']} for candidate {local}, which is not the run's ID for it")
        if d['disposition'] != 'updated':
            continue
        before, after = sent_before.get(d['candidate_id']), now[d['candidate_id']]
        fail(earlier.get(d['candidate_id']) == d['claim_id'] and before is not None
             and change_reason(before, after) is None,
             f"{run}: edition {number} updates {d['claim_id']}, which candidate {d['candidate_id']} did not hold "
             'in the previous edition with the same statement, class and uncertainty')
    destinations = {d['candidate_id']: d['claim_id'] for d in record['claim_dispositions']}
    targets = {local: destinations[local] for local in now}
    chosen = release_candidates(earlier, targets)
    held = set(targets.values())
    releases = {r['claim_id']: r for r in record.get('releases', [])}
    fail(set(releases) == set(earlier.values()) - held,
         f"{run}: edition {number} releases other claims than those the previous edition held and this one does not")
    for target, release in releases.items():
        resent = target in chosen
        fail((release['reason'] == 'missing') != resent,
             f"{run}: edition {number} releases {target} as {release['reason'].replace('_', ' ')}, but "
             + ('a candidate that held it is sent again' if resent else 'no candidate that held it is sent again'))
        if not resent:
            continue
        local = chosen[target]
        successor = targets[local]
        reason = change_reason(sent_before[local], now[local]) if successor else 'not_admitted'
        expected = {reason} if reason else {'envelope_differs', 'scope_differs'}
        fail(release['reason'] in expected,
             f"{run}: edition {number} releases {target} as {release['reason'].replace('_', ' ')}; candidate "
             f"{local} gives {' or '.join(sorted(r.replace('_', ' ') for r in expected))}")
        if release['withdrawn']:
            fail(release['replaced_by'] == successor,
                 f"{run}: edition {number} withdraws {target} naming {release['replaced_by']} as its replacement; "
                 f"candidate {local} became {successor}")


def admitted_edition(closures: dict[str, dict], run: str) -> int:
    """The last edition of the contribution `run` that has a closure; 0 when none has."""
    closure = closures.get(run.replace('RUN-', 'BC-'))
    return edition_number(closure) if closure else 0


def edition_input(idx: dict[str, dict[str, dict]], submissions: dict[str, dict], run: str, number: int) -> dict | None:
    """Edition `number` of the contribution `run` as sent: a kept edition of a schema 1.4 or later contribution, or
    the contribution itself as its only edition; None when the run has not reached that edition."""
    p = submissions.get(run)
    if p is None or number > edition_number(p):
        return None
    if keeps_editions(p):
        return idx.get('edition', {}).get(f"{run}/{number}")
    return p if number == 1 else None


def check_replacements(claims: dict[str, dict]) -> None:
    """A withdrawn claim's `replaced_by` names a claim whose `replaces` lists it, each claim a `replaces` lists names it
    in `replaced_by`, and only a withdrawn claim is replaced."""
    for claim in claims.values():
        if 'replaced_by' in claim:
            other = claims.get(claim['replaced_by'])
            fail(claim['state'] == 'withdrawn', f"{claim['id']}: only a withdrawn claim is replaced")
            fail(other is not None and claim['id'] in other.get('replaces', []),
                 f"{claim['id']}: the claim replacing it does not name it in replaces")
        for replaced in claim.get('replaces', []):
            other = claims.get(replaced)
            if other is None or other['state'] != 'withdrawn':
                raise Invalid(f"{claim['id']}: replaces {replaced}, which is not a withdrawn claim")
            fail(other.get('replaced_by') == claim['id'], f"{claim['id']}: replaces {replaced}, which names another replacement")


def check_editions(idx: dict[str, dict[str, dict]], submissions: dict[str, dict], closures: dict[str, dict]) -> None:
    """A schema 1.4 or later contribution keeps every edition, the first included, under
    input-artefacts/editions/RUN-x/, each replacing the one before by its digest, the last equal to the contribution;
    admission writes the copy of the edition it admits, so only an edition not yet admitted may lack one. Each
    admitted edition keeps its own closure under briefs/closed/editions/BC-x/, the last equal to the contribution's
    closure."""
    from scripts.editions import canonical_id

    editions, kept = idx.get('edition', {}), idx.get('edition_closure', {})
    for receipt in kept.values():
        fail(receipt['id'] == receipt['submission_id'].replace('RUN-', 'BC-'),
             f"{receipt['id']}: archived closure names another run or route")
    runs = {key.rsplit('/', 1)[0] for key in editions} | {kept[key]['submission_id'] for key in kept}
    for run in sorted(runs | {sid for sid, p in submissions.items() if keeps_editions(p)}):
        fail(run in submissions, f"{run}: editions without the contribution")
        p = submissions[run]
        fail(keeps_editions(p), f"{run}: only a contribution under protocol 1.4 or later keeps editions")
        latest = edition_number(p)
        closure = closures.get(run.replace('RUN-', 'BC-'))
        admitted = edition_number(closure) if closure else 0
        fail(closure is None or 'edition' in closure,
             f'{run}: edition {latest} corrects a run admitted under protocol 1.0 to 1.3, which keeps no edition '
             'copies; send it as a new run linked by parent_run_id until autonomio/resolvent#100')
        questions: dict[str, str] = {}
        for number in range(1, latest + 1):
            edition = editions.get(f'{run}/{number}', p if number == latest > admitted else None)
            if edition is None:
                raise Invalid(f'{run}: edition {number} is missing from input-artefacts/editions/{run}/')
            for question in edition['questions']:
                local, text = question['id'], question['question']
                fail(questions.setdefault(local, text) == text,
                     f'{run}: {local} changed wording. Give the changed question a new question ID.')
                if number <= admitted:
                    qid = canonical_id(run, 'questions', local)
                    fail(idx.get('questions', {}).get(qid, {}).get('question') == text,
                         f'{qid}: the question must keep its admitted wording')
            replaced = edition.get('edition', {}).get('replaces_sha256')
            fail(replaced == (None if number == 1 else digest(editions[f'{run}/{number - 1}'])),
                 f"{run}: edition {number} does not replace edition {number - 1} by its digest")
        fail(digest(editions.get(f"{run}/{latest}", p)) == digest(p),
             f"{run}: the contribution differs from its edition {latest}")
        fail(not any(key.rsplit('/', 1)[0] == run and int(key.rsplit('/', 1)[1]) > latest for key in editions),
             f"{run}: an edition is newer than the contribution")
        fail(latest <= admitted + 1, f"{run}: edition {latest - 1} must be admitted before edition {latest}")
        fail(admitted <= latest, f"{run}: its closure is of edition {admitted}, newer than the contribution's {latest}")
        for number in range(1, admitted + 1):
            record = kept.get(f"{run.replace('RUN-', 'BC-')}/{number}")
            if record is None:
                raise Invalid(f'{run}: the closure of edition {number} is missing')
            fail(record['schema_version'] == '1.3' and record.get('edition') == number,
                 f"{run}: the closure of edition {number} is not a closure schema 1.3 naming edition {number}")
            fail(record['submission_id'] == run and record['input_method'] == editions[f"{run}/{number}"]['input_method'],
                 f"{run}: the closure of edition {number} names another run or route")
            fail(record['submission_sha256'] == digest(editions[f"{run}/{number}"]),
                 f"{run}: the closure of edition {number} refers to different input")
        fail(not any(r['submission_id'] == run and r['edition'] > admitted for r in kept.values()),
             f"{run}: an edition closure is newer than the contribution's closure")
        if closure:
            fail(digest(kept[f"{run.replace('RUN-', 'BC-')}/{admitted}"]) == digest(closure),
                 f"{run}: the contribution's closure differs from the closure of edition {admitted}")


def tracked_files(root: Path) -> dict[str, bytes]:
    """The SHA-256 digest of each file's bytes, by path: a digest, not the contents, so a tree costs little."""
    excluded = {".git", ".venv", "__pycache__", ".resolvent", ".pytest_cache"}
    files: dict[str, bytes] = {}
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if any(part in excluded for part in rel.parts):
            continue
        if path.is_symlink():
            raise Invalid(f"Repository symlinks are not supported: {rel}")
        if path.is_file():
            with path.open("rb") as handle:
                files[rel.as_posix()] = hashlib.file_digest(handle, "sha256").digest()
    return files


def later_edition(old: dict, new: dict) -> bool:
    """Whether `new` is the next edition of the contribution `old`: same run, schema 1.4 or later, numbered one
    higher and replacing `old` by its digest."""
    return (new.get('id') == old.get('id') and keeps_editions(new)
            and edition_number(new) == edition_number(old) + 1
            and new.get('edition', {}).get('replaces_sha256') == digest(old))


def closes_next_edition(old: dict, new: dict | None, current: dict[str, dict]) -> bool:
    """Whether `new` closes the next edition of the run `old` closed: the same run, which is a schema 1.4 or
    later contribution now at that edition, numbered one higher than `old`."""
    if new is None or new.get('submission_id') != old.get('submission_id'):
        return False
    run = current.get(f"input-artefacts/{old['submission_id']}.json")
    return (run is not None and keeps_editions(run) and new.get('edition') == edition_number(run)
            and edition_number(run) == edition_number(old) + 1)


def validate_delta(root: Path, base: Path, current: dict[str, dict], policy_root: Path | None = None) -> None:
    """Check the change from the trusted `base` checkout to `root`, whose records `current` holds.

    `current` is `load_state(root)`. The base reuses records whose files, including all multipart
    files, have the same bytes as the proposed ones.
    """
    from scripts.multipart import multipart_parts

    before, after = tracked_files(base), tracked_files(root)
    changed = {p for p in set(before) | set(after) if before.get(p) != after.get(p)}
    old_parts, new_parts = multipart_parts(before), multipart_parts(after)
    for path in sorted(changed - before.keys()):
        found = COPY.fullmatch(path)
        sent = f'input-artefacts/{found[1]}.json' if found else None
        if sent in current and edition_number(current[sent]) == int(found[2]):
            fail(exact_copy(after, path, sent),
                 f'{path}: an edition copy must be the exact bytes of the contribution and parts it copies')
    owners = {sent for sent, parts in new_parts.items() if parts & changed} | {path for path in changed if path in current}
    for sent in sorted(owners):
        record = current.get(sent)
        if record is None or family(sent) != 'submission' or not keeps_editions(record):
            continue
        kept = f"input-artefacts/editions/{record['id']}/{edition_number(record)}.json"
        fail(kept not in after or exact_copy(after, kept, sent),
             f'{sent}: a contribution must keep the exact bytes of its edition {edition_number(record)} copy')
    multipart_runs = old_parts.keys() | new_parts.keys()
    for path in multipart_runs & before.keys():
        frozen = {path} | old_parts.get(path, set()) | new_parts.get(path, set())
        later = path in current and family(path) == 'submission' and edition_number(current[path]) > 1
        fail(not (changed & frozen), f'{path}: a later edition of a run split into parts is not supported yet '
                                     '(autonomio/resolvent#93)' if later else
             f"Merged multipart provenance is immutable; use a new run: {path}")
    old = load_state(base, {p: r for p, r in current.items() if p in before and p not in changed})
    data_changes = changed & (current.keys() | old.keys() | set().union(*new_parts.values()))
    # Nightly briefs are reports kept beside the data: neither model data nor governance.
    reports = {p for p in changed - data_changes if p.split("/")[0] == "nightly-briefs"}
    governance_changes = changed - data_changes - reports
    fail(not ((data_changes or reports) and governance_changes), "Separate governance/code changes from model-data PRs: " + ", ".join(sorted(governance_changes)))
    fail(not (set(old) - set(current)), "Do not delete model history")
    advanced = {path: record for path, record in current.items() if path in old and family(path) == 'submission'
                and record != old[path] and later_edition(old[path], record)}
    for path, record in advanced.items():
        prior = old[path]
        closure = old.get(f"briefs/closed/{record['id'].replace('RUN-', 'BC-')}.yaml")
        fail(closure is not None and closure['submission_sha256'] == record['edition']['replaces_sha256'],
             f"{record['id']}: edition {edition_number(prior)} must be admitted before edition {edition_number(record)}")
    admitting = {current[path]['submission_id'] for path in data_changes & old.keys()
                 if family(path) == 'closure' and closes_next_edition(old[path], current[path], current)}
    for path in data_changes & old.keys():
        kind = family(path)
        fail(kind not in EDITION_FAMILIES, f"Archived editions and closures are immutable: {path}")
        if kind in ('submission', 'closure', 'brief', 'result', 'maintenance'):
            run = old[path].get('submission_id', old[path].get('id'))
            moved = (path in advanced or (kind in ('brief', 'result') and run in admitting) or
                     (kind == 'closure' and run in admitting))
            fail(moved or old[path] == current.get(path), f"Merged provenance is immutable; use a new run: {path}")
    base_index = indexes(old)
    for path in data_changes & current.keys():
        if family(path) != 'submission':
            continue
        record = current[path]
        if path not in old:
            number = edition_number(record)
            fail(number == 1, f"{record['id']}: edition {number - 1} must be admitted before edition {number}")
        if 'report_passage_target' in record:
            target = record['report_passage_target']['submission_sha256']
            fail(any(c['submission_id'] == record['parent_run_id'] and c['submission_sha256'] == target
                     for c in admission_closures(base_index)),
                 f"{record['id']}: report passage target parent must be closed on the accepted base at the cited digest")
    new_assessments = {subject for path in data_changes if path in current
                       for op in current[path].get('model_operations', [])
                       if op.get('kind') == 'reassessment' for subject in op['subject_ids']}
    actual = {p for p in data_changes if family(p) in (*CANONICAL_ROOTS, "brief", "result")}
    covered: set[str] = set()
    for path in data_changes:
        if path not in current:
            continue
        record = current[path]
        if family(path) == 'closure' and 'edition' in record:
            try:
                metadata_instant(record['completed_at'])
            except ValueError as error:
                raise Invalid(f"{path}: invalid completion time") from error
        if family(path) == "closure" or (family(path) == "maintenance" and record["status"] == "completed"):
            covered.update(record["touched_files"])
    withdrawn_here = {release['claim_id'] for path in data_changes if path in current and family(path) == 'closure'
                      for release in current[path].get('releases', []) if release['withdrawn']}
    for path in data_changes:
        if path in current and family(path) == 'claims':
            record, previous = current[path], old.get(path)
            fail(record['state'] != 'retired' or previous is not None and previous['state'] == 'retired',
                 'Claims remain permanent; do not create claim-retirement transitions')
            fail(previous is None or previous['state'] != 'withdrawn', f"{record['id']}: a withdrawn claim does not change")
            fail(record['state'] != 'withdrawn' or record['id'] in withdrawn_here,
                 f"{record['id']}: only a later edition's closure withdraws a claim")
    fail(actual == covered, f"Materialized delta and integration records differ. Unrecorded: {sorted(actual-covered)}; not changed: {sorted(covered-actual)}")
    for path in data_changes:
        if family(path) == 'questions' and path in old:
            prior, question = old[path], current[path]
            fail(prior['question'] == question['question'], f'{path}: changed wording needs a new question ID')
            fail('space' not in prior or prior['space'] == question.get('space'),
                 f'{path}: changing the answer space needs a new question ID')
        if path in current and family(path) == 'claims' and path in old:
            if old[path]['uncertainty'] != current[path]['uncertainty']:
                fail(current[path]['id'] in new_assessments, 'Uncertainty changes require an explicit reassessment')
    from scripts.model_operations import check_reassessment_subjects, current_assessments, operation_records
    old_ops, proposed_ops = operation_records(old), operation_records(current)
    old_current = current_assessments(old_ops)
    new_refs = set(proposed_ops) - set(old_ops)
    reassessed_low = {subject for ref in new_refs if proposed_ops[ref]['kind'] == 'reassessment'
                      and proposed_ops[ref].get('uncertainty') == 'low' for subject in proposed_ops[ref]['subject_ids']}
    written_claims = [current[path] for path in data_changes if path in current and family(path) == 'claims'
                      and (path not in old or old[path]['uncertainty'] != 'low'
                           or old[path].get('state') != current[path].get('state')
                           or old[path].get('envelope') != current[path].get('envelope')
                           or current[path]['id'] in reassessed_low)]
    written_ids = {claim['id'] for claim in written_claims}
    current_claims = indexes(current).get('claims', {})
    written_claims += [current_claims[cid] for cid in sorted(reassessed_low - written_ids) if cid in current_claims]
    if written_claims:
        current_index = indexes(current)
        current_studies = {i: studies.counted(record) for i, record in current_index.get('studies', {}).items()}
        current_owners = studies.owners(current_index.get('studies', {}))
        for claim in written_claims:
            studies.check_worth_floor(claim, current_studies, current_owners)
    for path in data_changes:
        if family(path) == 'maintenance' and path in current and current[path]['status'] == 'completed':
            from scripts.gap_finder import reviewed_editions
            fail(current[path].get('reviewed_editions', []) == reviewed_editions(base_index, current[path]),
                 'The reviewed editions must match follow-up work admitted before maintenance')
    old_claims = base_index.get('claims', {})
    old_records = by_id(old) | old_ops
    new_records = by_id(current) | proposed_ops
    maintenance = {current[path]['id'] for path in data_changes if family(path) == 'maintenance'}
    assessed, linked = set(), set()
    for ref in new_refs:
        operation = proposed_ops[ref]
        maintenance_op = ref.partition('#')[0] in maintenance
        if maintenance_op:
            for identity, expected in operation['read_sha256'].items():
                record = old_records.get(identity, new_records.get(identity))
                fail(record is not None and expected == digest(record), 'Stale model operation read: ' + identity)
        if operation['kind'] == 'reassessment':
            if maintenance_op:
                check_reassessment_subjects(operation['subject_ids'], new_records)
            for subject, predecessor in operation['predecessors'].items():
                fail(subject not in assessed, 'Only one new reassessment per claim in a delta')
                assessed.add(subject)
                fail(subject in old_claims, 'Reassess admitted claims in a subsequent change')
                fail(predecessor == old_current.get(subject) and
                     operation['previous_uncertainty'][subject] == old_claims[subject]['uncertainty'],
                     'Reassessment must continue the actual base assessment')
        if operation['kind'] == 'linkage':
            record = operation['record']
            rid = record['id']
            fail(rid not in linked, 'Only one relationship write per delta')
            linked.add(rid)
            fail(operation['previous_sha256'] == (digest(old_records[rid]) if rid in old_records else None),
                 'Relationship must continue the actual base record')
            fail(new_records[rid] == record, 'Recorded relationship differs from materialized delta')
    from scripts.model_operations import check_merges
    check_merges(old, current)
    from scripts.verified_admission import validate_verified_delta
    if not validate_verified_delta(base, old, current, data_changes, new_parts, policy_root):
        from scripts.admission_replay import check_admissions
        check_admissions(old, current, data_changes, policy_root)
    from scripts.recent_recovery import verify_replay
    for path in sorted((data_changes & current.keys()) - old.keys()):
        if family(path) == 'maintenance' and 'resume_pending' in current[path]:
            verify_replay(old, current, current[path], path, data_changes)
    from scripts.recent_additions import verify_pass
    # The trees hold digests, so the changed nightly briefs are read here.
    briefs = {p: ((base / p).read_bytes() if p in before else None, (root / p).read_bytes() if p in after else None)
              for p in reports}
    verify_pass(root, old, current, data_changes, briefs)
