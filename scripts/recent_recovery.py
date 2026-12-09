"""Retain grouped cycle blockers and replay their reviewed operations."""
from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path

from scripts.model import digest, fail, indexes
from scripts.model_operations import equivalence_groups, evidence_premise_edges, model_digest, operation_records


def supplied(operation):
    """Undo only the writer's read and legacy-grade annotations."""
    return {key: value for key, value in operation.items()
            if key not in ('read_sha256', 'previous_uncertainty')}


def cyclic_components(edges):
    """Return strongly connected node sets containing a directed cycle."""
    forward, reverse = defaultdict(list), defaultdict(list)
    for start, end in edges:
        forward[start].append(end)
        reverse[end].append(start)

    # Iterative Kosaraju traversal, including claims with no outgoing edge.
    seen, order = set(), []
    for start in sorted(forward.keys() | reverse.keys()):
        stack = [(start, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((target, False) for target in forward[node])

    seen.clear()
    for start in reversed(order):
        if start in seen:
            continue
        component, stack = set(), [start]
        while stack:
            node = stack.pop()
            if node not in seen:
                component.add(node)
                seen.add(node)
                stack.extend(reverse[node])
        if len(component) > 1 or start in forward[start]:
            yield component


def joining_operations(joins, start, end):
    """Find the proposed equivalences needed to join two raw cycle endpoints."""
    parents, queue = {start: (None, None)}, deque([start])
    while end not in parents:
        fail(bool(queue), 'Cannot trace grouped cycle to its equivalences')
        node = queue.popleft()
        for target, operation in joins[node]:
            if target not in parents:
                parents[target] = (node, operation)
                queue.append(target)
    result = set()
    while end != start:
        end, operation = parents[end]
        result.add(operation)
    return result


def cycle_blocks(before, after, receipt_id, operations):
    """Identify cycle operations and the grade settlements that depend on them."""
    history = operation_records(after)
    replaced = {op['supersedes'] for op in history.values() if op['kind'] == 'comparison'}
    active_merges = {ref: op for ref, op in history.items()
                     if ref not in replaced and op['kind'] == 'comparison' and op['outcome'] == 'equivalent'}
    prefix = receipt_id + '#'
    accepted = {ref: op for ref, op in active_merges.items() if not ref.startswith(prefix)}
    old_groups = equivalence_groups(after, ops=accepted)
    groups = equivalence_groups(after, ops=active_merges)
    joins, merges_by_group = defaultdict(list), defaultdict(set)
    for ref, op in sorted(active_merges.items()):
        if ref.startswith(prefix):
            left, right = op['subject_ids']
            local = op['id']
            a, b = old_groups[left][0], old_groups[right][0]
            joins[a].append((b, local))
            joins[b].append((a, local))
            merges_by_group[groups[left][0]].add(local)

    # A reassessment settles the grade of the group this batch forms. Keep
    # settlements spanning multiple groups with all of the merges they use.
    dependencies = [{op['id']}.union(*(merges_by_group[groups[subject][0]] for subject in op['subject_ids']))
                    for op in operations if op['kind'] == 'reassessment']
    previous, projected = indexes(before), indexes(after)
    linkages = {op['record']['id']: op['id'] for op in operations if op['kind'] == 'linkage'}
    graph_edges = ((record, record['from'], record['to']) for record in projected.get('graph', {}).values()
                   if record['state'] == 'active' and record['type'] == 'dependency')
    premise_edges = evidence_premise_edges(projected.get('evidence', {}))
    blocks = []
    # The validator checks each edge family separately. Merge their blocks only
    # when they share operations or grade settlements.
    for raw, kind, witness_id in ((graph_edges, 'graph', 'id'), (premise_edges, 'evidence', 'evidence_id')):
        base_records = previous.get(kind, {})
        directed = [(groups[source][0], groups[target][0], record, source, target)
                    for record, source, target in raw]
        for component in cyclic_components((start, end) for start, end, *_ in directed):
            affected, edges = set(), {}
            incoming, outgoing = defaultdict(set), defaultdict(set)
            for start, end, record, source, target in directed:
                if start in component and end in component:
                    rid = record['id']
                    base = base_records.get(rid)
                    edges[rid, source, target] = {
                        witness_id: rid, 'from': source, 'to': target,
                        'sha256': digest(record), 'base_sha256': digest(base) if base is not None else None,
                    }
                    outgoing[start].add(old_groups[source][0])
                    incoming[end].add(old_groups[target][0])
                    if rid in linkages and (base is None or any(base[key] != record[key]
                                                               for key in ('type', 'state', 'from', 'to'))):
                        affected.add(linkages[rid])
            for node in sorted(component):
                for start in sorted(incoming[node]):
                    for end in sorted(outgoing[node]):
                        affected.update(joining_operations(joins, start, end))
            fail(bool(affected), 'Grouped cycle has no proposed operation to retain')
            blocks.append((affected, edges))
    return merge_blocks(blocks, dependencies)


def merge_blocks(blocks, dependencies):
    """Join overlapping cycle blocks and include their dependent operations."""
    pending = []
    for operations, edges in blocks:
        while True:
            size = len(operations)
            for bundle in dependencies:
                if operations & bundle:
                    operations.update(bundle)
            for earlier, witnesses in pending[:]:
                if operations & earlier:
                    operations.update(earlier)
                    edges.update(witnesses)
                    pending.remove((earlier, witnesses))
            if len(operations) == size:
                break
        pending.append((operations, edges))
    return pending


def pending_recoveries(records):
    """Gather unresolved immutable blockers by workset ID and first local operation ID."""
    records = sorted(records, key=lambda value: value['id'])
    resolved = {ref for record in records for ref in record.get('resume_pending', {})}
    pending = {}
    for record in records:
        for block in record.get('pending_operations', []):
            ref = record['id'] + '#' + block['operations'][0]['id']
            if ref not in resolved:
                pending[ref] = {**block, 'workset_id': record['id'], 'base_commit': record['base_commit'],
                                'window': record['window'], 'created_at': record['created_at'],
                                'model_base_sha256': record['model_base_sha256']}
    return pending


def replay_operations(state, requested):
    """Replay whole components from accepted maintenance, with explicit evidence-backed revisions."""
    fail(isinstance(requested, dict) and bool(requested), 'resume_pending needs pending component references')
    idx = indexes(state)
    pending = pending_recoveries(list(idx.get('maintenance', {}).values()))
    reads = {record['id']: record for record in state.values()} | operation_records(state)
    operations = []
    for ref, revisions in sorted(requested.items()):
        fail(ref in pending, 'Unknown or already replayed pending component: ' + ref)
        block = pending[ref]
        old_operations = {op['id']: op for op in block['operations']}
        fail(isinstance(revisions, dict) and revisions.keys() <= old_operations.keys(),
             'Revisions must name operations in pending component: ' + ref)
        for local, recorded in old_operations.items():
            operation = supplied(recorded)
            if local in revisions:
                revision = revisions[local]
                fail(isinstance(revision, dict) and revision.keys() == operation.keys() and
                     all(revision[key] == operation[key] for key in ('id', 'kind', 'subject_ids')) and
                     revision['reason'] != operation['reason'] and isinstance(revision['basis_ids'], list) and
                     any(isinstance(item, str) and item in idx.get('evidence', {}) for item in revision['basis_ids']),
                     'A replay revision needs the original operation and subjects, an updated reason and cited evidence')
                if operation['kind'] == 'linkage':
                    fail(isinstance(revision['record'], dict) and revision['record'].get('id') == operation['record']['id'],
                         'A revised linkage must retain its relationship ID')
                operation = revision
            else:
                for identity, expected in recorded['read_sha256'].items():
                    fail(identity in reads and digest(reads[identity]) == expected,
                         f'Stale pending operation read: {ref}/{local} read {identity}; submit an evidence-backed revision')
            # The original local IDs are unique only within their worksets.
            operations.append(dict(operation, id='replay-' + digest([block['workset_id'], local])[:32]))
    return operations


def verify_partial_pass(old, record, path, nightly_brief):
    from scripts.world_control import plan_maintenance
    prepared = {key: record[key] for key in
                ('schema_version', 'id', 'base_commit', 'created_at', 'claim_ids', 'window')}
    prepared.update(status='pending', touched_files=[], reviewed_claim_ids=[], findings=[], deferred=[],
                    no_change_reason=None)
    operations = record['model_operations'] + [op for block in record['pending_operations'] for op in block['operations']]
    decisions = {key: record[key] for key in ('reviewed_claim_ids', 'findings', 'deferred', 'no_change_reason')}
    decisions.update(expected_model_sha256=model_digest(old), model_operations=[supplied(op) for op in operations],
                     nightly_brief=nightly_brief)
    replay = plan_maintenance(dict(old, **{path: prepared}), record['id'], decisions,
                              Path(__file__).resolve().parent.parent)[path]
    fail(all(replay.get(key) == record[key] for key in ('model_base_sha256', 'model_operations', 'pending_operations')),
         'Recorded pending operations differ from the grouped cycle blockers')


def verify_replay(old, current, record, receipt_path, data_changes):
    """Bind the replay to previously accepted pending judgments and its exact delta."""
    from scripts.world_control import plan_maintenance
    prepared = {key: record[key] for key in ('schema_version', 'id', 'base_commit', 'created_at', 'claim_ids')}
    prepared.update({key: record[key] for key in ('trigger', 'subject_ids') if key in record})
    prepared.update(status='pending', touched_files=[], reviewed_claim_ids=[], findings=[], deferred=[],
                    no_change_reason=None)
    decisions = {key: record[key] for key in ('resume_pending', 'reviewed_claim_ids', 'findings', 'deferred',
                                              'no_change_reason')}
    decisions.update(expected_model_sha256=model_digest(old), model_operations=[])
    changes = plan_maintenance(dict(old, **{receipt_path: prepared}), record['id'], decisions,
                               Path(__file__).resolve().parent.parent)
    fail(record['model_operations'] == changes.pop(receipt_path)['model_operations'],
         'Recorded replay differs from the pending operations')
    fail(data_changes == changes.keys() | {receipt_path} and
         all(current.get(path) == value for path, value in changes.items()),
         'A replay applies only the pending operations; accept any correction in a separate reviewed PR')
