"""An event pipe takes a message or an input shape, never bare text."""

from roboz.runtime import EventPipe

EventPipe()("script line")
