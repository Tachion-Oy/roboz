<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/roboz-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/roboz-logo-light.svg">
    <img alt="RoboZ" src="https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/roboz-logo-light.svg" width="560">
  </picture>

  <p><strong>Chain tools. Skip calls.</strong></p>
</div>

RoboZ is a framework for building llm powered agents. The main idea is that ordinary tools may be chained conditionally to a subsequent tool thus allowing easy injection of deterministic flows into agentic processes.

[![CI](https://github.com/Tachion-Oy/roboz/actions/workflows/ci.yml/badge.svg)](https://github.com/Tachion-Oy/roboz/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/roboz.svg)](https://pypi.org/project/roboz/)
[![Python versions](https://img.shields.io/pypi/pyversions/roboz.svg)](https://pypi.org/project/roboz/)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](https://github.com/Tachion-Oy/roboz/blob/main/LICENSE)

> [!WARNING]
> RoboZ requires Python 3.13 or newer. APIs may change before 1.0.

## Table of contents

- [Basic idea](#basic-idea)
- [Start here: Agent with a tool](#start-here-agent-with-a-tool)
- [The central abstraction](#the-central-abstraction)
- [Why is this framework useful?](#why-is-this-framework-useful)
- [Chains, factories, truncation and many endpoints](#chains-factories-truncation-and-many-endpoints)
- [Try it out](#try-it-out)
- [RoboZ CLI](#roboz-cli)
  - [Create a local tool or skill](#create-a-local-tool-or-skill)
- [Deployable agents and capabilities](#deployable-agents-and-capabilities)
- [Parallel subagents](#parallel-subagents)
- [Shed](#shed)
  - [Guarded file CLI](#guarded-file-cli)
  - [User-approved shell commands](#user-approved-shell-commands)
  - [Waiting for background work](#waiting-for-background-work)
  - [Image reading](#image-reading)
- [Endpoints and model catalogues](#endpoints-and-model-catalogues)
  - [Use the bundled examples](#use-the-bundled-examples)
  - [Create a project catalogue](#create-a-project-catalogue)
  - [Restore the bundled examples](#restore-the-bundled-examples)
- [API key encryption](#api-key-encryption)
- [Module map](#module-map)
- [Robozium](#robozium)
- [Development](#development)
- [License](#license)

## Basic idea

![Tool-chaining workflow](https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/tool-chaining.svg)

### Problems to solve: Context bloat and too many llm calls
Suppose the task we want to achieve is ask our buddy Bob out to lunch and then book a table. For the sake of argument assume that our agent has access to the following tools presented as MCP servers (Note: this is an example, RoboZ has native Tool primitives):

- Ask Bob what they want
- Find a restaurant
- Book a table.

In the usual approach an agent is presented each tool separately in their system prompt and it must call them one-by-one to complete the task. When the agent is completing the task, at every turn it must choose the correct tool, formulate its output accordingly and absorb the reply into its context, which already must contain the specific instructions on how to use each tool. In addition, at each turn one has to wait for the llm to reply, each reply costs tokens and each reply risks a mistake from the llm.

### Deterministic chains
The philosophy in RoboZ is that often workflows are mostly deterministic and only on occasion does one need to call an llm. For example in RoboZ an agent would trigger the "ask Bob if they want to have lunch" tool and all subsequent steps come by way of chaining: each tool can be chained to other tools upstream where their outputs are passed down the chain. Each link/edge may introduce a True/False condition, in our case the condition is if Bob is interested in having lunch with us at all. If he is not, RoboZ allows for the chain to break and returns back to the default tool, which for an agentic process is usually "ask the llm what to do next". The default mode is that chained tools are not presented to the agent, they are thus *passive* or in other words their role is strictly in forming deterministic workflows and they cannot be invoked.

Chaining also provides a permission guard for tool calls. CLI commands and patches share the same permission checks. A denied operation cannot execute; a CLI sequence can continue to an independently guarded fallback.


## Start here: Agent with a tool

```python
from random import choice

from roboz import Agent, tool
from roboz.examples.simpsons_quotes import QUOTES
from roboz.llm.endpoints import MockLLMEndpoint
from roboz.models import Empty, Message, Stop


@tool
def get_quote(input: Empty, messages: list[Message]) -> Stop:
    """Return a random Simpsons quote and then stop."""
    return Stop(value=choice(QUOTES))


mock = MockLLMEndpoint(
    responses=[{"action": "get_quote", "rationale": "Need Simpsons quote!"}]
)

agent = Agent(
    name="demo",
    system_prompt="You are a Simpsons quote generator",
    agent_endpoint=mock,
    tools=[get_quote],
)

output, messages_ = agent.invoke()
print(f'"{output.value}"')
```

The above [simple example](https://github.com/Tachion-Oy/roboz/blob/main/src/roboz/examples/simple.py) uses the accompanying
[quote file](https://github.com/Tachion-Oy/roboz/blob/main/src/roboz/examples/simpsons_quotes.py). First add RoboZ to your
environment as shown in [Try it out](#try-it-out), then run it with

```bash
uv run python -m roboz.examples.simple
```
It creates an agent that returns a random
Simpsons quote. **The docstring in the tool is the instruction that the agent sees**. It uses a mock endpoint, with pre-determined replies, so you can run it without API keys.
The main contracts of RoboZ are already visible:

- `@tool` creates an instance of a usable tool for the agent
-  A tool's input and output are typed. Tools also receive the entire message stack as arguments. These are a fixed contract.
- Callable endpoints are single instances, as a hard rule
- Different output types impact the behavior, importantly `Stop` breaks out of the agentic loop
- `agent.invoke()` runs the agent and returns its output `Stop` and messages.

The above does not show the main idea of tool chaining, for that read the following sections.
## The central abstraction

An agent is a loop that calls tools. Everything is defined as a tool: Skills,  background agents, prompting the LLM, prompting the user, running nested agents, start up hooks etc. Everything.

**A tool can be triggered in three ways:**
- **Invoked by an agent**: The `prompt_llm` tool asks an LLM what to do next and its `Invoke` output always calls another tool. It is constructed internally for `AgentMode.STEERABLE` and `AgentMode.AUTONOMOUS` agents, but it is still just a tool.
- **By chaining**. After an invoked tool has fired RoboZ checks if a chained tool with a *true* chain condition exists (for more than one *true* condition for a fork you get a runtime error). If yes, the output is passed on and the process repeats until the first broken chain or all chained tools are exhausted
- **As default tools**. Defaults are called in order when no tools in a chain are left. A default cannot declare `chained_to` or be the target of such a link. The `prompt_llm` is then typically the last default tool for agentic processes. A tool is a default tool when its definition says so: `@tool(default=True)` or `@factory(default=True)`; pass it in `tools` like any other.

The traditional agentic approach is then a special case of a RoboZ agent if one just has the `prompt_llm` as the default with no chaining. An `AgentMode.DETERMINISTIC` agent has no `prompt_llm`; its default tools perform tasks directly in sequence. This is useful for a background agent that performs periodic maintenance work. `AgentMode.STEERABLE` agents may ask the user for input, while `AgentMode.AUTONOMOUS` agents cannot.

**Tools can be added and switched off while the agent runs.** A host puts `(item, available)` into `agent.tool_queue` from any thread, for example while the agent waits for the user's reply, where `item` is a tool, a tool chain or a skill; a default tool is queued like any other. A chain is queued as one sequence: `put` raises `ValueError` for a tool, or a sequence of tools, in which every tool is chained to another. Before the agent picks its next tool it applies everything queued in one step. An available item is added, and a queued skill loads on demand. The agent knows a tool by its name and a chain by the name of its root, so a copy of one it already has only switches that one on or off. An unavailable item stays registered but a call to it answers that the user switched it off; queue it as available to switch it back on. The model learns what changed by calling `inspect_self`, a tool bound to its own agent:

```python
from roboz.agent import OwnAgentContext, inspect_self

agent.add(tools=[inspect_self(OwnAgentContext(agent=agent))])
agent.tool_queue.put((new_tool, True))
agent.tool_queue.put((old_tool, False))
```

A host that deploys with `DeployableAgent` changes the selection instead: `definition.queue_capability_selection(agent, selection)` builds the capabilities that changed between off and on and queues what they return.

### API user input

Hosts bind a `roboz.runtime.UserIO` adapter with `bind_api_user_io`. Its
`request_input(message, timeout=None, *, accepts_images=False)` method returns
`Str`, `StrImage`, or `None` for a timeout. The keyword describes what the prompt
can consume; RoboZ checks model compatibility when making the LLM call.
Ordinary, initial, interruption, and retry prompts pass `accepts_images=True`.
Permission prompts use the text-only default. Custom conversational tools may
opt in through `interact_with_user(..., accepts_images=True)`, independent of
the tool's name or lifecycle events.

## Why is this framework useful?
### Tool Chaining
This may be used to reduce the number of llm calls, leading to a speed increase, lower cost and fewer AI errors. It also provides a useful way of introducing a guard layer for tool calls, which can be used to restrict agentic actions.
### Output Truncation
A tool’s output can be shortened or removed after a given number of later
messages. Permanently hidden operations do not count toward this age. Messages
that expire after entering context still count. The full log stays intact.
### Tool outputs are typed
The contract in RoboZ is that every action in the agentic loop is a tool call and all outputs are typed classes. Raw strings or JSON is never exchanged (unless explicitly opted in) as is and typed classes and validation are present throughout, with designated classes for tasks such as `Invoke` and `Stop`.
### LLM Endpoints are instances
As a fundamental design rule in Roboz, everything that depends on an LLM call must be trivially swappable to another provider or model. This makes changing an agent endpoint trivial and furthermore multi-endpoint functionality, where inside a single agent several endpoints are implemented, quite easy.

To see the above in practice see the [complex example](https://github.com/Tachion-Oy/roboz/blob/main/src/roboz/examples/complex.py) below.



## Chains, factories, truncation and many endpoints
![Number-escalation workflow](https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/number-escalation.svg)

In the code example below we illustrate some of the features that make RoboZ different from other frameworks.

**Tool chaining** is usually introduced via the decorator argument `chained_to`, which points from a downstream tool to the upstream tool whose output becomes its input (tools also possess a `.chain` method). The input/output contract must respect the class inheritance structure, so the upstream output must be a subclass of the downstream input. A possible `chain_condition` can be passed in, which by definition has access to the tool's input argument and returns a boolean. The chain condition must evaluate to at most one `true` condition, but it can evaluate to `false` on all links, in which case scheduling resumes with the next configured default. Keep defaults outside chains. For work that always runs together in a default cycle, use consecutive defaults. For conditional chaining, start with an ordinary tool. `AgentMode.STEERABLE` and `AgentMode.AUTONOMOUS` construct a `prompt_llm` tool backed by the agent endpoint; `AgentMode.DETERMINISTIC` uses the configured default tools.

The `escalate` is an example of a **tool factory**, which accepts context parameter `ctx` which is added to the tool's closure and calling the factory with a context argument returns a tool. A very common use case is a tool with an endpoint as a context. In RoboZ all llm **endpoints are instances**, so it is easy to have a specific endpoint for a tool, that is different from that of the agent, below we construct deterministic mock endpoints so that no API keys are required for the examples. Factories have precisely the same chaining arguments in their decorator as a tool.

Also demonstrated in the `escalate` factory is **message truncation**. This parameter is present in all `Tool` output types and allows the tool to decide if the output should be visible in the conversation passed on to the agent. A message can be truncated partially (show only n chars or just a caller stub) or completely. Importantly, we can choose to start applying the truncation only after the complete message has been shown to the agent n times. Below, we choose to show the message once and then truncate it completely, a useful pattern for example for long tracebacks etc.

All RoboZ tools by definition include the full **conversation messages** as input. These are not intended to be altered in place (although they can be and this is how e.g. *conversation compactification* works), but can be used to alter the behavior of tools in a non-trivial way. For example, a start up hook intended to show the agent some information at the start or performing some initial maintenance can simply be one of the default tools that in its body checks if it has already been called and if it has, does nothing.

**The tool instruction is its docstring**. In addition, the system prompt includes a *technical prompt* by default that gives the specific tool calling instructions. This can of course be switched off. When in doubt, you can always use the method `.show_agent_info()` to check the complete agent configuration including the system prompt, tools, dependencies, persistence locations etc.



```python
from builtins import input as read_input

from roboz import Agent, factory, tool
from roboz.llm import EndpointLike, MockLLMEndpoint, get_completion
from roboz.models import Empty, Int, Message, Role, Stop, Str, filter_messages
from roboz.models.truncation import Severity, Truncation
from roboz.runtime.io import interact_with_user
from roboz.runtime.sinks import CliSink
from roboz.tools import stop


@tool
def ask_number(input: Empty, messages: list[Message]) -> Int:
    """Ask the user for an integer, repeating until the response is valid."""
    while True:
        reply = read_input("Enter an integer: ")
        try:
            return Int(value=int(reply))
        except ValueError:
            print("Please enter an integer :)")


@factory(chained_to=ask_number, chain_condition=lambda x: x.value % 2 == 0)
def escalate(input: Int, messages: list[Message], ctx: EndpointLike) -> Stop | Str:
    """An even number?! Need to check this with HR!"""
    interact_with_user("Careful now, that is pretty spicy!", with_reply=False)
    prompt = f"The user chose {input.value}. Is this too hot to handle?! (y/n)?"
    verdict = get_completion(
        endpoint=ctx, messages=[Message(role=Role.SYSTEM, content=prompt)]
    )
    is_first_escalation = (
        len(filter_messages(caller="escalate", messages=messages)) == 0
    )
    if verdict == "y" and not is_first_escalation:
        return Stop(value="Too much spiciness, need to quit!")
    return Str(
        value="HR gave a pass, but still, let's show this to the agent only once.",
        truncation=Truncation(threshold=1, severity=Severity.REMOVE),
    )


@tool(chained_to=ask_number, chain_condition=lambda x: x.value % 2 != 0)
def give_praise(input: Int, messages: list[Message]) -> Str:
    """We need to give praise for such an erudite approach to the problem."""
    interact_with_user(f"{input.value} a fine and bold choice!", with_reply=False)
    return Str(value=f"{input.value} is good, no biggie.")


agent_endpoint = MockLLMEndpoint(
    responses=[
        *(10 * [{"action": "ask_number", "rationale": "This is my only job"}]),
        {"action": "stop", "rationale": "Enough numbers!", "value": ""},
    ]
)
guard_endpoint = MockLLMEndpoint(responses=10 * ["y"])

agent = Agent(
    name="demo",
    system_prompt=f"Without exception, use the {ask_number.name} tool.",
    event_sinks=[CliSink.default()],
    agent_endpoint=agent_endpoint,
    tools=[ask_number, escalate(guard_endpoint), give_praise, stop],
)
agent.invoke()


```

The above [complex example](https://github.com/Tachion-Oy/roboz/blob/main/src/roboz/examples/complex.py) is also bundled with
RoboZ. First add the library to your environment as shown in
[Try it out](#try-it-out), then run it with

```bash
uv run python -m roboz.examples.complex
```


## Try it out

Add RoboZ to a uv project and run the same bundled example. The one dependency
includes the core framework, Shed, Endpoints, and the OpenAI SDK:

```bash
uv add roboz
uv run python -m roboz.examples.simple
```

or with pip, install RoboZ into the active environment first:

```bash
python -m pip install roboz
python -m roboz.examples.simple
```

## RoboZ CLI

Installing RoboZ provides the `roboz` executable. All terminal commands are
implemented in `roboz.cli`:

| Command | Purpose |
| --- | --- |
| `roboz inventory init` | Create editable model catalogue JSON. |
| `roboz inventory generate` | Generate a typed catalogue from that JSON. |
| `roboz env encrypt` | Encrypt secrets in a dotenv file. |
| `roboz scripts serve` | Serve trusted host scripts on Linux. |
| `roboz scripts check` | Check the host script service. |
| `roboz tool init` | Create a tool wrapped as a capability. |
| `roboz skill init` | Create a skill capability with an attached tool. |

Use `roboz --help` or append `--help` to any command. In a uv project, prefix
commands with `uv run --locked` to use the project's pinned RoboZ version.
Successful commands exit with `0`, operational failures with `1`, invalid
arguments with `2`, and keyboard interruption with `130`.

The former `python -m roboz.endpoints` and
`python -m roboz.shed.tools.safe_scripts` commands and their CLI modules have
been removed. Update scripts to the commands above. For catalogues generated
by the old CLI, keep `models.json`, remove only the generated Python file, and
run `roboz inventory generate` to recreate it with the new header.

### Create a local tool or skill

Run either command from your application's repository root:

```sh
uv run --locked roboz tool init
uv run --locked roboz skill init
```

Each command creates its destination and any missing parent directories:

```text
local/
├── tools/simpsons_quotes/
│   ├── __init__.py
│   ├── tool.py
│   └── requirements.txt
└── skills/simpsons_quotes_skill/
    ├── __init__.py
    ├── tool.py
    └── requirements.txt
```

Edit the implementation in `tool.py`. In `__init__.py`, the tool example imports
that tool and wraps it in `CAPABILITY`; the skill example wraps its instructions
and attached tool together. The examples return a Simpsons quote and stop the
agent. They require no provider credentials or additional packages.

Both capabilities are selectable. Declaring the tool with `@tool(default=True)`
runs it before the model, which ends the run for this quote example.
The skill declares `loading=SkillLoading.ON_DEMAND`; use `SkillLoading.AUTOMATIC`
to load its instructions and tool immediately when selected. Set
`selectable=False` for a fixed capability.

Import capabilities directly into your application's deployment:

```python
from local.tools.simpsons_quotes import CAPABILITY as quote_tool
from local.skills.simpsons_quotes_skill import CAPABILITY as quote_skill

definition.add_capabilities(quote_tool, quote_skill)
```

The parent directories use Python namespace packages, so they need no
registration files. Each example owns an initially empty `requirements.txt`;
declare extra packages there and install them into the application environment
before importing the capability. The generator only creates source files.
Applications can discover these packages and install their requirements before
importing each package's `CAPABILITY`.

Use `--path local/tools/my_quotes` or `--path local/skills/my_guide` to choose a
different destination. Its directory name must be a lowercase snake-case Python
identifier and determines the generated names. A destination directly under an
import root must not reuse an importable module name such as `typing` or
`pydantic`; place such a package under `local/tools` or `local/skills` instead.
Existing destinations are never overwritten. This repository ignores all of
`/local/`; add that rule to your application's `.gitignore` too and back up
private source separately.

## Deployable agents and capabilities

`DeployableAgent` holds one ordered capability collection and the choices for
that definition. Constructor entries and later `add_capabilities(...)` entries
follow the same rules. The primitive requires no particular tool set.

```python
from roboz import Skill
from roboz.deployment import Capability, DeployableAgent, SkillLoading
from roboz.llm import MockLLMEndpoint
from roboz.tools import stop


class Stop(Capability):
    def __init__(self):
        super().__init__(name="stop")

    def build(self, agent, pipe):
        return (stop,)


class Guide(Capability):
    def __init__(self):
        super().__init__(
            name="guide", selectable=True, loading=SkillLoading.ON_DEMAND
        )

    def build(self, agent, pipe):
        return (
            Skill(name="guide", description="Project guidance", instructions="Help."),
        )


agent = DeployableAgent(
    name="assistant",
    system_prompt="Help the user.",
    capabilities=(Stop(),),
)
agent.add_capabilities(Guide())
agent.set_agent_endpoint(MockLLMEndpoint([]))
agent.set_capability_selection({"guide": SkillLoading.ON_DEMAND})
runtime, background_agents = agent.build()
```

The configuration fields `name`, `description`, `system_prompt`, `mode`,
`automatic_tool_prompt`, `agent_endpoint`, and `initial_messages` are writable
attributes. Assign an `AgentMode` to `mode` and a tuple of paths or strings to
`initial_messages`. The existing `set_agent_endpoint()` and
`set_initial_messages()` methods remain available; the latter accepts any
sequence and stores a tuple. `set_attributes()` is for capability-specific
configuration and cannot overwrite these structural fields.

A capability states three settings in `super().__init__(...)`. Its `name` is
unique within an owning agent; `selectable=False`, the default, makes it fixed.
A capability that returns skills gives `loading`, either
`SkillLoading.ON_DEMAND` or `SkillLoading.AUTOMATIC`; without it they load on demand.
A skill's instructions and embedded tools always remain together.

A capability may return default tools from `build()`, alone or beside its other
values. A tool is a default tool when its definition says so, with
`@tool(default=True)` or `@factory(default=True)`; `factory(ctx, default=True)`
says it for one tool. The scheduler starts them in every cycle, in declaration
order, and the model never sees them; the tools in a chain declare their own
`chained_to`. They follow the capability's selection, not the skill's loading mode.

Inspect `agent.capabilities` without building tools: each has read-only `name`,
`selectable` and `loading`, so callers can expose metadata directly. Selection
belongs to the agent, not the shared capability: `capability_selection` is a
read-only view, and `set_capability_selection(...)` replaces it for future builds.
`None`, the initial value, includes all declared capabilities. An explicit map
includes fixed entries plus enabled optional entries; omitted optional entries
are disabled. `True` uses declared behavior, `False` disables an optional entry,
and a `SkillLoading` value changes a selectable skill's loading mode. New optional
entries stay disabled under an explicit map until selected. Existing runtimes
keep their configuration, and child definitions have their own selections.

`agent.resolve_capabilities()` returns effective choices for every declaration:
fixed entries are `True`, enabled optional skills use their loading mode, and
disabled entries are `False`. It leaves the explicit selection unchanged and
does not build capabilities. The returned map can be passed back to
`set_capability_selection()` or compared with another run's choices.

`Capability` is an abstract base class: it cannot be constructed itself, and
neither can a subclass without `build`. Every capability, including one for a
single ready-made tool, is a subclass: pass its
name and settings to `super().__init__(...)`, and implement
`build(agent, pipe)`. Override `required_attributes` when the builder needs owner
configuration. Return a tuple of runtime tools, chains, or intact skills in
construction order. A tool chain is one sequence inside that tuple. Multiple
default tools are scheduled separately in declaration order. Linking a tool
to a default raises `ValueError` on construction or queueing, even if the
chain condition would be false. A returned
tool, or sequence of tools, in which every tool is chained to another raises
`ValueError` when the agent is built and when the capability is switched on in a
running agent. Deployment
applies the capability's settings to every returned value. The owner selects all
values from one capability together. Excluded builders and their attribute
requirements are skipped. Skills' embedded tools are never filtered or validated
against the selection. `external_dependencies()` still inspects the full declared graph,
including disabled capabilities, without changing choices or invoking agents.

Migration: replace `default_capabilities=` with `capabilities=` and inspect
`capabilities` instead of the old default/additional views. Replace the old
four-field `Capability` build result with a tuple of runtime values. Replace
`Capability(label=..., value=...)` with a subclass whose `build` returns the
value in a tuple, and `label=ToolLabel("name", ...)` or
`label=SkillLabel("name", ...)` with `name="name"` and the same flags; a skill
capability states `loading`. The separate `AgentCapability` protocol is removed.
Capability constructors, including Shed's, accept keywords only.
There are no compatibility aliases, inferred names, or separate registry.

### Tool invocation events

Each agent tool invocation has a fresh `tool_call_id`. Match tool starts and
outcomes to LLM events by `event.data["tool_call_id"]` and to completed messages
by `message.tool_call_id`. A `prompt_llm` message belongs to the prompt that
produced it. The action it requests runs under a new ID. Each model call keeps
its own `call_id` across provider retries. Pass the agent's pipe to helper calls
to include them. Calls outside a tool have no invocation ID.

Successful streaming LLM events include `first_content_ms` and `last_content_ms`.
These measure the arrival of nonempty content on the successful attempt using
the same monotonic request clock as `duration_ms`. Time spent retrying counts.
Reasoning and usage chunks alone leave both readings null. A single content
chunk gives equal readings. No additional response text is stored.

Every tool start and outcome records `event.data["tool_type"]` using
`roboz.models.ToolType`. Scheduled defaults (including `prompt_llm`) are
`default`, downstream tools with chain parents are `passive`, and other
tools are `active`. This runtime metadata stays out of prompts and tool schemas.

All tool results share a typed `ToolTelemetry` contract. The observer adds
only populated fields from `result.tool_telemetry` to the success event.
The `RuntimeOnly` marker excludes telemetry from tool schemas and model
messages. It is also excluded from serialized payloads passed to chained tools.

Completed user prompts record `input_outcome` (`replied` or `timed_out`) on
the successful tool event. The fallback text alone cannot distinguish a
timeout from someone typing the same text. This field is runtime-only.

The ID stays out of message content and model schemas. Startup context and
automatic skill banners have no invocation ID. Each automatic skill and each
recovery prompt emits its own tool lifecycle.

## Parallel subagents

`control_subagents` with `operation` `start` starts one copy of the same agent
per sub-goal, each in its own background thread, all working toward one common
task. The call returns at once with the team. With `operation` `stop` the same
tool stops the members still running while the owner carries on.
`SubagentsContext` holds what every member gets and the pipe of the agent that
owns the team, usually the pipe a capability's `build(agent, pipe)` receives:

```python
from roboz.agent import SubagentsContext, control_subagents, read_shared_notes

team = SubagentsContext(name="web_searcher", tools=[search], skills=[guide], pipe=pipe)
owner_tools = (control_subagents(team), read_shared_notes(team))
```

- Members are named `web_searcher_1`, `web_searcher_2` and so on. Each runs
  autonomously on its owner's model, holds the given tools and loads the given
  skills at start. Its system prompt states the common task, its own sub-goal
  and the whole team.
- Members post findings with `share_note` and read the others' with
  `read_shared_notes`. The owner reads the same notes with its own
  `read_shared_notes`: everything shared since it last read, including each
  member's final result and a `stopped (completed|failed|cancelled)` note.
  A read with nothing new says so; it is never hidden.
- Nothing reads the notes automatically. How often the owner should read
  depends on the team, so say it in the descriptions of the team's tools.
- The team is cancelled when the owner's run stops, and starting a new team
  cancels the previous one. The result of that start begins with a line that
  names the members it cancelled and says their unread notes are discarded.
  Bind tools that make external calls to the owner's pipe, as a capability
  does, so cancelling the run also aborts calls in flight.
- A stopped member finishes the step it is in and starts no new one. It still
  posts its `stopped (cancelled)` note, and what it shared stays readable.
- Each member logs its conversation in a folder of its own name next to its
  owner's.
- A member that cannot start is reported as `did not start`, and one that fails
  as `stopped (failed)`; neither stops the others or the owner.

## Shed

`roboz.shed` provides reusable components built on the core primitives. Use an
individual guarded file tool, add a capability to a
`DeployableAgent`, or start from the orchestrator and Librarian definitions.
Applications own their deployment recipes, model endpoints, event sinks,
lifecycle, and filesystem layout.

- `roboz.shed.agents` contains the orchestrator and Librarian definitions, and
  `startup_memory(sandbox, agent_name)`. Pass its result to
  `set_initial_messages()` when you build the agent for a new conversation: the
  agent then starts with the memory, the snapshots not yet in memory, and a note
  on how to search the log of its previous conversation. The note identifies
  crashes and cancellations. If the previous conversation was cancelled, startup
  skips its pending snapshots and tells the agent to resume its work only on
  request. Clear leftover activity markers with `clear_active_markers()` when
  the host starts.
- `roboz.shed.capabilities` binds reusable behavior to agent configuration.
- `roboz.shed.tools` contains guarded file commands, patching,
  conversation compaction, snapshots, memory consolidation, and retention.
- `roboz.shed.skills` supplies reusable instructions and complete tool bundles.
- `roboz.shed.sandbox` defines filesystem scopes and tool permission policies.
- `roboz.shed.dependency_health` checks configured external resources.

Pass `additional_capabilities` to `librarian()` to run their default tools in
the supplied order before each round of snapshots, consolidation and cleanup.
Use `max_log_files` to change how many JSON conversation logs the Librarian
keeps per project. The defaults are 500 logs, 100 snapshots and 10 memory files.

External resources implement the public `ExternalDependency.check()` method:
return `None` on success or a `DependencyFailure` with `reason_code` and a readable,
credential-redacted `message`. Each resource owns its failure explanation. Use
`DependencyFailure.from_exception(error, secrets=...)` to retain linked causes
while redacting explicitly configured credentials. The result and formatting
utilities live with the contract in `roboz.dependencies`.

`EnvironmentVariable("SEARCH_API_KEY")` names a setting the host supplies in the
process environment. `read()` returns its value at the moment of the call, or
`None`; `require()` raises when it is missing. Nothing is read earlier, so a
value the host changes while the process runs applies from the next use.

`HttpServiceDependency(api_name=..., base_url=..., api_key=EnvironmentVariable(...))`
is the ready resource for an HTTP API behind a key. It holds the service's URL
and its key variable, and reports a missing key from `check()` without
contacting the service. Subclass it for the service's client, call
`api_key.require()` where a request is sent, and override `check()` when the
service has a probe that costs nothing.

This replaces the former boolean return value; callers use
`resource.check() is None` to test availability. The shared monitor consumes each
resource's result without choosing messages based on its category.

The health monitor includes the same message in its cached records and technical
logs. New or changed failures log at warning level, recovery at info, and repeated
observations at debug. Applications retain ownership of logging handlers.

Shed permission policies guard Shed tools. They are not an operating-system
sandbox.

`Skill.factory(name=..., description=..., instructions=..., build_tools=...)`
defines a context-taking skill factory. The builder's annotated context type
determines the factory's accepted context during type checking. Calling it
invokes the builder and returns a concrete `Skill` with its instructions and tools.
Each builder routes
its context to the appropriate tool factories explicitly. Capability builders
call skill factories when runtime configuration is available; agents accept the
resulting skills, not the factories. Optional `depends_on` accepts an already
constructed prerequisite skill.

Email and timesheet capabilities now live in [Robozify](https://github.com/Tachion-Oy/robozify). Replace `roboz.shed.capabilities.Email` with `robozify.skills.email.Email`, `roboz.shed.tools.email` with `robozify.skills.email.tools`, and `roboz.shed.skills.email_tools` with `robozify.skills.email.instructions`. Email contexts, models, and identifiers moved to their corresponding `robozify.skills.email` modules. Install the `skills/email/requirements.txt` dependencies when using Proton Bridge.

Robozium's deployment recipe and HUD guidance live in the
[Robozium repository](https://github.com/Tachion-Oy/robozium). Import the recipe
from `robozium.hub.deployment` and its skill from `robozium.hub.skills`.
The former `roboz.shed.deployments` and `roboz.shed.skills.robozium` modules
have been removed, along with the `robozium` export from `roboz.shed.skills`.

For Linux host execution, use `SafeScripts(socket_path=...)`. See the
[SafeScripts guide](docs/safe-scripts.md) for helper setup and execution policy.

### Sandbox migration

`roboz.shed.sandbox.Sandbox` keeps its constructor arguments, including
keyword-only `scope`. Configuration is read-only. Use `configure_scope(folder)`
to change the selected project or `for_project(folder)` to select one on an
independent copy. Failed selections leave the old scope intact.

Replace `dataclasses.replace(sandbox)` with `sandbox.copy()` and use
`sandbox.copy(root=temporary_root)` for dependency inspection. Copies preserve
the layout and scope and validate them under the new root. Construct a new
sandbox to change the layout. Instances now compare by identity. Construction,
copying and scope selection create no directories.

Read paths as resolved `Path` properties. Pass layout names to the constructor.
When a configuration file supplies a relative root, anchor it to the file's
directory before construction.

| Previous access | Replacement |
| --- | --- |
| `resolved_root` | `root` |
| `readonly_dir` | `readonly` |
| `shared_dir` | `shared` |
| `projects_dir` | `projects` |
| `project_dir()` | `project` |
| `project_logs_dir()` | `logs` |
| `project_snapshots_dir()` | `snapshots` |
| `project_memory_dir()` | `memory` |
| `artifact_dir(name)` | `artifact(name)` |

Select a scope before accessing `project`, `logs`, `snapshots`, `memory` or
calling `artifact(name)`. Relative persistence paths stay inside that project.
Absolute persistence paths explicitly select external storage. Neither case
changes the permissions granted to file tools.
For a path relative to the sandbox, use `sandbox.project.relative_to(sandbox.root)`.

### Filesystem context migration

For each run, bind the selected project's policy to the agent's event pipe.
These standalone chains can share the same context.

```python
from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import Sandbox
from roboz.shed.tools import (
    FilesystemContext,
    get_apply_patch,
    get_read_images_tool,
    get_run_file_command,
)
from roboz.shed.tools.pdf import get_pdf_tool

sandbox = Sandbox(Path.cwd(), scope="notes")
pipe = EventPipe()
ctx = FilesystemContext(permissions=sandbox.permissions(), pipe=pipe)
tools = [
    *get_run_file_command(ctx),
    *get_apply_patch(ctx),
    *get_read_images_tool(ctx),
    *get_pdf_tool(ctx),
]
```

Pass `tools` and `event_pipe=pipe` to the agent. To include instructions, use
`filesystem_skill(ctx)` and `pdf_skill(ctx)` from `roboz.shed.skills` in place
of those chains. The skills module also exports `FilesystemContext`.

- Replace `GuardContext` with `FilesystemContext` for custom guards. Omit
  `pipe` only for standalone use without interaction. Operations that require
  approval fail without it.
- Replace `ToolOptions` and `**permissions.tool_options(pipe)` with `ctx`.
  Move `allow_rules`, `deny_rules` and `ask_rules` to the `allow`, `deny` and
  `ask` tuples on `PermissionPolicy`. Configure `base`, `default_verdict`,
  and `takes_precedence` on that policy. For local access within one directory,
  use `PermissionPolicy.local(path)`.
- Configure `Sandbox(root, tool_data_dir="storage")` with a relative folder
  name. Absolute tool storage paths and paths outside the root are no longer
  supported by `Sandbox`.
- In Robozium, configure tool storage through `Sandbox` and replace manual
  guard contexts in chart publishing and its tests. Update the dependency
  pin after the RoboZ release.
- In RoboZify, migrate the email capability and its attachment guards to
  `FilesystemContext`, then update the supported RoboZ range and import
  compatibility tests.

### Guarded file CLI

![Guarded CLI workflow: resolve, check permissions, execute, and guard each subsequent command](https://raw.githubusercontent.com/Tachion-Oy/roboz/093a5377df6c111fb7e290a1078c336b9e53794d/docs/assets/guarded-cli.svg)

The file-command tool supports `cp`, `mv`, `pwd`, `cat`, `head`, `tail`, `wc`,
`sort`, `uniq`, `cut`,
`base64`, `sed`, `tee`, `touch`, `mkdir`, `grep`, `rg`, `ls`, `find`, `diff`,
`trash`, and `rm`. The `Filesystem` capability bundles these commands, the `apply_patch`
literal-replacement tool, the `read_images` reader, and their instructions into
one `filesystem` skill.
You can also construct the complete skill directly:

```python
from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.models import ActionVerdict, Operation, PermissionRule
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.skills import FilesystemContext, filesystem_skill

pipe = EventPipe()
permissions = PermissionPolicy(
    base=Path.cwd(),
    default_verdict=ActionVerdict.deny,
    allow=(
        PermissionRule(
            pattern="notes/**",
            operations={Operation.READ, Operation.CREATE, Operation.DELETE},
        ),
    ),
)
ctx = FilesystemContext(permissions=permissions, pipe=pipe)
file_skill = filesystem_skill(ctx)
```

Pass `file_skill` in the agent's `skills` for on-demand activation, setting
`file_skill.auto_load = True` first for startup activation, and pass `pipe` as its `event_pipe`. The
skill already contains all three tool chains. `Filesystem()` derives the policy and
pipe from its owning deployment and registers the complete skill automatically.
`Filesystem(loading=SkillLoading.ON_DEMAND)` offers the complete skill for
on-demand activation: loading it makes both its instructions and tool chains available.
For tool-only compositions, the command and patch builders still accept keyword
options for truncation and skill names. See the [context migration](#filesystem-context-migration).

Migration: replace `FileCommands()` and `FileEditing()` with a single
`Filesystem()`. Replace the `cli_skill` and `file_editing` instruction objects
with `filesystem_skill(ctx)` and remove separately registered file tools from
that composition. The skill action is now `filesystem`; tool actions are
`run_file_command`, `apply_patch`, and `read_images`.

`run_file_command` takes one ordered `value` array of `[value, tag]` pairs:
`CMD` for commands, `FLG` for flags, `ARG` for argument values, `PTH` for paths,
and `CTL` for control operators. The diagram's example creates a note and
counts its lines.

Use `&&` for dependent steps, `||` for a fallback, `;` for independent commands,
and `|` to pipe stdout. Pipelines bind first; `&&` and `||` run left to right.
Each reached command gets its own permission checks. Pipes are buffered, and
earlier file changes are not rolled back if a later command fails.

Short flags that take no value may share one `FLG` token, as in `grep -nE`
or `sort -nr`. Keep `sed -i` separate. Options taking values use the next
`ARG` or `PTH` token. `--` ends options. Source paths accept `*` within a path
component and one recursive `**/` component; unmatched patterns fail. `?` and
bracket patterns are unsupported, and destinations must be literal paths.
Relative paths are resolved from `base`. A rule for `directory/**` covers the
directory and its descendants.

| Commands | Options | Permission checks |
| --- | --- | --- |
| `pwd`, `ls`, `find` | `pwd -P`; `ls -l/-a/-h/-R`; `find -name/-type/-maxdepth/-print`, `-newermt` with `YYYY-MM-DD`, `YYYY-MM-DD HH:MM` or ISO UTC | READ on the base or selected roots |
| `cat`, `head`, `tail`, `wc`, `base64`, `diff` | `cat -n/-b`; `head/tail -n/-c` (tail also accepts `+N`); `wc -l/-w/-c`; `base64 -w/-d`; `diff -u/-q` | READ on selected files |
| `sort`, `uniq`, `cut` | `sort -n/-h/-r/-u`, `uniq -c/-d/-u`, `cut -c/-b/-f` with optional `-d` for fields | Stdin only, no filesystem operands |
| `sed` | `-n/-E/-i`; always run with `--sandbox` | READ on inputs; `-i` also needs CREATE and DELETE on them |
| `grep`, `rg` | `-n/-i/-F/-m`; `grep -r/-R`; `rg --hidden/--no-ignore/-g/-M/--max-columns-preview` | READ on selected files or entire search trees, including glob exclusions |
| `cp`, `mv` | `-t/-T/-v/-f`; `cp -r/-R` | READ on copied sources, CREATE on destinations, DELETE on moved sources or overwritten entries |
| `tee`, `touch`, `mkdir` | `tee -a`; `touch -c/-d/-r`; `mkdir -p/-v` | CREATE on targets; existing file updates also need READ and DELETE |
| `trash`, `rm` | `trash` takes paths only, `rm` accepts `-r/-f` | DELETE on targets and recursive descendants |

The filesystem skill's [command instructions](src/roboz/shed/skills/filesystem/cli.py)
contain the full option allowlist and describe command-specific operand ordering
and restrictions. Its [patch instructions](src/roboz/shed/skills/filesystem/patch.py)
cover literal replacements and choosing between patches and full-file rewrites.

Use `trash` for routine cleanup. Replace the former `gio trash` tokens with
one command token, as in `[["trash", "CMD"], ["notes/old*.txt", "PTH"]]`.
Directories include their contents.

The filesystem skill uses `sandbox.tool_data_dir`, which defaults to `tool-data`
under the sandbox root. Like `shared`, `readonly` and `projects`, it takes a
relative folder name. Use `Sandbox(root, tool_data_dir="storage")` to change it.
The four areas must be separate. Copies resolve all four under the new root.

Standalone callers can pass a resolved `tool_data_dir` inside the policy base
to `PermissionPolicy` or `PermissionPolicy.local()`.

File commands and patches cannot write inside tool storage or delete it through
a parent directory. Read rules still apply. Without storage, standalone tools
still work except for `trash`.

Each invocation moves the selected entries into
`tool_data_dir/trash/<UTC timestamp>-<id>/` with their original paths relative
to the tool base. Recover them with a file manager. They remain until you
remove them manually. The tool rejects symlink parents and cross-filesystem
moves. If a move fails, report it and leave the remaining files untouched.

Use `rm` only for an explicit request to delete permanently. After all policy
checks pass, each reached `rm` asks once for all expanded targets and recursive
contents, even with `-f`. Only `y` or `yes` (case-insensitive) permits execution.
Missing interaction or cancellation denies the command.

### User-approved shell commands

`ShellCommands()` adds `run_shell_command`, which takes one Bash command line as
a string and runs it with `bash -c` in the sandbox root. Pipes, redirects,
`&&`, `||`, and `;` work as in a terminal.

Before every run the tool itself, not the model, shows the user the exact
command in a fenced block and asks yes or no. Only `y` or `yes` runs it. Any
other reply, no reply, or a run without user interaction denies the command,
and the agent receives the user's reply. No setting or rule skips the prompt.

```python
from roboz.shed.capabilities import ShellCommands

agent.add_capabilities(ShellCommands(timeout_s=600, env_allowlist=("HOME",)))
```

Commands run through the Bash runner that trusted scripts also use, on POSIX
systems.
They get the application's privileges and `PATH`, `LANG=C.UTF-8`, and otherwise
only the variables named in `env_allowlist`, so credentials in the application's
environment stay out of reach of `env`. Output is emitted as script output
events while the command runs and returned with the exit status when it
finishes. The command runs in its own session: at `timeout_s` (300 seconds by
default), at `max_output_bytes` (65,536 by default), on cancellation, and when
the command line ends, every process it started is ended, so nothing keeps
running in the background. Commands receive no interactive input.

For a tool-only composition, pass
`get_run_shell_command(base=..., pipe=..., policy=ExecutionPolicy(...))` to an
agent; both names come from `roboz.shed.tools`. User approval is the only
protection; this is not an operating-system sandbox.

### Stopping

`roboz.shed.capabilities.Stop()` adds the `stop` tool, with which the model
ends the run and returns its final answer. The orchestrator includes it.

### Waiting for background work

`Sleep()` adds `sleep`, which waits and returns so the model can check on
background work again, such as parallel subagents. The model may pass
`seconds`; otherwise the capability's `seconds` (20 by default) applies. The
wait prints nothing. The user's interrupt and the run's cancellation end the wait
within a second, and an interrupt is handled like any other: the agent asks the
user how to continue.

```python
from roboz.shed.capabilities import Sleep

agent.add_capabilities(Sleep(seconds=20))
```

The Librarian's `MaintenanceCadence` binds the same tool with its own default
and also ends the wait as soon as a watched conversation stops running.

### Image reading

The filesystem skill includes `read_images` for visual inspection of local PNG,
JPEG, WebP, and GIF files. Use an image-capable endpoint configured with
`accepts_images=True`, and request multiple files together:

```json
{"action": "read_images", "rationale": "Compare the charts", "paths": ["before.png", "after.png"], "detail": "high"}
```

The nonempty `paths` list accepts relative or absolute file paths without globs
or symlinks. Each file receives an independent READ permission check and any
required approval before its contents are opened. Denied, missing, unsupported,
or unreadable files are reported while the batch continues. One final report
maps successful paths to numbered image attachments, preserving request order
and duplicate entries. The batch needs no intervening model calls.

Optional `detail` applies to every image: `auto`, `low`, or `high`; omitting it
uses the model default. File signatures identify the format. Original bytes are
attached without decoding, resizing, conversion, or pixel validation; provider
format and size limits still apply.

Read Images checks the owning agent's current endpoint before reading files and
again after permission prompts and before attaching the batch. If that endpoint
cannot read images, the tool returns an explanation and the conversation can
continue with text. Standalone tools outside an agent have no owning endpoint
to check; their file permission checks still apply.

Before each model request, RoboZ resolves its destination and builds a separate
outgoing history. Text-only models receive the message text, image filenames,
and a short explanation of omitted images. Displayed names are abbreviated to
256 characters and each generated explanation is capped at 2,048 characters,
including escaped names and a count of any remaining images. This bounds the
added text without changing the conversation's existing truncation rules.
Original messages and source files
are unchanged, so switching back to a vision model restores retained attachments
within the live conversation. Normal history truncation still applies. This
does not restore image bytes from logs, which intentionally store names only.
The agent emits an informational `images_omitted` event when omission begins or
the affected model changes, rather than on every request. Summary and other
helper calls do not reset or overwrite the main conversation's notice state.
Custom main-conversation callers can opt into the same tracking with
`call_llm_api(..., pipe=pipe, notify_image_omission=True)`; helper calls leave this
option at its default `False` while retaining capability filtering.

For a standalone tool composition:

```python
from pathlib import Path

from roboz.runtime import EventPipe
from roboz.shed.sandbox import PermissionPolicy
from roboz.shed.tools import FilesystemContext, get_read_images_tool

pipe = EventPipe()
permissions = PermissionPolicy.local(Path.cwd())
ctx = FilesystemContext(permissions=permissions, pipe=pipe)
image_tools = get_read_images_tool(ctx)
```

Pass `image_tools` in the agent's `tools` and `pipe` as its `event_pipe`. Only
`read_images` is exposed to the model; guarding, execution, and continuation are
automatic chained steps.

### PDF reading

`orchestrator()` includes `Pdf()`. Add `Pdf()` from `roboz.shed.capabilities`
to any other deployment with a configured `sandbox`. It loads the guarded
`process_pdf` reader:

```json
{"action": "process_pdf", "rationale": "Read the report", "path": "report.pdf", "start_page": 1, "end_page": 3}
```

Text extraction uses pypdf, includes page numbers, and limits the combined text output.
Use smaller page ranges when output is truncated. No OCR is performed; an
existing OCR text layer can be read. Encrypted PDFs require a decrypted copy.

Text is always returned. `images` chooses what else is attached, with an
optional `detail` of `auto`, `low`, or `high`:

- `"none"` (default) attaches nothing.
- `"embedded"` attaches the pictures stored inside the PDF, such as photos and
  scanned pages, at their own resolution but without the surrounding page.
  JPEG images keep their original bytes; other formats are re-encoded as PNG.
  Images under 64 pixels on both sides and repeated images are skipped. Charts,
  diagrams, and tables drawn as vector graphics are not stored pictures and
  are not attached.
- `"pages"` renders each selected page as one PNG with PDFium (through
  pypdfium2), exactly as it looks: text, layout, vector charts, tables, and
  pictures together. Pages render at up to double size and fit within 1600
  pixels on the longest side. Use it when appearance matters more than the
  extracted text, or when the text is garbled or incomplete.

```json
{"action": "process_pdf", "rationale": "Read the chart", "path": "report.pdf", "start_page": 4, "end_page": 4, "images": "pages"}
```

Both image modes attach at most 20 images per request. A model that cannot read
images receives the text with a notice instead.

`Pdf(loading=SkillLoading.ON_DEMAND)` offers the skill on demand. Direct compositions
can use `pdf_skill(ctx)` from `roboz.shed.skills` or `get_pdf_tool(ctx)` from
`roboz.shed.tools.pdf`. Both accept the [same filesystem context](#filesystem-context-migration)
as the file and image tools.

### Conversation logs

Each run records its launch type (`root`, `nested`, `background` or `subagent`)
and family under `metadata.custom.agent_type` and `metadata.custom.agent_family`.
Parallel workers share the team name as their family. Other agents use their
own name. Hosts can pass string labels through the `PersistenceSink` constructor’s
`custom_metadata` argument.
Parallel workers inherit these labels. Keep secrets out of persisted metadata.

`PersistenceSink` writes v6 JSON. Message rows carry a nullable `tool_call_id`.
Runtime observations store invocation metadata in `data`, alongside any LLM
`call_id`. Use `roboz.shed.tools.memory_files.load_conversation_run(path)` to
read v6 logs for startup memory and Librarian snapshots. The reader returns
`None` for invalid files and unsupported or missing schema versions. Reading
preserves the original file.

### Context maintenance

`Compactification()` compacts the conversation automatically once context usage
reaches `threshold_percent` (80% by default). `ContextMaintenance()` adds the
`context_maintenance` skill so the model can act on request. Its
`maintain_context` tool reports tokens used out of the context window, the
threshold, and the headroom before it. With `compact` it compacts at once:

```json
{"action": "maintain_context", "rationale": "The user asked to compact", "compact": true}
```

Give both capabilities the same `threshold_percent` so the reported headroom
matches the automatic compactor. The skill loads automatically;
`ContextMaintenance(loading=SkillLoading.ON_DEMAND)` offers it on demand.

## Endpoints and model catalogues

`roboz.endpoints` builds concrete `LLMEndpoint` and `TranscriptionEndpoint`
objects, provides ready-made endpoint examples, and can generate a typed
catalogue for an application. Both forms expose provider and model names
to Pylance and other Python type checkers.

Only OpenAI-compatible API protocols are currently supported. Catalogue data
contains provider URLs, credential environment-variable names, and model
routes. It never contains credential values.

The OpenAI SDK is installed with RoboZ, but client construction and credential
lookup remain deferred until an endpoint is materialized or used. Importing and
inspecting the bundled catalogue needs no credentials.

### Standalone completions and agent actions

`get_completion` returns the provider's text by default. Supply an output
model to validate a JSON object and receive its dictionary with available
telemetry. Describe the desired format in the prompt.

```python
from roboz.llm import MockLLMEndpoint, get_completion
from roboz.models import Message, Role, Str

endpoint = MockLLMEndpoint(["ready", {"value": "ready"}])
text = get_completion(endpoint=endpoint, messages=[Message(role=Role.USER, content="Status?")])
result = get_completion(
    endpoint=endpoint, LlmOutputModel=Str,
    messages=[Message(role=Role.USER, content='Return JSON like {"value":"ready"}')],
)
assert text == result["value"] == "ready"
```

Remove `active_tools` from standalone calls. Use `agent.invoke()` for an agent
run. To check a reply you already have, use `agent.accepts_action(reply)`.
It checks the rationale, action name and input schema without running a tool
or asking the model for repairs. Prompting an agent with no active tools
raises `ValueError` before the request.

### Use the bundled examples

The installed catalogue includes example routes for OpenRouter, Cerebras, and
Groq:

```python
from roboz.endpoints.inventory import openrouter

endpoint = openrouter.z_ai__glm_5_3
print(endpoint.model_name)
print(endpoint.max_context_tokens)
```

The bundled declarations are shipped with RoboZ, so an editor can complete
provider and model attributes without loading credentials or constructing SDK
clients.

### Temperature

Requests send the endpoint's `temperature` by default. Some reasoning models
reject it, and an OpenRouter route that sets `require_parameters` then finds no
provider at all. Set `accepts_temperature=False` on such an endpoint or its
`ChatModelSpec` to omit the field from every request. Project catalogue JSON
accepts the same optional boolean, which defaults to `true`.

### Prices

`ChatModelSpec` takes `input_price_per_million_tokens` and
`output_price_per_million_tokens` in USD. Set both or neither; the catalogue
copies them to the endpoint's `prices`, which is `None` for an unpriced model.
Project catalogue JSON accepts the same optional numbers, which default to
`null`.

### JSON mode

Set `output_format="json"` on an endpoint or its `ChatModelSpec` to request
JSON mode, in which the provider returns a JSON object. Not every model or
provider supports it, so the default is `"text"`. Project catalogue JSON
accepts the same optional string. Agent and summary calls use the endpoint as
configured. Some providers refuse a JSON-mode request whose messages never
mention JSON; agent and summary prompts do.

### Image inputs

Set `accepts_images=True` on an image-capable endpoint or its `ChatModelSpec`.
The default is `False`; existing catalogue routes are not inferred to support
images. Project catalogue JSON accepts the same optional boolean.

```python
from roboz.endpoints.adapters.openai_compatible import chat_endpoint
from roboz.llm import call_llm_api
from roboz.models import Image, Message, Role, StrImage

endpoint = chat_endpoint(
    model="your-vision-model",
    max_context_tokens=128_000,
    accepts_images=True,
)
image = Image(url="https://example.com/chart.png", detail="high")
reply, usage = call_llm_api(
    endpoint,
    [Message(role=Role.USER, content="Describe this chart.", images=[image])],
)

# Tool results carry attachments through normal message finalization too.
result = StrImage(value="Chart generated.", images=[image])
```

Tool payloads carry images only when their type declares them. `StrImage` extends
`Str` with a required `images: list[Image]` field; an empty list is allowed.
Custom result types can declare that field themselves. The selected input model
defines the arguments the model can supply. Declare an image argument explicitly
to expose it:

```python
from pydantic import Field

from roboz import tool
from roboz.models import Empty, Image, Message, StrImage


class InspectImageInput(Empty):
    images: list[Image] = Field(...)


@tool
def inspect_image(input: InspectImageInput, messages: list[Message]) -> StrImage:
    """Present the supplied images for visual inspection."""
    return StrImage(value="Inspect these images.", images=input.images)
```

Image arguments can also use another name, such as `photo: Image`, or appear in
nested input models. Structured-output models use the same explicit declaration.
Plain `Empty`, `Int`, and `Str` have no image field. A chained tool accepting `Str`
receives the text from a `StrImage` result; a tool accepting `StrImage` receives
the text and images. Images already recorded on a conversation message remain
available to image-capable LLMs regardless of the next tool's input type.

Model-generated tool calls retain their supplied arguments in the assistant
message's JSON text, including explicitly supplied image arguments. Unset defaults
are omitted, and the message's attachment list keeps its empty default. Tool
results carry images as message attachments without duplicating them in the
result's JSON text. Persisted messages retain the content and store attachment
names in `image_names`, without saving the image payloads.

Runtime metadata (`truncation`, `message_kind`, `endpoint`, `model`, `token_input`,
and `token_output`) is omitted directly by `model_json_schema()` on value and
message models. It remains available on instances and in ordinary `model_dump()`
and `model_dump_json()` output. Finalization keeps that metadata on `Message`,
outside its JSON content, and outgoing provider records omit it.

`UserIO.request_input()` and `interact_with_user()` return `Str | StrImage | None`.
Ordinary and initial prompt tools preserve the returned result, including its
images. Host adapters supply typed replies:

```python
from roboz.models import Str, StrImage

text_reply = Str(value="Describe the chart.")
image_reply = StrImage(value="See the uploaded chart.", images=[image])
image_only_reply = StrImage(value="", images=[image])
```

The CLI wraps input in `Str`; a timeout returns `None`. Notifications also return
`None`. Permission approvals use only `reply.value`; images are ignored and are
not carried into the permission result. Files and their lifetime belong to the
host; filenames and file links can be included in the reply's `value`.

Migration: replace `Str(value=..., images=...)` with `StrImage(value=..., images=...)`.
Custom image input and result models must declare their image fields explicitly.
Update host adapters from returning strings to returning `Str(value=...)`, and
read text from `reply.value` when consuming a non-None reply. There is no legacy
string-returning adapter path. `Image` and `Message.images` remain unchanged.

Use HTTP(S) URLs, base64 image data URLs, or
`Image.from_bytes(data, media_type="image/png")`. Byte inputs support PNG, JPEG,
WebP, and GIF. Supply `name="chart.png"` to identify an upload in logs; local image
reads supply the filename automatically. Unnamed images use the URL filename or
a numbered fallback such as `image-1`. RoboZ checks the source and encoding
without fetching URLs or decoding pixels; provider format, size, and detail
limits still apply. Image
inputs require a user role after message mapping and scrubbing. Text-only
requests retain their existing shape, and streaming uses the same image input
format as non-streaming calls.

Custom `messages_scrubber` callbacks receive typed messages and return records
with `role`, `content`, and optional `images`. The built-in scrubber retains each
message's `images` list, including empty lists. Keep `images` when filtering or
reordering records; remove the field to redact attachments. The caller constructs
API content parts from those returned records only.

New conversation logs retain image names only and cannot restore attachments;
existing logs remain readable and are not rewritten. A logged message longer
than 1,000,000 characters is cut at that length, followed by a line stating how
much was kept; the live conversation keeps the whole message. In live conversations,
LIGHT truncation leaves image data intact; STUB removes attachments and REMOVE
drops the whole message. Context token estimates count text only. Compaction and
memory snapshots of older logs use image URLs or numbered embedded-image markers
as text, without sending images to summary models. Snapshot source metadata
identifies the conversation and message sequence. Snapshots of new logs render
the saved image names as text references.
Memory consolidation handles those references as ordinary text; summaries can
discard them under their usual relevance rules.

### Create a project catalogue

Run these commands from the application project root:

```bash
uv run roboz inventory init
# Edit the generated models.json.
uv run roboz inventory generate
```

For a src-layout project named `my-app`, this creates:

```text
src/my_app/model_catalogue/
├── __init__.py
├── models.json       # edit this
└── providers.py      # generated; do not edit
```

The default location follows the package layout: `src/my_app/` or `my_app/`.
If neither package exists, the CLI uses `model_catalogue/` in the project root.
Use `--path` if automatic detection chooses the wrong location.

Add providers and models to `models.json`, then run `generate` again. The
generated module contains explicit type declarations for every provider and
model, giving Pylance the same autocomplete and concrete endpoint types as the
bundled catalogue.

For example, a provider entry can contain:

```json
"my_service": {
  "base_url": "https://models.example.com/v1",
  "api_key_env": "MY_SERVICE_API_KEY",
  "models": {
    "my_chat_model": {
      "model_id": "my-chat-model",
      "endpoint_type": "llm",
      "max_context_tokens": 128000
    }
  }
}
```

Import the generated endpoint through the application package:

```python
from my_app.model_catalogue.providers import my_service

endpoint = my_service.my_chat_model
```

Provider and model keys become Python attributes and must be valid public
Python identifiers. Chat models are typed as `LLMEndpoint`; transcription
models are typed as `TranscriptionEndpoint`. Regenerate after every JSON change
so runtime behavior and editor completion stay in sync. Chat models require
`max_context_tokens`; transcription models do not accept it.

Use `--path` to choose another JSON location. `generate` creates `providers.py`
beside that file unless `--output` selects another module:

```bash
uv run roboz inventory init --path src/my_app/endpoints/models.json
uv run roboz inventory generate --path src/my_app/endpoints/models.json
```

Create the parent Python package first, then reuse the same paths when
regenerating. `generate` replaces only a module carrying its generated-file
marker. Restart a running application after generation to import the new
snapshot.

### Restore the bundled examples

To discard project customizations and start again from the examples in the
installed RoboZ version:

1. Delete the catalogue's `models.json`.
2. Run `inventory init` to recreate it.
3. Run `inventory generate` to refresh the generated Python module.

`init` never overwrites JSON. `generate` replaces an existing Python file only
when it carries the RoboZ generated-file marker.

Run `roboz inventory <command> --help` for command options.

## API key encryption

Tools and providers read ordinary names such as `OPENROUTER_API_KEY` and
`PROTON_BRIDGE_PASSWORD`. Encryption adds `_ENCRYPTED` to stored names;
unlocking restores the original name. Choose secrets explicitly, regardless
of their name. `_ENCRYPTED` is reserved for storage.

```bash
uv run roboz env encrypt --secret OPENROUTER_API_KEY --secret PROTON_BRIDGE_PASSWORD
# --path another.env selects another plaintext source.
```

The command prompts for a password twice (or consumes `ROBOZ_ENV_PASSWORD`).
It atomically writes `.env.encrypt` beside the untouched source with owner-only
permissions. Selected values use `roboz:v1:` ciphertext; ordinary settings stay
plaintext. Remove the source yourself if you want only encrypted storage.

```python
from getpass import getpass
from roboz.endpoints import load_secrets

load_secrets(password=getpass("Secret password: "))
```

The default loader reads `.env.encrypt`, with a manually maintained `.env`
overriding it. Existing process values win, including explicit empty values.
An explicit `path=` selects a file without the default `.env` overlay. Values
are validated before any environment mutation. Endpoint credentials remain
lazy; explicit adapter keys take precedence.

UIs can use `encrypt_env_values(values, secret_names=..., password=...)`,
`decrypt_env_values(values, password=...)`, and `serialize_env(values)` directly
in memory, with no plaintext files or process-environment side effects.
`encrypt_env(path, secret_names=..., password=...)` is the file wrapper.
Public constants are `ENCRYPTED_SUFFIX` (`"_ENCRYPTED"`),
`ENCRYPTED_NAMESPACE` (`"roboz:"`), and `DEFAULT_ENCRYPTED_ENV_PATH`
(`Path(".env.encrypt")`), exported by `roboz.endpoints` and its `env` module.

### Migration from 0.10

Replace provider and tool names ending in `_SECRET` with their base names in
configuration, custom catalogues, and `.env.example` files. Replace the removed
`SECRET_SUFFIX` import with `ENCRYPTED_SUFFIX` when inspecting stored entries.
Recreate encrypted files using explicitly selected base names; old `_SECRET`
ciphertext is rejected rather than silently treated as a credential. Recover
old secrets using the previous release before upgrading if you need them.


## Module map

| Module | Provides |
| --- | --- |
| `roboz` | Agent, tool, factory, and skill authoring facade. |
| `roboz.cli` | Central command parser and handlers for the `roboz` executable. |
| `roboz.agent` | Agent implementations, nested, background, and parallel subagents. |
| `roboz.deployment` | Reusable agent definitions and capabilities. |
| `roboz.llm` | Endpoint contracts, selection, calls, and request policies. |
| `roboz.models` | Typed messages and tool input/output models. |
| `roboz.runtime` | Events, pipes, sinks, persistence, and observability. |
| `roboz.shed` | Reusable capabilities, guarded tools, agents, and skills. |
| `roboz.endpoints` | OpenAI-compatible adapters and typed model catalogues. |

## Robozium

[Robozium](https://github.com/Tachion-Oy/robozium), a multi-agent app built on
RoboZ, is now published as open source. See the
[Robozium README](https://github.com/Tachion-Oy/robozium#readme) for more
information and instructions for running it locally.

<p align="center">
  <img src="https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/robozium-project-chat.png" alt="Robozium project chat" width="49%" align="top">
  <img src="https://raw.githubusercontent.com/Tachion-Oy/roboz/main/docs/assets/robozium-runs-overview.png" alt="Robozium runs overview" width="49.43%" align="top">
</p>

## Development

```bash
uv sync --locked --dev
uv run pytest
uv run ruff check
uv run pyright
bash scripts/run_type_tests.sh
```

See [CONTRIBUTING.md](https://github.com/Tachion-Oy/roboz/blob/main/CONTRIBUTING.md) for development and testing guidance. The
[verification workflow](https://github.com/Tachion-Oy/roboz/blob/main/.github/workflows/verify.yml) defines the complete CI
gate.
Roboz is typed and ships a PEP 561 `py.typed` marker.

## License

Roboz is licensed under the [Apache License 2.0](https://github.com/Tachion-Oy/roboz/blob/main/LICENSE). Copyright © 2026 Tachion Oy.
