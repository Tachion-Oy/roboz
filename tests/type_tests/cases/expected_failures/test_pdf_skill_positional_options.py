from pathlib import Path

from roboz.shed.skills import pdf_skill

pdf_skill({"base": Path.cwd()})
