from dataclasses import dataclass

WRITES_EXTERNAL_KEY = "writes_external"


@dataclass(frozen=True)
class ToolClassification:
    names: frozenset[str]
    writes: frozenset[str]
    unknown: frozenset[str]

    def __or__(self, other: "ToolClassification") -> "ToolClassification":
        return ToolClassification(
            self.names | other.names,
            self.writes | other.writes,
            self.unknown | other.unknown,
        )


NO_TOOLS = ToolClassification(frozenset(), frozenset(), frozenset())


def classify_tools(tools: list[dict]) -> ToolClassification:
    names: set[str] = set()
    writes: set[str] = set()
    unknown: set[str] = set()
    for tool in tools:
        name = tool.get("name") or (tool.get("function") or {}).get("name")
        if not name:
            continue
        names.add(name)
        declared = tool.get(WRITES_EXTERNAL_KEY)
        if declared is None:
            writes.add(name)
            unknown.add(name)
        elif declared:
            writes.add(name)
    return ToolClassification(frozenset(names), frozenset(writes), frozenset(unknown))
