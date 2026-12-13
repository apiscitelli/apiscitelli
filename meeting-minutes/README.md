# Meeting Minutes Maker

A desktop program that turns a meeting transcript into **formal non-profit board minutes** in Word (.docx), using **your own computer's Ollama model** (default: `qwen3:8b`). Nothing is sent to the internet: the transcript stays on your computer.

- **Input:** a transcript (.txt, .docx or .pdf) and, optionally, the agenda (.txt, .docx or .pdf).
- **With an agenda:** the agenda items (including sub-items like 4.1, 4.2) become the headings, and everything discussed is filed under the right item. Items that weren't discussed are marked as such, and anything off-agenda goes under *Other Business*.
- **Without an agenda:** the program picks out the topics and gives them formal headings (e.g. *Approval of the Agenda*, *Treasurer's Report*).
- **Output:** a Word document with attendance (present, regrets, guests, chair, recording secretary, quorum), call to order, a short discussion summary per item, each **motion** (mover, seconder, CARRIED/DEFEATED, vote counts), action items, adjournment, a summary table of action items, and signature lines for approval.

Anything the transcript doesn't make clear (e.g. who seconded a motion) is written as **[to be confirmed]** and highlighted in yellow, so you can fill it in before the minutes are approved.

## One-time setup

1. **Ollama** – install it from ollama.com if you haven't, then open a terminal / Command Prompt and run:
   ```
   ollama pull qwen3:8b
   ```
2. **Python 3.10 or newer** – from python.org.
   On Windows, tick **"Add python.exe to PATH"** during installation.
3. **Download this folder** (`meeting-minutes`) to your computer.

## Running it

- **Windows:** double-click `run_windows.bat`.
- **Mac:** double-click `run_mac.command` (the first time, you may need to right-click → *Open*).

The first start takes a minute to install two small libraries (`python-docx`, `pypdf`). After that it opens straight away.

In the window:

1. Click **Browse…** next to *Transcript* and choose the file.
2. Optionally choose the *Agenda*.
3. Fill in the organization name and meeting type (these are remembered for next time). Date and location are optional: if blank, they're taken from the transcript.
   To add, remove or reorder meeting types, click **Edit list…** next to *Meeting type*. You can also just type a meeting type that isn't in the list.
4. Click **Generate minutes**. Progress shows in the window; when finished you'll be asked whether to open the document.

When the minutes are saved, the transcript, agenda, save location, date and location are cleared, ready for the next meeting. The minutes are saved next to the transcript as *Minutes - (transcript name).docx*; an existing file is never overwritten (a number is added instead).

A one-hour meeting usually takes a few minutes, depending on your computer.

### Is it still working?

While it runs, the line under the progress bar shows the time elapsed and the current step. To also see what the model is doing, tick **Show model activity** (next to Cancel):

- **"Waiting for the model to start answering"**: the model is reading the text. The first step also loads the model into memory, which can take a minute or two.
- **"The model is writing its answer: 350 pieces of text so far (12.4 per second)"**: it is working. The number keeps going up.
- If the speed is below about 2 per second, the model is probably running on your processor rather than your graphics card. Lowering **Context size** to 8192 often helps. To check, run `ollama ps` in a terminal while it is working: the PROCESSOR column shows how much is on the GPU.
- An **orange message** always appears, even with the box unticked, if Ollama has gone quiet for several minutes and may be stuck. Click **Cancel** and try again.

**Cancel** stops the model straight away, and you can start again immediately.

## Settings (bottom of the window)

| Setting | Default | When to change it |
|---|---|---|
| Model | `qwen3:8b` | Any other Ollama model you've pulled |
| Address | `http://localhost:11434` | Only if Ollama runs on another computer |
| Context size | `16384` | Lower to `8192` if your computer runs out of memory; raise if you have plenty |
| Words per part | `1800` | Long transcripts are read in parts of this many words. Smaller parts = more detail but slower. Keep it well below the context size (roughly 1 word ≈ 1.4 tokens). |

**Test connection** checks that Ollama is running and the model is installed.

## Tips for best results

- Transcripts with **speaker names** (e.g. `Maria Lopez: I move that…`) give much better results: the program can tell who moved and seconded motions, and who was present.
- If the chair says the time ("we're starting at 7:03"), quorum, regrets and the adjournment time out loud, those will be picked up.
- The minutes are always a **draft**: review them, especially motions and names, before circulating.

## How it works

1. If there is an agenda, the model lists its items.
2. The transcript is split into parts (with a little overlap so nothing is lost at the joins).
3. For each part, the model extracts attendance, discussion points, motions, decisions and action items, filed under an agenda item. Ollama's structured output (JSON schema) keeps the 8B model's answers in a fixed format.
4. Duplicates from the overlaps are merged; without an agenda, similar topic names are combined.
5. The model writes a short, formal, past-tense summary for each item, and the Word document is built.

qwen3's "thinking" mode is turned off, because it is much slower and doesn't help with this task.

## Command line (optional)

```
python -m minutes transcript.docx --agenda agenda.pdf --org "My Non-Profit" -o "Minutes.docx"
```

Run `python -m minutes --help` for all options.

## Try it with the example

`examples/` has a sample agenda and transcript of a fictional food-bank board meeting, so you can test the program before using real meetings.

## Tests

```
pip install pytest
python -m pytest tests
```

The tests use a stand-in for the model, so they run without Ollama.
