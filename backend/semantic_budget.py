"""Distribute model-visible evidence across ranked retrieval results."""
from collections import defaultdict


def _shares(costs, available):
    """Redistribute unused space from shorter groups, breaking ties by rank."""
    shares = [0] * len(costs)
    pending = [i for i, cost in enumerate(costs) if cost > 0]
    while available > 0 and pending:
        amount, extra = divmod(available, len(pending))
        small = [i for i in pending if costs[i] <= amount]
        if not small:
            for rank, index in enumerate(pending):
                shares[index] = amount + (rank < extra)
            break
        for index in small:
            shares[index] = costs[index]
            available -= costs[index]
        pending = [i for i in pending if costs[i] > amount]
    return shares


def _prioritize_changes(group):
    first, repetitions = [], []
    previous = None
    for position, source in group:
        identity = (source.author, source.content)
        target = repetitions if source.chunk and previous == identity else first
        target.append((position, source))
        previous = identity
    return first + repetitions


def _clip(group, remaining):
    for position, source in group:
        if remaining <= 0:
            return
        if len(source.content) > remaining:
            source = source.model_copy(update={
                "content": source.content[:remaining], "content_truncated": True, "chunk": None,
            })
        yield position, source
        remaining -= len(source.content)


def _group_sources(sources, message_key, known):
    retained, duplicates, first = {}, {}, {}
    groups = defaultdict(list)
    for position, source in enumerate(sources):
        if message_key:
            key = message_key(source)
            if not key or key in known:
                retained[position] = source
                continue
            if key in first:
                duplicates[position] = first[key]
                continue
            if not source.content:
                continue
            first[key] = position
        # The projector shares one chunk instance among its original messages.
        groups[id(source.chunk)].append((position, source))
    return groups, retained, duplicates


def semantic_sources(sources, max_messages, characters, message_key=None, known=()):
    if len(sources) <= max_messages and sum(len(s.content) for s in sources) <= characters:
        return sources
    groups, retained, duplicates = _group_sources(sources, message_key, known)
    slots = _shares([len(group) for group in groups.values()], max_messages)
    selected = [_prioritize_changes(group)[:count]
                for group, count in zip(groups.values(), slots)]
    costs = [sum(len(source.content) for _, source in group) for group in selected]
    for group, allowance in zip(selected, _shares(costs, characters)):
        retained.update(_clip(group, allowance))
    for position, first in duplicates.items():
        if first in retained:
            retained[position] = sources[position]
    return [retained[index] for index in sorted(retained)]
