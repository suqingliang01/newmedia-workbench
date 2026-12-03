@echo off
chcp 65001 >nul
echo 正在检查依赖...
python -m pip install -r requirements.txt -q
if not exist config.json copy config.example.json config.json >nul
echo 启动服务，浏览器打开 http://127.0.0.1:8765
start "" http://127.0.0.1:8765
python server.py
