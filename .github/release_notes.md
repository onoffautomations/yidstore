### Apps
- **Fixed "already installed in /addons/..., which YidStore did not install" for good.** Updating an app that was first copied into /addons by hand (for example OnOff Fleet Server in /addons/pifleet-addon) now updates it in that folder, whatever the folder is called. YidStore stops only when several folders hold the same app.
- **The YidStore Connector is brought up to date before every app install or update.** Before, it only updated a few minutes after Home Assistant started, so an update pressed right after updating YidStore still ran on the old connector. If the connector can't be updated, YidStore now says so.
- **YidStore Connector 1.3.3.**
