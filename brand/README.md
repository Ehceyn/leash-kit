# The look of leash-kit

The files that give leash-kit its look, and the few rules for using them.

## The idea

A grant is a pass. A visitor pass says who may go where. Somebody signed for
it, the door keeps a list, and the pass can be taken back. leash-kit gives an
AI agent the same four things. So the mark is a pass on its lanyard, and the
hyphen in the name is the slot the lanyard goes through.

## The name

Write it `leash-kit`: lower case, with the hyphen, also at the start of a
sentence. Not "Leash", not "LeashKit", not "Leash Kit".

## The files

| File | What it is | Where to use it |
|---|---|---|
| `mark.svg` | The mark on a blue tile | Avatars, icons, anywhere square |
| `mark-navy.svg` | The mark on a navy tile | On a blue ground |
| `mark-white.svg` | The mark alone, in white | On a blue or navy ground |
| `mark-blue.svg` | The mark alone, in blue | On a white or tint ground |
| `mark-512.png` | `mark.svg` as a picture, 512 by 512 | Where SVG is not accepted |
| `favicon.svg` | The mark without its two small lines | At 32 pixels and smaller |
| `wordmark-white.svg` | The name alone, in white | On a blue or navy ground |
| `wordmark-navy.svg`, `wordmark-blue.svg` | The name alone, in navy or blue | On a white or tint ground |
| `banner-light.svg`, `banner-dark.svg` | The banner at the top of the README | Light pages and dark pages |
| `social-preview.png` | The picture a link to the repository shows, 1280 by 640 | GitHub: Settings, Social preview |
| `social-preview.html` | The page that `social-preview.png` is a screenshot of | To change that picture |

All text in the SVG files is drawn as shapes. They look the same everywhere
and need no font.

## Colours

| Name | Value | Use |
|---|---|---|
| Pass blue | `#2A3CF5` | The main ground, with white text on it |
| Navy | `#0B0F2E` | Text on light grounds, and the ground on dark pages |
| White | `#FFFFFF` | Text and the mark on blue and navy |
| Tint | `#E9ECFF` | Quiet backgrounds |
| Live | `#C6F432` | One small accent on blue or navy. Never text on white: it cannot be read there. |

## Typefaces

- **Barlow Condensed.** Extra bold for the name, bold for headlines and labels.
- **Barlow.** Medium, for sentences.

Both are by Jeremy Tribby and free to use under the SIL Open Font License 1.1.
They are at <https://github.com/jpt/barlow> and on Google Fonts.

## Rules

- Do not stretch, tilt or recolour the mark or the name, and add no shadows or
  outlines.
- Do not set the name again in another typeface. Use a wordmark file.
- Leave free space around the mark and around the name: at least the width of
  the slot on every side.
- On a photo or a busy background, use `mark.svg`, which brings its own tile.

## Changing the preview picture

`social-preview.png` is a screenshot of `social-preview.html` in a window
1280 pixels wide and 640 high. The page loads its typefaces from Google Fonts,
so it needs a connection. With Chrome:

```
chrome --headless --window-size=1280,640 --hide-scrollbars --screenshot=social-preview.png social-preview.html
```

GitHub does not read the picture from this folder. Upload it by hand under
Settings, General, Social preview.
