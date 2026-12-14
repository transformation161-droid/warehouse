"""Read-only, owner-local account check; no login/session, hash export or reset."""
import json
import os
import sys
from server.database import password_valid
from server.managed_pg import binding, transport, role_properties
from server.pg_transport import connect

def probe(dsn, username, candidate=None):
    if not isinstance(username, str) or not 1 <= len(username) <= 120:
        raise ValueError("Invalid owner login")
    if candidate is not None and (not isinstance(candidate, str) or len(candidate) > 1024):
        raise ValueError("Invalid candidate")
    if transport(dsn)["user"] != "ksu_admin":
        raise ValueError("Dedicated admin binding required")
    con = connect(dsn, connect_timeout=10, autocommit=True)
    try:
        # Bounds are session-only. No application login, attempts or sessions are written.
        con.execute("set statement_timeout='10s'")
        con.execute("set lock_timeout='3s'")
        con.execute("set idle_in_transaction_session_timeout='15s'")
        con.execute("begin read only")
        role_properties(con, "ksu_admin")
        row = con.execute(
            "select id,username,role,active,password from ksu.users where username=%s",
            (username,),
        ).fetchone()
        result = {"format": "ksu-owner-access-v1", "read_only": True, "target": None,
                  "password_recoverable_from_database": False, "password_verified": None}
        if row and row[2] == "manager" and row[3] == 1:
            result["target"] = dict(id=row[0], username=row[1], role=row[2], active=True)
            result["password_verified"] = password_valid(candidate, row[4]) if candidate else None
        con.execute("rollback")
        return result
    finally:
        try:
            if not con.closed:
                con.execute("rollback")
        finally:
            con.close()

def main():
    try:
        data = json.loads(sys.stdin.buffer.read(8193).decode("utf-8-sig"))
        if set(data) != {"username", "candidate"}:
            raise ValueError("Explicit local input required")
        result = probe(binding("KSU_PG_ADMIN_DSN"), data["username"], data["candidate"])
        print(json.dumps(result, ensure_ascii=True))
    except Exception as error:
        # Never stringify a driver exception or input; no DSN/hash/password in logs.
        print(json.dumps({"error": "KSU_OWNER_ACCESS_REFUSED", "type": type(error).__name__}))
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
