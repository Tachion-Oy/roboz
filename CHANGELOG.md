# Changelog

## Unreleased

## 0.37.3 - 2026-12-30

- Pass `FilesystemContext` to `get_read_images_tool`, `get_pdf_tool` and
  `pdf_skill`. Replace `ToolOptions` and `PermissionPolicy.tool_options()`
  using the [migration guide](README.md#filesystem-context-migration).

- Pass a shared `FilesystemContext` to `get_run_file_command(ctx)` and
  `get_apply_patch(ctx)`. These builders no longer accept separate permission,
  base, storage or event pipe arguments.

- Replace `GuardContext` with `FilesystemContext(permissions=policy, pipe=pipe)`.
  Configure `Sandbox` with a relative folder name such as `tool_data_dir="storage"`.
  Tool storage stays inside the root and is protected from guarded writes and deletions.

- Replace `["gio", "CMD"], ["trash", "ARG"]` with `["trash", "CMD"]` followed
  by one or more paths. The filesystem skill now uses recoverable cleanup by
  default and tells agents to stop if it fails.

- Added `trash` for recoverable cleanup under `Sandbox.tool_data_dir`, which
  defaults to `tool-data` under the sandbox root. File commands and patches
  cannot write to the recovery directory.

- Each guarded `rm` now requires fresh user approval for the expanded targets,
  including recursive contents. Without interaction, permanent deletion fails.

## 0.37.2 - 2026-12-30

- Successful streaming chat events record `first_content_ms` and
  `last_content_ms` from the start of the request, including retries.

- Update locked versions of OpenAI, pypdf, pypdfium2, Pygments and Ruff.

## 0.37.1 - 2026-12-25

- `librarian()` accepts `additional_capabilities` before built-in maintenance
  and `max_log_files` to configure JSON log retention.

## 0.37.0 - 2026-12-24

- Startup memory and Librarian snapshots now skip v5 conversation logs.

- Breaking: `get_completion` no longer accepts `active_tools`. Use the agent
  for action selection and `get_completion` for text or model-validated JSON.

- Check a model reply against the agent's current tool schemas with
  `agent.accepts_action(reply)`. Prompting with no actions now fails before a model call.
- Breaking: select a project and use `project`, `logs`, `snapshots`, `memory` and
  `artifact(name)` for resolved Sandbox paths, including external storage.

- Breaking: Sandbox uses identity equality and read-only configuration. Use
  `copy(root=path)` to change roots and `root`, `readonly`, `shared` and `projects`
  for resolved paths.

- Breaking: default tools cannot have chained followers. Use consecutive defaults
  for scheduled work or start a chain with an ordinary tool.

## 0.36.0 - 2026-12-22

- Record `ToolType` on tool starts and outcomes so hosts can distinguish
  active, passive and default invocations in v6 conversation logs.
- Mark `prompt_llm` as a default tool and reject any tool scheduled as a
  default with `default=False`.

## 0.35.0 - 2026-12-21

- Record agent type and family on conversation logs. Hosts can supply their own
  labels via the persistence sink when starting a run.
- Record whether a user answered a prompt or the runtime supplied a timeout
  fallback. Tool telemetry stays out of agent context.

## 0.34.1 - 2026-12-21

- When the previous conversation was cancelled, `startup_memory` skips its
  pending snapshots and tells the agent to resume that work only on request.

## 0.34.0 - 2026-12-21

- Write conversation logs in v6 with nullable tool invocation IDs. Startup
  memory and Librarian snapshots still read v5 logs without rewriting them.

- Correlate tool invocations with their messages and model calls, including
  automatic skills and recovery prompts, using a runtime-only `tool_call_id`.

## 0.33.2 - 2026-12-21

- Keep Unicode readable in truncated JSON. Invalid control characters in
  `prompt_user` text trigger the existing bounded response repair before delivery.

- Hidden operations no longer age errors and other messages out of model
  context or conversation snapshots.

## 0.33.1 - 2026-12-19

- Clarify how to combine short flags in the guarded file CLI. The new
  example uses one tag per token and keeps option values separate.

## 0.33.0 - 2026-12-19

- Guarded `find -newermt` selects files modified after a calendar date,
  local date and time or ISO UTC timestamp.

- Combine short flags that take no value across guarded commands, as in
  `grep -nE` and `sort -nr`. Keep `sed -i` separate.

- Start `tail` at line or byte `+N`. Ripgrep also accepts a literal glob and column
  limits with optional previews. Globs preserve full-tree permission checks.

- Use `cut` on piped input to select bytes, characters or fields. A single-byte
  delimiter is optional for fields.

- Guarded pipelines support stdin-only `sort` and `uniq` for ordering,
  deduplicating and counting lines. Sorting fails if it needs temporary files.

- Each guarded file-command pipe now carries up to 100,000,000 bytes.
  The limit on output returned to the agent remains 100,000 characters.

- Update pypdf, OpenAI, urllib3, PyYAML and Ruff. Handle missing
  PDF image data with pypdf 7.4.0.

## 0.32.0 - 2026-12-17

- Breaking: a tool chain must come with the tool that starts it.
  `agent.tool_queue.put` raises `ValueError` for a tool, or a sequence of
  tools, in which every tool is chained to another. `DeployableAgent.build()`
  and `queue_capability_selection` raise it, naming the capability, for such a
  value returned by a capability's `build`. Return or queue the whole chain as
  one sequence.
- `ShellCommands` returns its chain as one sequence. Switching it off and on
  again during a run no longer ends the run.
- `run_file_command` no longer counts stdout piped to the next command towards
  the 100,000-character output limit, which now covers only what is returned
  to the agent. One pipe carries at most 10,000,000 bytes. A large file can be
  written without reading it back: `head -n 400 big | tee -a part | wc -c`.
- Stored messages of the guarded tools' internal steps no longer repeat the
  tool input. A resolve or guard step keeps its checked items and verdicts,
  and a file-command step keeps that one command's output in a new `output`
  field. The call's token list, the output so far and piped bytes stay in
  memory between the steps. A denial shown to the model no longer repeats its
  call. Embedding 32 images with 450 commands stored 35 MB of messages before
  and 1.5 MB now.
- `run_file_command` gains `base64`, with `-w`/`--wrap` and `-d`/`--decode`
  only. It reads one permitted file or piped input and prints to stdout, so a
  file can be embedded as a data URI without a shell:
  `base64 -w 0 logo.png | tee -a page.html | wc -c`.
- `run_file_command` gains `sed`, with one script argument and `-n`, `-E` and
  `-i` only. It always runs with GNU sed's `--sandbox`, so a script cannot run
  a program or read or write any file but its inputs. `-i` rewrites the input
  files and requires CREATE and DELETE on them as well as READ.

## 0.31.3 - 2026-12-17

- Every startup-context message is now the result of a `startup_context` tool
  call: its `caller` is `startup_context`, and an entry of `initial_messages`
  given as text is stored as `{"value": "<text>"}` like one read from a file,
  no longer as the bare text. The tool is not among the agent's tools.

## 0.31.2 - 2026-12-16

- A conversation snapshot or memory file that lacks one of its six sections is
  no longer saved: the answer goes back to the model with a correction. A
  snapshot now carries every section, with `- None.` under an empty one.
- `summarize_conversation_segment` takes `sections`, a `StrEnum` of headings
  the answer must carry, each on its own line. An answer that lacks one goes
  back to the model with a correction; `LLMOutputFormatError` is raised when
  three attempts lack one.
- `startup_memory` returns its note on searching the previous conversation's log
  after every conversation, no longer only after a crash. The note also says
  that the end of a log holds no messages and how to reach an older log.

## 0.31.1 - 2026-12-13

- `control_subagents` refuses a start with a blank sub-goal, so the model
  corrects the call instead of starting a subagent that has nothing to do.
- Subagents are told to read the shared notes while they work and before they
  finish, no longer before they start, when there are none yet.
- Memory no longer treats an ended conversation as finished work, states no
  status the evidence lacks, and leaves out how to operate the agent's tools.
- `startup_memory(sandbox, agent_name)` in `roboz.shed.agents` returns the initial
  messages that bring a new conversation up to date: the memory, the snapshots not
  yet in memory, and a note when the previous conversation crashed. Pass it to
  `set_initial_messages()` in place of the memory folder.

## 0.31.0 - 2026-12-13

- **Breaking:** a skill says itself whether it loads when the agent starts:
  `Skill(..., auto_load=True)`, or set `skill.auto_load`; a copy keeps it.
  `Agent(auto_loaded_skills=...)` is removed: pass every skill in `skills`.
  `SubagentsContext` members load a skill at start only when it says so, and
  one put in `tool_queue` loads at the agent's next start.
- `DeployableAgent` sets `auto_load` on the skills `build()` returns, from the
  capability's `loading` and the selection, which work as before.
- **Breaking:** `Capability.kind` is removed, since `build()` may mix tools and
  skills. Read `capability.loading` instead; it is `None` unless stated.
- **Breaking:** a tool says itself that it is a default tool. Declare it with
  `@tool(default=True)` or `@factory(default=True)`; `factory(ctx, default=...)`
  overrides it for one tool, and a copy keeps it. `Agent(default_tools=...)` and
  `DefaultTool` are removed: pass default tools in `tools` and put them in
  `tool_queue` as they are.
- **Breaking:** `Capability` no longer has a `default` setting or property.
  `build()` returns default tools like any other tool. A tool beside a skill is
  a default tool only when it says so.
- `build()` may mix tools, chains and skills. Its values are no longer checked
  against the capability's `kind`.
- A chain whose first tool is a default tool can be switched on and off while
  the agent runs.
- `run_background_agent`, `prompt_user_at_start` and Shed's
  `snapshot_conversations`, `consolidate_memory`, `purge_files`,
  `stop_when_watched_agents_inactive` and `compactify_messages_when_needed`
  build default tools.

## 0.30.1 - 2026-12-12

- `DeployableAgent.queue_capability_selection` switches a tool capability
  declared `default=True` on a running agent: its tool is queued as a default
  tool, as `build()` treats it. 0.30.0 refused every such capability. Only one
  whose default tool has other tools chained to it is still refused.

## 0.30.0 - 2026-12-12

- A `tool_queue` entry may be a default tool: `put((DefaultTool(tool), available))`,
  with `DefaultTool` from `roboz.agent`. It runs in every cycle from the next
  one on, before the model's turn, and the model is not offered it. Queued as
  unavailable, a default tool is skipped; that also switches off one the agent
  was built with.
- `DeployableAgent.queue_capability_selection` queues a tool that a skill
  capability returns beside its skill as a default tool, as `build()` treats
  it. 0.29 queued it as an ordinary tool the model had to call, and switching
  the capability off left a default tool from the build running.

## 0.29.1 - 2026-12-12

- `DeployableAgent.build()` binds `inspect_self` to every agent it builds.
  0.29.0 bound it only when the definition had a selectable capability, but
  any agent's tools can change through its tool queue.

## 0.29.0 - 2026-12-12

- `Agent.tool_queue` no longer fails a run when the same tool is queued as
  available more than once before the agent's next step. A tool added earlier
  in the step counts as registered for the rest of it.
- A `tool_queue` entry may be a tool chain: `put((chain, available))`, where
  `chain` is the sequence a chain builder returns. The agent knows a chain by
  the name of its root. A chain it does not have is added whole; a copy of
  one it has only switches the root on or off.
- `DeployableAgent.queue_capability_selection(agent, selection)` changes the
  capabilities of an agent the definition built while it runs. It replaces
  the selection, builds every capability that changed between off and on, and
  puts what they return into `agent.tool_queue` as available or unavailable.
  An invalid selection or a failed build queues nothing and keeps the
  previous selection. A selectable default tool capability is refused.
- `DeployableAgent.build()` binds `inspect_self` to an agent whose definition
  has a selectable capability. Its tools can change while it runs, and the
  system message is not rewritten, so its model reads them with that tool. An
  agent without selectable capabilities is built as before.

## 0.28.1 - 2026-12-12

- `Agent.tool_queue` adds a tool only if no tool of its name is registered.
  A copy of a registered tool, such as one a host built again, switches that
  tool on or off. Before, switching a copy back on failed the run with a
  duplicate tool name.

## 0.28.0 - 2026-12-12

- Breaking for hosts: an interactive agent no longer ends its run when a model
  call fails with five invalid replies in a row, a provider outage, an
  unclassified provider error or a timeout. As for a rejected key, it emits
  the `llm` `failed` notice at level `error`, waits for the user's reply and
  then asks the model again, so the user can choose another model first.
- Breaking: `EventPipe` emits through its call only. Pass `ScriptOutput(text)`,
  `MessageDelta(text)` or `RuntimeObservation(...)` from `roboz.models` to the
  pipe where code called `emit_script_output`, `emit_message_delta` or
  `emit_runtime_event`; `pipe(message)` replaces `emit_message`.
- The model call that compaction, conversation snapshots and memory
  consolidation make to write a summary is emitted as script output of the
  tool that made it, no longer as bare conversation messages in the owning
  agent's log. The system prompt, each request and each answer get a title
  line with the model or attempt and the length, and show at most 4,000
  characters.
- A compaction emits the `compacted_context` message that replaces the
  history, so the conversation log holds the summary the model continues from.
- `Agent.tool_queue` changes the tools and skills of a running agent. A host
  calls `agent.tool_queue.put((item, available))` from any thread, where
  `item` is a tool or a skill; the agent applies everything queued in one step
  before it picks its next tool. `(item, True)` adds it, and a queued skill
  loads on demand. `(item, False)` switches it off: it stays registered, and
  a call to it answers that the user switched it off. Switching a skill off
  also switches off its tools. `(item, True)` switches it back on.
- `inspect_self` in `roboz.agent` is a tool for the agent to read its own
  state. Its first operation, `tools`, lists every tool and skill the agent
  can call and names those added from the queue and those switched off. Bind
  it with
  `inspect_self(OwnAgentContext(agent=agent))`.
- A failed `Agent.add()` registers nothing; before, tools were registered
  ahead of chain validation.
- Removed the unused `get_skill_instructions` from `roboz.skill._prompts`.

## 0.27.0 - 2026-12-11

- `ContextMaintenance` in `roboz.shed.capabilities` adds the
  `context_maintenance` skill. Its `maintain_context` tool lets the model
  report context window usage, the compaction threshold and the headroom
  before it, and compact the conversation on request with `compact=true`.
  The skill loads automatically unless `loading` says on demand.

## 0.26.1 - 2026-12-09

- A `control_subagents` start that replaces a team with members still running
  says so. Its result begins with one line that names the cancelled members
  and states that the previous team's unread notes are discarded; before, the
  result listed only the new team.

## 0.26.0 - 2026-12-08

- Breaking: `roboz.agent.start_subagents` is now `control_subagents`, and its
  input takes `operation`. `start` starts a team as before; `stop` stops the
  members still running while the owner carries on. A stopped member finishes
  the step it is in, starts no new one and posts its `stopped (cancelled)`
  note; the notes shared before stay readable. Pass `operation="start"` where
  a host builds `SubagentGoals` itself.

## 0.25.0 - 2026-12-03

- `EnvironmentVariable` in `roboz.dependencies` names a setting the host
  supplies in the process environment. `read()` and `require()` read it at the
  moment of the call, so a value changed while the process runs applies from
  the next use.
- Breaking: `HttpServiceDependency` takes `api_key=EnvironmentVariable(...)`
  in place of `api_key_env`, and its `api_key()` method is gone. A client calls
  `self.api_key.require()` where it sends a request.
- An OpenAI-compatible endpoint without an explicit key reads its key variable
  before each request. A key changed while the process runs is used by the
  next request; before, the first key stayed until the process ended.
- Breaking: `roboz.runtime.load_key` is removed. Read a setting with
  `EnvironmentVariable(name).require()`.

## 0.24.0 - 2026-12-02

- `HttpServiceDependency` in `roboz.dependencies` is the ready resource for an
  HTTP API behind a key. It holds `api_name`, `base_url` and `api_key_env`,
  reads the key with `api_key()` when a request runs, and reports a missing key
  from `check()` without contacting the service.
- Update locked OpenAI, Pydantic, PyYAML, and Ruff dependencies.

## 0.23.0 - 2026-11-24

- `ScriptOutputEvent` has `caller`, the name of the tool that printed the
  output, so a host can title the output. `EventPipe.running_tool` holds that
  name while a tool call runs.
- `MessageKind` has `USER_PROMPT`, the label for a question a host records in
  a run's history, beside `USER_NOTIFICATION` for a notification.

## 0.22.0 - 2026-11-24

- `get_completion` appends its repair messages to the given `messages` instead
  of a private copy. An agent therefore keeps a format error in its
  conversation after the retry succeeds, and the model sees it on later turns.
  `ERROR_RETRY` removes it 100 messages later, up from 20.
- A reply with no message text gets its own repair message, `EMPTY_FIX_PROMPT`,
  instead of the unparsable-JSON one.
- `ChatModelSpec` and project catalogue JSON take `output_format`, `"text"` or
  `"json"`. A catalogue endpoint then requests JSON mode for that model.
- Summaries no longer force JSON mode; they use the endpoint as configured. Set
  `output_format="json"` on a model whose summaries should stay in JSON mode.

## 0.21.0 - 2026-11-23

- `ChatModelSpec` and project catalogue JSON take
  `input_price_per_million_tokens` and `output_price_per_million_tokens`. A
  catalogue endpoint then reports them in `prices`, so an application can show
  what a model costs.

## 0.20.0 - 2026-11-22

- A skill capability's `build()` may return tools beside its skill. They join
  the agent's `default_tools`: the scheduler runs them in every cycle, the
  model never sees them, and they follow the capability's selection. A skill
  can use one to hand the model background results, such as subagents' notes,
  without the model asking.
- `sleep` no longer emits a script output line every 3 seconds. A short wait
  between checks on background work then leaves the screen to that work's
  own output.
- Breaking: `Capability` is now an abstract base class whose subclasses
  implement `build`, and it no longer takes `value`. Replace each
  `Capability(label=..., value=...)` with a subclass whose `build` returns the
  value in a tuple; `roboz tool init` and `roboz skill init` create one. A
  capability without `build` now fails when it is constructed instead of when
  the agent is built. `roboz.shed.capabilities.Stop()` provides the `stop`
  tool, as the orchestrator uses it.
- Breaking: `CapabilityLabel`, `ToolLabel` and `SkillLabel` are removed. A
  capability's settings are arguments of `Capability.__init__`: `name`,
  `selectable`, `default` for a tool capability, and `loading` for a skill
  capability. Giving `loading` is what makes a capability a skill. Read them
  as `capability.name`, `.selectable`, `.default`, `.loading` and `.kind`;
  they are read-only and there is no `.label`. Shed's capabilities state their own names and no
  longer take `label`: use `Filesystem(loading=SkillLoading.ON_DEMAND)`,
  `Pdf(loading=...)`, `SafeScripts(selectable=True)` and
  `ShellCommands(selectable=True)`.

## 0.19.0 - 2026-11-21

- `roboz.agent.start_subagents` starts one copy of an agent per sub-goal, each
  in its own background thread, all working toward one common task, and
  returns at once. `SubagentsContext` names the members (`<name>_1`,
  `<name>_2`, …), gives them their tools and the skills they load at start,
  and takes the owner's pipe: the team is cancelled when the owner's run
  stops, and each member logs its conversation next to its owner's. Members
  share findings with `share_note`; `read_shared_notes` returns what the
  others shared since the caller last read, including each member's final
  result and stop status, and is available to the owner as well.
- Breaking: the Librarian's `sleep_between_runs` is now `sleep`, a wait any
  agent can use, for example while parallel subagents work. Add it with the
  `Sleep()` capability. The model may choose each wait's length, the wait
  emits a script output line every 3 seconds with the time waited and left,
  and the user's interrupt ends it. `SleepBetweenRunsContext` is now
  `SleepContext`, which takes the run's `pipe` instead of `is_cancelled`, and
  `SLEEP_BETWEEN_RUNS_TOOL_NAME` is now `SLEEP_TOOL_NAME`.

## 0.18.0 - 2026-11-16

- A message longer than 1,000,000 characters (`MAX_LOGGED_MESSAGE_CHARS`) is
  cut at that length in the conversation log, followed by a line stating how
  much was kept. The run file is rewritten whole for every message and event,
  so one oversized message was written again with each later one. The live
  conversation keeps the whole message.
- Compaction summarizes the conversation as the model was sent it, the same
  view its threshold measures. It used to send the whole stored history,
  including messages kept out of the model's context, which in real runs was
  1.2 to 2.5 times larger and could exceed the summarizing model's context
  window as soon as compaction started.
- Breaking for hosts: when a model request fails in a way the user can remedy,
  the agent emits one `llm` `failed` runtime event at level `error` whose
  message names the endpoint, the cause and what to do, for example "The
  request to openrouter/z-ai/glm-5.3 failed: the provider account does not have
  enough credit for it. Add credit or choose a model from another provider,
  then send a message to continue." The causes are insufficient funds, a
  rejected key, rate limiting, the context limit, the content filter and
  unusable image input. With `Output.API` the prompt that waits for the user's
  reply is now empty, so the host presents the event; with `Output.CLI` the
  prompt carries the same sentence. The sentence "The selected model could not
  complete the request…" is gone. The text never includes the provider's own
  message.
- `LLMError.endpoint` holds the failed call's `<api name>/<model name>`.
- The resolved requirements a guarded tool passes to its guard
  (`ResolvedFileCommand`) no longer enter the model's context. For a recursive
  file command they list every file the command may touch: one `grep -r` over a
  large folder added about 290,000 tokens to every later model call. The
  command's final result, with each step's output and the permission history,
  is unchanged. Applies to file commands, shell commands, patches, images and
  PDFs.

## 0.17.0 - 2026-11-15

- Breaking: the Bash runner shared by trusted scripts and shell commands,
  with `ExecutionPolicy`, `ReservedScriptEnv`, the `OutputChunk` and
  `Completed` events, and `DEFAULT_TIMEOUT_S` and `DEFAULT_MAX_OUTPUT_BYTES`,
  moves to `roboz.shed.tools.bash_runner`. Import `ReservedScriptEnv` and the
  two defaults from there instead of `roboz.shed.tools.safe_scripts.protocol`;
  `ExecutionPolicy` is also exported from `roboz.shed.tools`. The package
  `roboz.shed.tools.safe_scripts` exports the same names as before.
- `run_shell_command` runs approved commands through that runner instead of
  the file-command executor. Commands get the application's
  `PATH`, `LANG=C.UTF-8`, and otherwise only allowed variables, so they no
  longer inherit credentials from the application's environment. Output is
  emitted as script output events while the command runs, cancelling the run
  ends the command, and every process the command started is ended with it.
  `ShellCommands` accepts `timeout_s` (now 300 seconds by default, was 60),
  `max_output_bytes` (65,536 bytes, was 100,000 characters) and
  `env_allowlist`; `get_run_shell_command` accepts `policy`. Breaking: the
  chained executor tool is now named `execute_shell_command` instead of
  `execute_file_command`, and shell commands require POSIX.
- Error and retry messages stay in the model's context for 20 messages
  instead of 5, so a correction is still visible on the following turns.

## 0.16.2 - 2026-11-15

- While an LLM call streams, an `llm` / `progress` runtime event
  (`LifecycleKind.PROGRESS`) is emitted at most every 10 seconds with the
  elapsed time and the chunk and reasoning counts received so far, never the
  text. Hosts can show that a long call is alive. A model that sends no chunks
  emits no progress events.
- New `ShellCommands()` capability and `get_run_shell_command(base=..., pipe=...)`
  builder: the `run_shell_command` tool runs any raw Bash command line the
  agent writes, but only after the user answers yes to a prompt showing the
  exact command. Every call prompts; no rule skips it, and a run without user
  interaction denies the command. Commands use the file-command executor: 60
  seconds, 100,000 output characters, the application's environment.
- `GuardFileSingle` accepts an optional `prompt` that replaces the default
  approval question, and `Operation` gains `EXECUTE`.
- pypdf 7 is allowed: the range is now `pypdf>=6.20.0,<8`.

## 0.16.1 - 2026-11-07

- Dependency health checks that cannot wait on the network, executables and the
  local script socket, run outside the worker slots, and a check's timeout
  starts when the check starts rather than when it is queued. Local tools no
  longer show as timed out while stuck network checks fill the slots. The
  script socket reports the new kind `local_service`.

## 0.16.0 - 2026-11-05

- Breaking: `process_pdf` `images` is now `"none"`, `"embedded"`, or
  `"pages"` instead of a boolean. Replace `images: true` with
  `images: "embedded"`.
- `images: "pages"` renders each selected page as an image, so the model sees
  layout, tables, and charts drawn as vector graphics. Adds a pypdfium2
  dependency.

## 0.15.2 - 2026-11-05

- `orchestrator()` includes the `Pdf()` capability, so the orchestrator can read
  PDFs without extra configuration.
- `process_pdf` accepts `images: true` to attach the images embedded in the
  selected pages, up to 20 per request. Models that cannot read images receive
  the text with a notice. Adds a Pillow dependency.

## 0.15.1 - 2026-11-04

- The system message renders with its `timestamp`, so agents know the
  session start time before the first reply.

## 0.15.0 - 2026-10-31

- Breaking: `Message` gains `caller` and `timestamp`. Tool results keep their
  producer in `Message.caller` instead of a `caller` key in `content`, and
  `filter_messages(caller=...)` matches that field. Provider requests render
  both into tool results so agents see the current time; use the new
  `render_content` to get the model-visible content of a message.
- Breaking: conversation logs move to schema version 5 with a `caller` column,
  and `created_at` keeps the local offset of the message's creation time.
  Older logs, including those with stored image payloads, no longer load.
  `message_to_logged_row` no longer takes `created_at`.
- Report provider content-filter refusals as `LLMContentFilteredError`, a
  provider request error, instead of retrying the empty reply as unparsable
  JSON and failing with `LLMOutputFormatError`. Interactive agents ask the user
  to choose another model and name the content filter as the reason; failed LLM
  events report `error_kind` `content_filter`.
- Agent prompts define `rationale` as a short statement of the reasons behind
  the chosen action, kept for later human review, instead of the agent's
  internal monologue. Claude Sonnet 5.5 returned empty replies to the old
  wording.
- Update locked OpenAI, pypdf, pytest, and Ruff dependencies.

## 0.14.0 - 2026-10-28

- Omit `temperature` for models that reject it. Set `accepts_temperature=False`
  on a chat endpoint or `ChatModelSpec`, or in project catalogue JSON, and its
  requests leave the field out. Without this, OpenRouter's
  `require_parameters` found no provider for such models and every request
  failed with 404. The default still sends the endpoint's temperature.
- Update locked OpenAI, pypdf, certifi, and Ruff dependencies.

## 0.14.0rc1 - 2026-10-17

- Include only the latest eight images in each vision-model request, selected
  after message mapping and scrubbing. Replace older attachments with bounded
  filename references while preserving message text and the original history.

## 0.14.0a1 - 2026-10-17

- Treat unsupported image input as an informational outcome: Read Images
  explains the selected model's limits without reading files, and model requests
  omit unsupported attachments while retaining text and image names. Keep the
  original history for later vision requests and notify only when omission
  begins or the destination model changes, including nested agents.
- Declare image support for the bundled GLM 5.3 Flash endpoint.
- Bound generated image omission references so long filenames and large batches
  cannot add unlimited text after context truncation.
- Scope image omission notices to main conversation requests so summaries and
  other helper calls do not cause duplicate notices for an unchanged model.
- Update locked OpenAI, Pydantic, pypdf, and Ruff dependencies, and type dynamic
  tool-name schemas for Pydantic 2.14's stricter model creation annotations.

## 0.13.2a1 - 2026-10-17

- Handle image input errors through the existing request-recovery flow. Hosts
  only need to enforce the prompt's `accepts_images` flag.

- Store attachment names in conversation logs instead of image payloads. Add
  optional `Image.name` metadata, populated automatically by local image reads.
  Memory snapshots retain the saved names as text references. Existing logs
  remain readable; live image inputs are unchanged.

## 0.13.1a1 - 2026-10-16

- Breaking: API user-input adapters must accept the keyword-only
  `accepts_images: bool = False` argument in `request_input`. Ordinary, initial,
  interruption, and retry prompts explicitly allow images; permission prompts
  remain text-only. Hosts must combine this prompt capability with the receiving
  model's capability instead of inferring it from tool names or lifecycle events.

## 0.13.0a1 - 2026-10-16

- Add guarded batch image reading with `read_images`, included in the filesystem
  skill and available through `get_read_images_tool`. Each file receives its own
  READ checks; failed files are reported while successful images are returned
  together in request order, with optional shared detail.

- Make the image and PDF tool builders accept the same keyword-only permission
  options as the other guarded file tools. Replace `get_pdf_tool(ctx)` and
  `pdf_skill(ctx)` with `get_pdf_tool(**permissions.tool_options(pipe))` and
  `pdf_skill(**permissions.tool_options(pipe))`. Remove `PdfContext`.

## 0.12.1a1 - 2026-10-15

- Breaking: remove inherited image fields from tool payloads. Use `StrImage`
  instead of `Str(..., images=...)`, or declare `images: list[Image]` on custom
  results. `Message.images` and its provider and persistence formats are unchanged.
- Breaking: user-input adapters and `interact_with_user()` now return
  `Str | StrImage | None`. Wrap text replies in `Str(value=...)`. Ordinary and
  initial prompts preserve image replies; permission approvals use the reply's
  text without propagating its images.

## 0.12.0a1 - 2026-10-14

- Report cancellation or interruption received during the final LLM response
  delta before emitting success, including calls to mock endpoints.

- Add image attachments to messages and tool results, with an explicit
  `accepts_images` model capability and OpenAI-compatible request formatting.
  Conversation files now use schema version 4 and still read version 3.
  Snapshots and compaction summarize textual image references.

- Expose image arguments in tool-input and structured-output schemas only when
  their model explicitly declares them. Inherited `images` remain runtime result
  attachments. Existing input models using that inherited argument must redeclare
  it to keep advertising it. Assistant messages retain supplied invocation fields
  in JSON text, including empty image arguments, without adding unset defaults or
  message attachments.

- Apply custom message scrubbers before validating image inputs on mock endpoints.

- Omit runtime metadata directly from value and message JSON schemas using field
  annotations. Validation, ordinary serialization, and persisted records retain
  the metadata. Payload schemas retain definitions also used by runtime fields.

- Add the `Pdf` capability with one guarded `process_pdf` tool for reading PDF
  text with page ranges and bounded output. Images are ignored; no OCR is performed.

## 0.11.0 - 2026-10-10

- Breaking: replace `_SECRET` with explicitly selected encryption and the stored `_ENCRYPTED` suffix. Providers and tools consume base names; no legacy aliases. Update the CLI with repeatable `--secret NAME` and add in-memory encryption, decryption, and dotenv serialization APIs.
- Preserve manual `.env` and process overrides, atomically write encrypted files, and redact arbitrary decrypted names in dependency diagnostics.

## 0.10.0 - 2026-10-10

- Breaking: move all Shed email capabilities, tools, contracts, provider, instructions, models, contexts, and identifiers to Robozify without aliases. Replace `roboz.shed.capabilities.Email` with `robozify.skills.email.Email`, `roboz.shed.tools.email` with `robozify.skills.email.tools`, and email skill imports with `robozify.skills.email.instructions`. Remove the direct `imapclient` dependency; applications using Proton Bridge install Robozify email requirements. Guarded filesystem and other Shed components remain available.

## 0.9.1 - 2026-10-10

- Refresh the packaged README: remove the stale prerelease notice and show
  supported Python versions from the PyPI badge.

## 0.9.0 - 2026-10-09

- Breaking: consolidate inventory, encryption, and host-script commands in the
  installed `roboz` executable and `roboz.cli` module. Remove the Endpoints and
  SafeScripts CLI modules and their `python -m` entry points. Use `roboz inventory
  init/generate`, `roboz env encrypt`, and `roboz scripts serve/check`.
- Add `roboz tool init` and `roboz skill init` to create editable Simpsons quote
  packages under ignored `local/tools/` and `local/skills/`. Each package defines
  its selectable, on-demand `CAPABILITY` in `__init__.py` alongside `tool.py` and
  its own requirements file. `--path` selects a different package destination;
  existing destinations are never overwritten, and top-level package names that
  would shadow importable modules are rejected.
- Generated endpoint catalogues now identify `roboz inventory` in their header.
  To migrate, remove the old generated Python catalogue and regenerate it from
  the existing `models.json`; preserve customized JSON and user-authored Python.

## 0.8.0rc1 - 2026-10-09

- Breaking: move the Robozium deployment recipe and HUD guidance skill into
  the Robozium application. Import `robozium` from `robozium.hub.deployment`
  and `robozium.hub.skills`, respectively. Remove `roboz.shed.deployments`,
  the Robozium skill export, and `ROBOZIUM_SKILL_NAME` from Shed without
  compatibility aliases. The orchestrator and Librarian remain in Shed.

## 0.7.0a1 - 2026-10-09

- Replace the read-only `DeployableAgent` properties `name`, `description`,
  `system_prompt`, `mode`, `automatic_tool_prompt`, `agent_endpoint`, and
  `initial_messages` with writable attributes. Existing reads and configuration
  methods remain supported; `set_attributes()` still protects structural fields.
- Breaking: external dependency `check()` now returns `None` on success or
  `DependencyFailure(reason_code, message)`. Each resource implements public
  `check()` and supplies its diagnosis; callers use `check() is None`. Preserve
  redacted error causes in health records and log failure changes centrally,
  including script helper connection and protocol failures.

## 0.6.1a1 - 2026-10-06

- Add `DeployableAgent.resolve_capabilities()` for effective launch choices and
  expose `kind` on capability labels for direct metadata responses.
- Return the agent definition from the existing Robozium recipe and include its
  fixed guidance/compactification plus selectable SafeScripts and email. Attach
  additions and selections to that definition before building runtime agents.
  Proton Bridge accepts deferred settings for credentials unlocked after startup.
  `ProtonBridgeSettings.from_env(prefix=...)` owns environment parsing and
  validation, with redacted errors for missing or invalid settings.

## 0.6.0a1 - 2026-10-06

- Breaking: unify deployable-agent capabilities under `capabilities=` and
  `add_capabilities()`, with typed `CapabilityLabel`, `ToolLabel`, and `SkillLabel`
  metadata. Register existing objects with keyword-only
  `Capability(label=..., value=...)`. Builders return runtime tools, chains, or
  skills in a tuple; deployment applies the declared label to each value.
  `ToolLabel(default=True)` preserves ordered default-tool
  scheduling. Each definition owns its selection through
  `set_capability_selection()`, including skill loading modes.
  Custom builders now inherit from the ordinary `Capability` class instead of
  implementing `AgentCapability`. Shed capabilities also use ordinary classes
  with keyword-only constructors, such as `Email(service=...)`.
  `Email` preserves its declared skill label and binds its guidance and tools
  together, enabling either automatic or on-demand loading.
  Fixed labels stay included, disabled builders are skipped, and dependency
  inspection covers all declarations without registering conflicting alternatives
  together in a runtime. `Filesystem` loading is now
  expressed by its skill label instead of `auto_load_skill`. No compatibility
  aliases or mandatory primitive tool set are introduced.

## 0.5.0 - 2026-10-05

- Add `Skill.factory(...)`, a typed classmethod returning a context-taking
  factory. Calling the factory builds a complete skill with concrete tools;
  agent and deployment input contracts are unchanged.
- Breaking: consolidate the CLI and file-editing skills into
  `filesystem_skill(FilesystemContext(permissions=..., pipe=...))`, containing
  both guarded command and patch chains. Replace `FileCommands()` and
  `FileEditing()` with one `Filesystem()` capability. Direct callers register
  the constructed skill instead of separate instructions and tool chains.
  `Filesystem(auto_load_skill=False)` registers the complete skill for on-demand
  loading instead of exposing tools without their instructions.
  The skill action changes from `cli_tools` / `file_editing` to `filesystem`;
  `run_file_command`, `apply_patch`, and standalone tool builders remain available.
- Breaking: rename `prompt_agent` to `prompt_llm` and `PromptAgentContext` to
  `PromptLLMContext`; import them from `roboz.agent` or
  `roboz.agent.prompt_llm_tool`. Rename `run_subagent` to `run_nested_agent`,
  available from `roboz.agent` or `roboz.agent.nested_agent`.
  Use `nested_agents` and `add_nested_agents()` instead of `subagents` and
  `add_subagents()` on deployment definitions; the Shed orchestrator also takes
  `nested_agents`. Tool identifiers are now `PROMPT_LLM_TOOL_NAME` and
  `RUN_NESTED_AGENT_TOOL_NAME`. The old names and modules are removed without
  compatibility aliases. Execution behavior is unchanged: agents own the tool
  loop, LLM prompting chooses its next action, and nested agent calls wait for
  their result. Update caller/action filters for the new tool identifiers;
  existing persisted records are not rewritten.

## 0.5.0rc1 - 2026-10-04

- Preserve filesystem approval questions, exact user replies, and decisions in
  guarded tool reports, including declines and subsequent execution failures.
  Reserve a separate CLI report budget for permission messages so large command
  output does not discard them.
  Clarify Robozium's hub layout, cross-project reads, shared-write approvals,
  and link restrictions in the agent skills.
- Prepare the first 0.5 release candidate with Beta package metadata.
- Consolidate the Shed file CLI, endpoint catalogue, and secret-loading guides
  into the root README, replacing the separate package READMEs.

## 0.5.0a1 - 2026-10-04

- Breaking: replace the file CLI with one command-token interface under
  `roboz.shed.tools.cli_commands`. Use `get_run_file_command`, `FileCommand`,
  and `Token`; the tool action is `run_file_command` with ordered `[value, tag]`
  pairs in `value`. Remove the previous input models, command-spec customization,
  runtime help, versioned package, and transfer compatibility imports. Update
  Python callers and stored tool calls before replay; no automatic conversion
  or compatibility aliases are provided.
- `FileCommands` now exposes the full guarded command set: discovery, reading,
  searching, comparison, writing, directory creation, copying, moving, trash,
  and removal. Existing sandbox policies still govern each required operation.
- Support mixed `&&`, `||`, `;`, and `|` with zsh-style precedence, guarded
  fallbacks, fresh path expansion per reached command, and exact stdout bytes
  through buffered pipelines. Preserve native output, exit status, and partial
  effects; command output is bounded and reports mark omitted earlier history.
- Guard recursive operations before execution, including overwrite permissions,
  hidden entries, and search ignore files. Support source `*` and one recursive
  `**/` component with default zsh semantics; unmatched patterns fail. Discovery
  checks READ on starting roots; deletion can remove terminal symlinks without
  following them. Search preflight and deletion preparation have 60-second deadlines.
- Use one permission guard and chain builder for CLI commands, patches, and
  email attachments. All tools check every requirement before any approvals and
  preserve literal spaces and backslashes in permission patterns. Patches and
  attachment downloads now apply ask rules to READ/DELETE overwrite requirements
  and reject symlinks and hard-linked write targets using the CLI path helpers.
- Move detailed CLI usage into the CLI skill, with executable examples covering
  mixed chains, pipelines, fallbacks, skipped commands, and inline file content.
  `FileCommands` registers the tools and skill together; direct factory callers
  must register `roboz.shed.skills.cli_skill` in `auto_loaded_skills` or `skills`.
- Support OpenAI SDK 3.x alongside 2.x and update the locked SDK to 3.22.1.
- Raise dependency minimums and update locked python-dotenv, Pygments, pytest,
  and urllib3 versions to address known vulnerabilities. Add weekly dependency
  updates and vulnerability auditing in CI.

## 0.4.0a1 - 2026-10-02

- Breaking: Shed `run_file_command` now requires shell-style `chain` values:
  `"|"`, `"&&"`, `"||"`, or `";"`. Replace `"pipe"` with `"|"`; replace legacy
  unconditional `"and"` with `";"`, use `"&&"` for dependent success-only steps,
  and `"||"` for fallback steps. Results now report the last executed status
  and preserve stderr separately. Update Python callers and stored calls before
  replaying them.

## 0.3.1a1 - 2026-09-28

- Add a Linux host service command for SafeScripts, with `serve` and
  greeting-only `check` subcommands using the existing socket transport.

## 0.3.0a1 - 2026-09-28

- Breaking: Email, FileCommands, and FileEditing capabilities now require
  `set_attributes(sandbox=...)` with a configured project scope instead of
  `permissions=...`. The orchestrator binds only this sandbox.

- Extend `SafeScripts` with Linux execution through a private Unix socket and
  `serve_scripts`, preserving the tool schema and output events. Host settings
  control remote execution; health checks use a bounded handshake.
- Stream SafeScripts catalogues entry by entry and retain partial output with
  terminal diagnostics. The private socket protocol is now version 2; upgrade
  clients and helpers together (package versions need not match).
- Breaking: local `SafeScripts` requires the agent's `Sandbox` for its working directory
  instead of `PermissionPolicy`. Scripts do not enforce file-tool permission rules.

## 0.2.1a2 - 2026-09-27

- Export `SECRET_SUFFIX`, `ENCRYPTED_NAMESPACE`, and
  `DEFAULT_ENCRYPTED_ENV_PATH` from `roboz.endpoints` and `roboz.endpoints.env`
  for credential integrations, preserving encryption and loading behavior.

## 0.2.1a1 - 2026-09-26

- Add README navigation, a dedicated API key encryption section, and
  Robozium links and screenshots.

## 0.2.0a1 - 2026-09-25

- Add an `Email` capability for configured email services, including Proton
  Bridge. Compose it with `SafeScripts` through Robozium's additional capabilities.
- Add the opt-in Shed `SafeScripts` capability. Its single `run_shell_script`
  tool discovers protected `.sh` entrypoints and runs them with bounded output,
  deadlines, cancellation, and script output events.
- Breaking: Proton Bridge now uses IMAPClient and accepts `client_factory`
  instead of `imap_factory`. Simplify the email implementation and fix draft
  deduplication, cancellation before writes, and connection cleanup.
- Add an explicitly configured Proton Mail Bridge provider to Shed's guarded
  email tools, supporting search, reads, attachments, and unsigned or signed
  draft creation with verified TLS.
- Breaking: dotenv encryption now selects only names ending in `_SECRET`, and
  `load_api_keys` is replaced by `load_secrets`. Rename API credentials such as
  `OPENAI_API_KEY` to `OPENAI_API_KEY_SECRET` and recreate `.env.encrypt`.
- Proton Bridge's automated tests cover fake IMAP and scripted TLS; live Bridge
  validation remains outstanding.

## 0.1.2a2 - 2026-09-23

- Breaking: rename the RoboSprawl Shed deployment recipe and orientation skill
  to Robozium. Import `robozium` from `roboz.shed.deployments.robozium` and
  `roboz.shed.skills.robozium`; the old `robosprawl` names are removed.

## 0.1.2a1 - 2026-09-23

- Add password-encrypted `.env.encrypt` output beside an untouched `.env`,
  with a hidden-password CLI command, explicit loading, and deferred endpoint
  loading. Plaintext dotenv files remain supported.

- Breaking: replace the endpoint inventory `export`, `import`, and `reset`
  commands with `init` and `generate`. Project JSON remains the editable source;
  generated Python refreshes without `--force` while unrelated files remain
  protected. Bundled and generated catalogues retain typed model autocomplete.

## 0.1.2.dev12 - 2026-09-21

- Breaking: consolidate core, Shed, and Endpoints into the `roboz`
  distribution. Replace `roboshed` imports with `roboz.shed` and
  `roboz_endpoints` imports with `roboz.endpoints`; no compatibility packages
  or forwarding namespaces are provided.
- Install the OpenAI SDK as a required dependency while retaining deferred
  endpoint client construction and credential-free imports. Remove package
  extras and the `roboz-endpoints` executable; manage catalogues with
  `python -m roboz.endpoints inventory`.
- Exclude Proton Bridge from the consolidated distribution. Its pre-migration
  implementation and development setup remain preserved on the
  `wip/proton-bridge` branch.
- Consolidate package documentation into the main README and move the detailed
  project catalogue guide to `docs/catalogues.md`.

## 0.1.2.dev11 - 2026-09-21

- Ship the simple and complex examples in `roboz.examples`, so installed users
  can run the credential-free agent demo with `python -m roboz.examples.simple`
  without cloning the repository.

## 0.1.2.dev10 - 2026-09-21

- Define default tools as scheduler-owned chain roots: downstream tools can now
  reference a default-only parent with `chained_to`, while defaults that are
  themselves chained downstream are rejected during agent construction.

## 0.1.2.dev9 - 2026-09-20

- Remove the leftover `proton-bridge-beta` installation extra. Install
  `roboz-proton-bridge` directly, consistently with the other independently
  published companion distributions.

- Make images and links in the published package description resolve outside
  the GitHub repository.

## 0.1.2.dev8 - 2026-09-20

- Breaking: remove the legacy agent master tool. Model-driven agents run
  their configured default tools followed by the built-in `prompt_agent` tool;
  deterministic agents require and run only their configured default tools.
  Use `default_tools` to configure deterministic steps instead of relying on
  the removed `master_tool` attribute.

- Show every displayed tool's external dependency IDs and kinds in
  `Agent.show_agent_info()`.

## 0.1.2.dev7 - 2026-09-20

- Breaking: replace the `is_agentic` boolean with the string-valued
  `AgentMode.DETERMINISTIC`, `.STEERABLE`, or `.AUTONOMOUS` enum (the default
  remains steerable). Autonomous agents use model-driven scheduling without a
  user-input tool or direct user-interaction sidecar; their tools communicate
  through the event pipe. Remove `interaction_mode` arguments and
  `set_interaction_mode` calls: invocation uses a bound host channel, defaulting
  to CLI, and restores the previous binding automatically. Registering a
  `UserIO` adapter selects `Output.API` for the binding's lifetime.
  `AgentMode` now lives in `roboz.models`; the existing `roboz.agent` export
  remains available for compatibility.

- Run each configured default tool exactly once per cycle for deterministic agents.
  Model-driven agents retain their master-tool step.

- Filter conversation history with `roboz.models.filter_messages` by role,
  requested action, or result caller while retaining message order and metadata.

- Call `get_completion(endpoint=..., messages=...)` directly without an API
  callback. `MockLLMEndpoint` now accepts literal text responses as well as JSON
  objects and exceptions.
- Breaking: completions without an output model or tool list now return raw text
  verbatim instead of attempting action validation. Supply `LlmOutputModel=...`
  or `active_tools=...` to retain structured dictionary results and repair retries.
  Endpoint and callback arguments are mutually exclusive. See the
  [completion guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/tool-authoring.md#standalone-llm-backed-tools).

## 0.1.2.dev6 - 2026-09-15

- Breaking: make the `roboz` root a lazy authoring facade. It now exports only
  `Agent`, `Skill`, `Tool`, `Factory`, `tool`, and `factory` alongside discoverable
  domain namespaces. Import models from `roboz.models`, agent helpers from
  `roboz.agent`, built-in tools from `roboz.tools`, and context protocols from
  `roboz.tooling`. See [the import migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/imports.md).

## 0.1.2.dev5 - 2026-09-13

- Add `LLMEndpointRoute`, a typed live-selection layer above concrete chat
  endpoints. Routes retain a caller-owned endpoint getter, report the current
  selected resource without initializing clients, and resolve once per model
  operation so in-flight calls retain their endpoint. Request and OpenRouter
  policies support routes while keeping fixed endpoint use unchanged.

- Inspect a configured deployment with `DeployableAgent.external_dependencies()`.
  It builds fresh, unstarted agents without event sinks and delegates to their
  existing tool inspection, including child agents and skill resources. Capability
  construction still runs normally; no additional dependency declaration is required.

- Initialize factory contexts lazily on invocation through the optional
  `Materializable.materialize() -> Self` protocol. Binding, copying, and inspection
  stay side-effect free. Endpoints support explicit early `materialize()` calls
  while preserving their identity; prompt contexts delegate initialization.
  Breaking: OpenAI-compatible client protocols now require `close() -> None` for
  typed cleanup. See [the lifecycle contract](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md).

- Make resource-inspection declarations explicit: aggregate contexts and agents
  implement the `HasExternalDependencies` protocol, renamed from `Context` with
  no compatibility alias. Authors can inherit it to require
  `external_dependencies()`; missing implementations fail type checking and
  instantiation. Plain contexts remain unrestricted, and direct resources inherit
  inspection from `ExternalDependency`.

- Breaking: migrate core interaction and agent factories to concrete contexts.
  Bind interaction factories to strings, `run_subagent` to the child `Agent`,
  and background/prompt factories to `BackgroundAgentContext`/`PromptAgentContext`
  from `roboz.agent`. Background constructors own fresh state; rebinding and copies
  share supplied state. Agent inspection uses live tool methods, and deployment
  builders use the same bindings. Restore top-level agent, skill, and built-in
  tool exports; removed dependency and `Ctx` APIs stay removed. See
  [the primitive migration](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md).

- Breaking: core endpoints require synchronous OpenAI-compatible clients instead
  of an untyped client. Client methods and request controls are checked statically;
  the real `openai.OpenAI` client satisfies the protocols without a wrapper or an
  SDK dependency in core. Replace placeholder or incompatible clients with a
  conforming chat/transcription client. See [the client contract](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md).

- Breaking: external resource implementations must provide `check() -> bool` for
  explicit availability checks. Executables check PATH; core endpoints use model
  discovery without generating output. Results are uncached, absent resources
  return `False`, and check errors propagate. Binding, copying, and inspection
  never invoke checks. Plain contexts need no check method. See
  [resource inspection and availability](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md).

- Accept any concretely typed factory context, including plain objects and lists.
  Contexts without resource inspection are passed through unchanged and their
  tools report no dependencies. Wrong context types remain static binding errors.

- Bind core chat and transcription endpoints directly as typed factory contexts,
  retaining their identity and client for execution and inspection. Endpoint
  request helpers and the selector now use concrete endpoints; lazy construction
  and companion migrations remain deferred. Scripted endpoints report no external
  resources. See [typed contexts and resource inspection](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md).
- Fix `@factory()` input inference so parenthesized factories retain the same
  concrete input, output, and context types as bare `@factory` declarations.

- Breaking checkpoint: bind factories directly to concrete typed resources or
  contexts with optional `external_dependencies()`, preserving the supplied object and
  inspecting it live. Replace `Ctx` and tool dependency properties with concrete
  contexts and `tool.external_dependencies()`. Dependency extension primitives
  stay in `roboz.dependencies`; the top-level API now exposes only data and
  tool/factory/context primitives. Remove legacy dependency bases, lazy/reference
  helpers, and checker registration. Agent, built-in tool, and companion consumers
  remain unmigrated; this checkpoint is not release-ready. See [typed contexts and resource inspection](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/dependency-primitives.md)
  for the contract, removed APIs, and migration boundary.

## 0.1.2.dev4 - 2026-09-12

- Breaking: make `DeployableAgent` an explicitly configured class. Constructor
  capabilities are protected defaults; append capabilities and child agents with
  the add methods, configure endpoints and runtime values separately, and unpack
  `(agent, background_agents)` from `build()`. `build_graph()` is removed.
- Breaking: capability builders now declare concrete `required_attributes` and
  receive `build(agent, pipe)`. Builds validate the complete graph before
  constructing sinks, pipes, or tools and aggregate missing, `None`, and
  incorrectly typed owner attributes.

## 0.1.2.dev3 - 2026-09-11

- Breaking: remove the redundant `roboz[shed]` installation extra. Install
  `roboshed` directly; it installs its compatible core Roboz dependency.

- Add `DeployableAgent.build_graph()` to return the root agent and all background
  handles for host lifecycle control. `build()` still returns the root alone.

- Breaking: replace `AgentDefinition` and `SubAgentSpec` with recursive
  `DeployableAgent` definitions. Put child definitions directly in `subagents`
  or `background_agents`; delegation tools use the child's name and description,
  and background agents start through default tools. Construct generic
  definitions directly with `DeployableAgent(...)`.
  Sandbox-aware `Deployment` lives in `roboshed.deployments`, not core.
  See [the archived agent migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/agent-factories.md) for migration.

## 0.1.2.dev2 - 2026-09-09

- Breaking: remove the `roboz[openai]` extra. Install
  `roboz-endpoints[openai]` directly for the endpoint catalogue and SDK adapter;
  it installs core automatically.

- Breaking: move dependency primitives from `roboz.tooling.dependencies` and
  `roboz.tooling` to `roboz.dependencies`. Update those imports; the existing
  top-level `roboz` authoring API remains available. See [the archived context migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/context-migration.md).

- Add `DependencyRoute` for live caller-owned selections. Materialization and discovery delegate to the current target without introducing a separate identity or caching the selection.

- Breaking: capability builders receive `build(pipe, *, default_endpoint)`.
  Capabilities own their tool-specific endpoint choices and receive the agent
  endpoint as a fallback, independently of runtime controls. Lazy/live
  references retain identity and deferred resolution. See
  [the archived agent migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/agent-factories.md) for builder migration.

- Breaking: move the Librarian and its memory/summarization tools out of core into `roboshed.agents` and `roboshed.tools`. Use `librarian(sandbox, agent_names, agent_endpoint=...)` instead of `LibrarianConstructor` and its path record; see [the archived agent migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/agent-factories.md). Core retains control, interaction, and generic construction primitives.

- Add generic `AgentDefinition`, `AgentCapability`, `Capability`, and `SubAgentSpec` in `roboz.deployment`. Configure all tools and skills through capabilities, with fresh agent pipes and explicit sink configuration; definitions select no project, memory, or persistence conventions. See [the archived agent migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/agent-factories.md).

- Breaking: `roboz[shed]` now installs `roboshed` instead of `roboz-shed`. Update direct requirements to `roboshed` and imports from `roboz_shed` to `roboshed`; no compatibility package is provided.

### Added

- Select lazy model endpoints with `ModelSelector` from `roboz.llm` or
  `roboz.llm.endpoints`, without requiring Shed or constructing clients.

- Bind exact dependency registrations with `roboz.dependencies`, independently
  of Shed. Registration types, checker callbacks, and contract errors now live
  alongside dependency discovery and resolution primitives.

- Add `ExternalDependencyReference` for replaceable resources. Endpoint helpers
  preserve live selection and discovery through contexts, tools, and agents,
  while lazy resources retain their identity validation and cached clients.

- Inspect resources before binding tools with `Ctx.external_dependencies()`.
  Contexts implement `ExternalDependencySource`, preserving resource identity
  and reflecting live nested contexts, agents, and catalogs without resolving
  lazy resources. `external_dependencies` is now a reserved context field name;
  see [the archived context migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/context-migration.md).

### Fixed

- Refresh lifecycle endpoint metadata when invoking an agent again after a live
  reference switches models, while retaining each lazy dependency's client cache.

### Changed

- **Breaking:** Construct tool contexts with `Ctx(**values)` and pass resources
  directly. Remove `FactoryCtx`, specialized context classes, `ToolDependency`,
  and endpoint binding wrappers; `Tool.dependencies` now returns resources.
  See [the archived context migration guide](https://github.com/Tachion-Oy/roboz/blob/roboz-v0.1.2.dev7/docs/context-migration.md) for replacements and state ownership.

- Define and enforce Google-style source docstrings, and normalize tool
  docstrings before including them in agent prompts.

## 0.1.1

- Preserve concrete nested model types across in-memory tool handoffs while
  keeping field projection, excluded fields, validation, and detached inputs.
- Add optional companion extras and independent package release workflows.
- Keep the core's runtime dependency set unchanged.
