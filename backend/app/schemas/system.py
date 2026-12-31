"""Responses of the system endpoints."""

from typing import Literal

from pydantic import BaseModel

ServiceState = Literal["up", "down"]


class SystemInfoResponse(BaseModel):
    name: str
    version: str
    environment: str


class ServiceStates(BaseModel):
    backend: ServiceState
    postgres: ServiceState
    redis: ServiceState


class SystemStatusResponse(BaseModel):
    status: Literal["operational", "degraded"]
    services: ServiceStates
