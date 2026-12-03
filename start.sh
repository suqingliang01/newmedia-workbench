#!/usr/bin/env bash
set -e
python3 -m pip install -r requirements.txt -q
[ -f config.json ] || cp config.example.json config.json
echo "open http://127.0.0.1:8765"
python3 server.py
