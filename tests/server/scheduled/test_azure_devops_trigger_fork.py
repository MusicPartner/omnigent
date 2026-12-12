"""The server recognises an Azure DevOps trigger prompt, with or without its header."""

from __future__ import annotations

from omnigent.server.scheduled.schedule import is_trigger_prompt, strip_trigger_header

AZURE_OPENING = (
    "This automation watches Azure DevOps and starts one Omnigent session for each newly "
    "created work item that matches. Every run sends this prompt to this same session."
)
GITHUB_OPENING = (
    "This automation watches GitHub and starts one Omnigent session for each newly created "
    "issue that matches. Every run sends this prompt to this same session."
)
HEADER = '<!-- omnigent-trigger v1 {"source":"azure_devops"} -->\n'


def test_azure_devops_opening_is_a_trigger_prompt() -> None:
    assert is_trigger_prompt(AZURE_OPENING)


def test_header_is_stripped_before_the_azure_devops_opening_is_matched() -> None:
    prompt = HEADER + AZURE_OPENING
    assert strip_trigger_header(prompt) == AZURE_OPENING
    assert is_trigger_prompt(prompt)


def test_upstream_github_opening_is_still_recognised() -> None:
    assert is_trigger_prompt(GITHUB_OPENING)


def test_a_prompt_that_only_mentions_azure_devops_is_not_a_trigger() -> None:
    assert not is_trigger_prompt("Summarize the Azure DevOps pipeline failures for me.")
