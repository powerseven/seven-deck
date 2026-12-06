"""数据层兼容入口：只 re-export 顶层 `db.py`，不放 SQL/连接/迁移实现。

#9 之后 SQLite/WAL、migrations、backup、db_cli、repository 是唯一数据层；
`core/db` 只给新分层一个稳定导入点（decisions/0087）。
"""

from ..db import (
    SCHEMA_VERSION,
    DatabaseError,
    DatabaseMigrationError,
    SchemaVersionError,
    StorageBusy,
    StorageUnavailable,
    connect,
    data_dir,
    db_path,
    harden_db_files,
    initialize,
    now_marker,
    read_conn,
    read_existing,
    reset_cache,
    verify,
    write_tx,
)

__all__ = [
    "SCHEMA_VERSION",
    "DatabaseError",
    "DatabaseMigrationError",
    "SchemaVersionError",
    "StorageBusy",
    "StorageUnavailable",
    "connect",
    "data_dir",
    "db_path",
    "harden_db_files",
    "initialize",
    "now_marker",
    "read_conn",
    "read_existing",
    "reset_cache",
    "verify",
    "write_tx",
]
