"""Combine adjacent duplicate archive messages without losing the source IDs."""
from dataclasses import replace
from datetime import timedelta
from typing import Iterable, Iterator, List

from backend.vector_models import NormalizedMessage


MAX_REPETITIONS = 256


def collapse_consecutive_duplicates(
    messages: List[NormalizedMessage],
) -> List[NormalizedMessage]:
    return list(collapse_stream(messages))


def collapse_stream(
    messages: Iterable[NormalizedMessage],
    max_gap: timedelta = timedelta(minutes=20),
) -> Iterator[NormalizedMessage]:
    current = None
    previous = None
    related_messages = []
    for message in messages:
        if (current and len(related_messages) < MAX_REPETITIONS - 1
                and _can_collapse(previous, message, max_gap)):
            related_messages.append(message)
            previous = message
            continue
        if current:
            yield _with_repetition(current, related_messages)
        current = message
        previous = message
        related_messages = []
    if current:
        yield _with_repetition(current, related_messages)


def _can_collapse(
    previous: NormalizedMessage, message: NormalizedMessage, max_gap: timedelta,
) -> bool:
    if previous.author != message.author or previous.content != message.content:
        return False
    if (
        previous.source_type, previous.conversation_id or previous.channel_id,
        previous.guild_id, previous.channel_id, previous.channel,
    ) != (
        message.source_type, message.conversation_id or message.channel_id,
        message.guild_id, message.channel_id, message.channel,
    ):
        return False
    if previous.timestamp and message.timestamp:
        return abs(message.timestamp - previous.timestamp) <= max_gap
    return True


def _with_repetition(
    message: NormalizedMessage, related_messages: List[NormalizedMessage],
) -> NormalizedMessage:
    if not related_messages:
        return message
    return replace(
        message,
        content=f"{message.content}\n[Opakováno {len(related_messages) + 1}×]",
        related_external_ids=tuple(item.external_id for item in related_messages),
        related_timestamps=tuple(
            item.timestamp for item in related_messages if item.timestamp
        ),
    )
