"""What can go wrong in agents and workflows.

Messages are shown to creators and stored, so never put a prompt, a model's answer, or
the text of another exception in them.
"""


class AgentError(Exception):
    """An agent cannot do its task. Raise a subclass, optionally with a message."""

    message = "The agent could not complete the task."
    # Whether the same task may succeed if it is simply repeated.
    retryable = False

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.message
        super().__init__(self.message)


class AgentTemporaryError(AgentError):
    """For example, an external service that is down. The workflow tries again."""

    message = "The agent could not complete the task at the moment."
    retryable = True


class AgentInputError(AgentError):
    message = "The agent cannot work with this request."


class AgentOutputError(AgentError):
    message = "The agent gave a result that could not be used."


class AgentTimeoutError(AgentError):
    message = "The agent took too long."


class AgentNotFoundError(AgentError):
    message = "No agent is available for this task."


class AgentInterruptedError(AgentError):
    """The process ended while the agent ran, as often as the agent may be tried."""

    message = (
        "The agent was interrupted too often. It may have finished part of its work."
    )


class PlanError(AgentError):
    message = "No plan could be made for this request."


class AgentRegistrationError(Exception):
    """A mistake in our code: the agent's description is invalid or its name taken."""


class WorkflowError(Exception):
    """A workflow cannot be started, continued, or shown."""

    message = "The workflow request failed."

    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.message
        super().__init__(self.message)


class ProfileRequiredError(WorkflowError):
    message = "Create a creator profile first."


class WorkflowNotFoundError(WorkflowError):
    """Also for a workflow of another creator, which must look the same."""

    message = "Workflow not found."


class WorkflowConflictError(WorkflowError):
    message = "The workflow cannot be continued in its current state."


class WorkflowUnavailableError(WorkflowError):
    """The database failed. The workflow can be resumed from its last checkpoint."""

    message = "Workflows are temporarily unavailable."
