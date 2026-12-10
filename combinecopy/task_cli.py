"""Plain-terminal task manager for Large Task Mode (--divide).

One session carries a whole mega task: copy a sub-task's prompt, paste it
into a fresh chat, apply the model's payload, commit, and move on to the next
sub-task. Progress lives in .cc_tasks.json, so quitting halfway is safe.
"""

import os
import tempfile

from rich import box
from rich.markup import escape
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from combinecopy.mobile.clipboard import read_text_once
from combinecopy.mobile.env import editor_display_name, run_editor
from combinecopy.task_core import (
    STATUS_ACTIVE,
    STATUS_DONE,
    STATUS_PENDING,
    TASKS_FILENAME,
    TaskSelection,
    build_task_prompt,
    next_pending_index,
    progress,
    save_tasks,
    set_status,
)
from combinecopy.tui.selection import run_file_selector
from combinecopy.utils import console, copy_to_clipboard, get_files_recursive, print_auto_summary

_MAX_COMMANDS = 1000
_MARKERS = {
    STATUS_PENDING: ('[ ]', 'yellow'),
    STATUS_ACTIVE: ('[/]', 'bold cyan'),
    STATUS_DONE: ('[x]', 'green'),
}
_HELP_ROWS = (
    ('Enter / g', 'Copy the selected task, or the next pending one'),
    ('g <num>', 'Copy a specific task, even one that is already done'),
    ('<num>', 'Select a task and show its prompt and files'),
    ('f', 'Change the files of the selected task in the file selector'),
    ('p', 'Edit the sub-prompt of the selected task in your editor'),
    ('a', 'Run the apply listener for the active task. A commit marks it done'),
    ('d [num]', 'Toggle a task between done and pending'),
    ('l', 'Reprint the task table'),
    ('?', 'Show this help'),
    ('q', 'Quit. Progress stays in ' + TASKS_FILENAME),
)


class TaskCliSession:
    """One task manager session over a normalised mega task."""

    def __init__(self, data, ctx, resolve_selection, run_apply):
        if not isinstance(data, dict) or not data.get('tasks'):
            raise ValueError('TaskCliSession needs normalised task data with at least one task.')
        if not callable(resolve_selection) or not callable(run_apply):
            raise TypeError('TaskCliSession needs callable resolve_selection and run_apply hooks.')
        self.data = data
        self.ctx = ctx
        self.resolve_selection = resolve_selection
        self.run_apply = run_apply
        self.selected = next_pending_index(data) or 0
        self._selections = {}
        self._last_prompt = ''

    # --- state ------------------------------------------------------------

    def _tasks(self):
        return self.data['tasks']

    def _save(self):
        if not save_tasks(self.ctx.root_dir, self.data):
            console.print(f'[bold red]Could not write {TASKS_FILENAME}. This step is not saved.[/bold red]')

    def _parse_index(self, token):
        """Returns the 0-based index for a 1-based task number, or None."""
        if not token.isdigit():
            console.print(f'[red]{escape(token)} is not a task number.[/red]')
            return None
        idx = int(token) - 1
        total = len(self._tasks())
        if not 0 <= idx < total:
            console.print(f'[red]Pick a task from 1 to {total}.[/red]')
            return None
        return idx

    def _active_index(self):
        """The task an apply belongs to: the selected one if active, else any active one."""
        tasks = self._tasks()
        if tasks[self.selected]['status'] == STATUS_ACTIVE:
            return self.selected
        for idx, task in enumerate(tasks):
            if task['status'] == STATUS_ACTIVE:
                return idx
        return self.selected

    def _advance(self):
        upcoming = next_pending_index(self.data, start=self.selected)
        if upcoming is not None:
            self.selected = upcoming

    # --- display ----------------------------------------------------------

    def _print_table(self):
        done, total = progress(self.data)
        name = escape(self.data.get('mega_task_name', ''))
        table = Table(title=f'{name}  ({done}/{total} done)', box=box.ROUNDED, title_justify='left')
        table.add_column('#', style='dim', no_wrap=True)
        table.add_column('Status', no_wrap=True)
        table.add_column('Task')
        table.add_column('Context', style='dim', no_wrap=True)
        for idx, task in enumerate(self._tasks()):
            marker, style = _MARKERS.get(task['status'], _MARKERS[STATUS_PENDING])
            prefix = '>' if idx == self.selected else ' '
            table.add_row(f'{prefix}{idx + 1}', Text(marker, style=style), Text(task['task_name']), _context_label(task))
        console.print(table)

    def _print_hint(self):
        console.print('[dim]Enter copy next  |  <num> inspect  |  a apply  |  d done  |  ? help  |  q quit[/dim]')

    def _print_details(self, idx):
        task = self._tasks()[idx]
        _, style = _MARKERS.get(task['status'], _MARKERS[STATUS_PENDING])
        title = f'{idx + 1}. ' + escape(task['task_name'])
        body = Text(task['sub_prompt'] or '(this task has no sub-prompt)')
        console.print(Panel(body, title=title, title_align='left', border_style=style))
        for path in task['files']:
            console.print('  [green]file[/green]     ' + escape(path))
        for entry in task['functions']:
            symbols = escape(entry['path']) + ' -> ' + escape(', '.join(entry['names']))
            console.print('  [yellow]symbols[/yellow]  ' + symbols)
        selection = self._selections.get(idx)
        if selection is not None:
            count = len(selection.found_files)
            console.print(f'[dim]{count} file(s) resolved into context.[/dim]')
        console.print('[dim]Enter copies this task  |  f change files  |  p edit prompt[/dim]')

    def _print_help(self):
        console.print(Rule('[bold blue]Task Manager Commands[/bold blue]'))
        for name, description in _HELP_ROWS:
            console.print(f'  [cyan]{escape(name):<11}[/cyan]{description}')

    # --- copying ----------------------------------------------------------

    def _copy_target(self, argument):
        if argument:
            return self._parse_index(argument)
        if self._tasks()[self.selected]['status'] != STATUS_DONE:
            return self.selected
        upcoming = next_pending_index(self.data, start=self.selected)
        if upcoming is None:
            console.print('[green]Every task is done. Use g <num> to copy one again, or q to quit.[/green]')
        return upcoming

    def _selection_for(self, idx):
        cached = self._selections.get(idx)
        if cached is not None:
            return cached
        task = self._tasks()[idx]
        request = {
            'files': list(task['files']),
            'functions': [dict(entry) for entry in task['functions']],
        }
        result = self.resolve_selection(request)
        if not result or result[0] is None:
            return None
        found, important, partials, missing, search_report = result
        selection = TaskSelection(
            list(found),
            list(important or []),
            dict(partials or {}),
            list(missing or []),
            list(search_report or []),
        )
        self._selections[idx] = selection
        return selection

    def _action_copy(self, argument=''):
        idx = self._copy_target(argument)
        if idx is None:
            return
        selection = self._selection_for(idx)
        if selection is None:
            console.print('[yellow]Nothing was copied.[/yellow]')
            return
        if not selection.found_files:
            console.print('[yellow]No files resolved for this task. Press f to pick some, or use the prompt as it is.[/yellow]')
        task = self._tasks()[idx]
        prompt = build_task_prompt(task, selection, self.ctx)
        if not copy_to_clipboard(prompt):
            return
        self._last_prompt = prompt
        self.selected = idx
        if task['status'] != STATUS_DONE:
            set_status(task, STATUS_ACTIVE)
            self._save()
        name = escape(task['task_name'])
        count = len(selection.found_files)
        console.print(f'[bold green]Copied task {idx + 1}: {name}[/bold green] [dim]({count} file(s) in context)[/dim]')
        console.print('[dim]Paste it into a fresh chat. Once the model sends its EXECUTION payload, copy it and press a.[/dim]')

    # --- editing ----------------------------------------------------------

    def _action_files(self):
        idx = self.selected
        selection = self._selection_for(idx)
        if selection is None:
            return
        ctx = self.ctx
        with console.status('[bold green]Scanning workspace...[/bold green]', spinner='dots'):
            scanned = get_files_recursive(ctx.root_dir, 0, ctx.max_depth, ctx.ext_filters, exclude_dirs=ctx.exclude_dirs)
        # A resolved file can sit outside the scan filters. Offering only the
        # scan would silently drop it.
        for path in selection.found_files:
            if path not in scanned:
                scanned.append(path)
        picked = run_file_selector(
            ctx.root_dir,
            scanned,
            ast_mode=bool(getattr(ctx.args, 'file_culling', False)),
            preselected_files=list(selection.found_files),
            preselected_partials=dict(selection.partial_files),
            function_map=bool(getattr(ctx.args, 'function_map', False)),
            preselected_important=list(selection.important_files),
        )
        if picked is None:
            console.print('[yellow]Selection cancelled; the files are unchanged.[/yellow]')
            return
        found, important, partials = picked
        self._selections[idx] = TaskSelection(
            list(found),
            list(important or []),
            dict(partials or {}),
            list(selection.missing),
            list(selection.search_report),
        )
        console.print(f'[green]Task {idx + 1} now has {len(found)} file(s) in context.[/green]')

    def _action_prompt(self):
        task = self._tasks()[self.selected]
        edited = _edit_in_editor(task['sub_prompt'], getattr(self.ctx.args, 'editor', None))
        if edited is None:
            return
        edited = edited.strip()
        if not edited:
            console.print('[yellow]A sub-prompt cannot be empty, so it was left unchanged.[/yellow]')
            return
        if edited == task['sub_prompt']:
            console.print('[dim]Sub-prompt unchanged.[/dim]')
            return
        task['sub_prompt'] = edited
        self._save()
        console.print(f'[green]Sub-prompt for task {self.selected + 1} updated.[/green]')

    def _action_toggle(self, argument=''):
        idx = self._parse_index(argument) if argument else self.selected
        if idx is None:
            return
        task = self._tasks()[idx]
        new_status = STATUS_PENDING if task['status'] == STATUS_DONE else STATUS_DONE
        set_status(task, new_status)
        self._save()
        if new_status == STATUS_DONE and idx == self.selected:
            self._advance()
        self._print_table()

    def _action_select(self, token):
        idx = self._parse_index(token)
        if idx is None:
            return
        self.selected = idx
        self._print_details(idx)

    # --- applying ---------------------------------------------------------

    def _clipboard_holds_prompt(self):
        """True when the clipboard still holds the task prompt rather than a payload."""
        if not self._last_prompt or getattr(self.ctx.args, 'mobile', False):
            return False
        current = read_text_once()
        return bool(current) and current.strip() == self._last_prompt.strip()

    def _action_apply(self):
        idx = self._active_index()
        selection = self._selections.get(idx)
        known_files = list(selection.found_files) if selection else []
        waiting = self._clipboard_holds_prompt()
        name = escape(self._tasks()[idx]['task_name'])
        console.print(Rule(f'[bold blue]Apply: task {idx + 1}, {name}[/bold blue]'))
        if waiting:
            console.print('[dim]Your clipboard still holds the task prompt, so the listener waits for the payload.[/dim]')
        result = self.run_apply(known_files, waiting)
        self._absorb_apply_result(idx, result)

    def _absorb_apply_result(self, idx, result):
        if isinstance(result, dict) and result.get('type') == 'task_division':
            console.print('[yellow]The listener caught a new TASK payload. It was ignored so this plan is not overwritten. Quit and run combineCopy --apply to replace the plan.[/yellow]')
            self._print_table()
            return
        if not result:
            console.print('[dim]The listener closed without applying anything.[/dim]')
            self._print_table()
            return
        print_auto_summary(result)
        if result.get('commit_hash'):
            self._mark_done(idx)
        elif _applied_count(result) and self._confirm(f'Changes were applied but not committed. Mark task {idx + 1} done? (y/N): '):
            self._mark_done(idx)
        self._print_table()
        self._print_hint()

    def _confirm(self, question):
        try:
            answer = console.input(f'[bold yellow]{question}[/bold yellow]').strip().lower()
        except (KeyboardInterrupt, EOFError):
            return False
        return answer in ('y', 'yes')

    def _mark_done(self, idx):
        set_status(self._tasks()[idx], STATUS_DONE)
        self._save()
        console.print(f'[bold green]Task {idx + 1} marked done.[/bold green]')
        self.selected = idx
        self._advance()
        done, total = progress(self.data)
        if done == total:
            console.print(f'[bold green]All {total} tasks are done.[/bold green] [dim]Press q to finish.[/dim]')

    # --- loop -------------------------------------------------------------

    def _dispatch(self, raw):
        """Runs one command line. Returns 'quit' to end the session, otherwise None."""
        command, _, argument = raw.partition(' ')
        command = command.lower()
        argument = argument.strip()
        if command in ('q', 'quit', 'exit'):
            return 'quit'
        handlers = {
            'f': self._action_files,
            'p': self._action_prompt,
            'a': self._action_apply,
            'l': self._print_table,
            'list': self._print_table,
            '?': self._print_help,
            'help': self._print_help,
        }
        if command in ('', 'g'):
            self._action_copy(argument)
        elif command.isdigit():
            self._action_select(command)
        elif command == 'd':
            self._action_toggle(argument)
        elif command in handlers:
            handlers[command]()
        else:
            console.print(f'[yellow]Unknown command {escape(raw)}. Type ? for help.[/yellow]')
        return None

    def run(self):
        name = escape(self.data.get('mega_task_name', ''))
        console.print(Rule(f'[bold blue]Task Manager: {name}[/bold blue]'))
        self._print_table()
        self._print_hint()
        for _ in range(_MAX_COMMANDS):
            console.print()
            try:
                raw = console.input('[bold cyan]tasks[/bold cyan]> ').strip()
            except (KeyboardInterrupt, EOFError):
                break
            if self._dispatch(raw) == 'quit':
                break
        else:
            console.print('[yellow]Too many commands; the task manager closed.[/yellow]')
        done, total = progress(self.data)
        console.print(f'[dim]{done}/{total} task(s) done. Progress is saved in {TASKS_FILENAME}; resume with combineCopy --tasks.[/dim]')


def _context_label(task):
    files = len(task.get('files') or [])
    symbols = sum(len(entry['names']) for entry in task.get('functions') or [])
    label = f'{files} file(s)'
    return label + f', {symbols} symbol(s)' if symbols else label


def _applied_count(result):
    files = result.get('files') or []
    return sum(1 for item in files if isinstance(item, dict) and item.get('_status') == 'applied')


def _edit_in_editor(text, editor_override=None):
    """Opens text in the configured editor. Returns the edited text, or None on failure."""
    fd, path = tempfile.mkstemp(prefix='combineCopy_task_', suffix='.md', text=True)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text or '')
        console.print(f'[dim]Opening {escape(editor_display_name(editor_override))}. Save and close to continue.[/dim]')
        if not run_editor(path, custom_override=editor_override):
            console.print('[red]The editor could not be launched.[/red]')
            return None
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read()
    except OSError as error:
        console.print(f'[red]Editing failed: {escape(str(error))}[/red]')
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def run_task_cli(data, ctx, resolve_selection, run_apply):
    """Runs the task manager over normalised task data until the user quits.

    resolve_selection(request) returns the same 5-tuple as
    cli.resolve_selection_payload. run_apply(known_files, wait) runs the apply
    listener and returns its result. Both are injected so this module never
    imports cli.py.
    """
    TaskCliSession(data, ctx, resolve_selection, run_apply).run()
