from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.skills import pdf_skill

options = PermissionPolicy.local(Path.cwd()).tool_options(EventPipe())
pdf_skill(options)
