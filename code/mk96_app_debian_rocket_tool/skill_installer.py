"""Installs the AI assistant skill shipped with the app (for Claude Code and Codex).

Pure apart from filesystem access under the paths it is given: the home folder, the
`which` lookup and the source folders are injected, so tests only use temporary folders.
"""

import logging
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

SKILL_NAME = "mk96-rocket-chat"
INSTALLED_SKILL_DIR = Path("/usr/share/mk96-app-debian-rocket-tool/skills") / SKILL_NAME
PACKAGE_DIR = Path(__file__).resolve().parent

STATE_NO_TOOLS = "no_tools"
STATE_NO_SOURCE = "no_source"
STATE_MISSING = "missing"
STATE_OUTDATED = "outdated"
STATE_UP_TO_DATE = "up_to_date"
STATE_NOT_DETECTED = "not_detected"  # one tool's state: that tool is not on this machine

CLAUDE_CODE = "Claude Code"
CODEX = "Codex"

# The item opens the skill dialog ("…"), so it stays usable when the skill is up to date.
_LABELS: dict[str, tuple[str, bool]] = {
    # Color emoji: the AppIndicator menu shows plain text only, so no markup colors.
    STATE_MISSING: ("Instalar skill…", True),
    STATE_OUTDATED: ("⚠️ Instalar skill…", True),
    STATE_UP_TO_DATE: ("✅ Instalar skill…", True),
    STATE_NO_TOOLS: ("Skill de IA: no se encontró Claude Code ni Codex", False),
    STATE_NO_SOURCE: ("Skill de IA no disponible", False),
}


@dataclass(frozen=True, slots=True)
class SkillTarget:
    tool: str  # CLAUDE_CODE or CODEX
    path: Path  # folder that must hold the skill (…/skills/mk96-rocket-chat)


@dataclass(frozen=True, slots=True)
class ToolRow:
    """One tool in the skill dialog: where its copy goes and its state (STATE_MISSING,
    STATE_OUTDATED, STATE_UP_TO_DATE or STATE_NOT_DETECTED)."""

    target: SkillTarget
    state: str


def find_skill_source(
    installed_dir: Path = INSTALLED_SKILL_DIR, package_dir: Path = PACKAGE_DIR
) -> Path | None:
    """The skill folder to install: the one shipped by the .deb, else the repo's
    `skills/` (running from a checkout), else None."""
    if (installed_dir / "SKILL.md").is_file():
        return installed_dir
    repo_dir = (package_dir / ".." / ".." / "skills" / SKILL_NAME).resolve()
    if (repo_dir / "SKILL.md").is_file():
        return repo_dir
    return None


def _all_targets(
    home: Path, which: Callable[[str], str | None]
) -> list[tuple[SkillTarget, bool]]:
    """Both tools, in order, with whether each is on this machine: Claude Code if
    `~/.claude` exists; Codex if `~/.codex` exists or `codex` is on PATH."""
    return [
        (
            SkillTarget(CLAUDE_CODE, home / ".claude" / "skills" / SKILL_NAME),
            (home / ".claude").is_dir(),
        ),
        (
            SkillTarget(CODEX, home / ".agents" / "skills" / SKILL_NAME),
            (home / ".codex").is_dir() or bool(which("codex")),
        ),
    ]


def skill_targets(
    home: Path, which: Callable[[str], str | None] = shutil.which
) -> list[SkillTarget]:
    """Where the skill goes: the tools found on this machine (see _all_targets)."""
    return [target for target, detected in _all_targets(home, which) if detected]


def _file_map(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def skill_state(source: Path | None, targets: list[SkillTarget]) -> str:
    """Worst state across the targets (missing > outdated > up to date). Compares the full
    file set (relative paths and bytes); an extra file in an installed copy is outdated."""
    if not targets:
        return STATE_NO_TOOLS
    if source is None:
        return STATE_NO_SOURCE
    try:
        wanted = _file_map(source)
    except OSError:
        return STATE_NO_SOURCE
    states = [_target_state(wanted, target) for target in targets]
    for state in (STATE_MISSING, STATE_OUTDATED):
        if state in states:
            return state
    return STATE_UP_TO_DATE


def _target_state(wanted: dict[str, bytes], target: SkillTarget) -> str:
    """STATE_MISSING, STATE_OUTDATED (its files differ from `wanted`) or STATE_UP_TO_DATE."""
    if not target.path.is_dir():
        return STATE_MISSING
    try:
        same = _file_map(target.path) == wanted
    except OSError:
        same = False
    return STATE_UP_TO_DATE if same else STATE_OUTDATED


def tool_rows(
    source: Path, home: Path, which: Callable[[str], str | None] = shutil.which
) -> list[ToolRow]:
    """Both tools with their own state, for the skill dialog. Raises OSError if `source`
    cannot be read."""
    wanted = _file_map(source)
    return [
        ToolRow(target, _target_state(wanted, target) if detected else STATE_NOT_DETECTED)
        for target, detected in _all_targets(home, which)
    ]


def install_summary(done: list[tuple[SkillTarget, str]]) -> str:
    """What the dialog says after installing: one sentence per tool, "Instalada en X." for a
    first install and "Actualizada en X." otherwise. `done`: (target, state before)."""
    return " ".join(
        f"{'Instalada' if state == STATE_MISSING else 'Actualizada'} en {target.tool}."
        for target, state in done
    )


def _remove(path: Path) -> None:
    """Removes a folder, or a symlink itself (never what it points to)."""
    if path.is_symlink():
        path.unlink()
    else:
        shutil.rmtree(path)


def install_skill(source: Path, targets: list[SkillTarget]) -> list[SkillTarget]:
    """Replaces each target folder with a copy of `source`. The copy is made beside the
    target under a hidden name, the old folder (or symlink, not followed) is renamed aside,
    the copy is renamed into place and the old one is deleted; if anything fails before that,
    the old copy is put back. Returns the targets written; raises OSError on failure."""
    written = []
    for target in targets:
        parent = target.path.parent
        tag = uuid.uuid4().hex[:8]
        temp = parent / f".{target.path.name}.tmp-{tag}"
        backup = parent / f".{target.path.name}.old-{tag}"
        parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(source, temp)
        except OSError:
            shutil.rmtree(temp, ignore_errors=True)
            raise
        moved_aside = False
        try:
            if os.path.lexists(target.path):
                target.path.rename(backup)
                moved_aside = True
            temp.rename(target.path)
        except OSError:
            if moved_aside:
                try:
                    backup.rename(target.path)
                except OSError as restore_error:
                    logger.error("AI skill restore failed: %s", type(restore_error).__name__)
            shutil.rmtree(temp, ignore_errors=True)
            raise
        if moved_aside:
            try:
                _remove(backup)
            except OSError as exc:
                logger.warning("AI skill old copy not removed: %s", type(exc).__name__)
        written.append(target)
    return written


def menu_label(state: str) -> tuple[str, bool]:
    """(label, sensitive) of the "Herramientas" item for a skill state."""
    return _LABELS[state]
