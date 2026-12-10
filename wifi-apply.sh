#!/bin/bash
# 开机时读取 boot 分区的 wifi.txt 并自动连接 WiFi。
# wifi.txt 格式：第1行=WiFi名称，第2行=密码，第3行=国家代码（可选，默认 CN）。
# 连接成功后自动删除 wifi.txt。
FW=/boot/firmware
if [ -f "$FW/wifi.txt" ]; then
    SSID=$(sed -n '1p' "$FW/wifi.txt" | tr -d '\r\n')
    PASS=$(sed -n '2p' "$FW/wifi.txt" | tr -d '\r\n')
    COUNTRY=$(sed -n '3p' "$FW/wifi.txt" | tr -d '\r\n')
    [ -n "$COUNTRY" ] || COUNTRY=CN
    if [ -n "$SSID" ]; then
        raspi-config nonint do_wifi_country "$COUNTRY" 2>/dev/null || true
        rfkill unblock wifi 2>/dev/null || true
        nmcli radio wifi on 2>/dev/null || true
        for i in $(seq 1 20); do
            if nmcli device wifi connect "$SSID" password "$PASS"; then break; fi
            sleep 3
        done
        rm -f "$FW/wifi.txt"
    fi
fi
