# Production Pulse

The main website reads the production Worker's public /pulse.json endpoint. The VPS sampler runs every five minutes as the production service account and checks Discord readiness against the current service PID. It publishes only connectivity, latency, aggregate uptime and optional public notices.

The Worker uses the existing Pulse KV binding to avoid another resource. The production snapshot has a separate key and publisher secret, so the beta monitor keeps its own history. The public site only reads the production feed. Missing or uncertain checks do not count as uptime or downtime.

The systemd unit runs sample.py from /opt/actualic-pulse-production with a separate state directory. Provision a matching PRODUCTION_TOKEN Worker secret and systemd publish-token credential through secure input, outside the source tree. The service does not start or stop either bot. The timer can be disabled independently.

After changing either side, check a fresh production snapshot and confirm the status page renders it in a browser. The previous Pages deployment can be restored independently if a site release causes problems. Historical graphs start with the first real sample and leave earlier gaps blank.
