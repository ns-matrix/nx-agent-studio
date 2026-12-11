"""Agent Room permission engine.

Granular scopes (READ, WRITE, BROWSER, EXTERNAL, SYSTEM, ADMIN) mapped onto
the L0-L5 authorization hierarchy:

  L0  observe/read      READ      automatically allowed within scope
  L1  private memory    WRITE     own memories + notebook (autonomous)
  L2  browser / UI      BROWSER   allowed within assigned environment
  L3  external actions  EXTERNAL  policy or human approval required
  L4  system / code     SYSTEM    restricted execution (admin only)
  L5  administrative    ADMIN     administrator only

Hard rules:
- Agents NEVER modify their own scopes. ``set_scopes`` is admin-only and
  every grant/revoke is audit-logged; there is no agent-callable path.
- Every tool invocation passes through :func:`require_scope`.
- Default profile grants READ/WRITE/BROWSER only; EXTERNAL, SYSTEM and
  ADMIN start disabled (autonomy is bounded by the assigned profile).
"""
from __future__ import annotations

import logging

from .models import timestamp
from .room_errors import RoomError

log = logging.getLogger('NX.permissions')

SCOPES: tuple[str, ...] = ('READ', 'WRITE', 'BROWSER', 'EXTERNAL', 'SYSTEM', 'ADMIN')

#: scope -> minimum authorization level in the L0-L5 hierarchy
SCOPE_LEVEL: dict[str, str] = {
    'READ': 'L0', 'WRITE': 'L1', 'BROWSER': 'L2',
    'EXTERNAL': 'L3', 'SYSTEM': 'L4', 'ADMIN': 'L5',
}

LEVELS: tuple[str, ...] = ('L0', 'L1', 'L2', 'L3', 'L4', 'L5')

#: New agents are granted private + browser autonomy only.
DEFAULT_GRANTS: frozenset[str] = frozenset({'READ', 'WRITE', 'BROWSER'})


def ensure_profile(store, agent_id: str) -> dict[str, bool]:
    """Idempotently create the default scope profile for an agent."""
    with store.connection() as db:
        n = db.execute('SELECT COUNT(*) FROM agent_scopes WHERE agent_id=?',
                       (agent_id,)).fetchone()[0]
        if n == 0:
            db.executemany(
                'INSERT OR IGNORE INTO agent_scopes (agent_id,scope,granted,updated_at) '
                'VALUES (?,?,?,?)',
                [(agent_id, s, int(s in DEFAULT_GRANTS), timestamp())
                 for s in SCOPES])
    return get_scopes(store, agent_id)


def get_scopes(store, agent_id: str) -> dict[str, bool]:
    """Return the full scope profile; missing rows fall back to defaults."""
    with store.connection() as db:
        rows = {r['scope']: bool(r['granted']) for r in db.execute(
            'SELECT scope,granted FROM agent_scopes WHERE agent_id=?', (agent_id,))}
    if not rows:
        return {s: s in DEFAULT_GRANTS for s in SCOPES}
    return {s: rows.get(s, s in DEFAULT_GRANTS) for s in SCOPES}


def level_of(scopes: dict[str, bool]) -> str:
    """Highest authorization level the profile reaches (L0 when nothing set)."""
    granted = [SCOPE_LEVEL[s] for s, on in scopes.items() if on and s in SCOPE_LEVEL]
    return max(granted, key=lambda l: LEVELS.index(l)) if granted else 'L0'


def require_scope(store, agent_id: str, scope: str) -> None:
    """Permission gate every tool invocation must pass. Raises RoomError."""
    scope = scope.upper()
    if scope not in SCOPES:
        raise RoomError('invalid', f'Unknown scope: {scope}')
    scopes = get_scopes(store, agent_id)
    if not scopes.get(scope, False):
        raise RoomError(
            'forbidden',
            f'Scope {scope} ({SCOPE_LEVEL[scope]}) is not granted to this agent. '
            'An administrator must grant it; agents cannot self-elevate.')
    # EXTERNAL+ actions additionally require an approved human decision at the
    # call site (approval workflow); the scope check happens here first.


def require_level(store, agent_id: str, level: str) -> None:
    level = level.upper()
    if level not in LEVELS:
        raise RoomError('invalid', f'Unknown level: {level}')
    current = level_of(get_scopes(store, agent_id))
    if LEVELS.index(current) < LEVELS.index(level):
        raise RoomError(
            'forbidden',
            f'Operation requires {level}; agent is at {current}. '
            'Agents cannot elevate their own permissions.')


def set_scopes(store, agent_id: str, grants: dict[str, bool],
               actor: str = 'admin') -> dict[str, bool]:
    """ADMIN-ONLY scope change. Refuses any non-admin actor (no self-elevation)."""
    if actor != 'admin':
        raise RoomError('self_elevation',
                        'Agents may not modify their own permission scopes.')
    unknown = set(grants) - set(SCOPES)
    if unknown:
        raise RoomError('invalid', 'Unknown scopes: ' + ', '.join(sorted(unknown)))
    before = get_scopes(store, agent_id)
    now = timestamp()
    with store.connection() as db:
        for scope in SCOPES:
            if scope in grants:
                db.execute(
                    """INSERT INTO agent_scopes (agent_id,scope,granted,updated_at)
                       VALUES (?,?,?,?)
                       ON CONFLICT(agent_id,scope) DO UPDATE SET
                         granted=excluded.granted, updated_at=excluded.updated_at""",
                    (agent_id, scope, int(bool(grants[scope])), now))
    after = get_scopes(store, agent_id)
    changed = {s: (before[s], after[s]) for s in SCOPES if before[s] != after[s]}
    log.info('PERMISSIONS | scopes updated | agent=%s | changed=%s',
             agent_id[:8], changed)
    return after


def validate_skill_permissions(required: list[str]) -> list[str]:
    """Validate a skill's required scopes against the known scope set."""
    bad = [s for s in required if s.upper() not in SCOPES]
    if bad:
        raise RoomError('invalid',
                        'Skill requires unknown scopes: ' + ', '.join(sorted(bad)))
    return [s.upper() for s in required]
