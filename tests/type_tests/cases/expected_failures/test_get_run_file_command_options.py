from pathlib import Path

from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext, get_run_file_command

ctx = FilesystemContext(PermissionPolicy.local(Path.cwd()))
get_run_file_command(ctx, tool_data_dir=Path.cwd())
