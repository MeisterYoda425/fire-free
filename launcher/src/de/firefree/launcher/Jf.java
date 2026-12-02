package de.firefree.launcher;

import android.content.Context;
import android.content.SharedPreferences;
import android.provider.Settings;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;

/** Minimal Jellyfin client (API of server 10.9+/12.x). All network calls block: call them off the main thread. */
final class Jf {
    static final String FIELDS = "&Fields=Overview,RemoteTrailers,LocalTrailerCount&EnableImageTypes=Primary,Backdrop,Thumb,Logo&ImageTypeLimit=1";

    final Context ctx;
    final SharedPreferences prefs;
    final String deviceId;

    Jf(Context c) {
        ctx = c.getApplicationContext();
        prefs = ctx.getSharedPreferences("jf", Context.MODE_PRIVATE);
        base = prefs.getString("server", Local.DEFAULT_SERVER);
        deviceId = "firefree-" + Settings.Secure.getString(ctx.getContentResolver(), Settings.Secure.ANDROID_ID);
    }

    /** Server address: typed in "Jellyfin verbinden", else the optional build-time default (launcher\jellyfin.local). */
    static volatile String base = Local.DEFAULT_SERVER; // image URLs are built in static helpers
    String server() { return base; }
    void setServer(String url) {
        String u = url.trim();
        if (!u.matches("(?i)^https?://.*")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        base = u;
        prefs.edit().putString("server", u).apply();
    }
    void resetServer() { base = Local.DEFAULT_SERVER; prefs.edit().remove("server").apply(); }
    /** Throws unless the current address answers like a Jellyfin server. */
    void checkServer() throws Exception {
        if (!new JSONObject(http("GET", "/System/Info/Public", null)).has("Version")) throw new Exception("not jellyfin");
    }

    boolean connected() { return prefs.getString("token", null) != null; }
    String user() { return prefs.getString("user", ""); }
    void logout() { prefs.edit().clear().apply(); base = Local.DEFAULT_SERVER; }

    String auth() {
        String t = prefs.getString("token", null);
        return "MediaBrowser Client=\"Fire Free\", Device=\"Fire TV\", DeviceId=\"" + deviceId + "\", Version=\"1.0\""
                + (t != null ? ", Token=\"" + t + "\"" : "");
    }

    // ---- Rows: path per row key; the raw JSON is cached on disk so the UI can draw before the network answers.
    String rowPath(String key) {
        String u = "userId=" + user();
        switch (key) {
            case "resume": return "/UserItems/Resume?" + u + "&Limit=16&MediaTypes=Video" + FIELDS;
            case "next":   return "/Shows/NextUp?" + u + "&Limit=16&EnableResumable=false" + FIELDS;
            case "latest": return "/Items/Latest?" + u + "&Limit=20&IncludeItemTypes=Movie,Series" + FIELDS;
            case "fav":    return "/Items?" + u + "&Filters=IsFavorite&IncludeItemTypes=Movie,Series,MusicAlbum&Recursive=true"
                                + "&SortBy=DateCreated&SortOrder=Descending&Limit=20" + FIELDS;
            case "upcoming": return "/Shows/Upcoming?" + u + "&Limit=24" + FIELDS;
            case "music":  return "/Items?" + u + "&IncludeItemTypes=MusicAlbum&Recursive=true&SortBy=Random&Limit=16" + FIELDS;
            // wheel: a fresh random draw from the whole library on every refresh (no visible row), so the wheel
            // doesn't keep cycling the same newest/suggested titles
            case "wheel":  return "/Items?" + u + "&IncludeItemTypes=Movie,Series&Recursive=true&SortBy=Random"
                                + "&ImageTypes=Backdrop&Limit=40" + FIELDS;
            case "ambient": return "/Items?" + u + "&IncludeItemTypes=Movie,Series&Recursive=true&SortBy=Random&ImageTypes=Backdrop&Limit=30"; // idle screen, no row
            default:       return "/Items?" + u + "&IncludeItemTypes=Movie,Series&Recursive=true&SortBy=Random"
                                + "&Filters=IsUnplayed&Limit=16" + FIELDS;
        }
    }

    String fetchRow(String key) throws Exception {
        String json = key.equals("musicRecent") ? playedAlbums("DatePlayed") : key.equals("musicTop") ? playedAlbums("PlayCount") : http("GET", rowPath(key), null);
        write(cacheFile(key), json);
        return json;
    }

    /**
     * Albums of the latest / most played tracks, as the same {"Items":[...]} a normal row has. The server cannot sort
     * albums by play date, so the tracks are asked first and then their albums by id (re-sorted: Ids come back unordered).
     */
    String playedAlbums(String sortBy) throws Exception {
        JSONArray tracks = new JSONObject(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=Audio&Recursive=true&Filters=IsPlayed"
                + "&SortBy=" + sortBy + "&SortOrder=Descending&Limit=60", null)).optJSONArray("Items");
        List<String> ids = new ArrayList<>();
        for (int i = 0; tracks != null && i < tracks.length() && ids.size() < 16; i++) {
            String a = tracks.getJSONObject(i).optString("AlbumId");
            if (!a.isEmpty() && !ids.contains(a)) ids.add(a);
        }
        JSONArray out = new JSONArray();
        if (!ids.isEmpty()) {
            JSONArray got = new JSONObject(http("GET", "/Items?userId=" + user() + "&Ids=" + android.text.TextUtils.join(",", ids) + FIELDS, null)).getJSONArray("Items");
            for (String id : ids)
                for (int i = 0; i < got.length(); i++) if (got.getJSONObject(i).optString("Id").equals(id)) out.put(got.getJSONObject(i));
        }
        return new JSONObject().put("Items", out).toString();
    }

    String cachedRow(String key) {
        try { return read(cacheFile(key)); } catch (Exception e) { return null; }
    }

    String search(String term, boolean music) throws Exception {
        return http("GET", "/Items?userId=" + user() + "&searchTerm=" + URLEncoder.encode(term, "UTF-8")
                + "&IncludeItemTypes=Movie,Series,Episode" + (music ? ",MusicAlbum,MusicArtist,Audio" : "") + "&Recursive=true&Limit=30" + FIELDS, null);
    }

    String byGenre(String genre) throws Exception {
        return http("GET", "/Items?userId=" + user() + "&Genres=" + URLEncoder.encode(genre, "UTF-8")
                + "&IncludeItemTypes=Movie,Series&Recursive=true&SortBy=SortName&Limit=30" + FIELDS, null);
    }

    /** Genre names of films and series, cached in prefs ("|"-separated) for the search page and "Überrasch mich". */
    List<String> genres(boolean refresh) {
        List<String> out = new ArrayList<>();
        try {
            if (refresh) {
                JSONArray a = new JSONObject(http("GET", "/Genres?userId=" + user() + "&IncludeItemTypes=Movie,Series&SortBy=SortName", null)).optJSONArray("Items");
                StringBuilder sb = new StringBuilder();
                for (int i = 0; a != null && i < a.length(); i++) sb.append(i > 0 ? "|" : "").append(a.getJSONObject(i).optString("Name"));
                prefs.edit().putString("genres", sb.toString()).apply();
            }
        } catch (Exception ignored) {}
        String g = prefs.getString("genres", "");
        if (!g.isEmpty()) out.addAll(java.util.Arrays.asList(g.split("[|]")));
        return out;
    }

    /** One random unplayed film, optionally of a genre and a length class (0 any, 1 under 90 min, 2 90 to 150, 3 over 150); null if none fits. */
    Item surprise(String genre, int len) throws Exception {
        String q = "/Items?userId=" + user() + "&IncludeItemTypes=Movie&Recursive=true&SortBy=Random&Filters=IsUnplayed&Limit=60" + FIELDS
                + (genre.isEmpty() ? "" : "&Genres=" + URLEncoder.encode(genre, "UTF-8"));
        for (Item it : parse(http("GET", q, null))) {
            long min = it.runTicks / 600_000_000L;
            if (len == 0 || it.runTicks == 0 || (len == 1 ? min < 90 : len == 2 ? min >= 90 && min <= 150 : min > 150)) return it;
        }
        return null;
    }

    /** Sessions of this user that are playing something right now (any device), newest first. */
    List<JSONObject> playing() throws Exception {
        JSONArray a = new JSONArray(http("GET", "/Sessions?ControllableByUserId=" + user() + "&ActiveWithinSeconds=90", null));
        List<JSONObject> out = new ArrayList<>();
        for (int i = 0; i < a.length(); i++) if (a.getJSONObject(i).optJSONObject("NowPlayingItem") != null) out.add(a.getJSONObject(i));
        return out;
    }

    void playPause(String sessionId) throws Exception { http("POST", "/Sessions/" + sessionId + "/Playing/PlayPause", null); }

    /** Stream URL of the first local trailer file of a movie/series, or null if the server has none. */
    String localTrailerUrl(String itemId) {
        try {
            JSONArray a = new JSONArray(http("GET", "/Items/" + itemId + "/LocalTrailers?userId=" + user(), null));
            return a.length() == 0 ? null : server() + "/Videos/" + a.getJSONObject(0).getString("Id") + "/stream?static=true";
        } catch (Exception e) {
            return null;
        }
    }

    /** Stream URL of the title's theme song (theme.mp3 next to the media), or null if it has none. */
    String themeSongUrl(String itemId) {
        try {
            JSONArray a = new JSONObject(http("GET", "/Items/" + itemId + "/ThemeSongs?userId=" + user() + "&inheritFromParent=true", null))
                    .optJSONArray("Items");
            return a == null || a.length() == 0 ? null : server() + "/Audio/" + a.getJSONObject(0).getString("Id") + "/stream?static=true";
        } catch (Exception e) {
            return null;
        }
    }

    /** Stream URL of an album's first track (a preview while the album card is selected), or null. */
    String albumPreviewUrl(String albumId) {
        try {
            JSONArray a = new JSONObject(http("GET", "/Items?userId=" + user() + "&ParentId=" + albumId
                    + "&IncludeItemTypes=Audio&Recursive=true&SortBy=ParentIndexNumber,IndexNumber&Limit=1", null)).optJSONArray("Items");
            return a == null || a.length() == 0 ? null : server() + "/Audio/" + a.getJSONObject(0).getString("Id") + "/stream?static=true";
        } catch (Exception e) {
            return null;
        }
    }

    // ---- Quick Connect: initiate -> user approves code in Jellyfin -> exchange secret for token.
    JSONObject quickConnectStart() throws Exception { return new JSONObject(http("POST", "/QuickConnect/Initiate", null)); }

    boolean quickConnectDone(String secret) throws Exception {
        JSONObject s = new JSONObject(http("GET", "/QuickConnect/Connect?secret=" + secret, null));
        if (!s.optBoolean("Authenticated")) return false;
        JSONObject r = new JSONObject(http("POST", "/Users/AuthenticateWithQuickConnect",
                new JSONObject().put("Secret", secret).toString()));
        prefs.edit().putString("token", r.getString("AccessToken"))
                .putString("user", r.getJSONObject("User").getString("Id")).apply();
        return true;
    }

    String http(String method, String path, String body) throws Exception {
        if (server().isEmpty()) throw new Exception("no server");
        HttpURLConnection c = (HttpURLConnection) new URL(server() + path).openConnection();
        c.setConnectTimeout(4000);
        c.setReadTimeout(8000);
        c.setRequestMethod(method);
        c.setRequestProperty("Authorization", auth());
        c.setRequestProperty("Accept", "application/json");
        if (body != null) {
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            try (OutputStream o = c.getOutputStream()) { o.write(body.getBytes(StandardCharsets.UTF_8)); }
        } else if (method.equals("POST")) {
            c.setFixedLengthStreamingMode(0);
        }
        int code = c.getResponseCode();
        if (code == 401 && prefs.getString("token", null) != null && !path.startsWith("/QuickConnect")) {
            // A lone 401 can be a server restart or the reverse proxy. Only a 401 that is still there a minute
            // later means the token was really revoked; then log out.
            long first = prefs.getLong("first401", 0), now = System.currentTimeMillis();
            if (first == 0) prefs.edit().putLong("first401", now).apply();
            else if (now - first > 60_000) logout();
        } else if (code < 300 && prefs.contains("first401")) {
            prefs.edit().remove("first401").apply();
        }
        if (code >= 300) throw new Exception("HTTP " + code);
        try (InputStream in = c.getInputStream()) { return new String(readAll(in), StandardCharsets.UTF_8); }
    }

    // ---- Items
    static final class Item {
        String id, name, type, series, seriesId, overview, artist, albumId, albumTag;
        boolean isAlbum() { return "MusicAlbum".equals(type); }
        /** Music is square art: album, artist, track. */
        boolean isSquare() { return isAlbum() || "MusicArtist".equals(type) || "Audio".equals(type); }
        int season, episode, year;
        long runTicks, posTicks;
        double played, stars;
        boolean isPlayed, isFav;
        String primaryTag, thumbTag, backdropTag, parentBackdropId, parentBackdropTag, parentThumbId, parentThumbTag, seriesPrimaryTag;
        String logoTag, parentLogoId, parentLogoTag, remoteTrailer;
        int localTrailers;
        JSONObject blurs;
        boolean isEpisode() { return "Episode".equals(type); }
        /** "S1 E2" (sep " "), "S1 · E2" (sep " · "); specials live in season 0 and are called "Extra". */
        String episodeLabel(String sep) { return season == 0 ? "Extra" : "S" + season + sep + "E" + episode; }

        /** BlurHash for an image (type + tag), or any hash of that type if the tag is unknown. */
        String blur(String type, String tag) {
            JSONObject m = blurs == null ? null : blurs.optJSONObject(type);
            if (m == null) return null;
            if (tag != null && m.has(tag)) return m.optString(tag);
            java.util.Iterator<String> k = m.keys();
            return k.hasNext() ? m.optString(k.next()) : null;
        }
    }

    static List<Item> parse(String json) {
        List<Item> out = new ArrayList<>();
        if (json == null) return out;
        try {
            JSONArray a = json.trim().startsWith("[") ? new JSONArray(json) : new JSONObject(json).optJSONArray("Items");
            for (int i = 0; a != null && i < a.length(); i++) out.add(item(a.getJSONObject(i)));
        } catch (Exception ignored) {}
        return out;
    }

    static Item item(JSONObject o) {
        Item it = new Item();
        it.id = o.optString("Id");
        it.name = o.optString("Name");
        it.type = o.optString("Type");
        it.series = o.optString("SeriesName", null);
        it.artist = o.optString("AlbumArtist", null);
        it.seriesId = o.optString("SeriesId", null);
        it.albumId = o.optString("AlbumId", null);
        it.albumTag = o.optString("AlbumPrimaryImageTag", null);
        it.overview = o.optString("Overview", "");
        it.stars = o.optDouble("CommunityRating", 0);
        it.season = o.optInt("ParentIndexNumber");
        it.episode = o.optInt("IndexNumber");
        it.year = o.optInt("ProductionYear");
        it.runTicks = o.optLong("RunTimeTicks");
        JSONObject ud = o.optJSONObject("UserData");
        if (ud != null) {
            it.played = ud.optDouble("PlayedPercentage", 0);
            it.posTicks = ud.optLong("PlaybackPositionTicks");
            it.isPlayed = ud.optBoolean("Played");
            it.isFav = ud.optBoolean("IsFavorite");
        }
        JSONObject tags = o.optJSONObject("ImageTags");
        if (tags != null) {
            it.primaryTag = tags.optString("Primary", null);
            it.thumbTag = tags.optString("Thumb", null);
            it.logoTag = tags.optString("Logo", null);
        }
        it.parentLogoId = o.optString("ParentLogoItemId", null);
        it.parentLogoTag = o.optString("ParentLogoImageTag", null);
        JSONArray b = o.optJSONArray("BackdropImageTags");
        if (b != null && b.length() > 0) it.backdropTag = b.optString(0);
        JSONArray pb = o.optJSONArray("ParentBackdropImageTags");
        if (pb != null && pb.length() > 0) { it.parentBackdropId = o.optString("ParentBackdropItemId", null); it.parentBackdropTag = pb.optString(0); }
        it.parentThumbId = o.optString("ParentThumbItemId", null);
        it.parentThumbTag = o.optString("ParentThumbImageTag", null);
        it.seriesPrimaryTag = o.optString("SeriesPrimaryImageTag", null);
        it.blurs = o.optJSONObject("ImageBlurHashes");
        it.localTrailers = o.optInt("LocalTrailerCount");
        JSONArray rt = o.optJSONArray("RemoteTrailers");
        if (rt != null && rt.length() > 0) it.remoteTrailer = rt.optJSONObject(0).optString("Url", null);
        return it;
    }

    // ---- Image URLs, sized by the server so the TV only decodes what it shows,
    // plus the BlurHash Jellyfin sends with every item, for an instant blurred preview.
    static final class Pic {
        final String url, hash;
        Pic(String url, String hash) { this.url = url; this.hash = hash; }
    }

    static Pic img(Item it, String id, String type, String tag, String size) {
        return new Pic(base + "/Items/" + id + "/Images/" + type + "?" + size + "&quality=80", it.blur(type, tag));
    }

    /** Wide card art. Episodes use the series' title art, not the episode still. */
    static Pic landscape(Item it, int w) {
        String s = "maxWidth=" + w;
        if (it.isEpisode()) {
            if (it.parentThumbId != null) return img(it, it.parentThumbId, "Thumb", it.parentThumbTag, s);
            if (it.parentBackdropId != null) return img(it, it.parentBackdropId, "Backdrop", it.parentBackdropTag, s);
            if (it.seriesId != null) return img(it, it.seriesId, "Backdrop", null, s);
        }
        if (it.thumbTag != null) return img(it, it.id, "Thumb", it.thumbTag, s);
        if (it.backdropTag != null) return img(it, it.id, "Backdrop", it.backdropTag, s);
        if (it.parentThumbId != null) return img(it, it.parentThumbId, "Thumb", it.parentThumbTag, s);
        if (it.parentBackdropId != null) return img(it, it.parentBackdropId, "Backdrop", it.parentBackdropTag, s);
        return img(it, it.id, "Primary", it.primaryTag, s);
    }

    static Pic poster(Item it, int h) {
        if (it.primaryTag == null && it.albumId != null && it.albumTag != null) return img(it, it.albumId, "Primary", it.albumTag, "maxHeight=" + h); // a track shows its album's cover
        if (it.isEpisode() && it.seriesId != null && it.seriesPrimaryTag != null)
            return img(it, it.seriesId, "Primary", it.seriesPrimaryTag, "maxHeight=" + h);
        return img(it, it.id, "Primary", it.primaryTag, "maxHeight=" + h);
    }

    /** Title logo (transparent PNG) of the movie/series, or null. */
    static Pic logo(Item it) {
        String s = "maxHeight=180&maxWidth=640";
        if (it.logoTag != null) return img(it, it.id, "Logo", it.logoTag, s);
        if (it.parentLogoId != null) return img(it, it.parentLogoId, "Logo", it.parentLogoTag, s);
        return null;
    }

    /** Big background: always the whole series' / movie's art, never an episode still. */
    static Pic backdrop(Item it, int w) {
        if (it.isEpisode() && it.seriesId != null)
            return img(it, it.parentBackdropId != null ? it.parentBackdropId : it.seriesId, "Backdrop", it.parentBackdropTag, "maxWidth=" + w);
        if (it.backdropTag != null) return img(it, it.id, "Backdrop", it.backdropTag, "maxWidth=" + w);
        if (it.parentBackdropId != null) return img(it, it.parentBackdropId, "Backdrop", it.parentBackdropTag, "maxWidth=" + w);
        return landscape(it, w);
    }

    // ---- small IO helpers
    File cacheFile(String key) { return new File(ctx.getFilesDir(), "row_" + key + ".json"); }

    static byte[] readAll(InputStream in) throws Exception {
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        for (int n; (n = in.read(buf)) > 0; ) bo.write(buf, 0, n);
        return bo.toByteArray();
    }

    static String read(File f) throws Exception {
        try (InputStream in = new FileInputStream(f)) { return new String(readAll(in), StandardCharsets.UTF_8); }
    }

    static void write(File f, String s) throws Exception {
        try (OutputStream o = new FileOutputStream(f)) { o.write(s.getBytes(StandardCharsets.UTF_8)); }
    }
}
