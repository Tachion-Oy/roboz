from pathlib import Path

from roboz.shed.tools.pdf import get_pdf_tool

get_pdf_tool({"base": Path.cwd()})
