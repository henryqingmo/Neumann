"""The per-topic dial: do it / explain / guide me."""

import pytest

from neumann.cli import main
from neumann.dial import get_dial, list_dial, set_dial
from neumann.errors import WorkflowError


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "learner").mkdir()
    (tmp_path / "neumann.toml").write_text('deployment = "personal"\n[dial]\ndefault = "explain"\ndebugging = "guide"\n')
    return tmp_path


def test_unknown_topics_use_the_vault_default(vault):
    assert get_dial(vault, "consistent-hashing") == "explain"


def test_vault_settings_seed_specific_topics(vault):
    assert get_dial(vault, "debugging") == "guide"


def test_the_users_choice_overrides_the_seed(vault):
    set_dial(vault, "debugging", "do")
    assert get_dial(vault, "debugging") == "do"
    assert "debugging" in (vault / "learner" / "dial.toml").read_text()


def test_without_any_settings_the_default_is_explain(tmp_path):
    assert get_dial(tmp_path, "anything") == "explain"


def test_only_three_settings_exist(vault):
    with pytest.raises(WorkflowError):
        set_dial(vault, "debugging", "lecture")


def test_list_merges_seeds_and_choices(vault):
    set_dial(vault, "fsrs", "do")
    assert list_dial(vault) == {"default": "explain", "debugging": "guide", "fsrs": "do"}


def test_cli_gets_and_sets(vault, capsys):
    assert main(["dial", "debugging", "--vault", str(vault)]) == 0
    assert capsys.readouterr().out.strip() == "debugging: guide"
    assert main(["dial", "debugging", "explain", "--vault", str(vault)]) == 0
    assert get_dial(vault, "debugging") == "explain"
