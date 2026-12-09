"""Context constructor fields preserve their concrete types."""

from roboz.shed.tools import PurgeFilesContext

PurgeFilesContext(folders=["data"], pattern="*.md", max_files=5)
