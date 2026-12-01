package de.firefree.launcher;

import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

/** Open-Meteo (no key). Blocking: call off the main thread. Own connection: nothing here talks to the Jellyfin server. */
final class Weather {
    static String get(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(4000);
        c.setReadTimeout(6000);
        c.setRequestProperty("User-Agent", "FireTV-Launcher");
        if (c.getResponseCode() >= 300) throw new Exception("HTTP " + c.getResponseCode());
        try (java.io.InputStream in = c.getInputStream()) { return new String(Jf.readAll(in), StandardCharsets.UTF_8); }
    }

    /** City name to {name, lat, lon}, or null if unknown. */
    static String[] find(String city) throws Exception {
        JSONArray a = new JSONObject(get("https://geocoding-api.open-meteo.com/v1/search?count=1&language=de&name=" + URLEncoder.encode(city, "UTF-8"))).optJSONArray("results");
        if (a == null || a.length() == 0) return null;
        JSONObject r = a.getJSONObject(0);
        return new String[] {r.optString("name"), String.valueOf(r.optDouble("latitude")), String.valueOf(r.optDouble("longitude"))};
    }

    /** "12° · Regen" for the given place. */
    static String now(String lat, String lon) throws Exception {
        JSONObject c = new JSONObject(get("https://api.open-meteo.com/v1/forecast?current=temperature_2m,weather_code&latitude=" + lat + "&longitude=" + lon)).getJSONObject("current");
        return Math.round(c.getDouble("temperature_2m")) + "° · " + word(c.getInt("weather_code"));
    }

    static String word(int c) {
        if (c == 0) return "Klar";
        if (c <= 2) return "Heiter";
        if (c == 3) return "Bedeckt";
        if (c == 45 || c == 48) return "Nebel";
        if (c >= 51 && c <= 57) return "Nieselregen";
        if ((c >= 61 && c <= 67) || (c >= 80 && c <= 82)) return "Regen";
        if ((c >= 71 && c <= 77) || c == 85 || c == 86) return "Schnee";
        return c >= 95 ? "Gewitter" : "Wolken";
    }
}
