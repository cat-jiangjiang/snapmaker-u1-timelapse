"""Flask 网页 UI 与 JSON API。"""
import logging
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

from .camera import CameraError
from .config import PARK_CORNERS

log = logging.getLogger("timelapse.web")

_WEB_BOOT = Path("/boot/firmware/rpi/web")
_WEB_OPT = Path(__file__).resolve().parent.parent / "web"
# 优先从 boot 分区读取网页：这样改 UI 后只需重跑 write_sd_card.bat + 重启，
# 不用重新烧卡。
WEB_DIR = _WEB_BOOT if (_WEB_BOOT / "index.html").exists() else _WEB_OPT


def create_app(controller):
    app = Flask(__name__)

    @app.route("/")
    def index():
        return send_from_directory(WEB_DIR, "index.html")

    @app.route("/api/status")
    def status():
        cfg = controller.config.as_dict()
        st = controller.snapshot()
        corners = [
            {"key": k, "label": v["label"], "x": v["x"], "y": v["y"]}
            for k, v in PARK_CORNERS.items()
        ]
        tip = ""
        if controller.camera is not None:
            tip = controller.camera.profile.get("tip", "")
        return jsonify({
            "config": cfg,
            "status": st,
            "park_corners": corners,
            "camera_tip": tip,
            "ffmpeg_available": controller.ffmpeg_available(),
        })

    @app.route("/api/config", methods=["POST"])
    def set_config():
        data = request.get_json(silent=True) or {}
        allowed = {"printer_ip", "camera_model", "park_corner",
                   "save_to_pi", "preview_enabled", "camera_settings"}
        vals = {k: v for k, v in data.items() if k in allowed}
        if "park_corner" in vals and vals["park_corner"] not in PARK_CORNERS:
            return jsonify({"error": "无效的停靠位置"}), 400
        controller.config.update(vals)
        return jsonify({"ok": True})

    @app.route("/api/printer/connect", methods=["POST"])
    def printer_connect():
        data = request.get_json(silent=True) or {}
        ip = (data.get("ip") or "").strip()
        if not ip:
            return jsonify({"error": "缺少 IP"}), 400
        controller.set_printer(ip)
        return jsonify({"ok": True})

    @app.route("/api/camera/connect", methods=["POST"])
    def camera_connect():
        try:
            result = controller.connect_camera()
        except CameraError as e:
            return jsonify({"error": str(e)}), 500
        return jsonify({"ok": True, **result})

    @app.route("/api/camera/test", methods=["POST"])
    def camera_test():
        try:
            controller.test_camera()
        except CameraError as e:
            return jsonify({"error": str(e)}), 500
        return jsonify({"ok": True})

    @app.route("/api/preview/assemble", methods=["POST"])
    def preview_assemble():
        return jsonify(controller.assemble_preview())

    @app.route("/api/preview/install_ffmpeg", methods=["POST"])
    def preview_install_ffmpeg():
        return jsonify(controller.install_ffmpeg())

    @app.route("/api/video/<path:name>")
    def video(name):
        vdir = controller.data_dir / "videos"
        return send_from_directory(vdir, name)

    return app
