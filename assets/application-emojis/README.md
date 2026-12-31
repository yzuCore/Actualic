# Application emoji artwork

Actualic's buttons and replies use its own application emojis, never standard Discord emojis. `core/application_emojis.py` binds each logical name (such as `mod_lock`) to an exact emoji ID per application. When an emoji is missing or unavailable, buttons show only their text label.

The icons are from Phosphor (MIT licence, see `ACTUALIC_EMOJI_LICENSE.md`): the fill weight, or bold for line icons. Each is drawn in one flat accent colour from `ACCENTS`, with enclosed details such as keyholes filled `#282538`, on a transparent 128 × 128 canvas.

This folder holds the Voice rooms set and the Last.fm icon (`lastfm_brand.png`). `render.py` rebuilt the Voice rooms set from the Phosphor SVGs with headless Chrome:

```
py -3.14 assets/application-emojis/render.py <folder of Phosphor SVGs> <output folder>
```

The log and server backup sets (`log_*`, `step_*`, `bar_*` and `backup_box`), `giveaway_gift`, `staff_hammer`, `music_lyrics`, `music_sync`, `music_repeat_on` and `music_repeat_one` are Actualic's own drawings in the same colours. `draw.py` makes them:

```
py -3.14 assets/application-emojis/draw.py
```

## Adding an emoji to an application

1. Upload the PNG to the application under **Emojis** in the Discord Developer Portal. Name it `<logical name>_m<first 6 hex characters of the PNG's SHA-256>`, for example `voice_room_mb1b57a`.
2. Add its ID to `MAPPINGS`, and its name to `ASSET_NAMES` and `LOGICAL_NAMES`, under that application's ID.

`app_tiktok.png`, `app_instagram.png` and `app_x.png` label downloads. They're the apps' own logos and trademarks, drawn here in their usual colours, and are uploaded to both applications. `app_youtube.png` and `app_soundcloud.png` label music in the same way, and are uploaded to both applications too.

The Voice rooms set is uploaded to both the development and production applications.

For Shazam's animated indicator, upload the transparent `shazam_loading.gif` using the name
`shazam_loading`. Set `ACTUALIC_SHAZAM_EMOJI_ID` to its ID in that application's configuration.
Until it is bound, the recognising card uses Actualic's static loading emoji when available.
