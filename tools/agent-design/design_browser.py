"""Browser transport, readiness settle loop, and DOM line-box probe over agent-do browse."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from pathlib import Path
import subprocess
import time
from typing import Any
import uuid

TOOL = Path(__file__).resolve().parent
ROOT = TOOL.parent.parent


class DesignError(RuntimeError):
    """Expected operational or contract error in agent-do design."""


class PageNotReady(DesignError):
    """Readiness prerequisite failed before DOM measurements could run."""

    def __init__(self, settle: dict[str, Any]) -> None:
        super().__init__(
            "page readiness failed: " + str(settle.get("error", "unknown"))
        )
        self.settle = settle
        self.audit: dict[str, Any] | None = None


def settle_options(config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise DesignError("audit config must be a JSON object")
    raw = config.get("settle", {})
    if not isinstance(raw, dict) or set(raw) - {"timeout_ms", "ready_text", "ready_js"}:
        raise DesignError("settle config accepts timeout_ms, ready_text or ready_js")
    options: dict[str, Any] = {"timeout_ms": 60000, **raw}
    if type(options["timeout_ms"]) is not int or options["timeout_ms"] <= 0:
        raise DesignError("settle timeout_ms must be a positive integer")
    for key in ("ready_text", "ready_js"):
        if key in options and (
            not isinstance(options[key], str) or not options[key].strip()
        ):
            raise DesignError(key + " must be a nonempty string")
    if "ready_text" in options and "ready_js" in options:
        raise DesignError("choose ready_text or ready_js, not both")
    return options


def command(
    args: list[str], *, cwd: Path | None = None, input: str | None = None
) -> str:
    result = subprocess.run(args, cwd=cwd, input=input, text=True, capture_output=True)
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise DesignError(
            f"{Path(str(args[0])).name} failed (exit {result.returncode}): {detail}"
        )
    return result.stdout


def agent_do(*args: object) -> str:
    return command([str(ROOT / "agent-do"), *map(str, args)])


class Browser:
    """Thin session wrapper around `agent-do browse` with bounded readiness checks."""

    def __init__(self, session: str | None = None) -> None:
        self.session = session or "d-" + base64.urlsafe_b64encode(
            uuid.uuid4().bytes
        ).decode().rstrip("=")

    def call(self, *args: object, timeout: int | None = None) -> dict[str, Any]:
        flags = ["--timeout", str(timeout)] if timeout is not None else []
        data = json.loads(
            agent_do("browse", "--session", self.session, "--json", *flags, *args)
        )
        if data.get("success") is False:
            raise DesignError("browse failed: " + str(data.get("error")))
        return data

    def evaluate(self, script: str, *, timeout: int | None = None) -> Any:
        data = self.call("eval", script, timeout=timeout)
        value = data.get("data", data.get("result", data))
        if isinstance(value, dict) and "result" in value:
            value = value["result"]
        return value

    def open(self, url: str, viewport: tuple[int, int]) -> None:
        self.call("open", url)
        self.call("viewport", *map(str, viewport))
        actual = self.evaluate("({width:innerWidth,height:innerHeight})")
        if (actual["width"], actual["height"]) != tuple(viewport):
            raise DesignError("browse viewport did not take effect")

    def settle(self, options: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        deadline = started + options["timeout_ms"] / 1000
        receipt: dict[str, Any] = {**options, "status": "waiting", "steps": []}

        def remaining() -> int:
            value = math.floor((deadline - time.monotonic()) * 1000)
            if value <= 0:
                raise DesignError("settle timeout expired")
            return value

        def wait(kind: str, *args: object) -> None:
            step: dict[str, Any] = {"condition": kind, "status": "waiting"}
            receipt["steps"].append(step)
            before = time.monotonic()
            try:
                budget = remaining()
                step["timeout_ms"] = budget
                self.call(
                    "wait",
                    *args,
                    "--timeout-ms",
                    budget,
                    timeout=math.ceil(budget / 1000) + 1,
                )
                remaining()
                step["status"] = "passed"
            except (DesignError, OSError, ValueError) as error:
                step.update(status="failed", error=str(error))
                raise
            finally:
                step["elapsed_ms"] = round((time.monotonic() - before) * 1000)

        try:
            wait("networkidle", "--stable")
            predicate: str | None = None
            condition: tuple[str, str, str] | None = None
            if "ready_text" in options:
                predicate = (
                    '(document.body?.innerText || "").includes('
                    + json.dumps(options["ready_text"])
                    + ")"
                )
                condition = ("ready_text", "--text", options["ready_text"])
            elif "ready_js" in options:
                predicate = "((" + options["ready_js"] + ") === true)"
                condition = ("ready_js", "--fn", predicate)
            if predicate is not None and condition is not None:
                while True:
                    wait(*condition)
                    wait("networkidle", "--stable")
                    check: dict[str, Any] = {
                        "condition": "ready_recheck",
                        "status": "waiting",
                    }
                    receipt["steps"].append(check)
                    before = time.monotonic()
                    try:
                        budget = remaining()
                        check["timeout_ms"] = budget
                        ready = self.evaluate(
                            predicate, timeout=math.ceil(budget / 1000) + 1
                        )
                        remaining()
                        check["status"] = "passed" if ready is True else "not_ready"
                    except (DesignError, OSError, ValueError) as error:
                        check.update(status="failed", error=str(error))
                        raise
                    finally:
                        check["elapsed_ms"] = round((time.monotonic() - before) * 1000)
                    if ready is True:
                        break
            receipt["status"] = "ready"
        except (DesignError, OSError, ValueError) as error:
            receipt.update(status="failed", error=str(error))
            raise PageNotReady(receipt) from error
        finally:
            receipt["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        return receipt

    def measure_dom_lines(
        self,
        url: str,
        viewport: tuple[int, int],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = {} if config is None else config
        options = settle_options(cfg)
        self.open(url, viewport)
        try:
            settled = self.settle(options)
        except PageNotReady as error:
            error.audit = {
                "url": url,
                "viewport": {"width": viewport[0], "height": viewport[1]},
                "session": self.session,
                "clean": False,
                "complete": False,
                "measurement": "not_run",
                "findings": {},
                "settle": error.settle,
                "error": str(error),
            }
            raise
        source = (TOOL / "dom_line_math.js").read_text(encoding="utf-8")
        result = self.evaluate("(" + source + ")(" + json.dumps(cfg) + ")")
        result["probe_sha256"] = hashlib.sha256(source.encode("utf-8")).hexdigest()
        result["session"] = self.session
        result["settle"] = settled
        return result

    def screenshot(self, path: Path | str) -> None:
        target = Path(path)
        self.call("screenshot", str(target.resolve()), "--full")
        if not target.is_file():
            raise DesignError("browse returned without saving the render")

    def close(self) -> None:
        agent_do("browse", "--session", self.session, "close")
