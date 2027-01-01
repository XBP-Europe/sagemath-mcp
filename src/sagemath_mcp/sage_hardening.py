"""Parts of Sage that reach files or programs, closed where Sage opens them.

PARI's `secure` mode (item 112), a DIMACS SAT solver refused at its
constructor (item 116), and Sage's SQL layer opening its own databases only,
read-only, with ATTACH off (item 118). Each is a second layer under the
boundary, for the calls Sage makes inside itself where no guard runs. The
worker installs them once the startup code has imported Sage
(`_sage_worker._build_namespace`), and again on a reset.

Split out of `_sage_worker.py`. What they install goes onto Sage's own
classes and modules, never into caller code's namespace; the worker reads
every name through this module.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from sagemath_mcp.policy import SecurityViolation


def secure_pari() -> None:
    """Switch PARI to its `secure` mode (REVIEW_ACTIONS 112).

    PARI then refuses `system()`, `extern()`, `install()`, writing files and
    pointing its path defaults elsewhere. Library mode cannot ask the
    confirmation PARI wants before switching it back off, so caller code cannot
    undo it either. A second layer: the boundary keeps PARI values out of caller
    code, and this holds if one gets past it.
    """
    try:
        from sage.libs.pari import pari
    except ImportError:
        return
    # Setting it when it is already set asks for that confirmation too.
    if not int(pari.default("secure")):
        pari.default("secure", 1)


_EXTERNAL_SAT_REFUSAL = (
    "External SAT solvers are not offered: they write the problem to a file and "
    "run an external program. SAT() and SAT(solver='LP') solve in-process: "
    "s = SAT(); s.add_clause((1, 2)); s()"
)


def refuse_external_sat_solvers() -> None:
    """Make Sage refuse to build an external SAT solver (REVIEW_ACTIONS 116).

    A DIMACS solver (`kissat`, `glucose`, `rsat`) writes its problem to a file
    it is given and passes a command it is given to `subprocess.Popen`. The
    boundary holds one that reaches caller code, but Sage's own
    `solve(algorithm='sat', solver=SAT, s_solver='kissat', s_command=...)`
    builds and calls one inside Sage, where no guard runs. So the constructor
    refuses, whoever calls it. `SAT()` picks an in-process solver and
    `SAT(solver='LP')` is one; neither is a DIMACS solver.
    """
    try:
        from sage.sat.solvers.dimacs import DIMACS
    except ImportError:
        return

    def refuse(self: Any, *args: Any, **kwargs: Any) -> None:
        raise SecurityViolation(_EXTERNAL_SAT_REFUSAL)

    DIMACS.__init__ = refuse


# The classes Sage defines on `SQLDatabase`, each of which opens a database it
# locates itself: the graph database and the two Cremona databases. An
# integration test fails when a Sage release adds another.
_SAGE_SQL_DATABASES = frozenset({
    ("sage.graphs.graph_database", "GraphDatabase"),
    ("sage.databases.cremona", "MiniCremonaDatabase"),
    ("sage.databases.cremona", "LargeCremonaDatabase"),
})

_SQL_DATABASE_REFUSAL = (
    "Building an SQL database is not offered: SQLDatabase opens or creates a "
    "database file at any path it is given. Sage's own databases answer, "
    "read-only: GraphQuery(display_cols=['graph6'], num_vertices=4).query_results(), "
    "CremonaDatabase().elliptic_curve('11a1')"
)


class _ReadOnlySQLite:
    """`sqlite3` as Sage's SQL layer sees it in the worker (REVIEW_ACTIONS 118).

    Every connection opens read-only, so SQLite itself refuses to write and
    does not create a file that is not there, and with ATTACH limited to none,
    which stops `VACUUM INTO` as well. The rest is `sqlite3`'s own. It is handed
    the module rather than importing it, so a Python built without the optional
    `sqlite3` still starts a worker (review of #363).
    """

    def __init__(self, sqlite: Any) -> None:
        self._sqlite = sqlite

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sqlite, name)

    def connect(self, database: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs["uri"] = True
        location = f"file:{quote(os.fspath(database))}?mode=ro"
        connection = self._sqlite.connect(location, *args, **kwargs)
        connection.setlimit(self._sqlite.SQLITE_LIMIT_ATTACHED, 0)
        return connection


# The guard installed over `SQLDatabase.__init__`. A reset rebuilds the namespace
# in the same worker and runs `secure_sql_databases` again, and wrapping the
# guard a second time per reset would stack until a query hit the recursion
# limit (review of #363).
_sql_database_guard: Callable[..., None] | None = None


def secure_sql_databases() -> None:
    """Open Sage's SQL databases read-only, and only Sage's (REVIEW_ACTIONS 118).

    `SQLDatabase(path, read_only=False)` created a database file at any path,
    and a query object (`GenericGraphQuery(sql)`, `SQLQuery(db, sql)`) ran any
    SQL on Sage's own graph database, whose connection is writable whatever
    `read_only` says: `ATTACH` created a file anywhere. Every connection the SQL
    layer opens is now read-only with ATTACH off, and only the classes Sage
    defines may open one. The boundary also holds the raw connection and cursor
    `get_connection()`/`get_cursor()` hand out, so neither limit can be lifted.
    """
    try:
        sql_db: Any = importlib.import_module("sage.databases.sql_db")
    except ImportError:
        return
    import sqlite3  # Sage's SQL layer imported it already

    global _sql_database_guard
    sql_db.sqlite = _ReadOnlySQLite(sqlite3)
    database = sql_db.SQLDatabase
    if database.__init__ is _sql_database_guard:
        return
    opens = database.__init__

    def guarded(self: Any, *args: Any, **kwargs: Any) -> None:
        # By identity with the class its module defines: three-argument `type()`
        # sets a class's module and name from a dict (third review of #363).
        cls = type(self)
        home = sys.modules.get(cls.__module__)
        if (
            (cls.__module__, cls.__qualname__) not in _SAGE_SQL_DATABASES
            or getattr(home, cls.__qualname__, None) is not cls
        ):
            raise SecurityViolation(_SQL_DATABASE_REFUSAL)
        opens(self, *args, **kwargs)

    database.__init__ = guarded
    _sql_database_guard = guarded
