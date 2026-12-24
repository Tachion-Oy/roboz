from pathlib import Path
from typing import assert_type

from roboz.shed.agents import librarian, orchestrator, startup_memory
from roboz.shed.sandbox import Sandbox

from roboz.deployment import Capability, DeployableAgent
from roboz.llm import EndpointLike


def configure(sandbox: Sandbox, endpoint: EndpointLike, capability: Capability) -> None:
    sandbox.configure_scope("project")
    assert_type(startup_memory(sandbox, "orchestrator"), tuple[Path | str, ...])
    assert_type(
        orchestrator(sandbox, agent_endpoint=endpoint),
        DeployableAgent,
    )
    assert_type(
        librarian(sandbox, {"orchestrator"}, agent_endpoint=endpoint),
        DeployableAgent,
    )

    assert_type(
        librarian(
            sandbox,
            {"orchestrator"},
            agent_endpoint=endpoint,
            additional_capabilities=(capability,),
            max_log_files=2_000,
        ),
        DeployableAgent,
    )
