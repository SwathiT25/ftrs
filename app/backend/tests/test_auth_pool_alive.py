"""auth/user_store._acquire never hands out a connection the server already closed (offline: fake pool, no database).

Seen on Chaisvr 07/12: after 37 h up, every pooled connection had been closed by the `links` relay's 24 h idle timeout, and
each sign-in drew one dead connection and returned 500 until all 10 had been replaced."""
import psycopg2
import pytest

import auth.user_store as us


class Conn:
    def __init__(self, alive=True, closed=0):
        self.alive, self.closed, self.rolled_back = alive, closed, 0

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, sql):
                if not conn.alive:
                    conn.closed = 2
                    raise psycopg2.OperationalError("server closed the connection unexpectedly")
        return Cur()

    def rollback(self):
        self.rolled_back += 1


class Pool:
    def __init__(self, conns):
        self.idle, self.discarded, self.opened = list(conns), [], 0

    def getconn(self):
        if self.idle:
            return self.idle.pop(0)
        self.opened += 1                 # the real pool opens a fresh connection when its idle list is empty
        return Conn()

    def putconn(self, conn, close=False):
        (self.discarded if close else self.idle).append(conn)


def test_dead_connections_are_discarded_and_a_live_one_is_returned():
    dead = [Conn(alive=False) for _ in range(10)]
    pool = Pool(dead)
    conn = us._acquire(pool)
    assert conn.alive and conn.rolled_back == 1          # checked with SELECT 1, left idle (no open transaction)
    assert pool.discarded == dead and pool.opened == 1   # all ten dead ones closed, one fresh one opened


def test_already_closed_connection_is_not_even_queried():
    closed = Conn(alive=True, closed=1)
    pool = Pool([closed, Conn()])
    assert us._acquire(pool) is not closed and pool.discarded == [closed]


def test_live_connection_is_returned_as_is():
    live = Conn()
    pool = Pool([live])
    assert us._acquire(pool) is live and pool.discarded == []


def test_gives_up_after_the_deadline_when_nothing_is_alive(monkeypatch):
    class AlwaysDead(Pool):
        def getconn(self):
            return Conn(alive=False)
    monkeypatch.setattr(us, "_ACQUIRE_TIMEOUT_SECONDS", 0.0)
    with pytest.raises(psycopg2.OperationalError):
        us._acquire(AlwaysDead([]))
