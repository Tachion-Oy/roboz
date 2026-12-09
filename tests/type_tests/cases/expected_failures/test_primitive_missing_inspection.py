"""Opting into the inspection protocol requires its method."""

from dataclasses import dataclass

from roboz.tooling import HasExternalDependencies


@dataclass(frozen=True, kw_only=True)
class IncompleteContext(HasExternalDependencies):
    label: str


IncompleteContext(label="example")
