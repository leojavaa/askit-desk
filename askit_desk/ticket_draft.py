"""Validated issue details accepted by the ticket creation service."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class TicketDraft(BaseModel):
    """Complete issue details extracted from the employee's conversation."""

    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    title: Annotated[str, Field(min_length=1, max_length=160)]
    description: Annotated[str, Field(min_length=1, max_length=4000)]
    #we can retrive these values from database
    service: Literal["vpn", "email", "wifi", "account", "laptop", "other"]
    category: Literal["connectivity", "access", "hardware", "software", "other"]
    device_ref: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    error_code: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class FieldChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: Literal["title", "description", "service", "category", "device_ref", "error_code"]
    value: str | None
