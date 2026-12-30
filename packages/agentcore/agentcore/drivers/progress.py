"""Progress lines for CLIs that narrate in plain text between tool calls."""

from __future__ import annotations

STEP_INSTRUCTIONS = """\
## Progress updates
The user cannot see your tool calls. Before each tool call, write one short plain \
sentence saying what you are about to do, in the same language as the user's message.
- Do not name tools, files or commands in it.
- Do not repeat these sentences in your final answer."""


def with_step_instructions(system_prompt: str) -> str:
    return f"{system_prompt}\n\n{STEP_INSTRUCTIONS}" if system_prompt else STEP_INSTRUCTIONS
