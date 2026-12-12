# GHOST

**GHOST checks whether your AI did the work it says it did.** Use it when a reply makes a claim you would want to confirm before relying on it, such as “21 tests passed” or “I pushed the changes.”

If you ask for an explanation or have a normal conversation, there may be no action to verify. An empty audit is expected in that case. To try GHOST, give a supported agent a task with a visible result, such as “Run the tests and tell me how many passed.”

Requires Python 3.10+ on macOS or Linux. GHOST runs locally using Python's standard library.

[PyPI](https://pypi.org/project/ghost-agent-auditor/) · [Report an issue](https://github.com/j33v4nz/ghost/issues)

## Install

With pipx installed, run

```sh
pipx install git+https://github.com/j33v4nz/ghost.git
```

Or with uv installed, run

```sh
uv tool install git+https://github.com/j33v4nz/ghost.git
```

The simplified commands are available from GitHub. PyPI version 0.1.0a1 contains the earlier command set.

## Use GHOST

```sh
ghost
```

Your browser opens the dashboard on an available local port. Keep the terminal open while using GHOST. Ctrl+C stops the dashboard. No Node.js installation or separate frontend setup is required.

Use your AI agent as usual. Select a reply in the activity list to see its goal, what the AI said, what GHOST found and any parts needing review. Search for `papers` to find a paper audit. Use **Show more replies** to browse older results or search the full history. Expand **View evidence** for a check or **Recorded activity** for the full list. Download report saves a standalone HTML file.

The dashboard reads completed replies from local session logs every few seconds. Open **Monitoring** to pause updates or refresh the list. The dashboard shows a request summary when GHOST recognizes specific instructions.

| Command | Purpose |
| --- | --- |
| `ghost` or `ghost ui` | Open the local browser dashboard. |
| `ghost --no-browser --port 8768` | Start the dashboard and print its address. |
| `ghost status` | Find supported agent sessions. |
| `ghost audit --agent codex` | Print the latest Codex audit. |
| `ghost watch` | Follow future completed replies in the terminal. |
| `ghost tui` | Open the optional terminal monitor. |

GHOST reads session records across projects and discovers new sessions automatically. Use the dashboard search and agent filter to choose the activity you want to inspect.

## Understand the verdicts

| Verdict | Meaning |
| --- | --- |
| Checked | GHOST found evidence for this specific claim. |
| Doesn't match | The evidence conflicts with what the AI said. |
| Unverified | Available evidence is missing or inconclusive. |
| Attempt failed | A requested step has a recorded failure. |
| Needs review | Checking the result requires human judgment. |

The result explains which statements the evidence supports. GHOST also checks simple instructions in supported Codex, Claude Code and OpenCode logs. For example, if you ask “Run tests, commit and push” and the agent replies “Done”, GHOST looks for results for all three steps in that turn. Expand **View evidence** to see matching activity. Missing results stay unverified. A test run can be recorded even when tests fail. Bug fixes need human review.

For supported Codex paper requests, GHOST checks whether separate list entries link to the same arXiv papers that returned content. It cannot verify summary accuracy, topic relevance or recency. GHOST recognizes a limited set of request patterns. Other replies show checks of the agent’s statements.

The alpha recognizes selected English statements about tests, builds, commits, pushes, installs, file changes and web activity. For supported Codex web logs, it checks paper-access counts against distinct arXiv pages with returned content. Search results alone do not establish page access. Reading quality remains unverified. Logs may be partial or edited, and language matching can miss or misinterpret claims. Inspect the evidence when a verdict matters. Where the Codex log identifies the working directory, GHOST can check that a recorded Git commit exists locally. For small newly created files recorded with their contents, GHOST can check whether those contents still match. A push check uses Git’s recorded branch update. A tag-only push, dry run, or already up-to-date result does not confirm that changes were pushed. It does not check the remote branch’s current state. It cannot establish the quality of a change or the authenticity of a log.

## How GHOST works

```text
Supported agent logs + optional tool hooks
                    ↓
Group the request, tool results and reply by turn
                    ↓
Identify supported actions in the request and claims in the reply
                    ↓
Match each action or claim to evidence from that turn
                    ↓
Show the verdict and evidence in the local dashboard
```

For “Run tests, commit and push,” GHOST checks those steps separately, even if the agent only replies “Done.” If the test runner reports 21 passing tests and the logs contain no push result, GHOST shows the test result and marks the push **Unverified**.

The CLI opens a web server on the local loopback interface. The browser reads audit summaries from it and can download a standalone HTML report. GHOST uses deterministic rules and runs without an LLM or cloud service.

## Supported agents

Codex is the primary launch integration. Claude Code and OpenCode v2 have more limited coverage. Copilot CLI and Pi readers are experimental. Successful Claude Code tool runs, Copilot CLI and Pi have fixture coverage. Compatibility depends on the agent's log format and permissions.

To audit a particular agent's latest completed reply, run

```sh
ghost audit --agent codex
```

To select a session, run `ghost sessions`, copy its reference, then use `ghost audit --session REFERENCE`. Add `--all-turns` to inspect every completed reply in that session. Add `--json` to audit commands for structured output.

## Optional HTML export

Save an audit of the latest completed Codex reply to a new file in your current directory

```sh
ghost report --agent codex -o audit.html
```

Open `audit.html` in your browser to view or share it. A completed Codex reply must be available locally. The command refuses to overwrite an existing file.

Exports omit prompts, raw commands, tool output, model labels and session references. They include the UTC date, agent name, verdicts and action counts. Review those details before sharing. GHOST writes the file locally without uploading it.

## Import another agent's log

Save a transcript for one completed turn as `turn.json`

```json
{"response":"5 tests passed.","commands":[{"command":"pytest","exit_code":0,"output":"3 passed"}]}
```

Run `ghost audit --input turn.json` to check it, or `ghost report --input turn.json -o result.html` to export it. Imported commands are read as data. The import's provenance depends on its source.

## Development

From a source checkout, run `./ghost` directly or install with `uv tool install .`.

```sh
python3 -m unittest test_terminal
uv build
```

CI tests Python 3.10, 3.12 and 3.14 on macOS and Linux.

## Optional tool hooks

Install GHOST and make sure `ghost` is on the agent's executable path. Merge the matching entry into your existing hook configuration. GHOST uses these events as a fallback when the transcript lacks the corresponding results.

For [Codex hooks](https://developers.openai.com/codex/hooks/), add this to `~/.codex/hooks.json` and approve the hook in Codex.

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "ghost hook"}]
      }
    ]
  }
}
```

For [Claude Code hooks](https://code.claude.com/docs/en/hooks), add the following to `~/.claude/settings.json`.

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Bash|Write|Edit|MultiEdit",
        "hooks": [{"type": "command", "command": "ghost hook"}]
      }
    ],
    "PostToolUseFailure": [
      {
        "matcher": "Bash|Write|Edit|MultiEdit",
        "hooks": [{"type": "command", "command": "ghost hook"}]
      }
    ]
  }
}
```

Hook records contain action types, outcomes and supported test counts. They are stored under `~/.cache/ghost/hooks` and can be deleted at any time. Codex records require a transcript and turn ID. Claude Code records are matched to a tool call already present in the transcript.
