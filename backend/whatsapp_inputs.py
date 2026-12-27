"""Preserve WhatsApp source identity independently of chronological order."""
import hashlib
from collections import Counter
from dataclasses import dataclass

from backend.models import SourceMessageInput


@dataclass(frozen=True)
class WhatsAppInputFactory:
    conversation_id: str
    conversation_label: str

    def validate_export(self, messages, progress=None) -> tuple[int, bool]:
        """Preflight every row before creating a session, without retaining inputs."""
        previous = -1
        number = 0
        ordered = True
        for number, message in enumerate(messages, 1):
            if progress and number % 400 == 0:
                progress(0, None)
            seconds = int(message.timestamp.timestamp())
            ordered = ordered and seconds >= previous
            previous = seconds
            try:
                self._input(message, "waexp:validation", seconds * 1_000_000_000)
            except ValueError as error:
                raise ValueError(
                    f"WhatsApp zpráva č. {number} nesplňuje požadavky importu."
                ) from error
        return number, ordered

    def generate(self, messages, ordered=False):
        duplicates = Counter()
        positions = Counter()
        previous = None
        for message in messages:
            seconds = int(message.timestamp.timestamp())
            if ordered and seconds != previous:
                duplicates.clear()
                positions.clear()
            previous = seconds
            identity = (message.raw_timestamp, message.author, message.content)
            ordinal = duplicates[identity]
            duplicates[identity] += 1
            digest = hashlib.sha256(
                "\x1f".join((*identity, str(ordinal), self.conversation_id)).encode("utf-8")
            ).hexdigest()
            # Export times are precise to at most one second. Even the entire
            # 50 MiB text cannot fill a billion tie-breakers for that second.
            order = seconds * 1_000_000_000 + positions[seconds]
            positions[seconds] += 1
            yield self._input(message, f"waexp:{digest}", order)

    def _input(self, message, external_id, order):
        return SourceMessageInput(
            external_id=external_id, author=message.author, content=message.content,
            timestamp=message.timestamp, channel=self.conversation_label,
            source_type="whatsapp", conversation_id=self.conversation_id,
            conversation_label=self.conversation_label, message_order=order,
            source_metadata={"import_kind": "whatsapp_export"},
        )
