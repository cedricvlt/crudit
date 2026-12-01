"""Process-wide crudit settings.

Settings change behaviour for every router of the process, so they are set once
at application start-up, before the first request:

    import crudit

    crudit.configure(superuser_bypasses_allowed_users=True)

Every setting defaults to the historical behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any


@dataclass
class CruditSettings:
    # When True, a user whose ``is_superuser`` is truthy passes the
    # ``allowed_users`` rule on every model: list / options / m2m queries are not
    # narrowed by it, by-id lookups do not 403 on it, and ``_scope_via``
    # children of such models follow. Off by default: an access list then
    # applies to superusers like to anyone else.
    superuser_bypasses_allowed_users: bool = False
    # Name of a user attribute: a user on whom it is truthy passes the
    # ``allowed_users`` rule like a bypassing superuser does (an "all access"
    # role, a group flag…). The attribute must already be loaded — it is read
    # synchronously. None (the default) disables it.
    allowed_users_bypass_attribute: str | None = None


settings = CruditSettings()


def configure(**values: Any) -> CruditSettings:
    """Set one or more settings; unknown names raise ``TypeError``."""
    known = {f.name for f in fields(CruditSettings)}
    unknown = set(values) - known
    if unknown:
        raise TypeError(f"Unknown crudit setting(s): {sorted(unknown)}")
    for name, value in values.items():
        setattr(settings, name, value)
    return settings
