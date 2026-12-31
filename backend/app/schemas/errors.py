"""The body of every error response."""

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    # Filled in only for validation errors.
    details: list[ErrorDetail] = []


class ErrorResponse(BaseModel):
    error: ErrorBody
