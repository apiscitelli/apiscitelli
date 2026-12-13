"""Turn transcript text (and optional agenda text) into structured minutes.

Steps:
1. If an agenda is given, ask the model for its list of items (these become the headings).
2. Split the transcript into overlapping excerpts that fit in the model's context.
3. For each excerpt, ask the model for attendance details, discussion points, motions,
   decisions and action items, filed under an agenda item (or a topic heading).
4. Without an agenda, merge similar topic headings into one final list.
5. For each heading, ask the model to write a short formal discussion summary.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Callable

from . import prompts

ProgressFn = Callable[[float, str], None]


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- data model
@dataclass
class Motion:
    text: str
    moved_by: str = ""
    seconded_by: str = ""
    result: str = "Unclear"
    vote_details: str = ""


@dataclass
class ActionItem:
    task: str
    owner: str = ""
    due: str = ""
    section: str = ""


@dataclass
class Section:
    number: str
    title: str
    key_points: list[str] = field(default_factory=list)
    motions: list[Motion] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    action_items: list[ActionItem] = field(default_factory=list)
    paragraphs: list[str] = field(default_factory=list)

    @property
    def heading(self) -> str:
        if not self.number:
            return self.title
        # "4." for top-level items, "4.1" (no trailing dot) for sub-items
        return f"{self.number} {self.title}" if "." in self.number else f"{self.number}. {self.title}"

    def has_content(self) -> bool:
        return bool(self.key_points or self.motions or self.decisions or self.action_items)


@dataclass
class MeetingInfo:
    date: str = ""
    location: str = ""
    chair: str = ""
    recorder: str = ""
    called_to_order_time: str = ""
    adjourned_time: str = ""
    quorum: str = ""
    present: list[str] = field(default_factory=list)
    regrets: list[str] = field(default_factory=list)
    guests: list[str] = field(default_factory=list)


@dataclass
class Minutes:
    org_name: str
    meeting_type: str
    info: MeetingInfo
    sections: list[Section]
    used_agenda: bool
    model: str = ""

    def all_action_items(self) -> list[ActionItem]:
        return [a for s in self.sections for a in s.action_items]


@dataclass
class Settings:
    org_name: str = ""
    meeting_type: str = "Board of Directors"
    meeting_date: str = ""
    location: str = ""
    chunk_words: int = 1800
    overlap_words: int = 150


# ------------------------------------------------------------------ pipeline
def generate_minutes(
    client,
    transcript: str,
    agenda: str | None,
    settings: Settings,
    progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> Minutes:
    progress = progress or (lambda fraction, message: None)

    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    chunks = split_into_chunks(transcript, settings.chunk_words, settings.overlap_words)
    agenda_sections: list[Section] = []
    if agenda and agenda.strip():
        progress(0.01, "Reading the agenda...")
        agenda_sections = parse_agenda(client, agenda)
        progress(0.04, f"Found {len(agenda_sections)} agenda items.")
    use_agenda = bool(agenda_sections)

    # Rough share of the progress bar: extraction 70%, summaries 25%.
    info = MeetingInfo()
    raw_sections: list[tuple[str, dict]] = []  # (agenda_item reference, section dict)
    previous = ""
    agenda_list = "\n".join(f"{s.number}. {s.title}" for s in agenda_sections)
    for index, (context, excerpt) in enumerate(chunks, start=1):
        check_cancel()
        progress(0.05 + 0.65 * (index - 1) / len(chunks),
                 f"Reading transcript part {index} of {len(chunks)}...")
        if use_agenda:
            user = prompts.chunk_prompt_with_agenda(agenda_list, previous, context, excerpt)
        else:
            user = prompts.chunk_prompt_no_agenda(previous, context, excerpt)
        try:
            result = client.chat_json(prompts.SYSTEM, user, prompts.CHUNK_SCHEMA)
        except ValueError as exc:
            progress(0.05 + 0.65 * index / len(chunks),
                     f"  Warning: could not read the model's answer for part {index} ({exc}); skipping it.")
            continue
        merge_info(info, result.get("meeting_info") or {})
        for sec in result.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            ref = str(sec.get("agenda_item", "")).strip()
            raw_sections.append((ref, sec))
            if ref:
                previous = ref if not use_agenda else _describe_item(ref, agenda_sections)

    check_cancel()
    if use_agenda:
        sections = _file_under_agenda(raw_sections, agenda_sections)
    else:
        progress(0.71, "Organizing topics into headings...")
        sections = _consolidate_topics(client, raw_sections)

    # People named as speakers in the transcript ("Maria Lopez: ...") count as present.
    info.present = merge_names(info.present, detect_speakers(transcript))
    info.present = [p for p in info.present
                    if not _name_in(p, info.regrets) and not _name_in(p, info.guests)]
    if settings.meeting_date.strip():
        info.date = settings.meeting_date.strip()
    if settings.location.strip():
        info.location = settings.location.strip()

    # Write a formal summary for each heading.
    to_summarize = [s for s in sections if s.key_points or s.decisions]
    for index, section in enumerate(to_summarize, start=1):
        check_cancel()
        progress(0.73 + 0.25 * (index - 1) / max(1, len(to_summarize)),
                 f"Writing section {index} of {len(to_summarize)}: {section.title}")
        notes = "\n".join(f"- {p}" for p in section.key_points)
        if section.decisions:
            notes += "\nDecisions:\n" + "\n".join(f"- {d}" for d in section.decisions)
        try:
            reply = client.chat_json(prompts.SYSTEM, prompts.summary_prompt(section.title, notes),
                                     prompts.SUMMARY_SCHEMA)
            paragraphs = [str(p).strip() for p in reply.get("paragraphs") or [] if str(p).strip()]
        except ValueError:
            paragraphs = []
        section.paragraphs = paragraphs or [" ".join(_sentence(p) for p in section.key_points)]

    for section in sections:
        for item in section.action_items:
            item.section = section.heading

    progress(1.0, "Minutes are ready.")
    return Minutes(
        org_name=settings.org_name.strip(),
        meeting_type=settings.meeting_type.strip() or "Board of Directors",
        info=info,
        sections=sections,
        used_agenda=use_agenda,
        model=getattr(client, "model", ""),
    )


# -------------------------------------------------------------------- agenda
_AGENDA_LINE = re.compile(r"^\s*((?:\d+(?:\.\d+)*)|[A-Za-z]|[IVXivx]{1,5})[.)]\s+(\S.*)$")


def parse_agenda(client, agenda_text: str) -> list[Section]:
    items: list[tuple[str, str]] = []
    try:
        reply = client.chat_json(prompts.SYSTEM, prompts.agenda_prompt(agenda_text), prompts.AGENDA_SCHEMA)
        for item in reply.get("items") or []:
            if isinstance(item, dict) and str(item.get("title", "")).strip():
                items.append((str(item.get("number", "")).strip().rstrip("."),
                              str(item["title"]).strip()))
    except ValueError:
        items = []
    if not items:  # fall back to reading numbered lines
        for line in agenda_text.splitlines():
            match = _AGENDA_LINE.match(line)
            if match:
                title = re.split(r"\s[-–—]\s|\s{2,}|\t", match.group(2))[0].strip()
                items.append((match.group(1), title))
    if not items:
        items = [("", line.strip("-•* ").strip()) for line in agenda_text.splitlines()
                 if 2 < len(line.strip("-•* ").strip()) < 90]

    numbers = [n for n, _ in items]
    if any(not n for n in numbers) or len(set(numbers)) != len(numbers):
        items = [(str(i), title) for i, (_, title) in enumerate(items, start=1)]
    return [Section(number=n, title=t) for n, t in items]


def _normalize_ref(ref: str) -> str:
    ref = ref.strip().lower()
    ref = re.sub(r"^(agenda\s+)?item\s*", "", ref)
    return ref.rstrip(".").strip()


def _match_agenda(ref: str, agenda: list[Section]) -> Section | None:
    norm = _normalize_ref(ref)
    if not norm or norm == "other":
        return None
    for section in agenda:
        if section.number.lower() == norm:
            return section
    # "4.2 Treasurer's report" or just the title
    head = norm.split()[0].rstrip(".:")
    for section in agenda:
        if section.number.lower() == head:
            return section
    for section in agenda:
        title = section.title.lower()
        if norm in title or title in norm:
            return section
    return None


def _describe_item(ref: str, agenda: list[Section]) -> str:
    section = _match_agenda(ref, agenda)
    return section.heading if section else "Other business"


def _file_under_agenda(raw_sections, agenda: list[Section]) -> list[Section]:
    sections = [Section(number=s.number, title=s.title) for s in agenda]
    other: Section | None = None
    for ref, data in raw_sections:
        target = _match_agenda(ref, sections)
        if target is None:
            target = next((s for s in sections if re.search(r"other business", s.title, re.I)), None)
        if target is None:
            if other is None:
                other = Section(number="", title="Other Business")
            target = other
        _add_content(target, data)
    if other is not None:
        # Put "Other Business" before the adjournment item if there is one.
        position = next((i for i, s in enumerate(sections) if is_adjournment(s.title)), len(sections))
        sections.insert(position, other)
    for section in sections:
        _dedupe(section)
    return sections


# ------------------------------------------------------------- no-agenda mode
def _consolidate_topics(client, raw_sections) -> list[Section]:
    topics: list[str] = []
    for ref, _ in raw_sections:
        name = ref or "General Discussion"
        if not topics or topics[-1].lower() != name.lower():
            topics.append(name)
    unique_topics: list[str] = []
    for name in topics:
        if name.lower() not in (t.lower() for t in unique_topics):
            unique_topics.append(name)

    groups: list[tuple[str, list[int]]] = []
    if len(unique_topics) > 1:
        numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(unique_topics, start=1))
        try:
            reply = client.chat_json(prompts.SYSTEM, prompts.consolidate_prompt(numbered),
                                     prompts.CONSOLIDATE_SCHEMA)
            seen: set[int] = set()
            for heading in reply.get("headings") or []:
                members = []
                for n in heading.get("topic_numbers") or []:
                    try:
                        n = int(n)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= n <= len(unique_topics) and n not in seen:
                        members.append(n)
                        seen.add(n)
                title = str(heading.get("title", "")).strip()
                if members:
                    groups.append((title or unique_topics[members[0] - 1], members))
            for n in range(1, len(unique_topics) + 1):  # anything the model forgot
                if n not in seen:
                    groups.append((unique_topics[n - 1], [n]))
        except ValueError:
            groups = []
    if not groups:
        groups = [(t, [i]) for i, t in enumerate(unique_topics, start=1)]
    groups.sort(key=lambda g: min(g[1]))

    topic_to_group = {}
    for g_index, (_, members) in enumerate(groups):
        for n in members:
            topic_to_group[unique_topics[n - 1].lower()] = g_index
    sections = [Section(number="", title=title) for title, _ in groups]
    for ref, data in raw_sections:
        g_index = topic_to_group.get((ref or "General Discussion").lower(), 0)
        if sections:
            _add_content(sections[g_index], data)
    for section in sections:
        _dedupe(section)
    return [s for s in sections if s.has_content()]


# ----------------------------------------------------------------- utilities
def is_call_to_order(title: str) -> bool:
    return bool(re.search(r"call(ed)? to order|opening|welcome", title, re.I))


def is_adjournment(title: str) -> bool:
    return bool(re.search(r"adjourn", title, re.I))


def split_into_chunks(text: str, chunk_words: int, overlap_words: int) -> list[tuple[str, str]]:
    """Split the transcript into (previous context, excerpt) pairs on line boundaries."""
    lines: list[str] = []
    for line in text.split("\n"):
        words = line.split()
        if len(words) <= chunk_words:
            lines.append(line)
        else:
            for start in range(0, len(words), chunk_words):
                lines.append(" ".join(words[start : start + chunk_words]))

    chunks: list[list[str]] = []
    current: list[str] = []
    count = 0
    for line in lines:
        n = len(line.split())
        if current and count + n > chunk_words:
            chunks.append(current)
            current, count = [], 0
        current.append(line)
        count += n
    if any(l.strip() for l in current):
        chunks.append(current)

    result: list[tuple[str, str]] = []
    for i, chunk in enumerate(chunks):
        context = ""
        if i > 0 and overlap_words > 0:
            tail: list[str] = []
            total = 0
            for line in reversed(chunks[i - 1]):
                total += len(line.split())
                tail.insert(0, line)
                if total >= overlap_words:
                    break
            context = "\n".join(tail).strip()
        result.append((context, "\n".join(chunk).strip()))
    return result


def merge_info(info: MeetingInfo, data: dict) -> None:
    for name in ("date", "location", "chair", "recorder", "called_to_order_time", "quorum"):
        value = _clean(data.get(name))
        if value and not getattr(info, name):
            setattr(info, name, value)
    adjourned = _clean(data.get("adjourned_time"))
    if adjourned:
        info.adjourned_time = adjourned  # the latest mention wins
    for name in ("present", "regrets", "guests"):
        values = [_clean(v) for v in (data.get(name) or []) if _clean(v)]
        setattr(info, name, merge_names(getattr(info, name), values))


_NOT_NAMES = {
    "motion", "action", "note", "notes", "chair", "speaker", "unknown", "agenda", "item",
    "decision", "resolved", "moved", "seconded", "vote", "result", "time", "date", "location",
    "present", "regrets", "absent", "guests", "minutes", "attendees", "re", "subject", "q", "a",
}


def detect_speakers(transcript: str) -> list[str]:
    """Find names used as speaker labels, e.g. 'Maria Lopez: Thanks everyone'."""
    pattern = re.compile(
        r"^\s*(?:\[?\(?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?\)?\]?\s*[-–]?\s*)?"
        r"([A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’.\-]*){0,3})\s*(?:\(.*?\))?\s*:"
    )
    counts: dict[str, int] = {}
    for line in transcript.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        name = match.group(1).strip()
        first = name.split()[0].lower()
        if first in _NOT_NAMES or re.match(r"speaker\s*\d", name, re.I):
            continue
        counts[name] = counts.get(name, 0) + 1
    return [name for name, n in counts.items() if n >= 2]


def merge_names(existing: list[str], new: list[str]) -> list[str]:
    result = list(existing)
    for name in new:
        name = name.strip()
        if not name or name.lower() in _NOT_NAMES:
            continue
        lower = name.lower()
        replaced = False
        for i, current in enumerate(result):
            cur = current.lower()
            if cur == lower or cur.startswith(lower + " ") or lower in cur.split():
                replaced = True  # already have this (or a fuller) name
                break
            if lower.startswith(cur + " ") or cur in lower.split():
                result[i] = name  # replace "Maria" with "Maria Lopez"
                replaced = True
                break
        if not replaced:
            result.append(name)
    return result


def _name_in(name: str, names: list[str]) -> bool:
    lower = name.lower()
    # Compare names without notes such as "(Executive Director)".
    names = [re.sub(r"\s*\(.*?\)", "", n) for n in names]
    return any(lower == n.lower() or lower in n.lower().split() or n.lower() in lower.split()
               for n in names)


def _clean(value) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    if value.lower() in {"", "none", "n/a", "na", "unknown", "not stated", "not mentioned", "null", "-"}:
        return ""
    return value


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def _add_content(section: Section, data: dict) -> None:
    section.key_points += [_clean(p) for p in data.get("key_points") or [] if _clean(p)]
    section.decisions += [_clean(d) for d in data.get("decisions") or [] if _clean(d)]
    for m in data.get("motions") or []:
        if isinstance(m, dict) and _clean(m.get("motion")):
            section.motions.append(Motion(
                text=_clean(m.get("motion")),
                moved_by=_clean(m.get("moved_by")),
                seconded_by=_clean(m.get("seconded_by")),
                result=_clean(m.get("result")) or "Unclear",
                vote_details=_clean(m.get("vote_details")),
            ))
    for a in data.get("action_items") or []:
        if isinstance(a, dict) and _clean(a.get("task")):
            section.action_items.append(ActionItem(
                task=_clean(a.get("task")), owner=_clean(a.get("owner")), due=_clean(a.get("due"))))


def _similar(a: str, b: str, threshold: float) -> bool:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio() >= threshold


def _dedupe(section: Section) -> None:
    """Excerpts overlap slightly, so the same item can be reported twice."""
    def dedupe_text(items: list[str], threshold=0.85) -> list[str]:
        out: list[str] = []
        for item in items:
            if not any(_similar(item, o, threshold) for o in out):
                out.append(item)
        return out

    section.key_points = dedupe_text(section.key_points)
    section.decisions = dedupe_text(section.decisions)

    motions: list[Motion] = []
    for m in section.motions:
        match = next((o for o in motions if _similar(m.text, o.text, 0.75)), None)
        if match is None:
            motions.append(m)
            continue
        # Keep the most complete version of a duplicated motion.
        for attr in ("moved_by", "seconded_by", "vote_details"):
            if not getattr(match, attr) and getattr(m, attr):
                setattr(match, attr, getattr(m, attr))
        if match.result == "Unclear" and m.result != "Unclear":
            match.result = m.result
    section.motions = motions

    actions: list[ActionItem] = []
    for a in section.action_items:
        match = next((o for o in actions if _similar(a.task, o.task, 0.75)), None)
        if match is None:
            actions.append(a)
        else:
            match.owner = match.owner or a.owner
            match.due = match.due or a.due
    section.action_items = actions
