"""Bound active turns, including delegated children. Hold each case until turn end."""
import logging
import secrets
import threading
import time

from fastapi import HTTPException

from ..domain import require

# A slot is either a specific case or one of N interchangeable quota keys.
_TAKE = """
for i,key in ipairs(KEYS) do
  if redis.call('SET',key,ARGV[1],'NX','PX',ARGV[2]) then return i end
end
return 0
"""
_RENEW = """
for _,key in ipairs(KEYS) do
  if redis.call('GET',key) ~= ARGV[1] then return 0 end
end
for _,key in ipairs(KEYS) do redis.call('PEXPIRE',key,ARGV[2]) end
return 1
"""
_DROP = """
for _,key in ipairs(KEYS) do
  if redis.call('GET',key) == ARGV[1] then redis.call('DEL',key) end
end
return 1
"""


class Limits:
    def __init__(self, total=8, per_user=2, redis=None, ttl_ms=30000):
        if not 1 <= per_user <= total <= 128 or ttl_ms < 300:
            raise ValueError("并发上限应满足 1 ≤ 每人 ≤ 全局 ≤ 128，租期至少300毫秒")
        self.total, self.per_user = total, per_user
        self.redis, self.ttl_ms = redis, ttl_ms
        self.lock = threading.Lock()
        self.held = set()

    def claim(self, uid, case=None, *, turn=True):
        lease = Lease(self, uid)
        try:
            if case is not None:
                lease.reserve(case)
            if turn:
                lease.take(f"{uid}:turn", self.per_user)
                lease.take("all:turn", self.total)
            if self.redis is not None:
                lease.verify()
                threading.Thread(target=lease.heartbeat, daemon=True, name="labpilot-lease").start()
            return lease
        except Exception:
            lease.close()
            raise


class Lease:
    def __init__(self, limits, uid):
        self.limits, self.uid = limits, uid
        self.owner = secrets.token_hex(16)
        self.keys = []
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.deadline = time.monotonic() + limits.ttl_ms / 1000

    def evaluate(self, script, keys):
        try:
            return self.limits.redis.eval(script, len(keys), *keys, self.owner, self.limits.ttl_ms)
        except Exception:
            self.stopped.set()
            raise HTTPException(503, "并发服务暂不可用，请稍后重试") from None

    def take(self, resource, count):
        keys = [f"labpilot:{{runs}}:{resource}:{i}" for i in range(count)]
        with self.lock:
            self.check()
            if self.limits.redis is None:
                with self.limits.lock:
                    key = next((k for k in keys if k not in self.limits.held), None)
                    if key:
                        self.limits.held.add(key)
            else:
                pos = self.evaluate(_TAKE, keys)
                key = keys[pos-1] if pos else None
            if ":case:" in resource or ":session:" in resource:
                require(key, "事项正在其他窗口处理", 409)
            else:
                require(key, "并发任务已满，请在其他任务结束后重试", 429)
            self.keys.append(key)

    def session(self,sid):
        self.take(f"{self.uid}:session:{sid}",1)

    def reserve(self, case):
        with self.lock:
            resource = f"{self.uid}:case:{case}"
            if f"labpilot:{{runs}}:{resource}:0" not in self.keys:
                self.take(resource, 1)

    def check(self):
        if self.limits.redis is not None and time.monotonic() >= self.deadline:
            self.stopped.set()
        require(not self.stopped.is_set(), "任务租约已失效，请刷新后重试", 409)

    def verify(self):
        with self.lock:
            self.check()
            if self.limits.redis is not None:
                started = time.monotonic()
                if not self.evaluate(_RENEW, self.keys):
                    self.stopped.set()
                self.check()
                self.deadline = started + self.limits.ttl_ms / 1000

    def heartbeat(self):
        while not self.stopped.wait(self.limits.ttl_ms / 3000):
            try:
                self.verify()
            except HTTPException:
                return

    def close(self):
        self.stopped.set()
        with self.lock:
            if not self.keys:
                return
            if self.limits.redis is None:
                with self.limits.lock:
                    self.limits.held.difference_update(self.keys)
            else:
                try:
                    self.evaluate(_DROP, self.keys)
                except HTTPException:
                    logging.getLogger(__name__).warning("Redis 暂不可用，等待租约自然过期")
            self.keys.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
