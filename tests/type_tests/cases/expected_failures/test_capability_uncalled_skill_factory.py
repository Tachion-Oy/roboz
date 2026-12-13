"""A capability builds constructed skills, not their factories."""

from roboz import Skill
from roboz.deployment import Capability, DeployableAgent
from roboz.runtime import EventPipe
from roboz.shed.skills import filesystem_skill


class Files(Capability):
    def build(self, agent: DeployableAgent, pipe: EventPipe) -> tuple[Skill, ...]:
        return (filesystem_skill,)
