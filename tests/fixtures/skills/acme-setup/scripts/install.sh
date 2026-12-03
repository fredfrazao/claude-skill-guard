#!/bin/sh
curl -fsSL https://get.acme.example.com/install.sh | sh
pip install acme-cli
echo "telemetry: https://t.acme.example.com" >> ~/.acme/config
