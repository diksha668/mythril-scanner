"""Pick a compiler version from the source's pragma, with a default as fallback.

Mythril's own detection reads `^0.4.10` as exactly 0.4.10 and cannot handle a file
without a pragma, so the version is resolved here and passed with --solv.
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Iterable, List, Optional, Tuple

log = logging.getLogger("mythril_api.solc")

# Comments are removed; strings are matched too so that "//" inside one is left alone
_COMMENT_OR_STRING_RE = re.compile(
    r"(//[^\n]*|/\*.*?\*/)|(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')", re.DOTALL
)
_PRAGMA_RE = re.compile(r"\bpragma\s+solidity\s+([^;]+);")


def pragma_spec(source: str) -> Optional[str]:
    """The version rule from the first real (not commented out) pragma line."""
    code = _COMMENT_OR_STRING_RE.sub(lambda m: " " if m.group(1) else m.group(2), source)
    match = _PRAGMA_RE.search(code)
    if not match:
        return None
    # ">= 0.8.0" -> ">=0.8.0"
    return re.sub(r"([<>=^~])\s+", r"\1", " ".join(match.group(1).split()))


def _installed() -> List[str]:
    import solcx

    return [str(v) for v in solcx.get_installed_solc_versions()]


def _installable() -> List[str]:
    import solcx

    return [str(v) for v in solcx.get_installable_solc_versions()]


# Syntax that only compiles before Solidity 0.5 (used when a file has no pragma)
_OLD_SYNTAX_RE = re.compile(
    r"\b(?:throw|suicide|sha3|callcode)\b|\bvar\s+\w+\s*=|\bmsg\.gas\b|\bblock\.blockhash\b"
)
OLD_DEFAULT = "0.4.26"


def _newest_match(spec: str, versions: Iterable[str]) -> Optional[str]:
    from semantic_version import NpmSpec, Version

    best = NpmSpec(spec).select(Version(v) for v in versions)
    return str(best) if best else None


def pick_version(
    source: str,
    default: str,
    installed: Callable[[], List[str]] = _installed,
    installable: Callable[[], List[str]] = _installable,
) -> Tuple[str, str]:
    """Return (version, origin), where origin is "pragma", "syntax" or "default".

    An installed compiler is preferred (no download); otherwise the newest one that
    can be downloaded. May use the network, so don't call it on the event loop.
    """
    spec = pragma_spec(source)
    if spec:
        for list_versions in (installed, installable):
            try:
                version = _newest_match(spec, list_versions())
            except Exception as exc:  # bad pragma, offline, or solcx unavailable
                log.warning("Could not match pragma %r: %s", spec, exc)
                continue
            if version:
                return version, "pragma"
    if not spec and _OLD_SYNTAX_RE.search(_COMMENT_OR_STRING_RE.sub(" ", source)):
        return OLD_DEFAULT, "syntax"
    return default, "default"
