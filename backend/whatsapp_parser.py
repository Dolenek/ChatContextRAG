import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Callable, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.models import SourceMessageInput
from backend.whatsapp_inputs import WhatsAppInputFactory


MAX_TEXT_BYTES = 50 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
LINE_END = re.compile(r"\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]")
LINE_PATTERNS = (
    re.compile(
        r"^\[(?P<date>\d{1,2}[./-]\s*\d{1,2}[./-]\s*\d{2,4}),?\s+"
        r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\]\s*(?P<body>.*)$"
    ),
    re.compile(
        r"^(?P<date>\d{1,2}[./-]\s*\d{1,2}[./-]\s*\d{2,4}),?\s+"
        r"(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?)\s+-\s+(?P<body>.*)$"
    ),
)
MEDIA_MARKER = re.compile(
    r"(<media omitted>|media omitted|vynech[aá]n|omitted|\.opus|\.jpg|\.jpeg|\.png|\.mp4)",
    re.IGNORECASE,
)


class WhatsAppTextEntrySelectionRequired(ValueError):
    def __init__(self, entries: List[str]) -> None:
        super().__init__("ZIP obsahuje více .txt souborů; vyberte jeden.")
        self.entries = entries


@dataclass(frozen=True)
class ParsedWhatsAppMessage:
    raw_timestamp: str
    timestamp: datetime
    author: str
    content: str
    is_system: bool
    is_media_placeholder: bool


@dataclass(frozen=True)
class ParsedWhatsAppExport:
    messages: List[ParsedWhatsAppMessage]
    detected_date_order: Optional[str]
    requires_date_order: bool
    text_entry: Optional[str]


@dataclass(frozen=True)
class WhatsAppExportStream:
    messages: Callable[[], Iterator[ParsedWhatsAppMessage]]
    detected_date_order: Optional[str]
    requires_date_order: bool
    text_entry: Optional[str]


class WhatsAppExportParser:
    def open_export(
        self, payload: bytes, file_name: str, date_order: Optional[str] = None,
        timezone_name: str = "UTC", text_entry: Optional[str] = None,
    ) -> WhatsAppExportStream:
        text, selected_entry = self._extract_text(payload, file_name, text_entry)
        if "\x00" in text:
            raise ValueError("WhatsApp export obsahuje neplatný nulový znak.")
        text = text.replace("\u202f", " ").replace("\u200e", "")
        detected, ambiguous = self._detect_date_order(self._group_records(text))
        effective_order = date_order or detected or "DMY"
        timezone = self._timezone(timezone_name)

        def messages():
            for record in self._group_records(text):
                yield self._parse_record(record, effective_order, timezone)

        return WhatsAppExportStream(messages, detected, ambiguous, selected_entry)

    def parse(
        self, payload: bytes, file_name: str, date_order: Optional[str] = None,
        timezone_name: str = "UTC", text_entry: Optional[str] = None,
    ) -> ParsedWhatsAppExport:
        stream = self.open_export(payload, file_name, date_order, timezone_name, text_entry)
        return ParsedWhatsAppExport(
            list(stream.messages()), stream.detected_date_order,
            stream.requires_date_order, stream.text_entry,
        )

    def to_inputs(
        self, parsed: ParsedWhatsAppExport, conversation_id: str,
        conversation_label: str,
    ) -> List[SourceMessageInput]:
        factory = WhatsAppInputFactory(conversation_id, conversation_label)
        return list(factory.generate(parsed.messages))

    @staticmethod
    def _extract_text(
        payload: bytes, file_name: str, requested_entry: Optional[str],
    ) -> Tuple[str, Optional[str]]:
        if file_name.lower().endswith(".zip"):
            return WhatsAppExportParser._extract_zip_text(payload, requested_entry)
        if len(payload) > MAX_TEXT_BYTES:
            raise ValueError("WhatsApp textový export překračuje limit 50 MiB.")
        return WhatsAppExportParser._decode(payload), None

    @staticmethod
    def _extract_zip_text(payload: bytes, requested_entry: Optional[str]) -> Tuple[str, str]:
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                text_entries = [item for item in archive.infolist() if item.filename.lower().endswith(".txt")]
                if not text_entries:
                    raise ValueError("ZIP neobsahuje žádný .txt export.")
                if requested_entry:
                    entries = [item for item in text_entries if item.filename == requested_entry]
                    if not entries:
                        raise ValueError("Vybraný textový záznam v ZIPu nebyl nalezen.")
                    selected = entries[0]
                elif len(text_entries) == 1:
                    selected = text_entries[0]
                else:
                    raise WhatsAppTextEntrySelectionRequired(
                        [item.filename for item in text_entries],
                    )
                if selected.file_size > MAX_TEXT_BYTES:
                    raise ValueError("WhatsApp text v ZIPu překračuje limit 50 MiB.")
                ratio = selected.file_size / max(1, selected.compress_size)
                if ratio > MAX_COMPRESSION_RATIO:
                    raise ValueError("ZIP má podezřelý kompresní poměr.")
                return WhatsAppExportParser._decode(archive.read(selected)), selected.filename
        except zipfile.BadZipFile as error:
            raise ValueError("Soubor není platný ZIP archiv.") from error

    @staticmethod
    def _decode(payload: bytes) -> str:
        try:
            return payload.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ValueError("WhatsApp export musí být v UTF-8.") from error

    @staticmethod
    def _lines(text: str) -> Iterator[str]:
        start = 0
        for line_end in LINE_END.finditer(text):
            yield text[start:line_end.start()]
            start = line_end.end()
        if start < len(text):
            yield text[start:]

    @staticmethod
    def _group_records(text: str) -> Iterator[Tuple[str, str, str]]:
        header = None
        body = []
        for line in WhatsAppExportParser._lines(text):
            match = LINE_PATTERNS[0].match(line) or LINE_PATTERNS[1].match(line)
            if match:
                if header:
                    yield (*header, "\n".join(body))
                header = match.group("date"), match.group("time")
                body = [match.group("body")]
            elif header:
                body.append(line)
        if header:
            yield (*header, "\n".join(body))

    @staticmethod
    def _detect_date_order(records) -> Tuple[Optional[str], bool]:
        found = False
        for date_token, _time, _body in records:
            found = True
            first, second, *_ = re.split(r"[./-]", date_token)
            if int(first) > 12:
                return "DMY", False
            if int(second) > 12:
                return "MDY", False
        if not found:
            raise ValueError("Soubor neobsahuje rozpoznatelný WhatsApp export.")
        return None, True

    @staticmethod
    def _parse_record(record, date_order: str, timezone: ZoneInfo) -> ParsedWhatsAppMessage:
        date_token, time_token, body = record
        timestamp = WhatsAppExportParser._parse_timestamp(
            date_token, time_token, date_order, timezone,
        )
        author, separator, content = body.partition(": ")
        is_system = not separator
        if is_system:
            author, content = "WhatsApp system", body
        content = content.strip() or "[Prázdná WhatsApp zpráva]"
        is_media = bool(MEDIA_MARKER.search(content))
        if is_media:
            content = f"[WhatsApp médium] {content}"
        return ParsedWhatsAppMessage(
            f"{date_token} {time_token}", timestamp, author.strip(), content,
            is_system, is_media,
        )

    @staticmethod
    @lru_cache(maxsize=256)
    def _parse_timestamp(
        date_token: str, time_token: str, date_order: str, timezone: ZoneInfo,
    ) -> datetime:
        parts = [int(value) for value in re.split(r"[./-]", date_token)]
        if len(parts) != 3 or date_order not in {"DMY", "MDY"}:
            raise ValueError("Neplatný formát data WhatsApp exportu.")
        day, month, year = parts if date_order == "DMY" else (parts[1], parts[0], parts[2])
        year = year + 2000 if year < 100 else year
        normalized_time = re.sub(r"\s+", " ", time_token.strip()).upper()
        has_seconds = normalized_time.count(":") == 2
        if normalized_time.endswith(("AM", "PM")):
            normalized_time = normalized_time[:-2].rstrip() + " " + normalized_time[-2:]
            time_format = "%I:%M:%S %p" if has_seconds else "%I:%M %p"
        else:
            time_format = "%H:%M:%S" if has_seconds else "%H:%M"
        parsed_time = datetime.strptime(normalized_time, time_format).time()
        return datetime.combine(datetime(year, month, day).date(), parsed_time, timezone)

    @staticmethod
    def _timezone(timezone_name: str) -> ZoneInfo:
        try:
            return ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as error:
            raise ValueError("Neznámá časová zóna WhatsApp importu.") from error
