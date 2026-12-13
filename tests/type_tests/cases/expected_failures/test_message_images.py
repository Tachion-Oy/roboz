"""Message attachments require typed images."""

from roboz.models import Message, Role

Message(role=Role.USER, content="Describe", images=["https://example.com/a.png"])
