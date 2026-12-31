"""What can go wrong with uploaded videos.

They are errors of agents, so a workflow handles them without translation, and
app/errors.py gives them a status where a request causes them. Their messages are shown
to creators, so never put the text of FFmpeg or of a provider in them.
"""

from app.agents.exceptions import AgentError, AgentTemporaryError


class VideoError(AgentError):
    message = "The video could not be processed."


class VideoNotFoundError(VideoError):
    """Also for a video of another creator, which must look the same."""

    message = "Video not found."


class VideoNotConfiguredError(VideoError):
    message = "Video analysis is not available."


class VideoConsentError(VideoError):
    """The creator has not agreed that the video is sent to a service that is in use."""

    def __init__(self, services: list[str]) -> None:
        super().__init__(
            "Analyzing this video sends its sound, pictures, or transcript to"
            f" {', '.join(services)}. Agree to that first."
        )


class VideoTooLargeError(VideoError):
    message = "The video is too large."


class VideoTypeError(VideoError):
    message = "This is not a supported video. Use MP4, MOV, WebM, or MKV."


class InvalidVideoError(VideoError):
    """The file is damaged, or breaks a limit."""

    message = "The video cannot be read. The file may be damaged."


class UploadInterruptedError(VideoError):
    message = "The upload was interrupted. Try again."


class VideoStorageError(VideoError):
    message = "The video could not be stored."


class VideoLimitError(VideoError):
    message = "The limit of video analyses is reached. Try again tomorrow."


class VideoUnavailableError(VideoError, AgentTemporaryError):
    message = "Video analysis is temporarily unavailable."


class MediaToolError(VideoError):
    """FFmpeg failed, took too long, or produced too much."""


class TranscriptionError(VideoError):
    message = "The transcription service failed."
