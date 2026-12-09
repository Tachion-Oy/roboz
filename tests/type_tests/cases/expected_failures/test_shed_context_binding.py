"""Shed factories reject contexts for a different tool."""

from roboz.runtime import EventPipe
from roboz.shed.tools import SleepContext, purge_files

purge_files(SleepContext(pipe=EventPipe(), seconds=0))
