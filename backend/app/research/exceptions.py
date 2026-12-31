"""What can go wrong in research.

They are errors of agents, so a workflow handles them without translation. Their
messages are shown to creators, so never put the provider's own text in them.
"""

from app.agents.exceptions import AgentError, AgentTemporaryError


class ResearchError(AgentError):
    message = "The research failed."


class ResearchNotConfiguredError(ResearchError):
    """There is no provider, or it refuses our key. The log says which."""

    message = "Research is not available."


class ResearchLimitError(ResearchError):
    """The creator's daily limit or the provider's quota is used up."""

    message = "The research limit is reached. Try again tomorrow."


class ResearchUnavailableError(ResearchError, AgentTemporaryError):
    message = "The research sources cannot be reached at the moment."
