from pathlib import Path

from roboz.shed.models import ActionVerdict
from roboz.shed.tools import get_read_images_tool

get_read_images_tool(Path.cwd(), ActionVerdict.allow)
