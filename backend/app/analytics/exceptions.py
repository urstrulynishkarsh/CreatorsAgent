"""What can go wrong with connected accounts and their analytics.

They are agent errors, so their messages are shown to creators and stored. Never put a
platform's own text in them: it can repeat a request, which holds a token.
"""

from app.agents.exceptions import AgentError, AgentTemporaryError


class AnalyticsError(AgentError):
    message = "The platform's analytics could not be read."


class AnalyticsNotConfiguredError(AnalyticsError):
    message = "This platform is not set up."


class AccountNotConnectedError(AnalyticsError):
    """The platform did not give access, or the creator did not agree to it."""

    message = "The account could not be connected. Please start again."


class AuthorizationExpiredError(AnalyticsError):
    """The creator removed our access, or it ended. Only they can renew it."""

    message = "The access to this account has ended. Connect it again."


class MissingPermissionError(AnalyticsError):
    message = "A permission is missing. Connect the account again and allow all of them."


class NotEligibleError(AnalyticsError):
    message = "This account has no analytics."


class UnsupportedQueryError(AnalyticsError):
    """The API does not have what we asked for, such as a metric of another media type."""


class AnalyticsLimitError(AnalyticsError):
    """Repeating the request soon cannot help."""

    message = "The limit for analytics is reached. Try again tomorrow."


class AccountDisconnectedError(AnalyticsError):
    message = "An account was disconnected while it was analyzed."


class AnalyticsUnavailableError(AnalyticsError, AgentTemporaryError):
    message = "The platform's analytics are temporarily unavailable."


class NoAccountError(AnalyticsError):
    message = "Connect a YouTube or Instagram account first."
