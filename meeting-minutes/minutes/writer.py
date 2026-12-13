"""Write formal non-profit meeting minutes to a Word (.docx) file."""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.shared import Inches, Pt, RGBColor

from .pipeline import Minutes, Motion, Section, is_adjournment, is_call_to_order

TBC = "[to be confirmed]"
GREY = RGBColor(0x59, 0x59, 0x59)


def write_docx(minutes: Minutes, path: str | Path) -> Path:
    path = Path(path)
    doc = Document()
    _base_styles(doc)

    # ---------------------------------------------------------------- header
    draft = doc.add_paragraph()
    draft.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = draft.add_run("DRAFT – for review and approval")
    run.bold = True
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0xC0, 0x00, 0x00)

    if minutes.org_name:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(minutes.org_name)
        r.bold = True
        r.font.size = Pt(16)

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(f"Minutes of the {minutes.meeting_type} Meeting")
    r.bold = True
    r.font.size = Pt(14)

    info = minutes.info
    for line in (info.date or "Date: " + TBC, info.location):
        if line:
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _add_text(p, line)
    doc.add_paragraph()

    # ------------------------------------------------------------ attendance
    _labelled(doc, "Present", ", ".join(info.present) or TBC)
    _labelled(doc, "Regrets", ", ".join(info.regrets) or "None recorded")
    if info.guests:
        _labelled(doc, "Also present", ", ".join(info.guests))
    _labelled(doc, "Chair", info.chair or TBC)
    _labelled(doc, "Recording Secretary", info.recorder or TBC)
    if info.quorum:
        _labelled(doc, "Quorum", info.quorum)

    # -------------------------------------------------------------- sections
    sections = list(minutes.sections)
    numbered_by_us = not minutes.used_agenda

    call_sentence = _call_to_order_sentence(minutes)
    adjourn_sentence = (
        _end(f"The meeting was adjourned at {info.adjourned_time}")
        if info.adjourned_time else f"The meeting was adjourned at {TBC}."
    )

    # An agenda may open with e.g. a land acknowledgement before the call to order.
    if not any(is_call_to_order(s.title) for s in sections[:3]):
        sections.insert(0, Section(number="", title="Call to Order"))
    if not any(is_adjournment(s.title) for s in sections):
        sections.append(Section(number="", title="Adjournment"))
    if numbered_by_us:
        for i, section in enumerate(sections, start=1):
            section.number = str(i)

    call_done = adjourn_done = False
    for index, section in enumerate(sections):
        following = sections[index + 1] if index + 1 < len(sections) else None
        has_sub_items = bool(section.number and following is not None
                             and following.number.startswith(section.number + "."))
        level = 1 if section.number.count(".") == 0 else 2
        doc.add_heading(section.heading, level=level)
        if is_call_to_order(section.title) and not call_done:
            _add_text(doc.add_paragraph(), call_sentence)
            call_done = True
        _write_section_body(doc, section)
        if is_adjournment(section.title) and not adjourn_done:
            _add_text(doc.add_paragraph(), adjourn_sentence)
            adjourn_done = True
        elif not section.has_content() and not is_call_to_order(section.title) and not has_sub_items:
            p = doc.add_paragraph()
            r = p.add_run("No discussion of this item was recorded in the transcript.")
            r.italic = True
            r.font.color.rgb = GREY

    # ------------------------------------------------- action items summary
    actions = minutes.all_action_items()
    if actions:
        doc.add_heading("Summary of Action Items", level=1)
        table = doc.add_table(rows=1, cols=5)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for cell, label in zip(table.rows[0].cells, ("#", "Action", "Responsible", "Due", "Agenda item")):
            cell.text = ""
            cell.paragraphs[0].add_run(label).bold = True
        for i, item in enumerate(actions, start=1):
            row = table.add_row().cells
            row[0].text = str(i)
            row[1].text = item.task
            _add_text(row[2].paragraphs[0], item.owner or TBC)
            row[3].text = item.due or "—"
            row[4].text = item.section
        widths = (Inches(0.35), Inches(2.9), Inches(1.3), Inches(0.9), Inches(1.4))
        table.autofit = False
        for column, width in zip(table.columns, widths):
            column.width = width
        for row in table.rows:
            for cell, width in zip(row.cells, widths):
                cell.width = width

    # -------------------------------------------------------------- approval
    doc.add_paragraph()
    doc.add_paragraph()
    table = doc.add_table(rows=3, cols=2)
    labels = (("______________________________", "______________________________"),
              ("Chair", "Recording Secretary"),
              ("Date: ________________", "Date: ________________"))
    for row, (left, right) in zip(table.rows, labels):
        row.cells[0].text = left
        row.cells[1].text = right

    footer = doc.sections[0].footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = footer.add_run(
        "Draft minutes prepared with AI assistance from the meeting transcript. "
        "Please review for accuracy before approval."
    )
    r.font.size = Pt(8)
    r.font.color.rgb = GREY

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


# -------------------------------------------------------------------- helpers
def _base_styles(doc: Document) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    for name, size in (("Heading 1", 13), ("Heading 2", 11.5)):
        style = doc.styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0x1F, 0x3A, 0x5F)
    for section in doc.sections:
        section.left_margin = section.right_margin = Inches(1)
        section.top_margin = section.bottom_margin = Inches(0.9)


def _add_text(paragraph, text: str, bold: bool = False):
    """Add text, highlighting any [placeholder] in yellow so it is easy to spot and fix."""
    for part in re.split(r"(\[[^\]]+\])", text):
        if not part:
            continue
        run = paragraph.add_run(part)
        run.bold = bold
        if part.startswith("[") and part.endswith("]"):
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    return paragraph


def _labelled(doc: Document, label: str, value: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    p.add_run(f"{label}: ").bold = True
    _add_text(p, value)


def _call_to_order_sentence(minutes: Minutes) -> str:
    info = minutes.info
    time = info.called_to_order_time or TBC
    sentence = f"The meeting was called to order at {time}"
    if info.chair:
        sentence += f" by {info.chair}, Chair"
    return _end(sentence)


def _end(sentence: str) -> str:
    """Finish a sentence with one period (times like '8:14 p.m.' already end in one)."""
    return sentence if sentence.endswith(".") else sentence + "."


def _write_section_body(doc: Document, section: Section) -> None:
    for text in section.paragraphs:
        doc.add_paragraph(text)
    for motion in section.motions:
        _write_motion(doc, motion)
    if section.decisions and not section.paragraphs:
        for decision in section.decisions:
            doc.add_paragraph(decision, style="List Bullet")
    for item in section.action_items:
        p = doc.add_paragraph()
        p.paragraph_format.left_indent = Inches(0.4)
        p.add_run("ACTION: ").bold = True
        detail = item.task
        if item.owner:
            detail += f" – {item.owner}"
        if item.due:
            detail += f" (by {item.due})"
        _add_text(p, detail)


def _write_motion(doc: Document, motion: Motion) -> None:
    indent = Inches(0.4)
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = indent
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.keep_with_next = True
    p.add_run("MOTION: ").bold = True
    text = motion.text.strip()
    if not text.endswith((".", "?", "!")):
        text += "."
    p.add_run(text)

    p = doc.add_paragraph()
    p.paragraph_format.left_indent = indent
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.keep_with_next = True
    _add_text(p, f"Moved by: {motion.moved_by or TBC}    Seconded by: {motion.seconded_by or TBC}")

    p = doc.add_paragraph()
    p.paragraph_format.left_indent = indent
    result = motion.result if motion.result and motion.result != "Unclear" else "[Result to be confirmed]"
    _add_text(p, result.upper() if not result.startswith("[") else result, bold=True)
    if motion.vote_details:
        p.add_run(f" ({motion.vote_details})")
