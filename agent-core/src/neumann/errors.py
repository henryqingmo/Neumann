class WorkflowError(Exception):
    """A refused or failed vault operation, with a message meant for the user."""


class GitError(Exception):
    pass
