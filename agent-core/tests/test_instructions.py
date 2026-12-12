"""The short always-loaded block in each agent tool's global instructions file."""

from neumann.instructions import BLOCK_END, BLOCK_START, default_instruction_files, install_instructions


def test_adds_the_block_to_a_new_file(tmp_path):
    target = tmp_path / "AGENTS.md"
    assert install_instructions([target]) == [(target, "added")]
    text = target.read_text()
    assert text.startswith(BLOCK_START) and text.rstrip().endswith(BLOCK_END)
    assert "neumann dial" in text


def test_keeps_the_users_own_instructions(tmp_path):
    target = tmp_path / "CLAUDE.md"
    target.write_text("Postman CLI is installed on this device.\n")
    install_instructions([target])
    assert target.read_text().startswith("Postman CLI is installed on this device.\n")


def test_running_twice_changes_nothing(tmp_path):
    target = tmp_path / "AGENTS.md"
    install_instructions([target])
    before = target.read_text()
    assert install_instructions([target]) == [(target, "unchanged")]
    assert target.read_text() == before


def test_an_old_block_is_replaced_not_duplicated(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text(f"mine\n\n{BLOCK_START}\nold wording\n{BLOCK_END}\n\nmore of mine\n")
    assert install_instructions([target]) == [(target, "updated")]
    text = target.read_text()
    assert text.count(BLOCK_START) == 1 and "old wording" not in text
    assert text.startswith("mine\n") and text.rstrip().endswith("more of mine")


def test_targets_are_instruction_files_of_installed_tools(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".codex").mkdir()
    assert default_instruction_files(tmp_path) == [tmp_path / ".claude" / "CLAUDE.md", tmp_path / ".codex" / "AGENTS.md"]
