"""Workflow templates build shell commands from project paths; those paths often contain spaces
(~/Desktop/Star Trek/...). Every path spliced into a command must go through q() (single-quote escaping)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REF = Path(__file__).resolve().parents[1] / "skills" / "ainiee-translate" / "references"
TEMPLATES = sorted(REF.glob("*_workflow.js"))
PATH_VARS = ("proj", "rev", "par", "dir")
COMMAND_HINT = re.compile(r"ainiee_translate\.|`(?:review|batch) ")


def _strip_quoted(line: str) -> str:
    # drop q(`...`) spans (they may nest ${...}) and q-mapped lists
    out = re.sub(r"q\(`[^`]*`\)", "", line)
    return out.replace("files.map(q)", "")


def test_templates_found():
    assert {p.name for p in TEMPLATES} >= {"adversarial_workflow.js", "parallel_workflow.js", "review_workflow.js", "import_workflow.js"}


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_command_paths_are_quoted(path):
    bad = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("//") or not COMMAND_HINT.search(line):
            continue
        rest = _strip_quoted(line)
        for v in PATH_VARS:
            if "${" + v + "}" in rest:
                bad.append(f"{path.name}:{n}: ${{{v}}} spliced into a shell command without q() -> {line.strip()}")
        if "files.join(" in rest:
            bad.append(f"{path.name}:{n}: file list joined without q() -> {line.strip()}")
    assert not bad, "错在：shell 命令里的路径没经过 q()，工程目录带空格时命令会断开。根因修法：把路径包成 ${q(`...`)}。\n" + "\n".join(bad)


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_cache_constant_is_quoted(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("const cache ="):
            assert "q(" in line, f"{path.name}: cache 路径会被拼进命令，要定义成 q(`...`)"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_template_parses_and_q_round_trips(path, tmp_path):
    mod = tmp_path / (path.stem + ".mjs")
    # the Workflow runtime runs the script body inside an async function (top-level return/await)
    body = path.read_text(encoding="utf-8").replace("export const meta", "const meta", 1)
    mod.write_text(f"async function __workflow(args) {{\n{body}\n}}\n", encoding="utf-8")
    assert subprocess.run(["node", "--check", str(mod)], capture_output=True).returncode == 0
    q_line = next(l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("const q ="))
    raw = "/Users/x/Desktop/Star Trek/it's a book/work/cache.json"
    js = q_line + f"\nprocess.stdout.write(q({raw!r}))"
    quoted = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    echoed = subprocess.run(["sh", "-c", f"printf %s {quoted}"], capture_output=True, text=True, check=True).stdout
    assert echoed == raw


def test_adversarial_workflow_has_no_haiku_command_agents():
    """v1.22: hints/coverage and pre/segs run inside `review bundle`, inventory inside the Consistency
    auditor's step 0 -- a separate agent that only runs commands carries ~9.7k of prompt prefix each."""
    src = (REF / "adversarial_workflow.js").read_text(encoding="utf-8")
    assert "haiku" not in src and "const sh =" not in src
    assert "review bundle" in src and "--role ${r}" in src


# runs the real adversarial_workflow.js body against stub agents; `broken` = pair readers that report but write nothing
_RUN = """
const files = new Set(), calls = []
let brokenRuns = BROKEN
const phase = () => {}, log = () => {}
const parallel = fs => Promise.all(fs.map(f => f()))
const pipeline = async (xs, ...st) => Promise.all(xs.map(async x => { let r = x; for (const s of st) r = await s(r, x); return r }))
const agent = async (prompt, o) => {
  calls.push(o.label)
  const [r, g] = o.label.split(':')
  const has = k => files.has(k + ':' + g)
  if (r === 'pair' && g === 'g2' && brokenRuns-- > 0) return 'done'
  if (r === 'reviewer') { const missing = ['blind', 'pair'].filter(k => !has(k)); if (missing.length) return { status: 'missing', missing } }
  if (r === 'challenger' && !has('reviewer')) return { status: 'missing', missing: ['reviewer'] }
  if (r === 'artifacts') return CHECKED ? { groups: ['g1', 'g2', 'D'].map(g => ({ group: g,
    missing: (g === 'D' ? ['consistency'] : ['blind', 'pair', 'reviewer', 'challenger']).filter(k => !files.has(k + ':' + g)) })) } : null
  files.add(o.label)
  return o.schema ? { status: 'done' } : 'ok'
}
const out = await __workflow({ proj: '/p', pfx: 'py', rev: '/r', groups: ['g1', 'g2'], range: '1-9' })
process.stdout.write(JSON.stringify({ out, calls }))
"""


def _simulate(tmp_path, broken, checked="true"):
    body = (REF / "adversarial_workflow.js").read_text(encoding="utf-8").replace("export const meta", "const meta", 1)
    pre, run = _RUN.split("const out =")
    mod = tmp_path / "sim.mjs"
    mod.write_text(pre.replace("BROKEN", str(broken)).replace("CHECKED", checked)
                   + f"async function __workflow(args) {{\n{body}\n}}\nconst out =" + run, encoding="utf-8")
    r = subprocess.run(["node", str(mod)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_adversarial_workflow_reports_done_only_for_groups_with_files(tmp_path):
    ok = _simulate(tmp_path, 0)
    assert ok["out"] == {"done": ["g1", "g2"], "failed": {}, "consistency": True}
    assert ok["calls"].count("reviewer:g2") == 1 and ok["calls"].count("artifacts") == 1   # no extra agent per group
    once = _simulate(tmp_path, 1)                         # the pair reader wrote nothing the first time: sent again
    assert once["out"]["done"] == ["g1", "g2"] and once["calls"].count("pair:g2") == 2
    never = _simulate(tmp_path, 9)
    assert never["out"]["done"] == ["g1"] and "pair" in never["out"]["failed"]["g2"]
    unchecked = _simulate(tmp_path, 0, checked="false")   # the check itself did not run: nothing counts as done
    assert unchecked["out"]["done"] == [] and set(unchecked["out"]["failed"]) == {"g1", "g2", "D"}
