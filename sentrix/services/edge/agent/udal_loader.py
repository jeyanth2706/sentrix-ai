"""Make the cloud's UDAL adapter package importable inside the edge agent.

The 29 adapters are the single source of truth for how SentriX talks to
cameras. Copying them into the edge tree would guarantee drift: a Hikvision
quirk fixed in the cloud would keep failing on-premise until someone
remembered two files existed. So the adapters are *shipped*, not forked —
the edge image copies ``services/api/app/adapters`` in verbatim at build
time and this module makes it importable.

The adapters import exactly one thing from outside their own package::

    from app.core.logging import get_logger

Pulling in the real ``app.core.logging`` would drag in ``app.core.config``,
pydantic-settings, and a database URL the agent has no business owning. So a
three-function shim is registered under that name instead, routing adapter
logs into the agent's existing JSON log line. Adapter source stays byte-for-byte
identical to the cloud's.

If the bundle is absent — an older image, or a dev checkout — importing this
module does not explode. ``udal_available()`` returns False and the agent
reports ``udal_unavailable`` for discovery commands rather than pretending a
scan found nothing, which would read as "no cameras here" to an installer.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from typing import Any

_STATUS: dict[str, Any] = {"available": False, "reason": "not_initialised", "adapters": 0}


def _install_logging_shim(emit: Any) -> None:
    """Register a stand-in for ``app.core.logging`` before adapters import it."""
    if "app.core.logging" in sys.modules:
        return

    class _Logger:
        def __init__(self, name: str) -> None:
            self._name = name

        def _write(self, level: str, event: str, **kw: Any) -> None:
            emit(event, logger=self._name, level=level, **kw)

        def debug(self, event: str, **kw: Any) -> None:
            # Adapter debug chatter is per-probe and high volume; keep it out
            # of the agent's log unless explicitly enabled.
            if os.getenv("SENTRIX_UDAL_DEBUG") == "1":
                self._write("debug", event, **kw)

        def info(self, event: str, **kw: Any) -> None:
            self._write("info", event, **kw)

        def warning(self, event: str, **kw: Any) -> None:
            self._write("warning", event, **kw)

        warn = warning

        def error(self, event: str, **kw: Any) -> None:
            self._write("error", event, **kw)

        def exception(self, event: str, **kw: Any) -> None:
            self._write("error", event, **kw)

        def bind(self, **kw: Any) -> _Logger:
            return self

    app_mod = sys.modules.get("app") or types.ModuleType("app")
    app_mod.__path__ = []  # type: ignore[attr-defined]
    core_mod = types.ModuleType("app.core")
    core_mod.__path__ = []  # type: ignore[attr-defined]
    logging_mod = types.ModuleType("app.core.logging")
    logging_mod.get_logger = lambda name="sentrix": _Logger(name)  # type: ignore[attr-defined]

    app_mod.core = core_mod  # type: ignore[attr-defined]
    core_mod.logging = logging_mod  # type: ignore[attr-defined]
    sys.modules["app"] = app_mod
    sys.modules["app.core"] = core_mod
    sys.modules["app.core.logging"] = logging_mod


def _bundle_dir() -> Path | None:
    """Locate the shipped adapter package.

    Checked in order: explicit override, the image layout, then a developer
    checkout running the agent straight from the repo.
    """
    candidates = []
    if env := os.getenv("SENTRIX_UDAL_PATH"):
        candidates.append(Path(env))
    here = Path(__file__).resolve().parent
    candidates.append(here.parent / "vendor" / "adapters")
    candidates.append(here.parent.parent / "api" / "app" / "adapters")
    for c in candidates:
        if (c / "base.py").is_file() and (c / "__init__.py").is_file():
            return c
    return None


def init_udal(emit: Any) -> bool:
    """Import UDAL. Returns True when the adapters are usable.

    Idempotent, and never raises: discovery degrades to "unavailable, here is
    why" instead of taking down the agent's heartbeat loop.
    """
    if _STATUS["available"]:
        return True

    bundle = _bundle_dir()
    if bundle is None:
        _STATUS.update(available=False, reason="adapter_bundle_missing", adapters=0)
        return False

    _install_logging_shim(emit)

    # Execute the shipped ``__init__.py`` under the package name the adapters
    # use for their own intra-package imports (``from app.adapters.base
    # import ...``). The spec must be registered in sys.modules *before*
    # exec_module, because that __init__ imports its own submodules.
    import importlib.util

    try:
        spec = importlib.util.spec_from_file_location(
            "app.adapters",
            bundle / "__init__.py",
            submodule_search_locations=[str(bundle)],
        )
        if spec is None or spec.loader is None:
            raise ImportError("could not build a module spec for the adapter bundle")
        pkg = importlib.util.module_from_spec(spec)
        sys.modules["app.adapters"] = pkg
        sys.modules["app"].adapters = pkg  # type: ignore[attr-defined]
        spec.loader.exec_module(pkg)
        count = len(pkg.registry.manifest())
    except Exception as exc:  # noqa: BLE001
        sys.modules.pop("app.adapters", None)
        _STATUS.update(available=False, reason=f"import_failed: {str(exc)[:200]}", adapters=0)
        return False

    _STATUS.update(available=True, reason="ok", adapters=count, path=str(bundle))
    return True


def udal_available() -> bool:
    return bool(_STATUS["available"])


def udal_status() -> dict[str, Any]:
    return dict(_STATUS)
