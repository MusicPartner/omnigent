"""ACP assisted review and Copilot CLI permission controls."""

from __future__ import annotations

import asyncio
import functools
import re
import subprocess
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.inner.acp_copilot_policy_hook import HookUnavailableError, is_copilot_command
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload


def selected(executor: Any) -> str | None:
    config = executor._config
    mode = getattr(config, "permission_mode", None)
    if mode in ("manual", "assisted") and is_copilot_command(config.command):
        return mode
    return None


def check_version(binary: str) -> None:
    message = "Copilot ACP assisted permissions require GitHub Copilot CLI >= 1.0.105."
    try:
        result = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HookUnavailableError(message) from exc
    version = re.search(r"\b(\d+)\.(\d+)\.(\d+)(?=\.?\s|\.?$)", result.stdout)
    if not version or tuple(map(int, version.groups())) < (1, 0, 105):
        raise HookUnavailableError(message)


class AssistedGate(CodexPolicyGate):
    """Reuse the authenticated loopback transport, not Codex's hook dialect."""

    def environment(self) -> dict[str, str]:
        return {
            "OMNIGENT_ACP_GATE_PORT": str(self.port),
            "OMNIGENT_ACP_GATE_TOKEN": self._token,
            "OMNIGENT_ACP_PYTHON": sys.executable,
        }

    async def decide(self, payload: object) -> dict[str, object] | None:
        from omnigent.inner.copilot_tool_hook import hook_policy_input

        denied: dict[str, object] = {
            "permissionDecision": "deny",
            "permissionDecisionReason": "Copilot policy check failed",
        }
        if not isinstance(payload, dict) or not payload.get("toolName"):
            return denied
        name, arguments = hook_policy_input(payload["toolName"], payload.get("toolArgs"))
        try:
            evaluator = getattr(self._owner, "_policy_evaluator", None)
            if evaluator is None:
                return denied
            verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": arguments})
        except Exception:  # noqa: BLE001
            return denied
        if getattr(verdict, "action", None) in (
            "POLICY_ACTION_ALLOW",
            "POLICY_ACTION_UNSPECIFIED",
        ):
            # An explicit hook allow would bypass the CLI's own safety judge.
            return None
        return {
            **denied,
            "permissionDecisionReason": getattr(verdict, "reason", "")
            or "Denied by Omnigent policy",
        }


def wrap_start(original: Callable) -> Callable:
    @functools.wraps(original)
    async def start(self: Any) -> None:
        mode = selected(self)
        if mode is None:
            return await original(self)
        if any(
            arg.startswith(("--allow-all", "--yolo", "--allow-tool", "--assisted-approval"))
            for arg in self._argv[1:]
        ):
            raise HookUnavailableError("Copilot ACP permission mode conflicts with launch flags.")
        if mode == "manual":
            return await original(self)
        await asyncio.to_thread(check_version, self._argv[0])
        if gate := getattr(self, "_copilot_gate", None):
            gate.close()
        self._copilot_gate = AssistedGate(self)
        await self._copilot_gate.start()
        try:
            await original(self)
        except BaseException:
            self._copilot_gate.close()
            raise

    return start


def wrap_close(original: Callable) -> Callable:
    @functools.wraps(original)
    async def close(self: Any) -> None:
        try:
            await original(self)
        finally:
            if gate := getattr(self, "_copilot_gate", None):
                gate.close()

    return close


def wrap_rpc(original: Callable) -> Callable:
    @functools.wraps(original)
    async def rpc(self: Any, method: str, params: dict, *args: Any, **kwargs: Any) -> dict:
        reply = await original(self, method, params, *args, **kwargs)
        if method != "session/new" or "error" in reply or not (mode := selected(self)):
            return reply
        from omnigent.inner.acp_executor import _select_option_values

        result = reply["result"]
        options = result.get("configOptions") or []
        option = next(
            (
                o
                for o in options
                if o.get("id") in ("permission_mode", "permissionMode", "permissions")
                or {"manual", "assisted"} <= dict(_select_option_values(o.get("options"))).keys()
            ),
            None,
        )
        if not option:
            if mode == "manual":
                return reply
            raise HookUnavailableError("Copilot ACP did not advertise a permission mode.")
        if option.get("currentValue") != mode:
            change = await original(
                self,
                "session/set_config_option",
                {"sessionId": result["sessionId"], "configId": option["id"], "value": mode},
            )
            updated = change.get("result", {}).get("configOptions") or []
            if not any(
                o.get("id") == option["id"] and o.get("currentValue") == mode for o in updated
            ):
                raise HookUnavailableError(f"Copilot ACP did not confirm {mode} permissions.")
            result["configOptions"] = updated
        return reply

    return rpc


# Local to one request; a JSON key from the agent cannot impersonate it.
_FEEDBACK = object()


def permission_action(params: dict, verdict: PolicyVerdictPayload) -> str | None:
    action = getattr(verdict, "action", None)
    if action == "POLICY_ACTION_DENY" and getattr(verdict, "data", None) == {
        "unattended_rejection": True
    }:
        params[_FEEDBACK] = verdict.reason
    return action


def reject_once(executor: AcpExecutor, params: dict) -> dict:
    options = [
        o
        for o in params.get("options") or []
        if isinstance(o, dict) and o.get("kind") == "reject_once" and o.get("optionId")
    ]
    return executor._permission_outcome({"options": options}, allow=False)


def permission_result(
    executor: AcpExecutor, params: dict, allow: bool, option_id: str | None
) -> dict:
    if feedback := params.pop(_FEEDBACK, None):
        return {**reject_once(executor, params), "_meta": {"ai.omnigent/policyFeedback": feedback}}
    return executor._permission_outcome(params, allow=allow, option_id=option_id)


def wrap_response(original: Callable) -> Callable:
    @functools.wraps(original)
    async def respond(self: Any, request: dict) -> None:
        if request.get("method") != "session/request_permission" or selected(self) != "assisted":
            await original(self, request)
            return
        # The judge has deferred to a human. Never turn that into an approval.
        result = reject_once(self, request.get("params") or {})
        await self._send({"jsonrpc": "2.0", "id": request["id"], "result": result})

    return respond
