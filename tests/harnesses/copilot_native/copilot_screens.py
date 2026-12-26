"""Screens of the real Copilot CLI 1.0.129, for the tests that read its terminal."""

from __future__ import annotations

import re

# The bottom of each screen, the text in its composer (``None`` for an open question), and
# whether keys reach it. "─{80}" stands for 80 of them, and PATH for a folder.
_BOTTOMS: dict[str, tuple[str, str | None, bool]] = {
    "scroll-bar-draft": (
        """\
 {5}PATH  ┃─{83}
 {36}│❯ d1
  ●  session number 2 {15}│  d2
 {5}PATH  │  d3
 {36}│─{83}
 {36}│ Interactive · Manual Approval · @ files/sessions · # issues {15}gpt-4.1
""",
        "d1\nd2\nd3",
        True,
    ),
    "scroll-bar-keys-in-the-sidebar": (
        """\
 ▀{34} ┃╻▄{82}
 {36}┃┃
 {36}┃╹▀{82}
 ↑/↓ · enter open · x close · n new ┃ → focus timeline · ? sidebar help {41}gpt-4.1
""",
        "",
        False,
    ),
    "scroll-bar-beside-a-part": (
        """\
 ▀{34} ┃╻▄{82}
 {36}│┃
 {36}│╹▀{82}
 {36}│ ← use sidebar · → close sidebar · ? sidebar help {26}gpt-4.1
""",
        "",
        True,
    ),
    "scroll-bar-plain": (
        """\
  ●  session number 1 {15}┃─{83}
 {5}PATH  ┃❯
 {36}│─{83}
 {36}│ ← use sidebar · → close sidebar · ? sidebar help {26}gpt-4.1
""",
        "",
        True,
    ),
    "scroll-bar-plain-keys-in-the-sidebar": (
        """\
 ❯●  session number 0 {15}┃─{83}
 {5}PATH  ┃❯
 {36}┃─{83}
 ↑/↓ · enter open · x close · n new ┃ → focus timeline · ? sidebar help {41}gpt-4.1
""",
        "",
        False,
    ),
    "own-line-draft": (
        """\
╻▄{119}
┃ d1
┃ d2
╹▀{119}
 Interactive · Manual Approval · @ files/sessions · # issues {52}gpt-4.1
MY LINE one
""",
        "d1\nd2",
        True,
    ),
    "own-line-turn": (
        """\
╻▄{119}
┃
╹▀{119}
 ◉ Working ctrl+c interrupt {85}gpt-4.1
MY LINE one
""",
        "",
        True,
    ),
    "own-line-keys-in-the-sidebar": (
        """\
 {36}│╻▄{82}
 {36}│┃
 {36}│╹▀{82}
 {36}│ → focus timeline · ? sidebar help {41}gpt-4.1
 ↑/↓ · enter open · x close · n new │MY LINE one
""",
        "",
        False,
    ),
    "two-own-lines-shell-mode": (
        """\
─{80}
! dir
─{80}
 Shell · Manual Approval {48}gpt-4.1
  LINE one
  LINE two
""",
        "dir",
        True,
    ),
    "two-own-lines-sidebar": (
        """\
 {28}│─{51}
 {28}│❯
 {28}│─{51}
 {28}│ ← use sidebar · → close sidebar {11}gpt-4.1
 {28}│  LINE one
 {28}│  LINE two
""",
        "",
        True,
    ),
    "own-line-with-a-rule": (
        """\
─{120}
❯ d1
  d2
─{120}
 Interactive · Manual Approval · @ files/sessions · # issues {52}gpt-4.1
╭─ main │ b
─{6}
x
""",
        "d1\nd2",
        True,
    ),
    "own-line-with-a-rule-sidebar": (
        """\
 {36}│╻▄{82}
 {36}│┃
 {36}│╹▀{82}
 {36}│ ← use sidebar · → close sidebar · ? sidebar help {26}gpt-4.1
 {36}│╭─ main │ b
 {36}│─{6}
 {36}│x
""",
        "",
        True,
    ),
    "typed-mark": (
        """\
─{80}
❯ ❯
─{80}
 Interactive · Manual Approval · @ files/sessions · # issues {12}gpt-4.1
""",
        "❯",
        True,
    ),
    "typed-rule": (
        """\
─{80}
❯ a
  ─{8}
─{80}
 Interactive · Manual Approval · @ files/sessions · # issues {12}gpt-4.1
""",
        "a\n────────",
        True,
    ),
    "typed-border-and-rule": (
        """\
─{120}
❯ a│─────
─{120}
 Interactive · Manual Approval · @ files/sessions · # issues {52}gpt-4.1
""",
        "a│─────",
        True,
    ),
    "question": (
        """\
│   3. No, and tell Copilot what to do differently (Esc to stop) {35}│
│ {98}│
│ ↑/↓ to navigate · enter to select · esc to cancel {48}│
╰─{98}╯
""",
        None,
        False,
    ),
    "question-narrow-beside-a-sidebar": (
        """\
 {28}││   3. No, and tell Copilot what to do {10}│
 {28}││   differently (Esc to stop) {20}│
 {28}││ {48}│
 {28}││ ↑/↓ to navigate · enter to select · esc to {6}│
 {28}││ cancel {41}│
 {28}│╰─{49}╯
""",
        None,
        False,
    ),
    "question-own-line": (
        """\
│   3. No, and tell Copilot what to do differently (Esc to stop) {25}│
│ {88}│
│ ↑/↓ to navigate · enter to select · esc to cancel {38}│
╰─{88}╯
MY LINE one
""",
        None,
        False,
    ),
    "question-own-line-with-a-rule": (
        """\
│   3. No, and tell Copilot what to do differently (Esc to stop) {15}│
│ {78}│
│ ↑/↓ to navigate · enter to select · esc to cancel {28}│
╰─{78}╯
╭─ main │ b
─{6}
x
""",
        None,
        False,
    ),
    "question-plain-own-line-with-a-rule": (
        """\
│   3. No, and tell Copilot what to do differently (Esc to stop) {45}│
│ {108}│
│ ↑/↓ to navigate · enter to select · esc to cancel {58}│
╰─{108}╯
╭─ main │ b
─{6}
x
""",
        None,
        False,
    ),
    "question-hint-broken-behind-esc": (
        """\
│   2. No, and tell Copilot what to do {6}│
│   differently (Esc to stop) {15}│
│ {43}│
│ ↑/↓ to navigate · enter to select · esc   │
│ to cancel {33}│
╰─{43}╯
""",
        None,
        False,
    ),
    "agent-list-beside-the-sidebar-own-lines": (
        """\
 {36}│─{83}
 {36}│
 {36}│ Custom Agents
 {36}│
 {36}│ No custom agents found in this workspace yet.
 {36}│
 {36}│
 {36}│ n new agent · ? learn more · esc cancel
 {36}│
 {36}│─{83}
 {36}│LINE one
 {36}│LINE two
""",
        None,
        False,
    ),
    "queued-message": (
        """\
 ◉ Searched *.0 in .
Queued (1) ctrl+q to manage
 └ STEER now
 ~\AppData\Local\Temp\PATH\ws
╻▄{44}
┃
╹▀{44}
 ◉ Working · 22 B ctrl+c interrupt
""",
        "",
        True,
    ),
    "list-of-queued-messages": (
        """\
│ ─{56} │
│ 1 item queued {44}│
│ {58}│
│ ▸  1  interactive  ssecond steer {25}│
│ {58}│
│ ↑/↓ move · space grab · enter edit · x delete · r repeat │
│ · s send now · esc close {33}│
╰─{58}╯
""",
        None,
        False,
    ),
}

CAPTURED = {
    name: (re.sub(r"(.)\{(\d+)\}", lambda run: run[1] * int(run[2]), screen), text, has_the_keys)
    for name, (screen, text, has_the_keys) in _BOTTOMS.items()
}
