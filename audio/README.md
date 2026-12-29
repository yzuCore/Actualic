The SoundCloud-only plugin is based on the soundcloud package and plugin descriptor from john-9474/dizzybot at commit 5e1489d492f5809856e579b392c0cde1e67cb6fe, deploy/lavalink/sources-plugin. See DizzyBot-LICENSE.txt. The source is included under src. Since version 1.1.1 it skips search results that offer no supported format (for example encrypted-only recordings) instead of failing the whole search; it does not attempt to play them. To rebuild, extract BOOT-INF/lib from Lavalink.jar, compile the Java sources with javac --release 17 against BOOT-INF/lib/* and package the class directory and src/main/resources together with the JDK jar tool. Preserve package directory entries for Spring discovery. From this folder, with a JDK 17 or later. Each run uses a new build folder, and the commands stop without packaging a jar if any Java step or the test fails:

```powershell
& {
  $a = (Get-Location).Path
  $b = Join-Path $env:TEMP ("actualic-plugin-" + [guid]::NewGuid())
  New-Item -ItemType Directory "$b\lib", "$b\classes", "$b\test" -ErrorAction Stop | Out-Null
  function Assert-Java($step, $code = $LASTEXITCODE) { if ($code -ne 0) { throw "$step failed (exit $code); no plugin jar was built in $b." } }
  Push-Location "$b\lib"; jar xf "$a\Lavalink.jar" BOOT-INF/lib; $code = $LASTEXITCODE; Pop-Location
  Assert-Java "Extracting Lavalink libraries" $code
  javac --release 17 -cp "$b\lib\BOOT-INF\lib\*" -d "$b\classes" (Get-ChildItem -Recurse src\main\java -Filter *.java).FullName
  Assert-Java "Compiling the plugin"
  Copy-Item -Recurse src\main\resources\* "$b\classes" -ErrorAction Stop
  javac --release 17 -cp "$b\lib\BOOT-INF\lib\*;$b\classes" -d "$b\test" (Get-ChildItem -Recurse src\test\java -Filter *.java).FullName
  Assert-Java "Compiling SearchIsolationTest"
  java -cp "$b\lib\BOOT-INF\lib\*;$b\classes;$b\test" io.github.john9474.dizzybot.soundcloud.SearchIsolationTest
  Assert-Java "SearchIsolationTest"
  jar cf "$b\actualic-soundcloud.jar" -C "$b\classes" .
  Assert-Java "Packaging the jar"
  "Built $b\actualic-soundcloud.jar"
}
```

Stop Lavalink before replacing plugins\actualic-soundcloud.jar, and keep the previous jar outside the plugins folder for rollback (Lavalink loads every jar in that folder).

### Updating the plugin on a Linux server

Lavalink runs as the service's user (`ubuntu` on the current VPS) and exits at startup if it cannot read any jar in `plugins`. A jar copied with `sudo cp` is owned by root and may be unreadable; on 6 December this kept the development node in a restart loop for about five hours. Copy the new jar to the server first, then run this from the installation's `audio` folder. It keeps the previous jar for rollback, installs the new one owned by the service user, and refuses to restart unless that user can read every file Lavalink loads:

```bash
(
  set -euo pipefail
  svc=actualic-dev-audio.service            # the audio service for this installation
  new=~/actualic-soundcloud.jar             # the jar you copied to the server
  user=$(systemctl show -p User --value "$svc"); user=${user:-root}
  group=$(id -gn "$user")
  [ -f "$new" ] || { echo "No jar at $new." >&2; exit 1; }
  python3 -c 'import sys, zipfile; print(zipfile.ZipFile(sys.argv[1]).read("lavalink-plugins/dizzybot-sources.properties").decode().strip())' "$new"
  backup="actualic-soundcloud-$(date +%Y%m%d-%H%M%S).jar"
  sudo cp -p plugins/actualic-soundcloud.jar "$backup" && echo "Previous jar kept as $backup"
  sudo install -o "$user" -g "$group" -m 640 "$new" plugins/actualic-soundcloud.jar
  for f in Lavalink.jar application.yml plugins/*.jar; do
    sudo -u "$user" test -r "$f" || { echo "$user cannot read $f; Lavalink was not restarted." >&2; exit 1; }
  done
  sha256sum plugins/actualic-soundcloud.jar
  since=$(date '+%Y-%m-%d %H:%M:%S')
  sudo systemctl restart "$svc"
  for _ in $(seq 60); do
    sudo journalctl -u "$svc" --since "$since" --no-pager -q | grep "Lavalink is ready" >/dev/null && { echo "Lavalink is ready."; exit 0; }
    sleep 1
  done
  echo "Lavalink did not report ready within 60 s. Check: sudo journalctl -u $svc -n 80 --no-pager" >&2; exit 1
)
```

To roll back, run the same commands with `new` set to the kept jar. Record the printed SHA-256 with the deployment.

### Shared node: source rollback does not roll back audio

On the current VPS both bots use one Lavalink node: `actualic-dev-audio.service`, on 127.0.0.1:2334, running from the development installation's `audio` folder. Development reaches it through `management/audio_node.py`'s default port, because its `audio` folder holds `Lavalink.jar`, and production through `ACTUALIC_LAVALINK_PORT=2334` in its `config/.env`. Production has no `Lavalink.jar` or `plugins` of its own, so:

- Restarting or updating `actualic-dev-audio` interrupts playback on both bots. Each bot connects again the next time someone uses a music command. Schedule it like a production change.
- The management console's Rollback restores a bot's source from `previous.tar.gz` only. It never touches `Lavalink.jar` or `plugins/*.jar`, and source deployments skip `audio/src`. A plugin regression needs the jar rollback above, separately from any source rollback.

Before relying on a kept jar, check it without restarting anything. This reads the jars only and reports each one's plugin version, archive integrity, SHA-256, and whether the service user can read it:

```bash
(
  set -euo pipefail
  svc=actualic-dev-audio.service
  user=$(systemctl show -p User --value "$svc"); user=${user:-root}
  for f in plugins/actualic-soundcloud.jar actualic-soundcloud-*.jar; do
    [ -f "$f" ] || continue
    python3 -c 'import sys, zipfile; z = zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None, "corrupt"; print(sys.argv[1], z.read("lavalink-plugins/dizzybot-sources.properties").decode().split("version=")[1].split()[0])' "$f"
    sha256sum "$f"
    sudo -u "$user" test -r "$f" && echo "$user can read $f" || echo "$user CANNOT read $f" >&2
  done
)
```

Kept jars sit beside `plugins`, not inside it, so Lavalink does not load them.

Pinned versions: Lavalink 4.2.2 with its bundled lavaplayer 2.2.6, and the Python client `lavalink==5.11.1` (config/requirements-music.txt). The plugin subclasses lavaplayer's SoundCloud source, so rebuild it and rerun `SearchIsolationTest` before changing Lavalink. `management/audio_node.py` logs a warning when `/v4/info` reports a different pair. Lavalink.jar and plugin jars are not in source control; record their SHA-256 alongside each deployment.

This development node binds to 127.0.0.1:2334. Start or restart Actualic with the management console or scripts/start.bat. The console uses LAVALINK_PASSWORD from the environment or config/.env; the server receives it in its environment. Diagnostics shows the private node process. The console stops its own Java process when stopping the bot. A separately started node on port 2333 is independent.

## SoundCloud-only deployments

Keep Lavalink on loopback with a distinct password for each installation. Keep the included SoundCloud plugin and its licence. Disable the built-in SoundCloud provider when using that plugin to avoid competing implementations. Disable other providers, including the YouTube plugin, in application.yml. An authenticated `/v4/info` probe should list only `soundcloud`; Discord voice playback requires its own smoke test.

On Linux, run Actualic and its local Lavalink under an unprivileged dedicated account. Set the service working directory to the installation, point ExecStart at the virtual environment's Python and bot.py, and use Restart=on-failure with a short RestartSec. If starting Lavalink through a separate service, preserve its audio working directory and use a private environment file. Restrict credentials, runtime and backups to the account that runs Actualic. Use an OS-encrypted volume or encrypted backup destination for archived SQLite copies and test restores separately. The application's SQLite backup files are not themselves encrypted. Monitor Discord-ready heartbeat freshness independently from Java process health.

## Playing from YouTube

It's off by default, and Actualic plays from SoundCloud without it. To turn it on:

1. Add the [youtube-source](https://github.com/lavalink-devs/youtube-source) plugin to your Lavalink, next to the SoundCloud plugin. Turn off Lavalink's built-in YouTube source.
2. Follow the plugin's own guide to sign in if YouTube refuses to play. It usually refuses servers in data centres.
3. Set `ACTUALIC_YOUTUBE_MUSIC=on` in the bot's `.env` and restart the bot.

Songs then come from YouTube first and SoundCloud second. If YouTube refuses several songs in a row, Actualic leaves it alone for ten minutes and uses SoundCloud.

This breaks YouTube's rules, and YouTube can close the account you sign in with. Never use a personal one. Keep the plugin's log level above DEBUG, because it logs sign-in tokens.

