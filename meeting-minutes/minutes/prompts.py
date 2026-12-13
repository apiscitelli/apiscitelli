"""Prompts and JSON schemas sent to the model.

The model is small (8B), so each request does one narrow job, and every
reply is forced into a JSON structure by Ollama's `format` option.
"""

SYSTEM = (
    "You are an experienced recording secretary for a Canadian non-profit organization. "
    "You prepare accurate, neutral, formal meeting minutes. "
    "Minutes record what was decided and the key points of discussion, not a word-for-word account. "
    "Write in the past tense and the third person. Never invent names, numbers, dates, motions or votes: "
    "use only what the source text supports. If something is unclear, leave it empty."
)

# --------------------------------------------------------------------- agenda
AGENDA_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "string"},
                    "title": {"type": "string"},
                },
                "required": ["number", "title"],
            },
        }
    },
    "required": ["items"],
}


def agenda_prompt(agenda_text: str) -> str:
    return (
        "Below is a meeting agenda. List every agenda item in order, including sub-items.\n"
        "- number: the item's number exactly as written (for example '1', '4', '4.2', 'a'). "
        "If the agenda has no numbers, use an empty string.\n"
        "- title: the item's short title only, without times, presenter names or descriptions.\n"
        "Ignore the agenda's header (organization name, date, location, Zoom links).\n\n"
        f"AGENDA:\n{agenda_text}"
    )


# ------------------------------------------------------------ chunk extraction
_STR = {"type": "string"}
_STR_LIST = {"type": "array", "items": {"type": "string"}}

CHUNK_SCHEMA = {
    "type": "object",
    "properties": {
        "meeting_info": {
            "type": "object",
            "properties": {
                "date": _STR,
                "location": _STR,
                "chair": _STR,
                "recorder": _STR,
                "called_to_order_time": _STR,
                "adjourned_time": _STR,
                "quorum": _STR,
                "present": _STR_LIST,
                "regrets": _STR_LIST,
                "guests": _STR_LIST,
            },
            "required": [
                "date", "location", "chair", "recorder", "called_to_order_time",
                "adjourned_time", "quorum", "present", "regrets", "guests",
            ],
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "agenda_item": _STR,
                    "key_points": _STR_LIST,
                    "motions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "motion": _STR,
                                "moved_by": _STR,
                                "seconded_by": _STR,
                                "result": {
                                    "type": "string",
                                    "enum": ["Carried", "Carried unanimously", "Defeated",
                                             "Tabled", "Withdrawn", "Deferred", "Unclear"],
                                },
                                "vote_details": _STR,
                            },
                            "required": ["motion", "moved_by", "seconded_by", "result", "vote_details"],
                        },
                    },
                    "decisions": _STR_LIST,
                    "action_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"task": _STR, "owner": _STR, "due": _STR},
                            "required": ["task", "owner", "due"],
                        },
                    },
                },
                "required": ["agenda_item", "key_points", "motions", "decisions", "action_items"],
            },
        },
    },
    "required": ["meeting_info", "sections"],
}

_EXTRACTION_RULES = """\
Extract the following from the TRANSCRIPT EXCERPT only.

meeting_info (leave a field empty, or the list empty, if this excerpt does not state it):
- date, location, chair (who chaired), recorder (who took minutes)
- called_to_order_time and adjourned_time, only if said (for example "7:02 p.m.")
- quorum: what was said about quorum, if anything
- present: people who spoke or were stated to be present. regrets: people stated as absent/sending regrets.
  guests: non-members or presenters identified as guests or staff.

sections: one entry per {unit} discussed in this excerpt, in the order discussed.
- key_points: short, factual bullet points of the discussion (reports given, figures quoted,
  concerns raised, options considered). Attribute points to people only when it matters.
  Leave out small talk, technical problems, and repetition.
- motions: every formal motion. Write the motion text in the form "That ..." when possible.
  moved_by and seconded_by: names if stated, otherwise empty. result: the outcome if stated,
  otherwise "Unclear". vote_details: counts or abstentions if stated.
- decisions: agreements reached without a formal motion (for example consensus or direction to staff).
- action_items: tasks someone agreed to do. owner = the person or committee responsible, due = deadline if stated.
"""


def chunk_prompt_with_agenda(agenda_list: str, previous_item: str, context: str, excerpt: str) -> str:
    rules = _EXTRACTION_RULES.format(unit="agenda item")
    return (
        f"The meeting followed this agenda:\n{agenda_list}\n\n"
        "For each section, set agenda_item to the NUMBER of the matching agenda item from the list above "
        "(for example \"4.2\"). If the discussion does not fit any item, use \"OTHER\".\n"
        f"When the previous excerpt ended, the meeting was on agenda item: {previous_item or 'not started yet'}.\n\n"
        f"{rules}\n"
        + (f"PREVIOUS CONTEXT (already processed; use it only to understand the excerpt, do not extract from it):\n{context}\n\n" if context else "")
        + f"TRANSCRIPT EXCERPT:\n{excerpt}"
    )


def chunk_prompt_no_agenda(previous_topic: str, context: str, excerpt: str) -> str:
    rules = _EXTRACTION_RULES.format(unit="topic")
    return (
        "There is no written agenda. For each section, set agenda_item to a short, formal heading for the topic "
        "(2 to 6 words). Use standard board-minute headings where they fit, such as \"Approval of the Agenda\", "
        "\"Approval of Previous Minutes\", \"Treasurer's Report\", \"Executive Director's Report\", "
        "\"Committee Reports\", \"New Business\", \"Other Business\", \"Next Meeting\".\n"
        f"When the previous excerpt ended, the meeting was discussing: {previous_topic or 'not started yet'}. "
        "If the excerpt continues that topic, use the same heading.\n\n"
        f"{rules}\n"
        + (f"PREVIOUS CONTEXT (already processed; use it only to understand the excerpt, do not extract from it):\n{context}\n\n" if context else "")
        + f"TRANSCRIPT EXCERPT:\n{excerpt}"
    )


# ---------------------------------------------------- topic consolidation
CONSOLIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "headings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": _STR,
                    "topic_numbers": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["title", "topic_numbers"],
            },
        }
    },
    "required": ["headings"],
}


def consolidate_prompt(numbered_topics: str) -> str:
    return (
        "These topic headings were noted, in order, while reading a long meeting transcript in parts. "
        "Several may be the same topic under slightly different names.\n"
        "Group them into a final list of headings for formal non-profit board minutes, in the order the topics "
        "were first discussed. Give each group a short formal title and list the topic numbers it contains. "
        "Every topic number must appear in exactly one group. Only merge topics that are clearly the same subject.\n\n"
        f"TOPICS:\n{numbered_topics}"
    )


# ------------------------------------------------------------ section summary
SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"paragraphs": _STR_LIST},
    "required": ["paragraphs"],
}


def summary_prompt(heading: str, notes: str) -> str:
    return (
        f"Write the discussion summary for the agenda item \"{heading}\" in formal non-profit board minutes.\n"
        "- Use 1 to 3 short paragraphs, past tense, third person, neutral tone.\n"
        "- Summarize the key points; do not write a word-for-word account.\n"
        "- Do NOT restate the motions or the action items; they are listed separately.\n"
        "- Use only the facts in the notes. Do not add anything.\n\n"
        f"NOTES:\n{notes}"
    )
