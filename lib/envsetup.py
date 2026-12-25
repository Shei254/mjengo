"""A worktree's own build environment: caches that one job, or one attempt at a worker's task, writes and nobody else sees.

Declared per ecosystem in the config (worktree.isolate), for example ["maven", "pnpm", "gradle"], or an object
{"maven": {"cache": "/fast/disk", "shared": "/opt/m2"}}:

  maven   each job gets -Dmaven.repo.local=<cache>/<job> and -Dmaven.repo.local.tail=<shared repository> in a
          git-excluded .mvn/maven.config of its worktree (needs Maven 3.9 or newer): what it installs stays in its own
          repository, what it only reads comes from the shared one
  npm, pnpm, yarn
          a real install in the worktree from the package manager's shared download cache, never a link to the
          main checkout's node_modules; any such links are removed first, and only the links
  gradle  its own project cache folder (org.gradle.projectcachedir, through GRADLE_OPTS)

The caches are removed when the job ends. The folders are <cache>/<ecosystem>/<project>/<job>, <cache> being
~/.cache/mjengo unless the entry or $MJENGO_CACHE says otherwise.
"""

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import common

ECOSYSTEMS = ("maven", "npm", "pnpm", "yarn", "gradle")
NODE = ("npm", "pnpm", "yarn")
SAFE_JOB = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def normalize(isolate):
    """{ecosystem: options} from the list or object the config holds; unknown names are dropped here and reported by
    common.problems."""
    if isinstance(isolate, dict):
        return {k: (v if isinstance(v, dict) else {}) for k, v in isolate.items() if k in ECOSYSTEMS}
    return {k: {} for k in (isolate or []) if k in ECOSYSTEMS}


def cache_folder(repo, ecosystem, options, job_id):
    if not SAFE_JOB.match(job_id):
        raise common.Refused(f"{job_id!r} is not a job id")
    root = Path(options.get("cache") or os.environ.get("MJENGO_CACHE") or Path.home() / ".cache" / "mjengo")
    repo = Path(repo).resolve()
    project = f"{re.sub(r'[^A-Za-z0-9._-]', '_', repo.name)[:40]}-{hashlib.sha256(str(repo).encode()).hexdigest()[:8]}"
    return root / ecosystem / project / job_id


def maven_version():
    """(major, minor) of the mvn on PATH, or None when there is none or it says nothing readable."""
    try:
        res = subprocess.run(["mvn", "-v"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"Apache Maven (\d+)\.(\d+)", res.stdout)
    return (int(m.group(1)), int(m.group(2))) if m else None


def wrapper_version(worktree):
    """(has a wrapper, (major, minor) of the Maven it downloads or None): ./mvnw runs that one, whatever mvn the machine has."""
    path = Path(worktree) / ".mvn" / "wrapper" / "maven-wrapper.properties"
    if not path.is_file():
        return False, None
    m = re.search(r"^\s*distributionUrl\s*=.*apache-maven-(\d+)\.(\d+)", path.read_text(errors="replace"), re.M)
    return True, (int(m.group(1)), int(m.group(2))) if m else None


def _exclude(worktree, line):
    res = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"], cwd=worktree,
                         capture_output=True, text=True)
    if res.returncode != 0:
        return
    path = Path(res.stdout.strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    have = path.read_text().splitlines() if path.exists() else []
    if line not in have:
        with open(path, "a") as f:
            f.write(line + "\n")


def _tracked(worktree, rel):
    return subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=worktree, capture_output=True).returncode == 0


def setup_maven(repo, worktree, job_id, options):
    wrapped, version = wrapper_version(worktree)
    if not wrapped:
        version = maven_version()
    if version and version < (3, 9):
        return f"maven: Maven {version[0]}.{version[1]} found, 3.9 or newer is needed for maven.repo.local.tail; not isolated"
    config = Path(worktree) / ".mvn" / "maven.config"
    if config.exists() and _tracked(worktree, ".mvn/maven.config"):
        return "maven: .mvn/maven.config is tracked by the project; not overwritten, so this job is not isolated"
    own = cache_folder(repo, "maven", options, job_id)
    own.mkdir(parents=True, exist_ok=True)
    shared = options.get("shared") or str(Path.home() / ".m2" / "repository")
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"-Dmaven.repo.local={own}\n-Dmaven.repo.local.tail={shared}\n")
    _exclude(worktree, "/.mvn/maven.config")
    return f"maven: own repository {own}, reading {shared}" + ("" if version else " (Maven's version is unknown here: not checked)")


def setup_gradle(repo, worktree, job_id, options):
    own = cache_folder(repo, "gradle", options, job_id)
    own.mkdir(parents=True, exist_ok=True)
    return f"gradle: own project cache folder {own}"


def link(repo, worktree, patterns):
    """Link the main checkout's folders that match the patterns (config worktree.link) into a worktree, so a build there
    doesn't install them again."""
    repo, worktree = Path(repo), Path(worktree)
    for pattern in patterns:
        for source in sorted(repo.glob(pattern)):
            rel = source.relative_to(repo)
            target = worktree / rel
            if source.exists() and not target.exists() and not target.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(source)
                _exclude(worktree, f"/{rel}")  # git doesn't ignore a symlink with a `node_modules/` pattern


def remove_node_links(worktree):
    """Remove every symlink called node_modules in the worktree (outside .git and any node_modules) and return their
    paths. Only links: a real folder is never touched, and a link is removed itself, never followed."""
    gone = []
    for dirpath, dirnames, filenames in os.walk(worktree, followlinks=False):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            if name == "node_modules" and p.is_symlink():
                p.unlink()
                gone.append(str(p.relative_to(worktree)))
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules")]
    return sorted(gone)


def install_commands(worktree, isolate):
    """[(folder, command)]: the real install each declared package manager needs in the worktree (its root, or the
    option "dirs"). Locked installs when there is a lock file."""
    out = []
    for eco in NODE:
        if eco not in isolate:
            continue
        for rel in isolate[eco].get("dirs") or ["."]:
            d = Path(worktree) / rel
            if not (d / "package.json").exists():
                continue
            if eco == "pnpm":
                cmd = "pnpm install --frozen-lockfile" if (d / "pnpm-lock.yaml").exists() else "pnpm install"
            elif eco == "yarn":
                berry = (d / ".yarnrc.yml").exists()
                cmd = ("yarn install --immutable" if berry else "yarn install --frozen-lockfile") if (d / "yarn.lock").exists() \
                    else "yarn install"
            else:
                cmd = "npm ci" if (d / "package-lock.json").exists() else "npm install"
            out.append((str(d), cmd))
    return out


def setup_commands(worktree, settings):
    """[(folder, command)]: what a fresh checkout needs before its tests can run, from the config's worktree settings: the
    installs worktree.isolate asks for, then worktree.setup. An install that setup itself starts with is not run twice."""
    setup = (settings["setup"] or "").strip()
    installs = [(folder, command) for folder, command in install_commands(worktree, normalize(settings["isolate"]))
                if not (Path(folder) == Path(worktree) and setup.startswith(" ".join(command.split()[:2])))]
    return installs + ([(str(worktree), setup)] if setup else [])


def prepare_task(repo, worktree, name, settings):
    """Set the worktree of one attempt at a worker's task up as a job's is, under the attempt's own name: the linked
    folders, its own maven repository, no node_modules links where installs are real (setup_commands lists those). Gradle
    needs nothing: each worktree has its own .gradle, and GRADLE_OPTS would not reach a worker's shell."""
    link(repo, worktree, settings["link"])
    isolate = normalize(settings["isolate"])
    if any(e in isolate for e in NODE):
        remove_node_links(worktree)
    return [setup_maven(repo, worktree, name, isolate["maven"])] if "maven" in isolate else []


def prepare(repo, worktree, job_id, isolate):
    """Set a job's worktree up for its isolation; returns a line per ecosystem saying what was done. The installs
    themselves are listed by install_commands and run by factory-job env --install."""
    isolate = normalize(isolate)
    notes = []
    if "maven" in isolate:
        notes.append(setup_maven(repo, worktree, job_id, isolate["maven"]))
    if "gradle" in isolate:
        notes.append(setup_gradle(repo, worktree, job_id, isolate["gradle"]))
    if any(e in isolate for e in NODE):
        gone = remove_node_links(worktree)
        notes.append("node: " + (f"removed link(s) {', '.join(gone)}; " if gone else "") +
                     "install in the worktree (factory-job env --install) from the shared download cache")
    return notes


def job_env(repo, job_id, isolate):
    """Environment variables a job's checks run with: the isolation that is not a file in the worktree."""
    isolate = normalize(isolate)
    env = {}
    if "gradle" in isolate and job_id:
        own = cache_folder(repo, "gradle", isolate["gradle"], job_id)
        base = os.environ.get("GRADLE_OPTS", "")
        env["GRADLE_OPTS"] = (base + " " if base else "") + f"-Dorg.gradle.projectcachedir={own}"
    return env


def job_id_of(repo, cwd):
    """The job id when cwd is a job's worktree, else None."""
    p = Path(cwd).resolve()
    return p.name if p.parent == common.worktrees_dir(repo).resolve() else None


def cleanup(repo, job_id, isolate):
    """Remove the job's cache folders; returns the ones removed. Only folders named for this job under a cache root."""
    removed = []
    for eco, options in normalize(isolate).items():
        if eco in NODE:
            continue
        folder = cache_folder(repo, eco, options, job_id)
        if folder.name == job_id and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(str(folder))
    return removed
