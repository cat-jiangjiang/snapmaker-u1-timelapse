"""核心状态机：标记 -> 停靠 -> 拍照 -> 放行，含安全看门狗。

链路（切片侧已在换层 gcode 加入 M118 TIMELAPSE_FRAME + PAUSE_BASE）：
  1. 收到 echo: TIMELAPSE_FRAME
  2. 等打印进入 paused（确认 PAUSE_BASE 已冻结）
  3. 下发 G1 把喷头开到选定停靠角，等 echo: PARKED
  4. 用 gphoto2 拍一张
  5. 发 RESUME_BASE 放行（无论拍照成功与否都会放行）
"""
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .camera import Camera, CameraError
from .config import PARK_CORNERS
from .moonraker import MoonrakerClient

log = logging.getLogger("timelapse.controller")

MARKER_TRIGGER = "TIMELAPSE_FRAME"
MARKER_PARKED = "PARKED"
PARK_TIMEOUT = 15.0   # 等 PARKED 回显的超时
PAUSE_TIMEOUT = 8.0   # 收到标记后等 paused 的超时


class Controller:
    def __init__(self, config, data_dir):
        self.config = config
        self.data_dir = Path(data_dir)

        self.lock = threading.RLock()
        self.status = {
            "printer_connected": False,
            "camera_connected": False,
            "camera_model": None,
            "print_state": "standby",
            "current_layer": 0,
            "total_layer": 0,
            "gcode_name": "",
            "armed": False,
            "photos_taken": 0,
            "last_error": "",
            "last_shot": "",
            "preview_video": None,
            "job": None,
        }

        self.client = None
        self.camera = None

        self._waiting_pause = False
        self._waiting_pause_ts = 0.0
        self._parked = threading.Event()
        self._shoot_lock = threading.Lock()

        self._job_dir = None
        self._preview_dir = None
        self._seq = 0

    # ---- 对外接口（web.py 调用） ----

    def snapshot(self):
        with self.lock:
            return dict(self.status)

    def set_printer(self, ip):
        ip = (ip or "").strip()
        with self.lock:
            if self.client is not None:
                try:
                    self.client.stop()
                except Exception:
                    pass
            self.client = None
            self.status["printer_connected"] = False
            if not ip:
                return
            self.config.update({"printer_ip": ip})
            self.client = MoonrakerClient(
                ip,
                on_gcode_response=self._on_gcode_response,
                on_status=self._on_status,
                on_connected=self._on_connected,
                on_disconnected=self._on_disconnected,
            )
            self.client.start()

    def connect_camera(self):
        model, port = Camera.detect()
        self.camera = Camera(model)
        with self.lock:
            self.status["camera_model"] = model
            self.status["camera_connected"] = True
        self.config.update({"camera_model": model})
        log.info("camera detected: %s (%s)", model, port)
        return {"model": model, "port": port}

    def test_camera(self):
        if self.camera is None:
            raise CameraError("相机尚未连接")
        self.camera.test_shot()
        return {"ok": True}

    def assemble_preview(self):
        with self.lock:
            job = self.status.get("job")
            enabled = self.config.get("preview_enabled")
        if not enabled:
            return {"error": "未开启预览功能"}
        if not job:
            return {"error": "还没有打印任务"}
        threading.Thread(target=self._assemble, args=(job,), daemon=True).start()
        return {"ok": True}

    def ffmpeg_available(self):
        return shutil.which("ffmpeg") is not None

    def install_ffmpeg(self):
        if shutil.which("ffmpeg") is not None:
            return {"ok": True, "installed": True}
        threading.Thread(target=self._do_install_ffmpeg, daemon=True, name="install-ffmpeg").start()
        return {"ok": True, "installing": True}

    def _do_install_ffmpeg(self):
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        try:
            subprocess.run(["apt-get", "update"], capture_output=True, timeout=300, check=False, env=env)
            subprocess.run(
                ["apt-get", "install", "--no-install-recommends", "-y", "ffmpeg"],
                capture_output=True, timeout=1200, check=True, env=env,
            )
            log.info("ffmpeg installed")
        except Exception as e:
            self._set_error(f"ffmpeg 安装失败: {e}")
            log.error("ffmpeg install failed: %s", e)

    # ---- Moonraker 回调（WS 线程内） ----

    def _on_connected(self):
        with self.lock:
            self.status["printer_connected"] = True
        log.info("moonraker connected")
        try:
            data = self.client.query_print_stats()
            ps = (data or {}).get("result", {}).get("status", {}).get("print_stats", {})
            if ps:
                self._apply_print_stats(ps)
        except Exception as e:
            log.warning("initial print_stats query failed: %s", e)

    def _on_disconnected(self):
        with self.lock:
            self.status["printer_connected"] = False
            self._waiting_pause = False
        log.info("moonraker disconnected")

    def _on_gcode_response(self, text):
        t = text or ""
        if MARKER_TRIGGER in t:
            self._on_timelapse_marker()
        elif MARKER_PARKED in t:
            self._parked.set()

    def _on_status(self, status):
        if not isinstance(status, dict):
            return
        ps = status.get("print_stats")
        if ps:
            self._apply_print_stats(ps)

    # ---- 内部 ----

    def _apply_print_stats(self, ps):
        state = ps.get("state")
        info = ps.get("info") or {}
        with self.lock:
            prev = self.status["print_state"]
            if state is not None:
                self.status["print_state"] = state
            if info.get("current_layer") is not None:
                self.status["current_layer"] = info["current_layer"]
            if info.get("total_layer") is not None:
                self.status["total_layer"] = info["total_layer"]
            fn = info.get("filename") or info.get("file_name")
            if fn:
                self.status["gcode_name"] = fn
            changed = state is not None and state != prev
        if changed:
            self._on_state_change(prev, state)

    def _on_state_change(self, old, new):
        log.info("print state: %s -> %s", old, new)
        # 只有"从空闲进入打印"才算新任务；paused->printing 是延时后的放行，不能新建任务
        if new == "printing" and old != "paused":
            self._new_job()
        elif new in ("complete", "error", "cancelled", "standby") and old in ("printing", "paused"):
            self._finalize_job()
        elif new == "paused":
            self._on_paused()

    def _on_timelapse_marker(self):
        with self.lock:
            if self.status["print_state"] != "printing":
                return
            self._waiting_pause = True
            self._waiting_pause_ts = time.time()
        threading.Timer(PAUSE_TIMEOUT, self._clear_stale_wait).start()

    def _clear_stale_wait(self):
        with self.lock:
            if self._waiting_pause and (time.time() - self._waiting_pause_ts) > PAUSE_TIMEOUT:
                self._waiting_pause = False
                self.status["last_error"] = "收到拍照信号但未进入暂停，已放弃本帧"
                log.warning("trigger marker without pause; frame skipped")

    def _on_paused(self):
        with self.lock:
            if not self._waiting_pause:
                self.status["last_error"] = "检测到非延时的暂停（用户/断料），已忽略，不会自动放行"
                log.warning("paused without pending timelapse trigger; ignoring")
                return
            self._waiting_pause = False
        threading.Thread(target=self._shoot_sequence, daemon=True, name="shoot").start()

    def _shoot_sequence(self):
        if not self._shoot_lock.acquire(blocking=False):
            return
        try:
            self._do_shoot()
        finally:
            self._shoot_lock.release()

    def _do_shoot(self):
        corner = self.config.get("park_corner", "back_left")
        pos = PARK_CORNERS.get(corner, PARK_CORNERS["back_left"])
        save = self.config.get("save_to_pi", False)

        # 1) 停靠喷头
        self._parked.clear()
        script = f"G90\nG1 X{pos['x']} Y{pos['y']} F6000\nM400\nM118 {MARKER_PARKED}"
        try:
            self.client.send_script(script)
        except Exception as e:
            self._set_error(f"下发停靠指令失败: {e}")
            self._safe_resume()
            return
        if not self._parked.wait(timeout=PARK_TIMEOUT):
            self._set_error("停靠确认超时，已跳过本帧并放行")
            self._safe_resume()
            return

        # 2) 拍照
        if self.camera is None:
            self._set_error("相机未连接，已放行")
            self._safe_resume()
            return

        with self.lock:
            self._seq += 1
            seq = self._seq
            job_dir = self._job_dir
            preview_dir = self._preview_dir

        dest = None
        if save:
            base = job_dir if job_dir is not None else (self.data_dir / "captures" / "_orphan")
            dest = base / f"{seq:05d}.jpg"
            dest.parent.mkdir(parents=True, exist_ok=True)

        try:
            self.camera.configure(self.config.get("camera_settings", {}))
            shot = self.camera.capture(download=save, dest_path=dest)
            with self.lock:
                self.status["photos_taken"] += 1
                self.status["last_shot"] = str(shot or dest or "")
                self.status["last_error"] = ""
        except Exception as e:
            self._set_error(f"拍照失败（已放行）: {e}")
        else:
            if save and dest is not None and dest.exists() and preview_dir is not None:
                self._make_preview_frame(dest, seq, preview_dir)
        finally:
            self._safe_resume()

    def _safe_resume(self):
        if self.client is None:
            with self.lock:
                self._waiting_pause = False
            self._set_error("打印机未连接，无法放行")
            return
        last_err = None
        for _ in range(3):
            try:
                self.client.resume()
                last_err = None
                break
            except Exception as e:
                last_err = e
                time.sleep(1)
        with self.lock:
            self._waiting_pause = False
        if last_err is not None:
            self._set_error(f"放行失败（已重试3次）: {last_err}")
            log.error("resume failed: %s", last_err)

    def _make_preview_frame(self, full_path, seq, preview_dir):
        if not self.config.get("preview_enabled"):
            return
        try:
            from PIL import Image
            img = Image.open(full_path)
            img.thumbnail((1280, 1280))
            out = Path(preview_dir) / f"{seq:05d}.jpg"
            out.parent.mkdir(parents=True, exist_ok=True)
            img.convert("RGB").save(out, "JPEG", quality=80)
        except Exception as e:
            log.warning("preview frame failed: %s", e)

    def _new_job(self):
        with self.lock:
            name = self.status.get("gcode_name") or "print"
            safe = re.sub(r"[^\w\-]+", "_", name)[:60] or "print"
            ts = time.strftime("%Y%m%d_%H%M%S")
            job = f"{ts}_{safe}"
            self.status["job"] = job
            self.status["photos_taken"] = 0
            self.status["armed"] = True
            self.status["last_error"] = ""
            self.status["preview_video"] = None
            self._seq = 0
            self._job_dir = self.data_dir / "captures" / job
            self._preview_dir = self.data_dir / "preview" / job
            jd = self._job_dir
            pd = self._preview_dir
        jd.mkdir(parents=True, exist_ok=True)
        pd.mkdir(parents=True, exist_ok=True)
        log.info("new job: %s", job)

    def _finalize_job(self):
        with self.lock:
            self.status["armed"] = False
            job = self.status.get("job")
            enabled = self.config.get("preview_enabled")
        if enabled and job:
            threading.Thread(target=self._assemble, args=(job,), daemon=True).start()
        log.info("job finalized: %s", job)

    def _assemble(self, job):
        if shutil.which("ffmpeg") is None:
            self._set_error("预览功能需要 ffmpeg，尚未安装（可在网页里点安装）")
            return
        preview_dir = self.data_dir / "preview" / job
        out = self.data_dir / "videos" / f"{job}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        frames = sorted(preview_dir.glob("*.jpg")) if preview_dir.exists() else []
        if not frames:
            log.warning("no preview frames to assemble for %s", job)
            return
        cmd = [
            "ffmpeg", "-y", "-framerate", "20",
            "-pattern_type", "glob", "-i", str(preview_dir / "*.jpg"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
            "-movflags", "+faststart", str(out),
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=900)
        except Exception as e:
            self._set_error(f"预览合成失败: {e}")
            log.error("ffmpeg failed: %s", e)
            return
        if out.exists():
            with self.lock:
                self.status["preview_video"] = f"/api/video/{out.name}"
            log.info("preview assembled: %s", out)

    def _set_error(self, msg):
        with self.lock:
            self.status["last_error"] = msg
        log.warning(msg)
