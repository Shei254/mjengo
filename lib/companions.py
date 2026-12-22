"""The companion plugin (docs/companions.md): which skill each agent uses when it is on, and where it comes from.

Nothing of the companion's text lives here: the plugin is a dependency, installed by the user, never copied.
"""

REPO = "mattpocock/skills"
PLUGIN = "mattpocock-skills"
LICENSE = "MIT"
TESTED_VERSION = "1.3.2"
TESTED_SHA = "6634aff3416b6cd9cc6ac825ab68349096ff35eb"

# The command from the companion's README (its "Claude Code" install), and the marketplace form of the same.
INSTALL = [f"claude plugin install {PLUGIN}@claude-plugins-official"]
INSTALL_FROM_MARKETPLACE = [f"claude plugin marketplace add {REPO}", f"claude plugin install {PLUGIN}@mattpocock"]

# Agent name -> the companion skills it may use, in the order its prompt names them. Only skills a model can load are
# listed: to-spec, to-tickets, triage and grill-with-docs are marked person-only by the companion, so no agent names them.
USES = {
    "builder": ["tdd", "diagnosing-bugs"],
    "reviewer-code": ["code-review", "codebase-design"],
    "retro": ["writing-for-agents"],  # the retro agent arrives with the worker add-ons (M6)
    "orchestrator": ["grilling"],  # sharpening a new feature before its issue is created
}


def enabled(cfg):
    """Are the companions switched on in this (merged) config?"""
    return bool(cfg.get("companions", {}).get("enabled"))


def skills_for(agent, cfg):
    """The companion skills this agent uses under this config: none when they are off."""
    return list(USES.get(agent, [])) if enabled(cfg) else []
