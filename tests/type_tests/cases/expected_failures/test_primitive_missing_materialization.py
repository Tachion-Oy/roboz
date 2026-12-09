"""Explicit materialization declarations require an implementation."""

from roboz.tooling import Materializable


class Unfinished(Materializable):
    pass


Unfinished()
