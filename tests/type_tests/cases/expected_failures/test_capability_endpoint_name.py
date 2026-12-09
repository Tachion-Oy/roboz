from roboz.shed.capabilities import (
    Compactification,
    ConversationSnapshots,
    MemoryConsolidation,
)

capability = Compactification(endpoint="model-name")

snapshots = ConversationSnapshots(endpoint="model-name")
consolidation = MemoryConsolidation(endpoint="model-name")
