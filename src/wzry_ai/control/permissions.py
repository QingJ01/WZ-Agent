"""Only the active session writer can grant a short-lived input permission.

Device backends check again at the transport boundary. A stale worker, another
device, or a plain call to a legacy helper has no ambient authority.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import os
from threading import Event, get_ident
from time import monotonic
from typing import Iterator, Mapping

SCOPES = frozenset({"ui", "battle", "maintenance", "prepare"})
MODES = ("observe", "demo", "execute", "replay")


@dataclass(frozen=True)
class RunOptions:
    mode: str = "observe"
    device: str = ""
    scopes: frozenset[str] = frozenset()

    def __post_init__(self):
        if self.device.startswith("-") or any(c.isspace() for c in self.device):
            raise ValueError("设备序列号格式无效")
        if self.mode not in MODES:
            raise ValueError(f"无效运行模式 {self.mode}")
        object.__setattr__(self, "scopes", frozenset(self.scopes))
        if self.mode == "execute":
            if not self.device.strip() or not self.scopes or not self.scopes <= SCOPES:
                raise ValueError("执行模式需要明确指定设备和操作范围")
        elif self.scopes:
            raise ValueError("观察、示范和回放不能持有控制权限")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, device: str | None = None):
        source = os.environ if env is None else env
        mode = source.get("WZRY_RUN_MODE", "").lower().strip()
        demo = source.get("WZRY_HUMAN_DEMO_ENABLED", "").lower() in {"1", "yes", "true", "on"}
        mode = mode or ("demo" if demo else "observe")
        serial = (device if device is not None else source.get("WZRY_ADB_DEVICE", "")).strip()
        scopes = frozenset()
        if mode == "execute":
            if demo:
                raise ValueError("人工示范与受控执行不能同时开启")
            if source.get("WZRY_AI_CONTROL_ENABLED", "1").strip().lower() not in {
                "1",
                "true",
                "on",
                "yes",
            }:
                return cls("observe", serial)
            scopes = frozenset(
                s.strip() for s in source.get("WZRY_CONTROL_SCOPES", "").split(",") if s.strip()
            )
        return cls(mode, serial if mode != "replay" else "", scopes)


@dataclass
class _Grant:
    gate: Gate
    scope: str
    until: float
    cleanup: bool = False
    valid: bool = True
    owner: int = field(default_factory=get_ident)


_active: ContextVar[_Grant | None] = ContextVar("wz_input_grant", default=None)


class Gate:
    """Owned by a single session. Revoking is permanent, even after a restart."""

    def __init__(self, options: RunOptions):
        self.options = options
        self._revoked = Event()
        self._suspended = Event()

    @property
    def revoked(self) -> bool:
        return self._revoked.is_set()

    def revoke(self) -> None:
        self._revoked.set()

    @property
    def suspended(self) -> bool:
        return self._suspended.is_set() and not self.revoked

    def suspend(self):
        self._suspended.set()

    def resume_verified(self):
        # Never resets a revoked grant, even if stop races with recovery.
        self._suspended.clear()

    def allows(self, scope: str) -> bool:
        return not self.revoked and not self.suspended and scope in self.options.scopes

    @contextmanager
    def authorize(
        self, scope: str, *, until: float = float("inf"), cleanup: bool = False
    ) -> Iterator[bool]:
        # Cleanup permits can only send UP on touches held by this controller.
        grant = _Grant(self, scope, until, cleanup)
        token = _active.set(grant)
        try:
            yield permitted(scope, self.options.device, release=cleanup)
        finally:
            grant.valid = False
            _active.reset(token)


def permitted(scope: str, device: str | None = None, *, release: bool = False) -> bool:
    grant = _active.get()
    if not grant or not grant.valid or grant.owner != get_ident() or scope != grant.scope:
        return False
    opt = grant.gate.options
    if device is not None and (not device or opt.device != device):
        return False
    if scope not in opt.scopes:
        return False
    if release:
        return True
    return not grant.cleanup and grant.gate.allows(scope) and monotonic() <= grant.until


def key_scope(key: str) -> str:
    return "maintenance" if key in {"1", "2", "3", "4"} else "battle"
