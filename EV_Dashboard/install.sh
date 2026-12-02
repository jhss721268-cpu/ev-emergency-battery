#!/bin/bash
set -e
cd "$(dirname "$0")"
echo 'Installing Raspberry Pi OS dependencies (internet required)'
sudo apt-get update
sudo apt-get install -y python3 python3-smbus python3-gpiozero i2c-tools
sudo raspi-config nonint do_i2c 0
chmod +x start.sh
echo 'Installation complete. Restart Raspberry Pi before running start.sh.'
