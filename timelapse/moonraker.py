"""最小化的 Moonraker 客户端（WebSocket 订阅 + REST 下发指令）。

U1 通过 80 端口（nginx 代理）暴露标准 Moonraker 接口，局域网内默认免 key。
"""
import json
import logging
import threading
import urllib.parse
import urllib.request

import websocket

log = logging.getLogger("timelapse.moonraker")


class MoonrakerClient:
    def __init__(self, host, on_gcode_response=None, on_status=None,
                 on_connected=None, on_disconnected=None):
        self.host = host
        self.on_gcode_response = on_gcode_response
        self.on_status = on_status
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected

        self._ws = None
        self._stop = threading.Event()
        self._thread = None
        self._req_id = 0
        self._connected = False

    @property
    def connected(self):
        return self._connected

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="moonraker-ws", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            if self._ws is not None:
                self._ws.close()
        except Exception:
            pass

    # ---- WebSocket 主循环（自动重连） ----

    def _run(self):
        while not self._stop.is_set():
            try:
                self._ws = websocket.create_connection(
                    f"ws://{self.host}/websocket", timeout=15)
                self._ws.settimeout(1.0)
                self._connected = True
                self._subscribe()
                if self.on_connected:
                    self.on_connected()
                self._recv_loop()
            except Exception as e:
                log.debug("websocket error: %s", e)
            finally:
                was = self._connected
                self._connected = False
                try:
                    if self._ws is not None:
                        self._ws.close()
                except Exception:
                    pass
                self._ws = None
                if was and self.on_disconnected:
                    self.on_disconnected()
            self._stop.wait(3)

    def _recv_loop(self):
        while not self._stop.is_set():
            try:
                msg = self._ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:
                break
            if msg:
                self._handle(msg)

    def _handle(self, raw):
        try:
            data = json.loads(raw)
        except Exception:
            return
        method = data.get("method")
        params = data.get("params")
        if method == "notify_gcode_response" and self.on_gcode_response and isinstance(params, list):
            self.on_gcode_response(params[0] if params else "")
        elif method == "notify_status_update" and self.on_status and isinstance(params, list) and params:
            self.on_status(params[0] if isinstance(params[0], dict) else {})

    def _subscribe(self):
        self._send({
            "jsonrpc": "2.0",
            "method": "printer.gcode.subscribe",
            "params": {"response": True},
            "id": self._next_id(),
        })
        self._send({
            "jsonrpc": "2.0",
            "method": "printer.objects.subscribe",
            "params": {"objects": {"print_stats": None}},
            "id": self._next_id(),
        })

    def _next_id(self):
        self._req_id += 1
        return self._req_id

    def _send(self, obj):
        self._ws.send(json.dumps(obj))

    # ---- REST ----

    def send_script(self, script):
        return self._post(f"/printer/gcode/script?script={urllib.parse.quote(script)}")

    def resume(self):
        return self.send_script("RESUME_BASE VELOCITY=200")

    def query_print_stats(self):
        return self._get("/printer/objects/query?print_stats")

    def _post(self, path):
        req = urllib.request.Request(f"http://{self.host}{path}", method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode()

    def _get(self, path):
        with urllib.request.urlopen(f"http://{self.host}{path}", timeout=15) as resp:
            return json.loads(resp.read().decode())
