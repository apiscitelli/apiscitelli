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
import time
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
# How long Ollama may stay silent before we warn that it might be stuck.
STALL_BEFORE_FIRST_WORD = 300  # seconds (loading a model on a slow computer takes a while)
STALL_WHILE_WRITING = 120  # seconds
SLOW_SPEED = 2.0  # tokens per second
SAVED_FIELDS = ("org_name", "meeting_type", "model", "url", "num_ctx", "chunk_words", "last_folder",
                "show_activity")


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
            "show_activity": tk.BooleanVar(value=False),
        }
        self.meeting_types = list(MEETING_TYPES)  # replaced by the saved list, if any
        self.output_chosen = False  # True once the user picks the save location themselves
        self._load_settings()
        self.messages: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.active_client: OllamaClient | None = None
        self.run_id = 0  # messages from a cancelled run are ignored
        self.run_started: float | None = None
        self.current_step = ""
        self.ticks = 0
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(100, self._poll)
        root.after(500, self._tick)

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
        self._file_row(files, 1, "Agenda (optional):", "agenda", self._pick_agenda)
        self._file_row(files, 2, "Save minutes as:", "output", self._pick_output)

        details = ttk.LabelFrame(main, text="Meeting details", padding=8)
        details.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        details.columnconfigure(1, weight=1)
        ttk.Label(details, text="Organization name:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(details, textvariable=self.vars["org_name"]).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Label(details, text="Meeting type:").grid(row=1, column=0, sticky="w", **pad)
        type_row = ttk.Frame(details)
        type_row.grid(row=1, column=1, sticky="ew", **pad)
        type_row.columnconfigure(0, weight=1)
        self.type_box = ttk.Combobox(type_row, textvariable=self.vars["meeting_type"], values=self.meeting_types)
        self.type_box.grid(row=0, column=0, sticky="ew")
        ttk.Button(type_row, text="Edit list...", command=self._edit_meeting_types).grid(
            row=0, column=1, padx=(6, 0))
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
        ttk.Checkbutton(buttons, text="Show model activity", variable=self.vars["show_activity"],
                        command=lambda: self._tick(reschedule=False)).pack(side="right")

        self.progress = ttk.Progressbar(main, mode="determinate", maximum=100)
        self.progress.grid(row=4, column=0, columnspan=3, sticky="ew", pady=4)

        status_frame = ttk.Frame(main)
        status_frame.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 6))
        status_frame.columnconfigure(0, weight=1)
        self.status = tk.Label(status_frame, text="Ready.", anchor="w", justify="left",
                               font=("TkDefaultFont", 10, "bold"))
        self.status.grid(row=0, column=0, sticky="ew")
        # Details of what the model is doing: shown only when "Show model activity" is ticked,
        # or when there is a warning (Ollama may be stuck).
        self.detail = tk.Label(status_frame, text="", anchor="nw", justify="left", fg="#555555",
                               height=2)  # fixed height so the log box below does not jump
        self.detail.grid(row=1, column=0, sticky="ew")
        self.detail.grid_remove()
        status_frame.bind("<Configure>", lambda e: (self.status.configure(wraplength=e.width),
                                                     self.detail.configure(wraplength=e.width)))

        log_frame = ttk.Frame(main)
        log_frame.grid(row=6, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(6, weight=1)
        self.log = tk.Text(log_frame, height=9, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._log("Choose a transcript, optionally an agenda, then click 'Generate minutes'.")

    def _file_row(self, parent, row, label, key, command):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(parent, textvariable=self.vars[key]).grid(row=row, column=1, sticky="ew", padx=4, pady=4)
        ttk.Button(parent, text="Browse...", command=command).grid(row=row, column=2, padx=4, pady=4)

    # ------------------------------------------------------------ file pickers
    def _pick_transcript(self):
        path = filedialog.askopenfilename(title="Choose the meeting transcript", filetypes=FILE_TYPES,
                                          initialdir=self.vars["last_folder"].get())
        if path:
            self.vars["transcript"].set(path)
            self.vars["last_folder"].set(str(Path(path).parent))
            if not self.output_chosen or not self.vars["output"].get():
                self.vars["output"].set(_default_output(path))
                self.output_chosen = False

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
            self.output_chosen = True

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
        output = self.vars["output"].get().strip() or _default_output(transcript_path)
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
        self.run_started = time.monotonic()
        self.current_step = "Starting..."
        self._tick(reschedule=False)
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
                    if not message[2].lstrip().startswith("Warning"):
                        self.current_step = message[2].strip()
                elif kind == "done":
                    self._finish(f"Finished in {_clock(time.monotonic() - self.run_started)}.", "#1a7f37")
                    self.active_client = None
                    self._log(f"Saved: {message[1]}")
                    self._clear_meeting_fields()
                    self._log("Ready for the next meeting: choose another transcript.")
                    if messagebox.askyesno("Minutes ready",
                                           f"The draft minutes were saved to:\n{message[1]}\n\nOpen them now?"):
                        _open_file(message[1])
                elif kind == "error":
                    self._finish("Cancelled." if message[1] is None else "Stopped because of an error.",
                                 "#555555" if message[1] is None else "#c00000")
                    self.active_client = None
                    if message[1] is None:
                        self._log("Cancelled.")
                    else:
                        self._log("Error: " + message[1])
                        messagebox.showerror("Something went wrong", message[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _finish(self, status: str = "Ready.", color: str = "#000000"):
        self.generate_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self.run_started = None
        self.status.configure(text=status, fg=color)
        self.detail.configure(text="", fg="#555555")
        self.detail.grid_remove()

    def _tick(self, reschedule: bool = True):
        """Every half second, show that the program is alive and what the model is doing."""
        if reschedule:
            self.root.after(500, self._tick)
        if self.run_started is None:
            return
        self.ticks += 1
        now = time.monotonic()
        dots = "." * (self.ticks % 4)
        self.status.configure(
            text=f"Working{dots:<3}   {_clock(now - self.run_started)} elapsed   |   {self.current_step}",
            fg="#1f3a5f")

        client = self.active_client
        activity = client.activity() if client is not None else None
        detail, color = "", "#555555"
        if activity is None or activity.request_started is None:
            detail = "Preparing the next step..."
        elif activity.first_token_at is None:
            waited = now - activity.request_started
            detail = (f"Waiting for the model to start answering ({_clock(waited)}). "
                      "It is reading the text; the first step also loads the model into memory, "
                      "which can take a minute or two.")
            if waited > STALL_BEFORE_FIRST_WORD:
                detail = (f"No answer from Ollama for {_clock(waited)}. It may be stuck, or your computer may "
                          "be very slow with this model. You can click Cancel and try a smaller "
                          "'Context size' (e.g. 8192) and 'Words per part' (e.g. 1000).")
                color = "#b35900"
        else:
            writing_for = max(activity.last_token_at - activity.first_token_at, 0.001)
            speed = activity.tokens / writing_for if activity.tokens > 5 else 0
            silent = now - activity.last_token_at
            detail = f"The model is writing its answer: {activity.tokens:,} pieces of text so far"
            detail += f" ({speed:.1f} per second)." if speed else "."
            if speed and speed < SLOW_SPEED:
                detail += (" That is slow: the model may be running on your processor instead of your "
                           "graphics card. A smaller 'Context size' can help.")
            if silent > STALL_WHILE_WRITING:
                detail = (f"Ollama has not written anything for {_clock(silent)}. It may be stuck. "
                          "You can click Cancel and try again.")
                color = "#b35900"
        self.detail.configure(text=detail, fg=color)
        warning = color != "#555555"
        if self.vars["show_activity"].get() or warning:
            self.detail.grid()
        else:
            self.detail.grid_remove()

    def _clear_meeting_fields(self):
        """After minutes are saved, empty everything specific to that meeting so the next
        one starts fresh. Organization name, meeting type and settings are kept."""
        for key in ("transcript", "agenda", "output", "date", "location"):
            self.vars[key].set("")
        self.output_chosen = False

    def _edit_meeting_types(self):
        """A small window for adding, removing and reordering meeting types."""
        win = tk.Toplevel(self.root)
        win.title("Meeting types")
        win.transient(self.root)
        win.resizable(False, False)
        frame = ttk.Frame(win, padding=12)
        frame.pack(fill="both", expand=True)

        listbox = tk.Listbox(frame, height=10, width=36, exportselection=False)
        listbox.grid(row=0, column=0, rowspan=5, sticky="nsew")
        for name in self.meeting_types:
            listbox.insert("end", name)

        new_name = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=new_name, width=36)
        entry.grid(row=5, column=0, sticky="ew", pady=(8, 0))

        def save():
            self.meeting_types = list(listbox.get(0, "end"))
            self.type_box.configure(values=self.meeting_types)
            self._save_settings()

        def add(_event=None):
            name = new_name.get().strip()
            if not name:
                return
            if name.lower() in (n.lower() for n in listbox.get(0, "end")):
                messagebox.showinfo("Meeting types", f"'{name}' is already in the list.", parent=win)
                return
            listbox.insert("end", name)
            listbox.selection_clear(0, "end")
            listbox.selection_set("end")
            listbox.see("end")
            new_name.set("")
            save()

        def remove():
            selected = listbox.curselection()
            if selected:
                listbox.delete(selected[0])
                save()

        def move(step):
            selected = listbox.curselection()
            if not selected:
                return
            i = selected[0]
            j = i + step
            if 0 <= j < listbox.size():
                name = listbox.get(i)
                listbox.delete(i)
                listbox.insert(j, name)
                listbox.selection_set(j)
                save()

        def restore():
            if messagebox.askyesno("Meeting types", "Replace the list with the original meeting types?",
                                   parent=win):
                listbox.delete(0, "end")
                for name in MEETING_TYPES:
                    listbox.insert("end", name)
                save()

        entry.bind("<Return>", add)
        ttk.Button(frame, text="Add", command=add).grid(row=5, column=1, sticky="ew", padx=(8, 0), pady=(8, 0))
        ttk.Button(frame, text="Remove", command=remove).grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(frame, text="Move up", command=lambda: move(-1)).grid(row=1, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(frame, text="Move down", command=lambda: move(1)).grid(row=2, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(frame, text="Restore defaults", command=restore).grid(row=3, column=1, sticky="new",
                                                                        padx=(8, 0))
        ttk.Label(frame, text="Type a new meeting type above and click Add.", foreground="#666").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(frame, text="Done", command=win.destroy).grid(row=7, column=1, sticky="e", pady=(10, 0))
        entry.focus_set()
        win.grab_set()

    def _cancel(self):
        self.cancel_event.set()
        if self.active_client is not None:
            self.active_client.abort()  # stops the request Ollama is working on
        self.active_client = None
        self._finish("Cancelled.", "#555555")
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
        types = data.get("meeting_types")
        if isinstance(types, list) and all(isinstance(t, str) for t in types):
            self.meeting_types = [t for t in types if t.strip()]
        for key in SAVED_FIELDS:
            if key in data:
                value = data[key]
                self.vars[key].set(value if isinstance(value, bool) else str(value))

    def _save_settings(self):
        try:
            data = {k: self.vars[k].get() for k in SAVED_FIELDS}
            data["meeting_types"] = self.meeting_types
            SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _on_close(self):
        self._save_settings()
        self.cancel_event.set()
        if self.active_client is not None:
            self.active_client.abort()
        self.root.destroy()


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def _default_output(transcript_path: str) -> str:
    """'Minutes - <transcript name>.docx' next to the transcript, without overwriting an existing file."""
    transcript = Path(transcript_path)
    candidate = transcript.with_name(f"Minutes - {transcript.stem}.docx")
    number = 2
    while candidate.exists():
        candidate = transcript.with_name(f"Minutes - {transcript.stem} ({number}).docx")
        number += 1
    return str(candidate)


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
