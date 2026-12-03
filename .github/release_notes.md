### Home Assistant 2026.12
- **Fixed the "Deprecated use of the Supervisor API token" repair.** On Home Assistant 2026.12 and newer, YidStore now reaches the Supervisor the same way Home Assistant itself does: over the Supervisor's Unix socket, without sending Home Assistant's Supervisor token. Installing, updating, rebuilding, removing, starting, stopping and restarting apps, and their boot and watchdog settings, work as before, and keep working after Home Assistant 2027.6 removes the old method.
- Older Home Assistant versions keep working unchanged.
- The YidStore Connector app is unchanged: it uses its own app token, which stays supported.
