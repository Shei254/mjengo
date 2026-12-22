"""The tracker seam: where issues come from and where a job's pull request lives.

`GitHub` is the one tracker today, through the `gh` CLI run in the project's checkout (so it uses the
checkout's origin). `factory-job` talks to a tracker only through the methods below. Markdown issues kept in
the repository, and a no-remote mode that merges into the base branch, are later milestones (docs/adr/0008):
they add classes here and a branch in `get_tracker`; nothing else in the scripts has to change.
"""

import json
import re

from common import ConfigError, run

MARKER = "<!-- factory -->"

TREE_QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n){
  number parent{number title url}
  blockedBy(first:100){nodes{number state}}
  subIssues(first:100){nodes{number title body url state labels(first:20){nodes{name}}
    blockedBy(first:100){nodes{number state}} subIssues(first:1){totalCount}
    comments(first:100){nodes{author{login} body createdAt}}}}
}}}"""


def closes(body):
    """Issue numbers GitHub closes when a PR with this body merges."""
    return {int(n) for n in re.findall(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)", body or "", re.I)}


class GitHub:
    def __init__(self, repo):
        self.repo = repo
        self._operator = None

    def gh(self, *args):
        return run(["gh", *args], cwd=self.repo).stdout

    def gh_json(self, *args):
        return json.loads(self.gh(*args))

    def operator(self):
        """The GitHub user running the factory. Its comments carry MARKER."""
        if self._operator is None:
            self._operator = self.gh("api", "user", "--jq", ".login").strip()
        return self._operator

    # ---- issues ----

    def fetch_issue(self, number):
        return self.gh_json("issue", "view", str(number), "--json",
                            "number,title,body,author,labels,state,url,comments")

    def fetch_tree(self, number):
        """The issue's parent and blockers, and its open sub-issues: a spec's tickets."""
        tree = self.gh_json("api", "graphql", "-f", f"query={TREE_QUERY}", "-F", "owner={owner}",
                            "-F", "name={repo}", "-F", f"n={number}")["data"]["repository"]["issue"]
        subs = tree["subIssues"]["nodes"]
        tree["is_spec"] = bool(subs)
        tree["tickets"] = [t for t in subs if t["state"] == "OPEN"]
        return tree

    def list_queue(self, label):
        return self.gh_json("issue", "list", "--label", label, "--state", "open", "--limit", "200",
                            "--json", "number,title")

    def comment(self, kind, number, body):
        self.gh(kind, "comment", str(number), "--body", f"{MARKER}\n{body}")

    def label(self, kind, number, add=None, remove=None):
        args = [kind, "edit", str(number)]
        if add:
            args += ["--add-label", add]
        if remove:
            args += ["--remove-label", remove]
        self.gh(*args)

    # ---- pull requests ----

    def in_flight_prs(self):
        """Open PRs that aren't the factory's, as (number, the issues they name as theirs)."""
        prs = self.gh_json("pr", "list", "--state", "open", "--limit", "100", "--json",
                           "number,title,body,headRefName")
        return [(p["number"], {int(n) for n in re.findall(r"\(#(\d+)\)", p["title"])} | closes(p["body"]))
                for p in prs if not p["headRefName"].startswith("factory/")]

    def open_prs_for_branch(self, branch):
        return self.gh_json("pr", "list", "--head", branch, "--state", "open", "--json", "number,url")

    def pr_state(self, number):
        return self.gh_json("pr", "view", str(number), "--json", "state")["state"]

    def pr_body(self, number):
        return self.gh_json("pr", "view", str(number), "--json", "body")["body"]

    def pr_is_draft(self, number):
        return self.gh_json("pr", "view", str(number), "--json", "isDraft")["isDraft"]

    def pr_ready(self, number):
        self.gh("pr", "ready", str(number))

    def pr_close(self, number):
        self.gh("pr", "close", str(number))

    def pr_merge(self, number, method, head):
        """Merge only if the PR's head is still `head`: whatever was pushed since was never tested."""
        self.gh("pr", "merge", str(number), f"--{method}", "--match-head-commit", head)


def get_tracker(config, repo):
    kind = config["tracker"]["type"]
    if kind == "github":
        return GitHub(repo)
    raise ConfigError(f"tracker.type {kind!r} isn't available yet: only \"github\" is")


class Lazy:
    """Built on first use, so a command that needs no tracker (job sync, job files) never needs gh."""

    def __init__(self, config, repo):
        self._args, self._real = (config, repo), None

    def __getattr__(self, name):
        if self._real is None:
            self._real = get_tracker(*self._args)
        return getattr(self._real, name)
