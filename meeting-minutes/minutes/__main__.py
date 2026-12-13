"""Command-line use (optional):

    python -m minutes transcript.docx --agenda agenda.pdf --org "My Non-Profit" -o minutes.docx
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ollama_client import OllamaClient, OllamaError
from .pipeline import Settings, generate_minutes
from .readers import ReadError, read_document
from .writer import write_docx


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Turn a meeting transcript into formal minutes (.docx).")
    parser.add_argument("transcript", help="Transcript file (.txt, .docx or .pdf)")
    parser.add_argument("--agenda", help="Optional agenda file (.txt, .docx or .pdf)")
    parser.add_argument("-o", "--output", help="Output .docx file")
    parser.add_argument("--org", default="", help="Organization name")
    parser.add_argument("--meeting-type", default="Board of Directors")
    parser.add_argument("--date", default="", help="Meeting date (overrides the transcript)")
    parser.add_argument("--location", default="")
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--url", default="http://localhost:11434", help="Ollama address")
    parser.add_argument("--num-ctx", type=int, default=16384, help="Model context size in tokens")
    parser.add_argument("--chunk-words", type=int, default=1800)
    args = parser.parse_args(argv)

    try:
        transcript = read_document(args.transcript)
        agenda = read_document(args.agenda) if args.agenda else None
    except ReadError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    client = OllamaClient(args.url, args.model, num_ctx=args.num_ctx)
    settings = Settings(org_name=args.org, meeting_type=args.meeting_type, meeting_date=args.date,
                        location=args.location, chunk_words=args.chunk_words)
    output = Path(args.output) if args.output else Path(args.transcript).with_name(
        f"Minutes - {Path(args.transcript).stem}.docx")
    try:
        print(client.check())
        minutes = generate_minutes(client, transcript, agenda, settings,
                                   progress=lambda f, m: print(f"[{f:4.0%}] {m}"))
    except OllamaError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    write_docx(minutes, output)
    print(f"Saved: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
