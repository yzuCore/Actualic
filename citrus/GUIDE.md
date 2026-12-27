# Writing Citrus scripts

A Citrus script is a `.lua` file that adds one or more commands to your own copy of Actualic. This guide covers turning Citrus on, the script API, and the limits every script runs under.

## Turn it on

Citrus is off unless you switch it on, and it only works on a bot you host yourself.

1. Install Lua for Python: `python -m pip install -r config/requirements-citrus.txt`.
2. Make a folder for your scripts, for example `citrus-scripts` next to `bot.py`.
3. In your `.env`, set `ACTUALIC_CITRUS_SCRIPTS=citrus-scripts`. A relative path starts at the bot's folder.
4. Restart the bot.

After that, new, changed and deleted scripts are picked up within a few seconds. `?citrus reload` does the same straight away, and only the bot's owner can use it.

`?citrus` lists the script commands. The bot's owner also sees any script that failed to load, and why.

## Your first script

~~~lua
command {
  name = "toss",
  description = "Toss a coin",
  run = function(ctx)
    local side = math.random(2) == 1 and "Heads" or "Tails"
    ctx:reply_embed { title = "🪙 " .. side, colour = "info" }
  end,
}
~~~

Save it as `toss.lua` in the scripts folder, wait a few seconds, then use `?citrus toss`. Every script command starts with `?citrus`, or your server's own prefix in place of the `?`.

You can try a script on your computer without Discord:

~~~sh
python -m citrus check toss.lua          # does it load, and which commands does it add?
python -m citrus run toss.lua toss       # run a command and see its replies
python -m citrus run tally.lua tally 5 --store store.json   # keep the stores between runs
~~~

## From the executor straight to your bot

The executor (`python -m citrus`) can put your scripts on the bot for you. Make a `bot.json` in the folder you open it from. For a bot on the same computer:

~~~json
{"name": "Actualic", "folder": "C:/actualic/citrus-scripts"}
~~~

For a bot on a server you sign in to with an SSH key:

~~~json
{"name": "Actualic", "host": "me@example.com", "options": ["-i", "C:/keys/id"], "owner": "actualic", "folder": "/srv/actualic/citrus-scripts"}
~~~

`owner` is the account the bot runs as, and can be left out if it's the one you sign in with. Keep `bot.json` to yourself.

Save a script of yours, then execute it. If it runs without a problem, it goes on the bot, and the executor tells you once the bot has loaded it. **F8** takes it off again and leaves your copy alone. The commands work in every server the bot is in.

## Defining commands

`command { ... }` takes:

| Field | Needed | What it does |
| --- | --- | --- |
| `name` | yes | Lowercase letters, numbers, `-` and `_`, starting with a letter. Up to 32 characters. |
| `run` | yes | A function that receives `ctx`. |
| `description` | no | Shown in `?citrus` and in help. |
| `usage` | no | How to type it, for example `tally [amount]`. |
| `permission` | no | One of `manage_messages`, `manage_guild`, `manage_roles`, `moderate_members`, `kick_members`, `ban_members`, `administrator`. People without it can't run the command. |

One file can define several commands. A name used by another script, or `reload`, is skipped and listed as a problem in `?citrus`.

## What `ctx` holds

| Value | Example |
| --- | --- |
| `ctx.text` | Everything typed after the command: `"will it rain?"` |
| `ctx.args` | The same, split into words: `{ "will", "it", "rain?" }`. Words in double quotes stay together, so `"will it" rain?` is two. The quotes themselves are left out, but are still in `ctx.text` |
| `ctx.prefix` | What goes in front of a script command's name, such as `"?citrus "` |
| `ctx.author.id`, `.name`, `.display_name`, `.mention` | The person who ran it. IDs are text. |
| `ctx.server.id`, `.name`, `.member_count` | The server. |
| `ctx.server.owner.id`, `.name`, `.display_name`, `.mention` | Who owns the server. |
| `ctx.channel.id`, `.name` | The channel. |

## Replying

A command can reply up to three times. Mentions in replies never ping anyone.

~~~lua
ctx:reply("Plain text, up to 2,000 characters")

ctx:reply_embed {
  title = "Title",
  description = "Up to 4,096 characters",
  colour = "success",        -- info, success, warning, danger, community, music, neutral or "#ff8c1a"
  fields = { { name = "Field", value = "Value", inline = true } },
  footer = "Small print",
  image = "https://example.com/picture.png",
}
~~~

A command that doesn't reply gets a 🍊 reaction, so people know it ran.

## Saving things

Each script has two stores:

- `ctx.store` belongs to the server. Every member's runs share it.
- `ctx.user_store` belongs to the person running the command, in this server. It's deleted when they use `?forgetprofile`.

~~~lua
ctx.store:set("motto", "Stay zesty")
ctx.store:get("motto")             -- "Stay zesty", or nil
ctx.store:increment("uses")        -- adds 1 (or a number you give) and returns the total
ctx.store:delete("motto")
ctx.store:keys()                   -- every key, sorted
~~~

Stores hold text, numbers and `true`/`false`: up to 200 keys each, keys up to 64 bytes and text up to 2,000 bytes. Changes are only saved if the command finishes without an error, so a failed run never leaves half-written data. Everything is kept in the bot's own database, so its backups include it, and it's deleted when Actualic leaves a server.

## What scripts can use

Lua 5.4's `string`, `table`, `math` and `utf8` libraries, `os.time`, `os.date`, `os.clock`, `pcall`, `error`, `pairs` and the other basics. `print` writes to the output of `python -m citrus run`.

There's no `io`, `os.execute`, `require`, `load`, `debug` or coroutines. Scripts can't open files, use the internet, reach the bot's token or keys, or touch Python.

## Limits

Each run starts from scratch, with nothing left over from the last one except the stores.

| Limit | Value |
| --- | --- |
| Work per run | about 5 million Lua instructions, or 2 seconds |
| Memory | 32 MB |
| Script size | 64 KB |
| Scripts loaded | 50 files |
| Replies per run | 3 |
| Speed | 3 runs per person every 10 seconds, and 2 scripts at once |

A script that goes past a limit is stopped, and the person sees a short error with the line number. `pcall` can't catch the time limit.

## Safety

Scripts run inside the bot's process, so add only scripts you've read and trust, as you would with any code. The sandbox is there to stop mistakes, like an endless loop or a script filling memory, from taking the bot down. It also keeps scripts away from your files and secrets. Lua's pattern functions can still be slow on very long text, so keep patterns simple when matching what people type.
