"""Checklist SM-20: map every reported log to the commit whose code, prompts and test data it ran, by recomputing the
hashes in its run headers from the git history.

    python scripts/log_provenance.py [--out docs/log_provenance.md]

A run header records the commit the run started from (`+uncommitted` when the working tree had changes) and, from
Task 3 on, `code_sha256` over servicemate/*.py (without case_eval.py) and scripts/run_case.py, the SHA-256 of each
prompt file and of each test-data file. For every commit that touched this folder the script rebuilds those hashes
from the committed files and reports the first commit that holds exactly the code, prompts and test data each run
used. The working copies the runs hashed were Windows checkouts (core.autocrlf=true, CRLF line endings), so each
file is hashed both with its committed LF endings and with CRLF; the column 'Line endings' says which matched. The
logs are only read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from servicemate.conversation_manager import code_sha256  # noqa: E402

TEST_DATA = {"seed_db": "test-data/data/seed_db.json", "business_rules": "test-data/data/business_rules.json",
             "faq": "test-data/data/faq.json", "fault_profiles": "test-data/tests/fault_profiles.json",
             "test_cases": "test-data/tests/test_cases.json"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True,
                          encoding="utf-8").stdout


class Blobs:
    """File contents at a commit, read through one `git cat-file --batch` process."""

    def __init__(self):
        self.proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE)
        self.cache: dict[str, bytes] = {}

    def read(self, sha: str) -> bytes:
        if sha not in self.cache:
            self.proc.stdin.write(f"{sha}\n".encode())
            self.proc.stdin.flush()
            size = int(self.proc.stdout.readline().split()[2])
            self.cache[sha] = self.proc.stdout.read(size)
            self.proc.stdout.read(1)
        return self.cache[sha]


def crlf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def snapshot(commit: str, prefix: str, blobs: Blobs) -> dict[str, bytes]:
    """path (relative to this folder) -> committed bytes, for the files a run header hashes."""
    out = {}
    for line in git("ls-tree", "-r", "--full-name", commit, "--", ".").splitlines():
        meta, path = line.split("\t", 1)
        rel = path[len(prefix):]
        if rel.startswith(("servicemate/", "prompts/")) or rel == "scripts/run_case.py" or rel in TEST_DATA.values():
            out[rel] = blobs.read(meta.split()[2])
    return out


def code_hash(files: dict[str, bytes], convert) -> str | None:
    """conversation_manager.code_sha256() over a snapshot: servicemate/*.py (top level, without case_eval.py) in
    name order, then scripts/run_case.py."""
    names = sorted(p for p in files if p.startswith("servicemate/") and p.count("/") == 1 and p.endswith(".py")
                   and not p.endswith("case_eval.py"))
    if not names or "scripts/run_case.py" not in files:
        return None
    h = hashlib.sha256()
    for path in names + ["scripts/run_case.py"]:
        h.update(path.rsplit("/", 1)[-1].encode() + b"\0" + convert(files[path]))
    return h.hexdigest()


def file_hashes(files: dict[str, bytes], convert) -> dict[str, str]:
    return {p: hashlib.sha256(convert(b)).hexdigest() for p, b in files.items()}


def headers(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [e for e in (json.loads(x) for x in f if '"run_header"' in x) if e.get("event") == "run_header"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/log_provenance.md")
    args = parser.parse_args()
    prefix = git("rev-parse", "--show-prefix").strip()
    history = [line.split("\t") for line in git("log", "--reverse", "--format=%H\t%h\t%cs", "--", ".").splitlines()]
    blobs = Blobs()
    commits = []
    for full, short, day in history:
        files = snapshot(full, prefix, blobs)
        variants = {}
        for eol, convert in (("LF", lambda b: b), ("CRLF", crlf)):
            variants[eol] = {"code": code_hash(files, convert), "files": file_hashes(files, convert)}
        commits.append({"sha": short, "day": day, **{"variants": variants}})
    by_sha = {c["sha"]: c for c in commits}
    # The code in the working tree now, hashed as the run headers hash it: a run of code not committed yet.
    working = code_sha256()
    working_prompts = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT / "prompts").glob("*.md"))}

    def find(head: dict) -> dict:
        """The first commit (oldest) whose code, prompts and test data match the header, for either line ending."""
        prompts_dir = (head.get("settings") or {}).get("prompts_dir", "prompts")
        wanted_prompts = {f"{prompts_dir}/{name}": sha for name, sha in (head.get("prompts_sha256") or {}).items()}
        wanted_data = {TEST_DATA[k]: sha for k, sha in (head.get("test_data_sha256") or {}).items() if k in TEST_DATA}
        best = {"code": None, "prompts": None, "data": None}
        for c in commits:
            for eol, v in c["variants"].items():
                if head.get("code_sha256") and best["code"] is None and v["code"] == head["code_sha256"]:
                    best["code"] = (c["sha"], c["day"], eol)
                if wanted_prompts and best["prompts"] is None and \
                        all(v["files"].get(p) == s for p, s in wanted_prompts.items()):
                    best["prompts"] = (c["sha"], c["day"], eol)
                if wanted_data and best["data"] is None and all(v["files"].get(p) == s for p, s in wanted_data.items()):
                    best["data"] = (c["sha"], c["day"], eol)
        return best

    groups = defaultdict(list)
    for path in sorted((ROOT / "logs").glob("*.jsonl")):
        if path.name.startswith("dev_"):
            continue
        for head in headers(path):
            llm = head.get("llm") or {}
            key = (path.name, head.get("git_commit") or "-", head.get("code_sha256") or "-",
                   json.dumps(head.get("prompts_sha256") or {}, sort_keys=True),
                   llm.get("model", "-"), llm.get("revision") or "-")
            groups[key].append(head)

    def show(found, start: str, code: str | None = None, here: bool = False) -> str:
        """The commit to cite. A clean start commit that holds the logged code is cited itself (the code may have
        been committed earlier and left unchanged since). here: the files are those of the working tree now."""
        if found is None:
            if (code and code == working) or here:
                return "the working tree (not committed yet)"
            return "**not in any commit**"
        sha, day, _ = found
        base = start.split("+")[0]
        if base == sha:
            return f"`{sha}` ({day}) = start"
        if code and "+" not in start and base in by_sha and \
                any(v["code"] == code for v in by_sha[base]["variants"].values()):
            return f"`{base}` = start (unchanged since `{sha}`, {day})"
        return f"`{sha}` ({day})"

    rows, counts = [], defaultdict(int)
    for (log, start, code, _, model, revision), heads in groups.items():
        head = heads[0]
        found = find(head)
        eols = sorted({f[2] for f in found.values() if f})
        days = sorted({h["ts"][:10] for h in heads})
        if code == "-":
            code_cell = "not logged (logged from Task 3 on)"
        else:
            code_cell = show(found["code"], start, code)
            counts["code found" if found["code"] else "code in the working tree" if code == working
                   else "code missing"] += 1
        counts["runs"] += len(heads)
        rows.append([f"`{log}`", len(heads), days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}", f"`{start}`",
                     f"`{code[:12]}`" if code != "-" else "-", code_cell,
                     show(found["prompts"], start, here=head.get("prompts_sha256") == working_prompts),
                     show(found["data"], start), ", ".join(eols) or "-",
                     f"{model.split('/')[-1]} `{revision[:8]}`" if revision != "-" else model.split("/")[-1]])
    groups_with_code = counts["code found"] + counts["code in the working tree"] + counts["code missing"]
    lines = ["# Log provenance (generated)", "",
             "Generated by `python scripts/log_provenance.py` from the run headers of every log in `logs/` "
             "(`logs/dev_*` are scratch runs and are left out) and the git history of this folder; do not edit by "
             "hand. One row per log and distinct code, prompts and model. *Git at start*: the commit the run started "
             "from (`+uncommitted`: the working tree had changes). *Code*, *Prompts*, *Test data*: the first commit "
             "whose files give exactly the hashes in the run header (`= start`: the start commit itself). A run that "
             "started from uncommitted changes is thereby tied to the commit that later recorded them. *Line endings*: "
             "the runs hashed Windows checkouts (CRLF); the same files in git have LF endings. To repeat a run, check "
             "out the commit in the Code column and use the command in the README section of its task, with the "
             "settings in the run header (`settings`) as `SM_*` environment variables.", "",
             f"{counts['runs']} runs in {len(rows)} groups; of the {groups_with_code} groups that logged a code hash, "
             f"{counts['code found']} match a commit, {counts['code in the working tree']} the working tree not "
             f"committed yet (`{working[:12]}`) and {counts['code missing']} neither.", "",
             "| Log | Runs | Date | Git at start | Code SHA-256 | Code | Prompts | Test data | Line endings | Model |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    missing = defaultdict(list)
    for row in rows:
        if row[5] == "**not in any commit**":
            missing[row[4]].append(row[0])
    if missing:
        lines += ["", "Code in no commit: " + "; ".join(f"{code} ({', '.join(dict.fromkeys(logs))})"
                                                       for code, logs in missing.items()) +
                  ". These runs used working-tree code that was changed again before the next commit, so no commit "
                  "holds it exactly; their numbers describe that code and are kept as the record of those "
                  "experiments. Results that describe the final code come only from runs whose code is in a commit.",
                  "", "A prompt set in no commit (Tasks 1 and 2) is a prompt variant tried during development and "
                  "changed again before it was committed; [`task2_prompting.md`](task2_prompting.md) names the "
                  "variant each of those logs used, and the variant files are in `prompts/variants/`."]
    if counts["code in the working tree"]:
        lines += ["", f"Runs of the working tree (`{working[:12]}`): their code is not committed yet. Once it is (the "
                  "submission commit, tagged `assignment-1`), running this script again names that commit."]
    (ROOT / args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {args.out}: {counts['runs']} runs, {len(rows)} groups, code found {counts['code found']}, "
          f"working tree {counts['code in the working tree']}, missing {counts['code missing']}")


if __name__ == "__main__":
    sys.exit(main())
