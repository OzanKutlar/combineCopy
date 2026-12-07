import os
import re
import difflib
import subprocess
from combinecopy.utils import (
    safe_read_file,
    detect_newline,
    normalize_newlines,
    get_git_repo_name,
    get_git_repo_root,
)
from combinecopy.vcs_tfs import tfs_checkout, tfs_add, tfs_delete, tfs_checkin


def write_text_preserving(path: str, text: str, original_newline: str | None = None) -> None:
    """Writes text to path preserving line endings and surrogate bytes losslessly."""
    if original_newline is None:
        original_newline = "\n"
    if original_newline and original_newline != "\n":
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        text = normalized.replace("\n", original_newline)
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def find_partial_matches(search_text: str, file_text: str) -> list:
    """Finds candidate partial-match blocks for an unmatching search string."""
    search_lines = search_text.splitlines()
    file_lines = file_text.splitlines()
    if len(search_lines) <= 1:
        return []
    search_norm = [line.strip() for line in search_lines]
    file_norm = [line.strip() for line in file_lines]

    matcher = difflib.SequenceMatcher(None, search_norm, file_norm)
    blocks = matcher.get_matching_blocks()
    candidates = []
    for block in blocks:
        if block.size > 0:
            matched_text = "".join(search_norm[block.a : block.a + block.size])
            if not matched_text:
                continue

            start_line = max(1, block.b - block.a + 1)
            end_line = min(len(file_lines), block.b - block.a + len(search_lines))

            candidates.append({
                "start_line": start_line,
                "end_line": end_line,
                "matched_lines": block.size,
                "search_lines": len(search_lines),
                "coverage": block.size / len(search_lines)
            })

    candidates.sort(key=lambda x: (x["matched_lines"], x["coverage"]), reverse=True)
    unique_cands = {}
    for c in candidates:
        key = (c["start_line"], c["end_line"])
        if key not in unique_cands:
            unique_cands[key] = c
        if len(unique_cands) >= 5:
            break

    return list(unique_cands.values())


def normalize_text(text: str) -> str:
    return "\n".join(line.strip() for line in text.strip().split('\n') if line.strip())


def _strip_repo_prefix(path: str, root_dir: str, action: str) -> tuple[str, str | None]:
    """Strips a leading '<repo_name>/' prefix when the LLM qualifies paths with the repo name."""
    if not path or not root_dir or not isinstance(path, str):
        return path, None
    repo_name = get_git_repo_name(root_dir)
    if not repo_name:
        return path, None
    norm = path.replace("\\", "/")
    if "/" not in norm:
        return path, None
    first_seg, rest = norm.split("/", 1)
    if not rest or first_seg.lower() != repo_name.lower():
        return path, None
    full_original = os.path.join(root_dir, path)
    full_stripped = os.path.join(root_dir, rest)
    if action != "CREATE":
        if not os.path.exists(full_original) and os.path.exists(full_stripped):
            return rest, f"Stripped repository prefix '{first_seg}/' from path ('{path}' -> '{rest}')."
        return path, None
    try:
        top_entries = set(os.listdir(root_dir))
    except OSError:
        top_entries = set()
    if first_seg not in top_entries:
        return rest, f"Stripped repository prefix '{first_seg}/' from new file path ('{path}' -> '{rest}')."
    return path, None


def _score_payload_paths(payload: dict, root_dir: str) -> int:
    """Counts how many existing-file targets in payload resolve under root_dir."""
    score = 0
    for f in payload.get("files", []):
        if not isinstance(f, dict):
            continue
        action = str(f.get("action", "modify")).lower()
        path = f.get("path")
        if action in ("command", "create") or not isinstance(path, str) or not path:
            continue
        stripped, _ = _strip_repo_prefix(path, root_dir, action.upper())
        if os.path.exists(os.path.join(root_dir, path)) or os.path.exists(os.path.join(root_dir, stripped)):
            score += 1
    return score


def select_execution_payload(
    payloads: list[dict],
    root_dir: str,
) -> tuple[dict | None, str | None, str | None]:
    """Selects the best matching EXECUTION payload for root_dir.

    Returns (chosen_payload, info_message, warning_message).
    """
    valid = [
        p for p in (payloads or [])
        if isinstance(p, dict) and p.get("phase") == "EXECUTION" and "files" in p
    ]
    if not valid:
        return None, None, None

    current_repo = get_git_repo_name(root_dir)

    if len(valid) == 1:
        chosen = valid[0]
        target_repo = str(chosen.get("repository") or "").strip()
        warn = None
        if current_repo and target_repo and target_repo.lower() != current_repo.lower():
            warn = f"Payload targets repository '{target_repo}', but current repository is '{current_repo}'."
        return chosen, None, warn

    if current_repo:
        for idx, payload in enumerate(valid):
            target_repo = str(payload.get("repository") or "").strip()
            if target_repo and target_repo.lower() == current_repo.lower():
                info = f"Matched repository '{current_repo}' (payload {idx + 1} of {len(valid)})."
                return payload, info, None

    scored = [(idx, _score_payload_paths(p, root_dir), p) for idx, p in enumerate(valid)]
    scored.sort(key=lambda item: item[1], reverse=True)
    if scored[0][1] > 0 and (len(scored) == 1 or scored[0][1] > scored[1][1]):
        idx, _, best = scored[0]
        target_repo = str(best.get("repository") or "").strip()
        repo_hint = f" ('{target_repo}')" if target_repo else ""
        info = f"Selected payload {idx + 1} of {len(valid)}{repo_hint} based on matching local files."
        warn = None
        if current_repo and target_repo and target_repo.lower() != current_repo.lower():
            warn = f"Selected payload targets '{target_repo}', but current repository is '{current_repo}'."
        return best, info, warn

    repos_listed = [str(p.get("repository") or f"payload #{i + 1}") for i, p in enumerate(valid)]
    warn = (
        f"Found {len(valid)} EXECUTION payloads ({', '.join(repos_listed)}) "
        f"but none matched current repository '{current_repo or os.path.basename(root_dir)}'. "
        f"Loaded payload #1."
    )
    return valid[0], None, warn


def validate_file_obj(file_obj: dict, root_dir: str, known_files: list[str] | None = None, web_mode: bool = False, status_callback=None) -> None:
    """Validates a file object from an execution payload, identifying errors, fuzzy matches, or partial matches."""
    action = file_obj.get("action", "modify").upper()
    if action == "COMMAND":
        if "command" not in file_obj:
            file_obj["_errors"] = ["Missing 'command' key for COMMAND action."]
        else:
            file_obj["_errors"] = []
        return

    path = file_obj.get("path", "unknown")
    stripped_path, strip_warn = _strip_repo_prefix(path, root_dir, action)
    if strip_warn:
        file_obj["path"] = stripped_path
        path = stripped_path
        if strip_warn not in file_obj.setdefault("_warnings", []):
            file_obj["_warnings"].append(strip_warn)
    full_path = os.path.join(root_dir, path)
    errors = []
    if "_revert_error" in file_obj:
        errors.append(file_obj["_revert_error"])
    if not os.path.exists(full_path) and action != "CREATE":
        filename = os.path.basename(path)
        if known_files:
            matches = [f for f in known_files if os.path.basename(f) == filename]
            if len(matches) == 1:
                correct_path_rel = os.path.relpath(matches[0], root_dir)
                warn_msg = f"Path corrected from '{path}' to '{correct_path_rel}'."
                if warn_msg not in file_obj.setdefault("_warnings", []):
                    file_obj["_warnings"].append(warn_msg)
                file_obj["path"] = correct_path_rel
                path = correct_path_rel
                full_path = os.path.join(root_dir, path)
            elif len(matches) > 1:
                if web_mode:
                    file_obj.setdefault("_warnings", []).append(f"Ambiguous file: '{filename}' found in multiple locations.")
                else:
                    errors.append(f"Ambiguous file: '{filename}' found in multiple locations.")
            else:
                if web_mode:
                    file_obj.setdefault("_warnings", []).append(f"Target file '{path}' does not exist locally.")
                else:
                    errors.append(f"Target file '{path}' does not exist and was not found in context.")
        else:
            if web_mode:
                file_obj.setdefault("_warnings", []).append(f"Target file '{path}' does not exist locally.")
            else:
                errors.append(f"Target file '{path}' does not exist.")

    if action == "MODIFY" and not errors:
        if "regex_replace" in file_obj and os.path.exists(full_path):
            if status_callback:
                status_callback(f"Evaluating regex replacements for {path}...")
            old_text = safe_read_file(full_path)
            for b_idx, block in enumerate(file_obj.get("regex_replace", [])):
                pattern = block.get("pattern", "")
                if pattern:
                    try:
                        compiled = re.compile(pattern)
                        if not compiled.search(old_text):
                            warn_msg = f"Regex pattern '{pattern}' found no matches."
                            if warn_msg not in file_obj.setdefault("_warnings", []):
                                file_obj["_warnings"].append(warn_msg)
                    except re.error as e:
                        errors.append(f"Invalid regex pattern '{pattern}': {e}")

        if "search_replace" in file_obj and os.path.exists(full_path):
            try:
                if status_callback:
                    status_callback(f"Reading {path}...")
                old_text = safe_read_file(full_path)
                # Payload text always uses bare LF, so compare against an LF copy
                # of the file. Otherwise every multi-line block in a CRLF file
                # would be misreported as a fuzzy match.
                lf_old_text = normalize_newlines(old_text, "\n")
                for b_idx, block in enumerate(file_obj.get("search_replace", [])):
                    if status_callback:
                        status_callback(f"Checking match {b_idx + 1}/{len(file_obj.get('search_replace', []))} in {path}...")
                    block.pop("_candidates", None)
                    if "replace" not in block:
                        errors.append(f"No replacement found for search block {b_idx + 1}.")
                    search_text = block.get("search", "")
                    lf_search_text = normalize_newlines(search_text, "\n") if isinstance(search_text, str) else ""
                    if lf_search_text and lf_search_text not in lf_old_text:
                        if status_callback:
                            status_callback(f"Searching fuzzy match {b_idx + 1} in {path}...")
                        normalized_old = normalize_text(lf_old_text)
                        normalized_search = normalize_text(lf_search_text)
                        if normalized_search in normalized_old:
                            source_lines = lf_old_text.split('\n')
                            found_exact = False
                            for i in range(len(source_lines)):
                                for j in range(i, len(source_lines)):
                                    window = '\n'.join(source_lines[i : j + 1])
                                    nw = normalize_text(window)
                                    if nw == normalized_search:
                                        block['search'] = window
                                        warn_msg = f"Used fuzzy matching for search block {b_idx + 1}."
                                        if warn_msg not in file_obj.setdefault("_warnings", []):
                                            file_obj["_warnings"].append(warn_msg)
                                        found_exact = True
                                        break
                                    elif len(nw) > len(normalized_search):
                                        break
                                if found_exact:
                                    break
                            if not found_exact:
                                errors.append(f"Fuzzy match found but couldn't map to original text for block {b_idx+1}.")
                        else:
                            if status_callback:
                                status_callback(f"Searching partial matches {b_idx + 1} in {path} (this can take a while)...")
                            candidates = find_partial_matches(search_text, old_text)
                            if candidates:
                                block["_candidates"] = candidates
                                block["_original_search"] = search_text
                                best_cand = candidates[0]
                                cov_pct = int(best_cand["coverage"] * 100)
                                errors.append(f"Search block {b_idx + 1} not found. Found partial match covering {best_cand['matched_lines']}/{best_cand['search_lines']} lines ({cov_pct}%) near lines {best_cand['start_line']}-{best_cand['end_line']}. Press 'h' to resolve.")
                            else:
                                errors.append(f"Search block {b_idx + 1} not found. Fuzzy match and partial match also failed.")
            except Exception as e:
                errors.append(f"Error reading file: {e}")
    file_obj["_errors"] = errors


def _run_git(args: list[str], root_dir: str) -> tuple[int, str, str]:
    """Runs one git command, returning (returncode, stdout, stderr).

    Never raises. A missing git binary or a timeout is reported as exit 128,
    which is what git itself uses for a fatal error, so callers only need one
    failure path.
    """
    try:
        result = subprocess.run(
            ["git"] + args,
            cwd=root_dir,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
        )
        return result.returncode, result.stdout or "", result.stderr or ""
    except Exception as e:
        return 128, "", str(e)


def _normalize_rel(path: str) -> str:
    """Normalizes a relative path for set lookups against git output."""
    cleaned = os.path.normpath(path.strip()).replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lower() if os.name == "nt" else cleaned


def _to_repo_relative(root_dir: str, repo_root: str, path: str) -> tuple[str | None, str | None]:
    """Maps a path under root_dir to a forward-slash path relative to repo_root.

    Returns (repo_rel, skip_reason). Paths outside repo_root or inside a nested
    git repository return (None, reason).
    """
    abs_path = os.path.abspath(os.path.join(root_dir, path))
    abs_repo = os.path.abspath(repo_root)
    try:
        common = os.path.commonpath([abs_repo, abs_path])
    except ValueError:
        return None, "outside this git repository"
    if os.path.normcase(common) != os.path.normcase(abs_repo):
        return None, "outside this git repository"

    curr = os.path.dirname(abs_path) if not os.path.isdir(abs_path) else abs_path
    for _ in range(256):
        if os.path.normcase(curr) == os.path.normcase(abs_repo):
            break
        if os.path.exists(os.path.join(curr, ".git")):
            return None, "inside a nested git repository"
        parent = os.path.dirname(curr)
        if parent == curr:
            break
        curr = parent

    rel = os.path.relpath(abs_path, abs_repo).replace("\\", "/")
    if rel == "." or rel.startswith("../"):
        return None, "outside this git repository"
    return rel, None


def _git_tracked(repo_root: str, paths: list[str]) -> set[str]:
    """Returns the subset of repo-relative paths git already holds in its index."""
    if not paths:
        return set()
    code, out, _ = _run_git(["ls-files", "-z", "--"] + paths, repo_root)
    if code != 0:
        return set()
    return {_normalize_rel(p) for p in out.split("\u0000") if p.strip()}


def _git_ignored(repo_root: str, paths: list[str]) -> set[str]:
    """Returns the subset of repo-relative paths matched by an ignore rule.

    check-ignore exits 1 when nothing matches. If a batch call fails (e.g. one
    bad pathspec), falls back to per-path queries so valid ignore checks survive.
    """
    if not paths:
        return set()
    code, out, _ = _run_git(["check-ignore", "-z", "--"] + paths, repo_root)
    if code in (0, 1):
        return {_normalize_rel(p) for p in out.split("\u0000") if p.strip()}

    ignored: set[str] = set()
    for path in paths:
        p_code, p_out, _ = _run_git(["check-ignore", "-z", "--", path], repo_root)
        if p_code == 0:
            ignored.update(_normalize_rel(p) for p in p_out.split("\u0000") if p.strip())
    return ignored


def _classify_for_repo(
    root_dir: str,
    repo_root: str,
    paths: list[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Splits paths into ([(orig_path, repo_rel)], [(orig_path, reason)])."""
    candidates: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    for path in paths:
        if not path or not isinstance(path, str):
            continue
        repo_rel, reason = _to_repo_relative(root_dir, repo_root, path)
        if repo_rel is None:
            skipped.append((path, reason or "outside this git repository"))
        else:
            candidates.append((path, repo_rel))

    if not candidates:
        return [], skipped

    repo_paths = [repo_rel for _, repo_rel in candidates]
    tracked = _git_tracked(repo_root, repo_paths)
    ignored = _git_ignored(repo_root, repo_paths)

    stageable: list[tuple[str, str]] = []
    for orig_path, repo_rel in candidates:
        key = _normalize_rel(repo_rel)
        exists = os.path.exists(os.path.join(repo_root, repo_rel))
        is_tracked = key in tracked
        is_ignored = key in ignored

        if exists:
            if is_ignored and not is_tracked:
                skipped.append((orig_path, "ignored by .gitignore and never tracked"))
            else:
                stageable.append((orig_path, repo_rel))
        elif is_tracked:
            stageable.append((orig_path, repo_rel))
        else:
            skipped.append((orig_path, "never tracked, so there is no deletion to stage"))

    return stageable, skipped


def classify_paths_for_staging(root_dir: str, paths: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Splits paths into (stageable, skipped), where skipped is [(path, reason)]."""
    if not paths:
        return [], []
    repo_root = get_git_repo_root(root_dir)
    if not repo_root:
        return [], [(p, "not inside a git repository") for p in paths if p]
    stageable_pairs, skipped = _classify_for_repo(root_dir, repo_root, paths)
    return [orig for orig, _ in stageable_pairs], skipped


def _stage_paths(repo_root: str, stageable_pairs: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """Stages repo-relative paths, falling back to per-path staging on batch error."""
    repo_paths = [repo_rel for _, repo_rel in stageable_pairs]
    code, _, _ = _run_git(["add", "-A", "--"] + repo_paths, repo_root)
    if code == 0:
        return repo_paths, []

    staged: list[str] = []
    warnings: list[str] = []
    for orig_path, repo_rel in stageable_pairs:
        p_code, p_out, p_err = _run_git(["add", "-A", "--", repo_rel], repo_root)
        if p_code == 0:
            staged.append(repo_rel)
        else:
            detail = (p_err or p_out).strip()
            warnings.append(f"Skipped '{orig_path}': git add failed ({detail}).")
    return staged, warnings


def commit_git(root_dir: str, msg: str, paths_to_stage: list[str]) -> tuple[str | None, list[str], str | None]:
    """Stages and commits files via Git. Returns (commit_hash, warnings, error_msg)."""
    repo_root = get_git_repo_root(root_dir)
    if not repo_root:
        return None, [], "Git error: current directory is not inside a Git repository."

    stageable_pairs, skipped = _classify_for_repo(root_dir, repo_root, paths_to_stage)
    warnings = [f"Skipped '{path}': {reason}." for path, reason in skipped]

    if not stageable_pairs:
        warnings.append("No git-tracked changes to commit.")
        return None, warnings, None

    staged, add_warnings = _stage_paths(repo_root, stageable_pairs)
    warnings.extend(add_warnings)
    if not staged:
        warnings.append("No git-tracked changes could be staged for commit.")
        return None, warnings, None

    diff_code, _, _ = _run_git(["diff", "--cached", "--quiet"], repo_root)
    if diff_code == 0:
        warnings.append("No staged git changes to commit (files matched HEAD or were ignored).")
        return None, warnings, None

    code, out, err = _run_git(["commit", "-m", msg], repo_root)
    if code != 0:
        return None, warnings, f"Git error: git commit failed: {(err or out).strip()}"

    commit_hash = ""
    code, out, _ = _run_git(["rev-parse", "HEAD"], repo_root)
    if code == 0:
        commit_hash = out.strip()
    return commit_hash, warnings, None


def commit_tfs(root_dir: str, msg: str, applied_files: list[dict], paths_to_stage: list[str]) -> tuple[str | None, list[str], str | None]:
    """Stages and checks in files via TFS. Returns (changeset, warnings, error_msg)."""
    add_paths = [f.get("path") for f in applied_files if f.get("action", "").lower() == "create" and f.get("path")]
    warnings = tfs_add(root_dir, add_paths) if add_paths else []
    changeset, error = tfs_checkin(root_dir, paths_to_stage, msg)
    return changeset, warnings, error
