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
    options = ctx.permissions.tool_options(ctx.pipe)
    return [
        *get_run_file_command(**options, tool_data_dir=ctx.permissions.tool_data_dir),
        *get_apply_patch(**options, tool_data_dir=ctx.permissions.tool_data_dir),
        *get_read_images_tool(**options),
    ]


filesystem_skill = Skill.factory(
    name=FILESYSTEM_SKILL_NAME,
    description=DESCRIPTION,
    instructions=INSTRUCTIONS,
    build_tools=_build_tools,
)

__all__ = ["FilesystemContext", "filesystem_skill"]
