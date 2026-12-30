from pathlib import Path

from roboz.shed.sandbox import Sandbox

Sandbox(Path.cwd(), tool_data_dir=Path("storage"))
