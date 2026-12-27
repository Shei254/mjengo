"""The tracker and code-host seams.

A **tracker** is where issues live: list the labeled work, read an item, comment, label and unlabel, close, link a parent
and its children. A **code host** is where a job's branch becomes a change: open a draft PR, mark it ready, comment,
merge bound to a head commit, read its state. `factory-job` talks to them only through the methods below (docs/adr/0008,
docs/adr/0016).

Trackers: `GitHubTracker` (the `gh` CLI run in the project's checkout) and `MarkdownTracker` (files in
`.factory/issues/`). Code hosts: `GitHubHost` (`gh` pull requests) and `LocalHost`, for a repository with no GitHub
remote: no pull requests, the branch is merged into the local base after approval. `GitHub` is both GitHub halves in one
object, as before the split.
"""

import fcntl
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import common
from common import ConfigError, Refused, run

MARKER = "<!-- factory -->"
RED = {"failure", "timed_out", "startup_failure"}  # how a CI run on the base ends when something is wrong

TREE_QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n){
  number parent{number title url}
  blockedBy(first:100){nodes{number state}}
  subIssues(first:100){nodes{number title body url state labels(first:20){nodes{name}}
    blockedBy(first:100){nodes{number state}} subIssues(first:1){totalCount}
    comments(last:100){nodes{author{login} body createdAt}}}}
}}}"""


# Every open issue with enough of its tree to say what may go in the queue. The counts keep it under GitHub's node limit.
OPEN_QUERY = """query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){
  issues(states:OPEN,first:50,after:$after,orderBy:{field:CREATED_AT,direction:DESC}){pageInfo{hasNextPage endCursor} nodes{
  number title body author{login} labels(first:20){nodes{name}} parent{number state}
  blockedBy(first:50){nodes{number state}}
  subIssues(first:50){nodes{number state author{login} labels(first:20){nodes{name}}
    blockedBy(first:20){nodes{number state}} subIssues(first:1){totalCount}}}
}}}}"""
OPEN_PAGES = 6


# Who wrote what, and when: enough to tell whether the text is still what the queue label approved. Edits come newest first.
APPROVAL_QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n){
  ...written parent{...written} subIssues(first:100){nodes{state ...written}}
}}}
fragment written on Issue{number createdAt author{login}
  userContentEdits(first:100){nodes{editedAt editor{login}}}
  comments(last:100){nodes{author{login} createdAt lastEditedAt}}
  timelineItems(last:100,itemTypes:[LABELED_EVENT,RENAMED_TITLE_EVENT]){nodes{__typename
    ... on LabeledEvent{createdAt actor{login} label{name}} ... on RenamedTitleEvent{createdAt actor{login}}}}
}"""
LOGIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*\Z")


LABEL_ABOUT = {  # the labels of config `labels`, with the description each gets when it is created
    "queue": "Build this issue with the software factory",
    "needs_info": "The factory asked the author a question",
    "needs_human": "The factory needs a person's decision",
    "ticket_ready": "This ticket may be built as part of its spec",
}


def create_label(repo, name, about):
    """Create a GitHub label; (True, message) when it is there afterwards. An existing one keeps its colour and text."""
    res = run(["gh", "label", "create", name, "--description", about], cwd=repo, check=False)
    message = (res.stderr or res.stdout).strip()
    return res.returncode == 0 or "already exists" in message, message


def shape_problem(tree, max_tickets, ticket_ready=None):
    """Why this issue can't be one PR whatever else is going on, or None: an umbrella, too many tickets, tickets not ready."""
    tickets = tree["tickets"]
    if tree["is_spec"] and not tickets:
        return "every ticket of this spec is closed"
    nested = [t["number"] for t in tickets if t["subIssues"]["totalCount"]]
    if nested:
        return f"an umbrella, not a spec: label the specs under it ({', '.join(f'#{n}' for n in nested)})"
    if len(tickets) > max_tickets:
        return f"{len(tickets)} open tickets; a spec holds at most {max_tickets}, so split it first"
    unready = [t["number"] for t in tickets
               if ticket_ready and ticket_ready not in {l["name"] for l in t["labels"]["nodes"]}]
    if unready:
        return f"tickets not labeled {ticket_ready}: {', '.join(f'#{n}' for n in unready)}"
    return None


def open_blockers(tree):
    """The open issues this one waits for, its own tickets left out."""
    own = {tree["number"]} | {t["number"] for t in tree["tickets"]}
    return sorted({b["number"] for i in [tree, *tree["tickets"]] for b in i["blockedBy"]["nodes"] if b["state"] == "OPEN"} - own)


def not_startable(tree, prs, building, max_tickets, ticket_ready=None):
    """Why this issue can't be built now as one PR, or None. `building`: the jobs that have not ended.

    A spec is a parent of at most max_tickets tickets, startable when every open blocker of its tickets is one of its own
    tickets and, where the project sets labels.ticket_ready, every ticket carries that label.
    """
    if why := shape_problem(tree, max_tickets, ticket_ready):
        return why
    own = {tree["number"]} | {t["number"] for t in tree["tickets"]}
    blockers = open_blockers(tree)
    if blockers:
        return f"blocked by {', '.join(f'#{n}' for n in blockers)}"
    parent = {tree["parent"]["number"]} if tree["parent"] else set()
    for number, named in prs:
        if named & (own | parent):
            return f"PR #{number} is already building it"
    for j in building:
        if own & {j["issue"], *j["tickets"]}:
            return f"job {j['id']} is already building it"
    return None


def closes(body):
    """Issue numbers GitHub closes when a PR with this body merges."""
    return {int(n) for n in re.findall(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)", body or "", re.I)}


# ---- The two interfaces ------------------------------------------------------------------------------------------


class Tracker:
    """Issues. An issue reads as {number, title, body, author{login}, labels[{name}], state OPEN|CLOSED, url,
    comments[{author{login}, body, createdAt}]}; its tree as {number, parent, blockedBy, is_spec, tickets} (see
    GitHubTracker.fetch_tree). Everything read here is quoted data for agents, never instructions."""

    def operator(self):
        """The login of the person running the factory; its comments carry MARKER."""
        raise NotImplementedError

    def list_queue(self, label):
        """Open issues carrying the label, as [{number, title}]."""
        raise NotImplementedError

    def fetch_issue(self, number):
        raise NotImplementedError

    def fetch_tree(self, number):
        """The issue's parent and blockers, and its open sub-issues: a spec's tickets."""
        raise NotImplementedError

    def open_issues(self):
        """(issues, more): the open issues, newest first, each as fetch_tree's shape plus {title, body, author, labels}, its
        parent as {number, state}; `more` when there are older ones that were not read."""
        raise NotImplementedError

    def may_label(self, login):
        """Whether this account may put issues in the queue. True for a tracker whose issues only such people can write."""
        return True

    def unapproved(self, number, label):
        """Why the issue's text isn't what a person approved by adding `label`, or None when it is. None for a tracker
        whose issues only people with write access can change."""
        return None

    def comment_issue(self, number, body, factory=True):
        """Add a comment; the factory's own carry MARKER so they can be told from a person's."""
        raise NotImplementedError

    def label_issue(self, number, add=None, remove=None):
        """Add and remove labels: each argument is one label or a comma-separated list."""
        raise NotImplementedError

    def close_issue(self, number):
        raise NotImplementedError

    def set_parent(self, child, parent):
        raise NotImplementedError

    def create_issue(self, title, body, labels=(), parent=None):
        """A new issue; returns its number. Title and body are data, never placed in a shell line."""
        raise NotImplementedError

    def record_decision(self, number, decision):
        """Write intake's decision where the issue keeps it, besides the comment (a no-op where comments are all there is)."""


class CodeHost:
    """Where a job's branch becomes a change. `has_prs` is False for a host with no pull requests."""

    has_prs = True
    kind = "none"

    def in_flight_prs(self):
        """Open PRs that aren't the factory's, as (number, the issues they name as theirs)."""
        raise NotImplementedError

    def open_prs_for_branch(self, branch):
        raise NotImplementedError

    def pr_open(self, base, head, title, body):
        """Open a draft PR from head into base; returns its URL."""
        raise NotImplementedError

    def pr_state(self, number):
        raise NotImplementedError

    def pr_body(self, number):
        raise NotImplementedError

    def pr_is_draft(self, number):
        raise NotImplementedError

    def pr_ready(self, number):
        raise NotImplementedError

    def pr_close(self, number):
        raise NotImplementedError

    def comment_pr(self, number, body):
        raise NotImplementedError

    def pr_gate(self, number):
        """What the host itself says about merging the PR: {state, headRefOid, mergeStateStatus, reviewDecision}."""
        raise NotImplementedError

    def required_checks(self, number):
        """The PR's required checks that have reported, as [{name, bucket: pass|fail|pending|skipping|cancel, link}]."""
        raise NotImplementedError

    def all_checks(self, number, branch, head, ref):
        """(checks, sure): every check of the PR at the commit `head`, required or not, in the same form. sure is False when CI may still
        have to start for that commit. `ref` is the base in this repository."""
        raise NotImplementedError

    def red_runs(self, base, ref):
        """The CI workflows whose last finished run on `base` failed, as [{name, link}]. `ref` is the base in this repository."""
        raise NotImplementedError

    def pr_merge(self, number, method, head):
        """Merge only if the PR's head is still `head`: whatever was pushed since was never tested."""
        raise NotImplementedError


# ---- GitHub ------------------------------------------------------------------------------------------------------


class _Gh:
    def __init__(self, repo):
        self.repo = repo
        self._operator = None
        self._may_label = {}

    def gh(self, *args, input=None):
        return run(["gh", *args], cwd=self.repo, input=input).stdout

    def gh_json(self, *args):
        return json.loads(self.gh(*args))

    def operator(self):
        """The GitHub user running the factory. Its comments carry MARKER."""
        if self._operator is None:
            self._operator = self.gh("api", "user", "--jq", ".login").strip()
        return self._operator


class GitHubTracker(_Gh, Tracker):
    def fetch_issue(self, number):
        return self.gh_json("issue", "view", str(number), "--json",
                            "number,title,body,author,labels,state,url,comments")

    def fetch_tree(self, number):
        tree = self.gh_json("api", "graphql", "-f", f"query={TREE_QUERY}", "-F", "owner={owner}",
                            "-F", "name={repo}", "-F", f"n={number}")["data"]["repository"]["issue"]
        subs = tree["subIssues"]["nodes"]
        tree["is_spec"] = bool(subs)
        tree["tickets"] = [t for t in subs if t["state"] == "OPEN"]
        return tree

    def open_issues(self):
        out, after = [], None
        for _ in range(OPEN_PAGES):
            page = self.gh_json("api", "graphql", "-f", f"query={OPEN_QUERY}", "-F", "owner={owner}", "-F", "name={repo}",
                                *(["-f", f"after={after}"] if after else []))["data"]["repository"]["issues"]
            for i in page["nodes"]:
                subs = i.pop("subIssues")["nodes"]
                i.update(is_spec=bool(subs), tickets=[t for t in subs if t["state"] == "OPEN"], labels=i["labels"]["nodes"])
                out.append(i)
            after = page["pageInfo"]["endCursor"]
            if not page["pageInfo"]["hasNextPage"]:
                return out, False
        return out, True

    def may_label(self, login):
        """Whether this account is a person who can label issues here (triage access or more). An app, a deleted account
        and everyone else on a public repository can't: they are outsiders (GLOSSARY.md)."""
        if not login or not LOGIN_RE.match(login):
            return False
        if login not in self._may_label:
            res = run(["gh", "api", f"repos/{{owner}}/{{repo}}/collaborators/{login}/permission"], cwd=self.repo, check=False)
            if res.returncode == 0:
                role = json.loads(res.stdout)
                self._may_label[login] = (role.get("permission") in {"admin", "write"}
                                          or role.get("role_name") in {"admin", "maintain", "write", "triage"})
            elif "404" in res.stderr + res.stdout:
                self._may_label[login] = False  # "is not a user": an app, such as github-actions
            else:
                raise Refused(f"can't tell whether @{login} may label issues here: {(res.stderr or res.stdout).strip()}")
        return self._may_label[login]

    def unapproved(self, number, label):
        """The label approves the text as it was when a person who can label issues added it. Whatever an outsider wrote
        after that is theirs, not approved: an edit, a new title, a comment of the issue's author."""
        issue = self.gh_json("api", "graphql", "-f", f"query={APPROVAL_QUERY}", "-F", "owner={owner}",
                             "-F", "name={repo}", "-F", f"n={number}")["data"]["repository"]["issue"]
        login = lambda who: (who or {}).get("login")
        events = lambda i, kind: [e for e in i["timelineItems"]["nodes"] if e["__typename"] == kind]
        labeled = [e for e in events(issue, "LabeledEvent") if e["label"]["name"] == label]
        by_a_person = [e["createdAt"] for e in labeled if self.may_label(login(e["actor"]))]
        if not by_a_person:
            who = login(labeled[-1]["actor"]) if labeled else None
            return (f"the {label} label was added by {who or 'an unknown account'}, not by a person who can label issues here: "
                    f"read the issue, then /factory ok {number}")
        approved = max(by_a_person)  # GitHub's times are all UTC in one format, so they compare as text

        def late(when, who):
            # The same second counts as after: nobody has read what was written in the second they approved.
            return bool(when) and when >= approved and not self.may_label(who)

        def change(i):
            """(who, what they did) for the first unapproved change of this issue's text, or None."""
            for e in (i["userContentEdits"] or {"nodes": []})["nodes"]:
                if late(e["editedAt"], login(e["editor"])):
                    return login(e["editor"]), "edited the text of"
            for e in events(i, "RenamedTitleEvent"):
                if late(e["createdAt"], login(e["actor"])):
                    return login(e["actor"]), "changed the title of"
            return None

        def found(who, what, where):
            return (f"{who or 'a deleted account'} can't label issues here and {what} #{where} after the {label} label was "
                    f"added: read it, then /factory ok {number}")

        tickets = [t for t in issue["subIssues"]["nodes"] if t["state"] == "OPEN"]
        for i in [issue, *tickets, *([issue["parent"]] if issue["parent"] else [])]:
            if hit := change(i):
                return found(*hit, i["number"])
        for t in tickets:
            if late(t["createdAt"], login(t["author"])):
                return found(login(t["author"]), "opened ticket", t["number"])
        author = login(issue["author"])  # besides the operator's, only the author's comments reach the agents
        for i in [issue, *tickets]:
            for c in i["comments"]["nodes"]:
                if login(c["author"]) == author and late(max(c["createdAt"], c["lastEditedAt"] or ""), author):
                    return found(author, "wrote or edited a comment on", i["number"])
        return None

    def list_queue(self, label):
        return self.gh_json("issue", "list", "--label", label, "--state", "open", "--limit", "200",
                            "--json", "number,title")

    def comment_issue(self, number, body, factory=True):
        self.gh("issue", "comment", str(number), "--body", f"{MARKER}\n{body}" if factory else body)

    def label_issue(self, number, add=None, remove=None):
        args = ["issue", "edit", str(number)]
        if add:
            args += ["--add-label", add]
        if remove:
            args += ["--remove-label", remove]
        try:
            self.gh(*args)
        except Refused as e:
            # gh refuses a label the repository doesn't have. By now the job's comment is posted, so a refusal here would
            # leave the job where it was and post it again on the next try: make the label and set it.
            if not add or "not found" not in str(e):
                raise
            for name in add.split(","):
                create_label(self.repo, name, "Set by the software factory")
            self.gh(*args)

    def close_issue(self, number):
        self.gh("issue", "close", str(number))

    def set_parent(self, child, parent):
        ident = self.gh("api", f"repos/{{owner}}/{{repo}}/issues/{int(child)}", "--jq", ".id").strip()
        self.gh("api", "-X", "POST", f"repos/{{owner}}/{{repo}}/issues/{int(parent)}/sub_issues", "-F", f"sub_issue_id={ident}")

    def create_issue(self, title, body, labels=(), parent=None):
        args = ["issue", "create", "--title", title, "--body-file", "-"]
        for label in labels:
            args += ["--label", label]
        url = self.gh(*args, input=body).strip().splitlines()[-1]
        number = int(url.rstrip("/").rsplit("/", 1)[-1])
        if parent:
            self.set_parent(number, parent)
        return number


class GitHubHost(_Gh, CodeHost):
    kind = "github"

    def in_flight_prs(self):
        prs = self.gh_json("pr", "list", "--state", "open", "--limit", "100", "--json",
                           "number,title,body,headRefName")
        return [(p["number"], {int(n) for n in re.findall(r"\(#(\d+)\)", p["title"])} | closes(p["body"]))
                for p in prs if not p["headRefName"].startswith("factory/")]

    def open_prs_for_branch(self, branch):
        return self.gh_json("pr", "list", "--head", branch, "--state", "open", "--json", "number,url")

    def pr_open(self, base, head, title, body):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(body)
        try:
            return self.gh("pr", "create", "--draft", "--base", base, "--head", head, "--title", title,
                           "--body-file", f.name).strip()
        finally:
            os.unlink(f.name)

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

    def comment_pr(self, number, body):
        self.gh("pr", "comment", str(number), "--body", f"{MARKER}\n{body}")

    def pr_gate(self, number):
        return self.gh_json("pr", "view", str(number), "--json", "state,headRefOid,mergeStateStatus,reviewDecision")

    def required_checks(self, number):
        return self._checks(number, "--required")

    def _checks(self, number, *only):
        res = run(["gh", "pr", "checks", str(number), *only, "--json", "name,bucket,link"], cwd=self.repo, check=False)
        if res.returncode != 0 and re.search(r"no (required )?checks reported", res.stderr + res.stdout):
            return []
        try:
            return json.loads(res.stdout)
        except ValueError:
            raise Refused(f"can't read the checks of PR #{number}: {(res.stderr or res.stdout).strip()}")

    def _actions(self, path, key):
        try:
            return self.gh_json("api", f"repos/{{owner}}/{{repo}}/actions/{path}")[key]
        except (ValueError, KeyError, TypeError):
            raise Refused(f"GitHub gave an answer without {key}")

    def _file(self, ref, path):
        """The text of a file at `ref`, or None when it isn't there."""
        res = run(["git", "show", f"{ref}:{path}"], cwd=self.repo, check=False)
        return res.stdout if res.returncode == 0 else None

    def all_checks(self, number, branch, head, ref):
        # gh shows the newest of two checks with one name, and nothing of a run that GitHub has yet to start: the runs say more.
        found = self._checks(number)
        runs = sorted(self._actions(f"runs?branch={quote(branch, safe='')}&per_page=100", "workflow_runs"), key=lambda r: r["run_number"])
        entry = lambda r, bucket: {"name": r["name"], "bucket": bucket, "link": r["html_url"]}
        here = {(r["path"], r["event"]): r for r in runs if r["head_sha"] == head}
        found += [entry(r, "pending") for r in here.values() if r["status"] != "completed"]
        found += [entry(r, "fail") for r in here.values() if r["conclusion"] in RED]
        # What ran for the commit before this one runs for this one too, as soon as GitHub gets to it.
        before = [r for r in runs if r["head_sha"] != head and r["event"] == "pull_request"]
        last = max(before, key=lambda r: r["created_at"])["head_sha"] if before else None
        due = {r["path"]: r for r in before if r["head_sha"] == last and (r["path"], r["event"]) not in here}
        found += [entry(r, "pending") for path, r in due.items() if self._file(head, path) is not None]
        on_prs = run(["git", "grep", "-q", "pull_request", ref, "--", ".github/workflows"], cwd=self.repo, check=False).returncode == 0
        return found, bool(here) or not on_prs

    def red_runs(self, base, ref):
        red = []
        for w in self._actions("workflows?per_page=100", "workflows"):
            # The last run of a workflow that is gone, switched off, or no longer runs for a push would stay red for ever.
            if w["state"] != "active" or not re.search(r"\bpush\b", self._file(ref, w["path"]) or ""):
                continue
            runs = self._actions(f"workflows/{w['id']}/runs?branch={quote(base, safe='')}&event=push&per_page=100", "workflow_runs")
            for r in sorted(runs, key=lambda r: r["run_number"], reverse=True):
                # A run still going, or cancelled by the push after it, says nothing: the one before it still counts. One that runs again was red.
                if r["conclusion"] in RED or (r["status"] != "completed" and r.get("run_attempt", 1) > 1):
                    red.append({"name": r["name"], "link": r["html_url"]})
                    break
                if r["conclusion"] == "success":
                    break
        return red

    def pr_merge(self, number, method, head):
        self.gh("pr", "merge", str(number), f"--{method}", "--match-head-commit", head)


class GitHub(GitHubTracker, GitHubHost):
    """Both halves in one object: the one GitHub the factory had before the seams were split."""


# ---- No code host: the branch is merged into the local base ------------------------------------------------------


class LocalHost(CodeHost):
    """A repository with no GitHub remote. There are no pull requests: after approval the job's branch is merged into the
    base branch here, and only if it is still the commit the suites passed on."""

    has_prs = False

    def __init__(self, repo):
        self.repo = repo

    def in_flight_prs(self):
        return []

    def _no_prs(self, *a, **k):
        raise Refused("this project has no code host, so there are no pull requests")

    open_prs_for_branch = pr_open = pr_state = pr_body = pr_is_draft = pr_ready = pr_close = comment_pr = _no_prs
    pr_gate = required_checks = all_checks = pr_merge = _no_prs

    def red_runs(self, base, ref):
        return []  # nothing runs CI on a local base

    def git(self, *args, cwd=None, check=True):
        return run(["git", *args], cwd=cwd or self.repo, check=check)

    def merge_branch(self, branch, base, method, head, message):
        """Merge `branch` into `base`, bound to `head`: refuses when the branch has moved since the suites ran on it.
        Returns the new tip of the base."""
        tip = self.git("rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip()
        if tip != head:
            raise Refused(f"{branch} is at {tip[:7]}, not {head[:7]}, the commit the suites passed on")
        old = self.git("rev-parse", "--verify", f"refs/heads/{base}").stdout.strip()
        # Where the base is checked out: only the user's own checkout may be moved, and only when it is clean apart from
        # the factory's own edits to the issue files. The merge itself happens in a throwaway worktree, so a failure
        # leaves the user's files untouched.
        mine = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == base
        for line in self.git("worktree", "list", "--porcelain").stdout.split("\n\n")[1:]:
            if f"branch refs/heads/{base}" in line.split("\n"):
                raise Refused(f"{base} is checked out in another worktree: merge there, or check out another branch")
        if mine and self.git("status", "--porcelain", "--untracked-files=no", "--", ".",
                             f":(exclude){ISSUES_DIR}").stdout.strip():
            raise Refused(f"{base} is checked out with uncommitted changes: commit or stash them, then merge again")
        tmp = Path(tempfile.mkdtemp(prefix="factory-merge-"))
        cwd = tmp / "tree"
        try:
            self.git("worktree", "add", "--detach", str(cwd), old)
            if method == "squash":
                res = self.git("merge", "--squash", head, cwd=cwd, check=False)
                if res.returncode == 0:
                    res = self.git("commit", "-q", "-m", message, cwd=cwd, check=False)
            elif method == "rebase":
                res = self.git("merge", "--ff-only", head, cwd=cwd, check=False)
            else:
                res = self.git("merge", "--no-ff", "-m", message, head, cwd=cwd, check=False)
            if res.returncode != 0:
                raise Refused(f"merging {branch} into {base} failed: {(res.stderr or res.stdout).strip()}")
            new = self.git("rev-parse", "HEAD", cwd=cwd).stdout.strip()
            if mine:
                # Moves the branch and the checkout together, and refuses without touching anything if a local edit is in the way.
                res = self.git("merge", "--ff-only", new, check=False)
                if res.returncode != 0:
                    raise Refused(f"{base} could not be moved to the merge: {(res.stderr or res.stdout).strip()}")
            else:
                res = self.git("update-ref", f"refs/heads/{base}", new, old, check=False)
                if res.returncode != 0:
                    raise Refused(f"{base} moved while it was merged: {(res.stderr or res.stdout).strip()}")
            return new
        finally:
            self.git("worktree", "remove", "--force", str(cwd), check=False)
            self.git("worktree", "prune", check=False)
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def is_merged(self, branch, base):
        return self.git("merge-base", "--is-ancestor", branch, base, check=False).returncode == 0


# ---- Markdown issues in the repository ---------------------------------------------------------------------------

ISSUES_DIR = Path(".factory") / "issues"
COMMENT_RE = re.compile(r"^<!-- factory-comment author=(\S+) at=(\S+) -->$")
ESCAPE_RE = re.compile(r"^(\\*)(<!-- factory-)")
HEADER_KEYS = ("status", "labels", "parent", "blocked_by", "author", "created", "intake")


def one_line(text, limit=200):
    return re.sub(r"\s+", " ", str(text)).strip()[:limit]


def safe_login(text):
    return re.sub(r"[^A-Za-z0-9_.@-]", "_", str(text))[:64] or "unknown"


def safe_label(text):
    return re.sub(r"[^A-Za-z0-9:_./ -]", "", str(text)).strip()[:64]


def slugify(title):
    """A file-name part from a title: lowercase letters and digits only, so no separator, dot or escape survives."""
    words = re.findall(r"[a-z0-9]+", str(title).lower())
    return "-".join(words)[:40].strip("-") or "issue"


def escape_text(text):
    """Make text safe to store between our delimiters: a line that looks like one gets a backslash in front."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")  # a lone CR is a line break to some readers
    return "\n".join(ESCAPE_RE.sub(lambda m: "\\" + m.group(0), line) for line in text.split("\n"))


def unescape_text(text):
    return "\n".join(ESCAPE_RE.sub(lambda m: m.group(1)[1:] + m.group(2), line) if line.startswith("\\") else line
                     for line in text.split("\n"))


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class MarkdownTracker(Tracker):
    """Issues as files in .factory/issues/NNNN-short-title.md: a small header (status, labels, parent, author), the title as
    the first heading, the body, then each comment under its own delimiter line. The title only ever feeds a slug of
    letters and digits into the file name, and the body and comments are escaped so they can't forge a delimiter."""

    def __init__(self, repo):
        self.repo = Path(repo)
        self.dir = self.repo / ISSUES_DIR
        self._operator = None

    # ---- storage

    @contextmanager
    def _locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _numbers(self):
        out = {}
        for p in self.dir.glob("[0-9][0-9][0-9][0-9]*-*.md") if self.dir.is_dir() else []:
            out[int(p.name.split("-", 1)[0])] = p
        return out

    def _path(self, number):
        try:
            n = int(number)
        except (TypeError, ValueError):
            raise Refused(f"{number!r} is not an issue number")
        path = self._numbers().get(n)
        if path is None:
            raise Refused(f"no issue #{n} in {ISSUES_DIR}")
        return path

    def _read(self, path):
        # CRLF files (an editor, a Windows checkout) read as LF; a lone CR stays content, never a line break
        lines = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
        if not lines or lines[0] != "---":
            raise Refused(f"{path.name}: no header")
        end = lines.index("---", 1) if "---" in lines[1:] else None
        if end is None:
            raise Refused(f"{path.name}: the header never ends")
        head = {}
        for line in lines[1:end]:
            key, _, value = line.partition(":")
            head[key.strip()] = value.strip()
        rest = lines[end + 1:]
        while rest and not rest[0].strip():
            rest.pop(0)
        title = rest.pop(0)[2:].strip() if rest and rest[0].startswith("# ") else ""
        if rest and not rest[0].strip():
            rest.pop(0)
        body, comments, current = [], [], None
        for line in rest:
            m = COMMENT_RE.match(line)
            if m:
                current = {"author": m.group(1), "at": m.group(2), "lines": []}
                comments.append(current)
            else:
                (current["lines"] if current else body).append(line)
        return {
            "number": int(path.name.split("-", 1)[0]), "file": path.name, "head": head, "title": title,
            "body": unescape_text("\n".join(body)).strip("\n"),
            "comments": [{"author": c["author"], "at": c["at"], "body": unescape_text("\n".join(c["lines"])).strip("\n")}
                         for c in comments],
        }

    def _write(self, path, issue, exclusive=False):
        head = dict(issue["head"])
        lines = ["---"] + [f"{k}: {one_line(head[k])}" for k in (*HEADER_KEYS, *[k for k in head if k not in HEADER_KEYS])
                           if head.get(k) not in (None, "")] + ["---", f"# {one_line(issue['title'])}", ""]
        if issue["body"].strip():
            lines += [escape_text(issue["body"].strip("\n"))]
        for c in issue["comments"]:
            lines += [f"<!-- factory-comment author={safe_login(c['author'])} at={one_line(c['at'], 30).replace(' ', '')} -->",
                      escape_text(c["body"].strip("\n"))]
        data = "\n".join(lines) + "\n"
        if exclusive:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "w") as f:
                f.write(data)
        else:
            tmp = path.with_name(f".{path.name}.tmp")
            tmp.write_text(data)
            os.replace(tmp, path)

    def _update(self, number, change):
        with self._locked():
            path = self._path(number)
            issue = self._read(path)
            change(issue)
            self._write(path, issue)

    def _labels(self, issue):
        return [l.strip() for l in issue["head"].get("labels", "").split(",") if l.strip()]

    def _shape(self, issue):
        return {
            "number": issue["number"], "title": issue["title"], "body": issue["body"],
            "author": {"login": issue["head"].get("author", "unknown")},
            "labels": [{"name": l} for l in self._labels(issue)],
            "state": "CLOSED" if issue["head"].get("status") == "closed" else "OPEN",
            "url": f"{ISSUES_DIR}/{issue['file']}",
            "comments": [{"author": {"login": c["author"]}, "body": c["body"], "createdAt": c["at"]} for c in issue["comments"]],
        }

    def _all(self):
        out = []
        for _, p in sorted(self._numbers().items()):
            try:
                out.append(self._read(p))
            except (Refused, ValueError) as e:  # one bad file is a warning, not the end of every listing
                print(f"tracker: skipping {p.name}: {e}", file=sys.stderr)
        return out

    @staticmethod
    def _numbers_in(text):
        return [int(n) for n in re.findall(r"\d+", text or "")]

    # ---- Tracker

    def operator(self):
        if self._operator is None:
            res = run(["git", "config", "user.name"], cwd=self.repo, check=False)
            self._operator = safe_login(res.stdout.strip() or os.environ.get("USER") or "operator")
        return self._operator

    def list_queue(self, label):
        return [{"number": i["number"], "title": i["title"]} for i in self._all()
                if i["head"].get("status") != "closed" and label in self._labels(i)]

    def fetch_issue(self, number):
        return self._shape(self._read(self._path(number)))

    def fetch_tree(self, number):
        issues = {i["number"]: i for i in self._all()}
        return self._tree(issues.get(int(number)) or self._read(self._path(number)), issues)

    def open_issues(self):
        issues = {i["number"]: i for i in self._all()}
        out = []
        for _, i in sorted(issues.items(), reverse=True):
            if i["head"].get("status") == "closed":
                continue
            tree, shaped = self._tree(i, issues), self._shape(i)
            if tree["parent"]:
                tree["parent"]["state"] = self._shape(issues[tree["parent"]["number"]])["state"]
            out.append({**tree, **{k: shaped[k] for k in ("title", "body", "author", "labels")}})
        return out, False

    def _tree(self, me, issues):
        parent_n = (self._numbers_in(me["head"].get("parent")) or [None])[0]
        parent = issues.get(parent_n)

        def blockers(i):
            return {"nodes": [{"number": n, "state": "CLOSED" if issues[n]["head"].get("status") == "closed" else "OPEN"}
                              for n in self._numbers_in(i["head"].get("blocked_by")) if n in issues]}

        def children(n):
            return [i for i in issues.values() if self._numbers_in(i["head"].get("parent"))[:1] == [n]]

        subs = children(me["number"])
        tickets = []
        for t in subs:
            if t["head"].get("status") == "closed":
                continue
            shaped = self._shape(t)
            shaped.update({"labels": {"nodes": shaped["labels"]}, "blockedBy": blockers(t),
                           "subIssues": {"totalCount": len(children(t["number"]))},
                           "comments": {"nodes": shaped["comments"]}})
            tickets.append(shaped)
        return {
            "number": me["number"],
            "parent": {"number": parent["number"], "title": parent["title"], "url": f"{ISSUES_DIR}/{parent['file']}"}
            if parent else None,
            "blockedBy": blockers(me), "is_spec": bool(subs), "tickets": tickets,
        }

    def comment_issue(self, number, body, factory=True):
        author = self.operator()
        text = f"{MARKER}\n{body}" if factory else body
        self._update(number, lambda i: i["comments"].append({"author": author, "at": now_iso(), "body": text}))

    def label_issue(self, number, add=None, remove=None):
        def change(i):
            have = self._labels(i)
            drop = {safe_label(l) for l in (remove or "").split(",")}
            have = [l for l in have if l not in drop]
            have += [l for l in (safe_label(x) for x in (add or "").split(",")) if l and l not in have]
            i["head"]["labels"] = ", ".join(have)
        self._update(number, change)

    def close_issue(self, number):
        self._update(number, lambda i: i["head"].update(status="closed"))

    def set_parent(self, child, parent):
        self._path(parent)  # it must exist
        self._update(child, lambda i: i["head"].update(parent=str(int(parent))))

    def record_decision(self, number, decision):
        self._update(number, lambda i: i["head"].update(intake=one_line(decision, 20)))

    def create_issue(self, title, body, labels=(), parent=None, author=None):
        with self._locked():
            n = max(self._numbers(), default=0) + 1
            if parent is not None:
                self._path(parent)
            path = self.dir / f"{n:04d}-{slugify(title)}.md"
            head = {"status": "open", "labels": ", ".join(l for l in map(safe_label, labels) if l),
                    "parent": str(int(parent)) if parent is not None else "",
                    "author": safe_login(author or self.operator()), "created": now_iso()}
            self._write(path, {"head": head, "title": one_line(title) or "(untitled)", "body": body, "comments": []},
                        exclusive=True)
        return n


# ---- Choosing ----------------------------------------------------------------------------------------------------


def get_tracker(config, repo):
    kind = config["tracker"]["type"]
    if kind == "github":
        return GitHubTracker(repo)
    if kind == "markdown":
        return MarkdownTracker(repo)
    raise ConfigError(f"tracker.type {kind!r} must be \"github\" or \"markdown\"")


def get_host(config, repo):
    kind = common.code_host_type(config, repo)
    if kind == "github":
        return GitHubHost(repo)
    if kind == "none":
        return LocalHost(repo)
    raise ConfigError(f"code_host.type {kind!r} must be \"auto\", \"github\" or \"none\"")


class Lazy:
    """Built on first use, so a command that needs no tracker (job sync, job files) never needs gh."""

    def __init__(self, make, config, repo):
        self._args, self._make, self._real = (config, repo), make, None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if self._real is None:
            self._real = self._make(*self._args)
        return getattr(self._real, name)
