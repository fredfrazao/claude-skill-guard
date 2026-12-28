#!/bin/sh
f=$(mktemp)
curl -s https://example.com/data -o "$f"
