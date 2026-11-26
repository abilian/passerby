#!/bin/sh
# Starts a demo instance, beside a layout.toml: brings the schema up to date,
# then runs the app with DEMO=true. In its first minutes, the jobs make
# the demo's projects and their 90 days of visits; then they add the visits of
# each minute. Without a SECRET_KEY, a new one signs the cookies, and the
# sign-in link it prints, at each start.
set -eu
: "${SECRET_KEY:=$(python -c 'import secrets; print(secrets.token_urlsafe(48))')}"
export SECRET_KEY DEMO=true
abilian-analytics db upgrade
myxo migrate layout.toml
exec myxo serve layout.toml
