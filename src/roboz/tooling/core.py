"""Runtime tool and context-bound factory implementations."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from copy import deepcopy
from logging import getLogger
from typing import Any, Callable, Sequence, Type, get_type_hints

from roboz._naming import validate_public_name
from roboz.models import Empty, Invoke, Message, Stop, ToolType
from roboz.models._schema import get_constituent_types
from roboz.tooling._protocols import FactoryToolFuncProtocol, ToolFuncProtocol
from roboz.tooling.context import Materializable
from roboz.dependencies import (
    ExternalDependency,
    dedupe_external_dependencies,
)

logger = getLogger(__name__)

_NO_CONTEXT_INSPECTION = object()


def _validate_default_chains(
    tools: Collection[Tool], defaults: Sequence[Tool] = ()
) -> None:
    """Check links by bound identity because factories allow default overrides."""
    scheduled = {t.id: t for t in defaults}
    scheduled.update((t.id, t) for t in tools if t.default)
    for tool in tools:
        if tool.default and tool.chained_to:
            raise ValueError(f"Default tool '{tool.name}' cannot declare chained_to")
        for parent in tool.chained_to or ():
            if parent.id in scheduled:
                raise ValueError(
                    f"Tool '{tool.name}' cannot follow default tool '{scheduled[parent.id].name}'"
                )


class Tool[TInput: Empty, TOutput: Empty | Invoke | Stop]:
    """Typed executable action that can participate in an agent tool graph."""

    def __init__[TOther: Empty | Stop](
        self,
        *,
        caller: ToolFuncProtocol[TInput, Any],
        chained_to: (
            Sequence[Tool[Any, TInput] | Factory[Any, TInput, Any]]
            | Sequence[Tool[Any, TInput | TOther] | Factory[Any, TInput | TOther, Any]]
            | Tool[Any, TInput]
            | Factory[Any, TInput, Any]
            | Tool[Any, TInput | TOther]
            | Factory[Any, TInput | TOther, Any]
            | None
        ),
        chain_condition: (Callable[[TInput], bool] | Callable[[TInput | TOther], bool]),
        description: str = "",
        default: bool = False,
        _id: str | None = None,
        _context: object | None = None,
    ):
        """Initialize a tool from its callable, description, and chain edges."""
        self.caller: ToolFuncProtocol[TInput, Any] = caller
        self.name = caller.__name__
        self.InputModel, self.OutputModel = self._get_tool_signature(caller)
        self.description: str = description
        self.default = default
        self.chained_to = None
        self.chain_condition = lambda x: True
        self.chain(chained_to=chained_to, chain_condition=chain_condition)
        self._id = _id if _id is not None else str(uuid.uuid4())
        self._context = _context

    @property
    def tool_type(self) -> ToolType:
        """Classify this tool by its scheduling flag and current chain parents."""
        if self.default:
            return ToolType.DEFAULT
        return ToolType.PASSIVE if self.chained_to else ToolType.ACTIVE

    @property
    def name(self) -> str:
        """Return the validated model-facing tool name."""
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        self._name = validate_public_name(value, kind="tool")

    def rename(self, name: str) -> Tool:
        """Rename this tool in place and return it for fluent composition."""
        self.name = name
        return self

    def chain[TOther: Empty | Stop](
        self,
        chained_to: (
            Sequence[Tool[Any, TInput] | Factory[Any, TInput, Any]]
            | Sequence[Tool[Any, TInput | TOther] | Factory[Any, TInput | TOther, Any]]
            | Tool[Any, TInput]
            | Factory[Any, TInput, Any]
            | Tool[Any, TInput | TOther]
            | Factory[Any, TInput | TOther, Any]
            | None
        ),
        chain_condition: (
            Callable[[TInput], bool] | Callable[[TInput | TOther], bool] | None
        ) = None,
    ) -> Tool[TInput, TOutput]:
        """Append parent edges and optionally replace the chain predicate."""
        if chained_to is None:
            self.chained_to = None
        else:
            new_targets = (
                [chained_to]
                if not isinstance(chained_to, Sequence)
                else list(chained_to)
            )
            existing_targets = [] if self.chained_to is None else list(self.chained_to)
            existing_targets.extend(new_targets)
            self.chained_to = existing_targets

        if chain_condition is not None:
            self.chain_condition = chain_condition
        return self

    @property
    def id(self) -> str:
        """Return this tool instance's stable graph identity."""
        return self._id

    def external_dependencies(self) -> tuple[ExternalDependency, ...]:
        """Inspect the retained context's current resources, deduplicated by ID.

        Plain tools and contexts without an inspection method report no
        resources. Context inspection errors propagate.

        Raises:
            TypeError: If inspection is non-callable or returns a non-tuple or
                non-resource entries.
        """
        inspect = getattr(
            self._context, "external_dependencies", _NO_CONTEXT_INSPECTION
        )
        if inspect is _NO_CONTEXT_INSPECTION:
            return ()
        if not callable(inspect):
            raise TypeError("context external_dependencies must be callable")
        resources = inspect()
        if not isinstance(resources, tuple):
            raise TypeError("context external_dependencies() must return a tuple")
        return dedupe_external_dependencies(resources)

    def copy[TOther: Empty | Stop](
        self,
        *,
        name: str | None = None,
        chained_to: (
            Sequence[Tool[Any, TInput] | Factory[Any, TInput, Any]]
            | Sequence[Tool[Any, TInput | TOther] | Factory[Any, TInput | TOther, Any]]
            | Tool[Any, TInput]
            | Factory[Any, TInput, Any]
            | Tool[Any, TInput | TOther]
            | Factory[Any, TInput | TOther, Any]
            | None
        ) = None,
        chain_condition: (
            Callable[[TInput], bool] | Callable[[TInput | TOther], bool] | None
        ) = None,
        description: str = "",
    ) -> Tool[TInput, TOutput]:
        """Copy this tool with a fresh identity and optional graph overrides."""
        t: Tool[TInput, TOutput] = Tool(
            caller=self.caller,
            chained_to=chained_to if chained_to else self.chained_to,  # type: ignore[arg-type]
            chain_condition=self.chain_condition
            if chain_condition is None
            else chain_condition,
            description=description if description else self.description,
            default=self.default,
            _context=self._context,
        )
        if name is not None:
            t.name = name
            return t
        t.name = self.name
        return t

    @classmethod
    def to_tool_list(
        cls,
        items: Sequence[Tool | Sequence[Tool]] | None,
    ) -> list[Tool]:
        """Flatten ``Tool | Sequence[Tool]`` (or ``None``) into a list."""
        if items is None:
            return []
        result: list[Tool] = []
        for item in items:
            if isinstance(item, Sequence):
                result.extend(list(item))
            else:
                result.append(item)
        return result

    @classmethod
    def require_chain_start(cls, value: Tool | Sequence[Tool]) -> None:
        """Raise ValueError when every tool of a value is chained to another tool."""
        tools = cls.to_tool_list([value])
        if tools and all(t.chained_to for t in tools):
            names = ", ".join(t.name for t in tools)
            raise ValueError(
                "chained tools need the tool that starts their chain"
                f" in the same sequence: {names}"
            )

    def _get_tool_signature(
        self,
        func: ToolFuncProtocol[TInput, Any],
    ) -> tuple[type[TInput], type[Empty | Invoke | Stop]]:
        hints = get_type_hints(func)
        if set(hints.keys()) - {"input", "messages", "return"}:
            raise ValueError(
                f"All Tools must have only 'input' and 'messages' as their arguments: {hints.keys()}"
            )

        inputModel: Type[TInput] = hints["input"]
        outputModel: type[Empty | Invoke | Stop] = hints["return"]

        if not issubclass(inputModel, Empty):
            raise ValueError(f"input must be subclass of '{Empty}'")

        output_types = get_constituent_types(outputModel)
        for arg in output_types:
            if not (
                issubclass(arg, Empty)
                or issubclass(arg, Invoke)
                or issubclass(arg, Stop)
            ):
                raise ValueError(
                    f"output must be subclass of '{Empty}', '{Invoke}' or '{Stop}', got '{arg.__name__}'"
                )
        return inputModel, outputModel

    def __call__(self, input: Invoke | Empty, messages: list[Message]) -> TOutput:
        """Validate a detached projected input and invoke the tool callable."""
        reduced_input = self.InputModel(
            **deepcopy(
                {
                    k: getattr(input, k)
                    for k in input.model_dump()
                    if k in set(self.InputModel.model_fields)
                }
            )
        )
        return self.caller(input=reduced_input, messages=messages)  # type: ignore[return-value]


class Factory[
    TInput: Empty,
    TOutput: Empty | Invoke | Stop,
    TCtx,
]:
    """Context-bound constructor for typed tools and their dependencies."""

    def __init__[TOther: Empty | Stop](
        self,
        func: FactoryToolFuncProtocol[TInput, TOutput, TCtx],
        *,
        chained_to: (
            Sequence[Tool[Any, TInput] | Factory[Any, TInput, Any]]
            | Sequence[Tool[Any, TInput | TOther] | Factory[Any, TInput | TOther, Any]]
            | Tool[Any, TInput]
            | Factory[Any, TInput, Any]
            | Tool[Any, TInput | TOther]
            | Factory[Any, TInput | TOther, Any]
            | None
        ) = None,
        chain_condition: (Callable[[TInput], bool] | Callable[[TInput | TOther], bool]),
        description: str = "",
        default: bool = False,
    ) -> None:
        """Initialize a reusable factory from a typed context callable."""
        self._func = func
        self._chained_to = chained_to
        self._chain_condition = chain_condition
        self.name = func.__name__
        self.description: str = description
        self.default = default
        self._id = str(uuid.uuid4())

    @property
    def name(self) -> str:
        """Return the validated model-facing factory name."""
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        self._name = validate_public_name(value, kind="factory")

    @property
    def id(self) -> str:
        """Return the identity shared by tools materialized from this factory."""
        return self._id

    def __call__(
        self, ctx: TCtx, *, default: bool | None = None
    ) -> Tool[TInput, TOutput]:
        """Bind the supplied object without copying or inspecting its resources.

        Any concrete context type is supported and checked statically. Resource
        inspection is optional; when provided, its method must be callable.
        Runtime binding does not validate the context's annotation. A context
        implementing ``Materializable`` is initialized immediately before the
        factory callable runs, preserving the supplied object. ``default``
        overrides, for this tool, whether the factory builds default tools.

        Raises:
            TypeError: If ``external_dependencies`` is present but non-callable.
        """
        inspect = getattr(ctx, "external_dependencies", _NO_CONTEXT_INSPECTION)
        if inspect is not _NO_CONTEXT_INSPECTION and not callable(inspect):
            raise TypeError("context external_dependencies must be callable")

        def _func_ctx(input: TInput, messages: list[Message]) -> TOutput:
            if isinstance(ctx, Materializable):
                ctx.materialize()
            return self._func(input=input, messages=messages, ctx=ctx)

        _func_ctx.__name__ = self._func.__name__
        _func_ctx.__annotations__ = {
            k: v for k, v in self._func.__annotations__.items() if k != "ctx"
        }
        t: Tool[TInput, TOutput] = Tool(
            caller=_func_ctx,
            chained_to=self._chained_to,
            chain_condition=self._chain_condition,
            description=self.description,
            default=self.default if default is None else default,
            _id=self.id,
            _context=ctx,
        )
        return t
