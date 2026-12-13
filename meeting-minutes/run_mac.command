#!/bin/bash
# Double-click to start Meeting Minutes Maker on a Mac (or run ./run_mac.command on Linux).
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
    echo "First run: setting up, this takes a minute..."
    python3 -m venv .venv
    .venv/bin/python -m pip install --quiet --upgrade pip
    .venv/bin/python -m pip install --quiet -r requirements.txt
fi
.venv/bin/python minutes_app.py
