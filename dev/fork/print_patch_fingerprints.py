"""Print the current fingerprint of every object wrapped by a fork patch.

Run after reviewing a wrapper whose upstream code changed, then paste the value
into the matching ``Patch(...)`` in ``omnigent/_fork/``.
"""

from __future__ import annotations

from omnigent._fork import patches


def main() -> None:
    patches.install()
    for patch in patches.PATCHES:
        if patch.fingerprint is None:
            print(f"{patch.key}\t(unguarded)")
            continue
        current = patches.fingerprint(patches.original_of(patch))
        status = "ok" if current == patch.fingerprint else f"CHANGED (was {patch.fingerprint})"
        if patch.replaces and status != "ok":
            status += "; the wrapper replaces it: carry upstream's change over by hand first"
        print(f"{patch.key}\t{current}\t{status}")


if __name__ == "__main__":
    main()
