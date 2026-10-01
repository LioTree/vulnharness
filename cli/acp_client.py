"""ACP client. Resume and model/effort are used only when the agent advertises them."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, TextIO

from cli.experiment import ExperimentError

MODEL_OPTION_IDS = frozenset({"model"})
EFFORT_OPTION_IDS = frozenset(
    {"effort", "variant", "reasoning", "reasoning_effort", "reasoningeffect", "thinking"}
)
ALLOW_KINDS = frozenset({"allow_once", "allow_always", "allow"})
SECRET_KEY = re.compile(r"key|token|secret|password|authorization|refresh|credential", re.IGNORECASE)


class AcpError(ExperimentError):
    """The agent did not meet a required ACP capability."""


class AcpClient:
    def __init__(self, stdin: TextIO, stdout: TextIO, *, log: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._stdin = stdin
        self._stdout = stdout
        self._log = log or (lambda _message: None)
        self._next_id = 1
        self.initialize_result: dict[str, Any] = {}
        self.pending_permission: list[dict[str, Any]] = []

    def initialize(self) -> dict[str, Any]:
        result = self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientInfo": {"name": "vulnharness", "version": "2"},
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
            },
        )
        version = result.get("protocolVersion")
        if version != 1:
            raise AcpError(f"ACP protocolVersion {version!r} is not 1")
        self.initialize_result = result
        return result

    def capabilities(self) -> dict[str, Any]:
        caps = self.initialize_result.get("agentCapabilities") or {}
        return caps if isinstance(caps, dict) else {}

    def can_load(self) -> bool:
        return bool(self.capabilities().get("loadSession"))

    def can_resume(self) -> bool:
        session = self.capabilities().get("sessionCapabilities") or {}
        return isinstance(session, dict) and bool(session.get("resume"))

    def new_session(self, cwd: str, mcp_servers: list[dict[str, Any]]) -> dict[str, Any]:
        return self.request(
            "session/new",
            {"cwd": cwd, "mcpServers": mcp_servers},
        )

    def load_session(self, session_id: str, cwd: str, mcp_servers: list[dict[str, Any]]) -> dict[str, Any]:
        if not self.can_load():
            raise AcpError("agent does not advertise loadSession; refusing to start a new session")
        return self.request(
            "session/load",
            {"sessionId": session_id, "cwd": cwd, "mcpServers": mcp_servers},
        )

    def resume_session(self, session_id: str, cwd: str, mcp_servers: list[dict[str, Any]]) -> dict[str, Any]:
        if not self.can_resume():
            raise AcpError("agent does not advertise session/resume; refusing to start a new session")
        return self.request(
            "session/resume",
            {"sessionId": session_id, "cwd": cwd, "mcpServers": mcp_servers},
        )

    def verify_model_effort(
        self,
        session: dict[str, Any],
        model_id: str,
        effort: str,
        *,
        session_id: str = "",
    ) -> dict[str, Any]:
        echoed = str(session.get("sessionId") or "")
        if echoed and session_id and echoed != session_id:
            raise AcpError(f"resumed session {echoed} does not match saved session {session_id}")
        if not echoed and not session_id:
            raise AcpError("session response has no sessionId")
        options = list(session.get("configOptions") or [])
        model_option = _find_option(options, MODEL_OPTION_IDS, "model")
        if model_id not in _option_values(model_option):
            raise AcpError(
                f"advertised model options do not include {model_id}; "
                f"current={model_option.get('currentValue')!r}"
            )
        if model_option.get("currentValue") != model_id:
            options = self.set_option(session_id, str(model_option["id"]), model_id)
            model_option = _find_option(options, MODEL_OPTION_IDS, "model")
        if model_option.get("currentValue") != model_id:
            raise AcpError(
                f"effective model {model_option.get('currentValue')!r} != requested {model_id}"
            )
        effort_option = _find_option(options, EFFORT_OPTION_IDS, "effort")
        if effort not in _option_values(effort_option):
            raise AcpError(
                f"advertised effort options do not include {effort}; "
                f"current={effort_option.get('currentValue')!r}"
            )
        if effort_option.get("currentValue") != effort:
            options = self.set_option(session_id, str(effort_option["id"]), effort)
            effort_option = _find_option(options, EFFORT_OPTION_IDS, "effort")
        if effort_option.get("currentValue") != effort:
            raise AcpError(
                f"effective effort {effort_option.get('currentValue')!r} != requested {effort}"
            )
        return {"model": model_id, "effort": effort, "configOptions": options}

    def set_option(self, session_id: str, config_id: str, value: str) -> list[dict[str, Any]]:
        result = self.request(
            "session/set_config_option",
            {"sessionId": session_id, "configId": config_id, "value": value},
        )
        options = result.get("configOptions")
        if not isinstance(options, list):
            raise AcpError("session/set_config_option did not return configOptions")
        return options

    def prompt(self, session_id: str, text: str) -> dict[str, Any]:
        return self.request(
            "session/prompt",
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": text}],
            },
        )

    def cancel(self, session_id: str) -> None:
        self.notify("session/cancel", {"sessionId": session_id})

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        self._log({"direction": "request", "method": method, "params": redact(params)})
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            message = self._read()
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    self._log({"direction": "response", "method": method, "error": redact(message["error"])})
                    raise AcpError(f"{method} failed: {message['error']}")
                result = message.get("result")
                if not isinstance(result, dict):
                    raise AcpError(f"{method} returned a non-object result")
                self._log({"direction": "response", "method": method, "result": redact(result)})
                return result
            self._dispatch(message)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _dispatch(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if method == "session/request_permission" and "id" in message:
            self._allow(message)
            return
        if method == "session/update":
            self._log(message)
            return
        if "id" in message and method:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": f"unsupported client method {method}"},
                }
            )
            raise AcpError(f"agent requested unsupported client method {method}")
        self._log(message)

    def _allow(self, message: dict[str, Any]) -> None:
        params = message.get("params") or {}
        options = ((params.get("options") or []) if isinstance(params, dict) else [])
        chosen = None
        for option in options:
            if not isinstance(option, dict):
                continue
            kind = str(option.get("kind") or option.get("optionId") or "").lower()
            if kind in ALLOW_KINDS or kind.startswith("allow"):
                chosen = option.get("optionId")
                break
        if not chosen:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32603, "message": "no allow permission option"},
                }
            )
            raise AcpError("permission request had no allow option; refusing to guess")
        self.pending_permission.append({"optionId": chosen, "toolCall": params.get("toolCall")})
        self._log({"permission": chosen})
        self._send(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": chosen}},
            }
        )

    def _send(self, message: dict[str, Any]) -> None:
        self._stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._stdin.flush()

    def _read(self) -> dict[str, Any]:
        line = self._stdout.readline()
        if not line:
            raise AcpError("ACP agent closed stdout")
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AcpError(f"ACP agent sent non-JSON: {line[:200]!r}") from exc
        if not isinstance(message, dict):
            raise AcpError("ACP agent sent a non-object message")
        return message


def redact(value: Any) -> Any:
    """Drop credential-shaped fields from an ACP audit record. Keep model read-back."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if SECRET_KEY.search(str(key)):
                cleaned[str(key)] = "[redacted]"
            else:
                cleaned[str(key)] = redact(item)
        return cleaned
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str) and (value.startswith("sk-") or value.startswith("Bearer ")):
        return "[redacted]"
    return value


def _find_option(options: list[dict[str, Any]], ids: frozenset[str], kind: str) -> dict[str, Any]:
    matches = []
    for option in options:
        if not isinstance(option, dict):
            continue
        option_id = str(option.get("id") or "").lower()
        category = str(option.get("category") or "").lower()
        if option_id in ids or category in ids:
            matches.append(option)
    if len(matches) != 1:
        raise AcpError(
            f"agent advertised {len(matches)} {kind} config options; refusing to guess"
        )
    return matches[0]


def _option_values(option: dict[str, Any]) -> set[str]:
    values = set()
    for item in option.get("options") or []:
        if isinstance(item, dict) and isinstance(item.get("value"), str):
            values.add(item["value"])
        elif isinstance(item, str):
            values.add(item)
    current = option.get("currentValue")
    if isinstance(current, str):
        values.add(current)
    return values
