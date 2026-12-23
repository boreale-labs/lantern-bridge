# The preview of a message

*New message* shows, beside the text, what a console will show of it. No app draws these messages yet: the preview
follows the measures below, and the shared kit of the console apps,
[boreale-kit](https://github.com/boreale-labs/boreale-kit), takes the same ones. It was compared with the kit's own screens. When an app draws them otherwise, change both.

Every length is a number of pixels on the console's own screen, 1280 × 720. They are the custom properties at the top of
[`console.css`](../src/lantern_bridge/admin/static/console.css), under the names given here; the rest of the file only
places things. The page draws the same screen at the width it has, so nothing moves from one width to another.

## The words

The console's text font has one weight. So a title, a heading or a bold word is drawn in the titles' face, Sora Bold, and
everything else is regular: the buttons, the names of the servers, the bars, the notification. The bold face draws Latin,
Greek and Cyrillic. A title or a bold run with a single letter of another script (Japanese, Chinese, Korean, Arabic…) is
drawn whole in the text font: **there is no bold in those languages**, so do not count on it to make a word stand out.
[`console.py`](../src/lantern_bridge/admin/console.py) decides, as the kit does.

What is too long scrolls, and fades where it goes on: nothing of a message is lost. Only the single lines of the banner
and the notification are cut with “…”. The fade needs a browser that ties an animation to a scroll; the others cut
straight, and scroll too.

## The screen

| Name | Value | What it is |
| --- | --- | --- |
| `page-side` | 72 | Margin of the content, left and right |
| `rule-side` | 29 | Margin of the lines under the top bar and over the bottom one |
| `top-height`, `top-text`, `top-before`, `app-mark` | 84, 24, 20, 28 | Bar at the top: height, title, the page before it, the app's logo |
| `foot-height` | 73 | Height of the bar at the bottom, with the time and the buttons |
| `key`, `key-text`, `hint-text` | 26, 19, 21 | A button's round, its letter, the words beside it |
| `time-text`, `time-side` | 21, 56 | The time, at the bottom left, and its margin |
| `logo` | 32 | The server's logo: its image, or the first letter of its name in teal |
| `pad-height`, `pad-text`, `pad-side`, `pad-radius`, `pad-gap` | 62, 24, 30, 14, 14 | A button of the message: height, text, inner margin, corner, gap between two |
| `ask-height`, `ask-text` | 56, 23 | An answer to a question: height, text |
| `ring` | 4 | Ring around what is chosen |
| `fade` | 40 | Height of the fade where a text goes on |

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
too tall scrolls between the title and the buttons, which stay whole; with less than 100 left for it, the whole column
scrolls. The editor warns when people will have to scroll.

## Banner (`banner`)

It stays at the top of the app's home until it is closed.

| Name | Value | What it is |
| --- | --- | --- |
| `card-top`, `card-pad`, `card-gap`, `card-radius` | 20, 18, 18, 18 | Space above the card, inside it, between its parts, its corner |
| `card-image` | 72 | Side of the image, a square |
| `card-title`, `card-line` | 25, 21 | The title, then the server's name and the start of the text: one line each, cut with “…” |
| `card-pad-height` | 50 | Height of its two buttons, *See* and *Close* |
| `shelf-title`, `cover`, `cover-gap`, `cover-radius` | 23, 266, 24, 14 | The shelf of games behind, for the scale |

## Notification (`brief`)

It shows for a moment at the top right, over whatever the app shows, then waits in the list. It is the notification every
app built with [Aurore](https://github.com/boreale-labs/Aurore) has, with the server's logo.

| Name | Value | What it is |
| --- | --- | --- |
| `notice-width`, `notice-top`, `notice-side` | 400, 96, 32 | Width, distance to the top and to the right |
| `notice-pad`, `notice-pad-top`, `notice-gap`, `notice-radius` | 18, 11, 12, 16 | Inner margin at the sides, above and below, between the logo and the text, corner |
| `notice-text` | 20 | The server's name, then the title: two lines and 120 signs at most |

## List (`list`)

The message in the conversation with the server. Every message ends up here. Under the server's logo and name, a line says
who can read the conversation. The messages scroll between it and the field to write one.

A text of more than 9 lines of 62 signs (5 under an image; a Chinese, Japanese or Korean sign counts for two) is cut, with
*Read it all* under it: the app then opens it whole.

| Name | Value | What it is |
| --- | --- | --- |
| `who-top`, `who-logo`, `who-title`, `who-line` | 17, 48, 28, 16 | The server: space above, its logo, its name, the line below |
| `bubble-top`, `answer-top`, `answer-height` | 181, 585, 50 | Where the messages start and stop, and the field to write one |
| `bubble-width`, `bubble-pad`, `bubble-radius` | 680, 18, 20 | Widest a message gets, inner margin, corner |
| `bubble-text`, `bubble-from` | 20, 16 | The text, and the line above it: from whom, when |
| `bubble-image`, `bubble-image-height` | 420, 210 | Widest and tallest the image gets |

A bell marks what goes to everyone. An important message has an amber border, a warning sign and the word “important”,
never the colour alone.

## Colours

`console.css` holds one set for the dark theme and one for the light, with the same names: `bg` and `fg` (the screen and
its text), `fg2` (what comes second), `card`, `bubble`, `rule` (lines), `teal` and `teal-soft` (what is chosen, the
letter of a logo and what is behind it), `amber` (what is important), `key-bg` and `key-fg` (the buttons' rounds),
`toast` and `toast-fg` (the notification).
