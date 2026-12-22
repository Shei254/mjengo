"""Companion skills: the config key, the per-agent prompt sections, init's question, and the docs naming the source."""

import json
import re

import pytest

import common
import companions
import init_config
from conftest import BIN, PLUGIN, Project

AGENTS = ["builder", "reviewer-code"]
PERSON_ONLY = ["to-spec", "to-tickets", "triage", "grill-with-docs"]  # the companion keeps a model from loading these


def section(agent):
    text = (PLUGIN / "agents" / f"{agent}.md").read_text()
    m = re.search(r"^## Companion skills\n(.*?)(?=^## )", text, re.S | re.M)
    assert m, f"{agent} has no Companion skills section"
    return text, m.group(1)


def test_companions_are_off_by_default_and_validated():
    assert companions.enabled(common.merge_config({})) is False
    assert companions.enabled(common.merge_config({"companions": {"enabled": True}})) is True
    assert common.problems(common.merge_config({"companions": {"enabled": "yes"}}))
    assert common.problems(common.merge_config({"companions": True}))


@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_prompt_with_and_without_companions(agent, on):
    cfg = common.merge_config({"companions": {"enabled": on}})
    text, sec = section(agent)
    named = companions.USES[agent]
    assert companions.skills_for(agent, cfg) == (named if on else [])
    # the prompt names exactly the skills the table gives, and is conditional on the config and the Skill tool
    assert all(f"`{s}`" in sec for s in named)
    assert "companions.enabled" in sec and "Skill tool" in sec and "otherwise work as" in sec
    # its own contract wins, and the agent can load a skill at all
    assert "output contract wins" in sec
    # the contract the section defers to really comes after it
    assert "exactly the ones below" in sec
    assert text.index("Companion skills") < text.index("reply with one line")
    assert re.search(r"^tools: .*\bSkill\b", text, re.M)
    # without companions the prompt still carries its whole contract: first-line verdicts and files are outside the section
    assert "When you're done, reply with one line" in text and "When you're done, reply with one line" not in sec


def test_the_other_agents_have_no_companion_section():
    for name in ("approver", "intake", "spec-writer", "reviewer-security", "reviewer-ux", "reviewer-ui"):
        assert "Companion skills" not in (PLUGIN / "agents" / f"{name}.md").read_text()


def test_no_agent_or_prompt_names_a_skill_the_model_cannot_load():
    assert not set(sum(companions.USES.values(), [])) & set(PERSON_ONLY)
    for path in [*(PLUGIN / "agents").glob("*.md"), PLUGIN / "skills" / "factory" / "SKILL.md"]:
        text = path.read_text()
        for skill in PERSON_ONLY:
            assert f"`{skill}`" not in text, f"{path.name} names {skill}"


def test_init_writes_the_companion_answer(tmp_path):
    for answer in (True, False):
        cfg = init_config.config_from_answers({"companions": answer})
        assert cfg["companions"] == {"enabled": answer}
        assert init_config.validate(cfg) == []
    assert "companions" not in init_config.config_from_answers({})


def test_init_cli_prints_the_companion_and_reads_the_answer(tmp_path):
    p = Project(tmp_path)
    out = json.loads(p.run("factory-init", "companions").stdout)
    assert out["enabled"] is False and out["install"] == companions.INSTALL
    res = p.run("factory-init", "write", stdin=json.dumps({"companions": True}))
    assert res.returncode == 0, res.stderr
    assert json.loads((p.path / ".factory" / "config.json").read_text())["companions"] == {"enabled": True}
    assert json.loads(p.run("factory-init", "companions").stdout)["enabled"] is True
    detect = json.loads(p.run("factory-init", "detect").stdout)
    assert detect["proposal"]["companions"] is False


def test_the_docs_name_the_source_licence_commit_and_install():
    doc = (PLUGIN / "docs" / "companions.md").read_text()
    assert f"https://github.com/{companions.REPO}" in doc and companions.LICENSE in doc
    assert companions.TESTED_SHA in doc and companions.TESTED_VERSION in doc
    for cmd in companions.INSTALL + companions.INSTALL_FROM_MARKETPLACE:
        assert cmd in doc
    for skill in sum(companions.USES.values(), []):
        assert f"`{skill}`" in doc


def test_the_skill_asks_before_installing():
    text = (PLUGIN / "skills" / "factory" / "SKILL.md").read_text()
    assert "never install without that yes" in text and "factory-init companions" in text
