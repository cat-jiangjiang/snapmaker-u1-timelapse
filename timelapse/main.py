"""入口：启动网页 UI 与后台控制。"""
import logging
import os

from .config import Config
from .controller import Controller
from .web import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def main():
    data_dir = os.environ.get("DATA_DIR", "/opt/snapmaker-timelapse/data")
    port = int(os.environ.get("PORT", "80"))

    config = Config(os.path.join(data_dir, "config.json"))
    controller = Controller(config, data_dir)

    # 若之前保存过打印机 IP，则自动重连
    saved_ip = config.get("printer_ip", "")
    if saved_ip:
        controller.set_printer(saved_ip)

    app = create_app(controller)
    logging.getLogger("timelapse.main").info(
        "listening on 0.0.0.0:%d, data dir %s", port, data_dir)
    app.run(host="0.0.0.0", port=port, threaded=True)


if __name__ == "__main__":
    main()
