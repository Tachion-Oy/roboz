from roboz.runtime import EventPipe
from roboz.shed.tools import FilesystemContext
from roboz.shed.tools import get_read_images_tool


def bind(ctx: FilesystemContext) -> None:
    get_read_images_tool(ctx, pipe=EventPipe())
