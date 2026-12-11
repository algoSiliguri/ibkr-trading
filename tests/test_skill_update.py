"""Offline tests for the automated weekly upstream skill-update workflow and helper script."""

import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.door_check import check as door_check_issue
from scripts.evidence_gate import evidence_reasons, parse_junit
from scripts.merge_gate import answer_kind, top_answer

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".archon" / "scripts" / "skill_update.py"
WORKFLOW = ROOT / ".archon" / "workflows" / "update-skills.yaml"
LOCKFILE = ROOT / "skills-lock.json"


def _lock(entries: dict[str, tuple[str, str]]) -> dict:
    return {
        "version": 2,
        "skills": {
            name: {
                "commit": commit,
                "computedHash": digest,
                "skillPath": f"skills/{name}/SKILL.md",
                "source": "example/skills",
                "sourceType": "github",
            }
            for name, (commit, digest) in entries.items()
        },
    }


def test_diff_lockfiles_detects_no_change_and_revision_diffs():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    before = _lock({"alpha": ("c1", "h1"), "beta": ("c2", "h2")})
    assert su.diff_lockfiles(before, before) == []

    after = _lock({"alpha": ("c1-new", "h1-new"), "gamma": ("c3", "h3")})
    changes = su.diff_lockfiles(before, after)
    assert [(c.name, c.kind, c.old_commit, c.new_commit) for c in changes] == [
        ("alpha", "updated", "c1", "c1-new"),
        ("beta", "removed", "c2", None),
        ("gamma", "added", None, "c3"),
    ]


def test_representative_tasks_cover_every_locked_skill():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    locked = json.loads(LOCKFILE.read_text())["skills"]
    assert set(locked) <= set(su.REPRESENTATIVE_TASKS)
    for name in locked:
        task = su.REPRESENTATIVE_TASKS[name]
        assert set(task["providers"]) <= {"claude", "codex"}
        assert task["providers"]
        assert isinstance(task["prompt"], str) and len(task["prompt"].strip()) > 20
        assert f"SKILL_VERIFIED: {name}" in task["prompt"]
        assert task["required_tokens"]
    assert set(su.REPRESENTATIVE_TASKS["test-driven-development"]["providers"]) == {"claude", "codex"}
    assert set(su.REPRESENTATIVE_TASKS["doubt-driven-development"]["providers"]) == {"claude", "codex"}


def test_exercise_changed_skills_requires_skill_verification_and_fails_on_refusal_or_error(tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    staging = tmp_path / "staging"
    staging.mkdir()
    changes = [
        su.SkillChange("test-driven-development", "updated", "c1", "c2", "h1", "h2"),
        su.SkillChange("old-removed-skill", "removed", "c0", None, "h0", None),
    ]
    calls = []

    def fake_runner(provider, prompt, cwd):
        calls.append((provider, cwd, prompt))
        return 0, f"{provider}: raise ValueError on '0' in RED first.\nSKILL_VERIFIED: test-driven-development"

    results = su.exercise_changed_skills(changes, staging, runner=fake_runner)
    assert [(c[0], c[1]) for c in calls] == [("claude", staging), ("codex", staging)]
    assert [r["status"] for r in results] == ["passed", "passed", "skipped"]
    assert results[2]["skill"] == "old-removed-skill"

    def failing_runner(provider, prompt, cwd):
        return 1, "provider failed"

    with pytest.raises(RuntimeError, match="failed"):
        su.exercise_changed_skills([changes[0]], staging, runner=failing_runner)

    def empty_runner(provider, prompt, cwd):
        return 0, "   "

    with pytest.raises(RuntimeError, match="empty"):
        su.exercise_changed_skills([changes[0]], staging, runner=empty_runner)

    def unverified_runner(provider, prompt, cwd):
        return 0, "I could not read the skill file and skipped the task."

    with pytest.raises(RuntimeError, match="did not verify"):
        su.exercise_changed_skills([changes[0]], staging, runner=unverified_runner)

    def marker_only_runner(provider, prompt, cwd):
        name = prompt.rsplit("SKILL_VERIFIED: ", 1)[-1].rstrip(".")
        return 0, f"SKILL_VERIFIED: {name}"

    for skill_name in ("test-driven-development", "constraint-driven-development", "doubt-driven-development", "to-spec"):
        ch = su.SkillChange(skill_name, "updated", "c1", "c2", "h1", "h2")
        with pytest.raises(RuntimeError, match="did not verify"):
            su.exercise_changed_skills([ch], staging, runner=marker_only_runner)


def test_default_runner_enforces_read_only_and_uses_stdout_only(monkeypatch, tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    seen = []

    def fake_run(cmd, cwd, capture_output, text, timeout):
        seen.append((cmd, cwd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="diagnostic noise")

    monkeypatch.setattr(su.subprocess, "run", fake_run)
    # Empty stdout must stay empty even when stderr has text.
    assert su._default_runner("claude", "hello", tmp_path) == (0, "")
    assert su._default_runner("codex", "hello", tmp_path) == (0, "")
    assert seen[0][0] == [
        "claude", "-p", "hello", "--model", "sonnet", "--permission-mode", "plan", "--tools", "Read,Grep,Glob"
    ]
    assert seen[1][0] == [
        "codex", "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "hello"
    ]


def test_build_pr_body_passes_merge_gate_evidence_and_door_check():
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    assert door_check_issue("chore: update upstream skills lockfile", su.TRACKING_ISSUE_BODY, {"verification-change"}, set(), {}) == []

    changes = [su.SkillChange("test-driven-development", "updated", "old1234", "new5678", "hash1", "hash2")]
    probes = [{"skill": "test-driven-development", "provider": "claude", "status": "passed", "excerpt": "Applied RED first."}]
    body = su.build_pr_body(
        issue_num=201,
        changes=changes,
        pytest_summary="860 passed, 0 failed, 0 skipped",
        validate_summary="2 valid, 0 with errors",
        probe_results=probes,
        skills_sha="abc123",
    )
    assert body.startswith("Closes #201\n")
    assert answer_kind(body) == "look"
    top = top_answer(body)
    assert len(top.splitlines()) <= 3
    for forbidden in (".json", ".py", ".yaml", ".md", "test_", "--"):
        assert forbidden not in top
    assert "old1234" in body and "new5678" in body
    assert "860 passed" in body and "2 valid, 0 with errors" in body
    assert "Applied RED first." in body

    junit = parse_junit(
        "<testsuites><testsuite>"
        '<testcase classname="tests.test_skill_update" name="test_exercise_changed_skills_requires_skill_verification_and_fails_on_refusal_or_error"/>'
        "</testsuite></testsuites>"
    )
    assert evidence_reasons(su.TRACKING_ISSUE_BODY, body, junit, {"skills-lock.json"}) == []


def test_render_weekly_plist_produces_valid_launchd_xml(tmp_path):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import skill_update as su

    xml_text = su.render_weekly_plist(tmp_path / "repo", tmp_path / "logs")
    plist = plistlib.loads(xml_text.encode("utf-8"))
    assert plist["Label"] == "com.algosiliguri.ibkr-skill-update"
    assert plist["StartCalendarInterval"] == {"Weekday": 1, "Hour": 9, "Minute": 0}
    cmd = " ".join(plist["ProgramArguments"])
    assert "archon workflow run update-skills" in cmd
    assert "--branch skill-update-weekly" in cmd


def _weekly_clone(tmp_path, name):
    bare = tmp_path / f"{name}.git"
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", "-q", str(bare)], check=True)
    seed = tmp_path / f"{name}-seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True)
    cfg = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
    (seed / "a.txt").write_text("1\n")
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", *cfg, "-C", str(seed), "commit", "-qm", "one"], check=True)
    subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "main"], check=True)
    clone = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True)
    (seed / "a.txt").write_text("2\n")
    subprocess.run(["git", *cfg, "-C", str(seed), "commit", "-qam", "two"], check=True)
    subprocess.run(["git", "-C", str(seed), "push", "-q", "origin", "main"], check=True)
    return clone, cfg


@pytest.mark.allow_exec("bash")
@pytest.mark.parametrize("state", ["behind", "dirty", "ahead"])
def test_weekly_plist_runs_archon_only_from_a_clean_current_main(tmp_path, state):
    sys.path.insert(0, str(ROOT / ".archon" / "scripts"))
    import os
    import skill_update as su

    clone, cfg = _weekly_clone(tmp_path, "clone")
    if state == "dirty":
        (clone / "a.txt").write_text("local edit\n")
    if state == "ahead":
        subprocess.run(["git", "-C", str(clone), "pull", "-q", "--ff-only"], check=True)
        (clone / "b.txt").write_text("x\n")
        subprocess.run(["git", "-C", str(clone), "add", "."], check=True)
        subprocess.run(["git", *cfg, "-C", str(clone), "commit", "-qm", "local"], check=True)

    stubs = tmp_path / "bin"
    stubs.mkdir()
    ran = tmp_path / "archon-ran"
    (stubs / "archon").write_text(f"#!/bin/sh\ntouch {ran}\n")
    (stubs / "archon").chmod(0o755)
    plist = plistlib.loads(su.render_weekly_plist(clone, tmp_path / "logs").encode("utf-8"))
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"}
    r = subprocess.run(["bash", "-c", plist["ProgramArguments"][-1]], env=env, capture_output=True, text=True)

    head = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    origin = subprocess.run(["git", "-C", str(clone), "rev-parse", "origin/main"], capture_output=True, text=True).stdout
    if state == "behind":
        assert r.returncode == 0 and ran.exists() and head == origin
    else:
        assert r.returncode != 0 and not ran.exists()


def test_update_skills_workflow_contract():
    wf = yaml.safe_load(WORKFLOW.read_text())
    assert wf["name"] == "update-skills"
    assert wf["inputs"]["repo"]["default"] == "algoSiliguri/ibkr-trading"
    nodes = {n["id"]: n for n in wf["nodes"]}

    prep = nodes["prepare-and-update"]["bash"]
    assert "main|master|HEAD" in prep
    assert "git show origin/main:skills-lock.json" in prep
    assert "git checkout origin/main -- skills-lock.json" in prep
    # A reused weekly worktree is reset to the fetched main, refusing if it has uncommitted changes.
    assert prep.index("git status --porcelain") < prep.index('git checkout -q -B "$cur" origin/main')
    assert prep.index("git fetch -q origin main") < prep.index('git checkout -q -B "$cur" origin/main')
    assert "npx --yes skills install --frozen-lockfile -a claude-code" in prep
    assert "npx --yes skills update -p -y" in prep
    assert "skill_update.py diff" in prep

    val = nodes["validate"]
    assert val["depends_on"] == ["prepare-and-update"]
    assert "uv run pytest --junitxml=" in val["bash"]
    assert "archon validate workflows" in val["bash"]

    ex = nodes["exercise-skills"]
    assert ex["depends_on"] == ["validate"]
    assert ex["when"] == "$prepare-and-update.output == 'changed'"
    assert "skill_update.py exercise" in ex["bash"]

    rev = nodes["local-review"]
    assert rev["depends_on"] == ["exercise-skills"]
    assert rev["when"] == "$prepare-and-update.output == 'changed'"
    assert "codex review --base origin/main" in rev["bash"]
    assert "[P0]" in rev["bash"] and "[P1]" in rev["bash"]

    pr = nodes["open-pr"]
    assert pr["depends_on"] == ["local-review"]
    assert pr["when"] == "$prepare-and-update.output == 'changed'"
    assert "main|master|HEAD" in pr["bash"]
    assert 'push_branch="${issue_num}-skill-update"' in pr["bash"]
    assert pr["bash"].index("issue_num=") < pr["bash"].index('push_branch="${issue_num}-skill-update"')
    assert "--label ready-for-agent" not in pr["bash"]
    assert "git checkout -B" not in pr["bash"]
    assert "HEAD:refs/heads/" in pr["bash"]
    assert "--state open" in pr["bash"]
    assert "verification-change" in pr["bash"]
    assert "@codex review" in pr["bash"]

    noop = nodes["record-noop"]
    assert noop["depends_on"] == ["validate"]
    assert noop["when"] == "$prepare-and-update.output == 'no-changes'"
    assert "noop.json" in noop["bash"]


@pytest.mark.allow_exec("bash")
def test_open_pr_executes_issue_branch_push_preserves_worktree_and_reuses_open_prs(tmp_path):
    wf = yaml.safe_load(WORKFLOW.read_text())
    script = wf["nodes"][4]["bash"]
    assert wf["nodes"][4]["id"] == "open-pr"

    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "--initial-branch=main", "-q", str(bare)], check=True)

    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=True)
    git_cfg = [
        ("user.name", "Tester"),
        ("user.email", "tester@example.com"),
    ]
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(seed), "config", k, v], check=True)
    (seed / ".archon" / "scripts").mkdir(parents=True)
    (seed / ".archon" / "scripts" / "skill_update.py").write_text(SCRIPT.read_text())
    (seed / "skills-lock.json").write_text(json.dumps(_lock({"retro": ("c1", "h1")})) + "\n")
    subprocess.run(["git", "-C", str(seed), "add", "."], check=True)
    subprocess.run(["git", "-C", str(seed), "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(seed), "branch", "-M", "main"], check=True)
    subprocess.run(["git", "-C", str(seed), "push", "-q", "-u", "origin", "main"], check=True)

    gh_state = tmp_path / "gh_state.json"
    unrelated_pr = {
        "number": 99,
        "url": "https://github.com/o/r/pull/99",
        "headRefName": "160-skill-update-branch",
        "title": "Follow-up: unrelated verification change",
        "state": "open",
        "labels": ["verification-change"],
        "body": "Closes #160",
        "headRefOid": "deadbeef",
        "comments": [],
        "commits": [],
    }
    gh_state.write_text(json.dumps({"issues": [], "prs": [unrelated_pr], "comments": [], "next_issue": 160, "next_pr": 10}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = "run" ] && [ "$2" = "python" ]; then shift 2; exec "{sys.executable}" "$@"; fi\n'
        "exit 1\n"
    )
    (bin_dir / "uv").chmod(0o755)
    (bin_dir / "gh").write_text(
        "#!/bin/sh\n"
        f'exec "{sys.executable}" - "$@" <<\'PY\'\n'
        "import json, pathlib, sys\n"
        f"state_p = pathlib.Path({str(gh_state)!r})\n"
        "st = json.loads(state_p.read_text())\n"
        "args = sys.argv[1:]\n"
        "def opt(flag, default=''):\n"
        "    return args[args.index(flag) + 1] if flag in args else default\n"
        "def opts(flag):\n"
        "    return [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]\n"
        "if args[:2] == ['issue', 'list']:\n"
        "    want_state = opt('--state', 'open')\n"
        "    want_labels = set(opts('--label'))\n"
        "    search_q = opt('--search', '').removesuffix(' in:title').strip()\n"
        "    out = [i for i in st['issues'] if i['state'] == want_state and want_labels.issubset(i['labels']) and (not search_q or i['title'] == search_q)]\n"
        "    print(json.dumps(out if '--jq' not in args else (out[0]['number'] if out else None)) if out else '')\n"
        "elif args[:2] == ['issue', 'create']:\n"
        "    if 'ready-for-agent' in args:\n"
        "        raise SystemExit('unexpected ready-for-agent')\n"
        "    n = st['next_issue']; st['next_issue'] += 1\n"
        "    st['issues'].append({'number': n, 'title': opt('--title'), 'state': 'open', 'labels': opts('--label')})\n"
        "    state_p.write_text(json.dumps(st))\n"
        "    print(f'https://github.com/o/r/issues/{n}')\n"
        "elif args[:2] == ['pr', 'list']:\n"
        "    want_state = opt('--state', 'open')\n"
        "    want_labels = set(opts('--label'))\n"
        "    want_head = opt('--head', '')\n"
        "    hits = [p for p in st['prs'] if (want_state == 'all' or p['state'] == want_state) and want_labels.issubset(p.get('labels', [])) and (not want_head or p['headRefName'] == want_head)]\n"
        "    jq = opt('--jq', '')\n"
        "    if not jq:\n"
        "        print(json.dumps(hits))\n"
        "    else:\n"
        "        print(hits[0]['url'] if hits else '')\n"
        "elif args[:2] == ['pr', 'create']:\n"
        "    n = st['next_pr']; st['next_pr'] += 1\n"
        "    url = f'https://github.com/o/r/pull/{n}'\n"
        "    st['prs'].append({'number': n, 'url': url, 'headRefName': opt('--head'), 'title': opt('--title'), 'state': 'open', 'labels': opts('--label'), 'body': pathlib.Path(opt('--body-file')).read_text(), 'headRefOid': opt('--head') + '-oid', 'comments': []})\n"
        "    state_p.write_text(json.dumps(st))\n"
        "    print(url)\n"
        "elif args[:2] == ['pr', 'comment']:\n"
        "    target, body = args[2], opt('--body')\n"
        "    st['comments'].append((target, body))\n"
        "    for p in st['prs']:\n"
        "        if p['url'] == target:\n"
        "            p.setdefault('comments', []).append({'author': {'login': 'algoSiliguri'}, 'body': body, 'createdAt': '2026-12-09T12:00:01Z'})\n"
        "    state_p.write_text(json.dumps(st))\n"
        "PY\n"
    )
    (bin_dir / "gh").chmod(0o755)

    def run_open_pr(wt_dir: Path, art_dir: Path, lock_commit: str):
        (wt_dir / "skills-lock.json").write_text(json.dumps(_lock({"retro": (lock_commit, f"h-{lock_commit}")})) + "\n")
        subprocess.run(["git", "-C", str(wt_dir), "add", "skills-lock.json"], check=True)
        if subprocess.run(["git", "-C", str(wt_dir), "diff", "--cached", "--quiet"]).returncode != 0:
            subprocess.run(["git", "-C", str(wt_dir), "commit", "-q", "-m", f"update {lock_commit}"], check=True)
        art_dir.mkdir(parents=True, exist_ok=True)
        (art_dir / "changes.json").write_text(json.dumps({"changed": True, "changes": [{"name": "retro", "kind": "updated", "old_commit": "c1", "new_commit": lock_commit, "old_hash": "h1", "new_hash": f"h-{lock_commit}"}]}))
        (art_dir / "probe-results.json").write_text(json.dumps([{"skill": "retro", "provider": "claude", "status": "passed", "excerpt": "ok"}]))
        (art_dir / "pytest.log").write_text("10 passed\n")
        (art_dir / "validate.log").write_text("Results: 1 valid\n")
        env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin:/opt/homebrew/bin", "ARTIFACTS_DIR": str(art_dir), "INPUTS_REPO": "o/r"}
        subprocess.run(["bash", "-c", script], cwd=wt_dir, env=env, check=True)

    # 1) Unrelated open verification-change PR #99 (160-skill-update-branch) is ignored;
    #    first run creates #160 + pushes 160-skill-update + opens PR #10, keeping skill-update-weekly untouched.
    wt1 = tmp_path / "wt1"
    subprocess.run(["git", "clone", "-q", str(bare), str(wt1)], check=True)
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(wt1), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(wt1), "checkout", "-q", "-b", "skill-update-weekly"], check=True)
    run_open_pr(wt1, tmp_path / "art1", "c2")
    assert subprocess.check_output(["git", "-C", str(wt1), "rev-parse", "--abbrev-ref", "HEAD"], text=True).strip() == "skill-update-weekly"
    heads = subprocess.check_output(["git", "--git-dir", str(bare), "for-each-ref", "--format=%(refname:short)", "refs/heads/"], text=True).splitlines()
    assert "160-skill-update" in heads and "skill-update-weekly" not in heads
    st = json.loads(gh_state.read_text())
    assert len(st["issues"]) == 1 and len(st["prs"]) == 2
    assert st["prs"][1]["headRefName"] == "160-skill-update"
    assert (tmp_path / "art1" / "pr-url.txt").read_text().strip() == "https://github.com/o/r/pull/10"

    # 2) Close PR #10, open replacement PR #11 on rev2 whose only comment is a stale request for rev1 (even with a newer timestamp).
    #    Retry from wt2 with c3 -> reuses PR #11 untouched, posts one @codex review tagged for rev2, doesn't duplicate on retry,
    #    and also recognizes chatgpt-codex-connector's codex-review-state:v1 for rev3.
    st["prs"][1]["state"] = "closed"
    st["prs"].append({
        "number": 11,
        "url": "https://github.com/o/r/pull/11",
        "headRefName": "160-skill-update-20261209-120000",
        "title": "chore: update upstream skills lockfile",
        "state": "open",
        "labels": ["verification-change"],
        "body": "Closes #160\nUpstream agent skills have new revisions ready to adopt\nSkills lock sha256: `c2`.",
        "headRefOid": "rev2",
        "comments": [{"author": {"login": "algoSiliguri"}, "body": "@codex review\n\n<!-- skill-update-review-head:rev1 -->", "createdAt": "2099-01-01T00:00:00Z"}],
    })
    gh_state.write_text(json.dumps(st))
    subprocess.run(["git", "-C", str(wt1), "push", "-q", str(bare), "HEAD:refs/heads/160-skill-update-20261209-120000"], check=True)

    remote_fix_wt = tmp_path / "remote_fix_wt"
    subprocess.run(["git", "clone", "-q", str(bare), str(remote_fix_wt)], check=True)
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(remote_fix_wt), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(remote_fix_wt), "checkout", "-q", "-b", "160-skill-update-20261209-120000", "origin/160-skill-update-20261209-120000"], check=True)
    (remote_fix_wt / "review_fix.txt").write_text("remote review fix\n")
    (remote_fix_wt / "skills-lock.json").write_text(json.dumps(_lock({"retro": ("c2-pinned", "h-c2-pinned")})) + "\n")
    subprocess.run(["git", "-C", str(remote_fix_wt), "add", "review_fix.txt", "skills-lock.json"], check=True)
    subprocess.run(["git", "-C", str(remote_fix_wt), "commit", "-q", "-m", "address review finding"], check=True)
    subprocess.run(["git", "-C", str(remote_fix_wt), "push", "-q", "origin", "160-skill-update-20261209-120000"], check=True)

    wt2 = tmp_path / "wt2"
    subprocess.run(["git", "clone", "-q", str(bare), str(wt2)], check=True)
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(wt2), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(wt2), "checkout", "-q", "-b", "skill-update-weekly"], check=True)
    run_open_pr(wt2, tmp_path / "art2", "c3")
    run_open_pr(wt2, tmp_path / "art2b", "c3")
    assert subprocess.check_output(["git", "-C", str(wt2), "rev-parse", "--abbrev-ref", "HEAD"], text=True).strip() == "skill-update-weekly"
    st2 = json.loads(gh_state.read_text())
    assert len(st2["issues"]) == 1  # no duplicate tracking issue created for c3!
    assert len(st2["prs"]) == 3     # PR #99 + closed #10 + open #11; no new PR created!
    assert (tmp_path / "art2" / "pr-url.txt").read_text().strip() == "https://github.com/o/r/pull/11"
    assert [c for c in st2["comments"] if c[0] == "https://github.com/o/r/pull/11"] == [
        ["https://github.com/o/r/pull/11", "@codex review\n\n<!-- skill-update-review-head:rev2 -->"]
    ]
    st2["prs"][2]["headRefOid"] = "rev3"
    st2["prs"][2]["comments"].append({
        "author": {"login": "chatgpt-codex-connector"},
        "body": '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"rev3","status":"completed"}} -->',
    })
    gh_state.write_text(json.dumps(st2))
    run_open_pr(wt2, tmp_path / "art2c", "c3")
    st2 = json.loads(gh_state.read_text())
    assert len([c for c in st2["comments"] if c[0] == "https://github.com/o/r/pull/11"]) == 1
    assert "c2-pinned" in subprocess.check_output(["git", "--git-dir", str(bare), "show", "160-skill-update-20261209-120000:skills-lock.json"], text=True)
    assert subprocess.check_output(["git", "--git-dir", str(bare), "show", "160-skill-update-20261209-120000:review_fix.txt"], text=True) == "remote review fix\n"

    # 3) Close PR #11 too -> next run with c2 reuses open issue #160 and creates a new timestamped branch and PR #12.
    st2["prs"][2]["state"] = "closed"
    gh_state.write_text(json.dumps(st2))
    wt3 = tmp_path / "wt3"
    subprocess.run(["git", "clone", "-q", str(bare), str(wt3)], check=True)
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(wt3), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(wt3), "checkout", "-q", "-b", "skill-update-weekly"], check=True)
    run_open_pr(wt3, tmp_path / "art3", "c2")
    st3 = json.loads(gh_state.read_text())
    assert len(st3["issues"]) == 1 and len(st3["prs"]) == 4
    assert st3["prs"][3]["headRefName"].startswith("160-skill-update-")
    assert "Closes #160" in st3["prs"][3]["body"]

    # 4) Close PR #12 too; pre-push 161-skill-update matching wt4 HEAD with no PR history -> resumes PR creation on 161-skill-update.
    st3["prs"][3]["state"] = "closed"
    gh_state.write_text(json.dumps(st3))
    wt4 = tmp_path / "wt4"
    subprocess.run(["git", "clone", "-q", str(bare), str(wt4)], check=True)
    for k, v in git_cfg:
        subprocess.run(["git", "-C", str(wt4), "config", k, v], check=True)
    subprocess.run(["git", "-C", str(wt4), "checkout", "-q", "-b", "skill-update-weekly"], check=True)
    (wt4 / "skills-lock.json").write_text(json.dumps(_lock({"retro": ("c4", "h-c4")})) + "\n")
    subprocess.run(["git", "-C", str(wt4), "add", "skills-lock.json"], check=True)
    subprocess.run(["git", "-C", str(wt4), "commit", "-q", "-m", "update c4"], check=True)
    subprocess.run(["git", "-C", str(wt4), "push", "-q", str(bare), "HEAD:refs/heads/161-skill-update"], check=True)
    run_open_pr(wt4, tmp_path / "art4", "c4")
    st4 = json.loads(gh_state.read_text())
    assert st4["prs"][4]["headRefName"] == "161-skill-update"
    assert "Closes #161" in st4["prs"][4]["body"]


def test_skill_update_cli_diff_and_pr_body(tmp_path):
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    changes_out = tmp_path / "changes.json"
    before.write_text(json.dumps(_lock({"retro": ("c1", "h1")})))
    after.write_text(json.dumps(_lock({"retro": ("c2", "h2")})))

    r = subprocess.run(
        [sys.executable, str(SCRIPT), "diff", "--before", str(before), "--after", str(after), "--out", str(changes_out)],
        capture_output=True, text=True, check=True,
    )
    assert r.stdout.strip() == "changed"
    doc = json.loads(changes_out.read_text())
    assert doc["changed"] is True and doc["changes"][0]["name"] == "retro"

    probes = tmp_path / "probes.json"
    probes.write_text(json.dumps([{"skill": "retro", "provider": "claude", "status": "passed", "excerpt": "ok"}]))
    pr_out = tmp_path / "pr.md"
    subprocess.run(
        [
            sys.executable, str(SCRIPT), "pr-body",
            "--issue", "201",
            "--changes", str(changes_out),
            "--probes", str(probes),
            "--pytest-summary", "10 passed",
            "--validate-summary", "2 valid",
            "--skills-sha", "deadbeef",
            "--out", str(pr_out),
        ],
        capture_output=True, text=True, check=True,
    )
    rendered = pr_out.read_text()
    assert rendered.startswith("Closes #201\n")
    assert answer_kind(rendered) == "look"
