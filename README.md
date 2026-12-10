# combineCopy

combineCopy is a tool that helps you copy large repositories directly into LLM chat interfaces.

It also allows for full agentic workloads without the use of an API, using chat interfaces such as [claude.ai](https://claude.ai/), [Gemini](https://gemini.google.com/) or [AI Studio](https://aistudio.google.com/).

This tool was originally created as a means for me to give large file contexts to LLMs so that they could find a bug, which I would then fix manually.

However, through upgrading and refining it, I have given the tool the ability to edit files, divide tasks between sub-agents, and request more files than its context provides.
How to install the tool can be found under [Installation](#installation), and a full walkthrough of the agentic loop can be found under [Example Agentic Usecase](#example-agentic-usecase).

## Installation

This repository is configured as a Python package. Install it locally to expose the tools globally on your command line.

```bash
git clone https://github.com/OzanKutlar/combineCopy
cd combineCopy
pip install -e .
```

On desktop, add the optional `keyboard` dependency to enable web macro mode (`--web-apply`):

```bash
pip install -e .[desktop]
```

This extra is deliberately optional because `keyboard` requires root on Linux and cannot build on Android at all. Leaving it out keeps the base install working on Termux.

Once installed, you can use the `combineCopy` command. You also get the `app` shortcut, which automatically runs `combineCopy --apply`.

## Example Agentic Usecase

When you run the command `combineCopy`, the tool recursively searches your folders and places every file it finds into your clipboard. Binary files are included by filename, but their contents are not.

![combineCopy run on this directory](docs/images/01-basic-run.png)

You may also specify that only specific file types are added to the clipboard, using the `-f` argument.

```bash
combineCopy -f html md
```

![combineCopy run with -f html md, showing only the web files and the readme](docs/images/02-filetype-filter.png)

To use the agentic abilities, the main CLI argument is `--system`. When you pass `--system`, the tool brings up a TUI where you can write your specific instruction, such as *"edit this readme"*.

![The system prompt TUI with edit this readme as the instruction](docs/images/03-system-tui.png)
> [!NOTE]
> You can swap this TUI for a plain CLI interface by running `combineCopy --settings` and changing `prompt_ui` from `tui` to `cli`.

If you realise the wrong files are in context once you are already writing the request, you do not have to start over. Press **F4**, or use the **Reselect Files** button above the file list, to reopen the selector. In the CLI request area the same job is done by `/files`. Whatever you pick replaces the context for this run; cancelling out leaves it alone.

After you send the request in, the tool automatically copies all of your selected files and your request, along with the system prompt, into your clipboard.

You may then paste this text into any LLM chat interface you like.

![The generated prompt pasted into claude.ai](docs/images/04-paste-into-chat.png)

The LLM reads your request and responds with a plan of action, describing the specific changes it intends to make to your repository.

![The LLM responding with an implementation plan](docs/images/05-implementation-plan.png)

You can then continue the plan, give more instructions, and refine its methods.

![The user asking for every instance of combineCopy to be changed to copyCombine](docs/images/06-follow-up-instruction.png)

Finally, when you feel that the plan the LLM proposed is sufficient, you give it the go-ahead.

![The user telling the LLM to go ahead](docs/images/07-go-ahead.png)

The LLM will then output a very long and rather scary looking JSON payload.

![The execution payload in the chat](docs/images/08-execution-payload.png)
Simply copy the entire message using the copy button at the bottom of the response.

![The copy button at the bottom of the response](docs/images/085-copy-clipboard.png)

> [!WARNING]
> Make sure to copy as Markdown if any other option is available.

Then run:

```bash
combineCopy --apply
```

The tool reads your clipboard and extracts the file modifications the LLM specified in the JSON. It then shows you those exact changes in a git-diff style view.

![The apply TUI showing the pending diff](docs/images/09-apply-tui.png)
If you have Meld available, press **m** to open the same diff in a more familiar format. Any changes made and saved to the right-hand pane in Meld are automatically folded back into the pending changes when Meld closes, updating the proposed replacement before you press **a** to apply.

![Meld showing the same diff](docs/images/10-meld-diff.png)

From the apply TUI you can press **a** to apply the selected file, **Shift+A** to apply all of them, or **d** to discard the changes the LLM made to a file. Once your changes are applied, press **c** to commit them to your repository using the LLM's own commit message.

![The final CLI output after the files have been modified](docs/images/11-final-summary.png)

Below is the full list of arguments.

## Command-Line Arguments

Most boolean flags below accept an explicit off switch, so a default saved in your settings file can be overridden in either direction for a single run:

```bash
combineCopy --xml off      # equivalently: --xml=off, or --no-xml
combineCopy --tfs on -f cs # explicitly on, even if the setting says otherwise
```

The `off` word is only consumed when it appears on its own immediately after the flag, so `combineCopy --xml src/main.py` still treats the path as a path.

> [!NOTE]
> The one-shot flags `--system-only`, `--tasks`, `--prompt-pipe`, `--mobile-doctor`, `--install-url-opener`, `--rehab-review` and `--force` have no paired off switch, since they have no saved default to override.

### Path Targets

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `paths` | Specific files, directories, `.zip` archives, glob patterns (e.g. `*.py`, `Chapter 4*`), or random ranges (`${r(1, 50)}`) to include. Bypasses the full directory scan if provided. | none | none |

### Filtering & Output Control

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--limit <int>` | Maximum recursion depth for scanning directories. | 100 | -l |
| `--file_types <ext...>` | Space-separated file extensions to include (e.g., `py js html`). | none | -f |
| `--exclude <dir...>` | Space-separated directory names to exclude from the scan. | none | -e |
| `--batches <int>` | Number of batches to split large workspace context copies into. | 1 | -b |
| `--file-culling`, `--file-cull` | Enable file culling and AST map generation mode. | false | none |
| `--function-map` | Extract function and class signatures into the AST map (slow on large repos). | false | none |
| `--prune` | Send context pruning instructions with the original system prompt. | false | none |
| `--diff` | Inject current uncommitted git or TFS diff directly into the prompt context. | false | -d |

### Interactive & UI Modes

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--select` | Launch the interactive TUI selector to manually filter the context payload. | false | -s |
| `--system` | Launch a TUI to inject system prompts and user instructions. Accepts an optional path to a custom text file. | none | none |
| `--prompt-pipe` | Read the user request from stdin. Behaves like `--system` with that text typed into the request area and sent, so no TUI opens. Not meant to be combined with flags that open a TUI, such as `-s` or `--apply`. | false | none |
| `--no-system` | Never inject the system prompt, overriding the saved setting. | false | none |
| `--identity <name>` | Set the AI persona in the system prompt (`antigravity`, `claude`, `gemini`, `chatgpt`, `neutral`, `dynamic` for `{{IDENTITY}}`, or custom text). | `antigravity` | none |
| `--prompt-cli`, `--prompt-tui` | Choose terminal input or Textual TUI for the system prompt request area. | tui | none |
| `--apply-cli`, `--apply-tui` | Choose terminal interface or Textual TUI for the apply listener. | tui | none |
| `--apply-chain` | Allow several apply-listener commands on one line, e.g. `5m` or `ac`. | false | none |
| `--web` | Launch the local Flask-based Web UI server on `127.0.0.1:5000`. | false | none |
| `--settings [category]` | Open the settings editor, optionally on one category, then exit. | none | none |
| `--settings-cli`, `--settings-tui` | Choose the plain terminal or Textual editor for `--settings`. | tui | none |
| `--set <key=value>` | Save a setting without opening the editor. Repeatable. | none | none |
| `--get <key>` | Print one setting and exit. | none | none |
| `--unset <key>` | Reset a setting to its built-in default. Repeatable. | none | none |

### Agent & Execution Modes

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--apply` | Run the apply listener, monitoring the clipboard for execution payloads. | false | -a, --auto |
| `--rehab` | Enable Rehab Mode. The AI's code lands as normal, with lessons, quizzes or blanks added on top depending on the level. | false | none |
| `--rehab-level <level>` | Rehab method for this run: `explain`, `quiz` or `cloze`. Implies `--rehab`. | quiz | none |
| `--rehab-journal` | Record quiz answers and blank outcomes to `~/.cc_rehab/journal.jsonl`. | false | none |
| `--rehab-review` | Finish open blanks, retake missed quiz questions and list weak concepts, then exit. | false | none |
| `--divide` | Enable Large Task Mode. Splits a sweeping request into sub-tasks tracked in `.cc_tasks.json`. | false | none |
| `--tasks` | Open the [task manager](#task-manager) on `.cc_tasks.json` to work through a divided task, then exit. | false | none |
| `--revert` | Run the apply listener, but reverse all incoming modifications. | false | -r |
| `--cli` | Enable CLI Mode, allowing the LLM to output terminal commands in its payload. | false | none |
| `--consult` | Enable the consultation phase, letting the AI ask anonymised knowledge questions of a larger external LLM. | false | none |
| `--consult-transport <mode>` | How consult questions and answers travel: `clipboard`, `file` (via `~/.cc_consult`), or `both`. | clipboard | none |
| `--xml` | Instruct the AI to output XML payloads instead of JSON, bypassing quote-escaping vulnerabilities. | false | -x |
| `--json-select` | Parse a selection payload directly from the clipboard to automatically retrieve files, functions, and search results during the exploration phase. | false | -js |
| `--search-confirm` | Ask per file how to handle oversized search results, instead of taking the default automatically. | false | none |
| `--search-max-files <int>` | Files one search query may match before you must accept, narrow or reject it. | 100 | none |
| `--search-max-tokens <int>` | Tokens one search query may match before you must accept, narrow or reject it. | 50000 | none |

> [!NOTE]
> `--auto` was the original spelling of `--apply` and still works, but `--apply` is the name to reach for. `-a` is unchanged.

### Search Selector (`-js`)

Alongside whole files and named functions, a `SELECT` payload can ask for a text search. The tool finds every occurrence of the query inside the target file and returns each one padded by 50 lines in both directions.

```json
{
  "phase": "SELECT",
  "search": [
    { "path": "combinecopy/utils.py", "query": "compute_new_text(" }
  ]
}
```

When two matches sit close enough that their context windows overlap, the windows are merged and emitted as one contiguous block rather than as duplicated snippets. Skipped regions are marked with their line ranges, so the model can always tell where a block came from.

Queries match as literal substrings by default. Pass `"regex": true` for pattern matching, or `"case_sensitive": false` to widen the match. The 50-line context is deliberately fixed and not exposed to the model.

`path` can also name a folder. Every scanned file beneath it is searched, so `-f` and `--exclude` still apply, and only files with a match are returned. A partial folder path works too: `tui` resolves to `combinecopy/tui`, and when it matches several folders, all of them are searched.

```json
{ "path": "combinecopy/tui", "query": "def on_mount" }
```

Each file's results are sized automatically. When a file returns more than 25 hits, or its merged windows would expose 80% or more of it, the whole file is included if coverage is 80% or more, and every block is kept otherwise. Turn `search_confirm` on, or pass `--search-confirm`, to be asked per file instead, with the extra options to truncate to the first 25 hits or skip the file. If you truncate, the model is told how many matches were withheld.

Each query is then checked for breadth. When a single query matches 100 or more files, or 50,000 or more tokens, whichever comes first, you are shown the totals and must choose:

| Key | Does |
| :--- | :--- |
| `A` | Accept every matched file |
| `S` | Narrow the scope in the file selector, which lists only the matched files |
| `R` | Reject the query as too broad |

This prompt has no default, so Enter alone just asks again. Narrowing or rejecting adds a note telling the model what happened, so it can ask for a smaller slice instead, such as only the functions it needs from a gigantic file. The limits live in `search_max_files` and `search_max_tokens`, or `--search-max-files` and `--search-max-tokens` for one run. Tokens are counted with `tiktoken` when it is installed, and estimated at four characters per token otherwise.

If the path is missing or does not resolve, you are shown how many files the current scan holds and can either search all of them or pick a subset through the file selector TUI. If a SELECT payload ends up with no files at all, for example because its only search was rejected, the notes alone are copied so the model still learns why.

### Environment Integrations

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--web-apply` | Enable web macro mode. Translates AI execution payloads into simulated keyboard strokes for browser-based IDEs. | false | none |
| `--tfs` | Use TFVC (`tf.exe`) instead of Git for file checkout, addition, deletion, check-in, and diff operations. | false | none |

### Mobile (Termux)

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--mobile` | Enable mobile mode. Replaces clipboard polling with manual TUI ingest. Auto-enabled inside Termux. | auto | -m |
| `--no-mobile` | Suppress the automatic Termux detection. | false | none |
| `--mobile-doctor` | Print an environment checklist and exit. | false | none |
| `--install-url-opener` | Install the Termux share-sheet hook, then exit. | false | none |
| `--force` | Allow destructive provisioning, e.g. overwriting an existing `termux-url-opener`. | false | none |

### Clipboard & File Outputs

| Option | Description | Default | Alias |
| :--- | :--- | :--- | :--- |
| `--file` | Save the generated prompt to a temporary `.txt` file and copy the file object to the clipboard. Windows only; elsewhere it falls back to plain text. | false | none |
| `--system-only` | Copy the raw system prompt text to the clipboard and exit. | false | none |

### Common Usage Examples

```bash
# Standard prompt generation filtered by file type
combineCopy -f py
combineCopy -f cs kt xml

# Target specific files directly and inject the system prompt
combineCopy .\combineCopy.py --system
combineCopy .\architecture.svg --system
combineCopy ".\Creative writing\Untitled Book\"

# Target files using wildcard/glob patterns or random ranges
combineCopy ".\My Skills Mutate\Chapter 46*" --system
combineCopy ".\Stories\Chapter ${r(1, 20)}*"

# Native ZIP file support (extracts and filters automatically)
combineCopy .\FENS401_402_2026_FS2.zip -f tex bib

# File selector TUI + apply listener + system prompt (common refactoring combo)
combineCopy -f cs -sa --system

# File selector + AST culling
combineCopy --file-cull -s

# Complex mobile app / multi-language build with the apply listener
combineCopy -f gradle kt xml -s --apply --system

# Pipe the request in instead of typing it (implies --system, skips the request area)
cat request.txt | combineCopy -f py --prompt-pipe
Get-Content request.txt | combineCopy -f py --prompt-pipe
```

---

## How It Works

### Context Assembly

LLMs need precise context to write good code. `combineCopy` gets it for them.

It scans your workspace, filters extensions, and drops excluded directories. It even unpacks `.zip` archives on the fly.

Many web-based AI platforms treat uploaded documents as compressed knowledgebases and cannot process the entirety of a document at once. `combineCopy` bypasses this by posting complete files straight into the chat box, so the LLM sees every file and keeps them fully in context.

To keep your token counts low, it uses file culling. It builds an Abstract Syntax Tree (AST) map of your project, so the AI gets the blueprint of your codebase without having to read every single line of code.
### Automated Execution

Manual copy-pasting is slow and prone to errors. The execution agent fixes this.

Instead of letting the AI output the entire file, which eats up precious output tokens and slows down generation, we make the AI emit targeted search-and-replace modifications. This allows the LLM to efficiently fix problems on its own.

It monitors your clipboard in the background. When it catches a valid JSON or XML instruction payload, it goes to work. It creates files and modifies code using targeted search-and-replace. With `--cli` it can also execute terminal commands, which the default schema forbids outright. You see the diffs on your screen before anything becomes permanent.

> [!TIP]
> You can review any pending changes visually in Meld with **m**, edit the proposed replacement directly in the right-hand pane, and save before applying.

### Rehab Mode (Active Learning)

Relying entirely on AI agents to write code can let your problem-solving skills atrophy. Rehab Mode keeps you engaged with every change without slowing delivery down. The AI's code always lands, and Rehab adds a small teaching layer that rides along in the same payload, with no extra prompts and no extra round trips.

Pick how much teaching you want with `rehab_level` in the settings, or `--rehab-level` for one run. Each level includes the ones above it.

| Level | What you get |
| :--- | :--- |
| `explain` | A short lesson (concept, why, watch out) on every block that carries an idea, shown above its hunk in the diff view. |
| `quiz` (default) | Lessons, plus up to three multiple-choice "what happens if..." questions. Each quiz runs right after its file is applied, with that file's change on screen beside it. |
| `cloze` | Lessons and quiz, plus up to three key lines blanked out. The change is applied with those lines swapped for `TODO(rehab-N)` / `END(rehab-N)` markers, and you write the missing code between them in your own editor. |

At the cloze level the listener gives you three keys:

- `n` reveals the next hint (the intent, then the approach, then pseudocode).
- `k` checks your attempt against the AI's lines.
- `g` gives up and fills them in.

Committing with blanks still open offers to fill them first, so stubs are never committed by accident. Blanks you leave open are kept in `.cc_rehab_pending.json` and can be finished later with `combineCopy --rehab-review`.

Turn on `rehab_journal` to log quiz answers and blank outcomes to `~/.cc_rehab/journal.jsonl`. The journal is off by default. With it on, `combineCopy --rehab-review` re-asks the questions you missed and lists the concepts you most often needed help with.

See [Learning from every change](docs/usecases/04-rehab-mode.md) for the full walkthrough.

### External LLM Consult

Sometimes the model doing the work is small, local, or policy-restricted. It knows the shape of a solution but not the details: the right API, the safe way to create a temp file, the current signature of a library call. With `--consult`, it can stop and ask.

It emits a `CONSULT` payload of up to three narrow, anonymised questions. The listener opens a review screen where you check them and edit them in place. Project identifiers, URLs, IPs, emails, local paths and anything that looks like a key are flagged, and sending flagged questions needs a second keypress. The questions go out as a ready-made prompt for a larger model, which replies in a plain `=== ANSWER Q1 ===` block format that needs no escaping. Copy the reply and the listener picks it up, restates each question next to its answer, and puts the results on your clipboard for the local model.

Every answer is saved to `~/.cc_consult/consult_log.jsonl`, so a question you have asked before can be answered from the log with **F8** instead of another round trip. Set `consult_transport` to `file` or `both` to move questions and answers through `~/.cc_consult/outbox` and `inbox`. See [Asking a bigger model for help](docs/usecases/09-consulting-an-expert.md) for the full walkthrough.

---

## Settings

Typing the same four flags every run gets old. `combineCopy` keeps persistent defaults in `~/.configs/combineCopy/settings.json`, alongside the existing AST cache and ignore files.

```bash
combineCopy --settings              # open the settings editor
combineCopy --settings rehab        # open it straight on one category
combineCopy --settings --list       # print every category and exit
combineCopy --settings rehab --list # print one category and exit
combineCopy --settings --reset      # delete the file, back to built-in defaults
```

Settings are grouped into seven categories: Payload & Prompt, Interface, Agent Modes, Rehab, Consult, Scanning and Environment. Wherever a category is asked for, you can give its number, its name, or any unambiguous prefix such as `reh` or `agent`.

### The settings TUI

By default `--settings` opens a full-screen editor. Categories sit on the left, each with a count of changed values, and the selected category's settings sit on the right. Each setting gets a widget that matches its type: a switch, a dropdown or a text field. The identity, editor and system fields also have a preset picker that fills the text field for you.

| Key | Does |
| :--- | :--- |
| `Ctrl+S` | Save and exit |
| `Esc` | Quit. With unsaved changes, press it twice |
| `/` or `Ctrl+F` | Search key names and descriptions |
| `Ctrl+R` | Reset the focused setting to its built-in default |
| `Ctrl+T` | Reset every setting on the current page |

Text is checked as you type. An invalid value gets a red border and an explanation below the form, and saving is refused until it is fixed. A `●` marks any value that differs from its built-in default. Letter keys are left free for typing, which is why the shortcuts use Ctrl.

### The CLI editor

Set `settings_ui` to `cli`, or pass `--settings-cli`, for a plain terminal editor. `--settings-tui` forces the full screen back for one run. If the TUI cannot start, the CLI editor opens instead.

The CLI editor opens on a short category menu, and each category is its own small page:

| Command | Where | Does |
| :--- | :--- | :--- |
| `<number>` | Menu | Open that category |
| `<number>` | Page | Change that setting. Booleans toggle, `mobile` cycles auto/on/off, everything else prompts |
| `r <number>` | Page | Reset that setting to its built-in default |
| `n` / `p` | Page | Next or previous category |
| `b` | Page | Back to the menu |
| `a` | Menu | Every setting in one table |
| `/text` | Anywhere | Search key names and descriptions |
| `s` | Anywhere | Save and exit |
| `q` | Anywhere | Quit, asking first if there are unsaved changes |

Changes carry across pages, so you can edit several categories and save once. The header counts your unsaved changes, and nothing is written until you save.

### Setting values from a script

```bash
combineCopy --set xml=on --set limit=50   # repeatable, saved together
combineCopy --get rehab_level             # prints the plain value
combineCopy --unset identity              # back to the built-in default
```

These use the same validation as the editors. If any value is invalid, nothing is saved and the command exits with status 1.

### Precedence

From weakest to strongest:
1. Built-in defaults
2. Environment detection (Termux implies mobile mode, but only when `mobile` is left on `auto`)
3. `settings.json`
4. An explicit flag on the command line

When any setting differs from its built-in default, a dim one-line banner names the ones in play, so a surprising run always explains itself.

### Keys

| Key | Type | Default | Meaning |
| :--- | :--- | :--- | :--- |
| `xml` | on/off | off | Ask the AI for XML payloads instead of JSON |
| `prompt_ui` | `cli` / `tui` | `tui` | How the request area is presented |
| `apply_ui` | `cli` / `tui` | `tui` | How the apply listener is presented |
| `apply_chain` | on/off | off | Allow chained apply commands like `5m` or `ac` |
| `settings_ui` | `cli` / `tui` | `tui` | How the settings editor is presented |
| `tfs` | on/off | off | Use TFVC instead of git |
| `cli` | on/off | off | Let the AI emit terminal commands |
| `consult` | on/off | off | Enable the external Expert LLM phase |
| `consult_transport` | `clipboard` / `file` / `both` | `clipboard` | How consult questions and answers cross to the external model |
| `consult_answer_budget` | number | 250 | Per-answer word budget requested from the external model |
| `rehab` | on/off | off | Enable Rehab (active learning) mode |
| `rehab_level` | `explain` / `quiz` / `cloze` | `quiz` | How much teaching Rehab adds to each change |
| `rehab_journal` | on/off | off | Log rehab results for `--rehab-review` |
| `divide` | on/off | off | Enable Large Task Mode |
| `diff` | on/off | off | Inject the uncommitted git or TFS diff |
| `file_culling` | on/off | off | Enable AST map generation |
| `function_map` | on/off | off | Extract function and class signatures into the AST map |
| `prune` | on/off | off | Send pruning instructions with the system prompt |
| `select` | on/off | off | Launch the file selector TUI |
| `auto` | on/off | off | Run the apply listener (`--apply`) |
| `file` | on/off | off | Copy the prompt as a file object |
| `web_apply` | on/off | off | Enable web macro mode |
| `mobile` | auto/on/off | auto | `auto` detects Termux |
| `system` | on/off/path | off | Always inject the system prompt, or point at a custom one |
| `identity` | text | `antigravity` | AI persona in the system prompt (`antigravity`, `claude`, `gemini`, `chatgpt`, `neutral`, `dynamic` for `{{IDENTITY}}`, or custom text) |
| `limit` | number | 100 | Maximum scan depth |
| `batches` | number | 1 | Default batch count |
| `file_types` | list | none | Default extension filter |
| `exclude` | list | none | Directories to always skip |
| `search_confirm` | on/off | off | Ask per file how to handle oversized search results |
| `search_max_files` | number | 100 | Files one search query may match before you must accept, narrow or reject it |
| `search_max_tokens` | number | 50000 | Tokens one search query may match before you must accept, narrow or reject it |
| `editor` | text | auto | Preferred editor (Notepad++, micro, nano, or custom command with `${file}`) |

> [!NOTE]
> A settings file containing `{"auto": true, "tfs": true}` makes a bare `combineCopy` start a TFS-mode listener. That is deliberate, and the banner will say so, but it is worth knowing before you save it.

---

## CLI Apply Listener

Set `apply_ui` to `cli`, or pass `--apply-cli`, and the full-screen Textual apply interface is replaced with a command-line apply session. `--apply-tui` forces the full TUI back for one run.

On launch, the CLI apply listener automatically reads the execution payload currently on your clipboard. If your clipboard is empty or updated, press `r` to reload. When it starts straight after a prompt was copied, it waits for `r` instead, so the prompt itself is never mistaken for a payload.

When the payload carries a markdown message, a line under the pending files table says so. Press `i`, or type `md`, to read it rendered in the terminal.

| Command | Description |
| :--- | :--- |
| `<number>` | Select a file by index to inspect warnings and errors |
| `v` | View word-level diff for the selected file |
| `a` | Apply the selected file |
| `A` | Apply all pending files |
| `d` / `D` | Discard selected file / Discard all pending files |
| `m` | Open the diff in Meld (folds right-pane edits back) or inline diff |
| `f` | Open broken JSON in your editor to repair and reload |
| `h` | Human Correct failing search block via interactive hunk adjuster |
| `c` | Commit applied files to VCS (Git or TFS) and exit |
| `r` | Reload payload from clipboard (or inbox on Termux) |
| `e` | Copy validation or JSON syntax error to clipboard |
| `l` | Reprint the pending files table |
| `i`, `md` | Show the AI's markdown message from the execution payload |
| `?`, `help` | Show command help |
| `t` | Rehab: retake the selected file's quiz, or list its open blanks |
| `n` | Rehab: reveal the next hint for the selected file's open blank |
| `k` | Rehab: check your attempt at the selected file's open blanks |
| `g` | Rehab: fill the selected file's open blanks with the AI version |
| `q` | Quit the apply session (always returns summary) |

> [!NOTE]
> Partial Add (`p`) is exclusive to the full TUI. Human Correct (`h`) works in both, through an interactive hunk adjuster in the CLI. Every Rehab key (`t`, `n`, `k`, `g`) works in both, and during a CLI quiz `v` shows the change again.

### Command Chaining

By default each line is a single command, so selecting file 5 and opening it in Meld means `5`, Enter, `m`, Enter. Turn `apply_chain` on in the settings editor, or pass `--apply-chain`, and several commands can share one line:

```
apply> 5m      # select file 5, then open it in Meld
apply> ac      # apply the selected file, then commit
apply> 3ac     # select file 3, apply it, then commit
```

A run of digits is read as a single file number wherever it appears; every other character is its own command. Spaces are not allowed inside a chain.

Two rules keep this from doing something you did not ask for:

- **A chain stops at the first step that fails.** If the apply in `ac` hits a validation error, the commit never runs, and you are told which step stopped it and how many were skipped.
- **One unrecognised character rejects the whole line.** `5x` does not select file 5 and then complain; it prints the usual `Unknown command` message and changes nothing.

With chaining off, every line behaves exactly as it always has, including lines that would otherwise parse as a chain.

---

## Task Manager

Large Task Mode (`--divide`) has the model split a sweeping request into sub-tasks. Each sub-task becomes its own combineCopy prompt, run in its own fresh chat. The task manager walks you through all of them in one session.

It opens on its own when the apply listener catches a `TASK` payload. To come back to a split later:

```bash
combineCopy --tasks     # open the manager on .cc_tasks.json
combineCopy --divide    # or let divide mode offer to resume
```

The normal rhythm is Enter, paste, `a`, commit:

1. **Enter** copies the next pending task prompt and marks it `[/]` active.
2. Paste it into a **fresh chat**, plan, approve, and copy the model's EXECUTION payload.
3. **a** opens the apply listener for that task. Commit there and the task is marked `[x]` done, and you land back in the list on the next one.

| Command | Does |
| :--- | :--- |
| Enter / `g` | Copy the selected task, or the next pending one |
| `g <num>` | Copy a specific task, even one that is already done |
| `<num>` | Select a task and show its sub-prompt and files |
| `f` | Change the files of the selected task in the file selector |
| `p` | Edit the sub-prompt of the selected task in your editor |
| `a` | Run the apply listener for the active task. A commit marks it done |
| `d [num]` | Toggle a task between done and pending |
| `l` | Reprint the task table |
| `?` | Show help |
| `q` | Quit. Progress stays in `.cc_tasks.json` |

If you apply changes but leave the listener without committing, you are asked whether to mark the task done. Task files written by older versions, which only carry a `completed` flag, still load.

---

## CLI Request Area

Set `prompt_ui` to `cli`, or pass `--prompt-cli`, and the Textual request screen is replaced by a plain terminal input. `--prompt-tui` forces the old screen back for one run.

Type your request across as many lines as you like. Lines beginning with `/` are commands; everything else is text.

| Command | Key | Does |
| :--- | :--- | :--- |
| `/editor` | F2 | Opens the buffer in your configured editor and reads it back |
| `/notepad`, `/np` | none | Opens directly in Notepad++ (falls back to configured editor) |
| `/micro` | none | Opens directly in micro (falls back to configured editor) |
| `/rules` | F3 | Browse the rule catalog, edit one, save to `.ccrules` and/or `default_rules.json` |
| `/system` | none | Edit the system prompt for this run only |
| `/send`, `/submit` | Alt+Enter | Finish and continue |
| `/files` | F4 | Reopen the file selector to change which files are sent |
| `/ls`, `/listfiles` | none | List the files currently in context |
| `/show` | none | Reprint the buffer with line numbers |
| `/clear` | none | Empty the buffer |
| `/help` | none | Command list |
| `/cancel`, `/quit` | Ctrl+C | Abandon the run |

Editing a rule set through `/rules` patches the live `<user_rules>` block exactly as the TUI does, so both paths produce identical prompts.

> [!IMPORTANT]
> **Ctrl+Enter depends on your terminal.** Most terminals send the same byte for Enter and Ctrl+Enter, so no program can tell them apart there. It works in kitty, WezTerm, Windows Terminal and iTerm2 with CSI-u enabled. **Alt+Enter and `/send` always work.** On Termux, where there are no function keys without the extra-keys row, the slash commands are the primary path.

The key bindings come from `prompt_toolkit`. If it is not installed the area still runs, with slash commands intact and function keys off, and says so on startup.

---

## Mobile Mode (Termux)

Mobile mode lets you drive the full agent loop from a phone. Clone a repo in Termux, generate a prompt, paste it into whatever LLM app you like, then feed the response back and apply the diffs on-device.

### Why it needs its own mode

Since Android 10, apps can only read the clipboard while they hold focus. Termux can *write* to the clipboard fine, but `termux-clipboard-get` returns empty, stale, or truncated data depending on focus state, and each call costs the better part of a second in IPC. The desktop listener polls the clipboard every 500ms, which on Android is both unreliable and a battery drain.

So mobile mode does not try to fix clipboard reading. It replaces the inbound channel entirely while keeping clipboard writing for the outbound prompt.

### Setup

```bash
pkg install python git micro termux-api
termux-setup-storage

git clone https://github.com/OzanKutlar/combineCopy
cd combineCopy
pip install -e .

combineCopy --mobile-doctor
```

> [!IMPORTANT]
> `pkg install termux-api` only installs the CLI shims. You also need the **Termux:API app** from F-Droid, or those shims will hang. The doctor command flags this.

### Ingest paths

Mobile mode is on automatically inside Termux. Start the listener with `app` (or `combineCopy --apply`). Three ways to get a payload in:

| Key | Path | When to use it |
| :--- | :--- | :--- |
| `v` | **Paste Buffer** — a full-screen text area. Long-press and Paste. | The default. Opens automatically on launch and after each commit. |
| `V` | **Editor handoff** — drops straight into `micro`. | Large payloads, or repairing a truncated paste. |
| `r` | **Inbox drop**, falling back to a single clipboard read. | Payloads too large to paste at all. |

The paste buffer runs a cheap brace-balance and closing-tag check as you type, so a silently truncated paste is caught before you submit it rather than after the parser rejects it.

### Share-sheet ingest

The `r` path reads from `~/.cc_inbox/`. To share text there directly from any app:

```bash
combineCopy --install-url-opener
```

This writes `~/bin/termux-url-opener`. Termux allows exactly one such hook, so an existing one is never overwritten — you will be shown the snippet to merge manually instead, or you can pass `--force`.

Once installed, share a response from your LLM app into Termux, then press `r` in the listener. This path has no paste-size ceiling at all, since the payload never travels through the terminal.

### Outbound prompts

Clipboard writes work normally, so generated prompts land on the Android clipboard as usual. If a prompt exceeds the clipboard's practical ceiling (~64KB), it is written to `~/.cc_outbox/` instead and the path is printed, along with a `termux-share` command to send it onward.

### Differences from desktop

- The layout stacks vertically instead of the 30/70 split, which is unreadable at phone terminal widths.
- Web macro mode (`--web-apply`) is disabled; it needs a global hotkey hook that Termux cannot provide.
- Missing Meld falls back to an inline `git diff --no-index` view rather than an error.
- Editor handoffs resolve to `micro`, then `nano`, then `vi`, then `$EDITOR`.

### Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Paste stops partway through | PTY buffer overrun on a large paste | Use `V` (editor) or the share-sheet path |
| Clipboard button returns nothing | Termux:API app missing, or Termux lost focus | Install the F-Droid app; or just long-press and Paste |
| `pip install -e .` fails on `keyboard` | Expected on Termux | Already excluded from base deps; make sure you are not passing `[desktop]` |
| Screen garbled after leaving the editor | Editor did not restore the terminal | Press `Ctrl+L`, or use a different editor |
| `Meld not found` | Meld has no Android build | Expected — the inline diff view replaces it |
