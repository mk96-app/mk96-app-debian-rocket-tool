from pathlib import Path

import pytest
from mk96_app_debian_rocket_tool import skill_installer as si
from mk96_app_debian_rocket_tool.skill_installer import SkillTarget


def make_source(root: Path) -> Path:
    source = root / "src" / si.SKILL_NAME
    (source / "sub").mkdir(parents=True)
    (source / "SKILL.md").write_text("skill v1", encoding="utf-8")
    (source / "sub" / "extra.txt").write_text("extra", encoding="utf-8")
    return source


def no_codex(_name: str) -> None:
    return None


def test_targets_only_for_existing_tools(tmp_path):
    assert si.skill_targets(tmp_path, no_codex) == []
    (tmp_path / ".claude").mkdir()
    assert si.skill_targets(tmp_path, no_codex) == [
        SkillTarget("Claude Code", tmp_path / ".claude" / "skills" / si.SKILL_NAME)
    ]


def test_codex_target_from_home_folder_or_path(tmp_path):
    expected = [SkillTarget("Codex", tmp_path / ".agents" / "skills" / si.SKILL_NAME)]
    (tmp_path / ".codex").mkdir()
    assert si.skill_targets(tmp_path, no_codex) == expected
    (tmp_path / ".codex").rmdir()
    assert si.skill_targets(tmp_path, lambda name: "/usr/bin/codex") == expected


def test_both_targets_claude_first(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".codex").mkdir()
    assert [t.tool for t in si.skill_targets(tmp_path, no_codex)] == ["Claude Code", "Codex"]


def test_state_no_tools_and_no_source(tmp_path):
    source = make_source(tmp_path)
    target = SkillTarget("Claude Code", tmp_path / "t")
    assert si.skill_state(source, []) == si.STATE_NO_TOOLS
    assert si.skill_state(None, [target]) == si.STATE_NO_SOURCE
    assert si.skill_state(None, []) == si.STATE_NO_TOOLS


def test_state_missing_outdated_up_to_date(tmp_path):
    source = make_source(tmp_path)
    target = SkillTarget("Claude Code", tmp_path / "t")
    assert si.skill_state(source, [target]) == si.STATE_MISSING
    si.install_skill(source, [target])
    assert si.skill_state(source, [target]) == si.STATE_UP_TO_DATE
    (target.path / "SKILL.md").write_text("edited", encoding="utf-8")
    assert si.skill_state(source, [target]) == si.STATE_OUTDATED


def test_state_extra_or_missing_file_is_outdated(tmp_path):
    source = make_source(tmp_path)
    target = SkillTarget("Codex", tmp_path / "t")
    si.install_skill(source, [target])
    (target.path / "stale.txt").write_text("x", encoding="utf-8")
    assert si.skill_state(source, [target]) == si.STATE_OUTDATED
    (target.path / "stale.txt").unlink()
    (target.path / "sub" / "extra.txt").unlink()
    assert si.skill_state(source, [target]) == si.STATE_OUTDATED


def test_state_worst_wins(tmp_path):
    source = make_source(tmp_path)
    ok = SkillTarget("Claude Code", tmp_path / "ok")
    old = SkillTarget("Codex", tmp_path / "old")
    si.install_skill(source, [ok, old])
    (old.path / "SKILL.md").write_text("edited", encoding="utf-8")
    missing = SkillTarget("Codex", tmp_path / "missing")
    assert si.skill_state(source, [ok, old]) == si.STATE_OUTDATED
    assert si.skill_state(source, [ok, missing]) == si.STATE_MISSING
    assert si.skill_state(source, [old, missing]) == si.STATE_MISSING


def test_install_creates_parents_and_returns_targets(tmp_path):
    source = make_source(tmp_path)
    target = SkillTarget("Codex", tmp_path / "home" / ".agents" / "skills" / si.SKILL_NAME)
    assert si.install_skill(source, [target]) == [target]
    assert (target.path / "sub" / "extra.txt").read_text(encoding="utf-8") == "extra"


def test_install_overwrites_edits_and_removes_stale_files(tmp_path):
    source = make_source(tmp_path)
    target = SkillTarget("Claude Code", tmp_path / "t")
    si.install_skill(source, [target])
    (target.path / "SKILL.md").write_text("edited", encoding="utf-8")
    (target.path / "stale.txt").write_text("x", encoding="utf-8")
    si.install_skill(source, [target])
    assert (target.path / "SKILL.md").read_text(encoding="utf-8") == "skill v1"
    assert not (target.path / "stale.txt").exists()
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_install_failure_removes_temp_and_raises_oserror(tmp_path):
    source = make_source(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file", encoding="utf-8")
    bad = SkillTarget("Codex", blocker / "skills" / si.SKILL_NAME)
    with pytest.raises(OSError):
        si.install_skill(source, [bad])
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_install_keeps_old_copy_when_copy_fails(tmp_path):
    source = tmp_path / "nope"
    target = SkillTarget("Codex", tmp_path / "t")
    target.path.mkdir()
    (target.path / "SKILL.md").write_text("old", encoding="utf-8")
    with pytest.raises(OSError):
        si.install_skill(source, [target])
    assert (target.path / "SKILL.md").read_text(encoding="utf-8") == "old"


def test_menu_label_shows_the_state_and_opens_the_dialog():
    # "…": the item opens the skill dialog, so it stays usable even when up to date.
    assert si.menu_label(si.STATE_MISSING) == ("Instalar skill…", True)
    assert si.menu_label(si.STATE_OUTDATED) == ("⚠️ Instalar skill…", True)
    assert si.menu_label(si.STATE_UP_TO_DATE) == ("✅ Instalar skill…", True)
    assert si.menu_label(si.STATE_NO_TOOLS) == (
        "Skill de IA: no se encontró Claude Code ni Codex",
        False,
    )
    assert si.menu_label(si.STATE_NO_SOURCE) == ("Skill de IA no disponible", False)


def test_tool_rows_list_both_tools_with_their_own_state(tmp_path):
    source = make_source(tmp_path)
    (tmp_path / ".claude").mkdir()
    rows = si.tool_rows(source, tmp_path, no_codex)
    assert [(r.target.tool, r.state) for r in rows] == [
        ("Claude Code", si.STATE_MISSING),
        ("Codex", si.STATE_NOT_DETECTED),
    ]
    si.install_skill(source, [rows[0].target])
    (tmp_path / ".codex").mkdir()
    codex = si.skill_targets(tmp_path, no_codex)[1]
    si.install_skill(source, [codex])
    (codex.path / "SKILL.md").write_text("old", encoding="utf-8")
    rows = si.tool_rows(source, tmp_path, no_codex)
    assert [r.state for r in rows] == [si.STATE_UP_TO_DATE, si.STATE_OUTDATED]


def test_install_summary_says_installed_or_updated_per_tool():
    claude = SkillTarget("Claude Code", Path("/c"))
    codex = SkillTarget("Codex", Path("/x"))
    assert si.install_summary([(claude, si.STATE_MISSING)]) == "Instalada en Claude Code."
    assert (
        si.install_summary([(claude, si.STATE_MISSING), (codex, si.STATE_OUTDATED)])
        == "Instalada en Claude Code. Actualizada en Codex."
    )
    # Reinstalling an up-to-date copy is reported as an update.
    assert si.install_summary([(codex, si.STATE_UP_TO_DATE)]) == "Actualizada en Codex."


def test_find_skill_source_prefers_installed_dir(tmp_path):
    installed = tmp_path / "installed"
    installed.mkdir()
    (installed / "SKILL.md").write_text("x", encoding="utf-8")
    package = tmp_path / "repo" / "code" / "pkg"
    repo_skill = tmp_path / "repo" / "skills" / si.SKILL_NAME
    repo_skill.mkdir(parents=True)
    (repo_skill / "SKILL.md").write_text("y", encoding="utf-8")
    assert si.find_skill_source(installed, package) == installed
    assert si.find_skill_source(tmp_path / "none", package) == repo_skill.resolve()


def test_find_skill_source_none_when_nothing_found(tmp_path):
    assert si.find_skill_source(tmp_path / "none", tmp_path / "a" / "b" / "c") is None


def hidden_leftovers(folder: Path) -> list[str]:
    return [p.name for p in folder.iterdir() if ".tmp-" in p.name or ".old-" in p.name]


def test_install_rename_into_place_fails_restores_old_copy(tmp_path, monkeypatch):
    source = make_source(tmp_path)
    target = SkillTarget("Codex", tmp_path / "t")
    target.path.mkdir()
    (target.path / "SKILL.md").write_text("old", encoding="utf-8")
    real_rename = Path.rename

    def failing_rename(self, dest):
        if ".tmp-" in self.name:
            raise OSError("disk says no")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", failing_rename)
    with pytest.raises(OSError):
        si.install_skill(source, [target])
    assert (target.path / "SKILL.md").read_text(encoding="utf-8") == "old"
    assert hidden_leftovers(tmp_path) == []


def test_install_backup_removal_fails_keeps_new_copy(tmp_path, monkeypatch):
    source = make_source(tmp_path)
    target = SkillTarget("Codex", tmp_path / "t")
    target.path.mkdir()
    (target.path / "SKILL.md").write_text("old", encoding="utf-8")
    real_rmtree = si.shutil.rmtree

    def failing_rmtree(path, *args, **kwargs):
        if ".old-" in Path(path).name:
            raise OSError("busy")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(si.shutil, "rmtree", failing_rmtree)
    assert si.install_skill(source, [target]) == [target]
    assert (target.path / "SKILL.md").read_text(encoding="utf-8") == "skill v1"
    assert si.skill_state(source, [target]) == si.STATE_UP_TO_DATE


def test_install_work_folders_are_hidden(tmp_path, monkeypatch):
    source = make_source(tmp_path)
    target = SkillTarget("Codex", tmp_path / "t")
    seen = []
    real_copytree = si.shutil.copytree

    def spy(src, dst, *args, **kwargs):
        seen.append(Path(dst))
        return real_copytree(src, dst, *args, **kwargs)

    monkeypatch.setattr(si.shutil, "copytree", spy)
    si.install_skill(source, [target])
    assert seen[0].parent == tmp_path and seen[0].name.startswith(".")


def test_install_replaces_symlink_without_touching_its_destination(tmp_path):
    source = make_source(tmp_path)
    elsewhere = tmp_path / "dotfiles" / "skill"
    elsewhere.mkdir(parents=True)
    (elsewhere / "SKILL.md").write_text("mine", encoding="utf-8")
    link = tmp_path / "skills" / si.SKILL_NAME
    link.parent.mkdir()
    link.symlink_to(elsewhere, target_is_directory=True)
    target = SkillTarget("Claude Code", link)
    si.install_skill(source, [target])
    assert not link.is_symlink() and link.is_dir()
    assert (link / "SKILL.md").read_text(encoding="utf-8") == "skill v1"
    assert (elsewhere / "SKILL.md").read_text(encoding="utf-8") == "mine"
    assert hidden_leftovers(link.parent) == []
