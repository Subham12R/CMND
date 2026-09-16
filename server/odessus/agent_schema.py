"""Static, dependency-free task-request schema for agent integrations.

Agent CLIs (Codex, Claude Code, OpenCode, …) call `odessus schema task` to
generate valid task requests without embedding any Odessus SDK. The schema is
the single machine-readable statement of what an agent may request; anything
outside it is rejected with a structured invalid_task error before any policy
or execution machinery runs.
"""

TASK_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "OdessusTaskRequest",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "filesystem": {
            "type": "string",
            "enum": ["read_only", "scoped_write", "full_workspace"],
            "default": "read_only",
        },
        "network": {
            "type": "string",
            "enum": ["none", "allowlisted", "host_default", "unrestricted"],
            "default": "none",
        },
        "sensitivity": {
            "type": "string",
            "enum": ["low", "medium", "high"],
            "default": "low",
        },
        "native_processes": {"type": "boolean", "default": False},
        "compiler": {"type": "boolean", "default": False},
        "shell": {"type": "boolean", "default": False},
        "agent_cli": {"type": "boolean", "default": False},
        "package_install": {"type": "boolean", "default": False},
        "max_duration_seconds": {"type": "integer", "minimum": 1, "default": 30},
        "max_memory_mb": {"type": "integer", "minimum": 1, "default": 256},
    },
}
