"""Explicit inspection declarations require resource objects in the returned tuple."""

from roboz.tooling import HasExternalDependencies


class InvalidContext(HasExternalDependencies):
    def external_dependencies(self) -> tuple[str, ...]:
        return ("an endpoint name",)
