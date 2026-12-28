"""Forward a Copilot preToolUse payload, leaving policy ALLOW undecided."""

import json
import os
import socket
import sys


def main() -> None:
    try:
        body = json.dumps(
            {"token": os.environ["OMNIGENT_ACP_GATE_TOKEN"], "payload": json.load(sys.stdin)}
        )
        with socket.create_connection(
            ("127.0.0.1", int(os.environ["OMNIGENT_ACP_POLICY_GATE_PORT"])), timeout=5
        ) as connection:
            # An allow-all ASK waits for the user's card, so the reply has no short limit.
            connection.settimeout(None)
            connection.sendall(body.encode())
            connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as reader:
                output = json.load(reader)["output"]
    except (OSError, ValueError, KeyError, TypeError):
        output = {
            "permissionDecision": "deny",
            "permissionDecisionReason": "GitHub Copilot policy gate unavailable",
        }
    if output is not None:
        print(json.dumps(output))


if __name__ == "__main__":
    main()
