import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { buildItems, ChatTimeline } from "./ChatTimeline";
import type { Event } from "../api/types";

/** Thin helper — casts type so tests stay terse without fighting the union.
 *  `sec` spaces events apart so duration behaviour is observable. */
function evt(seq: number, type: string, payload: Record<string, unknown>, sec = 0): Event {
  const ts = `2026-06-30T00:00:${String(sec).padStart(2, "0")}.000Z`;
  return { seq, type: type as Event["type"], ts, payload };
}

// ─── core event-type dispatch ──────────────────────────────────────────────

describe("buildItems — core event types", () => {
  it("extracts text from assistant_message content blocks (text-only, skips others)", () => {
    const events: Event[] = [
      evt(1, "assistant_message", {
        content: [
          { type: "text", text: "Hello world" },
          { type: "tool_use" }, // non-text block — must be ignored
          { type: "text", text: "Second line" },
        ],
      }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ kind: "message", text: "Hello world\nSecond line" });
  });

  it("skips assistant_message with no text-type blocks", () => {
    const events: Event[] = [
      evt(1, "assistant_message", { content: [{ type: "tool_use" }] }),
    ];
    expect(buildItems(events)).toHaveLength(0);
  });

  it("pairs tool_call with tool_result via tool_use_id (ok / durationMs / output / args)", () => {
    const events: Event[] = [
      evt(1, "tool_result", { tool_use_id: "u1", ok: true, duration_ms: 42, content: "great" }),
      evt(2, "tool_call", { name: "bash", input: { command: "ls" }, tool_use_id: "u1" }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1); // tool_result must be folded, not emitted separately
    const item = items[0];
    expect(item.kind).toBe("tool");
    if (item.kind === "tool") {
      expect(item.name).toBe("bash");
      expect(item.ok).toBe(true);
      expect(item.durationMs).toBe(42);
      expect(item.output).toBe("great");
      expect(item.args).toBe("ls"); // single-key object → scalar value only
    }
  });

  it("tool_call without matching result has ok=undefined", () => {
    const events: Event[] = [
      evt(1, "tool_call", { name: "read", input: { path: "/foo.ts", needle: "bar" }, tool_use_id: "nope" }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1);
    const item = items[0];
    expect(item.kind).toBe("tool");
    if (item.kind === "tool") {
      expect(item.ok).toBeUndefined();
      expect(item.args).toContain("·"); // two-key object → "key: val · key: val"
    }
  });

  it("skips tool_result and token_update events (no emitted items)", () => {
    const events: Event[] = [
      evt(1, "tool_result", { tool_use_id: "u1", ok: true }),
      evt(2, "token_update", { tokens_in: 10, tokens_out: 5 }),
    ];
    expect(buildItems(events)).toHaveLength(0);
  });

  it("task_started → meta item containing driver and model", () => {
    const events: Event[] = [
      evt(1, "task_started", { driver: "claude-code", model: "claude-opus-4-5" }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1);
    const item = items[0];
    expect(item.kind).toBe("meta");
    if (item.kind === "meta") {
      expect(item.label).toContain("claude-code");
      expect(item.label).toContain("claude-opus-4-5");
    }
  });

  it("status_change with terminal status → failed=true", () => {
    for (const to of ["failed", "timed_out", "cancelled"]) {
      const items = buildItems([evt(1, "status_change", { from: "running", to })]);
      expect(items[0]).toMatchObject({ kind: "status", from: "running", to, failed: true });
    }
  });

  it("status_change with non-terminal status → failed=false", () => {
    const items = buildItems([evt(1, "status_change", { from: "pending", to: "running" })]);
    expect(items[0]).toMatchObject({ kind: "status", to: "running", failed: false });
  });

  it("git ok with sha → ref truncated to 7 chars", () => {
    const items = buildItems([evt(1, "git", { op: "commit", ok: true, sha: "abcdef1234567890" })]);
    expect(items[0]).toMatchObject({ kind: "git", op: "commit", ok: true, ref: "abcdef1" });
  });

  it("git not ok → ref from error string", () => {
    const items = buildItems([evt(1, "git", { op: "push", ok: false, error: "auth failed" })]);
    expect(items[0]).toMatchObject({ kind: "git", ok: false, ref: "auth failed" });
  });

  it("file_changed → file item with op and path", () => {
    const items = buildItems([evt(1, "file_changed", { operation: "create", path: "src/hello.ts" })]);
    expect(items[0]).toMatchObject({ kind: "file", op: "create", path: "src/hello.ts" });
  });

  it("log → log item with level and message", () => {
    const items = buildItems([evt(1, "log", { level: "warn", message: "rate limit hit" })]);
    expect(items[0]).toMatchObject({ kind: "log", level: "warn", message: "rate limit hit" });
  });

  it("iteration_started → divider with step number", () => {
    const items = buildItems([evt(1, "iteration_started", { iteration: 3 })]);
    expect(items[0]).toMatchObject({ kind: "divider", label: "Step 3" });
  });

  it("opencode_stdout, codex_stdout, claude_stdout → stdout items", () => {
    const events: Event[] = [
      evt(1, "opencode_stdout", { line: "line from opencode" }),
      evt(2, "codex_stdout", { line: "line from codex" }),
      evt(3, "claude_stdout", { line: "line from claude" }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(3);
    expect(items[0]).toMatchObject({ kind: "stdout", line: "line from opencode" });
    expect(items[1]).toMatchObject({ kind: "stdout", line: "line from codex" });
    expect(items[2]).toMatchObject({ kind: "stdout", line: "line from claude" });
  });

  it("antigravity steps → one item per tool and per reply", () => {
    const step = (seq: number, fields: Record<string, unknown>) =>
      evt(seq, "antigravity_event", { raw: { event: "step_update", step_update: { conversation_id: "c", ...fields } } });
    const tool = { step_index: 2, step_type: "tool", tool_name: "run_command" };
    const items = buildItems([
      evt(1, "antigravity_event", { raw: { event: "init", conversation_id: "c", init: {} } }),
      step(2, { ...tool, state: "ACTIVE", tool_info: { parameters: { CommandLine: "echo hi" } } }),
      step(3, { ...tool, state: "DONE", duration_seconds: 0.5, tool_info: { parameters: { CommandLine: "echo hi" }, output: "hi" } }),
      step(4, { step_index: 3, state: "ACTIVE", step_type: "agent_response", text_delta: "all " }),
      step(5, { step_index: 3, state: "DONE", step_type: "agent_response", text_delta: "done" }),
      evt(6, "antigravity_event", { raw: { event: "result", result: { status: "SUCCESS", response: "all done" } } }),
      evt(7, "antigravity_stdout", { line: "a warning" }),
    ]);
    expect(items).toHaveLength(3);
    expect(items[0]).toMatchObject({ kind: "tool", name: "run_command", ok: true, durationMs: 500, output: "hi" });
    expect(items[1]).toMatchObject({ kind: "message", text: "all done" });
    expect(items[2]).toMatchObject({ kind: "stdout", line: "a warning" });
  });

  it("stdout skips empty or whitespace-only lines", () => {
    const events: Event[] = [
      evt(1, "opencode_stdout", { line: "" }),
      evt(2, "opencode_stdout", { line: "  " }),
    ];
    expect(buildItems(events)).toHaveLength(0);
  });
});

// ─── fileEdit / parsePatch / diffRows (via tool_call) ──────────────────────

const APPLY_PATCH = `*** Begin Patch
*** Update File: src/foo.ts
@@ context header
-old line
+new line
*** End Patch`;

describe("buildItems — parsePatch (apply_patch string input)", () => {
  it("string input containing a patch → tool item with edit FileDiff", () => {
    const items = buildItems([evt(1, "tool_call", { name: "apply_patch", input: APPLY_PATCH })]);
    expect(items).toHaveLength(1);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toBeDefined();
      expect(item.edit).toHaveLength(1);
      expect(item.edit![0].path).toBe("src/foo.ts");
      const types = item.edit![0].rows.map((r) => r.type);
      expect(types).toContain("del");
      expect(types).toContain("add");
      expect(item.args).toBe("src/foo.ts"); // editLabel for single file
    }
  });

  it("patch in command field of object input → tool with edit", () => {
    const items = buildItems([evt(1, "tool_call", { name: "shell", input: { command: APPLY_PATCH } })]);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toBeDefined();
      expect(item.name).toBe("shell");
    }
  });

  it("non-patch string input → no edit (parsePatch returns null)", () => {
    const items = buildItems([evt(1, "tool_call", { name: "bash", input: "echo hello" })]);
    const item = items[0];
    if (item.kind === "tool") expect(item.edit).toBeUndefined();
  });

  it("multi-file patch → edit with multiple FileDiff entries; args = '2 files'", () => {
    const multiPatch = `*** Begin Patch
*** Add File: a.ts
+new content
*** Update File: b.ts
-old
+new
*** End Patch`;
    const items = buildItems([evt(1, "tool_call", { name: "apply_patch", input: multiPatch })]);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toHaveLength(2);
      expect(item.args).toBe("2 files");
    }
  });
});

describe("buildItems — diffRows (old_string / new_string edit)", () => {
  it("old_string/new_string → edit with del + add rows (common head/tail trimmed)", () => {
    const items = buildItems([
      evt(1, "tool_call", {
        name: "edit",
        input: {
          path: "src/bar.ts",
          old_string: "line A\nremove me\nline C",
          new_string: "line A\nadded here\nline C",
        },
      }),
    ]);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toBeDefined();
      expect(item.edit![0].path).toBe("src/bar.ts");
      const rows = item.edit![0].rows;
      const del = rows.filter((r) => r.type === "del");
      const add = rows.filter((r) => r.type === "add");
      expect(del[0].text).toBe("remove me");
      expect(add[0].text).toBe("added here");
      // unchanged lines are preserved as ctx
      const ctx = rows.filter((r) => r.type === "ctx");
      expect(ctx.some((r) => r.text === "line A")).toBe(true);
      expect(ctx.some((r) => r.text === "line C")).toBe(true);
    }
  });

  it("camelCase oldString/newString → also produces edit", () => {
    const items = buildItems([
      evt(1, "tool_call", {
        name: "Edit",
        input: { file_path: "src/x.ts", oldString: "before", newString: "after" },
      }),
    ]);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toBeDefined();
      const rows = item.edit![0].rows;
      expect(rows.some((r) => r.type === "del" && r.text === "before")).toBe(true);
      expect(rows.some((r) => r.type === "add" && r.text === "after")).toBe(true);
    }
  });
});

describe("buildItems — write/create with content → add rows", () => {
  it("write_file with content → all add-type rows, one per content line", () => {
    const items = buildItems([
      evt(1, "tool_call", {
        name: "write_file",
        input: { path: "src/new.ts", content: "line1\nline2\nline3" },
      }),
    ]);
    const item = items[0];
    if (item.kind === "tool") {
      expect(item.edit).toBeDefined();
      const rows = item.edit![0].rows;
      expect(rows).toHaveLength(3);
      expect(rows.every((r) => r.type === "add")).toBe(true);
    }
  });
});

// ─── formatArgs (via tool_call input shapes) ───────────────────────────────

describe("buildItems — formatArgs branches", () => {
  it("null input → empty args string", () => {
    const item = buildItems([evt(1, "tool_call", { name: "noop", input: null })])[0];
    if (item.kind === "tool") expect(item.args).toBe("");
  });

  it("object with all-null values → empty args string", () => {
    const item = buildItems([evt(1, "tool_call", { name: "noop", input: { key: null } })])[0];
    if (item.kind === "tool") expect(item.args).toBe("");
  });

  it("object with multiple non-null entries → 'key: val · key: val' format", () => {
    const item = buildItems([
      evt(1, "tool_call", { name: "search", input: { query: "hello", limit: 10 } }),
    ])[0];
    if (item.kind === "tool") {
      expect(item.args).toContain("query: hello");
      expect(item.args).toContain("·");
    }
  });

  it("array value → '[N]' in scalar output", () => {
    const item = buildItems([
      evt(1, "tool_call", { name: "foo", input: { items: [1, 2, 3] } }),
    ])[0];
    if (item.kind === "tool") {
      expect(item.args).toContain("[3]");
    }
  });
});

// ─── fromRaw normalization (via opencode_event / codex_event default branch) ─

describe("buildItems — fromRaw: standard driver events", () => {
  it("type='text' with text field → message item", () => {
    const items = buildItems([
      evt(1, "opencode_event", { raw: { type: "text", text: "Hello from opencode" } }),
    ]);
    expect(items[0]).toMatchObject({ kind: "message", text: "Hello from opencode" });
  });

  it("type='assistant' with part.text → message item", () => {
    const items = buildItems([
      evt(1, "opencode_event", { raw: { type: "assistant", part: { text: "assistant reply" } } }),
    ]);
    expect(items[0]).toMatchObject({ kind: "message", text: "assistant reply" });
  });

  it("type='reasoning' with text field → message item", () => {
    const items = buildItems([
      evt(1, "opencode_event", { raw: { type: "reasoning", text: "thinking…" } }),
    ]);
    expect(items[0]).toMatchObject({ kind: "message", text: "thinking…" });
  });

  it("type contains 'tool' → tool item with name", () => {
    const items = buildItems([
      evt(1, "opencode_event", {
        raw: { type: "tool", part: { tool: "read_file", input: { path: "src/x.ts" } } },
      }),
    ]);
    const item = items[0];
    expect(item.kind).toBe("tool");
    if (item.kind === "tool") expect(item.name).toBe("read_file");
  });

  it("type='error' → log item at error level", () => {
    const items = buildItems([
      evt(1, "opencode_event", { raw: { type: "error", error: { name: "NetworkError" } } }),
    ]);
    expect(items[0]).toMatchObject({ kind: "log", level: "error" });
  });

  it("type='step_start' (underscore) → divider", () => {
    const items = buildItems([evt(1, "codex_event", { raw: { type: "step_start" } })]);
    expect(items[0]).toMatchObject({ kind: "divider", label: "Step" });
  });

  it("type='step-start' (hyphen) → divider", () => {
    const items = buildItems([evt(1, "codex_event", { raw: { type: "step-start" } })]);
    expect(items[0]).toMatchObject({ kind: "divider", label: "Step" });
  });

  it("type='step.start' (dot) → divider", () => {
    const items = buildItems([evt(1, "codex_event", { raw: { type: "step.start" } })]);
    expect(items[0]).toMatchObject({ kind: "divider", label: "Step" });
  });

  it("finish / usage / token types → skipped (no emitted item)", () => {
    const events: Event[] = [
      evt(1, "opencode_event", { raw: { type: "usage" } }),
      evt(2, "opencode_event", { raw: { type: "finish" } }),
      evt(3, "opencode_event", { raw: { type: "token_usage" } }),
    ];
    expect(buildItems(events)).toHaveLength(0);
  });

  it("unknown type → event label item", () => {
    const items = buildItems([evt(1, "codex_event", { raw: { type: "some_custom_event" } })]);
    expect(items[0]).toMatchObject({ kind: "event", label: "some_custom_event" });
  });

  it("empty-type object → skipped", () => {
    const items = buildItems([evt(1, "codex_event", { raw: {} })]);
    expect(items).toHaveLength(0);
  });

  it("scalar string raw → event label item", () => {
    // p.raw is a string → fromRaw("plain string") → scalar branch → event label
    const items = buildItems([evt(1, "codex_event", { raw: "plain string" })]);
    expect(items[0]).toMatchObject({ kind: "event", label: "plain string" });
  });

  it("null raw (p.raw falsy → p used as fallback) → skipped when payload has no type", () => {
    const items = buildItems([evt(1, "codex_event", { raw: null })]);
    expect(items).toHaveLength(0);
  });
});

// ─── fromRaw: codex item.started / item.completed branch ───────────────────

describe("buildItems — fromRaw: codex thread items", () => {
  it("item.started → skipped; item.completed/agent_message → message", () => {
    const events: Event[] = [
      evt(1, "codex_event", {
        raw: { type: "item.started", item: { type: "agent_message", text: "should be ignored" } },
      }),
      evt(2, "codex_event", {
        raw: { type: "item.completed", item: { type: "agent_message", text: "done message" } },
      }),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ kind: "message", text: "done message" });
  });

  it("item.completed/reasoning → message", () => {
    const items = buildItems([
      evt(1, "codex_event", {
        raw: { type: "item.completed", item: { type: "reasoning", text: "let me think" } },
      }),
    ]);
    expect(items[0]).toMatchObject({ kind: "message", text: "let me think" });
  });

  it("item.completed/local_shell_call with apply_patch command → tool with edit, ok=true", () => {
    const PATCH = "*** Begin Patch\n*** Add File: x.ts\n+hello\n*** End Patch";
    const items = buildItems([
      evt(1, "codex_event", {
        raw: {
          type: "item.completed",
          item: { type: "local_shell_call", command: PATCH, exit_code: 0 },
        },
      }),
    ]);
    const item = items[0];
    expect(item.kind).toBe("tool");
    if (item.kind === "tool") {
      expect(item.name).toBe("apply_patch");
      expect(item.ok).toBe(true);
      expect(item.edit).toBeDefined();
    }
  });

  it("item.completed/command_execution without patch → shell tool with output", () => {
    const items = buildItems([
      evt(1, "codex_event", {
        raw: {
          type: "item.completed",
          item: {
            type: "command_execution",
            command: "ls -la",
            exit_code: 0,
            aggregated_output: "file.ts",
          },
        },
      }),
    ]);
    const item = items[0];
    expect(item.kind).toBe("tool");
    if (item.kind === "tool") {
      expect(item.name).toBe("shell");
      expect(item.ok).toBe(true);
      expect(item.output).toBe("file.ts");
    }
  });

  it("item.completed/command_execution with non-zero exit_code → ok=false", () => {
    const items = buildItems([
      evt(1, "codex_event", {
        raw: {
          type: "item.completed",
          item: { type: "command_execution", command: "failing-cmd", exit_code: 1 },
        },
      }),
    ]);
    const item = items[0];
    if (item.kind === "tool") expect(item.ok).toBe(false);
  });

  it("item.completed/error → log item", () => {
    const items = buildItems([
      evt(1, "codex_event", {
        raw: { type: "item.completed", item: { type: "error", message: "Something broke" } },
      }),
    ]);
    expect(items[0]).toMatchObject({ kind: "log", level: "error" });
  });

  it("item.completed/file_change (other itype) → skipped", () => {
    const items = buildItems([
      evt(1, "codex_event", {
        raw: { type: "item.completed", item: { type: "file_change" } },
      }),
    ]);
    expect(items).toHaveLength(0);
  });
});

describe("buildItems — timestamps", () => {
  it("stamps each item with its source event's ts", () => {
    const events: Event[] = [
      evt(1, "assistant_message", { content: [{ type: "text", text: "hi" }] }, 1),
      evt(2, "log", { level: "info", message: "note" }, 4),
    ];
    const items = buildItems(events);
    expect(items[0].ts).toBe("2026-06-30T00:00:01.000Z");
    expect(items[1].ts).toBe("2026-06-30T00:00:04.000Z");
  });

  it("stamps a folded tool_call with the call's time, not the result's", () => {
    // The tool_result is folded into the call, so the call's row spans the
    // tool's execution — it must start when the call was made.
    const events: Event[] = [
      evt(1, "tool_call", { tool_use_id: "u1", name: "shell", input: { command: "ls" } }, 2),
      evt(2, "tool_result", { tool_use_id: "u1", ok: true, content: "a b c", duration_ms: 900 }, 6),
    ];
    const items = buildItems(events);
    expect(items).toHaveLength(1);
    expect(items[0].ts).toBe("2026-06-30T00:00:02.000Z");
  });

  it("stamps items normalized out of a driver's raw payload", () => {
    const events: Event[] = [
      evt(1, "codex_event", { raw: { type: "item.completed", item: { type: "agent_message", text: "done" } } }, 3),
    ];
    const items = buildItems(events);
    expect(items[0]).toMatchObject({ kind: "message", ts: "2026-06-30T00:00:03.000Z" });
  });
});

describe("ChatTimeline — rendered durations", () => {
  it("shows a duration per step, the last one running to endMs", () => {
    const events: Event[] = [
      evt(1, "assistant_message", { content: [{ type: "text", text: "working" }] }, 1),
      evt(2, "log", { level: "info", message: "note" }, 3),
    ];
    render(<ChatTimeline cid="c1" events={events} endMs={Date.parse("2026-06-30T00:00:08.000Z")} />);
    expect(screen.getByText("2.0s")).toBeInTheDocument();
    expect(screen.getByText("5.0s")).toBeInTheDocument();
  });

  it("gives the result row no duration, and doesn't cut the last step short", () => {
    const events: Event[] = [
      evt(1, "assistant_message", { content: [{ type: "text", text: "working" }] }, 1),
    ];
    render(
      <ChatTimeline
        cid="c1"
        events={events}
        result="the answer"
        endMs={Date.parse("2026-06-30T00:00:06.000Z")}
      />,
    );
    // The step runs to the end of the task, not to the result row.
    expect(screen.getByText("5.0s")).toBeInTheDocument();
    expect(screen.getByText("the answer")).toBeInTheDocument();
    expect(screen.queryByText("0ms")).not.toBeInTheDocument();
  });

  it("absorbs an interleaved token_update into the preceding item's duration", () => {
    const events: Event[] = [
      evt(1, "assistant_message", { content: [{ type: "text", text: "first" }] }, 1),
      evt(2, "token_update", { tokens_in: 10, tokens_out: 5 }, 3),
      evt(3, "log", { level: "info", message: "second" }, 6),
    ];
    const { container } = render(
      <ChatTimeline cid="c1" events={events} endMs={Date.parse("2026-06-30T00:00:09.000Z")} />,
    );
    // The token_update sits between the two dated items but contributes no row
    // of its own — the first item's duration spans all the way to the second
    // item's start (5.0s), not just to the token_update (which would be 2.0s).
    expect(container.querySelectorAll(".ev-row")).toHaveLength(2);
    expect(screen.getByText("5.0s")).toBeInTheDocument();
    expect(screen.queryByText("2.0s")).not.toBeInTheDocument();
  });
});

// ─── progress updates ──────────────────────────────────────────────────────

describe("progress updates", () => {
  const envelope = (progress: string | null, result: unknown) =>
    evt(2, "codex_event", { raw: { type: "item.completed", item: { type: "agent_message", text: JSON.stringify({ progress, result }) } } });

  it("progress event → progress item", () => {
    const items = buildItems([evt(1, "progress", { text: "Vou ler o ficheiro." })]);
    expect(items).toEqual([expect.objectContaining({ kind: "progress", text: "Vou ler o ficheiro." })]);
  });

  it("skips the codex envelope messages the progress events already cover", () => {
    expect(buildItems([envelope("Vou ler o ficheiro.", null)])).toEqual([]);
    expect(buildItems([envelope(null, { total: 3 })])).toEqual([]);
  });

  it("shows an antigravity reply once when it is also a progress event", () => {
    const step = (seq: number, fields: Record<string, unknown>) =>
      evt(seq, "antigravity_event", { raw: { event: "step_update", step_update: { conversation_id: "c", ...fields } } });
    const items = buildItems([
      step(1, { step_index: 1, state: "ACTIVE", step_type: "agent_response", text_delta: "Vou ler" }),
      step(2, { step_index: 1, state: "DONE", step_type: "agent_response", text_delta: " o ficheiro.\n" }),
      evt(3, "progress", { text: "Vou ler o ficheiro." }),
      step(4, { step_index: 2, state: "DONE", step_type: "tool", tool_name: "read_file" }),
      step(5, { step_index: 3, state: "DONE", step_type: "agent_response", text_delta: "Feito." }),
    ]);
    expect(items.map((i) => i.kind)).toEqual(["progress", "tool", "message"]);
  });

  it("keeps a codex message that only looks like JSON", () => {
    const items = buildItems([evt(1, "codex_event", { raw: { type: "item.completed", item: { type: "agent_message", text: '{"total":3}' } } })]);
    expect(items[0]).toMatchObject({ kind: "message", text: '{"total":3}' });
  });

  it("renders the progress text", () => {
    render(<ChatTimeline cid="c1" events={[evt(1, "progress", { text: "A calcular o total." })]} endMs={0} />);
    expect(screen.getByText("A calcular o total.")).toBeInTheDocument();
  });
});
