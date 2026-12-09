"""Resource availability checks must return DependencyFailure or None."""

from roboz.dependencies import ExecutableDependency


class InvalidCheck(ExecutableDependency):
    def check(self) -> str:
        return "available"
