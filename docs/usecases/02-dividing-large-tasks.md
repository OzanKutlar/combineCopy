# Splitting a Sweeping Change

> Flags: `--divide`, `--tasks`, `--file-cull`, `-s`, `--system`

## The situation

Your app has a TUI for every operation, and you want a CLI equivalent for each one. That is a dozen new files, a dozen entry points, and edits scattered across the argument parser, the settings module, and the docs.

Asking for all of it in one go fails in three predictable ways:

1. **Output tokens run out.** A payload touching a dozen files gets truncated partway through and never parses.
2. **Search blocks degrade.** By the eighth file the model is working from memory of code it read long ago, and its search strings stop matching.
3. **One bad block poisons everything.** A single mismatch means a round trip that re-sends the whole payload.

Large Task Mode splits the work up front, giving each piece its own conversation and its own narrow context. The task manager then carries you through every piece in a single session.

---

## 1. Launch in divide mode

```bash
combineCopy --divide --file-cull -s --system
```

In the request area, describe the whole job rather than the first slice of it:

> Every operation in this app is TUI-only. Add a CLI equivalent for each one, sharing the existing business logic rather than duplicating it, and wire them into the argument parser.

## 2. Read the division plan

With `--divide` active, PLANNING produces a task breakdown instead of an implementation plan. The model proposes a set of sub-tasks and explains what each one accomplishes.

![The task division plan presented as inline markdown](../images/usecases/uc2-01-division-plan.png)

This is the moment to push back. It is far cheaper to merge two tasks or split an overloaded one now than to discover the problem three sub-tasks in. Ask for changes and stay in planning until the split looks right.

## 3. Approve and catch the payload

Once the split is agreed, the model emits a `TASK` payload naming the overall job and listing each sub-task with its own prompt and its own file requirements.

![The TASK payload in the chat](../images/usecases/uc2-02-task-payload.png)

Copy it and run the listener:

```bash
combineCopy --apply
```

The listener recognises the `TASK` payload, saves it to `.cc_tasks.json` in your repository root, and opens the task manager straight away.

## 4. Meet the task manager

The task manager shows every sub-task in a table, with the overall progress in its title:

| Marker | Means |
| :--- | :--- |
| `[ ]` | Pending |
| `[/]` | Active: its prompt has been copied and it is being worked on |
| `[x]` | Done |

A `>` marks the selected task. Type its number to read its sub-prompt and the files and functions it asked for. Two optional tweaks before you copy it:

- `f` reopens the file selector on the task's own selection. Use it to add the file the model forgot, or strip one it does not need.
- `p` opens the sub-prompt in your editor, for when it needs rewording.

## 5. Copy a task into a fresh chat

Press **Enter**. The prompt for the selected task, or the next pending one, lands on your clipboard and the task turns `[/]`.

Paste it into a **new conversation**, not the one you planned in. Each sub-task carries only the context it needs, and that is the entire reason for splitting the work. Pasting it back into the planning conversation reintroduces exactly the context pressure you were trying to escape.

The sub-task conversation behaves like any normal run: it plans, you approve, it emits an EXECUTION payload.

## 6. Apply without leaving

Copy the EXECUTION payload and press **a** in the task manager. The apply listener opens for the active task, in whichever style `apply_ui` selects.

Review the diffs, press `Shift+A` to apply them all, then `c` to commit using the model's own commit message. The commit marks the task `[x]` done, and you land back in the task list with the next pending task selected.

If you leave the listener after applying but without committing, you are asked whether to mark the task done anyway.

> [!TIP]
> If you press `a` while the clipboard still holds the task prompt, the listener waits instead of reading it. Copy the payload then: the TUI picks it up on its own, and in the CLI listener you press `r`.

## 7. Repeat

The whole loop is Enter, paste, `a`, commit. When every task is checked off, the manager says so, and `q` finishes.

---

## Coming back later

Progress is written to `.cc_tasks.json` after every step, so `q` or Ctrl+C is always safe. To pick up where you stopped:

```bash
combineCopy --tasks
```

Running `combineCopy --divide` also notices an unfinished split and offers to resume it.

## Command reference

| Command | Does |
| :--- | :--- |
| Enter / `g` | Copy the selected task, or the next pending one |
| `g <num>` | Copy a specific task, even one that is already done |
| `<num>` | Select a task and show its sub-prompt and files |
| `f` | Change the files of the selected task |
| `p` | Edit the sub-prompt of the selected task |
| `a` | Run the apply listener for the active task |
| `d [num]` | Toggle a task between done and pending |
| `l` | Reprint the table |
| `?` | Help |
| `q` | Quit |

---

## Tips

> [!NOTE]
> `.cc_tasks.json` lives in your repository root and is plain JSON. It is safe to hand-edit, and safe to delete if you want to abandon the split and start over. Files written by older versions still load.

> [!TIP]
> For a project you will be dividing repeatedly, run `combineCopy --settings` and turn `divide` on. A bare `combineCopy` will then always offer to resume unfinished tasks first.

> [!WARNING]
> Sub-tasks run in whatever order you choose, but they are not always independent. If task 3 imports something task 1 creates, do them in that order or task 3 will be planning against code that does not exist yet.
