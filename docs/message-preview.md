# The preview of a message

*New message* shows, beside the text, what a console will show of it. No app draws these messages yet: the preview
follows the measures below, and the shared kit of the console apps takes the same ones. When an app draws them otherwise,
change both.

Every length is a number of pixels on the console's own screen, 1280 × 720. They are the custom properties at the top of
[`console.css`](../src/lantern_bridge/admin/static/console.css), under the names given here; the rest of the file only
places things. The page draws the same screen at the width it has, so nothing moves from one width to another.

## The screen

| Name | Value | What it is |
| --- | --- | --- |
| `page-side` | 72 | Margin of the content, left and right |
| `top-height`, `top-text`, `top-side` | 84, 28, 35 | Bar at the top: height, title, margin |
| `foot-height`, `foot-side` | 73, 35 | Bar of the buttons at the bottom: height, margin |
| `key`, `key-text`, `hint-text` | 26, 19, 21 | A button's round, its letter, the words beside it |
| `time-text` | 24 | The time |
| `pad-height`, `pad-text`, `pad-side`, `pad-radius`, `pad-gap` | 62, 24, 30, 14, 14 | A button of the message: height, text, inner margin, corner, gap between two |
| `ask-height`, `ask-text` | 56, 23 | An answer to a question: height, text |
| `ring` | 4 | Ring around what is chosen, 2 away from it |

## The two apps

The screen is the same in Pulka and PlayGuard but for the app's name, and for one kind of button: PlayGuard downloads
nothing, so it leaves out *Get* and the buttons after it take its place.

## Full screen (`poster`)

It opens once, when the app starts. The bar at the bottom offers *Reduce this server* (Y), *Close* (B) and *OK* (A).

| Name | Value | What it is |
| --- | --- | --- |
| `poster-image` | 560 | Width of the image, on the left, from the top to the bar; it is cropped to fill |
| `poster-start`, `poster-side` | 46, 54 | Margin of the text after the image, and on the right |
| `poster-gap` | 26 | Between the server's name, the title, the text and the buttons |
| `poster-from`, `poster-title`, `poster-text` | 22, 42, 25 | The server's name, the title, the text |

Without an image the text takes the whole width, with a margin of 200. The column is centred from top to bottom. A text
too tall gives way first: the title and the buttons stay whole. The editor warns when it will not fit.

## Banner (`banner`)

It stays at the top of the app's home until it is closed.

| Name | Value | What it is |
| --- | --- | --- |
| `card-top`, `card-pad`, `card-radius` | 20, 18, 18 | Space above the card, inside it, its corner |
| `card-image` | 72 | Side of the image, a square |
| `card-title`, `card-line` | 25, 21 | The title, then the server's name and the start of the text: one line each, cut with “…” |
| `card-pad-height` | 50 | Height of its two buttons, *See* and *Close* |
| `shelf-title`, `cover`, `cover-gap`, `cover-radius` | 23, 266, 24, 14 | The shelf of games behind, for the scale |

## Notification (`brief`)

It shows for a moment at the top right, over whatever the app shows, then waits in the list.

| Name | Value | What it is |
| --- | --- | --- |
| `notice-width`, `notice-side` | 380, 24 | Width, and distance to the edges |
| `notice-pad`, `notice-radius`, `notice-text` | 16, 14, 20 | Inner margin, corner, text: the server's name, then two lines at most |

## List (`list`)

The message in the conversation with the server. Every message ends up here.

| Name | Value | What it is |
| --- | --- | --- |
| `bubble-width`, `bubble-pad`, `bubble-radius` | 680, 18, 20 | Widest a message gets, inner margin, corner |
| `bubble-text`, `bubble-from` | 20, 16 | The text, and the line above it: from whom, when |
| `bubble-image`, `bubble-image-height` | 420, 210 | Widest and tallest the image gets |

An important message has an amber border and the word “important”, never the colour alone.

## Colours

`console.css` holds one set for the dark theme and one for the light, with the same names: `bg` and `fg` (the screen and
its text), `fg2` (what comes second), `card`, `bubble`, `rule` and `edge` (lines), `teal` (what is chosen), `amber` (what is
important), `key-bg` and `key-fg` (the buttons' rounds), `toast` and `toast-fg` (the notification).
