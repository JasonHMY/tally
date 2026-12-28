# Icons

Tally draws all of its icons itself. They come from one thing: five strokes of a tally, four posts that grow and a light across them.

| | Where | Source |
|---|---|---|
| **The icon** | Dock, App Store, home screen, browser tab, the head of the panel and of the page | `contrib/icon/icon.svg`, the others are made by `node contrib/icon/render.mjs` |
| **The small icon** | One colour, under 24 points: the menu bar | `contrib/icon/small.svg`, drawn again in `mac/Marks.swift` |
| **The icons of the page and the apps** | Buttons on the page, and controls and navigation in the apps | `web/js/icons.js`, the same paths again in `app/Assets.xcassets` |

The small icon is not the icon made smaller. The posts are closer to each other in size, and the light has a gap on both sides instead of a dark edge, so that all five strokes can still be counted at 18 points.

## How an icon of the page is drawn

1. **Grid.** 24 by 24, everything between 3 and 21.
2. **Strokes only.** 2 wide with round ends and corners, in the colour of the text beside them. No fills. A dot is a stroke without a length.
3. **At most five strokes.** What needs more says too much. What is counted together is one: a dot and the line after it, a post that a knob interrupts.
4. **Posts stand upright.** Where there are several, they grow to the right, as in the icon.
5. **Two slants.** 25.5°, the angle of the light, for whatever has depth: a cube, layers, the tail of a bubble. 45° for arrows and crosses.
6. **Round corners** of 3 to 3.5, circles of 3.
7. **An order.** The strokes are written as they are counted, from the left and from the top.
8. **Under 16 pixels** the stroke gets 2.4 to 2.6 wide, so that it stays as dark as the text.

An icon stands for one thing everywhere, and always has a name for screen readers. If the word fits, the word is better: the page navigates by words and a back button, and its switches have no icons. Companies are shown by a colour, never by a logo drawn after theirs.

## How they move

Strokes are counted, one after the other, and nothing bounces.

- The icon in the corner of the page counts to five when the page opens, and one further each time it is pressed.
- The small icon leaves the menu bar when the panel opens. Its strokes stay as they are, and the icon comes up around them.
- With reduced motion they are simply there.

## A new one

Add its path to `web/js/icons.js` and look at it at 18 and 24 pixels, light and dark, next to the others. `tests/test_web.py` fails on an icon drawn anywhere else, and when the two copies of the small icon differ.
