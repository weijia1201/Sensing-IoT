"""One USB owner for sensor frames, pump events, and bounded pump commands."""
import json
import logging
import queue
import sqlite3
import subprocess
import threading
import time

from server import save_reading, PUMP
from pump_control import PumpBridge


def collect(command, port, report):
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW) as monitor:
        frames = queue.SimpleQueue()

        def read_frames():
            try:
                for line in monitor.stdout:
                    for prefix, kind in ((b'USB_JSON: ', 'sensor'), (b'PUMP_JSON: ', 'pump')):
                        if line.startswith(prefix):
                            frames.put((kind, line[len(prefix):]))
                            break
                    else:
                        if b'error' in line.lower():
                            logging.warning('Serial monitor: %s', line.decode(errors='replace').strip())
            finally:
                frames.put(None)

        def send(text):
            if monitor.poll() is not None:
                raise OSError('串口监视器已退出')
            monitor.stdin.write((text + '\n').encode('ascii'))
            monitor.stdin.flush()

        reader = threading.Thread(target=read_frames, daemon=True)
        reader.start()
        bridge = PumpBridge(PUMP, send)
        ready, last_frame = False, time.monotonic()
        try:
            while True:
                bridge.tick()
                try:
                    frame = frames.get(timeout=0.05)
                except queue.Empty:
                    if time.monotonic() - last_frame > 40:
                        raise OSError('40 秒内未收到设备数据')
                    continue
                if frame is None:
                    raise OSError('串口连接已结束')
                last_frame = time.monotonic()
                kind, payload = frame
                try:
                    data = json.loads(payload)
                    if kind == 'pump':
                        bridge.observe(data)
                        continue
                    save_reading(data)
                except (ValueError, OverflowError, TypeError) as error:
                    logging.warning('Invalid USB frame: %s', error)
                    continue
                except sqlite3.Error as error:
                    logging.warning('USB database write failed: %s', error)
                    report(f'USB 已连接到 {port}，数据库写入失败，请查看日志。')
                    ready = False
                    continue
                if not ready:
                    report(f'USB 已连接到 {port}，正在采集并保存数据。水泵平台：http://localhost:5000/pump', True)
                    ready = True
        finally:
            try:
                bridge.close()
            except (OSError, sqlite3.Error):
                logging.exception('USB pump disconnect cleanup failed')
            if monitor.poll() is None:
                monitor.terminate()
            reader.join(timeout=2)
