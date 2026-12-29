# The Mac app

A menu bar item with today's figure or what is left of a limit, a panel under it, and a window. The panel grows out of the item and takes the five strokes with it (`Panel.swift`, after an idea of [Portal](https://github.com/Aeastr/Portal)). Everything in them is SwiftUI with the system's own controls, from `app/`, the same views as on the iPhone; only the frame of the panel is drawn here. They ask Tally's server for its numbers as the page in the browser does, and add nothing to what is counted. It needs macOS 15.

It takes its numbers from one of three places (Settings):

- **This Mac**: the app starts `server.py` with a Python of its own on a port of `127.0.0.1`, and stops it when it quits. The database is in `~/Library/Application Support/Tally`, errors go to `~/Library/Logs/Tally.log`.
- **Another Tally page**: the address of a hub or of Tally on another machine. Nothing is read on this Mac.
- **Example Data**: made-up numbers, to look around.

Whoever has never had the app is shown around first (`app/Guide.swift`; its steps are in `app/Walk.swift`): the dots that are the icon become what is counted, then the days, and fly into the menu bar (`Flight.swift`). The numbers in it are the real ones: the server says how far it is with the logs (`api/progress`, only for the app that started it), and an end on the way is no end, for the reading goes on where it was. Nothing is read before “Start Counting” is pressed. It can be seen again from Settings.

Build it with Xcode and [uv](https://docs.astral.sh/uv/) installed:

```sh
sh mac/build.sh                                      # for this Mac
sh mac/build.sh "Developer ID Application: …" PROFILE  # signed and notarized, for others
```

A signed one brings the widgets along (`widgets/`, built by [xcodegen](https://github.com/yonaskolb/XcodeGen) and Xcode from `ios/project.yml`). They ask nobody: the app leaves them the numbers in a folder that only the two of them share.

The result is `mac/build/Tally.app` and a zip of it, for the kind of processor it was built on.

A build of your own sends no [usage data](../docs/privacy.md#usage-data): there is no address to send it to. Whoever packages the app for others names one, as `TALLY_REPORT=https://…/report sh mac/build.sh …` (see [reports/](../reports/README.md)).

`mac/store.sh` puts that same app into Apple's sandbox, as the App Store wants it. There it may read nothing by itself, so it asks once for your home folder (`Folder.swift`), only to read, and its Python gets the same rights from it (`store/python.entitlements`).

```sh
sh mac/store.sh "Apple Distribution: …" "3rd Party Mac Developer Installer: …" PROFILE.provisionprofile   # mac/build/Tally.pkg
```

`contrib/icon/Tally.icon` is the icon; `node contrib/icon/render.mjs` draws its layers and the page's icons again from `icon.svg`.
