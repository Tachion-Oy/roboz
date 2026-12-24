from pathlib import Path

from roboz.shed.sandbox import Sandbox

sandbox = Sandbox(Path("workspace"))
sandbox.scope = "unchecked"
