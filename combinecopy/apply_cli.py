"""A plain-terminal command-line interface for the apply listener.

Serves as the non-Textual counterpart to AutoAgentApp. It operates on the
current clipboard payload, displaying pending files, diffs on demand, and
offering single-key operations for applying, discarding, committing, Meld review,
and JSON repairs.
"""

import os
import sys
import json
import difflib
import subprocess
import tempfile
import pyperclip
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich import box
from rich.text import Text
from rich.markdown import Markdown

from combinecopy.utils import (
    console,
    safe_read_file,
    detect_newline,
    extract_json_from_text,
    extract_xml_from_text,
    parse_xml_to_dict,
    intelligent_json_fix,
    render_word_diff,
    compute_new_text,
    find_line_number,
)
from combinecopy.apply_core import (
    write_text_preserving,
    validate_file_obj,
    select_execution_payload,
    commit_git,
    commit_tfs,
)
from combinecopy.mobile.env import find_meld, resolve_editor, run_editor, editor_display_name
from combinecopy.mobile.inbox import read_latest_dropped_file, INBOX_DIR
from combinecopy.mobile.clipboard import read_text_once
from combinecopy.consult_core import complete_consultation, extract_consult_payload
from rich.markup import escape
from combinecopy.rehab_core import (
    QUIZ_LEVELS,
    accept_attempts,
    apply_blanks,
    check_blanks,
    count_open_blanks,
    effective_level,
    fill_blanks,
    normalize_level,
    normalize_payload,
    open_blanks_for,
    record_quiz_results,
    reveal_next_rung,
)
from combinecopy.rehab_cli import ask_quiz_cli, print_lessons


class _ConsoleDiffSink:
    """Adapts rich.Text writes from render_word_diff into console.print."""
    def __init__(self, console):
        self.console = console

    def write(self, text_or_str) -> None:
        self.console.print(text_or_str)


class ApplyCliSession:
    """One apply CLI listener session."""

    # Every command that is exactly one character, so a chain can be split on
    # character boundaries once the leading digits have been consumed.
    _SINGLE_COMMANDS = "vaAdDcmfrehlptq?nkgi"
    # Multi-character words that must never be split into their letters.
    # 'md' matters most here: split, it would run Meld and then discard.
    _WORD_COMMANDS = ("help", "list", "quit", "exit", "md", "markdown", "info")

    def __init__(
        self,
        root_dir: str,
        known_files: list[str] | None = None,
        revert_mode: bool = False,
        ignore_initial_clipboard: bool = False,
        web_mode: bool = False,
        tfs_mode: bool = False,
        xml_mode: bool = False,
        consult_mode: bool = False,
        rehab_mode=False,
        rehab_journal: bool = False,
        mobile_mode: bool = False,
        chain_mode: bool = False,
        consult_transport: str = "clipboard",
        consult_answer_budget: int = 250,
    ):
        self.root_dir = root_dir
        self.known_files = known_files or []
        self.revert_mode = revert_mode
        self.ignore_initial_clipboard = ignore_initial_clipboard
        self.web_mode = web_mode
        self.tfs_mode = tfs_mode
        self.xml_mode = xml_mode
        self.consult_mode = consult_mode
        self.rehab_mode = rehab_mode
        self.rehab_level = normalize_level(rehab_mode)
        self.rehab_journal = bool(rehab_journal)
        self.mobile_mode = mobile_mode
        self.chain_mode = chain_mode
        self.consult_transport = consult_transport
        self.consult_answer_budget = consult_answer_budget

        self.payload: dict | None = None
        self.selected_idx: int | None = None
        self.session_applied_files: list[dict] = []
        self.last_clipboard = ""
        self.broken_json_content = ""
        self.json_error_text: str | None = None
        # Set when a TASK payload arrives; the run loop hands it straight back
        # so the task manager opens without waiting for 'q'.
        self._task_handoff: dict | None = None

    def _read_inbound_text(self) -> str:
        if self.mobile_mode:
            text = read_latest_dropped_file()
            if not text:
                text = read_text_once()
            return (text or "").strip()
        try:
            return (pyperclip.paste() or "").strip()
        except Exception:
            return ""

    def _parse_payload_string(self, content: str) -> tuple[dict | None, str | None, dict | None]:
        """Parses content into (execution_data, task_division_data, error_detail)."""
        if not content:
            return None, None, None

        # XML check
        if '_payload>' in content:
            xml_blocks = extract_xml_from_text(content)
            xml_exec_payloads = []
            for xml_str in xml_blocks:
                data = parse_xml_to_dict(xml_str)
                if data:
                    if data.get("phase") == "EXECUTION" and "files" in data:
                        xml_exec_payloads.append(data)
                    elif data.get("phase") == "TASK" and "tasks" in data:
                        return None, data, None
            if xml_exec_payloads:
                chosen, info_msg, warn_msg = select_execution_payload(xml_exec_payloads, self.root_dir)
                if info_msg:
                    console.print(f"[cyan]ℹ {escape(info_msg)}[/cyan]")
                if warn_msg:
                    console.print(f"[bold yellow]⚠ {escape(warn_msg)}[/bold yellow]")
                return chosen, None, None

        # JSON check
        if '"phase":' in content and ('"EXECUTION"' in content or '"TASK"' in content):
            json_blocks = extract_json_from_text(content)
            json_exec_payloads = []
            last_err = None
            for json_str in json_blocks:
                try:
                    data = json.loads(json_str)
                    if isinstance(data, dict):
                        if data.get("phase") == "EXECUTION" and "files" in data:
                            json_exec_payloads.append(data)
                        elif data.get("phase") == "TASK" and "tasks" in data:
                            return None, data, None
                except json.JSONDecodeError as e:
                    fixed_data, _ = intelligent_json_fix(json_str)
                    if fixed_data and isinstance(fixed_data, dict):
                        if fixed_data.get("phase") == "EXECUTION" and "files" in fixed_data:
                            console.print("[dim green]Auto-fixed JSON syntax errors in payload.[/dim green]")
                            json_exec_payloads.append(fixed_data)
                            continue
                    if '"EXECUTION"' in json_str and '"phase"' in json_str:
                        self.broken_json_content = json_str
                        lines = json_str.split("\n")
                        error_line = lines[e.lineno - 1] if 0 < e.lineno <= len(lines) else ""
                        self.json_error_text = (
                            f"Execution JSON failed to parse due to a syntax error:\n"
                            f"{e.msg} on line {e.lineno}, column {e.colno}\n\n"
                            f"Failing line context:\n{error_line}"
                        )
                        last_err = {"error": e, "raw": json_str}
            if json_exec_payloads:
                if last_err:
                    console.print("[dim yellow]Note: Another JSON block in the message had a syntax error and was skipped.[/dim yellow]")
                chosen, info_msg, warn_msg = select_execution_payload(json_exec_payloads, self.root_dir)
                if info_msg:
                    console.print(f"[cyan]ℹ {escape(info_msg)}[/cyan]")
                if warn_msg:
                    console.print(f"[bold yellow]⚠ {escape(warn_msg)}[/bold yellow]")
                return chosen, None, None
            if last_err:
                return None, None, last_err
        return None, None, None

    def _load_payload(self, data: dict) -> None:
        # Clean up key variations
        for file_obj in data.get("files", []):
            for block in file_obj.get("search_replace", []):
                if "replacement" in block and "replace" not in block:
                    block["replace"] = block.pop("replacement")

        if self.revert_mode:
            data["commit_message"] = "Revert: " + data.get("commit_message", "")
            for file_obj in data.get("files", []):
                action = file_obj.get("action", "modify").lower()
                if action == "command":
                    file_obj["_revert_warning"] = "Commands cannot be automatically reverted."
                elif action == "create":
                    file_obj["action"] = "delete"
                elif action == "delete":
                    file_obj["action"] = "create"
                    file_obj["content"] = ""
                    file_obj["_revert_warning"] = "Reverting a delete creates an empty file."
                elif action == "modify":
                    if "search_replace" in file_obj:
                        new_sr = []
                        for block in reversed(file_obj.get("search_replace", [])):
                            new_sr.append({
                                "search": block.get("replace", ""),
                                "replace": block.get("search", ""),
                            })
                        file_obj["search_replace"] = new_sr
                    elif "content" in file_obj:
                        file_obj["_revert_error"] = "Cannot revert a full file overwrite without original content."

        normalize_payload(data, effective_level(self.rehab_level, self.revert_mode, self.web_mode))
        files_list = data.get("files", [])
        for file_obj in files_list:
            file_obj["_status"] = "pending"
            file_obj.setdefault("_warnings", [])
            if "_revert_warning" in file_obj:
                file_obj["_warnings"].append(file_obj.pop("_revert_warning"))
            validate_file_obj(file_obj, self.root_dir, self.known_files, web_mode=self.web_mode)

        self.payload = data
        self.selected_idx = 0 if files_list else None
        self.json_error_text = None
        self.broken_json_content = ""

    def _print_files_table(self) -> None:
        if not self.payload:
            console.print("[dim yellow](No execution payload loaded. Copy one and press 'r' to reload)[/dim yellow]")
            return

        files = self.payload.get("files", [])
        table = Table(title="Pending Execution Payload", box=box.ROUNDED)
        table.add_column("#", style="dim", no_wrap=True)
        table.add_column("Action", style="bold", no_wrap=True)
        table.add_column("Target / Command", style="cyan")
        table.add_column("Status", style="magenta")

        for idx, file_obj in enumerate(files):
            action = file_obj.get("action", "modify").upper()
            if action == "COMMAND":
                target = file_obj.get("command", "(command)")
            else:
                target = file_obj.get("path", "(path)")

            status = file_obj.get("_status", "pending")
            errors = file_obj.get("_errors", [])
            warnings = file_obj.get("_warnings", [])

            if status == "applied":
                status_str = "[bold green]✓ applied[/bold green]"
            elif status == "discarded":
                status_str = "[bold red]✗ discarded[/bold red]"
            else:
                status_str = "[yellow]pending[/yellow]"

            if errors:
                status_str += " [bold red](error)[/bold red]"
            elif warnings:
                status_str += f" [dim yellow]({len(warnings)} warn)[/dim yellow]"

            prefix = ">" if self.selected_idx == idx else " "
            action_col = f"[{'green' if action=='CREATE' else 'yellow' if action=='MODIFY' else 'red'}]{action}[/]"
            table.add_row(f"{prefix}{idx + 1}", action_col, target, status_str)

        console.print(table)
        commit_msg = self.payload.get("commit_message")
        if commit_msg:
            console.print(f"[dim]Proposed commit: {commit_msg.splitlines()[0]}[/dim]")
        if self._payload_markdown():
            console.print("[dim]AI notes available. Press 'i' (or type 'md') to read them.[/dim]")

    def _print_selected_details(self) -> None:
        if self.selected_idx is None or not self.payload:
            return
        files = self.payload.get("files", [])
        if not (0 <= self.selected_idx < len(files)):
            return

        f = files[self.selected_idx]
        action = f.get("action", "modify").upper()
        target = f.get("command" if action == "COMMAND" else "path", "unknown")
        console.print(f"\n[bold cyan]Selected #{self.selected_idx + 1}:[/bold cyan] [{action}] {target}")

        warnings = f.get("_warnings", [])
        for w in warnings:
            console.print(f"  [yellow]⚠ {w}[/yellow]")
        errors = f.get("_errors", [])
        for e in errors:
            console.print(f"  [bold red]⛔ {e}[/bold red]")

        has_cands = any("_candidates" in b for b in f.get("search_replace", []))
        hints = ["'v' to view diff", "'m' for Meld", "'a' to apply", "'d' to discard"]
        if has_cands:
            hints.append("'h' for Human Correct")
        if f.get("path") and open_blanks_for(self.root_dir, f["path"]):
            hints.append("'k'/'n'/'g' for rehab blanks")
        if f.get("quiz") and f.get("_status") == "applied":
            hints.append("'t' to retake the quiz")
        console.print(f"[dim]Press {', '.join(hints)}.[/dim]")

    def _payload_markdown(self) -> str:
        """Returns the payload's markdown message stripped, or an empty string."""
        if not self.payload:
            return ""
        md_text = self.payload.get("markdown")
        if not isinstance(md_text, str):
            return ""
        return md_text.strip()

    def _print_markdown(self) -> None:
        """Renders the AI's markdown message from the loaded payload in a panel."""
        if not self.payload:
            console.print("[yellow]No payload loaded. Copy one and press 'r' to reload.[/yellow]")
            return
        md_text = self._payload_markdown()
        if not md_text:
            console.print("[dim yellow](No markdown message in this payload.)[/dim yellow]")
            return
        try:
            console.print(Panel(
                Markdown(md_text),
                title="[bold cyan]AI Execution Notes[/bold cyan]",
                border_style="cyan",
                box=box.ROUNDED,
            ))
        except Exception as e:
            console.print(f"[yellow]Could not render the markdown ({escape(str(e))}); showing it as plain text.[/yellow]")
            console.print(Text(md_text))

    def _render_selected_diff(self) -> None:
        if self.selected_idx is None or not self.payload:
            console.print("[yellow]No file selected to diff.[/yellow]")
            return
        files = self.payload.get("files", [])
        if not (0 <= self.selected_idx < len(files)):
            return

        f = files[self.selected_idx]
        action = f.get("action", "modify").upper()
        if action == "COMMAND":
            console.print(f"[cyan]Command to execute:[/cyan] {f.get('command')}")
            return

        path = f.get("path", "")
        full_path = os.path.join(self.root_dir, path)
        old_text = safe_read_file(full_path) if os.path.exists(full_path) else ""
        new_text = compute_new_text(f, old_text)

        if self.rehab_level == "cloze" and not self.web_mode and f.get("_status") == "pending":
            new_text, _ = apply_blanks(new_text, f, path)
        console.print(Rule(f"[bold blue]Diff for {path}[/bold blue]"))
        print_lessons(console, f)
        if old_text == new_text:
            console.print("[dim]No changes detected.[/dim]")
            return
        sink = _ConsoleDiffSink(console)
        render_word_diff(old_text, new_text, sink)

    def _apply_file_idx(self, idx: int) -> bool:
        if not self.payload:
            return False
        files = self.payload.get("files", [])
        if not (0 <= idx < len(files)):
            return False
        f = files[idx]
        action = f.get("action", "modify").lower()

        if action == "command":
            cmd = f.get("command", "")
            console.print(f"[bold cyan]Running command:[/bold cyan] {cmd}")
            try:
                res = subprocess.run(cmd, shell=True, cwd=self.root_dir)
                if res.returncode == 0:
                    f["_status"] = "applied"
                    self._record_applied(f)
                    console.print("[green]Command completed successfully.[/green]")
                    return True
                else:
                    console.print(f"[bold red]Command exited with code {res.returncode}.[/bold red]")
                    return False
            except Exception as e:
                console.print(f"[bold red]Failed to run command: {e}[/bold red]")
                return False

        path = f.get("path", "")
        full_path = os.path.join(self.root_dir, path)

        if action == "delete":
            if self.tfs_mode:
                from combinecopy.vcs_tfs import tfs_delete
                errs = tfs_delete(self.root_dir, [path])
                if errs:
                    console.print(f"[red]TFS delete error: {errs[0]}[/red]")
            else:
                if os.path.exists(full_path):
                    os.remove(full_path)
            f["_status"] = "applied"
            self._record_applied(f)
            console.print(f"[bold red]✗ Deleted file:[/] {path}")
            return True

        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        if action == "create":
            content = self._prepare_rehab_text(f, path, "", f.get("content", ""))
            write_text_preserving(full_path, content, original_newline="\n")
            f["_status"] = "applied"
            self._record_applied(f)
            console.print(f"[bold green]✓ Created file:[/] {path}")
            return True

        if action == "modify":
            if self.tfs_mode and os.path.exists(full_path):
                from combinecopy.vcs_tfs import tfs_checkout
                errs = tfs_checkout(self.root_dir, [path])
                if errs:
                    console.print(f"[yellow]TFS checkout warning: {errs[0]}[/yellow]")

            original_nl = detect_newline(full_path) if os.path.exists(full_path) else "\n"
            old_text = safe_read_file(full_path) if os.path.exists(full_path) else ""
            new_text = compute_new_text(f, old_text)

            new_text = self._prepare_rehab_text(f, path, old_text, new_text)
            diff = list(difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True), n=0))
            added = sum(1 for line in diff if line.startswith('+') and not line.startswith('+++'))
            removed = sum(1 for line in diff if line.startswith('-') and not line.startswith('---'))
            f["_added"] = added
            f["_removed"] = removed

            write_text_preserving(full_path, new_text, original_newline=original_nl or "\n")
            f["_status"] = "applied"
            self._record_applied(f)
            console.print(f"[bold yellow]✓ Modified file:[/] {path} (+{added}/-{removed})")
            return True
        return False

    def _record_applied(self, file_obj: dict) -> None:
        identifier = file_obj.get("path") or file_obj.get("command")
        if not identifier:
            return
        self.session_applied_files = [
            f for f in self.session_applied_files
            if (f.get("path") or f.get("command")) != identifier
        ]
        self.session_applied_files.append(file_obj)

    def _handle_meld(self) -> None:
        if self.selected_idx is None or not self.payload:
            console.print("[yellow]No file selected.[/yellow]")
            return
        f = self.payload["files"][self.selected_idx]
        if f.get("action", "").lower() == "command":
            console.print("[yellow]Cannot open command in Meld.[/yellow]")
            return

        path = f.get("path", "")
        full_path = os.path.join(self.root_dir, path)
        old_text = safe_read_file(full_path) if os.path.exists(full_path) else ""
        nl = detect_newline(full_path) or "\n"
        new_text = compute_new_text(f, old_text)

        base_name = os.path.basename(path) or "file"
        fd_old, path_old = tempfile.mkstemp(suffix="_old_" + base_name, text=True)
        fd_new, path_new = tempfile.mkstemp(suffix="_new_" + base_name, text=True)
        os.close(fd_old)
        os.close(fd_new)

        try:
            write_text_preserving(path_old, old_text, original_newline=nl)
            write_text_preserving(path_new, new_text, original_newline=nl)

            meld_exe = find_meld()
            if not meld_exe:
                console.print("[yellow]Meld not found; showing unified git diff instead:[/yellow]")
                proc = subprocess.run(
                    ["git", "diff", "--no-index", "--color=always", path_old, path_new],
                    capture_output=True, text=True, errors="replace"
                )
                console.print(proc.stdout or proc.stderr or "No diff.")
                return

            console.print("[dim]Opening Meld. Modify and save the right pane to fold changes back.[/dim]")
            subprocess.run([meld_exe, path_old, path_new], check=False)
            edited_text = safe_read_file(path_new)
            if edited_text != new_text:
                f["content"] = edited_text
                f.pop("search_replace", None)
                f.pop("regex_replace", None)
                warn = "Meld edited: replacement content was hand-edited in Meld."
                if warn not in f.setdefault("_warnings", []):
                    f["_warnings"].append(warn)
                validate_file_obj(f, self.root_dir, self.known_files, web_mode=self.web_mode)
                console.print("[green]Folded Meld edits back into pending modification.[/green]")
            else:
                console.print("[dim]Meld closed without modifications.[/dim]")
        finally:
            for p in (path_old, path_new):
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass

    def _adjust_block_hunk(self, file_obj: dict, block: dict, block_idx: int, old_text: str) -> bool:
        candidates = block.get("_candidates", [])
        if not candidates:
            return False

        source_lines = old_text.splitlines(keepends=True)
        total_lines = len(source_lines)
        if total_lines == 0:
            return False

        orig_search = block.get("_original_search", block.get("search", ""))
        search_lines_count = len(orig_search.splitlines())

        cand_idx = 0
        curr_start = candidates[0]["start_line"]
        curr_end = candidates[0]["end_line"]
        confirm_armed = False

        def _render_hunk_view():
            view_start = max(1, curr_start - 3)
            view_end = min(total_lines, curr_end + 3)
            cand_info = candidates[cand_idx] if 0 <= cand_idx < len(candidates) else {}
            cov_pct = int(cand_info.get("coverage", 0) * 100)

            console.print(
                f"\n[bold cyan]Candidate {cand_idx + 1}/{len(candidates)}[/bold cyan] | "
                f"Lines [yellow]{curr_start}-{curr_end}[/yellow] (len: {curr_end - curr_start + 1}, original: {search_lines_count}) | "
                f"Coverage: [magenta]{cov_pct}%[/magenta]"
            )

            for l_num in range(view_start, view_end + 1):
                line_content = source_lines[l_num - 1].rstrip("\r\n")
                if curr_start <= l_num <= curr_end:
                    prefix = ">"
                    style = "bold yellow on #3a322d"
                    num_style = "bold yellow"
                else:
                    prefix = " "
                    style = "dim"
                    num_style = "dim"
                row = Text("  ")
                row.append(f"{prefix} {l_num:>4} | ", style=num_style)
                row.append(line_content, style=style)
                console.print(row)

        while True:
            _render_hunk_view()
            try:
                prompt_str = "\n[bold cyan]adjust[/bold cyan] (y=accept, n/p=cand, +/-=size, \\[\\]=shift, v=diff, ?=help, q=abort)> "
                cmd = console.input(prompt_str).strip()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow]Hunk adjustment cancelled.[/yellow]")
                return False

            if not cmd:
                continue

            if cmd == "y":
                selected_len = curr_end - curr_start + 1
                if search_lines_count > 0 and selected_len < search_lines_count * 0.5 and not confirm_armed:
                    confirm_armed = True
                    console.print(
                        f"[bold red]⚠ Warning:[/bold red] Selected window ({selected_len} lines) is much shorter "
                        f"than search block ({search_lines_count} lines). Duplication likely!\n"
                        f"Press [bold yellow]y[/bold yellow] again to confirm anyway."
                    )
                    continue

                selected_text = "".join(source_lines[curr_start - 1 : curr_end])
                old_len = len(block.get("search", "").splitlines())
                new_len = len(selected_text.splitlines())
                block["search"] = selected_text
                block.pop("_candidates", None)
                block.pop("_original_search", None)
                warn_msg = f"Human corrected search block {block_idx + 1} ({old_len} -> {new_len} lines)."
                if warn_msg not in file_obj.setdefault("_warnings", []):
                    file_obj["_warnings"].append(warn_msg)
                console.print(f"[bold green]✓ Search block {block_idx + 1} updated to lines {curr_start}-{curr_end}.[/bold green]")
                return True

            confirm_armed = False

            if cmd == "q":
                return False

            elif cmd == "n":
                cand_idx = (cand_idx + 1) % len(candidates)
                curr_start = candidates[cand_idx]["start_line"]
                curr_end = candidates[cand_idx]["end_line"]

            elif cmd == "p":
                cand_idx = (cand_idx - 1) % len(candidates)
                curr_start = candidates[cand_idx]["start_line"]
                curr_end = candidates[cand_idx]["end_line"]

            elif cmd == "[":
                if curr_start > 1:
                    curr_start -= 1
                    curr_end = max(curr_start, curr_end - 1)

            elif cmd == "]":
                if curr_end < total_lines:
                    curr_end += 1
                    curr_start = min(curr_end, curr_start + 1)

            elif cmd == "{":
                shift = min(5, curr_start - 1)
                if shift > 0:
                    curr_start -= shift
                    curr_end = max(curr_start, curr_end - shift)

            elif cmd == "}":
                shift = min(5, total_lines - curr_end)
                if shift > 0:
                    curr_end += shift
                    curr_start = min(curr_end, curr_start + shift)

            elif cmd == "+":
                curr_start = max(1, curr_start - 1)
                curr_end = min(total_lines, curr_end + 1)

            elif cmd == "-":
                if curr_end > curr_start:
                    curr_start = min(curr_end, curr_start + 1)
                    curr_end = max(curr_start, curr_end - 1)

            elif cmd == "+t":
                curr_start = max(1, curr_start - 1)

            elif cmd == "-t":
                if curr_start < curr_end:
                    curr_start += 1

            elif cmd == "+b":
                curr_end = min(total_lines, curr_end + 1)

            elif cmd == "-b":
                if curr_end > curr_start:
                    curr_end -= 1

            elif cmd.startswith("r ") or cmd.startswith("r:"):
                parts = cmd.replace(":", " ").split()[1:]
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    s, e = int(parts[0]), int(parts[1])
                    if 1 <= s <= e <= total_lines:
                        curr_start, curr_end = s, e
                    else:
                        console.print(f"[red]Range out of bounds. File has 1-{total_lines} lines.[/red]")
                else:
                    console.print("[red]Invalid format. Use 'r <start_line> <end_line>'.[/red]")

            elif cmd == "v":
                cand_text = "".join(source_lines[curr_start - 1 : curr_end])
                replace_text = block.get("replace", "")
                console.print(Rule(f"[bold cyan]Diff: Current Window (Lines {curr_start}-{curr_end}) vs Replacement[/bold cyan]"))
                sink = _ConsoleDiffSink(console)
                render_word_diff(cand_text, replace_text, sink)

            elif cmd in ("?", "help"):
                console.print(Rule("[bold blue]Hunk Adjuster Commands[/bold blue]"))
                console.print("  [cyan]y[/cyan]            Accept current window as the replacement target")
                console.print("  [cyan]n[/cyan] / [cyan]p[/cyan]        Next / Previous candidate partial match")
                console.print("  [cyan]\\[[/cyan] / [cyan]\\][/cyan]        Shift window Up / Down by 1 line")
                console.print("  [cyan]{[/cyan] / [cyan]}[/cyan]        Shift window Up / Down by 5 lines")
                console.print("  [cyan]+[/cyan] / [cyan]-[/cyan]        Expand / Shrink window top and bottom by 1 line")
                console.print("  [cyan]+t[/cyan] / [cyan]-t[/cyan]      Expand / Shrink top boundary by 1 line")
                console.print("  [cyan]+b[/cyan] / [cyan]-b[/cyan]      Expand / Shrink bottom boundary by 1 line")
                console.print("  [cyan]r <s> <e>[/cyan]   Set explicit line range (1-based)")
                console.print("  [cyan]v[/cyan]            View word-level diff preview with replacement")
                console.print("  [cyan]q[/cyan]            Abort and return to file list")
            else:
                console.print(f"[yellow]Unknown command '{cmd}'. Type '?' for adjuster help.[/yellow]")

    def _handle_human_correct(self) -> None:
        if self.selected_idx is None or not self.payload:
            console.print("[yellow]No file selected. Type a file number first.[/yellow]")
            return

        files = self.payload.get("files", [])
        if not (0 <= self.selected_idx < len(files)):
            return

        f = files[self.selected_idx]
        if f.get("action", "").lower() != "modify":
            console.print("[yellow]Human Correct is only available for modified files.[/yellow]")
            return

        path = f.get("path", "")
        full_path = os.path.join(self.root_dir, path)
        if not os.path.exists(full_path):
            console.print(f"[red]Target file does not exist locally: {path}[/red]")
            return

        old_text = safe_read_file(full_path)
        blocks = f.get("search_replace", [])
        failing_blocks = [(i, b) for i, b in enumerate(blocks) if "_candidates" in b]

        if not failing_blocks:
            console.print("[yellow]No fixable blocks with partial matches found in this file.[/yellow]")
            return

        for block_idx, block in failing_blocks:
            console.print(Rule(f"[bold blue]Human Correct: {path} (Block {block_idx + 1}/{len(blocks)})[/bold blue]"))
            resolved = self._adjust_block_hunk(f, block, block_idx, old_text)
            if not resolved:
                console.print(f"[yellow]Human correction cancelled for block {block_idx + 1}.[/yellow]")
                break

        validate_file_obj(f, self.root_dir, self.known_files, web_mode=self.web_mode)
        self._print_files_table()
        self._print_selected_details()

    def _handle_json_fix(self) -> None:
        if not self.broken_json_content:
            console.print("[yellow]No broken JSON payload recorded to fix.[/yellow]")
            return
        fd, temp_path = tempfile.mkstemp(suffix=".json", text=True)
        os.close(fd)
        try:
            with open(temp_path, "w", encoding="utf-8") as h:
                h.write(self.broken_json_content)
            console.print(f"[dim]Launching {editor_display_name()} to repair JSON...[/dim]")
            if run_editor(temp_path):
                with open(temp_path, "r", encoding="utf-8") as h:
                    fixed = h.read()
                if fixed != self.broken_json_content:
                    pyperclip.copy(fixed)
                    console.print("[green]Fixed JSON copied to clipboard. Reloading...[/green]")
                    self.reload_inbound(fixed)
        finally:
            try:
                os.remove(temp_path)
            except OSError:
                pass

    def _handle_commit(self) -> dict | None:
        if not self.payload:
            console.print("[yellow]No payload loaded.[/yellow]")
            return None
        msg = self.payload.get("commit_message", "Auto-commit from AI agent")
        files = self.payload.get("files", [])
        applied = [f for f in files if f.get("_status") == "applied"]
        paths = [f.get("path") for f in applied if f.get("path") and f.get("action", "").lower() != "command"]

        if not paths and not any(f.get("action", "").lower() == "command" for f in applied):
            console.print("[yellow]No applied changes to commit.[/yellow]")
            return None

        if not self._settle_open_blanks(paths):
            return None

        if len(applied) < len(files):
            console.print("[yellow]Not all changes have been applied.[/yellow]")
            try:
                ans = console.input("[bold yellow]Are you sure you want to commit? (y/N): [/bold yellow]").strip().lower()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow]Commit cancelled.[/yellow]")
                return None
            if ans not in ("y", "yes"):
                console.print("[yellow]Commit cancelled.[/yellow]")
                return None

        commit_hash = None
        if self.tfs_mode:
            changeset, warnings, error = commit_tfs(self.root_dir, msg, applied, paths)
            for w in warnings:
                console.print(f"[yellow]TFS warning: {w}[/yellow]")
            if error:
                console.print(f"[bold red]TFS commit error: {error}[/bold red]")
                return None
            commit_hash = f"CS{changeset}" if changeset else None
            console.print(f"[bold green]Changes checked into TFS as changeset #{changeset}![/bold green]")
        else:
            commit_hash, warnings, error = commit_git(self.root_dir, msg, paths)
            for w in warnings:
                console.print(f"[yellow]Git warning: {w}[/yellow]")
            if error:
                console.print(f"[bold red]{error}[/bold red]")
                return None
            if commit_hash:
                console.print(f"[bold green]Changes committed to git ({commit_hash})![/bold green]")
            else:
                console.print("[yellow]No git-tracked changes needed to be committed.[/yellow]")

        return {
            "commit_message": msg,
            "files": self.payload.get("files", []),
            "commit_hash": commit_hash,
        }

    def _handle_consult(self, consult_data: dict) -> None:
        """Runs one consult round trip and puts the results on the clipboard."""
        if not self.consult_mode:
            console.print("[yellow]A CONSULT payload was ignored because consult mode is off. Run with --consult.[/yellow]")
            return
        from combinecopy.consult_cli import run_consult_cli
        result = run_consult_cli(
            consult_data.get("queries", []),
            self.root_dir,
            known_files=self.known_files,
            transport=self.consult_transport,
            answer_budget=self.consult_answer_budget,
            read_inbound_text=self._read_inbound_text,
        )
        if not result:
            console.print("[yellow]Consultation cancelled.[/yellow]")
            return
        try:
            outcome = complete_consultation(result)
        except Exception as e:
            console.print(f"[bold red]Could not assemble the consultation results: {e}[/bold red]")
            return
        if outcome["on_clipboard"]:
            console.print("[bold green]Consultation results copied to your clipboard.[/bold green] Paste them back into the local model's chat.")
        elif outcome["where"]:
            console.print(f"[bold yellow]Clipboard unavailable; results written to {outcome['where']}.[/bold yellow]")
        else:
            console.print("[bold red]Could not deliver the results to the clipboard or the outbox.[/bold red]")
            return
        console.print(
            f"[dim]{outcome['answered']} of {outcome['total']} answered. "
            f"{outcome['logged']} new answer(s) saved to the consult log.[/dim]"
        )

    # --- rehab ------------------------------------------------------------

    def _prepare_rehab_text(self, f: dict, path: str, old_text: str, new_text: str) -> str:
        """Opens any cloze blanks, and keeps a snapshot of the change for the quiz."""
        final_text = new_text
        if self.rehab_level == "cloze" and not self.web_mode:
            final_text, notes = apply_blanks(new_text, f, path, root_dir=self.root_dir)
            for note in notes:
                console.print(f"[magenta]{escape(note)}[/magenta]")
        f["_rehab_old"] = old_text
        f["_rehab_new"] = final_text
        return final_text

    def _selected_file(self) -> dict | None:
        if self.selected_idx is None or not self.payload:
            console.print("[yellow]No file selected. Type a file number first.[/yellow]")
            return None
        files = self.payload.get("files", [])
        if not 0 <= self.selected_idx < len(files):
            return None
        return files[self.selected_idx]

    def _show_applied_change(self, f: dict) -> None:
        old_text = f.get("_rehab_old", "")
        new_text = f.get("_rehab_new", "")
        console.print(Rule(f"[bold blue]Change in {escape(f.get('path', ''))}[/bold blue]"))
        if old_text == new_text:
            console.print("[dim]No change was recorded for this file.[/dim]")
            return
        render_word_diff(old_text, new_text, _ConsoleDiffSink(console))

    def _run_quiz(self, idx: int, force: bool = False) -> None:
        files = self.payload.get("files", []) if self.payload else []
        if not 0 <= idx < len(files):
            return
        f = files[idx]
        questions = f.get("quiz") or []
        due = force or (self.rehab_level in QUIZ_LEVELS and not f.get("_quiz_done"))
        if not questions or not due or f.get("_status") != "applied":
            return
        f["_quiz_done"] = True
        path = f.get("path", "")
        console.print(f"\n[bold magenta]Rehab quiz for {escape(path)}[/bold magenta] [dim](type v at any question to see the change)[/dim]")
        results = ask_quiz_cli(console, questions, show_change=lambda: self._show_applied_change(f))
        correct, answered, total = record_quiz_results(results, path, enabled=self.rehab_journal)
        skipped = total - answered
        tail = f", {skipped} skipped" if skipped else ""
        console.print(f"[bold magenta]Quiz: {correct}/{total} correct{tail}.[/bold magenta]")

    def _print_blank_status(self, path: str) -> list:
        blanks = open_blanks_for(self.root_dir, path)
        if not blanks:
            return blanks
        console.print(f"[bold magenta]{len(blanks)} open blank(s) in {escape(path)}.[/bold magenta] Write the missing line(s) between each TODO(rehab-N) and END(rehab-N) marker, then:")
        console.print("  [cyan]k[/cyan] check  |  [cyan]n[/cyan] next hint  |  [cyan]g[/cyan] fill in the AI version")
        for blank in blanks:
            concept = escape(blank.get("concept") or "")
            console.print(f"  [magenta]rehab-{blank['id']}[/magenta] {concept}")
        return blanks

    def _handle_rehab(self) -> None:
        f = self._selected_file()
        if f is None:
            return
        blanks = self._print_blank_status(f["path"]) if f.get("path") else []
        if f.get("quiz"):
            if f.get("_status") != "applied":
                console.print("[yellow]Apply the file first ('a'). Its quiz runs right after it lands.[/yellow]")
                return
            self._run_quiz(self.selected_idx, force=True)
            return
        if not blanks:
            console.print("[yellow]This file has no rehab quiz or open blanks.[/yellow]")

    def _blank_path(self) -> str | None:
        f = self._selected_file()
        if f is None or not f.get("path"):
            return None
        return f["path"]

    def _handle_blank_hint(self) -> None:
        path = self._blank_path()
        if path is None:
            return
        hint = reveal_next_rung(self.root_dir, path)
        if hint.get("error"):
            console.print(f"[yellow]{hint['error']}[/yellow]")
            return
        if hint.get("exhausted"):
            console.print(f"[yellow]No more hints for rehab-{hint['id']}. Press 'g' to fill in the AI version.[/yellow]")
            return
        console.print(f"[bold magenta]Hint {hint['rung']}/{hint['total']} for rehab-{hint['id']}:[/bold magenta] {escape(hint['text'])}")

    def _handle_blank_check(self) -> None:
        path = self._blank_path()
        if path is None:
            return
        results = check_blanks(self.root_dir, path, journal=self.rehab_journal)
        if not results:
            console.print("[yellow]This file has no open rehab blanks.[/yellow]")
            return
        for result in results:
            self._print_check_result(result)
        mismatched = [result["id"] for result in results if result["status"] == "mismatch"]
        if not mismatched:
            return
        try:
            answer = console.input("[bold]n = next hint, k = keep your version anyway, g = take the AI version, Enter = keep working: [/bold]").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return
        if answer == "n":
            self._handle_blank_hint()
        elif answer == "k":
            accept_attempts(self.root_dir, path, mismatched, journal=self.rehab_journal)
            console.print(f"[green]Kept your version for {len(mismatched)} blank(s).[/green]")
        elif answer == "g":
            self._handle_blank_fill(ids=mismatched)

    def _print_check_result(self, result: dict) -> None:
        label = f"rehab-{result['id']}"
        status = result["status"]
        if status == "solved":
            console.print(f"[bold green]✓ {label} solved.[/bold green] The markers are gone and your code stays.")
        elif status == "mismatch":
            console.print(f"[bold red]✗ {label} is not quite right yet.[/bold red]")
        elif status == "empty":
            console.print(f"[yellow]{label} is still empty. Write it between its TODO and END markers.[/yellow]")
        elif status == "missing":
            console.print(f"[yellow]The markers for {label} are gone. Press 'g' to drop it.[/yellow]")
        elif status == "error":
            console.print(f"[bold red]Could not update the file for {label}: {escape(result.get('error', ''))}[/bold red]")

    def _handle_blank_fill(self, ids=None) -> None:
        path = self._blank_path()
        if path is None:
            return
        results = fill_blanks(self.root_dir, path, ids=ids, journal=self.rehab_journal)
        if not results:
            console.print("[yellow]This file has no open rehab blanks.[/yellow]")
            return
        for result in results:
            label = f"rehab-{result['id']}"
            if result["status"] == "revealed":
                console.print(Rule(f"[bold magenta]{label}: your attempt vs the AI version[/bold magenta]"))
                render_word_diff(result["attempt"], result["answer"], _ConsoleDiffSink(console))
            elif result["status"] == "lost":
                console.print(f"[yellow]The markers for {label} were gone, so it was dropped.[/yellow]")
            elif result["status"] == "error":
                console.print(f"[bold red]Could not update the file for {label}: {escape(result.get('error', ''))}[/bold red]")

    def _settle_open_blanks(self, paths: list) -> bool:
        """Never commits stubs: open blanks are filled first, or the commit stops."""
        count = count_open_blanks(self.root_dir, paths)
        if not count:
            return True
        try:
            answer = console.input(f"[bold yellow]{count} rehab blank(s) are still open. Fill them with the AI version before committing? (Y/n): [/bold yellow]").strip().lower()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[yellow]Commit cancelled.[/yellow]")
            return False
        if answer in ("n", "no"):
            console.print("[yellow]Commit cancelled. Finish the blanks with 'k', or fill them with 'g'.[/yellow]")
            return False
        for path in paths:
            fill_blanks(self.root_dir, path, journal=self.rehab_journal)
        console.print("[green]Filled the open blanks with the AI version.[/green]")
        return True

    def _warn_open_blanks(self) -> None:
        paths = [f.get("path") for f in self.session_applied_files if f.get("path")]
        count = count_open_blanks(self.root_dir, paths)
        if count:
            console.print(f"[yellow]{count} rehab blank(s) are still open in your files. Finish them later with combineCopy --rehab-review.[/yellow]")

    def reload_inbound(self, explicit_text: str | None = None) -> None:
        content = explicit_text if explicit_text is not None else self._read_inbound_text()
        if not content:
            console.print(f"[yellow]Clipboard is empty. (Inbox: {INBOX_DIR})[/yellow]")
            return
        consult_data = extract_consult_payload(content, prefer_xml=self.xml_mode)
        if consult_data is not None:
            self._handle_consult(consult_data)
            return
        exec_data, task_data, err = self._parse_payload_string(content)
        if task_data:
            console.print("[green]Task division payload detected. Opening the task manager.[/green]")
            self._task_handoff = {"type": "task_division", "data": task_data}
            return
        if exec_data:
            self._load_payload(exec_data)
            console.print(f"[green]Loaded execution payload ({len(exec_data.get('files', []))} file(s)).[/green]")
            self._print_files_table()
            return
        if err:
            console.print(f"[bold red]Failed to parse execution JSON: {err['error']}[/bold red]")
            console.print("[dim]Press 'f' to open and fix in your editor, or 'e' to copy the error.[/dim]")
            return
        console.print("[yellow]No valid EXECUTION or TASK payload found on clipboard.[/yellow]")

    def _parse_chain(self, raw: str) -> list[str]:
        """Splits one input line into command tokens.

        With chaining off this always returns the line untouched, so the
        listener behaves exactly as it did before the setting existed.
        """
        if not self.chain_mode:
            return [raw]
        if raw in self._WORD_COMMANDS or raw.isdigit():
            return [raw]

        tokens: list[str] = []
        index = 0
        total = len(raw)
        # Bounded: index strictly increases on every branch below.
        while index < total:
            char = raw[index]
            if char.isdigit():
                start = index
                while index < total and raw[index].isdigit():
                    index += 1
                tokens.append(raw[start:index])
                continue
            if char not in self._SINGLE_COMMANDS:
                # A single unrecognised character means we do not understand the
                # line at all. Executing a prefix of it would be worse than
                # refusing, so hand it back whole for the usual error message.
                return [raw]
            tokens.append(char)
            index += 1
        return tokens or [raw]

    def _dispatch(self, cmd: str):
        """Runs exactly one command token.

        Returns None to continue, 'stop' to abort the rest of a chain, 'quit'
        to end the session, or a dict when a commit succeeded.
        """
        if cmd.isdigit():
            idx = int(cmd) - 1
            if self.payload and 0 <= idx < len(self.payload.get("files", [])):
                self.selected_idx = idx
                self._print_selected_details()
                return None
            console.print("[red]Invalid file number.[/red]")
            return "stop"

        if cmd == "v":
            self._render_selected_diff()

        elif cmd == "a":
            if self.selected_idx is None:
                console.print("[yellow]No file selected. Type a file number first.[/yellow]")
                return "stop"
            applied = self._apply_file_idx(self.selected_idx)
            self._print_files_table()
            if not applied:
                return "stop"
            self._run_quiz(self.selected_idx)

        elif cmd == "A":
            if not self.payload:
                console.print("[yellow]No payload loaded.[/yellow]")
                return "stop"
            pending = [i for i, f in enumerate(self.payload.get("files", [])) if f.get("_status") == "pending"]
            failed = False
            for i in pending:
                if not self._apply_file_idx(i):
                    failed = True
                    continue
                self._run_quiz(i)
            self._print_files_table()
            if failed:
                return "stop"

        elif cmd == "d":
            if self.selected_idx is None or not self.payload:
                console.print("[yellow]No file selected.[/yellow]")
                return "stop"
            self.payload["files"][self.selected_idx]["_status"] = "discarded"
            console.print(f"[yellow]Discarded change for file #{self.selected_idx + 1}.[/yellow]")
            self._print_files_table()

        elif cmd == "D":
            if not self.payload:
                console.print("[yellow]No payload loaded.[/yellow]")
                return "stop"
            for f in self.payload.get("files", []):
                if f.get("_status") == "pending":
                    f["_status"] = "discarded"
            console.print("[yellow]Discarded all pending changes.[/yellow]")
            self._print_files_table()

        elif cmd == "c":
            res = self._handle_commit()
            if res is None:
                return "stop"
            return res

        elif cmd == "m":
            self._handle_meld()

        elif cmd == "f":
            self._handle_json_fix()

        elif cmd == "r":
            self.reload_inbound()
            if self._task_handoff is not None:
                return self._task_handoff

        elif cmd == "e":
            if self.json_error_text:
                pyperclip.copy(self.json_error_text)
                console.print("[green]Copied JSON syntax error to clipboard.[/green]")
            elif self.selected_idx is not None and self.payload:
                f = self.payload["files"][self.selected_idx]
                errs = f.get("_errors", [])
                if errs:
                    msg = f"ACTION FAILED VALIDATION FOR {f.get('path', 'unknown')}:\n" + "\n".join(f"- {e}" for e in errs)
                    pyperclip.copy(msg)
                    console.print("[green]Copied file validation error to clipboard.[/green]")
                else:
                    console.print("[yellow]Selected file has no errors.[/yellow]")
            else:
                console.print("[yellow]No error available to copy.[/yellow]")

        elif cmd in ("?", "help"):
            self._print_help()

        elif cmd in ("l", "list"):
            self._print_files_table()

        elif cmd in ("i", "md", "markdown", "info"):
            self._print_markdown()

        elif cmd in ("q", "quit", "exit"):
            self._warn_open_blanks()
            return "quit"

        # NOT IMPLEMENTED: Partial Add
        elif cmd == "p":
            console.print("[yellow]Partial Add (p) is only supported in the full TUI. Run without --apply-cli.[/yellow]")

        elif cmd == "h":
            self._handle_human_correct()

        elif cmd == "t":
            self._handle_rehab()

        elif cmd == "n":
            self._handle_blank_hint()

        elif cmd == "k":
            self._handle_blank_check()

        elif cmd == "g":
            self._handle_blank_fill()

        else:
            console.print(f"[yellow]Unknown command '{cmd}'. Type '?' for help.[/yellow]")
            return "stop"

        return None

    def run(self) -> dict | None:
        console.print(Rule("[bold blue]CLI Apply Listener[/bold blue]"))
        if self.chain_mode:
            console.print("[dim]Command chaining is on: '5m' and 'ac' work as a single entry.[/dim]")
        if self.ignore_initial_clipboard and not self.mobile_mode:
            # The clipboard still holds the prompt that was just copied. Its
            # system instructions contain example payloads, so reading it now
            # would report a bogus parse error.
            console.print("[dim]Waiting for the model's payload. Copy it, then press 'r' to load it.[/dim]")
        else:
            console.print("[dim]Checking clipboard for execution payload...[/dim]")
            self.reload_inbound()
            if self._task_handoff is not None:
                return self._task_handoff

        while True:
            try:
                raw = console.input("\n[bold cyan]apply[/bold cyan]> ").strip()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[yellow]Apply listener exiting.[/yellow]")
                return self._summary_result(None)

            if not raw:
                continue

            tokens = self._parse_chain(raw)
            for position, token in enumerate(tokens):
                outcome = self._dispatch(token)
                if outcome == "quit":
                    return self._summary_result(None)
                if isinstance(outcome, dict):
                    return outcome
                if outcome == "stop":
                    remaining = len(tokens) - position - 1
                    if remaining > 0:
                        console.print(
                            f"[yellow]Chain stopped at step {position + 1} ('{token}'); "
                            f"{remaining} remaining step(s) skipped.[/yellow]"
                        )
                    break

    def _summary_result(self, commit_hash: str | None) -> dict | None:
        """Always returns a session summary dictionary upon quitting or finishing."""
        if self.payload and self.payload.get("phase") == "TASK":
            return {"type": "task_division", "data": self.payload}
        files = getattr(self, "session_applied_files", [])
        if not files and self.payload:
            files = [f for f in self.payload.get("files", []) if f.get("_status") == "applied"]
        return {
            "commit_message": (self.payload.get("commit_message") if self.payload else "Not committed") or "Not committed",
            "files": files,
            "commit_hash": commit_hash,
        }

    def _print_help(self) -> None:
        console.print(Rule("[bold blue]Commands[/bold blue]"))
        console.print("  [cyan]<number>[/cyan]     Select file by index to inspect warnings/errors")
        console.print("  [cyan]v[/cyan]            View word-level diff of the selected file")
        console.print("  [cyan]a[/cyan]            Apply the selected file")
        console.print("  [cyan]A[/cyan]            Apply all pending files")
        console.print("  [cyan]d[/cyan] / [cyan]D[/cyan]        Discard selected file / Discard all pending")
        console.print("  [cyan]m[/cyan]            Open selected file diff in Meld (folds edits back)")
        console.print("  [cyan]f[/cyan]            Open broken JSON in your editor to repair and reload")
        console.print("  [cyan]h[/cyan]            Human Correct failing search block via interactive hunk adjuster")
        console.print("  [cyan]c[/cyan]            Commit applied changes to VCS (Git or TFS)")
        console.print("  [cyan]r[/cyan]            Reload inbound payload from clipboard / inbox")
        console.print("  [cyan]e[/cyan]            Copy validation or JSON error to clipboard")
        console.print("  [cyan]l[/cyan]            Reprint the file status table")
        console.print("  [cyan]i[/cyan] / [cyan]md[/cyan]       View the AI's markdown notes from the payload")
        console.print("  [cyan]t[/cyan]            Rehab: retake the selected file's quiz, or list its open blanks")
        console.print("  [cyan]n[/cyan]            Rehab: next hint for the selected file's open blank")
        console.print("  [cyan]k[/cyan]            Rehab: check your attempt at the selected file's blanks")
        console.print("  [cyan]g[/cyan]            Rehab: fill the selected file's blanks with the AI version")
        console.print("  [cyan]q[/cyan]            Quit session and show summary")
        if self.chain_mode:
            console.print(Rule("[bold blue]Chaining[/bold blue]"))
            console.print("  Chaining is [green]on[/green], so several commands can share one line.")
            console.print("  [cyan]5m[/cyan]           Select file 5, then open it in Meld")
            console.print("  [cyan]ac[/cyan]           Apply the selected file, then commit")
            console.print("  [cyan]3ac[/cyan]          Select file 3, apply it, then commit")
            console.print("  [dim]A chain stops at the first step that fails.[/dim]")
            console.print("  [dim]An unrecognised character rejects the whole line.[/dim]")


def run_apply_cli(
    root_dir: str,
    known_files: list[str] | None = None,
    revert_mode: bool = False,
    ignore_initial_clipboard: bool = False,
    web_mode: bool = False,
    tfs_mode: bool = False,
    xml_mode: bool = False,
    consult_mode: bool = False,
    rehab_mode=False,
    rehab_journal: bool = False,
    mobile_mode: bool = False,
    chain_mode: bool = False,
    consult_transport: str = "clipboard",
    consult_answer_budget: int = 250,
) -> dict | None:
    """Runs the CLI apply listener session."""
    session = ApplyCliSession(
        root_dir=root_dir,
        known_files=known_files,
        revert_mode=revert_mode,
        ignore_initial_clipboard=ignore_initial_clipboard,
        web_mode=web_mode,
        tfs_mode=tfs_mode,
        xml_mode=xml_mode,
        consult_mode=consult_mode,
        rehab_mode=rehab_mode,
        rehab_journal=rehab_journal,
        mobile_mode=mobile_mode,
        chain_mode=chain_mode,
        consult_transport=consult_transport,
        consult_answer_budget=consult_answer_budget,
    )
    return session.run()
