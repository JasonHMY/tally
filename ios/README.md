# The iPhone and iPad app, and the widgets

The app shows the numbers of a hub, or of Tally on another machine, with the system's own controls. It asks once for the address. Nothing is counted on the phone. It needs iOS 18.

Two widgets, for the home screen and the lock screen, and the same two for the Mac's desktop:

- **Limits**: what is left of every plan, of a certain one, or of the one that runs out first.
- **Usage**: cost or tokens, today or over a time.

Each has five styles, chosen in "Edit Widget". The colours are the companies' own, or what was picked in the app under "What is shown". On an iPhone the widgets ask the page's `/api/glance` themselves, about every 20 minutes; on a Mac the app leaves them the numbers.

```sh
cd ios && xcodegen && open Tally.xcodeproj
```

`app/` holds the views, for this app and the one for the Mac. `shared/` holds what the widgets need too: the last numbers, how they are written, and the words. What the page in the browser says as well comes from `web/js/lang`, by `node contrib/words.mjs`. `tests/test_web.py` checks that they say the same as the page. `TALLY_ADDRESS=https://…` as a build setting saves typing it on the phone. `TALLY_REPORT` is where [usage data](../docs/privacy.md#usage-data) goes. Only whoever packages the app for others sets it; while it is empty, as in this repository, nothing is sent. To sign it as your own, pass `DEVELOPMENT_TEAM=…` to xcodebuild and change the bundle identifiers in `project.yml`.
