"""Shared logic for Large Task Mode.

A planning model splits one sweeping request into sub-tasks, saved in
.cc_tasks.json. Each sub-task then runs as its own combineCopy prompt in a
fresh chat. This module owns the task file and the prompt for one sub-task;
task_cli.py is only the front end that drives them.
"""

import json
import os
import tempfile
from dataclasses import dataclass, field

from combinecopy.prompts import build_prompt, get_prune, get_system_prompt
from combinecopy.selection_search import build_search_note
from combinecopy.utils import generate_tree_string, get_git_repo_name, render_partial_content, safe_read_file

TASKS_FILENAME = '.cc_tasks.json'
STATUS_PENDING = 'pending'
STATUS_ACTIVE = 'active'
STATUS_DONE = 'done'
STATUSES = (STATUS_PENDING, STATUS_ACTIVE, STATUS_DONE)

# Every loop in this module is bounded by one of these.
MAX_TASKS = 100
_MAX_PATHS = 200
_MAX_NAMES = 50
_SEPARATOR = '-' * 35


@dataclass(frozen=True)
class TaskContext:
    """What a sub-task prompt needs from the run that started the task manager."""
    root_dir: str
    max_depth: int
    ext_filters: list | None
    exclude_dirs: list | None
    args: object
    custom_rules: str = ''


@dataclass
class TaskSelection:
    """The resolved file context for one sub-task."""
    found_files: list
    important_files: list
    partial_files: dict
    missing: list = field(default_factory=list)
    search_report: list = field(default_factory=list)


# --- task file --------------------------------------------------------------

def tasks_path(root_dir):
    return os.path.join(root_dir, TASKS_FILENAME)


def load_tasks(root_dir):
    """Returns (data, error). Both are None when there is no task file at all."""
    path = tasks_path(root_dir)
    if not os.path.exists(path):
        return None, None
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        return None, f'Could not read {TASKS_FILENAME}: {error}'
    data = normalize_tasks(raw)
    if data is None:
        return None, f'{TASKS_FILENAME} holds no usable tasks.'
    return data, None


def save_tasks(root_dir, data):
    """Writes the task file atomically. Returns False when it could not be written."""
    if not isinstance(data, dict) or not root_dir:
        return False
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(dir=root_dir, prefix='.cc_tasks_', suffix='.tmp', text=True)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, indent=4, ensure_ascii=False)
        os.replace(temp_path, tasks_path(root_dir))
        return True
    except OSError:
        _remove_quietly(temp_path)
        return False


def _remove_quietly(path):
    # Only a leftover temp file. The caller already reports the failed save.
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


# --- normalisation ----------------------------------------------------------

def normalize_tasks(raw):
    """Returns a clean copy of a TASK payload, or None when it has no usable tasks.

    Older task files only carry a `completed` flag. It is read as the status,
    and still written alongside it so older versions can read the file.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get('tasks'), list):
        return None
    tasks = []
    for position, item in enumerate(raw['tasks'][:MAX_TASKS]):
        task = _normalize_task(item, position)
        if task is not None:
            tasks.append(task)
    if not tasks:
        return None
    data = dict(raw)
    data['phase'] = 'TASK'
    data['mega_task_name'] = _text(raw.get('mega_task_name')) or 'Unnamed Task'
    data['tasks'] = tasks
    return data


def _normalize_task(item, position):
    if not isinstance(item, dict):
        return None
    task = dict(item)
    task['task_name'] = _text(item.get('task_name')) or f'Task {position + 1}'
    task['sub_prompt'] = _text(item.get('sub_prompt'))
    task['files'] = _clean_strings(item.get('files'))
    task['functions'] = _clean_functions(item.get('functions'))
    _write_status(task, _read_status(item))
    return task


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _clean_strings(raw, limit=_MAX_PATHS):
    if not isinstance(raw, list):
        return []
    values = [_text(value) for value in raw[:limit]]
    return [value for value in values if value]


def _clean_functions(raw):
    if not isinstance(raw, list):
        return []
    cleaned = []
    for entry in raw[:_MAX_PATHS]:
        if not isinstance(entry, dict):
            continue
        path = _text(entry.get('path'))
        names = _clean_strings(entry.get('names'), _MAX_NAMES)
        if path and names:
            cleaned.append({'path': path, 'names': names})
    return cleaned


# --- status -----------------------------------------------------------------

def _read_status(task):
    status = task.get('status')
    if status in STATUSES:
        return status
    return STATUS_DONE if task.get('completed') is True else STATUS_PENDING


def _write_status(task, status):
    task['status'] = status
    task['completed'] = status == STATUS_DONE


def set_status(task, status):
    """Sets one task's status, keeping the legacy `completed` flag in step."""
    if not isinstance(task, dict):
        raise TypeError('set_status needs a task dict.')
    if status not in STATUSES:
        raise ValueError(f'Unknown task status {status!r}.')
    _write_status(task, status)


def progress(data):
    """Returns (done, total) for a normalised mega task."""
    tasks = data.get('tasks') or [] if isinstance(data, dict) else []
    done = sum(1 for task in tasks if task.get('status') == STATUS_DONE)
    return done, len(tasks)


def next_pending_index(data, start=0):
    """Returns the first task at or after start that is not done, wrapping round, or None."""
    tasks = data.get('tasks') or [] if isinstance(data, dict) else []
    for offset in range(len(tasks)):
        idx = (start + offset) % len(tasks)
        if tasks[idx].get('status') != STATUS_DONE:
            return idx
    return None


# --- prompt -----------------------------------------------------------------

def build_task_prompt(task, selection, ctx):
    """Assembles the full combineCopy prompt for one sub-task."""
    if not isinstance(task, dict) or not isinstance(selection, TaskSelection):
        raise TypeError('build_task_prompt needs a task dict and a TaskSelection.')
    if not isinstance(ctx, TaskContext):
        raise TypeError('build_task_prompt needs a TaskContext.')
    options = _prompt_options(ctx.args)
    system_prompt = get_system_prompt(file_cull=True, divide=False, custom_rules=ctx.custom_rules, **options)
    file_context = _render_context(selection, ctx.root_dir, options)
    ast_map = generate_tree_string(
        selection.found_files,
        ctx.root_dir,
        include_signatures=bool(getattr(ctx.args, 'function_map', False)),
    )
    return build_prompt(
        user_request=task.get('sub_prompt', ''),
        file_context=file_context,
        ast_map=ast_map,
        file_cull=True,
        system_prompt=system_prompt,
        custom_rules=ctx.custom_rules,
        git_diff='',
        divide=False,
        tfs_mode=bool(getattr(ctx.args, 'tfs', False)),
        repo_name=get_git_repo_name(ctx.root_dir),
        **options,
    )


def _prompt_options(args):
    return {
        'agent_type': 'cli' if getattr(args, 'cli', False) else 'default',
        'xml_mode': bool(getattr(args, 'xml', False)),
        'consult': bool(getattr(args, 'consult', False)),
        'rehab': getattr(args, 'rehab', None),
        'prune': bool(getattr(args, 'prune', False)),
        'identity': getattr(args, 'identity', None) or 'antigravity',
    }


def _render_context(selection, root_dir, options):
    parts = [_render_files(selection, root_dir)]
    parts.extend(_render_notes(selection, options))
    return '\n'.join(part for part in parts if part)


def _render_files(selection, root_dir):
    important = set(selection.important_files)
    lines = []
    for path in selection.found_files:
        is_important = path in important
        is_partial = path in selection.partial_files and not is_important
        if not (is_important or is_partial):
            # Neither full nor partial: the file only appears in the AST map.
            continue
        blocks = selection.partial_files.get(path) if is_partial else None
        lines.extend(_render_one_file(path, root_dir, blocks))
    return '\n'.join(lines)


def _render_one_file(path, root_dir, blocks):
    rel_path = os.path.relpath(path, root_dir)
    lang = os.path.splitext(rel_path)[1].lstrip('.').lower()
    try:
        content = safe_read_file(path)
        body = render_partial_content(content, blocks) if blocks else content
    except OSError as error:
        body = f'[Error reading file: {error}]'
    return [_SEPARATOR, f'FILE: {rel_path}', _SEPARATOR, f'```{lang}', body, '```', '\n']


def _render_notes(selection, options):
    notes = []
    if selection.missing:
        notes.append('\n--- SYSTEM NOTE: MISSING FILES ---')
        notes.append('The following files were requested but could not be found or resolved:')
        notes.extend(f'- {path}' for path in selection.missing)
        notes.append('')
    search_note = build_search_note(selection.search_report)
    if search_note:
        notes.append(search_note)
    if options['prune']:
        notes.append('\n--- SYSTEM NOTE: CONTEXT PRUNING ---')
        notes.append(get_prune(options['xml_mode'], identity=options['identity']))
        notes.append('')
    return notes
