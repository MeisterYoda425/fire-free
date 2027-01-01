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
    static final String FIELDS = "&Fields=Overview,Genres,RemoteTrailers,LocalTrailerCount&EnableImageTypes=Primary,Backdrop,Thumb,Logo&ImageTypeLimit=1";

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
    static String normalize(String url) { return ServerProbe.normalize(url); }
    static String probe(String candidate) throws Exception { return ServerProbe.probe(candidate); }

    /** Takes over a probed address. A different server never inherits the old one's token, user or cached rows. */
    void adoptServer(String url) {
        String u = normalize(url);
        if (!u.equalsIgnoreCase(base)) {
            prefs.edit().remove("token").remove("user").remove("sid").remove("first401").apply();
            File[] old = ctx.getFilesDir().listFiles((d, n) -> (n.startsWith("row_") && n.endsWith(".json")) || n.equals("box_index.json"));
            if (old != null) for (File f : old) f.delete();
        }
        base = u;
        prefs.edit().putString("server", u).apply();
    }
    void resetServer() { base = Local.DEFAULT_SERVER; prefs.edit().remove("server").apply(); }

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
            case "resume": return "/UserItems/Resume?" + u + "&Limit=16&IncludeItemTypes=Movie,Episode" + FIELDS; // no music videos in "Weiterschauen"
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
        String json = key.equals("next") ? datedNextUp() : key.equals("sets") ? boxSets() : key.equals("musicRecent") ? playedAlbums("DatePlayed") : key.equals("musicTop") ? playedAlbums("PlayCount") : http("GET", rowPath(key), null);
        try { write(cacheFile(key), json); } catch (java.io.IOException full) { android.util.Log.w("FireFree", "row cache " + key + ": " + full); } // the row is here all the same
        return json;
    }

    /** NextUp with each episode stamped "FfDate" = when its series was last watched, so ContinueRow can weigh it against Resume. */
    private String datedNextUp() throws Exception {
        JSONObject n = new JSONObject(http("GET", rowPath("next"), null));
        JSONArray a = n.optJSONArray("Items");
        if (a == null || a.length() == 0) return n.toString();
        java.util.Map<String, String> played = new java.util.HashMap<>();
        try {
            JSONArray ps = new JSONObject(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=Episode&Recursive=true&Filters=IsPlayed"
                    + "&SortBy=DatePlayed&SortOrder=Descending&Limit=60&EnableImages=false", null)).optJSONArray("Items");
            for (int i = 0; ps != null && i < ps.length(); i++) {
                JSONObject o = ps.getJSONObject(i), ud = o.optJSONObject("UserData");
                String s = o.optString("SeriesId", "");
                if (!s.isEmpty() && ud != null && !played.containsKey(s)) played.put(s, ud.optString("LastPlayedDate", ""));
            }
        } catch (Exception ignored) {} // optional: undated next-ups just go last
        for (int i = 0; i < a.length(); i++) {
            JSONObject o = a.getJSONObject(i);
            String d = played.get(o.optString("SeriesId", ""));
            if (d != null) o.put("FfDate", d);
        }
        return n.toString();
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

    /**
     * "Filmreihen": collections with at least one watched and one unwatched film. One card per collection = its next unwatched
     * film, with "2 von 4 gesehen" as caption (field FfCaption, kept in the cached JSON). 1 request for the collections plus
     * one per collection queried (at most 20 are queried, at most 12 cards come out; the caller refreshes this row rarely), so at most 21 requests.
     */
    String boxSets() throws Exception {
        JSONArray sets = new JSONObject(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=BoxSet&Recursive=true&SortBy=DateLastContentAdded&SortOrder=Descending&Limit=40&Fields=ChildCount", null)).optJSONArray("Items");
        JSONArray out = new JSONArray();
        JSONObject index = new JSONObject(); // film id -> [collection id, name]: the detail page finds a film's collection without asking
        int asked = 0;
        for (int i = 0; sets != null && i < sets.length() && out.length() < 12 && asked < 20; i++) {
            JSONObject set = sets.getJSONObject(i);
            if (set.optInt("ChildCount", 2) < 2) continue; // a one-film collection has nothing "next"
            asked++;
            JSONArray kids = new JSONObject(http("GET", "/Items?userId=" + user() + "&ParentId=" + set.getString("Id")
                    + "&IncludeItemTypes=Movie&SortBy=PremiereDate,ProductionYear,SortName" + FIELDS, null)).optJSONArray("Items");
            for (int j = 0; kids != null && j < kids.length(); j++)
                index.put(kids.getJSONObject(j).optString("Id"), new JSONArray().put(set.getString("Id")).put(set.optString("Name")));
            int seen = 0, total = kids == null ? 0 : kids.length();
            JSONObject next = null;
            for (int j = 0; j < total; j++) {
                JSONObject m = kids.getJSONObject(j);
                JSONObject ud = m.optJSONObject("UserData");
                if (ud != null && ud.optBoolean("Played")) seen++; else if (next == null) next = m;
            }
            if (seen == 0 || next == null) continue;
            out.put(next.put("FfCaption", seen + " von " + total + " gesehen"));
        }
        try { write(new File(ctx.getFilesDir(), "box_index.json"), index.toString()); } catch (Exception ignored) {}
        return new JSONObject().put("Items", out).toString();
    }

    /** [collection id, name] of the collection a film belongs to (from the last "Filmreihen" refresh), or null. */
    String[] collectionOf(String filmId) {
        try {
            JSONArray a = new JSONObject(read(new File(ctx.getFilesDir(), "box_index.json"))).optJSONArray(filmId);
            return a == null ? null : new String[] {a.getString(0), a.optString(1)};
        } catch (Exception e) {
            return null;
        }
    }

    // ---- detail page: one full item, similar titles, seasons, next episode, collection members
    static final String DETAIL_FIELDS = "&Fields=Overview,Genres,People,RemoteTrailers,LocalTrailerCount,Taglines&EnableImageTypes=Primary,Backdrop,Thumb,Logo&ImageTypeLimit=1";

    /** The full item as {"Items":[...]} (People, Genres, Overview), one request. */
    String detail(String id) throws Exception { return http("GET", "/Items?userId=" + user() + "&Ids=" + id + DETAIL_FIELDS, null); }
    /** Full item plus, for an album, its tracks: the unfolded card. One request per item. */
    JSONObject[] cardInfo(Item it) throws Exception {
        if (!it.isAlbum()) return new JSONObject[] {new JSONObject(http("GET", "/Items?userId=" + user() + "&Ids=" + it.id + "&Fields=Genres,People,RecursiveItemCount,ChildCount,CumulativeRunTimeTicks&EnableImages=false", null)).getJSONArray("Items").getJSONObject(0)};
        JSONObject kids = new JSONObject(http("GET", "/Items?userId=" + user() + "&ParentId=" + it.id + "&IncludeItemTypes=Audio&Recursive=true&SortBy=ParentIndexNumber,IndexNumber,SortName&Limit=200&Fields=Genres&EnableImages=false", null));
        JSONObject album = new JSONObject().put("Type", it.type).put("Name", it.name).put("AlbumArtist", it.artist).put("RunTimeTicks", it.runTicks);
        if (it.year > 0) album.put("ProductionYear", it.year);
        JSONArray k = kids.optJSONArray("Items");
        if (k != null && k.length() > 0) album.put("Genres", k.getJSONObject(0).optJSONArray("Genres"));
        return new JSONObject[] {album, kids};
    }
    String similar(String id) throws Exception { return http("GET", "/Items/" + id + "/Similar?userId=" + user() + "&Limit=14" + FIELDS, null); }
    String seasons(String seriesId) throws Exception { return http("GET", "/Shows/" + seriesId + "/Seasons?userId=" + user() + "&IsMissing=false" + FIELDS, null); }
    /** The episode to go on with. Jellyfin sorts an OVA without a number first: it only counts when no regular episode is left. */
    String nextUp(String seriesId) throws Exception {
        String json = http("GET", "/Shows/NextUp?userId=" + user() + "&SeriesId=" + seriesId + "&Limit=1" + FIELDS, null);
        JSONObject n = new JSONObject(json).getJSONArray("Items").optJSONObject(0);
        if (n == null || n.optInt("ParentIndexNumber") > 0 || n.optJSONObject("UserData") != null && n.optJSONObject("UserData").optLong("PlaybackPositionTicks") > 0) return json;
        org.json.JSONArray all = new JSONObject(http("GET", "/Shows/" + seriesId + "/Episodes?userId=" + user() + "&IsMissing=false" + FIELDS, null)).getJSONArray("Items");
        for (int i = 0; i < all.length(); i++) {
            JSONObject e = all.getJSONObject(i), u = e.optJSONObject("UserData");
            if (e.optInt("ParentIndexNumber") > 0 && (u == null || !u.optBoolean("Played"))) return new JSONObject().put("Items", new org.json.JSONArray().put(e)).toString();
        }
        return json;
    }
    String collection(String setId) throws Exception {
        return http("GET", "/Items?userId=" + user() + "&ParentId=" + setId + "&IncludeItemTypes=Movie&SortBy=PremiereDate,ProductionYear,SortName" + FIELDS, null);
    }

    // ---- Jahresrückblick: Jellyfin keeps only the last play date and the play count per item
    static int yearOf(JSONObject o) {
        JSONObject ud = o.optJSONObject("UserData");
        String d = ud == null ? "" : ud.optString("LastPlayedDate", "");
        try { return d.length() >= 4 ? Integer.parseInt(d.substring(0, 4)) : 0; } catch (NumberFormatException e) { return 0; }
    }

    /** Year of the most recent play (1 request), 0 if nothing was ever played. */
    int latestPlayYear() {
        try {
            JSONArray a = new JSONObject(http("GET", "/Items?userId=" + user() + "&Recursive=true&Filters=IsPlayed&IncludeItemTypes=Movie,Episode,Audio"
                    + "&SortBy=DatePlayed&SortOrder=Descending&Limit=1&EnableImages=false&EnableTotalRecordCount=false", null)).optJSONArray("Items");
            return a == null || a.length() == 0 ? 0 : yearOf(a.getJSONObject(0));
        } catch (Exception e) {
            return 0;
        }
    }

    /**
     * Items whose last play fell into `year`: per type newest play first, pages of 500, stopping at the year boundary
     * (so a year costs a handful of requests). Items played but without a play date (marked as watched by hand) are dropped.
     */
    List<YearReview.Play> played(int year) throws Exception {
        List<YearReview.Play> out = new ArrayList<>();
        for (String type : new String[] {"Movie", "Episode", "Audio"}) {
            for (int start = 0, pages = 0; pages < 12; pages++, start += 500) {
                JSONArray a = new JSONObject(http("GET", "/Items?userId=" + user() + "&Recursive=true&Filters=IsPlayed&IncludeItemTypes=" + type
                        + "&SortBy=DatePlayed&SortOrder=Descending&StartIndex=" + start + "&Limit=500&Fields=Genres&EnableImages=false&EnableTotalRecordCount=false", null)).optJSONArray("Items");
                if (a == null) break;
                boolean boundary = false;
                for (int i = 0; i < a.length(); i++) {
                    JSONObject o = a.getJSONObject(i);
                    int y = yearOf(o);
                    if (y == 0) continue;
                    if (y < year) { boundary = true; break; }
                    if (y > year) continue;
                    JSONObject ud = o.optJSONObject("UserData");
                    YearReview.Play p = new YearReview.Play(type, o.optString("Name"), y, ud == null ? 1 : Math.max(1, ud.optInt("PlayCount", 1)), o.optLong("RunTimeTicks") / 600_000_000L);
                    p.id = o.optString("Id");
                    p.album = o.optString("Album", null);
                    p.albumId = o.optString("AlbumId", null);
                    p.series = o.optString("SeriesName", null);
                    p.artist = o.optString("AlbumArtist", null);
                    if (p.artist == null || p.artist.isEmpty()) { JSONArray ar = o.optJSONArray("Artists"); p.artist = ar != null && ar.length() > 0 ? ar.optString(0) : null; }
                    JSONArray gn = o.optJSONArray("Genres");
                    for (int k = 0; gn != null && k < gn.length(); k++) p.genres.add(gn.optString(k));
                    out.add(p);
                }
                if (boundary || a.length() < 500) break;
            }
        }
        return out;
    }

    String cachedRow(String key) {
        try { return read(cacheFile(key)); } catch (Exception e) { return null; }
    }

    String search(String term, boolean music) throws Exception {
        return http("GET", "/Items?userId=" + user() + "&searchTerm=" + URLEncoder.encode(term, "UTF-8")
                + "&IncludeItemTypes=Movie,Series,Episode" + (music ? ",MusicAlbum,MusicArtist,Audio" : "") + "&Recursive=true&Limit=60" + FIELDS, null); // more than is shown: the page ranks them and keeps the best 30
    }

    /** genre: a name as shown (Genres). */
    String byGenre(String genre) throws Exception {
        return http("GET", "/Items?userId=" + user() + "&Genres=" + URLEncoder.encode(Genres.query(genre, genres(false)), "UTF-8")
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
                + (genre.isEmpty() ? "" : "&Genres=" + URLEncoder.encode(Genres.query(genre, genres(false)), "UTF-8"));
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

    /** Unwatched films with genres and running time, for "Filmabend" (one request, filtered on the TV: genre names differ per library). */
    List<Item> unwatchedMovies() throws Exception {
        return parse(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=Movie&Recursive=true&Filters=IsUnplayed&SortBy=Random&Limit=600"
                + FIELDS, null));
    }

    /** Synced lyrics of a track as raw JSON, or null (none, or the server answers 404). */
    String lyrics(String audioId) {
        try { return http("GET", "/Audio/" + audioId + "/Lyrics", null); } catch (Exception e) { return null; }
    }

    // ---- music videos (the music video channel)
    /** Asks whether the library has any music video; the answer is kept in prefs for the menus. */
    boolean refreshMusicVideos() {
        try {
            int n = new JSONObject(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=MusicVideo&Recursive=true&Limit=1&EnableImages=false", null)).optInt("TotalRecordCount");
            prefs.edit().putInt("mvCount", n).apply();
            return n > 0;
        } catch (Exception e) { return hasMusicVideos(); }
    }

    boolean hasMusicVideos() { return prefs.getInt("mvCount", 0) > 0; }

    /** All music videos (optionally of one genre) without pictures or user data: ids, title, artist, year. */
    List<Item> musicVideos(String genre) throws Exception {
        return parse(http("GET", "/Items?userId=" + user() + "&IncludeItemTypes=MusicVideo&Recursive=true&Limit=3000&EnableImages=false&EnableUserData=false"
                + (genre == null || genre.isEmpty() ? "" : "&Genres=" + URLEncoder.encode(genre, "UTF-8")), null));
    }

    /** Genre names of the music videos, cached in prefs ("|"-separated). */
    List<String> musicVideoGenres(boolean refresh) {
        List<String> out = new ArrayList<>();
        try {
            if (refresh) {
                JSONArray a = new JSONObject(http("GET", "/Genres?userId=" + user() + "&IncludeItemTypes=MusicVideo&SortBy=SortName", null)).optJSONArray("Items");
                StringBuilder sb = new StringBuilder();
                for (int i = 0; a != null && i < a.length(); i++) sb.append(i > 0 ? "|" : "").append(a.getJSONObject(i).optString("Name"));
                prefs.edit().putString("mvGenres", sb.toString()).apply();
            }
        } catch (Exception ignored) {}
        String g = prefs.getString("mvGenres", "");
        if (!g.isEmpty()) out.addAll(java.util.Arrays.asList(g.split("[|]")));
        return out;
    }

    /** Why this file will not play (null = try it): AV1 has no decoder on the Fire TV. */
    String musicVideoProblem(String id) {
        try {
            JSONArray a = new JSONObject(http("GET", "/Items?userId=" + user() + "&Ids=" + id + "&Fields=MediaStreams&EnableImages=false", null)).optJSONArray("Items");
            JSONArray ms = a == null || a.length() == 0 ? null : a.getJSONObject(0).optJSONArray("MediaStreams");
            for (int i = 0; ms != null && i < ms.length(); i++) {
                JSONObject s = ms.getJSONObject(i);
                if ("Video".equals(s.optString("Type")) && "av1".equalsIgnoreCase(s.optString("Codec"))) return "AV1";
            }
        } catch (Exception ignored) {}
        return null;
    }

    String directUrl(String videoId) { return server() + "/Videos/" + videoId + "/stream?static=true"; }


    /** Server time estimate and the report age from a session's LastPlaybackCheckIn, for the lyrics clock. */
    static long ageMs(String checkIn, long serverNowMs) {
        try {
            String s = checkIn.replace("Z", "");
            int dot = s.indexOf('.');
            String frac = dot < 0 ? "000" : (s.substring(dot + 1) + "000").substring(0, 3);
            java.text.SimpleDateFormat f = new java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", java.util.Locale.ROOT);
            f.setTimeZone(java.util.TimeZone.getTimeZone("UTC"));
            long t = f.parse(dot < 0 ? s : s.substring(0, dot)).getTime() + Integer.parseInt(frac);
            return Math.max(0, Math.min(15_000, serverNowMs - t));
        } catch (Exception e) { return 0; }
    }

    void skip(String sessionId, boolean next) throws Exception { http("POST", "/Sessions/" + sessionId + "/Playing/" + (next ? "NextTrack" : "PreviousTrack"), null); }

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

    /** Name and password, only where Quick Connect is off. The password goes into the JSON body and is never logged or stored. */
    void login(String user, String pw) throws Exception {
        JSONObject r = new JSONObject(http("POST", "/Users/AuthenticateByName", new JSONObject().put("Username", user).put("Pw", pw).toString()));
        prefs.edit().putString("token", r.getString("AccessToken"))
                .putString("user", r.getJSONObject("User").getString("Id")).apply();
    }

    /** Server clock minus ours (from the Date header of the last answer, second resolution). */
    static volatile long serverSkew;

    String http(String method, String path, String body) throws Exception {
        if (server().isEmpty()) throw new Exception("no server");
        HttpURLConnection c = (HttpURLConnection) new URL(server() + path).openConnection();
        c.setInstanceFollowRedirects(false); // Java would re-send Authorization (token) to wherever a redirect points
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
        if (c.getDate() > 0) { serverSkew = c.getDate() - System.currentTimeMillis(); }
        if (code == 401 && prefs.getString("token", null) != null && !path.startsWith("/QuickConnect") && !path.startsWith("/Users/Authenticate")) {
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
        String id, name, type, series, seriesId, overview, artist, albumId, albumTag, caption;
        String date = ""; // "last watched" for the continue row: UserData.LastPlayedDate, or FfDate on a next-up
        boolean isAlbum() { return "MusicAlbum".equals(type); }
        /** Music is square art: album, artist, track. */
        boolean isSquare() { return isAlbum() || "MusicArtist".equals(type) || "Audio".equals(type); }
        int season, episode, year, unplayed; // unplayed: episodes of a series still to see
        String rating; // age rating as the server sends it
        long runTicks, posTicks;
        double played, stars;
        boolean isPlayed, isFav;
        String primaryTag, thumbTag, backdropTag, parentBackdropId, parentBackdropTag, parentThumbId, parentThumbTag, seriesPrimaryTag;
        String logoTag, parentLogoId, parentLogoTag, remoteTrailer;
        int localTrailers;
        final List<String> genres = new ArrayList<>();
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
        if (it.artist == null || it.artist.isEmpty()) { // music videos carry only "Artists"
            JSONArray ar = o.optJSONArray("Artists");
            it.artist = ar != null && ar.length() > 0 ? ar.optString(0) : it.artist;
        }
        JSONArray gn = o.optJSONArray("Genres");
        for (int i = 0; gn != null && i < gn.length(); i++) it.genres.add(gn.optString(i));
        it.seriesId = o.optString("SeriesId", null);
        JSONObject lud = o.optJSONObject("UserData");
        it.date = o.optString("FfDate", lud == null ? "" : lud.optString("LastPlayedDate", ""));
        it.albumId = o.optString("AlbumId", null);
        it.albumTag = o.optString("AlbumPrimaryImageTag", null);
        it.overview = o.optString("Overview", "");
        it.caption = o.optString("FfCaption", null);
        it.stars = o.optDouble("CommunityRating", 0);
        it.rating = o.optString("OfficialRating", "");
        it.season = o.optInt("ParentIndexNumber");
        it.episode = o.optInt("IndexNumber");
        it.year = o.optInt("ProductionYear");
        it.runTicks = o.optLong("RunTimeTicks");
        JSONObject ud = o.optJSONObject("UserData");
        if (ud != null) {
            it.played = ud.optDouble("PlayedPercentage", 0);
            it.posTicks = ud.optLong("PlaybackPositionTicks");
            it.isPlayed = ud.optBoolean("Played");
            it.unplayed = ud.optInt("UnplayedItemCount");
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
        String s = "maxHeight=240&maxWidth=770";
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
        File tmp = new File(f.getPath() + ".tmp"); // the TV can lose power at any moment: never half a row under the real name
        try (OutputStream o = new FileOutputStream(tmp)) { o.write(s.getBytes(StandardCharsets.UTF_8)); }
        if (!tmp.renameTo(f)) throw new java.io.IOException("rename");
    }
}
