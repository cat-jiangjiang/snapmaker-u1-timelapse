"""配置存储（JSON 文件）。"""
import json
import threading
from pathlib import Path

# 四个停靠角，坐标按 Snapmaker U1 行程范围映射（X 0-271，Y 0-335）。
# 约定：以上往下看的俯视视角为准，"上"=后（远离正面相机），"下"=前。
PARK_CORNERS = {
    "back_left":   {"label": "左上（后左）", "x": 8,   "y": 328},
    "back_right":  {"label": "右上（后右）", "x": 263, "y": 328},
    "front_left":  {"label": "左下（前左）", "x": 8,   "y": 8},
    "front_right": {"label": "右下（前右）", "x": 263, "y": 8},
}

DEFAULTS = {
    "printer_ip": "",            # 打印机 IP
    "camera_model": "auto",      # "auto" 或检测到的型号名
    "park_corner": "back_left",  # 停靠角
    "save_to_pi": False,         # 是否把每帧下载到树莓派
    "preview_enabled": False,    # 是否合成低画质预览（开启会自动开 save_to_pi）
    "camera_settings": {},       # 可选 gphoto2 覆盖项，例如 {"iso": "100"}
}


class Config:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data = dict(DEFAULTS)
        self._load()

    def _load(self):
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data.update(loaded)
        except Exception:
            pass

    def save(self):
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(
                    json.dumps(self._data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def get(self, key, default=None):
        with self._lock:
            return self._data.get(key, default)

    def update(self, values):
        with self._lock:
            for key, value in (values or {}).items():
                if key in DEFAULTS:
                    self._data[key] = value
            # 预览依赖画面在 Pi 上，所以开启预览必须开启保存
            if self._data.get("preview_enabled"):
                self._data["save_to_pi"] = True
        self.save()

    def as_dict(self):
        with self._lock:
            return dict(self._data)
