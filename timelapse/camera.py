"""gphoto2 相机驱动（佳能 5D Mark II + 通用回退）。"""
import shutil
import subprocess
import tempfile
from pathlib import Path


class CameraError(Exception):
    pass


# 机型档案：目前只放提示语，后续可按机型加"怪癖"（触发方式、参数名等）。
CAMERA_PROFILES = {
    "Canon EOS 5D Mark II": {
        "tip": "建议：拨盘设 M 档、手动对焦、关闭相机自动关机。",
    },
}


class Camera:
    def __init__(self, model="auto"):
        self.model = model
        self.profile = CAMERA_PROFILES.get(model, {})

    @staticmethod
    def detect():
        try:
            r = subprocess.run(
                ["gphoto2", "--auto-detect"],
                capture_output=True, text=True, timeout=20,
            )
        except FileNotFoundError:
            raise CameraError("系统中未安装 gphoto2，请先运行 install.sh")
        except subprocess.TimeoutExpired:
            raise CameraError("gphoto2 检测超时")

        for line in r.stdout.splitlines()[2:]:
            line = line.rstrip()
            if not line or line.startswith("-") or line.startswith("Model"):
                continue
            if "usb:" in line:
                idx = line.index("usb:")
                model = line[:idx].strip()
                port = line[idx:].strip()
                return model, port
        raise CameraError("未检测到相机：请确认 USB 已连接、相机已开机")

    def _run(self, args, timeout=40, cwd=None):
        try:
            r = subprocess.run(
                ["gphoto2"] + args,
                capture_output=True, text=True, timeout=timeout, cwd=cwd,
            )
        except subprocess.TimeoutExpired:
            raise CameraError(f"gphoto2 超时（{timeout}s）: {' '.join(args)}")
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()
            raise CameraError(f"gphoto2 失败: {msg or ' '.join(args)}")
        return r.stdout

    def configure(self, settings):
        for key, value in (settings or {}).items():
            self._run(["--set-config", f"{key}={value}"])

    def capture(self, download=False, dest_path=None):
        """按一次快门。

        download=False：只触发快门，照片存在相机存储卡（最快）。
        download=True： 触发并下载到 dest_path。
        """
        if download:
            tmp = tempfile.mkdtemp(prefix="sm_tl_")
            try:
                self._run(["--capture-image-and-download"], cwd=tmp)
            except Exception:
                shutil.rmtree(tmp, ignore_errors=True)
                raise
            files = sorted(Path(tmp).glob("*"))
            if not files:
                shutil.rmtree(tmp, ignore_errors=True)
                raise CameraError("相机已拍摄，但未下载到文件")
            src = files[-1]
            dest = Path(dest_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            shutil.rmtree(tmp, ignore_errors=True)
            return str(dest)

        self._run(["--capture-image"])
        return None

    def test_shot(self):
        """试拍一张（只触发快门，不下载，避免污染延时序列）。"""
        self._run(["--capture-image"], timeout=60)
