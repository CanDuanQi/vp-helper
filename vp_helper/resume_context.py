"""Find a saved VP without preparing a contest or starting participation."""
from __future__ import annotations

import math
from pathlib import Path

from .models import Contest, VPError
from .parsing import contest_url
from .storage import desktop, read_json, state_directory, workspace_directory


def _binding_matches(config, path: Path, state: dict) -> bool:
    context = config.get("vp_context") if isinstance(config, dict) else None
    if not isinstance(context, dict) or not isinstance(context.get("state_path"), str):
        return False
    return (Path(context["state_path"]).expanduser().resolve() == path.resolve()
            and all(context.get(key) == state[key] for key in ("url", "handle", "start_time"))
            and config.get("handle", state["handle"]) == state["handle"])


def restore_state_paths(path: Path, state: dict, *, directory: Path | None = None) -> dict:
    """Relocate only verified contest bindings and the legacy default history."""
    state = dict(state)
    previous = state.get("directory")
    if directory is not None:
        state["directory"] = str(directory.resolve())
    elif isinstance(previous, str) and not Path(previous).is_dir():
        candidate = workspace_directory() / Path(previous).name
        if candidate.is_dir() and _binding_matches(read_json(candidate / "contest.json"), path, state):
            state["directory"] = str(candidate.resolve())
    history = state.get("history_path")
    if isinstance(history, str) and Path(history) == desktop() / "vp_history.csv":
        state["history_path"] = str(workspace_directory() / "vp_history.csv")
    return state


def _saved_record(path: Path) -> tuple[Path, dict]:
    path = path.expanduser().resolve()
    if path.parent != state_directory().resolve():
        raise VPError("The saved VP context is outside this user's VP state directory.")
    if not path.is_file():
        raise VPError("The saved VP record is missing; no new VP was started.")
    state = read_json(path)
    try:
        contest = Contest.from_dict(state["contest"])
        platform, ident, canonical = contest_url(state["url"])
        started = state["start_time"]
        valid = (isinstance(started, (int, float)) and not isinstance(started, bool)
                 and math.isfinite(started) and started > 0
                 and state["tmux_session"] == f"vp-{platform}-{ident}-{int(started)}"
                 and contest.url == canonical and contest.platform == platform and contest.contest_id == ident
                 and isinstance(state["handle"], str) and bool(state["handle"])
                 and isinstance(state["directory"], str) and bool(state["directory"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        raise VPError("The saved VP record is invalid; no new VP was started.")
    return path, state


def resume_state(url: str | None = None) -> tuple[Path, dict]:
    requested = contest_url(url) if url is not None else None
    config_path = None
    config = context = None
    directory = Path.cwd().resolve()
    for parent in (directory, *directory.parents):
        candidate = parent / "contest.json"
        if candidate.exists():
            config = read_json(candidate)
            binding = config.get("vp_context") if isinstance(config, dict) else None
            # An explicit URL overrides an unrelated working directory.
            if requested is None or isinstance(binding, dict) and binding.get("url") == requested[2]:
                config_path, context = candidate, binding
                if not isinstance(context, dict):
                    raise VPError("This contest.json has no saved VP context; no new VP was started.")
            break
    if requested is not None and config_path is None:
        platform, ident, canonical = requested
        records = [_saved_record(p) for p in state_directory().glob(f"vp-{platform}-{ident}-*.json")]
        records = [(p, s) for p, s in records if s["url"] == canonical]
        if not records:
            raise VPError("No saved VP was found for this contest URL; no new VP was started.")
        path, state = max(records, key=lambda item: (item[1]["start_time"], item[0].name))
    else:
        if config_path is None:
            context = read_json(state_directory() / "current.json")
        if not isinstance(context, dict) or not isinstance(context.get("state_path"), str):
            raise VPError("No saved VP was found. Run vp resume in the original contest directory.")
        path, state = _saved_record(Path(context["state_path"]))
    if config_path is not None and not _binding_matches(config, path, state):
        raise VPError("This contest.json does not match its saved VP record; no new VP was started.")
    state = restore_state_paths(path, state, directory=config_path.parent if config_path is not None else None)
    if not Path(state["directory"]).is_dir():
        raise VPError("The saved contest directory is missing. Run vp resume in its current location; no new VP was started.")
    return path, state
