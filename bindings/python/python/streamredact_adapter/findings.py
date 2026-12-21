"""Named findings for reports, masking and the unified LiteLLM guardrail.

A verdict API answers "may this field leave?". These helpers also say which
rule fired and where, so a caller can report or mask. They never return the
matched bytes themselves.
"""

from heapq import merge
from operator import itemgetter
from pathlib import Path

from streamredact_native import CodeIndex, Scanner

from .rules import PolicyFileError, expand_presets, read_policy

FIELDS = frozenset({"dlp_patterns", "dlp_presets", "dlp_proximity", "dlp_luhn", "dlp_code_files", "dlp_code_width"})
MAX_FINDINGS = 1000


def redaction_scanner(settings):
    """Compile the shared CLI and Python streaming policy subset."""
    if settings.keys() - {"dlp_patterns", "dlp_presets", "dlp_proximity", "dlp_luhn"}:
        raise PolicyFileError("Supported keys are dlp_patterns, dlp_presets, dlp_proximity and dlp_luhn.")
    try:
        return NamedRules(settings).scanner
    except (ValueError, TypeError, OverflowError):
        raise PolicyFileError(
            "Check the policy JSON, preset names and bounded regexes (1..1024 bytes). "
            "Run streamredact presets to list available names."
        ) from None


class NamedRules:
    """Compile pattern, preset, proximity and code-reference rules with report names."""

    def __init__(self, settings):
        extra = settings.keys() - FIELDS
        if extra:
            raise ValueError(f"unsupported policy field: {', '.join(sorted(extra))}")
        presets = settings.get("dlp_presets", [])
        if (not isinstance(presets, list) or not all(isinstance(p, str) for p in presets)
                or len(set(presets)) != len(presets)):
            raise ValueError("dlp_presets must be a list of distinct preset names")
        patterns = settings.get("dlp_patterns", [])
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise ValueError("dlp_patterns must be a list of strings")
        proximity = settings.get("dlp_proximity", [])
        if not isinstance(proximity, list) or not all(
            isinstance(r, list) and len(r) == 3 and isinstance(r[0], str) and isinstance(r[1], str)
            and type(r[2]) is int and 0 <= r[2] <= 1024 for r in proximity
        ):
            raise ValueError("dlp_proximity must be a list of [word, word, gap]")
        luhn = settings.get("dlp_luhn", [])
        if not isinstance(luhn, list) or any(type(i) is not int or not 0 <= i < len(patterns) for i in luhn):
            raise ValueError("expected zero-based regex indices for dlp_luhn")
        patterns, luhn, self.names = expand_presets(presets, patterns, luhn)
        self.names += [f"proximity/{i}" for i in range(len(proximity))]
        self.scanner = Scanner(patterns, [tuple(r) for r in proximity], luhn=luhn) if patterns or proximity else None
        self._markers = [f"[REDACTED:{name}]".encode() for name in self.names]
        self.code = None
        files = settings.get("dlp_code_files")
        if files is not None or "dlp_code_width" in settings:
            width = settings.get("dlp_code_width", 64)
            if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
                raise ValueError("dlp_code_files must be a non-empty list of paths")
            if type(width) is not int or not 32 <= width <= 1024:
                raise ValueError("dlp_code_width must be an integer from 32 to 1024")
            self.code = CodeIndex([Path(f).read_bytes() for f in files], width=width)
            self.code_names = [f"code/{Path(f).name}" for f in files]
        if self.scanner is None and self.code is None:
            raise ValueError("the policy has no rules")

    def findings(self, data, limit=MAX_FINDINGS):
        """Yield (rule name, start, end) byte ranges in order.

        The first pattern match is exact. Later matches restart after the
        previous one, so a word boundary at the restart point sees no preceding
        byte. A protected-code match is reported once per field.
        """
        found = yield from self._pattern_findings(data, limit)
        if self.code is not None and found < limit:
            yield from self._code_findings(data)

    def _pattern_findings(self, data, limit):
        found = 0
        offset = 0
        while self.scanner is not None and offset < len(data) and found < limit:
            if offset and len(data) - offset > 65536:
                # Slice bounded pieces instead of copying the entire remaining
                # file for every early match. Only a final hit can stop the scan.
                scan = self.scanner.scan()
                for pos in range(offset, len(data), 32768):
                    if scan.push(data[pos:pos + 32768]) is not None:
                        break
                hit = scan.finish()
            else:
                hit = self.scanner.scan_chunks([data[offset:]])
            if hit is None:
                break
            rule, start, end = hit
            yield self.names[rule], offset + start, offset + end
            found += 1
            offset += max(end, start + 1)
        return found

    def _code_findings(self, data):
        hit = self.code.scan_chunks([data])
        if hit is not None:
            rule, start, end = hit
            yield self.code_names[rule], start, end

    def first(self, data):
        return next(self.findings(data, limit=1), None)

    def first_text(self, text):
        """Return the first named byte span, borrowing compact ASCII strings."""
        # Borrowing non-ASCII str can retain an extra UTF-8 cache on the
        # caller's object. Use the original byte path for those and for code.
        if self.code is None and type(text) is str and text.isascii():
            hit = self.scanner._first_text(text)
            return None if hit is None else (self.names[hit[0]], hit[1], hit[2])
        return self.first(text.encode("utf-8", errors="surrogatepass"))

    def mask_for_gateway(self, text):
        """Return (safe text, None) or (None, blocking code rule)."""
        if self.code is None and type(text) is str and text.isascii():
            output = self.scanner._mask_gateway(text, self._markers)
            return (text if output is None else output.decode("utf-8", errors="replace")), None
        data = text.encode("utf-8", errors="surrogatepass")
        if self.code is not None:
            hit = next(self._code_findings(data), None)
            if hit is not None:
                return None, hit[0]
        if self.scanner is None:
            return text, None
        # The gateway needs only the transformed field, never an audit list.
        masked = self.scanner._mask_named(data, self._markers)
        if masked is None:
            return text, None
        return masked[0].decode("utf-8", errors="replace"), None

    def mask(self, text, template="[REDACTED:{rule}]"):
        """Replace each match in a str and return (masked text, rule names)."""
        data = text.encode("utf-8", errors="surrogatepass")
        code = list(self._code_findings(data)) if self.code is not None else []
        if not code and self.scanner is not None and template == "[REDACTED:{rule}]":
            masked = self.scanner._mask_named(data, self._markers)
            if masked is None:
                return text, []
            output, indices = masked
            return output.decode("utf-8", errors="replace"), [self.names[i] for i in indices]
        # Report limits must never truncate a transformation. Each match
        # advances at least one byte. Merge the single code hit in byte order.
        spans = self._pattern_findings(data, len(data))
        if code:
            spans = merge(spans, code, key=itemgetter(1))
        names = []
        out = bytearray()
        cursor = 0
        for rule, start, end in spans:
            if not rule.startswith("code/"):
                names.append(rule)
            if start < cursor:
                start = cursor
            if end <= start:
                continue
            out += data[cursor:start] + template.format(rule=rule).encode()
            cursor = end
        if not names and not code:
            return text, []
        names.extend(rule for rule, _, _ in code)
        out += data[cursor:]
        return out.decode("utf-8", errors="replace"), names


def unified_rules(settings):
    settings = dict(settings)
    join = settings.pop("dlp_join_tool_results", False)
    if type(join) is not bool:
        raise ValueError("dlp_join_tool_results must be boolean")
    action = settings.pop("dlp_action", "block")
    if action not in ("block", "mask"):
        raise ValueError("dlp_action must be 'block' or 'mask'")
    if "dlp_policy_file" in settings:
        path = settings.pop("dlp_policy_file")
        if settings:
            raise ValueError("use dlp_policy_file alone or use inline rules")
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("dlp_policy_file must be an absolute path")
        settings = read_policy(path)
    return NamedRules(settings), action, join
