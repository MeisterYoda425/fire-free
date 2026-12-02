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

    /** {"12°", wmo code, "1" day / "0" night, temperature} for the given place. */
    static String[] now(String lat, String lon) throws Exception {
        JSONObject c = new JSONObject(get("https://api.open-meteo.com/v1/forecast?current=temperature_2m,weather_code,is_day&latitude=" + lat + "&longitude=" + lon)).getJSONObject("current");
        double t = c.getDouble("temperature_2m");
        return new String[] {Math.round(t) + "°", String.valueOf(c.getInt("weather_code")), String.valueOf(c.optInt("is_day", 1)), String.valueOf(t)};
    }

    private static final double[] STOP_T = {0, 10, 18, 25, 30};
    private static final int[] STOP_C = {0xFF8FB8E8, 0xFF86C2CC, 0xFFE6E6EA, 0xFFE6B86A, 0xFFE8895F}; // icy, cool, neutral, warm, hot: muted

    /** Soft colour for a temperature in degrees C, interpolated between the stops. */
    static int tint(double t) {
        if (t <= STOP_T[0]) return STOP_C[0];
        for (int i = 1; i < STOP_T.length; i++) if (t <= STOP_T[i]) {
            float f = (float) ((t - STOP_T[i - 1]) / (STOP_T[i] - STOP_T[i - 1]));
            int a = STOP_C[i - 1], b = STOP_C[i], o = 0xFF000000;
            for (int s = 16; s >= 0; s -= 8) o |= Math.round(((a >> s) & 255) * (1 - f) + ((b >> s) & 255) * f) << s;
            return o;
        }
        return STOP_C[STOP_C.length - 1];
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
