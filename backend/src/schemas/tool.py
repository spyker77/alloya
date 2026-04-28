from typing import Any

from pydantic import BaseModel, Field, field_validator


class ToolServer(BaseModel):
    url: str = Field(..., description="The webhook URL to call when tool is invoked")
    timeout_seconds: float = Field(default=10.0, ge=1.0, le=30.0, description="Request timeout in seconds")
    headers: dict[str, str] = Field(default_factory=dict, description="Custom headers to include in request")

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return v


class ToolFunctionParameters(BaseModel):
    type: str = "object"
    properties: dict[str, Any] = Field(default_factory=dict)
    required: list[str] = Field(default_factory=list)
    additionalProperties: bool = False


class ToolFunction(BaseModel):
    name: str = Field(..., min_length=1, max_length=64, description="Function name (alphanumeric and underscores)")
    description: str = Field(..., description="Description of what the function does")
    parameters: ToolFunctionParameters = Field(default_factory=ToolFunctionParameters)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not v.replace("_", "").isalnum():
            raise ValueError("Function name must be alphanumeric with underscores only")
        return v


class CustomToolDefinition(BaseModel):
    type: str = Field(default="function", description="Tool type (currently only 'function' is supported)")
    function: ToolFunction
    server: ToolServer | None = Field(None, description="Server configuration for webhook execution")


class ToolExecutionRequest(BaseModel):
    call_id: str = Field(..., description="Unique identifier for the call")
    tool_call_id: str = Field(..., description="Unique identifier for this tool invocation")
    tool_name: str = Field(..., description="Name of the tool being executed")
    arguments: dict[str, Any] = Field(default_factory=dict, description="Arguments passed to the tool")
    timestamp: str = Field(..., description="ISO 8601 timestamp of the tool call")


class ToolExecutionResponse(BaseModel):
    result: str | dict[str, Any] = Field(..., description="The result to return to the AI")
    error: str | None = Field(None, description="Error message if execution failed")
