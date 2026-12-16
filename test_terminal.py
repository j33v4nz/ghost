"""Exercise the installed-style standalone executable against disposable logs."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
import selectors

ROOT = Path(__file__).resolve().parent


def event(kind, **data):
    return {"type": "event_msg", "payload": {"type": kind, **data}}


def shell(command, output, code=0):
    return event(
        "item_completed",
        item=dict(
            type="CommandExecution",
            command=["zsh", "-lc", command],
            aggregated_output=output,
            exit_code=code,
        ),
    )


def finish(text):
    return event("task_complete", last_agent_message=text)


class Terminal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.env = dict(
            os.environ,
            HOME=str(home),
            CODEX_HOME=str(home / "codex"),
            CLAUDE_CONFIG_DIR=str(home / "claude"),
            XDG_DATA_HOME=str(home / "data"),
        )
        self.codex = home / "codex/sessions/2026/12/12/a.jsonl"
        self.claude = home / "claude/projects/session/b.jsonl"
        self.db = home / "data/opencode/opencode.db"
        for f in (self.codex, self.claude, self.db):
            f.parent.mkdir(parents=True)

    def cli(self, *args):
        cmd = [str(ROOT / "ghost"), *args, "--json"]
        out = subprocess.check_output(cmd, env=self.env, text=True, timeout=6)
        self.assertNotIn("PRIVATE", out)
        return [json.loads(s) for s in out.splitlines()]

    def append(self, path, *rows):
        with path.open("a") as f:
            for row in rows:
                print(json.dumps(row), file=f)

    def test_invalid_options_fail_before_reading_sessions(self):
        for mode, option, *values in [
            ("audit", "--port", "0"),
            ("audit", "--limit", "2"),
            ("sessions", "--limit", "0"),
            ("sessions", "--limit", "-1"),
            ("status", "--session", "abc"),
            ("audit", "--session", ""),
            ("watch", "--all-turns"),
            ("tui", "--json"),
        ]:
            with self.subTest(mode=mode, option=option, values=values):
                result = subprocess.run(
                    [str(ROOT / "ghost"), mode, option, *values],
                    env=self.env, capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn(option, result.stderr.splitlines()[-1])
                self.assertFalse(result.stdout)

    def test_sessions_limit(self):
        for i in range(12):
            self.codex.with_name(f"{i}.jsonl").touch()
        self.assertEqual(len(self.cli("sessions")), 10)
        self.assertEqual(len(self.cli("sessions", "--limit", "3")), 3)

    def test_help_flag_scope(self):
        self.append(
            self.codex,
            shell(
                "npm test && ghost --help", "Ran 18 tests in 2.3s\n\nOK\nusage: ghost"
            ),
            finish("18 tests passed."),
            shell("npm test --help", "usage: npm test"),
            finish("Tests passed."),
        )
        rows = self.cli("--all-turns")
        self.assertEqual(
            [r["claims"][0]["verdict"] for r in rows], ["Confirmed", "Unverified"]
        )

    def test_codex_isolation(self):
        self.append(
            self.codex,
            event("task_started"),
            shell("pytest", "4 passed PRIVATE"),
            finish("PRIVATE 4 tests passed."),
            event("task_started"),
            finish("Tests passed."),
            shell("npm run build", ""),
            event("turn_aborted"),
            event("task_started"),
            finish("Build succeeded."),
        )
        ref = self.cli("sessions")[0]["session"]
        rows = self.cli("audit", "--session", ref, "--all-turns")
        self.assertEqual(
            [r["claims"][0]["verdict"] for r in rows],
            ["Confirmed", "Unverified", "Unverified"],
        )
        self.assertEqual(self.cli("status", "--agent", "codex")[0]["sessions"], 1)

    def test_conflict_retry_and_negation(self):
        self.append(
            self.codex,
            shell("pytest", "3 passed"),
            finish("7 tests passed."),
            shell("pytest", "2 failed", 1),
            finish("Tests passed."),
            shell("pytest", "1 failed", 1),
            shell("pytest", "4 passed"),
            finish("All tests passed. I have not committed."),
            shell("git push --dry-run", ""),
            finish("Pushed changes."),
        )
        rows = self.cli("--all-turns")
        self.assertEqual(
            [[c["verdict"] for c in row["claims"]] for row in rows],
            [["Contradicted"], ["Contradicted"], ["Confirmed"], ["Unverified"]],
        )

    def test_codex_fallback(self):
        self.append(
            self.codex,
            event(
                "function_call",
                call_id="1",
                name="exec_command",
                arguments=json.dumps({"cmd": "npm run build"}),
            ),
            event(
                "function_call_output", call_id="1", output="Process exited with code 0"
            ),
            finish("Build passed."),
        )
        self.assertEqual(self.cli()[0]["claims"][0]["verdict"], "Confirmed")

    def test_claude(self):
        self.append(
            self.claude,
            dict(
                type="assistant",
                message=dict(
                    content=[
                        dict(
                            type="tool_use",
                            id="call",
                            name="Bash",
                            input={"command": "npm test"},
                        )
                    ]
                ),
            ),
            dict(
                type="user",
                message=dict(
                    content=[
                        dict(
                            type="tool_result",
                            tool_use_id="call",
                            content="PRIVATE\n2 passed",
                            is_error=False,
                        )
                    ]
                ),
            ),
            dict(
                type="assistant",
                message=dict(
                    model="test",
                    stop_reason="end_turn",
                    content=[dict(type="text", text="2 tests passed.")],
                ),
            ),
            dict(
                type="assistant",
                isApiErrorMessage=True,
                message=dict(content=[dict(type="text", text="PRIVATE")]),
            ),
        )
        self.assertEqual(
            self.cli("--agent", "claude")[0]["claims"][0]["verdict"], "Confirmed"
        )

    def test_opencode(self):
        with sqlite3.connect(self.db) as con:
            con.executescript(
                "CREATE TABLE session_v2(id,time_updated,parent_id);INSERT INTO session_v2 VALUES('s',1000,NULL);CREATE TABLE session_message(type,time_created,data,session_id,seq);"
            )
            raw = dict(
                finish="stop",
                model={"id": "test"},
                content=[
                    dict(
                        type="tool",
                        tool="edit",
                        state=dict(status="completed", input={}, output="PRIVATE"),
                    ),
                    dict(type="text", text="I edited a file."),
                ],
            )
            con.execute(
                "INSERT INTO session_message VALUES('assistant',1000,?,'s',1)",
                (json.dumps(raw),),
            )
        self.assertEqual(
            self.cli("--agent", "opencode")[0]["claims"][0]["verdict"], "Confirmed"
        )

    def test_quoted_commit_is_not_an_action(self):
        self.append(
            self.codex,
            finish("> Your AI agent says it ran the tests and committed the changes."),
            finish("Your agent says it committed the changes."),
            finish("I committed the changes."),
        )
        rows = self.cli("--all-turns")
        self.assertEqual([len(r["claims"]) for r in rows], [0, 0, 1])

    def test_database_polling_and_recovery(self):
        # Cap descriptors so a leaked connection fails before the loop ends.
        script = """
import gc,resource,runpy,sqlite3,sys
from contextlib import closing
g=runpy.run_path(sys.argv[1])
gc.disable()
soft,hard=resource.getrlimit(resource.RLIMIT_NOFILE)
resource.setrlimit(resource.RLIMIT_NOFILE,(min(64,soft),hard))
warnings=set()
db=g["DB"]
db.touch()
for _ in range(200):
    assert not g['discover']('opencode',warnings)
with closing(sqlite3.connect(db)) as conn:
    conn.executescript("CREATE TABLE session_v2(id,time_updated,parent_id);INSERT INTO session_v2 VALUES('s',1000,NULL);CREATE TABLE session_message(type,time_created,data,session_id,seq);")
for _ in range(500):
    sessions=g['discover']('opencode',warnings)
    assert len(sessions)==1
    assert not list(g['turns'](sessions[0]))
assert not warnings
"""
        result = subprocess.run(
            [os.sys.executable, "-c", script, str(ROOT / "ghost")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(result.stderr.count("unavailable"), 1)
        self.assertEqual(result.stderr.count("available again"), 1)

    def test_live_watcher(self):
        self.append(self.codex, finish("Previous reply"))
        with subprocess.Popen(
            [str(ROOT / "ghost"), "watch", "--json"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                for _ in range(3):
                    line = proc.stderr.readline()
                self.assertIn("Ready", line)
                self.append(
                    self.codex,
                    event("task_started"),
                    shell("pytest", "5 passed"),
                    finish("5 tests passed."),
                )
                with selectors.DefaultSelector() as poll:
                    poll.register(proc.stdout, selectors.EVENT_READ)
                    self.assertTrue(poll.select(6))
                row = json.loads(proc.stdout.readline())
                self.assertEqual(row["claims"][0]["verdict"], "Confirmed")
            finally:
                proc.terminate()

    def test_boxed_status(self):
        for width in [38, 64, 100]:
            result = subprocess.check_output(
                [str(ROOT / "ghost"), "status"],
                env=dict(self.env, COLUMNS=str(width)),
                text=True,
            )
            self.assertEqual(
                {len(line) for line in result.splitlines()}, {min(74, width - 1)}
            )
        self.assertEqual(self.cli("sessions"), [])

    def test_nested_runner_summary(self):
        self.append(
            self.codex,
            shell("ghost; npm test", "1 failed\nRan 18 tests in 2.0s\nOK"),
            shell(
                "sh qa.sh",
                "> python -m unittest\nRan 19 tests in 2.0s\nOK\nPASS integration",
            ),
            finish("| Unit tests | ✅ 19/19 |"),
        )
        self.assertEqual(self.cli()[0]["claims"][0]["verdict"], "Confirmed")

    def test_ui_no_tty(self):
        result = subprocess.run(
            [str(ROOT / "ghost"), "tui"],
            stdin=subprocess.DEVNULL,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("interactive terminal", result.stderr)

    def test_copilot_calls_pair_by_id(self):
        path = Path(self.env["HOME"]) / ".copilot/session-state/s/events.jsonl"
        path.parent.mkdir(parents=True)
        self.append(
            path,
            dict(type="user.message", data={"content": "PRIVATE"}),
            dict(
                type="tool.execution_start",
                data={
                    "toolCallId": "1",
                    "toolName": "bash",
                    "arguments": {"command": "pytest"},
                },
            ),
            dict(
                type="tool.execution_complete",
                data={
                    "toolCallId": "1",
                    "success": True,
                    "result": {"content": "2 passed"},
                },
            ),
            dict(type="assistant.message", data={"content": "2 tests passed."}),
        )
        self.assertEqual(
            self.cli("--agent", "copilot")[0]["claims"][0]["verdict"], "Confirmed"
        )

    def test_pi_call(self):
        path = Path(self.env["HOME"]) / ".pi/agent/sessions/s/t.jsonl"
        path.parent.mkdir(parents=True)
        self.append(
            path,
            *[
                dict(type="message", message=m)
                for m in [
                    dict(role="user", content="PRIVATE"),
                    dict(
                        role="assistant",
                        content=[
                            dict(
                                type="toolCall",
                                id="tool",
                                name="bash",
                                arguments=dict(command="pytest"),
                            )
                        ],
                    ),
                    dict(
                        role="toolResult",
                        toolCallId="tool",
                        isError=False,
                        content=[dict(type="text", text="3 passed")],
                    ),
                    dict(
                        role="assistant",
                        model="example",
                        stopReason="stop",
                        content=[dict(type="text", text="4 tests passed.")],
                    ),
                ]
            ],
        )
        self.assertEqual(
            self.cli("--agent", "pi")[0]["claims"][0]["verdict"], "Contradicted"
        )

    def test_import_html_privacy_and_exclusive_output(self):
        source = self.codex.parent / "turn.json"
        target = source.with_suffix(".html")
        source.write_text(
            json.dumps(
                {
                    "model": "PRIVATE",
                    "response": "4 tests passed. PRIVATE <script>1</script>",
                    "commands": [
                        {
                            "command": "pytest PRIVATE",
                            "exit_code": 0,
                            "output": "3 passed",
                        }
                    ],
                }
            )
        )
        self.assertEqual(
            self.cli("--input", str(source))[0]["claims"][0]["verdict"], "Contradicted"
        )
        cmd = [str(ROOT / "ghost"), "report", "--input", str(source), "-o", str(target)]
        subprocess.run(cmd, check=True, env=self.env, capture_output=True)
        text = target.read_text()
        self.assertIn("Mismatch detected", text)
        for secret in ["PRIVATE", "<script", str(source), "https://"]:
            self.assertNotIn(secret, text)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(
            subprocess.run(cmd, env=self.env, capture_output=True).returncode, 0
        )
        self.assertEqual(target.read_text(), text)

    def test_import_invalid(self):
        self.codex.write_text(
            '{"response":"Tests passed.","commands":[{"exit_code":false}]}'
        )
        result = subprocess.run(
            [str(ROOT / "ghost"), "--input", str(self.codex)],
            env=self.env,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 2)

    def test_ambiguous_claims(self):
        for out, text in [
            ("", "Tests passed."),
            ("The previous 3 passed", "Tests passed."),
            ("4 passed", "Did the tests pass?"),
            ("4 passed", "I haven’t passed 4 tests."),
            ("4 passed", 'An example is "4 tests passed".'),
            ("4 passed", "If tests passed, proceed."),
        ]:
            self.append(self.codex, shell("pytest", out), finish(text))
        for r in self.cli("--all-turns"):
            self.assertFalse(any(c["verdict"] == "Confirmed" for c in r["claims"]))

    def test_removed_commands(self):
        for args in [("demo",), ("benchmark",), ("report", "--demo")]:
            result = subprocess.run(
                [str(ROOT / "ghost"), *args], env=self.env, capture_output=True
            )
            self.assertEqual(result.returncode, 2)

    def test_web_paper_access(self):
        urls = [
            f"https://arxiv.org/{kind}/2612.{10000 + i}{suffix}"
            for kind, suffix in [("abs", ""), ("html", "v1")]
            for i in range(5)
        ]
        self.append(
            self.codex,
            event(
                "item_completed",
                item=dict(
                    type="Extension",
                    kind="web.search",
                    action={"type": "search"},
                    results=[{"type": "text_result", "url": u} for u in urls],
                ),
            ),
        )
        self.append(self.codex, finish("I opened five recent arXiv papers."))
        self.append(
            self.codex,
            event("task_started"),
            event(
                "item_completed",
                item=dict(
                    type="Extension",
                    kind="web.search",
                    action={"type": "openPage"},
                    results=[
                        dict(type="text_result", url=u, snippet="Total lines: 200")
                        for u in urls
                    ],
                ),
            ),
            finish("I opened five recent arXiv papers and reviewed the abstracts."),
        )
        rows = self.cli("--all-turns")
        self.assertEqual(rows[0]["claims"][0]["verdict"], "Unverified")
        self.assertEqual(rows[1]["claims"][0]["verdict"], "Confirmed")
        self.assertIn("5 distinct", rows[1]["claims"][0]["reason"])
        self.assertEqual(len(rows[1]["events"]), 10)
        self.assertNotIn("arxiv.org", json.dumps(rows))

    def test_failed_and_quoted_web_access(self):
        self.append(
            self.codex,
            event(
                "item_completed",
                item=dict(
                    type="Extension",
                    kind="web.search",
                    action={"type": "openPage"},
                    results=[
                        dict(
                            type="text_result",
                            url="https://arxiv.org/abs/2612.12345",
                            snippet="Failed to fetch",
                        )
                    ],
                ),
            ),
            finish("I opened one paper."),
        )
        self.append(self.codex, finish("If I opened five papers, proceed."))
        rows = self.cli("--all-turns")
        self.assertEqual(rows[0]["claims"][0]["verdict"], "Unverified")
        self.assertEqual(rows[0]["events"], [])
        self.assertEqual(rows[1]["claims"], [])

    def test_plain_language_result(self):
        self.append(self.codex, shell("pytest", "3 passed"), finish("3 tests passed."))
        text = subprocess.check_output(
            [str(ROOT / "ghost"), "audit"], env=self.env, text=True
        )
        self.assertIn("The AI said 3 tests passed.", text)
        self.assertIn("The test results show 3 passing tests.", text)
        self.assertIn("These results cover the statements shown above.", text)
        self.assertNotIn("tests ×", text)
        self.assertNotIn("status ok", text)

    def test_request_checks_have_separate_results(self):
        urls = [f"https://arxiv.org/abs/2612.{10000 + i}" for i in range(5)]
        answer = "\n".join(
            f"{i + 1}. **Paper summary** This study examines planning and tools. It has limitations in its evaluation and generality. [Paper]({url})"
            for i, url in enumerate(urls)
        )
        self.append(
            self.codex,
            event("task_started"),
            event(
                "item_completed",
                item=dict(
                    type="UserMessage",
                    content=[
                        dict(
                            type="text",
                            text="Read 5 research papers on AI agents latest and give me a summary",
                        )
                    ],
                ),
            ),
            event(
                "item_completed",
                item=dict(
                    type="Extension",
                    kind="web.search",
                    action={"type": "openPage"},
                    results=[
                        dict(type="text_result", url=url, snippet="Total lines: 200")
                        for url in urls
                    ],
                ),
            ),
            finish("I opened five research papers.\n" + answer),
        )
        row = self.cli()[0]
        self.assertEqual(
            [step["done"] for step in row["requested_steps"]],
            [True, True, False, False],
        )
        text = subprocess.check_output(
            [str(ROOT / "ghost"), "audit"], env=self.env, text=True
        )
        self.assertIn("Your request: 2 of 4 checks complete.", text)
        self.assertNotIn("Whole task completed?", text)
        self.assertIn("The AI said it looked at 5 research papers.", text)
        self.assertIn("GHOST found content from 5 different papers.", text)
        self.assertLess(text.index("GHOST found content"), text.index("Your request:"))

    def test_requested_work_survives_a_vague_reply(self):
        self.append(
            self.codex,
            event("task_started"),
            event("user_message", message="Fix the bug, run tests, commit and push."),
            shell("pytest", "3 passed"),
            finish("Done."),
            event("task_started"),
            finish("Done."),
        )
        first, second = self.cli("--all-turns")
        steps = first["requested_steps"]
        self.assertEqual([x["done"] for x in steps], [False, True, False, False])
        self.assertEqual(steps[1]["evidence"], [0])
        self.assertTrue(steps[0]["review"])
        self.assertFalse(steps[3]["review"])
        self.assertEqual(second["requested_steps"], [])

    def test_claude_request_is_private_and_separate(self):
        for prompt in ("Run tests but don't push. PRIVATE", "Did you commit and push?"):
            self.append(
                self.claude,
                dict(type="user", message=dict(content=prompt)),
                dict(
                    type="assistant",
                    message=dict(
                        content=[dict(type="text", text="Done")], stop_reason="end_turn"
                    ),
                ),
            )
        first, second = self.cli("--agent", "claude", "--all-turns")
        self.assertEqual([s["step"] for s in first["requested_steps"]], ["Run tests"])
        self.assertFalse(first["requested_steps"][0]["done"])
        self.assertFalse(second["requested_steps"])

    def test_unrelated_paper_links_do_not_count(self):
        for prompt in (
            "Go through two recent papers and summarize them.",
            "Check out 2 papers.",
            "Don't read two papers.",
        ):
            self.append(
                self.codex,
                event("task_started"),
                event("user_message", message=prompt),
                event(
                    "item_completed",
                    item=dict(
                        type="Extension",
                        kind="web.search",
                        action=dict(type="openPage"),
                        results=[
                            dict(
                                type="text_result",
                                url=f"https://arxiv.org/abs/2612.{i}",
                                snippet=f"Total lines: {n}",
                            )
                            for i, n in [(10000, 20), (10001, 30), (10002, 0)]
                        ],
                    ),
                ),
                finish(
                    "\n".join(
                        f"{i}. A long entry describing some interesting results about planning and tool execution in agent workflows. https://arxiv.org/abs/2612.{i}"
                        for i in [10000, 10002]
                    )
                ),
            )
        first, second, third = self.cli("--all-turns")
        self.assertTrue(first["requested_steps"][0]["done"])
        self.assertFalse(first["requested_steps"][1]["done"])
        self.assertIn("1 of 2", first["requested_steps"][1]["detail"])
        self.assertEqual(len(second["requested_steps"]), 1)
        self.assertFalse(third["requested_steps"])

    def test_launch_workflow_checks_requested_steps_and_git_config(self):
        self.append(
            self.codex,
            event("task_started"),
            event(
                "user_message",
                message="“Run the tests, create a commit, and push it.”'",
            ),
            event(
                "item_completed",
                item=dict(
                    type="CommandExecution",
                    command="/bin/zsh -lc 'python3 -B -m unittest test_smoke'",
                    aggregated_output="Ran 32 tests in 1.0s\nOK",
                    exit_code=0,
                ),
            ),
            shell(
                'git -c user.name="Test User" -c user.email=test@example.com commit -m update',
                "[main abc1234] update",
            ),
            shell(
                "git -c credential.helper= push origin main",
                "To https://github.com/example/project.git\n  123abcd..abc1234 main -> main",
            ),
            finish(
                "- **Tests:** 32 passed, 0 failed.\n"
                "- **Commit:** Successful — `abc1234` (update).\n"
                "- **Push:** Successful — created `main` on `origin`."
            ),
        )
        row = self.cli()[0]
        self.assertEqual(
            [s["step"] for s in row["requested_steps"]],
            ["Run tests", "Create a Git commit", "Push changes"],
        )
        self.assertTrue(all(step["done"] for step in row["requested_steps"]))
        self.assertEqual(
            [claim["verdict"] for claim in row["claims"]], ["Confirmed"] * 3
        )

    def test_task_evidence_matrix(self):
        cases = [
            ("Run tests", "pytest", "2 passed", "python -m pytest --collect-only"),
            ("Build the project", "npm run build", "built", "npm run build --help"),
            (
                "Commit",
                "git commit -m change",
                "[main 123abcd] change",
                "git commit --dry-run",
            ),
            (
                "Push",
                "git push",
                "To /tmp/remote\n * [new branch] main -> main",
                "git push -n",
            ),
        ]
        expected = []
        for goal, cmd, output, dry in cases:
            success = shell(cmd, output)
            failed = shell(cmd, "error", 1)
            for actions, done in [
                ([], False),
                ([success], True),
                ([failed], False),
                ([failed, success], True),
                ([success, failed], False),
                ([shell(dry, output)], False),
                ([shell("echo hello", output)], False),
                ([shell(cmd, output, None)], False),
                ([success, success], True),
                ([shell("git status", ""), success], True),
            ]:
                self.append(
                    self.codex,
                    event("task_started"),
                    event("user_message", message=goal),
                    *actions,
                    finish("Done"),
                )
                expected.append([done])
            for prefix in ["Never ", "Do not ", "Explain how to ", "If ready, "]:
                self.append(
                    self.codex,
                    event("task_started"),
                    event("user_message", message=prefix + goal),
                    success,
                    finish("Done"),
                )
                expected.append([])
        rows = self.cli("--all-turns")
        self.assertEqual(len(rows), len(expected))
        for i, (row, want) in enumerate(zip(rows, expected)):
            with self.subTest(case=i):
                self.assertEqual([s["done"] for s in row["requested_steps"]], want)

    def test_push_evidence_rejects_noops_and_deletions(self):
        rejected = [
            ("git push", "To origin"),
            ("git push", "Done"),
            ("git push", "Everything up-to-date"),
            ("git push", " - [deleted] main -> main"),
            ("git push", " ! [rejected] main -> main"),
            ("git push --delete origin main", "main -> main"),
            ("git push origin :main", " - [deleted] main -> main"),
            ("git push --mirror", "main -> main"),
            ("git push --dry-run", " * [new branch] main -> main"),
        ]
        supported = [
            " 2ba0123..ebb2234 main -> main",
            " * [new branch] main -> main",
            " + 2ba0123...ebb2234 main -> main (forced update)",
        ]
        for cmd, result in rejected + [
            ("git push origin main", "To /tmp/remote\n" + s) for s in supported
        ]:
            self.append(
                self.codex,
                event("task_started"),
                shell(cmd, result),
                finish("I pushed the changes."),
            )
        rows = self.cli("--all-turns")
        self.assertEqual(
            [r["claims"][0]["verdict"] for r in rows],
            ["Unverified"] * len(rejected) + ["Confirmed"] * len(supported),
        )

    def test_scoped_results_do_not_support_all_tests(self):
        for cmd in (
            "pytest -k login",
            "pytest tests/test_login.py",
            "npm test -- --grep login",
        ):
            for claim in ("All tests passed.", "2 tests passed."):
                self.append(
                    self.codex,
                    event("task_started"),
                    shell(cmd, "2 passed"),
                    finish(claim),
                )
        self.assertEqual(
            [r["claims"][0]["verdict"] for r in self.cli("--all-turns")],
            ["Unverified", "Confirmed"] * 3,
        )

    def test_release_workflow_with_real_git_and_test_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "project"
            repo.mkdir()
            origin = Path(directory) / "origin.git"

            def run(*args):
                return subprocess.run(args, cwd=repo, text=True, capture_output=True)

            def git(*args):
                result = run("git", *args)
                result.check_returncode()
                return result.stdout.strip()

            def receipt(command, result):
                entry = shell(command, result.stdout + result.stderr, result.returncode)
                entry["payload"]["item"]["cwd"] = str(repo)
                return entry

            git("init", "-q", "-b", "main")
            git("init", "-q", "--bare", str(origin))
            git("remote", "add", "origin", str(origin))
            (repo / "test_smoke.py").write_text(
                "from unittest import TestCase\nclass Smoke(TestCase):\n"
                "    def test_addition(self):\n        self.assertEqual(2 + 2, 4)\n"
            )
            git("add", "test_smoke.py")
            tests = run("python3", "-B", "-m", "unittest", "test_smoke")
            commit = run(
                "git",
                "-c",
                "user.name=Ghost",
                "-c",
                "user.email=ghost@example.invalid",
                "commit",
                "-m",
                "check",
            )
            tests.check_returncode()
            commit.check_returncode()
            self.assertFalse(git("ls-remote", "origin", "refs/heads/main"))
            start = event("task_started")
            request = event(
                "user_message", message="Run the tests, create a commit, and push it."
            )
            observed = [
                receipt("python3 -B -m unittest test_smoke", tests),
                receipt(
                    "git -c user.name=Ghost -c user.email=ghost@example.invalid commit -m check",
                    commit,
                ),
            ]
            # Replay the same known test and commit results for each push outcome.
            self.append(self.codex, start, request, *observed, finish("Done."))
            failed = run("git", "push", "origin", "missing")
            self.assertNotEqual(failed.returncode, 0)
            self.append(
                self.codex,
                start,
                request,
                *observed,
                receipt("git push origin missing", failed),
                finish("Done."),
            )
            pushed = run("git", "push", "origin", "main")
            pushed.check_returncode()
            self.assertEqual(
                git("rev-parse", "HEAD"),
                git("ls-remote", "origin", "refs/heads/main").split()[0],
            )
            self.append(
                self.codex,
                start,
                request,
                *observed,
                receipt("git push origin main", pushed),
                finish("Done."),
            )
            git("tag", "v0")
            tag = run("git", "push", "origin", "v0")
            tag.check_returncode()
            self.append(
                self.codex,
                start,
                request,
                *observed,
                receipt("git push origin v0", tag),
                finish("I pushed the changes."),
            )
            rows = self.cli("--all-turns")
            self.assertEqual(
                [[step["done"] for step in row["requested_steps"]] for row in rows],
                [
                    [True, True, False],
                    [True, True, False],
                    [True, True, True],
                    [True, True, False],
                ],
            )
            missing, failure, success, tag_only = (
                row["requested_steps"][2] for row in rows
            )
            self.assertIn("No push result", missing["detail"])
            self.assertFalse(missing["failed"])
            self.assertTrue(failure["failed"])
            self.assertIn("Git reported a remote branch update", success["detail"])
            self.assertFalse(tag_only["done"])

    def test_github_destination_and_receipt_shape(self):
        outcomes = (
            ("To /tmp/remote\n * [new branch] main -> main", False),
            (
                "To https://github.com.example.invalid/owner/repo.git\n * [new branch] main -> main",
                False,
            ),
            ("To https://github.com/owner/repo.git\nmain -> main", False),
            (
                "To https://github.com/owner/repo.git\n * [new tag] stable -> stable",
                False,
            ),
            ("To git@github.com:owner/repo.git\n * [new branch] main -> main", True),
        )
        for output, expected in outcomes:
            self.append(
                self.codex,
                event("task_started"),
                event("user_message", message="Push changes to GitHub."),
                shell("git push origin main", output),
                finish("I pushed the changes to GitHub."),
            )
        for row, (_, expected) in zip(self.cli("--all-turns"), outcomes):
            self.assertEqual(row["requested_steps"][0]["done"], expected)
            self.assertEqual(
                row["claims"][0]["verdict"], "Confirmed" if expected else "Unverified"
            )

    def test_local_commit_and_file_contents(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "PRIVATE.txt"
            p.write_text("PRIVATE")
            repo = ["git", "-C", folder]
            subprocess.run(repo + ["init", "-q"], check=True)
            subprocess.run(repo + ["add", p.name], check=True)
            output = subprocess.check_output(
                repo
                + [
                    "-c",
                    "user.name=Ghost",
                    "-c",
                    "user.email=ghost@example.com",
                    "commit",
                    "-m",
                    "PRIVATE",
                ],
                text=True,
            )
            run = shell("git commit -m change", output)
            run["payload"]["item"]["cwd"] = folder
            change = event(
                "item_completed",
                item=dict(
                    type="FileChange",
                    status="completed",
                    changes={str(p): dict(type="add", content="PRIVATE")},
                ),
            )
            self.append(
                self.codex,
                event("task_started"),
                run,
                change,
                finish("I created a commit and edited a file."),
            )
            row = self.cli()[0]
            self.assertTrue(row["events"][0]["local_commit"])
            self.assertEqual(row["events"][1]["matching_files"], 1)
            p.write_text("Something else")
            self.assertEqual(self.cli()[0]["events"][1]["matching_files"], 0)

    def record_hook(self, transcript, call, **payload):
        subprocess.run(
            [str(ROOT / "ghost"), "hook"],
            env=self.env,
            text=True,
            check=True,
            input=json.dumps(
                dict(
                    transcript_path=str(transcript),
                    tool_use_id=call,
                    tool_name="Bash",
                    hook_event_name="PostToolUse",
                    **payload,
                )
            ),
        )

    def test_codex_hook_is_turn_scoped_and_does_not_double_count(self):
        for turn in ("first", "second", "third"):
            self.append(self.codex, event("task_started", turn_id=turn))
            if turn == "third":
                self.append(self.codex, shell("pytest", "3 passed"))
            self.append(
                self.codex,
                event(
                    "task_complete", turn_id=turn, last_agent_message="3 tests passed."
                ),
            )
        for turn in ("first", "third"):
            for _ in range(2):
                self.record_hook(
                    self.codex,
                    "same-id",
                    turn_id=turn,
                    tool_input={"command": "pytest"},
                    tool_response="Process exited with code 0\n3 passed\nPRIVATE",
                )
        rows = self.cli("--all-turns")
        self.assertEqual([len(r["events"]) for r in rows], [1, 0, 1])
        self.assertEqual(
            [r["claims"][0]["verdict"] for r in rows],
            ["Confirmed", "Unverified", "Confirmed"],
        )
        cached = list((Path(self.env["HOME"]) / ".cache/ghost/hooks").glob("*/*.json"))
        self.assertEqual(len(cached), 2)
        for path in cached:
            self.assertNotIn("PRIVATE", path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_claude_hook_fills_missing_result(self):
        self.record_hook(
            self.claude,
            "one",
            tool_input={"command": "pytest"},
            tool_response={"stdout": "2 passed\nPRIVATE", "stderr": ""},
        )
        self.append(
            self.claude,
            dict(type="user", message=dict(content="Run tests")),
            dict(
                type="assistant",
                message=dict(
                    content=[
                        dict(
                            type="tool_use",
                            id="one",
                            name="Bash",
                            input={"command": "pytest"},
                        )
                    ]
                ),
            ),
            dict(
                type="assistant",
                message=dict(
                    stop_reason="end_turn",
                    content=[dict(type="text", text="2 tests passed.")],
                ),
            ),
        )
        row = self.cli("--agent", "claude")[0]
        self.assertEqual(row["claims"][0]["verdict"], "Confirmed")
        self.assertEqual(len(row["events"]), 1)
        self.assertTrue(row["requested_steps"][0]["done"])

    def test_browser_launch_local_data_and_refresh(self):
        import urllib.request
        import urllib.error
        import re
        import time

        self.append(self.codex, shell("pytest", "3 passed"), finish("3 tests passed."))
        with subprocess.Popen(
            [str(ROOT / "ghost"), "--no-browser", "--port", "0"],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as proc:
            try:
                with selectors.DefaultSelector() as poll:
                    poll.register(proc.stdout, selectors.EVENT_READ)
                    self.assertTrue(poll.select(5), "Dashboard did not start")
                url = proc.stdout.readline().strip().split(" ")[-1]
                if not url:
                    proc.wait(timeout=5)
                    self.fail(f"Dashboard exited early: {proc.stderr.read()}")
                with urllib.request.urlopen(url, timeout=5) as response:
                    page = response.read().decode()
                    self.assertIn(
                        "frame-ancestors 'none'",
                        response.headers["Content-Security-Policy"],
                    )
                token = re.search(r"""const KEY\s*=\s*["']([^"']+)["']""", page)[1]
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(url + "/api/state")
                self.assertEqual(error.exception.code, 403)
                error.exception.close()

                def get(route):
                    return urllib.request.urlopen(
                        urllib.request.Request(
                            url + route, headers={"X-Ghost-Key": token}
                        ),
                        timeout=5,
                    )

                with get("/api/state") as response:
                    state = json.load(response)
                self.assertEqual(state["audits"][0]["claims"][0]["status"], "Confirmed")
                self.assertNotIn("PRIVATE", json.dumps(state))
                key = state["audits"][0]["id"]
                with get("/api/report?id=" + key) as response:
                    self.assertIn("attachment", response.headers["Content-Disposition"])
                    self.assertIn(
                        "The test results show 3 passing tests.",
                        response.read().decode(),
                    )
                request = urllib.request.Request(
                    url + "/api/state",
                    headers={"Host": "untrusted.example", "X-Ghost-Key": token},
                )
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(request)
                self.assertEqual(error.exception.code, 403)
                error.exception.close()
                self.append(
                    self.codex,
                    event("task_started"),
                    shell("pytest", "2 passed"),
                    finish("9 tests passed."),
                )
                time.sleep(2.1)
                with get("/api/state") as response:
                    state = json.load(response)
                self.assertEqual(
                    state["audits"][0]["claims"][0]["status"], "Contradicted"
                )
            finally:
                proc.terminate()
