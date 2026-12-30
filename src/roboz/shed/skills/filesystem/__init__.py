"""Filesystem instructions and guarded tools bound to one runtime policy."""

from roboz.skill import Skill
from roboz.tooling import Tool

from roboz.shed.identifiers import FILESYSTEM_SKILL_NAME
from roboz.shed.tools.apply_patch import get_apply_patch
from roboz.shed.tools.cli_commands import get_run_file_command
from roboz.shed.tools.contexts import FilesystemContext
from roboz.shed.tools.images import get_read_images_tool

from .prompts import DESCRIPTION, INSTRUCTIONS


def _build_tools(ctx: FilesystemContext) -> list[Tool]:
    return [
        *get_run_file_command(ctx),
        *get_apply_patch(ctx),
        *get_read_images_tool(**ctx.permissions.tool_options(ctx.pipe)),
    ]


filesystem_skill = Skill.factory(
    name=FILESYSTEM_SKILL_NAME,
    description=DESCRIPTION,
    instructions=INSTRUCTIONS,
    build_tools=_build_tools,
)

__all__ = ["FilesystemContext", "filesystem_skill"]
