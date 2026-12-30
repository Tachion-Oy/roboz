from roboz.runtime import EventPipe
from roboz.shed.tools import FilesystemContext
from roboz.shed.skills import pdf_skill


def bind(ctx: FilesystemContext) -> None:
    pdf_skill(ctx, pipe=EventPipe())
