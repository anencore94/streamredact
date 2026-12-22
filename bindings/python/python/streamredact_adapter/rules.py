"""Compile an operator-owned policy locally, without importing a gateway SDK."""

from pathlib import Path
from hashlib import sha256

from streamredact_native import CodeIndex, RenameIndex, Scanner, preset_names, preset_rules

from ._chat_policy import DEFAULT_PATTERNS, DEFAULT_PROXIMITY
from .agent import AgentPolicy, _load_json
from .sessions import SignalPolicy

_FIELDS = {"dlp_patterns", "dlp_presets", "dlp_proximity", "dlp_code_files", "dlp_code_width", "dlp_normalize",
           "dlp_cross_turn", "dlp_join_tool_results", "dlp_luhn", "dlp_rename_tokens", "dlp_signals"}
_MAX_POLICY_BYTES = 1024 * 1024


class PolicyFileError(ValueError):
    """A policy file diagnostic safe to display without its path or data."""


def read_policy(path, *, digest=None):
    """Read a strict JSON policy file of at most 1 MiB."""
    try:
        with Path(path).open("rb") as source:
            raw = source.read(_MAX_POLICY_BYTES + 1)
    except (OSError, ValueError):
        raise PolicyFileError("Cannot read the policy file. Check its path and permissions.") from None
    if len(raw) > _MAX_POLICY_BYTES:
        raise PolicyFileError("Reduce the policy file to 1 MiB or less.")
    if digest is not None:
        digest.update(raw)
    try:
        data = _load_json(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise PolicyFileError("Save the policy file as UTF-8.") from None
    except (ValueError, RecursionError):
        raise PolicyFileError("Use valid JSON without duplicate keys or non-finite numbers.") from None
    if not isinstance(data, dict):
        raise PolicyFileError("Use a JSON object at the top level of the policy.")
    return data


def load_agent_policy(path, *, digest=None, sources=None) -> AgentPolicy:
    """Read a strict JSON policy. Omitted rule families are disabled."""
    try:
        data = read_policy(path, digest=digest)
    except (OSError, ValueError):
        raise ValueError("expected a readable UTF-8 JSON policy up to 1 MiB") from None
    if data.keys() - _FIELDS:
        raise ValueError("unexpected agent policy field")
    patterns = data.setdefault("dlp_patterns", [])
    pairs = data.setdefault("dlp_proximity", [])
    if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
        raise ValueError("dlp_patterns must be a list of strings")
    if not isinstance(pairs, list) or any(
        not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) for x in row[:2])
        or type(row[2]) is not int or not 0 <= row[2] <= 1024 for row in pairs
    ):
        raise ValueError("expected keyword pairs with non-negative byte gaps")
    try:
        return _compile_rules({**data, "dlp_agent_mode": True}, sources=sources)
    except (ValueError, OverflowError, TypeError):
        raise ValueError("invalid DLP rule or reference file") from None


def _load_code_index(files, width, tokens, hashes=None):
    if not isinstance(files, list) or not files:
        raise ValueError("dlp_code_files must be a non-empty list of absolute paths")
    if type(width) is not int or not 32 <= width <= 1024:
        raise ValueError("dlp_code_width must be an integer from 32 to 1024")
    remaining = 1024 * 1024
    sources = []
    for name in files:
        if not isinstance(name, str) or not Path(name).is_absolute():
            raise ValueError("expected an absolute reference file path")
        try:
            path = Path(name)
            if not path.is_file():
                raise ValueError("expected a regular reference file")
            with path.open("rb") as file:
                source = file.read(remaining + 1)
        except OSError:
            raise ValueError("could not read a reference file") from None
        remaining -= len(source)
        if remaining < 0:
            raise ValueError("code references exceed 1 MiB")
        if hashes is not None:
            hashes.append(sha256(source).hexdigest())
        sources.append(source)
    return CodeIndex(sources, width=width), RenameIndex(sources, tokens=tokens) if tokens else None


def _compile_rules(params, *, sources=None):
    if "dlp_policy_file" in params:
        if any(k.startswith("dlp_") and k != "dlp_policy_file" for k in params if isinstance(k, str)):
            raise ValueError("use dlp_policy_file alone or use inline rules")
        path = params["dlp_policy_file"]
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("dlp_policy_file must be an absolute path")
        return load_agent_policy(path)

    allowed = _FIELDS | {"dlp_agent_mode"}
    if any(key.startswith("dlp_") and key not in allowed for key in params if isinstance(key, str)):
        raise ValueError("unknown StreamRedact rule setting")
    agent = params.get("dlp_agent_mode", False)
    if not isinstance(agent, bool):
        raise ValueError("dlp_agent_mode must be a boolean")
    normalize = params.get("dlp_normalize", False)
    if type(normalize) is not bool or (normalize and not agent):
        raise ValueError("dlp_normalize requires agent mode and a boolean")
    cross_turn = params.get("dlp_cross_turn", False)
    if type(cross_turn) is not bool or (cross_turn and not agent):
        raise ValueError("dlp_cross_turn requires agent mode and a boolean")
    join = params.get("dlp_join_tool_results", False)
    if type(join) is not bool or (join and not agent):
        raise ValueError("dlp_join_tool_results requires agent mode and a boolean")
    signal_policy = None
    if "dlp_signals" in params:
        settings = params["dlp_signals"]
        if (not cross_turn or not isinstance(settings, dict) or "patterns" not in settings
                or settings.keys() - {"patterns", "threshold", "window", "groups"}):
            raise ValueError("expected dlp_signals settings and dlp_cross_turn")
        signal_policy = SignalPolicy(**settings)
    tokens = params.get("dlp_rename_tokens")
    if "dlp_rename_tokens" in params and (type(tokens) is not int or not 12 <= tokens <= 128):
        raise ValueError("expected 12 to 128 rename tokens")
    code_index = rename_index = None
    if "dlp_code_files" in params or "dlp_code_width" in params or tokens is not None:
        if not agent:
            raise ValueError("code references require dlp_agent_mode")
        code_index, rename_index = _load_code_index(
            params.get("dlp_code_files"), params.get("dlp_code_width", 64), tokens, sources)
    presets = params.get("dlp_presets", [])
    if (not isinstance(presets, list) or any(not isinstance(n, str) for n in presets)
            or len(set(presets)) != len(presets)):
        raise ValueError("dlp_presets must be a list of distinct preset names")
    patterns = params.get("dlp_patterns")
    proximity = params.get("dlp_proximity")
    # The synthetic demo rules only apply when no rule source is configured.
    patterns = (() if presets else DEFAULT_PATTERNS) if patterns is None else patterns
    proximity = (() if presets else DEFAULT_PROXIMITY) if proximity is None else proximity
    if not isinstance(patterns, (list, tuple)) or any(not isinstance(p, str) for p in patterns):
        raise ValueError("expected a sequence of regex strings")
    if not isinstance(proximity, (list, tuple)) or any(
        not isinstance(row, (list, tuple)) or len(row) != 3 or not all(isinstance(x, str) for x in row[:2])
        or type(row[2]) is not int or not 0 <= row[2] <= 1024 for row in proximity
    ):
        raise ValueError("expected keyword pairs with non-negative byte gaps")
    indices = params.get("dlp_luhn", [])
    if not isinstance(indices, list) or any(type(i) is not int or not 0 <= i < len(patterns) for i in indices):
        raise ValueError("expected zero-based regex indices for dlp_luhn")
    patterns, indices, _ = expand_presets(presets, patterns, indices)
    if not patterns and not proximity and code_index is None and signal_policy is None:
        raise ValueError("at least one DLP rule is required")
    scanner = Scanner(patterns, [tuple(rule) for rule in proximity], luhn=indices)
    if not agent:
        return scanner
    return AgentPolicy(scanner, code_index=code_index, rename_index=rename_index,
                       normalize=normalize, cross_turn=cross_turn, signal_policy=signal_policy, join_tool_results=join)


def expand_presets(presets, patterns, luhn=()):
    """Return operator patterns followed by preset rules, Luhn indices and a report name per regex.

    Operator patterns keep their indices and win ties at the same offset.
    """
    patterns = list(patterns)
    luhn = list(luhn)
    names = [f"pattern/{i}" for i in range(len(patterns))]
    known = set(preset_names())
    if any(type(i) is not int or not 0 <= i < len(patterns) for i in luhn):
        raise ValueError("expected zero-based regex indices for dlp_luhn")
    checked_presets = {patterns[i] for i in luhn}
    for preset in presets:
        if preset not in known:
            raise ValueError(f"unknown preset {preset!r}; choose from {sorted(known)}")
        for name, pattern, checked in preset_rules(preset):
            if checked:
                if pattern in checked_presets:
                    continue
                checked_presets.add(pattern)
                luhn.append(len(patterns))
            patterns.append(pattern)
            names.append(f"{preset}/{name}")
    return patterns, luhn, names
