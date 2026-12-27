"""Read a repository and propose answers for `/factory init`, each with its evidence.

`detect(repo)` returns {"proposal": {...}, "evidence": {key: [str]}, "stacks": [...], "notes": [str]}. The proposal
has the shape `init_config.config_from_answers` takes, so the answers the user confirms go straight back in. Nothing
here runs the project's tools: it only reads files (package.json and workspaces, pom.xml, gradle files, Makefile,
pyproject.toml, go.mod, Cargo.toml, CI workflow files, AGENTS.md and CLAUDE.md, an older factory/ folder).
"""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", ".factory", "target", "build", "dist", "venv", ".venv", "__pycache__", ".idea",
             "vendor", ".gradle", ".worktrees", "tests", "test", "docs", "examples"}
KINDS = ("unit", "typecheck", "lint", "e2e")
SCRIPT_NAMES = {
    "unit": ["test", "test:unit", "unit"],
    "typecheck": ["typecheck", "type-check", "check-types", "tsc"],
    "lint": ["lint"],
    "e2e": ["e2e", "test:e2e", "e2e:test", "test:e2e:ci"],
}
UI_DEPS = {"react", "vue", "svelte", "next", "nuxt", "@angular/core", "solid-js", "vite", "preact", "astro",
           "react-native", "expo"}
CODE_GLOBS = ["*.ts", "*.tsx", "*.js", "*.jsx", "*.mjs", "*.vue", "*.svelte"]
CLASSIFY = [  # first match wins
    ("e2e", r"playwright|cypress|\be2e\b"),
    ("typecheck", r"\btsc\b|typecheck|type-check|\bmypy\b|pyright|cargo check"),
    ("lint", r"eslint|\blint\b|\bruff\b|flake8|clippy|go vet|checkstyle|prettier --check|spotless"),
    ("unit", r"pytest|\btest\b|vitest|jest|mvn .*(verify|test)|gradlew? .*(test|check)|go test|cargo test"),
]
RUNNERS = r"^(npm|pnpm|yarn|bun|npx|make|mvn|\./mvnw|\./gradlew|gradle|pytest|python3? -m|go|cargo|ruff|mypy|tox)\b"


def read(path):
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def classify(command):
    """The check kind a command line looks like (unit, typecheck, lint, e2e), or None."""
    if re.search(r"\b(install|ci|add)\b|pip |apt|brew|curl|chmod|echo ", command) and not re.search(r"\b(test|lint)\b", command.replace("install", "")):
        return None
    for kind, rx in CLASSIFY:
        if re.search(rx, command):
            return kind
    return None


def git_out(repo, *args):
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, errors="surrogateescape")
    return res.stdout.strip() if res.returncode == 0 else ""


def subdirs(repo):
    return sorted(p for p in Path(repo).iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))


def at(rel, command):
    return command if rel in ("", ".") else f"cd {shlex.quote(rel)} && {command}"


def prefix(rel):
    return "" if rel in ("", ".") else f"{rel}/"


def package_manager(repo, d):
    for base in (d, repo):
        for lock, pm in (("pnpm-lock.yaml", "pnpm"), ("pnpm-workspace.yaml", "pnpm"), ("yarn.lock", "yarn"),
                         ("bun.lockb", "bun"), ("bun.lock", "bun"), ("package-lock.json", "npm")):
            if (Path(base) / lock).exists():
                return pm, lock
    return "npm", "no lock file"


def pm_script(pm, script):
    if script == "test":
        return f"{pm} test"
    return f"{pm} run {shlex.quote(script)}"


def workspace_dirs(repo, d, pkg):
    """The package folders of a Node workspace, from package.json `workspaces` or pnpm-workspace.yaml."""
    globs = pkg.get("workspaces") or []
    if isinstance(globs, dict):
        globs = globs.get("packages", [])
    source = "package.json workspaces"
    yml = Path(d) / "pnpm-workspace.yaml"
    if not globs and yml.exists():
        globs = re.findall(r"^\s*-\s*['\"]?([^'\"#\n]+?)['\"]?\s*$", read(yml), re.M)
        source = "pnpm-workspace.yaml"
    found = []
    for g in globs:
        if g.startswith("!"):
            continue
        for p in sorted(Path(d).glob(g)):
            if (p / "package.json").exists() and p.name != "node_modules":
                found.append(p)
    return found, source


def known_host_names():
    """The names in the machine-wide hosts file, when there is one that reads."""
    import runners
    try:
        return [h["name"] for h in runners.load_hosts()]
    except Exception:  # no file, or a broken one: init reports that when remote is chosen
        return []


def node_stack(repo, d, rel):
    pkg_path = Path(d) / "package.json"
    try:
        pkg = json.loads(read(pkg_path))
    except ValueError:
        return None
    if not isinstance(pkg, dict):
        return None
    pm, lock = package_manager(repo, d)
    scripts = pkg.get("scripts") or {}
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    ev = [f"{prefix(rel)}package.json", f"package manager {pm} ({lock})"]
    commands = {}
    for kind in KINDS:
        for name in SCRIPT_NAMES[kind]:
            if name in scripts:
                commands[kind] = (at(rel, pm_script(pm, name)), f"{prefix(rel)}package.json script \"{name}\"")
                break
    if "typecheck" not in commands and "typescript" in deps and (Path(d) / "tsconfig.json").exists():
        tsc = {"pnpm": "pnpm exec tsc --noEmit", "yarn": "yarn tsc --noEmit"}.get(pm, "npx tsc --noEmit")
        commands["typecheck"] = (at(rel, tsc), f"typescript and {prefix(rel)}tsconfig.json")
    if "e2e" not in commands and any(list(Path(d).glob(g)) for g in ("playwright.config.*",)):
        commands["e2e"] = (at(rel, "npx playwright test"), f"{prefix(rel)}playwright.config")
    targets = []
    ui = set(UI_DEPS & set(deps))
    spaces, source = workspace_dirs(repo, d, pkg)
    if spaces:
        ev.append(f"{len(spaces)} workspace packages from {source}")
        for p in spaces:
            try:
                wp = json.loads(read(p / "package.json"))
            except ValueError:
                continue
            name, wscripts = wp.get("name") or p.name, wp.get("scripts") or {}
            # A monorepo's screens are in its workspace packages (an app's React or Expo), seldom in the root's deps.
            ui |= UI_DEPS & {**(wp.get("dependencies") or {}), **(wp.get("devDependencies") or {})}.keys()
            if "test" not in wscripts:
                continue
            q = shlex.quote(str(name))  # a repository's names are data: never let them reach the shell as syntax
            cmd = {"pnpm": f"pnpm --filter {q} test", "yarn": f"yarn workspace {q} test",
                   "bun": f"bun --filter {q} test"}.get(pm, f"npm test -w {q}")
            wrel = os.path.relpath(p, repo)
            targets.append({"name": name, "match": [f"{wrel}/**"], "command": at(rel, cmd),
                            "evidence": f"workspace {wrel}"})
        if "unit" not in commands:
            rec = {"pnpm": "pnpm -r test", "yarn": "yarn workspaces foreach run test"}.get(pm, "npm test --workspaces --if-present")
            commands["unit"] = (at(rel, rec), "every workspace package, " + source)
    elif "unit" in commands:
        targets.append({"name": f"{rel if rel not in ('', '.') else 'node'} tests", "match": [f"{prefix(rel)}**"] if rel not in ("", ".") else CODE_GLOBS,
                        "command": commands["unit"][0], "evidence": commands["unit"][1]})
    ui = sorted(ui)
    return {"kind": "node", "dir": rel, "pm": pm, "commands": commands, "targets": targets, "evidence": ev,
            "ui": ui, "scripts": scripts, "aggregates": bool(spaces)}


def maven_stack(repo, d, rel):
    text = read(Path(d) / "pom.xml")
    mvn = "./mvnw" if (Path(d) / "mvnw").exists() else "mvn"
    modules = re.findall(r"<module>\s*([^<\s]+)\s*</module>", text)
    ev = [f"{prefix(rel)}pom.xml" + (f" with {len(modules)} modules" if modules else ""), f"{mvn} chosen"]
    targets = [{"name": m, "match": [f"{prefix(rel)}{m}/**"], "command": at(rel, f"{mvn} -q -pl {shlex.quote(m)} -am -amd test"),
                "evidence": f"module {m} in pom.xml"} for m in modules]
    if not modules:
        targets = [{"name": "maven tests", "match": [f"{prefix(rel)}**"], "command": at(rel, f"{mvn} -q test"),
                    "evidence": "single-module pom.xml"}]
    return {"kind": "maven", "dir": rel, "commands": {"unit": (at(rel, f"{mvn} -q test"), f"{prefix(rel)}pom.xml")},
            "targets": targets, "evidence": ev, "ui": [], "aggregates": bool(modules)}


def gradle_stack(repo, d, rel):
    gw = "./gradlew" if (Path(d) / "gradlew").exists() else "gradle"
    settings = read(Path(d) / "settings.gradle") + read(Path(d) / "settings.gradle.kts")
    modules = []
    for line in re.findall(r"^\s*include\b(.*)$", settings, re.M):
        modules += [m.strip(":") for m in re.findall(r"[\"']([^\"']+)[\"']", line)]
    ev = [f"{prefix(rel)}gradle build files" + (f", {len(modules)} modules in settings" if modules else ""),
          f"{gw} chosen"]
    targets = [{"name": m, "match": [f"{prefix(rel)}{m.replace(':', '/')}/**"],
                "command": at(rel, f"{gw} {shlex.quote(':' + m + ':test')}"), "evidence": f"module {m} in settings.gradle"} for m in modules]
    if not modules:
        targets = [{"name": "gradle tests", "match": [f"{prefix(rel)}**"], "command": at(rel, f"{gw} test"),
                    "evidence": "single-project build"}]
    return {"kind": "gradle", "dir": rel, "commands": {"unit": (at(rel, f"{gw} test"), f"{gw} build files")},
            "targets": targets, "evidence": ev, "ui": [], "aggregates": bool(modules)}


def make_stack(repo, d, rel):
    text = read(Path(d) / "Makefile")
    names = set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", text, re.M))
    wanted = {"unit": ["test", "tests", "check"], "typecheck": ["typecheck", "types"], "lint": ["lint"], "e2e": ["e2e"]}
    commands = {}
    for kind, options in wanted.items():
        for n in options:
            if n in names:
                commands[kind] = (at(rel, f"make {n}"), f"{prefix(rel)}Makefile target \"{n}\"")
                break
    if not commands:
        return None
    return {"kind": "make", "dir": rel, "commands": commands, "targets": [], "evidence": [f"{prefix(rel)}Makefile"],
            "ui": []}


def python_stack(repo, d, rel):
    d = Path(d)
    pyproject, ini = read(d / "pyproject.toml"), read(d / "pytest.ini") + read(d / "tox.ini") + read(d / "setup.cfg")
    reqs = "".join(read(p) for p in d.glob("requirements*.txt"))
    has_tests = any(d.glob("tests/test_*.py")) or any(d.glob("test_*.py"))
    if not ("pytest" in pyproject + ini + reqs or has_tests):
        return None
    ev = [f"{prefix(rel)}{n}" for n in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini") if (d / n).exists()]
    if not (pyproject or ini or reqs or has_tests):
        return None
    ev.append("pytest" if "pytest" in pyproject + ini + reqs else "test files under tests/")
    commands = {"unit": (at(rel, "python3 -m pytest -q"), "pytest")}
    if "[tool.ruff" in pyproject or (d / "ruff.toml").exists():
        commands["lint"] = (at(rel, "ruff check ."), "ruff configuration")
    if "[tool.mypy" in pyproject or (d / "mypy.ini").exists():
        commands["typecheck"] = (at(rel, "mypy ."), "mypy configuration")
    elif "[tool.pyright" in pyproject or (d / "pyrightconfig.json").exists():
        commands["typecheck"] = (at(rel, "pyright"), "pyright configuration")
    targets = [{"name": "python tests", "match": [f"{prefix(rel)}*.py"], "command": commands["unit"][0],
                "evidence": "pytest"}]
    return {"kind": "python", "dir": rel, "commands": commands, "targets": targets, "evidence": ev, "ui": []}


def go_stack(repo, d, rel):
    if not (Path(d) / "go.mod").exists():
        return None
    return {"kind": "go", "dir": rel,
            "commands": {"unit": (at(rel, "go test ./..."), "go.mod"), "lint": (at(rel, "go vet ./..."), "go.mod")},
            "targets": [{"name": "go tests", "match": [f"{prefix(rel)}*.go"], "command": at(rel, "go test ./..."),
                         "evidence": "go.mod"}],
            "evidence": [f"{prefix(rel)}go.mod"], "ui": []}


def cargo_stack(repo, d, rel):
    if not (Path(d) / "Cargo.toml").exists():
        return None
    return {"kind": "cargo", "dir": rel,
            "commands": {"unit": (at(rel, "cargo test"), "Cargo.toml"), "typecheck": (at(rel, "cargo check"), "Cargo.toml"),
                         "lint": (at(rel, "cargo clippy"), "Cargo.toml")},
            "targets": [{"name": "rust tests", "match": [f"{prefix(rel)}*.rs"], "command": at(rel, "cargo test"),
                         "evidence": "Cargo.toml"}],
            "evidence": [f"{prefix(rel)}Cargo.toml"], "ui": []}


def stacks_in(repo, d, rel):
    out = []
    d = Path(d)
    if (d / "package.json").exists() and (s := node_stack(repo, d, rel)):
        out.append(s)
    if (d / "pom.xml").exists():
        out.append(maven_stack(repo, d, rel))
    if any((d / n).exists() for n in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")):
        out.append(gradle_stack(repo, d, rel))
    for fn in (python_stack, go_stack, cargo_stack):
        if s := fn(repo, d, rel):
            out.append(s)
    if (d / "Makefile").exists() and (s := make_stack(repo, d, rel)):
        # A Makefile's checks are used only when no other stack gives that check (see detect).
        out.append(s)
    return out


def ci_commands(repo):
    """(command, file) for each shell command in the CI workflow files."""
    files = sorted((Path(repo) / ".github" / "workflows").glob("*.y*ml")) + [
        p for p in (Path(repo) / ".gitlab-ci.yml", Path(repo) / ".circleci" / "config.yml") if p.exists()]
    found = []
    for f in files:
        lines = read(f).splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)(?:-\s*)?run:\s*(.*)$", line)
            if not m:
                continue
            body = m.group(2).strip()
            if body in ("|", ">", "|-", ">-", ""):
                indent = len(m.group(1))
                for nxt in lines[i + 1:]:
                    if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                        break
                    if nxt.strip():
                        found.append((nxt.strip(), str(f.relative_to(repo))))
            else:
                found.append((body, str(f.relative_to(repo))))
    return found


def doc_commands(repo):
    """(command, file) for backtick-quoted commands in AGENTS.md and CLAUDE.md."""
    found = []
    for name in ("AGENTS.md", "CLAUDE.md"):
        for c in re.findall(r"`([^`\n]+)`", read(Path(repo) / name)):
            if re.match(RUNNERS, c.strip()) and classify(c):
                found.append((c.strip(), name))
    return found


def base_branch(repo):
    ev = []
    head = git_out(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head.startswith("origin/"):
        return head[7:], ["origin/HEAD points at " + head]
    for cand in ("main", "master", "develop", "trunk"):
        if git_out(repo, "rev-parse", "--verify", "-q", f"refs/heads/{cand}") or \
                git_out(repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{cand}"):
            return cand, [f"branch {cand} exists"]
    cur = git_out(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return (cur or "main"), [f"current branch {cur}" if cur else "no branch found: default"]


# Folders and files whose changes a person should see before they merge: what can't be taken back, or costs most when wrong.
HOLD = [
    ("database migrations", r"migrations?|migrate"),
    ("access and identity", r"auth|authn|authz|authentication|authorization|oauth|identity|iam|security|permissions?|sessions?|accounts?"),
    ("money", r"payments?|billing|pricing|payouts?|checkout|invoic(e|es|ing)|wallets?"),
    ("deploy and hosting", r"deploy(ment)?s?|infra(structure)?|terraform|k8s|kubernetes|helm|ansible|docker"),
]
HOLD_FILES = r"(Dockerfile.*|(docker-)?compose.*\.ya?ml|fly\.toml|vercel\.json|netlify\.toml|render\.ya?ml|firestore\.rules|storage\.rules)"
NOT_CODE = r"tests?|__tests__|spec|e2e|fixtures?|mocks?|docs?|examples?|node_modules|vendor|dist|build"


def held_paths(repo):
    """[(glob, why)] of what auto-merge should leave to a person, from the names of the tracked folders and files. A name proves
    little, so `/factory init` shows the list and the user corrects it."""
    found = {}
    for f in git_out(repo, "-c", "core.quotePath=false", "ls-files").splitlines():
        parts = f.split("/")
        if any(re.fullmatch(NOT_CODE, d, re.I) or (d.startswith(".") and d != ".github") for d in parts[:-1]):
            continue
        if f.startswith(".github/workflows/"):
            found[".github/workflows/"] = "CI and what it deploys"
            continue
        why = next(((i, w) for i, d in enumerate(parts[:-1]) for w, name in HOLD if re.fullmatch(name, d, re.I)), None)
        if why:
            found.setdefault("/".join(parts[:why[0] + 1]) + "/", why[1])
        elif re.fullmatch(HOLD_FILES, parts[-1]):
            found[f] = "deploy and hosting"
    return sorted(found.items())


def screenshot_tool(repo, stacks):
    """(tool, command) for a screenshot tool the project already has: Playwright, the Storybook test-runner, Cypress.
    The command is a proposal the user confirms; nothing here runs it."""
    for s in stacks:
        if s["kind"] != "node":
            continue
        d = repo / s["dir"] if s["dir"] else repo
        try:
            pkg = json.loads((d / "package.json").read_text())
        except (OSError, ValueError):
            pkg = {}
        deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
        if "@playwright/test" in deps or any(d.glob("playwright.config.*")):
            return "Playwright", at(s["dir"], "npx playwright test --grep \"$MJENGO_SCREENS\"")
        if "@storybook/test-runner" in deps:
            return "Storybook test-runner", at(s["dir"], "npx test-storybook")
        if "cypress" in deps or any(d.glob("cypress.config.*")):
            return "Cypress", at(s["dir"], "npx cypress run --spec \"cypress/e2e/screens.cy.*\"")
    return None, None


def detect(repo):
    repo = Path(repo)
    evidence, notes = {}, []
    base, evidence["base_branch"] = base_branch(repo)

    remote = git_out(repo, "remote", "get-url", "origin")
    if "github.com" in remote:
        tracker, code_host = "github", "github"
        evidence["tracker"] = evidence["code_host"] = [f"origin is {remote}"]
    else:
        why = f"origin {remote} is not GitHub" if remote else "no origin remote"
        tracker, code_host = "markdown", "none"
        evidence["tracker"], evidence["code_host"] = [why], [why]
        notes.append("No GitHub remote: issues are markdown files in .factory/issues/ and, after approval, a job's branch is "
                     "merged into the base here, with no pull request. Choose GitHub Issues to use gh instead.")
    evidence["label"] = ["the plugin's default"]

    stacks = stacks_in(repo, repo, "")
    if not any(s.get("aggregates") for s in stacks):  # a workspace or multi-module root already covers its folders
        for d in subdirs(repo):
            stacks += stacks_in(repo, d, d.name)

    commands, kind_ev = {}, {}
    for kind in KINDS:
        parts = [(s["commands"][kind][0], s["commands"][kind][1]) for s in stacks if kind in s["commands"]
                 and s["kind"] != "make"]
        if not parts:
            parts = [(s["commands"][kind][0], s["commands"][kind][1]) for s in stacks if kind in s["commands"]]
        if not parts:
            for c, f in ci_commands(repo) + doc_commands(repo):
                if classify(c) == kind and re.match(RUNNERS, c):
                    parts = [(c, f"found in {f}")]
                    break
        if parts:
            # `cd` must not leak from one stack's command into the next one's
            commands[kind] = " && ".join(f"({c})" if len(parts) > 1 and c.startswith("cd ") else c for c, _ in parts)
            kind_ev[kind] = [e for _, e in parts]
        else:
            commands[kind] = None
            kind_ev[kind] = ["nothing found"]
    evidence["checks"] = {k: kind_ev[k] for k in KINDS}

    targets = [t for s in stacks for t in s["targets"] if s["kind"] != "make"]
    evidence["targets"] = [f"{t['name']}: {t['evidence']}" for t in targets] or ["none: the full suites stand in"]

    ui_deps = sorted({d for s in stacks for d in s["ui"]})
    has_screens = bool(ui_deps) or (repo / "index.html").exists()
    shot = None
    for s in stacks:
        for name in s.get("scripts", {}):
            if re.match(r"(screenshots?|screens|look)\b", name):
                shot = at(s["dir"], f"{package_manager(repo, repo / s['dir'])[0]} run {shlex.quote(name)}")
    tool = None
    if not shot:  # a tool that can take screens, proposed only: init never runs it without a yes
        tool, shot = screenshot_tool(repo, stacks)
    reference = next((n for n in ("prototype", "design", "designs", "mockups") if (repo / n).is_dir()), None)
    evidence["screens"] = ([f"UI dependencies: {', '.join(ui_deps)}"] if ui_deps else
                           ["index.html at the root"] if has_screens else ["no UI framework found"])
    if shot:
        evidence["screens"].append(f"screenshot {'tool: ' + tool if tool else 'script'}: {shot}")
    if tool:
        evidence["screens"].append("the command must save <screen>@<width>.png into $MJENGO_SCREENS_DIR for the names in "
                                   "$MJENGO_SCREENS (docs/config.md, \"Looking at screens\"): the tool's test or script reads them")
    if reference:
        evidence["screens"].append(f"reference design folder: {reference}/")

    context = [n for n in ("AGENTS.md", "CLAUDE.md") if (repo / n).exists()]
    evidence["context_files"] = [f"{n} exists" for n in context] or ["neither AGENTS.md nor CLAUDE.md exists"]
    if (repo / "factory").is_dir():
        notes.append("An older factory/ folder exists. The plugin keeps its state in .factory/; remove factory/ once "
                     "the plugin has built one job here.")
        evidence["factory_folder"] = sorted(p.name for p in (repo / "factory").iterdir())[:20]

    isolate = sorted({s["pm"] for s in stacks if s["kind"] == "node" and s["pm"] in ("npm", "pnpm", "yarn")}
                     | {s["kind"] for s in stacks if s["kind"] in ("maven", "gradle")})
    # a package manager that is isolated installs for real in each worktree; only the others may link the main checkout's folder
    links = [f"{prefix(s['dir'])}node_modules" for s in stacks if s["kind"] == "node" and s["pm"] not in isolate
             and (repo / s["dir"] / "node_modules").is_dir()]
    known_hosts = known_host_names()
    cpus = os.cpu_count() or 2
    hold = held_paths(repo)
    proposal = {
        "base_branch": base, "label": "factory", "tracker": tracker, "code_host": code_host,
        "checks": commands, "targets": [{k: t[k] for k in ("name", "match", "command")} for t in targets],
        "screens": {"has_screens": has_screens, "command": shot, "reference": reference},
        "runner": "local", "hosts": known_hosts, "isolate": isolate,
        "concurrency": 1 if cpus <= 2 else 2, "max_rounds": 3, "merge_auto": True,
        "held_paths": [path for path, _ in hold],
        "context_files": context or ["AGENTS.md", "CLAUDE.md"], "worktree_link": links, "companions": False,
    }
    evidence["runner"] = ["local is the default: bash in the worktree behind the machine-wide test queue",
                          (f"hosts file lists {', '.join(known_hosts)}: choose remote to use them" if known_hosts
                           else "no hosts file yet: choose remote to add a host (factory-init host-add)")]
    evidence["isolate"] = [f"{e}: each job gets its own cache" for e in isolate] or ["no maven, gradle or node project found"]
    evidence["concurrency"] = [f"{cpus} CPUs here"]
    evidence["companions"] = ["off until you say yes: the companion plugin is optional (docs/companions.md)"]
    evidence["max_rounds"] = ["the plugin's default"]
    evidence["merge_auto"] = ["the factory merges what every suite, reviewer and check passes; what changes a held path waits for you"]
    evidence["held_paths"] = [f"{path}: {why}" for path, why in hold] or [
        "nothing found by name: ask which folders hold access, money, personal data, migrations and deploys"]
    evidence["worktree_link"] = [f"{l} exists" for l in links] or ["no dependency folders to link"]
    return {"proposal": proposal, "evidence": evidence,
            "stacks": [{"kind": s["kind"], "dir": s["dir"] or ".", "evidence": s["evidence"]} for s in stacks],
            "notes": notes}
