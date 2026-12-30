from roboz.runtime import EventPipe
from roboz.shed.tools import FilesystemContext
from roboz.shed.tools.pdf import get_pdf_tool


def bind(ctx: FilesystemContext) -> None:
    get_pdf_tool(ctx, pipe=EventPipe())
