# The Mac app

A menu bar item with today's figure, a panel under it, and a window. The panel grows out of the item and takes the five strokes with it (`Panel.swift`, after an idea of [Portal](https://github.com/Aeastr/Portal)). Both show the page of this repository in the system's web view; the app adds nothing to what is counted.

It takes its numbers from one of three places (Settings):

- **This Mac**: the app starts `server.py` with a Python of its own on a port of `127.0.0.1`, and stops it when it quits. The database is in `~/Library/Application Support/Tally`, errors go to `~/Library/Logs/Tally.log`.
- **Another Tally page**: the address of a hub or of Tally on another machine. Nothing is read on this Mac.
- **Example Data**: made-up numbers, to look around.

Build it with Xcode and [uv](https://docs.astral.sh/uv/) installed:

```sh
sh mac/build.sh                                      # for this Mac
sh mac/build.sh "Developer ID Application: …" PROFILE  # signed and notarized, for others
```

The result is `mac/build/Tally.app` and a zip of it, for the kind of processor it was built on.

`mac/store.sh` puts that same app into Apple's sandbox, as the App Store wants it. There it may read nothing by itself, so it asks once for your home folder (`Folder.swift`), only to read, and its Python gets the same rights from it (`store/python.entitlements`).

```sh
sh mac/store.sh "Apple Distribution: …" "3rd Party Mac Developer Installer: …" PROFILE.provisionprofile   # mac/build/Tally.pkg
```

`contrib/icon/Tally.icon` is the icon; `node contrib/icon/render.mjs` draws its layers and the page's icons again from `icon.svg`.
