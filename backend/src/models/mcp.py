from uuid import UUID

from sqlalchemy import Enum, ForeignKey, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.models._base import AbstractBase


class McpConnection(AbstractBase):
    __tablename__ = "mcp_connections"
    __table_args__ = (UniqueConstraint("workspace_id", "server_url", name="uq_mcp_connections_workspace_url"),)

    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    server_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    transport: Mapped[McpTransportEnum] = mapped_column(
        Enum(McpTransportEnum, native_enum=False, length=32),
        nullable=False,
        default=McpTransportEnum.STREAMABLE_HTTP,
    )
    auth_type: Mapped[McpAuthTypeEnum] = mapped_column(
        Enum(McpAuthTypeEnum, native_enum=False, length=32),
        nullable=False,
        default=McpAuthTypeEnum.BEARER,
    )
    encrypted_credentials: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_key_version: Mapped[int] = mapped_column(Integer, nullable=False)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship(
        "Workspace",
        back_populates="mcp_connections",
        lazy="raise",
    )
