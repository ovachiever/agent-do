"""Offline machine and repository policy resolution, with no required packages."""

from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
import re
import socket
import subprocess
from urllib.parse import urlsplit


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if result.returncode:
        raise ValueError(
            result.stderr.decode("utf-8", "replace").strip() or "Git command failed"
        )
    return result.stdout


def _parts(text):
    """Split a flow collection without splitting quoted or nested values."""
    parts, start, depth, quote, escaped = [], 0, 0, None, False
    for i, char in enumerate(text):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    parts.append(text[start:].strip())
    return parts


def _scalar(value):
    value = (
        re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if not value.startswith(('"', "'", "[", "{"))
        else value.strip()
    )
    if not value or value in ("null", "~"):
        return None
    if value.startswith('"'):
        return json.loads(value)
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if value.startswith("[") and value.endswith("]"):
        return [_scalar(x) for x in _parts(value[1:-1])] if value[1:-1].strip() else []
    if value.startswith("{") and value.endswith("}"):
        result = {}
        for item in _parts(value[1:-1]) if value[1:-1].strip() else []:
            key, sep, val = item.partition(":")
            if not sep:
                raise ValueError("Invalid configuration flow map")
            result[str(_scalar(key))] = _scalar(val)
        return result
    if value in ("true", "false"):
        return value == "true"
    if re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    if value[:1] in ("&", "*", "!", "|", ">", "[", "{"):
        raise ValueError("Unsupported YAML value; use JSON or simple YAML")
    return value


def minimal_yaml(text):
    """Parse maps, scalar lists, mapping lists and JSON-style flow collections."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    rows = []
    for line in text.splitlines():
        if (
            not line.strip()
            or line.lstrip().startswith("#")
            or line.strip() in ("---", "...")
        ):
            continue
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise ValueError("Tabs are not valid configuration indentation")
        rows.append((len(line) - len(line.lstrip()), line.strip()))

    def block(index, indent):
        sequence = rows[index][1].startswith("- ") or rows[index][1] == "-"
        result = [] if sequence else {}
        while index < len(rows) and rows[index][0] == indent:
            text = rows[index][1]
            is_item = text.startswith("- ") or text == "-"
            if is_item != sequence:
                raise ValueError("Mixed YAML mapping and sequence")
            text = text[1:].strip() if sequence else text
            mapping = re.match(r"^([\w.-]+):(?:\s+(.*)|$)", text)
            if mapping:
                key, value = mapping.groups()
                value = _scalar(value) if value else None
                index += 1
                if index < len(rows) and rows[index][0] > indent:
                    child, index = block(index, rows[index][0])
                    if sequence:
                        value = {key: value}
                        if not isinstance(child, dict):
                            raise ValueError("Expected waiver mapping")
                        value.update(child)
                    elif value is None:
                        value = child
                    else:
                        raise ValueError("Unexpected nested YAML value")
                elif sequence:
                    value = {key: value}
                if sequence:
                    result.append(value)
                else:
                    if key in result:
                        raise ValueError("Duplicate configuration key: " + key)
                    result[key] = value
            elif sequence:
                result.append(_scalar(text))
                index += 1
            else:
                raise ValueError("Expected a YAML key-value pair")
        return result, index

    if not rows:
        return {}
    value, end = block(0, rows[0][0])
    if end != len(rows):
        raise ValueError("Invalid YAML indentation")
    return value


def parse_config(text):
    # Validate the portable subset even when PyYAML is installed.
    portable = minimal_yaml(text)
    try:
        import yaml
    except ImportError:
        result = portable
    else:
        try:
            result = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            raise ValueError("Invalid YAML configuration") from exc
        if result != portable:
            raise ValueError(
                "Configuration uses YAML types outside the portable subset"
            )
    return validate_config(result)


def validate_config(result):
    """Validate the portable policy schema independently of its serialization."""
    if not isinstance(result, dict):
        raise ValueError("Configuration must be a mapping")
    for key in (
        "org_tokens",
        "rig_tokens",
        "public_emails",
        "deny_paths",
        "allow_paths",
    ):
        if key in result and (
            not isinstance(result[key], list)
            or any(not isinstance(x, str) or not x.strip() for x in result[key])
        ):
            raise ValueError(key + " must be a list of nonempty strings")
    if "waivers" in result and not isinstance(result["waivers"], list):
        raise ValueError("waivers must be a list")
    if "doc_facts" in result:
        if not isinstance(result["doc_facts"], list):
            raise ValueError("doc_facts must be a list")
        for item in result["doc_facts"]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("path"), str)
                or not item["path"].strip()
                or not (item.get("must_contain") or item.get("forbid"))
            ):
                raise ValueError(
                    "doc_facts entries require a path and must_contain or forbid"
                )
            for field in ("must_contain", "forbid"):
                if field in item and (
                    not isinstance(item[field], list)
                    or any(not isinstance(x, str) or not x.strip() for x in item[field])
                ):
                    raise ValueError(
                        "doc_facts." + field + " must be a list of nonempty strings"
                    )
    if "visibility" in result and result["visibility"] not in ("public", "private"):
        raise ValueError("visibility must be public or private")
    if "inventories" in result:
        if not isinstance(result["inventories"], list):
            raise ValueError("inventories must be a list")
        names = set()
        for item in result["inventories"]:
            if not isinstance(item, dict):
                raise ValueError("inventories entries must be mappings")
            for field in ("name", "source"):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise ValueError(
                        "inventories." + field + " must be a nonempty string"
                    )
            if item["name"] in names:
                raise ValueError("Duplicate inventory name: " + item["name"])
            names.add(item["name"])
            if item.get("kind") not in ("glob", "json_keys", "yaml_keys"):
                raise ValueError(
                    "inventories.kind must be glob, json_keys or yaml_keys"
                )
            for field in ("nouns", "exclude"):
                value = item.get(field, [])
                if (
                    not isinstance(value, list)
                    or any(not isinstance(x, str) or not x.strip() for x in value)
                    or (field == "nouns" and not value)
                ):
                    raise ValueError(
                        "inventories." + field + " must be a list of nonempty strings"
                    )
            for field in ("entity", "key"):
                if field in item and (
                    not isinstance(item[field], str) or not item[field].strip()
                ):
                    raise ValueError(
                        "inventories." + field + " must be a nonempty string"
                    )
            if "require_members" in item and not isinstance(
                item["require_members"], bool
            ):
                raise ValueError("inventories.require_members must be boolean")
            for pattern in [item["source"], *item.get("exclude", [])]:
                if pattern.startswith("/") or ".." in pattern.split("/"):
                    raise ValueError("inventories paths must be repository relative")
    return result


def load_config(path):
    return parse_config(path.read_text(encoding="utf-8")) if path.exists() else {}


def user_path():
    if os.environ.get("AGENT_DO_HYGIENE_CONFIG"):
        return Path(os.environ["AGENT_DO_HYGIENE_CONFIG"]).expanduser()
    default = Path.home() / ".config/agent-do/hygiene.yaml"
    alternate = (
        Path(os.environ.get("AGENT_DO_HOME", str(Path.home() / ".agent-do")))
        / "hygiene.yaml"
    )
    return default if default.exists() or not alternate.exists() else alternate


def normalize_remote(remote):
    remote = remote.strip().rstrip("/")
    if "://" not in remote and re.match(r"[^/]+@[^:]+:", remote):
        host, path = remote.split(":", 1)
        remote = "https://" + host.split("@")[-1] + "/" + path
    parsed = urlsplit(remote)
    if parsed.hostname:
        return (
            (parsed.hostname + "/" + parsed.path.lstrip("/"))
            .removesuffix(".git")
            .lower()
        )
    return remote.removesuffix(".git")


def resolve(root, visibility=None, repo_config=None):
    user = load_config(user_path())
    repo = (
        repo_config
        if repo_config is not None
        else load_config(root / ".hygiene.yaml")
        if root
        else {}
    )
    validate_config(repo)
    posture, source = (
        visibility or repo.get("visibility"),
        "cli" if visibility else "repo",
    )
    if posture is None and root:
        manna = load_config(root / ".manna/config.yaml")
        if manna.get("git_tracked") is False:
            posture, source = "public", "manna"
        else:
            cache_path = (
                Path(os.environ.get("AGENT_DO_HOME", str(Path.home() / ".agent-do")))
                / "hygiene/repo-visibility.json"
            )
            if cache_path.exists():
                cache = json.loads(cache_path.read_text())
                if not isinstance(cache, dict):
                    raise ValueError("Visibility cache must be a mapping")
                try:
                    remote = (
                        git(root, "config", "--get", "remote.origin.url")
                        .decode()
                        .strip()
                    )
                except ValueError:
                    remote = ""
                cached = cache.get(normalize_remote(remote))
                if cached in ("public", "private"):
                    posture, source = cached, "cache"
    username = getpass.getuser()
    hostname = socket.gethostname().split(".")[0]
    try:
        email = git(root, "config", "--global", "--get", "user.email").decode().strip()
    except ValueError:
        email = ""
    return {
        **user,
        "visibility": posture or "private",
        "visibility_source": source if posture else "offline-default",
        "org_tokens": user.get("org_tokens", []) + repo.get("org_tokens", []),
        "rig_tokens": list(
            dict.fromkeys(
                user.get("rig_tokens", []) + repo.get("rig_tokens", []) + [hostname]
            )
        ),
        "deny_paths": list(
            dict.fromkeys(
                user.get("deny_paths", [])
                + repo.get("deny_paths", [])
                + [
                    str(Path.home()) + "/",
                    "/Users/" + username + "/",
                    "/home/" + username + "/",
                ]
            )
        ),
        "public_emails": user.get("public_emails", []) + repo.get("public_emails", []),
        "waivers": repo.get("waivers", []),
        "doc_facts": repo.get("doc_facts", []),
        "inventories": repo.get("inventories", []),
        "allow_paths": repo.get("allow_paths", []),
        "discovered": {"username": username, "hostname": hostname, "git_email": email},
    }


def write_config(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Refusing to write configuration through a symlink")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(value, handle, indent=2)
        handle.write("\n")


def initialize(args, root):
    path = user_path()
    config = load_config(path)
    for key, values in (
        ("org_tokens", args.org_token),
        ("rig_tokens", args.rig_token),
        ("public_emails", args.public_email),
    ):
        config[key] = list(dict.fromkeys(config.get(key, []) + values))
    resolved = resolve(root, args.visibility)
    if args.write_repo and root is None:
        raise ValueError("--write-repo requires a Git repository")
    write_config(path, config)
    if args.write_repo:
        repo = load_config(root / ".hygiene.yaml")
        repo.update(visibility=resolved["visibility"])
        repo.setdefault("allow_paths", [])
        repo.setdefault("waivers", [])
        write_config(root / ".hygiene.yaml", repo)
    return {
        "schema": "hygiene-init-v1",
        "success": True,
        "config": str(path),
        "visibility": resolved["visibility"],
        "wrote_repo": args.write_repo,
        "identity_signals": sorted(k for k, v in resolved["discovered"].items() if v),
    }
