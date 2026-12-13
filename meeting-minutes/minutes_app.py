"""Meeting Minutes Maker: a desktop window for turning a meeting transcript
(and an optional agenda) into formal non-profit minutes with a local Ollama model.

Run with:  python minutes_app.py
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from minutes.ollama_client import OllamaClient, OllamaError, RequestAborted
from minutes.pipeline import Cancelled, Settings, generate_minutes
from minutes.readers import ReadError, read_document
from minutes.writer import write_docx

SETTINGS_FILE = Path.home() / ".meeting_minutes_settings.json"
FILE_TYPES = [("Documents", "*.txt *.docx *.pdf *.md"), ("Word", "*.docx"), ("PDF", "*.pdf"),
              ("Text", "*.txt"), ("All files", "*.*")]
MEETING_TYPES = ["Board of Directors", "Annual General Meeting", "Special General Meeting",
                 "Executive Committee", "Finance Committee", "Governance Committee", "Committee"]
SAVED_FIELDS = ("org_name", "meeting_type", "model", "url", "num_ctx", "chunk_words", "last_folder")


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Meeting Minutes Maker")
        root.minsize(640, 560)

        self.vars = {
            "transcript": tk.StringVar(),
            "agenda": tk.StringVar(),
            "output": tk.StringVar(),
            "org_name": tk.StringVar(),
            "meeting_type": tk.StringVar(value="Board of Directors"),
            "date": tk.StringVar(),
            "location": tk.StringVar(),
            "model": tk.StringVar(value="qwen3:8b"),
            "url": tk.StringVar(value="http://localhost:11434"),
            "num_ctx": tk.StringVar(value="16384"),
            "chunk_words": tk.StringVar(value="1800"),
            "last_folder": tk.StringVar(value=str(Path.home())),
        }
        self._load_settings()
        self.messages: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.active_client: OllamaClient | None = None
        self.run_id = 0  # messages from a cancelled run are ignored
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(100, self._poll)

    # ------------------------------------------------------------------ layout
    def _build(self):
        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        files = ttk.LabelFrame(main, text="Files", padding=8)
        files.grid(row=0, column=0, columnspan=3, sticky="ew")
        files.columnconfigure(1, weight=1)
        self._file_row(files, 0, "Transcript:", "transcript", self._pick_transcript)
        self._file_row(files, 1, "Agenda (optional):", "agenda", self._pick_agenda, clearable=True)
        self._file_row(files, 2, "Save minutes as:", "output", self._pick_output)

        details = ttk.LabelFrame(main, text="Meeting details", padding=8)
        details.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        details.columnconfigure(1, weight=1)
        ttk.Label(details, text="Organization name:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(details, textvariable=self.vars["org_name"]).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Label(details, text="Meeting type:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Combobox(details, textvariable=self.vars["meeting_type"], values=MEETING_TYPES).grid(
            row=1, column=1, sticky="ew", **pad)
        ttk.Label(details, text="Meeting date (optional):").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(details, textvariable=self.vars["date"]).grid(row=2, column=1, sticky="ew", **pad)
        ttk.Label(details, text="Location (optional):").grid(row=3, column=0, sticky="w", **pad)
        ttk.Entry(details, textvariable=self.vars["location"]).grid(row=3, column=1, sticky="ew", **pad)
        ttk.Label(details, text="Leave date and location blank to take them from the transcript.",
                  foreground="#666").grid(row=4, column=0, columnspan=2, sticky="w", padx=8)

        adv = ttk.LabelFrame(main, text="Ollama settings", padding=8)
        adv.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        for col in (1, 3):
            adv.columnconfigure(col, weight=1)
        ttk.Label(adv, text="Model:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.vars["model"], width=18).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Label(adv, text="Address:").grid(row=0, column=2, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.vars["url"], width=24).grid(row=0, column=3, sticky="ew", **pad)
        ttk.Label(adv, text="Context size (tokens):").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.vars["num_ctx"], width=10).grid(row=1, column=1, sticky="w", **pad)
        ttk.Label(adv, text="Words per part:").grid(row=1, column=2, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.vars["chunk_words"], width=10).grid(row=1, column=3, sticky="w", **pad)
        ttk.Button(adv, text="Test connection", command=self._test_connection).grid(
            row=0, column=4, rowspan=2, sticky="ns", **pad)

        buttons = ttk.Frame(main)
        buttons.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(12, 4))
        self.generate_btn = ttk.Button(buttons, text="Generate minutes", command=self._start)
        self.generate_btn.pack(side="left")
        self.cancel_btn = ttk.Button(buttons, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=8)

        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.grid(row=4, column=0, columnspan=3, sticky="ew", pady=4)

        log_frame = ttk.Frame(main)
        log_frame.grid(row=5, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(5, weight=1)
        self.log = tk.Text(log_frame, height=9, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._log("Choose a transcript, optionally an agenda, then click 'Generate minutes'.")

    def _file_row(self, parent, row, label, key, command, clearable=False):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(parent, textvariable=self.vars[key]).grid(row=row, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(parent, text="Browse...", command=command).grid(row=row, column=2, padx=4, pady=4)
        if clearable:
            ttk.Button(parent, text="Clear", command=lambda: self.vars[key].set("")).grid(
                row=row, column=3, padx=4, pady=4)

    # ------------------------------------------------------------ file pickers
    def _pick_transcript(self):
        path = filedialog.askopenfilename(title="Choose the meeting transcript", filetypes=FILE_TYPES,
                                          initialdir=self.vars["last_folder"].get())
        if path:
            self.vars["transcript"].set(path)
            self.vars["last_folder"].set(str(Path(path).parent))
            if not self.vars["output"].get():
                self.vars["output"].set(str(Path(path).with_name(f"Minutes - {Path(path).stem}.docx")))

    def _pick_agenda(self):
        path = filedialog.askopenfilename(title="Choose the meeting agenda (optional)", filetypes=FILE_TYPES,
                                          initialdir=self.vars["last_folder"].get())
        if path:
            self.vars["agenda"].set(path)

    def _pick_output(self):
        path = filedialog.asksaveasfilename(title="Save minutes as", defaultextension=".docx",
                                            filetypes=[("Word document", "*.docx")],
                                            initialdir=self.vars["last_folder"].get(),
                                            initialfile=Path(self.vars["output"].get() or "Minutes.docx").name)
        if path:
            self.vars["output"].set(path)

    # ----------------------------------------------------------------- actions
    def _client(self) -> OllamaClient:
        return OllamaClient(self.vars["url"].get().strip(), self.vars["model"].get().strip(),
                            num_ctx=_int(self.vars["num_ctx"].get(), 16384))

    def _test_connection(self):
        try:
            messagebox.showinfo("Ollama", self._client().check())
        except OllamaError as exc:
            messagebox.showerror("Ollama", str(exc))

    def _start(self):
        transcript_path = self.vars["transcript"].get().strip()
        if not transcript_path:
            messagebox.showwarning("Missing transcript", "Please choose a transcript file.")
            return
        output = self.vars["output"].get().strip() or str(
            Path(transcript_path).with_name(f"Minutes - {Path(transcript_path).stem}.docx"))
        if not output.lower().endswith(".docx"):
            output += ".docx"
        self.vars["output"].set(output)
        self._save_settings()

        settings = Settings(
            org_name=self.vars["org_name"].get(),
            meeting_type=self.vars["meeting_type"].get(),
            meeting_date=self.vars["date"].get(),
            location=self.vars["location"].get(),
            chunk_words=max(300, _int(self.vars["chunk_words"].get(), 1800)),
        )
        # Each run gets its own cancel flag and client, so a cancelled run that is
        # still winding down cannot interfere with a new one.
        self.run_id += 1
        self.cancel_event = threading.Event()
        self.active_client = self._client()
        self.generate_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.progress["value"] = 0
        self.worker = threading.Thread(
            target=self._run, daemon=True,
            args=(self.run_id, self.cancel_event, transcript_path, self.vars["agenda"].get().strip(),
                  output, settings, self.active_client))
        self.worker.start()

    def _run(self, run_id, cancel_event, transcript_path, agenda_path, output, settings, client):
        def post(message):
            self.messages.put((run_id,) + message)

        try:
            post(("log", f"Reading {Path(transcript_path).name}..."))
            transcript = read_document(transcript_path)
            agenda = None
            if agenda_path:
                post(("log", f"Reading agenda {Path(agenda_path).name}..."))
                agenda = read_document(agenda_path)
            else:
                post(("log", "No agenda given: headings will be taken from the discussion."))
            post(("log", f"Transcript has about {len(transcript.split()):,} words."))
            post(("log", client.check()))
            minutes = generate_minutes(client, transcript, agenda, settings,
                                       progress=lambda f, m: post(("progress", f, m)),
                                       cancel=cancel_event)
            if cancel_event.is_set():
                raise Cancelled()
            path = write_docx(minutes, output)
            post(("done", str(path)))
        except (Cancelled, RequestAborted):
            post(("error", None))
        except (ReadError, OllamaError) as exc:
            post(("error", str(exc)))
        except PermissionError:
            post(("error", f"Could not save {output}. Is it open in Word? Close it and try again."))
        except Exception as exc:  # show anything unexpected instead of failing silently
            post(("error", f"Unexpected error: {exc!r}"))

    def _poll(self):
        try:
            while True:
                run_id, *message = self.messages.get_nowait()
                if run_id != self.run_id or self.active_client is None:
                    continue  # left over from a run that was cancelled
                kind = message[0]
                if kind == "log":
                    self._log(message[1])
                elif kind == "progress":
                    self.progress["value"] = message[1] * 100
                    self._log(message[2])
                elif kind == "done":
                    self._finish()
                    self.active_client = None
                    self._log(f"Saved: {message[1]}")
                    if messagebox.askyesno("Minutes ready",
                                           f"The draft minutes were saved to:\n{message[1]}\n\nOpen them now?"):
                        _open_file(message[1])
                elif kind == "error":
                    self._finish()
                    self.active_client = None
                    if message[1] is None:
                        self._log("Cancelled.")
                    else:
                        self._log("Error: " + message[1])
                        messagebox.showerror("Something went wrong", message[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _finish(self):
        self.generate_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")

    def _cancel(self):
        self.cancel_event.set()
        if self.active_client is not None:
            self.active_client.abort()  # stops the request Ollama is working on
        self.active_client = None
        self._finish()
        self.progress["value"] = 0
        self._log("Cancelled. You can start again.")

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------------------------------------------------------------- settings
    def _load_settings(self):
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key in SAVED_FIELDS:
            if key in data:
                self.vars[key].set(str(data[key]))

    def _save_settings(self):
        try:
            SETTINGS_FILE.write_text(json.dumps({k: self.vars[k].get() for k in SAVED_FIELDS}, indent=2),
                                     encoding="utf-8")
        except OSError:
            pass

    def _on_close(self):
        self._save_settings()
        self.cancel_event.set()
        if self.active_client is not None:
            self.active_client.abort()
        self.root.destroy()


def _int(value: str, default: int) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def _open_file(path: str):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", path], check=False)
        else:
            subprocess.run(["xdg-open", path], check=False)
    except OSError:
        pass


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
