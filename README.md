# Cinemax ticket watcher

Checks Century Cinemax Garden City every 5 minutes and sends a phone alert (via ntfy)
the moment Avengers: Doomsday or Dune: Part Three tickets for 18 Dec 2026 go on sale.

- Script: `watch_tickets.py` (no dependencies)
- Schedule: `.github/workflows/watch.yml`
- Needs one repository secret: `NTFY_TOPIC`
