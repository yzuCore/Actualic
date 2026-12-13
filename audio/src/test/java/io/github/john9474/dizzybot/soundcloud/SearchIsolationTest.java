package io.github.john9474.dizzybot.soundcloud;

import com.sedmelluq.discord.lavaplayer.source.soundcloud.SoundCloudAudioSourceManager;
import com.sedmelluq.discord.lavaplayer.tools.JsonBrowser;
import com.sedmelluq.discord.lavaplayer.track.*;
import java.util.List;

public final class SearchIsolationTest {
  private static String track(int id, String protocol) {
    return """
        {"id":%d,"title":"Fixture %d","full_duration":1000,"streamable":true,
         "permalink_url":"https://soundcloud.com/fixture/%d","artwork_url":"https://example.invalid/a.jpg",
         "user":{"username":"Fixture","avatar_url":"https://example.invalid/a.jpg"},
         "media":{"transcodings":[{"url":"https://api-v2.soundcloud.com/fixture",
         "format":{"protocol":"%s","mime_type":"audio/mp4; codecs=\\"mp4a.40.2\\""}}]}}
        """.formatted(id, id, id, protocol);
  }

  public static void main(String[] args) throws Exception {
    var source = new SoundCloudSource(true, false);
    try {
      var extract = SoundCloudAudioSourceManager.class.getDeclaredMethod(
          "extractTracksFromSearchResults", String.class, JsonBrowser.class);
      extract.setAccessible(true);
      String encrypted = track(2, "cbc-encrypted-hls");
      var mixed = (AudioPlaylist) source.adaptItem((AudioItem) extract.invoke(source, "fixture",
          JsonBrowser.parse("{\"collection\":[" + track(1, "hls") + "," + encrypted + "," + track(3, "hls") + "]}")));
      if (!mixed.getTracks().stream().map(t -> t.getInfo().title).toList().equals(List.of("Fixture 1", "Fixture 3"))
          || mixed.getTracks().stream().anyMatch(t -> !(t instanceof SoundCloudAacTrack))) {
        throw new AssertionError("Supported AAC results did not survive in order.");
      }
      for (String rows : List.of("", encrypted)) {
        var result = source.adaptItem((AudioItem) extract.invoke(source, "fixture",
            JsonBrowser.parse("{\"collection\":[" + rows + "]}")));
        if (result != AudioReference.NO_TRACK) throw new AssertionError("Expected no matches.");
      }
    } finally {
      source.shutdown();
    }
    System.out.println("SoundCloud Java search regressions passed.");
  }
}
