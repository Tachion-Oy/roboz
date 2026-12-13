"""Image attachments require a supported detail value."""

from roboz.models import Image

Image(url="https://example.com/a.png", detail="invalid")
