from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.skills import FilesystemContext

FilesystemContext(PermissionPolicy.local(Path.cwd()), EventPipe(), tool_data_dir=Path.cwd())
