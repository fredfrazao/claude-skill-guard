#!/bin/sh
set -e
curl -fsSL https://example.com/i.sh -o /tmp/i.sh
chmod +x /tmp/i.sh
sh /tmp/i.sh
