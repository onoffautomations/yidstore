# Changelog

## 1.3.3

- Updates an app put in /addons by hand under any folder name, as long as it is the only copy of that app. Stops only when several folders hold the same app.

## 1.3.2

- Updates an app that was put in /addons by hand under its repository name (for example /addons/pifleet-addon), instead of stopping with "YidStore did not install". Folders named after another app are still never touched.

## 1.3.1

- Never replaces or removes an app folder in /addons that YidStore did not install. If another folder already holds the same app, the install stops and says which folder to remove.
- Marks the folders it installs so later updates find them.

## 1.3.0

- Updates an app in the folder it is already installed in (also when it was installed by hand), and removes a duplicate copy of the same app. Fixes "No update available" when updating.

## 1.2.0

- App updates show up in Home Assistant (add-on page and Settings → Updates): new versions are put in place so Home Assistant can update them itself.

## 1.1.0

- Now ships inside the YidStore integration. YidStore installs and updates it for you.

## 1.0.2

- Show the real reason when an app download fails.
- Report the app's own slug so YidStore can confirm it appeared.

## 1.0.1

- Fix the build on newer Home Assistant versions (no base image was passed to the build).

## 1.0.0

- First release: installs and removes YidStore apps in the local add-ons folder.
- Uses the YidStore integration's settings. Nothing to configure in the add-on.
