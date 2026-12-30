from pathlib import Path

from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext, get_apply_patch

ctx = FilesystemContext(PermissionPolicy.local(Path.cwd()))
get_apply_patch(ctx, base=Path.cwd())
