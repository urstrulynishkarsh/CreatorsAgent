"""Base class of the schemas that are filled from database models."""

from pydantic import BaseModel, ConfigDict


class RecordSchema(BaseModel):
    """List every returned field explicitly, so new columns are not exposed."""

    model_config = ConfigDict(from_attributes=True)
