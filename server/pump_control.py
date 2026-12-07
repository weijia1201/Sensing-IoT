"""Local USB pump command queue. A RUN is dispatched at most once."""
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

PROTOCOL = 'growlab-pump-v2'
MIN_MS, MAX_MS, SESSION_MS = 100, 30000, 120000
ID = re.compile(r'^[0-9a-f]{32}$')
EVENTS = {'BOOT_OFF', 'STATUS', 'RUN_ACCEPTED', 'FINISHED', 'STOPPED', 'SERIAL_LOST',
          'HOST_TIMEOUT', 'INVALID_INPUT', 'USB_ONLY', 'DUPLICATE', 'INVALID_DURATION',
          'COOLDOWN', 'SESSION_LIMIT'}


class PumpError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class PumpStore:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path), clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
                CREATE TABLE IF NOT EXISTS commands (
                    id TEXT PRIMARY KEY, action TEXT NOT NULL, duration_ms INTEGER NOT NULL,
                    state TEXT NOT NULL, created_at REAL NOT NULL, sent_at REAL,
                    finished_at REAL, event TEXT, error TEXT, boot_id TEXT
                );
                CREATE TABLE IF NOT EXISTS link (
                    id INTEGER PRIMARY KEY CHECK(id=1), collector TEXT, tick REAL NOT NULL DEFAULT 0,
                    last_event REAL NOT NULL DEFAULT 0, payload TEXT NOT NULL DEFAULT '{}',
                    state TEXT NOT NULL DEFAULT 'offline', active_id TEXT,
                    started_at REAL, cooldown_until REAL NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO link(id) VALUES(1);
            ''')

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.path, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def _view(self, c):
        now = self.clock()
        link = dict(c.execute('SELECT * FROM link WHERE id=1').fetchone())
        payload = json.loads(link['payload'])
        running = link['state'] == 'running'
        duration = payload.get('duration_ms', 0)
        event_allowance = duration / 1000 + 5 if running else 5
        connected = (payload.get('protocol') == PROTOCOL and now - link['tick'] < 2.5
                     and now - link['last_event'] < event_allowance)
        pending = c.execute("SELECT id FROM commands WHERE state IN ('queued','sent','accepted') LIMIT 1").fetchone()
        remaining = max(0, duration - int((now - (link['started_at'] or now)) * 1000)) if running else 0
        state = link['state'] if connected else ('unknown' if link['state'] in ('running', 'unknown') else 'offline')
        if connected and running and remaining == 0:
            state = 'waiting_stop'
        cooldown_ms = max(0, int((link['cooldown_until'] - now) * 1000))
        return dict(connected=connected, state=state, ready=connected and state == 'idle' and not pending and not cooldown_ms,
                    remaining_ms=remaining, cooldown_ms=cooldown_ms, active_id=link['active_id'],
                    reserved_ms=payload.get('reserved_ms', 0), min_duration_ms=MIN_MS,
                    max_duration_ms=min(MAX_MS, payload.get('max_duration_ms', MAX_MS)),
                    session_limit_ms=min(SESSION_MS, payload.get('session_limit_ms', SESSION_MS)),
                    boot_id=str(payload.get('boot_id', '')), firmware=payload.get('protocol'),
                    last_event_at=link['last_event'], pending=bool(pending))

    def snapshot(self):
        with self.db() as c:
            result = self._view(c)
            result['history'] = [dict(r) for r in c.execute('SELECT * FROM commands ORDER BY created_at DESC LIMIT 12')]
            result['server_time'] = self.clock()
            return result

    def submit(self, action, request_id, duration_ms=0):
        if action not in ('RUN', 'STOP') or not isinstance(request_id, str) or not ID.fullmatch(request_id):
            raise PumpError('无效的控制指令编号', 400)
        if action == 'RUN' and (type(duration_ms) is not int or not MIN_MS <= duration_ms <= MAX_MS):
            raise PumpError('出水时长必须为 0.1–30 秒', 400)
        if action == 'STOP':
            duration_ms = 0
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            existing = c.execute('SELECT * FROM commands WHERE id=?', (request_id,)).fetchone()
            if existing:
                if existing['action'] != action or existing['duration_ms'] != duration_ms:
                    raise PumpError('这个指令编号已用于其他操作')
                return dict(existing)
            view = self._view(c)
            if action == 'RUN':
                if not view['ready']:
                    raise PumpError('设备未就绪、正在出水或仍在冷却，请等待状态更新')
                if duration_ms > view['max_duration_ms'] or duration_ms + view['reserved_ms'] > view['session_limit_ms']:
                    raise PumpError('超过单次时长或本次上电的累计出水额度')
            else:
                c.execute("UPDATE commands SET state='cancelled', finished_at=?, error='被停止指令取消' WHERE action='RUN' AND state='queued'", (self.clock(),))
            c.execute('INSERT INTO commands(id,action,duration_ms,state,created_at,boot_id) VALUES(?,?,?,?,?,?)',
                      (request_id, action, duration_ms, 'queued', self.clock(), view['boot_id']))
            return dict(c.execute('SELECT * FROM commands WHERE id=?', (request_id,)).fetchone())

    def claim_link(self, collector):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            now = self.clock()
            c.execute("UPDATE commands SET state='unknown',finished_at=?,error='采集连接已重建，不重发开泵指令' WHERE state IN ('sent','accepted')", (now,))
            c.execute("UPDATE commands SET state='cancelled',finished_at=?,error='连接重建，已取消未执行指令' WHERE action='RUN' AND state='queued'", (now,))
            c.execute("UPDATE link SET collector=?,tick=?,last_event=0,payload='{}',state='offline',active_id=NULL,started_at=NULL,cooldown_until=0 WHERE id=1", (collector, now))
            c.execute("INSERT INTO commands(id,action,duration_ms,state,created_at) VALUES(?,'STOP',0,'queued',?)", (uuid.uuid4().hex, now))

    def touch(self, collector):
        with self.db() as c:
            c.execute('UPDATE link SET tick=? WHERE id=1 AND collector=?', (self.clock(), collector))

    def disconnect(self, collector):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT collector FROM link WHERE id=1').fetchone()[0] != collector:
                return
            c.execute("UPDATE link SET tick=0,state=CASE WHEN state='running' THEN 'unknown' ELSE 'offline' END WHERE id=1")
            c.execute("UPDATE commands SET state='unknown',finished_at=?,error='USB 断开，未确认执行结果，不重发' WHERE state IN ('sent','accepted')", (self.clock(),))
            c.execute("UPDATE commands SET state='cancelled',finished_at=?,error='USB 断开' WHERE action='RUN' AND state='queued'", (self.clock(),))

    def observe(self, collector, event):
        if not isinstance(event, dict) or event.get('protocol') != PROTOCOL or event.get('event') not in EVENTS:
            return False
        for field in ('boot_id', 'duration_ms', 'elapsed_ms', 'cooldown_ms', 'reserved_ms', 'max_duration_ms', 'session_limit_ms'):
            if type(event.get(field)) is not int or not 0 <= event[field] <= 4294967295:
                return False
        for field in ('command_id', 'run_id'):
            if not isinstance(event.get(field), str) or (event[field] and not ID.fullmatch(event[field])):
                return False
        if type(event.get('running')) is not bool:
            return False
        if event['event'] != 'RUN_ACCEPTED' and event['running']:
            return False
        if event['event'] == 'RUN_ACCEPTED' and (not event['running'] or not event['command_id'] or not MIN_MS <= event['duration_ms'] <= MAX_MS):
            return False
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            link = c.execute('SELECT * FROM link WHERE id=1').fetchone()
            if link['collector'] != collector:
                return False
            now, name = self.clock(), event['event']
            previous = json.loads(link['payload'])
            if previous.get('boot_id') is not None and previous['boot_id'] != event['boot_id']:
                c.execute("UPDATE commands SET state='unknown',finished_at=?,error='开发板已重启' WHERE state IN ('sent','accepted')", (now,))
                c.execute("UPDATE commands SET state='cancelled',finished_at=?,error='开发板已重启' WHERE action='RUN' AND state='queued'", (now,))
            if name == 'RUN_ACCEPTED':
                c.execute("UPDATE commands SET state='accepted',event=? WHERE id=? AND state IN ('sent','unknown')", (name, event['command_id']))
                state, active, started = 'running', event['run_id'], now
            else:
                state, active, started = 'idle', None, None
                if name in ('FINISHED', 'STOPPED', 'SERIAL_LOST', 'HOST_TIMEOUT', 'INVALID_INPUT'):
                    if event['run_id']:
                        c.execute("UPDATE commands SET state=?,event=?,finished_at=? WHERE id=? AND action='RUN' AND state IN ('sent','accepted','unknown')",
                                  ('completed' if name == 'FINISHED' else 'stopped', name, now, event['run_id']))
                    if event['command_id']:
                        c.execute("UPDATE commands SET state='completed',event=?,finished_at=? WHERE id=? AND action='STOP'", (name, now, event['command_id']))
                elif name not in ('STATUS', 'BOOT_OFF') and event['command_id']:
                    c.execute("UPDATE commands SET state='rejected',event=?,error=?,finished_at=? WHERE id=? AND state IN ('sent','unknown')", (name, name, now, event['command_id']))
                if name in ('STATUS', 'BOOT_OFF'):
                    c.execute("UPDATE commands SET state='unknown',finished_at=?,error='设备报告已关闭，但缺少该次执行回报' WHERE state='accepted'", (now,))
            c.execute('UPDATE link SET tick=?,last_event=?,payload=?,state=?,active_id=?,started_at=?,cooldown_until=? WHERE id=1',
                      (now, now, json.dumps(event), state, active, started, now + event['cooldown_ms'] / 1000))
            return True

    def next_command(self, collector):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            link = c.execute('SELECT * FROM link WHERE id=1').fetchone()
            if link['collector'] != collector or json.loads(link['payload']).get('protocol') != PROTOCOL:
                return None
            now = self.clock()
            payload = json.loads(link['payload'])
            if link['state'] == 'running' and now - link['started_at'] > payload.get('duration_ms', 0) / 1000 + 2:
                c.execute("UPDATE link SET state='unknown' WHERE id=1")
                c.execute("UPDATE commands SET state='unknown',finished_at=?,error='缺少关闭回报，已请求停止' WHERE id=? AND state='accepted'", (now, link['active_id']))
                c.execute("INSERT INTO commands(id,action,duration_ms,state,created_at) VALUES(?,'STOP',0,'queued',?)", (uuid.uuid4().hex, now))
            timed_out = c.execute("SELECT id,action FROM commands WHERE state='sent' AND sent_at<?", (now - 3,)).fetchall()
            for row in timed_out:
                c.execute("UPDATE commands SET state='unknown',finished_at=?,error='等待确认超时，不重发开泵指令' WHERE id=?", (now, row['id']))
                if row['action'] == 'RUN':
                    c.execute("INSERT INTO commands(id,action,duration_ms,state,created_at) VALUES(?,'STOP',0,'queued',?)", (uuid.uuid4().hex, now))
            c.execute("UPDATE commands SET state='cancelled',finished_at=?,error='指令已过期，未发送' WHERE action='RUN' AND state='queued' AND created_at<?", (now, now - 3))
            command = c.execute("SELECT * FROM commands WHERE state='queued' ORDER BY CASE action WHEN 'STOP' THEN 0 ELSE 1 END,created_at LIMIT 1").fetchone()
            if not command:
                return None
            if command['action'] == 'RUN':
                payload = json.loads(link['payload'])
                if str(payload.get('boot_id', '')) != command['boot_id'] or link['state'] != 'idle' or now - link['last_event'] >= 5:
                    c.execute("UPDATE commands SET state='cancelled',finished_at=?,error='设备状态已变化，未发送' WHERE id=?", (now, command['id']))
                    return None
            c.execute("UPDATE commands SET state='sent',sent_at=? WHERE id=?", (now, command['id']))
            return dict(command)


class PumpBridge:
    """Serial I/O is owned by usb_collect, not by HTTP request threads."""
    def __init__(self, store, send, clock=time.monotonic):
        self.store, self.send, self.clock = store, send, clock
        self.collector, self.known = uuid.uuid4().hex, False
        self.last_ping = self.last_touch = -1e9
        self.store.claim_link(self.collector)

    def observe(self, event):
        if self.store.observe(self.collector, event):
            self.known = True

    def tick(self):
        now = self.clock()
        if now - self.last_touch >= 0.5:
            self.store.touch(self.collector)
            self.last_touch = now
        if not self.known:
            return
        if now - self.last_ping >= 0.4:
            self.send('PING')
            self.last_ping = now
        command = self.store.next_command(self.collector)
        if command:
            text = 'STOP ' + command['id'] if command['action'] == 'STOP' else 'RUN ' + command['id'] + ' ' + str(command['duration_ms'])
            self.send(text)

    def close(self):
        try:
            if self.known:
                self.send('STOP ' + uuid.uuid4().hex)
        finally:
            self.store.disconnect(self.collector)
