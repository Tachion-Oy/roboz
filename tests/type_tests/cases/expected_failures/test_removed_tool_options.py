from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy

PermissionPolicy.local(Path.cwd()).tool_options(EventPipe())
