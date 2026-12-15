"""The shared agent setup must resolve the same way in every tool."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_vendored_skills_are_removed_and_skills_lock_is_canonical():
    import subprocess

    tracked = subprocess.check_output(["git", "ls-files", ".agents/skills", ".claude/skills"], cwd=ROOT, text=True)
    assert tracked.strip() == ""
    gitignore = (ROOT / ".gitignore").read_text().splitlines()
    assert ".agents/skills/" in gitignore and ".claude/skills" in gitignore
    lock = json.loads((ROOT / "skills-lock.json").read_text())
    expected = {
        "grill-with-docs", "grilling", "domain-modeling",
        "to-spec", "to-tickets", "retro", "writing-for-agents",
        "test-driven-development", "systematic-debugging", "verification-before-completion",
        "constraint-driven-development", "doubt-driven-development",
    }
    assert lock["version"] == 2 and expected <= set(lock["skills"])


def test_retired_layer1_scripts_are_removed_and_guardrails_updated():
    from scripts.merge_gate import GUARDRAILS

    retired_scripts = (
        "scripts/dispatch.py",
        "scripts/dispatch_prompt.md",
        "scripts/hub.py",
        "scripts/notify.py",
        "scripts/ibkr_status.30s.py",
        "scripts/install_dispatcher.sh",
    )
    retired_tests = (
        "tests/test_dispatch.py",
        "tests/test_dispatch_status.py",
        "tests/test_dispatcher_install.py",
        "tests/test_hub.py",
        "tests/test_notify.py",
    )
    for rel in retired_scripts + retired_tests:
        assert not (ROOT / rel).exists(), f"{rel} should be deleted"
    for removed_pat in ("scripts/dispatch*", "scripts/install_dispatcher.sh", ".agents/skills/*"):
        assert removed_pat not in GUARDRAILS
    assert "scripts/run_job.py" in GUARDRAILS and "skills-lock.json" in GUARDRAILS


def test_agents_cannot_merge_or_push_main():
    deny = json.loads((ROOT / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    assert "Bash(gh pr merge:*)" in deny and "Bash(git push origin main:*)" in deny


def test_review_judge_runs_from_main_not_the_pr():
    workflow = (ROOT / ".github" / "workflows" / "merge-gate.yml").read_text()
    assert "ref: ${{ github.event.repository.default_branch }}" in workflow


def test_archon_workflow_pr_script_and_skills_lock_are_valid():
    import ast
    import yaml

    wf = yaml.safe_load((ROOT / ".archon" / "workflows" / "build-ticket.yaml").read_text())
    assert wf["name"] == "build-ticket"
    nodes = {n["id"]: n for n in wf["nodes"]}
    assert "${INPUTS_ISSUE}-" in nodes["fetch-issue"]["bash"] and "main|master|HEAD" in nodes["fetch-issue"]["bash"]
    assert "${INPUTS_ISSUE}-" in nodes["open-pr"]["bash"] and "main|master|HEAD" in nodes["open-pr"]["bash"]
    assert "skills-lock.sha256" in nodes["fetch-issue"]["bash"]
    assert "npx --yes skills install --frozen-lockfile -a claude-code" in nodes["fetch-issue"]["bash"]

    loop = nodes["build-and-test"]
    assert loop["loop_group"]["max_iterations"] == 4
    assert "decision.txt" in loop["loop_group"]["until_bash"]
    test_node = next(n for n in loop["loop_group"]["nodes"] if n["id"] == "test")
    assert "uv run pytest --junitxml=" in test_node["bash"] and "-k " not in test_node["bash"]

    assert "build-cap-" in nodes["fetch-issue"]["bash"]
    assert nodes["record-exhausted"]["trigger_rule"] == "all_done"
    assert nodes["check-blocker"]["depends_on"] == ["build-and-test"]
    assert nodes["owner-decision"]["depends_on"] == ["check-blocker"]
    assert nodes["owner-decision"]["wait"]["attention"] == "$check-blocker.output"
    assert nodes["apply-owner-decision"]["depends_on"] == ["owner-decision"]
    assert nodes["test-after-decision"]["depends_on"] == ["apply-owner-decision"]
    assert nodes["local-review"]["depends_on"] == ["check-blocker", "test-after-decision"]
    assert nodes["local-review"]["trigger_rule"] == "none_failed_min_one_success"
    assert "git ls-remote --exit-code --heads origin" in nodes["local-review"]["bash"]
    assert "classify_flags" in nodes["local-review"]["bash"]
    assert "codex review" in nodes["local-review"]["bash"] and "--base origin/main" in nodes["local-review"]["bash"]
    assert nodes["address-local-review"]["depends_on"] == ["local-review"]
    assert nodes["address-local-review"]["when"] == "$local-review.output == 'ran'"
    assert nodes["retest-after-review"]["depends_on"] == ["address-local-review"]
    assert nodes["retest-after-review"]["when"] == "$local-review.output == 'ran'"
    assert "uv run pytest --junitxml=" in nodes["retest-after-review"]["bash"] and "-k " not in nodes["retest-after-review"]["bash"]
    assert nodes["open-pr"]["depends_on"] == ["local-review", "retest-after-review"]
    assert nodes["open-pr"]["trigger_rule"] == "none_failed_min_one_success"

    agents_text = (ROOT / "AGENTS.md").read_text()
    assert "changes guardrails or results, review the whole diff once with `codex review --base main`" in agents_text
    assert "owns review follow-through under the 2-round retry limit" in agents_text

    ast.parse((ROOT / ".archon" / "scripts" / "make_pr_body.py").read_text())
    lock = json.loads((ROOT / "skills-lock.json").read_text())
    expected = {
        "grill-with-docs", "grilling", "domain-modeling",
        "to-spec", "to-tickets", "retro", "writing-for-agents",
        "test-driven-development", "systematic-debugging", "verification-before-completion",
        "constraint-driven-development", "doubt-driven-development",
    }
    assert lock["version"] == 2 and expected <= set(lock["skills"])


def test_make_pr_body_subprocess_uses_canonical_risk_classifier_and_gate_validation(tmp_path):
    import os
    import subprocess
    import sys

    from scripts.evidence_gate import evidence_reasons, parse_junit, result_proof_reasons

    script = ROOT / ".archon" / "scripts" / "make_pr_body.py"
    issue_body = "## Acceptance criteria\n- [ ] AC1: first\n- [ ] AC2: second\n"
    issue_json = tmp_path / "issue.json"
    issue_json.write_text(json.dumps({"number": 150, "body": issue_body}))
    junit = tmp_path / "junit.xml"
    junit.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.test_a" name="test_one"/>'
        '<testcase classname="tests.test_a" name="test_two"/>'
        '</testsuite></testsuites>'
    )
    summary = tmp_path / "summary.txt"
    summary.write_text("Tightens workflow checks.\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    def run_gen(changed_list, ac_map=None, proof_text=None, demo_text=None, out_name="pr.md"):
        changed_file = tmp_path / f"{out_name}.changed"
        changed_file.write_text("\n".join(changed_list) + "\n")
        ac_file = tmp_path / f"{out_name}.ac.json"
        ac_file.write_text(json.dumps(ac_map or {}))
        out_file = tmp_path / out_name
        cmd = [
            sys.executable, str(script),
            "--issue", "150", "--repo", "algoSiliguri/ibkr-trading",
            "--issue-json", str(issue_json), "--changed-files", str(changed_file),
            "--junit", str(junit), "--summary", str(summary),
            "--ac-evidence", str(ac_file), "--out", str(out_file),
        ]
        if proof_text is not None:
            pf = tmp_path / f"{out_name}.proof.md"
            pf.write_text(proof_text)
            cmd += ["--result-proof", str(pf)]
        if demo_text is not None:
            df = tmp_path / f"{out_name}.demo.txt"
            df.write_text(demo_text)
            cmd += ["--demo", str(df)]
        proc = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True)
        return proc, out_file.read_text()

    # 1. Subprocess with PYTHONPATH unset picks up scripts.merge_gate.risk_flags for skills-lock.json
    proc, skill_body = run_gen(["skills-lock.json"], {"AC1": ["test_one"], "AC2": ["skills-lock.json"]}, out_name="skills.md")
    assert proc.returncode == 0
    assert "## What do you need from me?\n**Look at this.**" in skill_body
    assert "changes guardrails" in skill_body

    # 2. Missing result proof on result-changing PR omits '(missing)' placeholder, fails gate AND CLI exits non-zero
    proc, bad_res_body = run_gen(["research/breakout.py"], {"AC1": ["test_one"], "AC2": ["test_two"]}, out_name="bad_res.md")
    assert proc.returncode == 1
    assert "(missing)" not in bad_res_body.split("### Try it")[0]
    junit_parsed = parse_junit(junit.read_text())
    assert result_proof_reasons(bad_res_body, junit_parsed, {"research/breakout.py"})

    # 3. Unmapped AC2 is marked 'not met' (never falls back to tests/test_safety.py) and rejected by evidence_reasons
    proc, partial_body = run_gen(["docs/note.md"], {"AC1": ["test_one"]}, out_name="partial.md")
    assert proc.returncode == 0
    assert "| AC1 | met | `test_one` |" in partial_body
    assert "| AC2 | not met |" in partial_body and "test_safety" not in partial_body
    assert any("AC2" in r for r in evidence_reasons(issue_body, partial_body, junit_parsed, {"docs/note.md"}))

    # 4. Valid AC mapping + valid result proof passes both evidence_reasons and result_proof_reasons
    valid_proof = "Approved rule: PRODUCT.md Strategy #3\nExample: tie -> no signal\nEvidence: `tests/test_a.py::test_two`\n"
    proc, ok_res_body = run_gen(
        ["research/breakout.py"],
        {"AC1": ["test_one"], "AC2": ["tests/test_a.py::test_two"]},
        proof_text=valid_proof,
        out_name="ok_res.md",
    )
    assert proc.returncode == 0
    assert evidence_reasons(issue_body, ok_res_body, junit_parsed, {"research/breakout.py"}) == []
    assert result_proof_reasons(ok_res_body, junit_parsed, {"research/breakout.py"}) == []

    # 4b. Parametrized test refs like [variant3] are normalized so evidence_gate passes.
    proc, param_body = run_gen(
        ["docs/note.md"],
        {"AC1": ["tests/test_a.py::test_one[variant3]", "tests/test_a.py::test_one[variant1]"], "AC2": ["test_two[param]"]},
        out_name="param.md",
    )
    assert proc.returncode == 0
    assert "| AC1 | met | `tests/test_a.py::test_one` |" in param_body
    assert "| AC2 | met | `test_two` |" in param_body
    assert evidence_reasons(issue_body, param_body, junit_parsed, {"docs/note.md"}) == []

    # 5. Docs-only final spec whole-outcome demo preserves "Look at this."
    proc, demo_body = run_gen(
        ["README.md"],
        {"AC1": ["README.md"], "AC2": ["test_two"]},
        demo_text="Run the command and confirm exit 0.",
        out_name="demo.md",
    )
    assert proc.returncode == 0
    assert "## What do you need from me?\n**Look at this.** Run the command and confirm exit 0." in demo_body


def test_make_pr_body_git_mv_from_research_to_scripts_requires_result_proof(tmp_path):
    import os
    import subprocess
    import sys

    from scripts.evidence_gate import evidence_reasons, parse_junit, result_proof_reasons
    from scripts.merge_gate import risk_flags

    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        **{k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main")
    (repo / "research").mkdir()
    (repo / "scripts").mkdir()
    (repo / "research" / "helper.py").write_text(
        "def score_breakout(high: float, prior_high: float) -> int:\n"
        "    return 1 if high > prior_high else 0\n"
    )
    git("add", "research/helper.py")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")

    git("checkout", "-q", "-b", "150-rename-test")
    git("mv", "research/helper.py", "scripts/helper.py")
    git("commit", "-q", "-m", "move helper from research to scripts")

    script = ROOT / ".archon" / "scripts" / "make_pr_body.py"
    issue_body = "## Acceptance criteria\n- [ ] AC1: move helper\n"
    issue_json = tmp_path / "issue.json"
    issue_json.write_text(json.dumps({"number": 150, "body": issue_body}))
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuites><testsuite><testcase classname="tests.test_a" name="test_move"/></testsuite></testsuites>')
    summary = tmp_path / "summary.txt"
    summary.write_text("Moves helper out of research into scripts.\n")
    ac_file = tmp_path / "ac.json"
    ac_file.write_text(json.dumps({"AC1": ["test_move"]}))

    expected_flags = risk_flags(["scripts/helper.py", "research/helper.py"])
    assert expected_flags == {"changes results"}

    out_missing = tmp_path / "pr_missing.md"
    proc_missing = subprocess.run(
        [
            sys.executable, str(script),
            "--issue", "150", "--repo", "algoSiliguri/ibkr-trading",
            "--issue-json", str(issue_json), "--junit", str(junit),
            "--summary", str(summary), "--ac-evidence", str(ac_file),
            "--out", str(out_missing),
        ],
        cwd=repo, env=git_env, capture_output=True, text=True,
    )
    assert proc_missing.returncode == 1
    body_missing = out_missing.read_text()
    assert "### Result change & proof" in body_missing
    assert "Risk flags: changes results." in body_missing
    junit_parsed = parse_junit(junit.read_text())
    assert result_proof_reasons(body_missing, junit_parsed, {"scripts/helper.py", "research/helper.py"})

    proof_file = tmp_path / "proof.md"
    proof_file.write_text(
        "Approved rule: PRODUCT.md Strategy #3 strict breakout\n"
        "Example: score_breakout(10.0, 10.0) -> 0\n"
        "Evidence: `tests/test_a.py::test_move`\n"
    )
    out_ok = tmp_path / "pr_ok.md"
    proc_ok = subprocess.run(
        [
            sys.executable, str(script),
            "--issue", "150", "--repo", "algoSiliguri/ibkr-trading",
            "--issue-json", str(issue_json), "--junit", str(junit),
            "--summary", str(summary), "--ac-evidence", str(ac_file),
            "--result-proof", str(proof_file), "--out", str(out_ok),
        ],
        cwd=repo, env=git_env, capture_output=True, text=True,
    )
    assert proc_ok.returncode == 0
    body_ok = out_ok.read_text()
    assert "## What do you need from me?\n**Look at this.**" in body_ok
    assert "### Result change & proof" in body_ok
    changed_both = {"scripts/helper.py", "research/helper.py"}
    assert evidence_reasons(issue_body, body_ok, junit_parsed, changed_both) == []
    assert result_proof_reasons(body_ok, junit_parsed, changed_both) == []


def _pytest_bash_blocks(node):
    """Yield every bash script in a workflow node (including loop-group children) that runs pytest."""
    if "uv run pytest" in (node.get("bash") or ""):
        yield node["id"], node["bash"]
    for child in (node.get("loop_group") or {}).get("nodes", []):
        yield from _pytest_bash_blocks(child)


@pytest.mark.allow_exec("bash")
def test_archon_pytest_runs_fail_on_skipped_tests(tmp_path):
    """Each pytest in Archon's loops receives CI=1, so a skip fails the loop as in GitHub CI (ADR 0003)."""
    import os
    import shlex
    import subprocess
    import yaml

    stubs = tmp_path / "bin"
    stubs.mkdir()
    seen = tmp_path / "seen"
    (stubs / "uv").write_text(f'#!/bin/sh\necho "CI=${{CI-unset}}" >> {shlex.quote(str(seen))}\n')
    (stubs / "archon").write_text("#!/bin/sh\nexit 0\n")
    for f in stubs.iterdir():
        f.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "PYTEST_ADDOPTS")}
    env["PATH"] = f"{stubs}:{env['PATH']}"

    found = []
    for name in ("build-ticket.yaml", "update-skills.yaml"):
        wf = yaml.safe_load((ROOT / ".archon" / "workflows" / name).read_text())
        for node in wf["nodes"]:
            for node_id, bash in _pytest_bash_blocks(node):
                found.append(node_id)
                artifacts = tmp_path / f"{name}-{node_id}"
                artifacts.mkdir()
                seen.write_text("")
                subprocess.run(["bash", "-c", bash], env={**env, "ARTIFACTS_DIR": str(artifacts)},
                               cwd=tmp_path, check=True, capture_output=True)
                assert seen.read_text().splitlines()[:1] == ["CI=1"], f"{name}:{node_id} ran pytest without CI=1"
    assert sorted(found) == ["retest-after-review", "test", "test-after-decision", "validate"]


def test_agents_verify_command_fails_on_skipped_tests():
    agents_text = (ROOT / "AGENTS.md").read_text()
    assert "`CI=1 PYTHONDONTWRITEBYTECODE=1 uv run pytest`" in agents_text


def _build_nodes():
    import yaml

    wf = yaml.safe_load((ROOT / ".archon" / "workflows" / "build-ticket.yaml").read_text())
    nodes = {}
    for n in wf["nodes"]:
        nodes[n["id"]] = n
        for inner in n.get("loop_group", {}).get("nodes", []):
            nodes[inner["id"]] = inner
    return nodes


def test_build_workflow_pins_claude_and_codex_models():
    nodes = _build_nodes()
    for node_id in ("implement", "apply-owner-decision", "address-local-review"):
        assert nodes[node_id]["model"] == "claude-sonnet-5-5", node_id
    review = nodes["local-review"]["bash"]
    assert "model=gpt-6.3-astra" in review and "model_reasoning_effort=medium" in review
    assert "review_model=gpt-6.3-astra" in review


def test_build_workflow_has_codex_preflight_with_review_model():
    nodes = _build_nodes()
    pre = nodes["preflight-codex"]["bash"]
    assert "preflight-codex" in nodes["build-and-test"]["depends_on"]
    assert "gpt-6.3-astra" in pre and "model_reasoning_effort=medium" in pre
    assert "gpt-6.3-astra" in nodes["local-review"]["bash"]


def _run_step(tmp_path, node_id, codex_script, review_needed=True):
    import os
    import subprocess

    stubs = tmp_path / "bin"
    stubs.mkdir()
    art = tmp_path / "art"
    art.mkdir()
    (art / "pytest.rc").write_text("0")
    (stubs / "codex").write_text(codex_script)
    (stubs / "git").write_text(
        '#!/bin/sh\ncase "$1" in rev-parse) echo 201-x;; ls-remote) exit 2;; esac\n')
    (stubs / "uv").write_text('#!/bin/sh\necho yes\n')
    for f in stubs.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "ARTIFACTS_DIR": str(art)}
    r = subprocess.run(["bash", "-c", _build_nodes()[node_id]["bash"]], env=env, cwd=tmp_path,
                       capture_output=True, text=True)
    return r, art


@pytest.mark.allow_exec("bash")
@pytest.mark.parametrize("node_id", ["local-review", "preflight-codex"])
def test_codex_failure_surfaces_log_tail_and_fails(tmp_path, node_id):
    r, _ = _run_step(tmp_path, node_id, '#!/bin/sh\necho "unsupported model gpt-6.3-astra"\nexit 1\n')
    assert r.returncode != 0
    assert "unsupported model gpt-6.3-astra" in r.stdout + r.stderr


@pytest.mark.allow_exec("bash")
def test_local_review_success_prints_ran_and_writes_log(tmp_path):
    r, art = _run_step(tmp_path, "local-review", '#!/bin/sh\necho "no findings"\n')
    assert r.returncode == 0
    assert r.stdout.strip().splitlines()[-1] == "ran"
    assert "no findings" in (art / "local-review.log").read_text()


@pytest.mark.allow_exec("bash")
@pytest.mark.parametrize("node_id", ["local-review", "preflight-codex"])
def test_codex_invoked_with_pinned_model_args(tmp_path, node_id):
    stub = '#!/bin/sh\necho "$@" >> "$ARTIFACTS_DIR/codex-args.txt"\necho ok\n'
    r, art = _run_step(tmp_path, node_id, stub)
    assert r.returncode == 0, r.stderr
    args = (art / "codex-args.txt").read_text()
    assert "model_reasoning_effort=medium" in args
    if node_id == "preflight-codex":
        assert "-m gpt-6.3-astra" in args
    else:
        assert "-c model=gpt-6.3-astra" in args and "-c review_model=gpt-6.3-astra" in args


@pytest.mark.allow_exec("bash")
def test_build_workflow_copies_verification_change_label_to_pr(tmp_path):
    import os
    import shlex
    import subprocess
    import sys

    nodes = _build_nodes()
    assert "--json number,title,body,labels" in nodes["fetch-issue"]["bash"]
    open_pr_bash = nodes["open-pr"]["bash"]

    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "git").write_text(
        '#!/bin/sh\n'
        'case "$1" in\n'
        '  rev-parse) echo 223-test;;\n'
        '  status) exit 0;;\n'
        '  rev-list) echo 1;;\n'
        '  push) exit 0;;\n'
        'esac\n'
    )
    (stubs / "uv").write_text(
        f'#!/bin/sh\n'
        f'if [ "$1" = "run" ] && [ "$2" = "python" ] && [ "$3" = "-c" ]; then\n'
        f'  shift 2\n'
        f'  exec {shlex.quote(sys.executable)} "$@"\n'
        f'fi\n'
        f'exit 0\n'
    )
    (stubs / "gh").write_text(
        '#!/bin/sh\n'
        'echo "$@" >> "$ARTIFACTS_DIR/gh-calls.log"\n'
        'if [ "$1" = "pr" ] && [ "$2" = "create" ]; then\n'
        '  echo "https://github.com/o/r/pull/99"\n'
        'fi\n'
        'exit 0\n'
    )
    for f in stubs.iterdir():
        f.chmod(0o755)

    for case_name, labels, expect_added in (
        ("labelled", [{"name": "verification-change"}, {"name": "ready-for-agent"}], True),
        ("unlabelled", [{"name": "ready-for-agent"}], False),
    ):
        art = tmp_path / f"art-{case_name}"
        art.mkdir()
        (art / "local-review.log").write_text("skipped\n")
        (art / "issue.json").write_text(json.dumps({"number": 223, "title": "t", "body": "b", "labels": labels}))
        env = {
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "ARTIFACTS_DIR": str(art),
            "INPUTS_ISSUE": "223",
            "INPUTS_REPO": "algoSiliguri/ibkr-trading",
        }
        r = subprocess.run(["bash", "-c", open_pr_bash], env=env, cwd=tmp_path, capture_output=True, text=True)
        assert r.returncode == 0, f"{case_name}: {r.stderr}"
        calls = (art / "gh-calls.log").read_text()
        has_add = "--add-label verification-change" in calls
        assert has_add is expect_added, f"{case_name}: {calls}"
