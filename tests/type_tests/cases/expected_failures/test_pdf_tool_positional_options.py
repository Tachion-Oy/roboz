from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools.pdf import get_pdf_tool

options = PermissionPolicy.local(Path.cwd()).tool_options(EventPipe())
get_pdf_tool(options)
