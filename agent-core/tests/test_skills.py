"""Linking agent-core/skills into each agent tool's skill folder."""

from pathlib import Path

from neumann.skills import default_skill_dirs, link_skills


def make_skills(root: Path, *names: str) -> Path:
    src = root / "skills"
    src.mkdir()
    for name in names:
        (src / name).mkdir()
        (src / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Use when testing.\n---\n")
    (src / ".gitkeep").write_text("")
    (src / "not-a-skill").mkdir()  # no SKILL.md
    return src


def test_links_every_skill_into_every_target(tmp_path):
    src = make_skills(tmp_path, "alpha", "beta")
    targets = [tmp_path / "t1", tmp_path / "t2"]
    for t in targets:
        t.mkdir()

    report = link_skills(src, targets)

    assert sorted((name, t.name, status) for name, t, status in report) == [
        ("alpha", "t1", "linked"),
        ("alpha", "t2", "linked"),
        ("beta", "t1", "linked"),
        ("beta", "t2", "linked"),
    ]
    assert (tmp_path / "t1" / "alpha").resolve() == (src / "alpha").resolve()
    assert not (tmp_path / "t1" / "not-a-skill").exists()


def test_running_twice_reports_already_linked(tmp_path):
    src = make_skills(tmp_path, "alpha")
    target = tmp_path / "t"
    target.mkdir()
    link_skills(src, [target])
    assert [status for *_, status in link_skills(src, [target])] == ["already linked"]


def test_never_replaces_a_skill_it_did_not_link(tmp_path):
    src = make_skills(tmp_path, "alpha")
    target = tmp_path / "t"
    (target / "alpha").mkdir(parents=True)
    (target / "alpha" / "SKILL.md").write_text("someone else's")

    assert [status for *_, status in link_skills(src, [target])] == ["skipped: something else is there"]
    assert (target / "alpha" / "SKILL.md").read_text() == "someone else's"


def test_default_targets_are_the_skill_folders_that_exist(tmp_path):
    (tmp_path / ".agents" / "skills").mkdir(parents=True)
    assert default_skill_dirs(tmp_path) == [tmp_path / ".agents" / "skills"]


def test_first_link_targets_only_detected_tools(tmp_path):
    assert default_skill_dirs(tmp_path) == []
    (tmp_path / ".claude").mkdir()
    assert default_skill_dirs(tmp_path) == [tmp_path / ".claude/skills"]
    (tmp_path / ".codex").mkdir()
    assert default_skill_dirs(tmp_path) == [tmp_path / ".agents/skills", tmp_path / ".claude/skills"]
    assert not (tmp_path / ".agents").exists()
