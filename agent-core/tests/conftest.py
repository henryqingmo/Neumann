import pytest


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    """Vault commits in tests need an author, whatever the machine's git config says."""
    for var, value in {
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(var, value)
