"""Tests that run the whole program with a fake model, so no Ollama is needed.

Run with:  python -m pytest tests
"""

import sys
from pathlib import Path

import docx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from minutes import prompts  # noqa: E402
from minutes.pipeline import (Settings, detect_speakers, generate_minutes, merge_names,  # noqa: E402
                              split_into_chunks)
from minutes.readers import read_document  # noqa: E402
from minutes.writer import write_docx  # noqa: E402

EXAMPLES = ROOT / "examples"


class FakeClient:
    """Returns canned answers shaped like the model's, chosen by the schema requested."""

    model = "fake"

    def __init__(self, with_agenda: bool):
        self.with_agenda = with_agenda
        self.calls = []
        self.chunk_calls = 0

    def chat_json(self, system, user, schema):
        self.calls.append(schema)
        if schema is prompts.AGENDA_SCHEMA:
            return {"items": [
                {"number": "1", "title": "Call to Order and Land Acknowledgement"},
                {"number": "2", "title": "Approval of the Agenda"},
                {"number": "3", "title": "Approval of the Minutes of October 21, 2026"},
                {"number": "4", "title": "Reports"},
                {"number": "4.1", "title": "Treasurer's Report"},
                {"number": "4.2", "title": "Executive Director's Report"},
                {"number": "5", "title": "New Business"},
                {"number": "5.1", "title": "Holiday Hamper Program"},
                {"number": "5.2", "title": "Volunteer Recognition Event"},
                {"number": "6", "title": "Other Business"},
                {"number": "7", "title": "Adjournment"},
            ]}
        if schema is prompts.CHUNK_SCHEMA:
            self.chunk_calls += 1
            ref = (lambda n, t: n) if self.with_agenda else (lambda n, t: t)
            if self.chunk_calls == 1:
                return {
                    "meeting_info": {"date": "", "location": "", "chair": "Maria Lopez",
                                     "recorder": "Grace Chen", "called_to_order_time": "7:03 p.m.",
                                     "adjourned_time": "", "quorum": "Seven of nine directors present; quorum confirmed.",
                                     "present": ["Maria", "Priya Singh"], "regrets": ["Tom", "Aisha"],
                                     "guests": ["Daniel Okafor (Executive Director)"]},
                    "sections": [
                        {"agenda_item": ref("2", "Approval of the Agenda"), "key_points": [], "decisions": [],
                         "action_items": [],
                         "motions": [{"motion": "That the agenda be approved as presented",
                                      "moved_by": "Priya Singh", "seconded_by": "James Wilson",
                                      "result": "Carried", "vote_details": ""}]},
                        {"agenda_item": ref("4.1", "Treasurer's Report"),
                         "key_points": ["Operating account balance about $84,000 as of October 31",
                                        "Van fuel and repairs 30% over budget"],
                         "decisions": [], "motions": [],
                         "action_items": [{"task": "Bring delivery van replacement options",
                                           "owner": "Finance Committee", "due": "January meeting"}]},
                    ],
                }
            return {
                "meeting_info": {"date": "", "location": "", "chair": "", "recorder": "",
                                 "called_to_order_time": "", "adjourned_time": "8:14 p.m.", "quorum": "",
                                 "present": ["Kevin Brown"], "regrets": [], "guests": []},
                "sections": [
                    {"agenda_item": ref("4.1", "Treasurer report"),  # repeated from the overlap
                     "key_points": ["Van fuel and repairs were 30% over budget"], "decisions": [], "motions": [],
                     "action_items": [{"task": "Bring delivery van replacement options", "owner": "",
                                       "due": ""}]},
                    {"agenda_item": ref("5.1", "Holiday Hamper Program"),
                     "key_points": ["Staff proposed 450 hampers at about $27,000"],
                     "decisions": [],
                     "motions": [{"motion": "That the board approve the holiday hamper program for up to 450 "
                                            "hampers with a maximum $8,000 reserve draw",
                                  "moved_by": "Laura Tremblay", "seconded_by": "Kevin Brown",
                                  "result": "Carried", "vote_details": "6 in favour, 1 opposed"}],
                     "action_items": []},
                    {"agenda_item": "OTHER", "key_points": ["Board self-evaluation survey closes December 1"],
                     "decisions": [], "motions": [], "action_items": []},
                ],
            }
        if schema is prompts.CONSOLIDATE_SCHEMA:
            return {"headings": [{"title": "Treasurer's Report", "topic_numbers": [2]},
                                 {"title": "Approval of the Agenda", "topic_numbers": [1]}]}
        if schema is prompts.SUMMARY_SCHEMA:
            return {"paragraphs": ["The item was discussed."]}
        raise AssertionError("unexpected schema")


def _doc_text(path):
    d = docx.Document(str(path))
    text = [p.text for p in d.paragraphs]
    for table in d.tables:
        for row in table.rows:
            text.append(" | ".join(c.text for c in row.cells))
    return "\n".join(text)


def test_with_agenda(tmp_path):
    transcript = read_document(EXAMPLES / "sample_transcript.txt")
    agenda = read_document(EXAMPLES / "sample_agenda.txt")
    client = FakeClient(with_agenda=True)
    settings = Settings(org_name="Riverside Community Food Network", meeting_date="November 18, 2026",
                        chunk_words=500, overlap_words=60)
    minutes = generate_minutes(client, transcript, agenda, settings)

    assert minutes.used_agenda
    titles = [s.heading for s in minutes.sections]
    assert titles[0] == "1. Call to Order and Land Acknowledgement"
    assert "4.1 Treasurer's Report" in titles
    # "OTHER" content is filed under the agenda's own "Other Business" item.
    other = next(s for s in minutes.sections if s.title == "Other Business")
    assert other.key_points
    # Duplicate action item from the overlapping excerpt is merged.
    treasurer = next(s for s in minutes.sections if s.number == "4.1")
    assert len(treasurer.action_items) == 1
    assert minutes.info.adjourned_time == "8:14 p.m."
    assert "Maria Lopez" in minutes.info.present and "Maria" not in minutes.info.present
    assert "Kevin Brown" in minutes.info.present

    out = write_docx(minutes, tmp_path / "minutes.docx")
    text = _doc_text(out)
    assert "Minutes of the Board of Directors Meeting" in text
    assert "called to order at 7:03 p.m. by Maria Lopez" in text
    assert "MOTION: That the agenda be approved as presented." in text
    assert "CARRIED (6 in favour, 1 opposed)" in text
    assert "adjourned at 8:14 p.m." in text
    assert "Summary of Action Items" in text
    assert text.count("Call to Order") == 1  # not added twice


def test_without_agenda(tmp_path):
    transcript = read_document(EXAMPLES / "sample_transcript.txt")
    client = FakeClient(with_agenda=False)
    minutes = generate_minutes(client, transcript, None, Settings(chunk_words=500, overlap_words=60))
    assert not minutes.used_agenda
    titles = [s.title for s in minutes.sections]
    # Ordered by first appearance; topics the model left out of its grouping are kept.
    assert titles[:2] == ["Approval of the Agenda", "Treasurer's Report"]
    assert "Holiday Hamper Program" in titles
    out = write_docx(minutes, tmp_path / "minutes.docx")
    text = _doc_text(out)
    assert "1. Call to Order" in text
    assert "Adjournment" in text


def test_chunking_keeps_all_text():
    text = "\n".join(f"Speaker {i}: " + "word " * 50 for i in range(40))
    chunks = split_into_chunks(text, 300, 40)
    assert len(chunks) > 1
    assert chunks[0][0] == ""
    assert chunks[1][0]  # later chunks carry some previous context
    joined = "\n".join(excerpt for _, excerpt in chunks)
    assert joined.split() == text.split()


def test_speaker_detection_and_names():
    transcript = "Maria Lopez: hi\nMaria Lopez: again\n[00:01:02] Kevin Brown: x\nKevin Brown: y\nMotion: z\nMotion: q"
    assert detect_speakers(transcript) == ["Maria Lopez", "Kevin Brown"]
    assert merge_names(["Maria"], ["Maria Lopez", "Priya"]) == ["Maria Lopez", "Priya"]


def test_reads_docx(tmp_path):
    d = docx.Document()
    d.add_paragraph("1. Call to Order")
    d.add_paragraph("2. Approval of Agenda")
    path = tmp_path / "agenda.docx"
    d.save(str(path))
    assert "Approval of Agenda" in read_document(path)


def test_abort_stops_a_slow_request():
    """Pressing Cancel must stop a long Ollama request right away, not when it finishes."""
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import pytest

    from minutes.ollama_client import OllamaClient, RequestAborted

    class SlowHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            time.sleep(30)  # a model that takes a long time to answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = OllamaClient(f"http://127.0.0.1:{server.server_address[1]}")
    try:
        threading.Timer(0.5, client.abort).start()
        start = time.monotonic()
        with pytest.raises(RequestAborted):
            client.chat("system", "user")
        assert time.monotonic() - start < 5
        with pytest.raises(RequestAborted):  # later requests from this run stop too
            client.chat("system", "user")
    finally:
        server.shutdown()


def test_streaming_reply_and_activity():
    """Replies arrive in pieces; the client joins them and counts them for the status line."""
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from minutes.ollama_client import OllamaClient

    seen = {}

    class StreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["stream"] = request["stream"]
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for piece in ['{"para', 'graphs": ', '["Done."]}']:
                line = {"message": {"role": "assistant", "content": piece}, "done": False}
                self.wfile.write((json.dumps(line) + "\n").encode())
                self.wfile.flush()
                time.sleep(0.2)
            self.wfile.write(b'{"message": {"role": "assistant", "content": ""}, "done": true}\n')

    server = ThreadingHTTPServer(("127.0.0.1", 0), StreamHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = OllamaClient(f"http://127.0.0.1:{server.server_address[1]}")
    snapshots = []
    poller = threading.Timer(0.3, lambda: snapshots.append(client.activity()))
    poller.start()
    try:
        assert client.chat_json("system", "user", {"type": "object"}) == {"paragraphs": ["Done."]}
        assert seen["stream"] is True
        assert snapshots and snapshots[0].request_started is not None and snapshots[0].tokens >= 1
        assert client.activity().request_started is None  # nothing in progress afterwards
    finally:
        server.shutdown()
