"""Settings from the environment. Every value has a default that works on a laptop."""

from __future__ import annotations

from dataclasses import dataclass

from fieldkit import guard, net
from fieldkit.config import Common, env_int, env_str


@dataclass(frozen=True)
class Settings:
    common: Common
    alertmanager: str  # its address, with any path prefix
    every: int  # seconds between two reads for the history
    watchdog: str  # the alert that always fires; its absence is said. Empty turns that off
    # Hostnames answered to: KLAXON_ALLOWED_HOSTS and the public URL. The guard adds localhost's
    # names, so empty answers to those alone.
    hosts: frozenset[str]


def load() -> Settings:
    common = Common.load("KLAXON")
    net.set_agent(f"klaxon/{common.version} (+https://github.com/LukeEvansTech/klaxon)")
    return Settings(
        common=common,
        alertmanager=env_str("KLAXON_ALERTMANAGER", "http://127.0.0.1:9093").rstrip("/"),
        every=min(60, max(5, env_int("KLAXON_EVERY", 30))),
        watchdog=env_str("KLAXON_WATCHDOG", "Watchdog"),
        hosts=guard.allowed_hosts(env_str("KLAXON_ALLOWED_HOSTS"), common.public_url)
        or frozenset(),
    )
