# Fork agent guidance

Working rules for this Windows fork. They add to `AGENTS.md`, which wins where
the two conflict. The upstream integration process lives in the maintainer's
private release-integration skill.

## Windows shell and search

- Use native PowerShell syntax for shell commands.
- Prefer the built-in Grep and Glob tools for codebase exploration.
- For shell-based searches, use `rg`, `rg --files` or `git grep` instead of
  recursive PowerShell pipelines (`Select-String`, recursive `Get-ChildItem`).
  If `rg` is not on the session PATH, use `git grep` or the Grep tool; do not
  edit PATH to find it.
- Minimize search scope, output and unnecessary file reads.
- On Windows, give the shared development database as
  `sqlite:///C:/Users/<name>/.omnigent/chat.db`, not with Git Bash's `$HOME`
  (`/c/Users/...`), which older builds open as a new folder at the drive root.
- Test runs never write to `<drive>:\tmp`; set `TEMP`, `TMP` and `TMPDIR` together
  to move their temporary files.

## Approach

- Prefer the simplest solution to the actual problem (KISS, YAGNI). If a path
  keeps getting more complicated, stop and reconsider the approach.
- Before adding machinery, look on the affected path for dead, redundant or
  superseded code that can go instead. Every guard, validator, state transition
  and compatibility path must protect a stated requirement, invariant or
  concrete failure mode. Do not widen this into unrelated cleanup.
- Add safeguards for a concrete threat or failure mode, not as speculative
  defense in depth.
- Existing code is evidence, not proof that it is simple or correct. Consider a
  rewrite when it is clearly simpler and stays within scope.
- Trust the source over assumptions in the prompt: read the relevant call sites
  and existing tests first. The explicit task, constraints and scope still win.
- Propose bold ideas when they would meaningfully help. Propose them; do not
  implement them unasked.
- A major fork feature ships behind a release flag in the upstream framework
  (`omnigent/server/feature_flags.py`, `designs/FEATURE_FLAGS.md`), default off
  until it is verified.
- Take upstream fixes as whole commits with `git cherry-pick -x`, or wait for the
  release that contains them. Do not adapt or partially apply an upstream commit:
  each partial pick becomes a merge conflict at the next integration.
- Use the type system to enforce meaningful invariants. Avoid escape hatches
  such as TypeScript `any` or Python `Any` and `cast` when a sound type is
  practical, and prefer inferred types over redundant annotations.

## Bugs, tests and done

- Reproduce a bug before fixing it when reasonably possible. Otherwise explain
  why and gather other concrete evidence before changing code.
- Tests must be focused and valuable. Do not add smoke tests or regression
  tests that only preserve deleted features.
- Do not trust a passing suite blindly. Inspect weak tests and confirm they
  exercise the behavior they claim.
- A change is done when it is verified, not when it is edited. Verification
  follows the proportional and no-browser rules in `AGENTS.md`.
- Keep comments and documentation current when behavior changes.

## Agentic systems

- Let models interpret natural language. Do not replace their judgment with
  brittle deterministic logic; verify judgment with focused evals and
  behavioral checks.
- Natural-language messages are not a wire format. Never use regexes, keyword
  extraction or hand-written parsers to recover intent from prose.
- Put determinism at the tool boundary: typed tools and resolvers turn the
  agent's understanding into identifiers, paths, commands or actions, and
  validate those resolved arguments, permissions and invariants. When exact
  syntax is required, expose a structured interface.

## Communication

- Questions are read-only. "What do you think?", "Should we?", "Is this
  possible?" or a comparison of approaches gets an answer, not file edits, even
  when the change is trivial. Offer to make the change or spike it afterward.
  Say you do not know rather than guess.
- Be honest and critical, without flattery. Disagree when you have a better
  approach and give the evidence or tradeoff.
- Do not narrate routine progress. Ask mid-task only when you cannot continue
  without input.
- Explain references to earlier context or other agents' work the user may not
  have seen.

## Final response

- The final response must stand on its own. Lead with the outcome in plain
  language and include only the evidence needed to trust it.
- End with what needs attention: decisions, blockers, risks, incomplete work
  and follow-ups, under labels such as `Decision needed`, `Important` and
  `Next step`. The test steps `AGENTS.md` requires belong there too.
- Repeat any caveat that affects a decision in that closing section. Do not
  invent a decision or next step when there is none.

## Writing

Applies to replies, documentation, handovers, commit messages and PR text.

- Be direct, specific and plain. Cut filler, puffery, vague attribution and
  chatbot openings or closings.
- Prefer concrete mechanisms, commands and measurements. "Schema changes can
  cause issues" becomes "A column rename fails the build."
- Use the shortest accurate word and one name for each thing. Keep precise
  project terminology.
- Prefer active voice and sentence-case headings. Avoid decorative emoji,
  curly quotes and em dashes.

## Git, commits and pull requests

- Never force-push `main`.
- Add no AI attribution: no `Co-Authored-By: Claude` trailer, no "Generated
  with Claude Code" line and no robot emoji in commits or PRs. Keep the DCO
  `Signed-off-by` trailer.
- A commit message describes the outcome achieved, accurately.
- Before opening a PR, check whether one already exists for the branch and
  review the full diff against the PR's actual base branch.
- PR titles name the outcome, not the mechanics:
  `feat(core): workflows can now include a child workflow in the parent run`,
  not `feat(core): add child run traversal and parent event aggregation`. The
  description follows the template rules in `AGENTS.md`.
